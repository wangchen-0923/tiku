"""把段落卡动作落成实际产物（方案 51 §五 第 ④ 环 / §S4 `documents/{id}/apply/`）。

★★ 这一步解决的是一个**断点**，不是优化

  上一轮做完之后，段落有动作（NEW / UPDATE / SKIP）但**只落库、不产生任何东西**：
  老师把一段改判成「新建卡」，界面上什么都不会发生；改判成「更新卡」，
  也不会生成重构候选。动作存在、但没有出口——这正是 AGENTS.md 2.3
  「后端有状态机就要有界面入口」反过来的那半边：有入口，没有执行者。

  所以本模块只做一件事：**读段落动作 → 产出对应的东西**。

| 段动作 | 产物 | 是否直接生效 |
|---|---|---|
| `NEW` | `KnowledgeEntry(status=DRAFT)` + 出处区间 | 否，进审核页，采纳才发布 |
| `UPDATE` | `KnowledgeEntryRewrite(PENDING)` | 否，审核页采纳才升版 |
| `SKIP` | 无 | — |

★★ 为什么 `NEW` 也走「草稿 + 审核」而不是直接 ACTIVE

  原文到卡正文之间是**模型改写**（提炼标题、压缩到 1200 字、选类型）。
  这种改写教师必须看一眼——直接发布等于把模型的措辞写进教学依据。
  方案 §五 的判据也是这个口径：「新卡：候选采纳后建 v1 并过门禁 → ACTIVE；
  未采纳保持 DRAFT」。

★★ 为什么是「每批 ≤5 段」而不是一次跑完整份资料

  一段一次模型调用（约 4–8 秒）。整册 600 段 = 一小时，必然超过网关 60 秒。
  异步任务当然可以，但本模块选**分批 + 前端循环**：每一批都有明确结果
  （建了几张、生成几条候选、还剩几段），失败也只丢一批，不需要
  再发明一套「任务状态机 + 轮询 + 断点续跑」。
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import transaction

from apps.common.constants import KnowledgeEntryType
from apps.knowledge.import_service import (
    Section,
    _bind_entry_source_spans,
    parse_document,
)
from apps.knowledge.models import (
    KnowledgeDocument,
    KnowledgeDocumentSegment,
    KnowledgeEntry,
    KnowledgeSegmentAction,
)
from apps.knowledge.services import KnowledgeEntryService

logger = logging.getLogger(__name__)

#: 单批最多处理几段。5 段 × 约 8 秒 ≈ 40 秒，落在网关 60 秒内。
#: ★ 不要为了让"一次点完"变成 20：那不是省事，是把超时风险交给老师。
MAX_SEGMENTS_PER_BATCH = 5

#: 段文本进提示词的上限（与 `MAX_SEGMENT_CHARS` 同量级，防止异常超长段）。
MAX_TEXT_CHARS = 12_000

#: 只有这两个动作会产出东西。`PENDING` 是"还没判"，`SKIP` 是"不建"。
EXECUTABLE = {
    KnowledgeSegmentAction.NEW.value,
    KnowledgeSegmentAction.UPDATE.value,
}


def _pending_segments(
    doc: KnowledgeDocument, *, segment_ids: list[int] | None, limit: int,
) -> list[KnowledgeDocumentSegment]:
    """取这一批要执行的段（NEW / UPDATE，按段号顺序）。

    ★ `segment_ids` 非空时按它来（老师勾选的几段），否则按段号扫。
    ★ 排序固定 `ordinal`：同一份资料两次 apply 的处理顺序一致，
      出问题时"第几段出错"可复现。
    """
    qs = KnowledgeDocumentSegment.objects.filter(
        document=doc,
        revision=doc.current_revision,
        action__in=list(EXECUTABLE),
        # ★★ 只取**没执行过**的段。少了这一条，执行完的段动作还是 NEW/UPDATE，
        #   下一批又会被取到，`remaining` 永远不归零——前端只能靠批数上限硬停，
        #   老师看到的是"点了 60 次还在跑"。
        applied_at__isnull=True,
    )
    if segment_ids:
        qs = qs.filter(pk__in=segment_ids)
    return list(qs.order_by("ordinal")[:limit])


def _node_ids_for(doc: KnowledgeDocument, seg: KnowledgeDocumentSegment) -> list[int]:
    """这一段的建议挂点：先看段自己，再看资料挂的点。"""
    from apps.knowledge.models import KnowledgeDocumentNode

    ids = [int(i) for i in (seg.node_ids or []) if i]
    if ids:
        return ids
    return list(
        KnowledgeDocumentNode.objects.filter(document=doc)
        .values_list("node_id", flat=True)
    )


def _compose_new_card(
    doc: KnowledgeDocument, seg: KnowledgeDocumentSegment, *,
    org_id: int, operator_id: int | None,
) -> dict[str, Any] | None:
    """按一段原文写一张**新**卡的内容（复用 `parse_kb_document`）。

    ★★ 为什么复用上传解析的那个场景，而不是新写一个「一段一卡」提示词：

      两者要的是同一件事——「把这段教材写成一张卡」，标题规则、8 类类型、
      兄弟标题去重、字数上限全部相同。新开场景的代价是两份提示词各自漂移
      （本仓库已经吃过这个亏：`PARSE_KB_DOCUMENT` 有 DB 模板与 baseline 两份，
      加上 `OUTPUT_SCHEMA` 一份，字段名对不上过一次）。

      单段调用它完全跑得通：传 `sections=[该段]`，只取 `entries[0]`。

    返回 `{title, content, entry_type, warnings}` 或 `None`（模型没写出内容）。
    """
    section = Section(
        index=1,
        heading_path=seg.heading_path or "",
        text=(seg.text or "")[:MAX_TEXT_CHARS],
        chars=len(seg.text or ""),
        char_start=seg.char_start,
        char_end=seg.char_end,
    )
    try:
        part = parse_document(
            org_id=org_id,
            text=seg.text or "",
            filename=doc.source_filename or doc.title or "",
            node_hints=_node_ids_for(doc, seg),
            operator_id=operator_id,
            batch_ref=f"apply-doc{doc.pk}-seg{seg.ordinal}",
            sections=[section],
        )
    except Exception:  # noqa: BLE001
        logger.exception("段落 %s 生成卡内容失败", seg.pk)
        return None

    cands = part.get("candidates") or []
    if not cands:
        return None
    first = cands[0]
    content = (first.get("content") or "").strip()
    if not content:
        return None
    return {
        "title": (first.get("title") or "")[:300],
        "content": content,
        "entry_type": first.get("entry_type")
        or KnowledgeEntryType.CONCEPT.value,
        "warnings": list(first.get("warnings") or []),
        "source_ref": first.get("source_ref") or "",
        "node_ids": list(first.get("suggested_node_ids") or []),
    }


def apply_document_segments(
    doc: KnowledgeDocument, *,
    org_id: int,
    operator_id: int | None = None,
    segment_ids: list[int] | None = None,
    limit: int = MAX_SEGMENTS_PER_BATCH,
) -> dict[str, Any]:
    """执行一批段落动作。返回本批结果 + 剩余待执行数。

    幂等：
      · `NEW` 段重跑不会建出第二张卡——同 `(document, ordinal)` 已经有卡
        （出处区间落在该段）就跳过，记 `already`；
      · `UPDATE` 段重跑不会堆候选——`create_candidate` 按
        `(entry, base_version_no, PENDING)` 覆盖。

    ★ 逐段独立事务：第 3 段模型超时不该把前 2 段已经建好的卡回滚掉
      （老师看到"建了 2 张、第 3 段失败"比"整批失败"有用得多）。
    """
    limit = max(1, min(20, int(limit or MAX_SEGMENTS_PER_BATCH)))
    segs = _pending_segments(doc, segment_ids=segment_ids, limit=limit)
    remaining = _pending_segments(
        doc, segment_ids=segment_ids, limit=10_000,
    )
    result: dict[str, Any] = {
        "document_id": doc.pk,
        "requested": len(segs),
        "created": [], "rewrites": [], "skipped": [], "failed": [],
        "remaining": max(0, len(remaining) - len(segs)),
        "auto_published": 0,
    }

    for seg in segs:
        action = seg.action
        try:
            if action == KnowledgeSegmentAction.NEW.value:
                with transaction.atomic():
                    done = _apply_new(seg, doc=doc, org_id=org_id,
                                      operator_id=operator_id)
                if done["kind"] == "created":
                    result["created"].append(done)
                else:
                    result["skipped"].append(done)
            elif action == KnowledgeSegmentAction.UPDATE.value:
                done = _apply_update(seg, doc=doc, org_id=org_id,
                                     operator_id=operator_id)
                if done["kind"] == "rewrite":
                    result["rewrites"].append(done)
                else:
                    result["skipped"].append(done)
            else:
                result["skipped"].append({
                    "segment_id": seg.pk, "ordinal": seg.ordinal,
                    "kind": "skipped", "reason": f"动作 {action} 不产出内容",
                })
        except Exception as exc:  # noqa: BLE001
            # ★ 段级失败不影响整批：把原因写清楚，前端逐条列出来。
            logger.exception("段落 %s（动作 %s）执行失败", seg.pk, action)
            result["failed"].append({
                "segment_id": seg.pk, "ordinal": seg.ordinal,
                "action": action, "reason": str(exc)[:200],
            })

    result["done"] = (
        len(result["created"]) + len(result["rewrites"]) + len(result["skipped"])
    )
    return result


def _mark_applied(
    seg: KnowledgeDocumentSegment, *,
    kind: str, entry_id: int | None = None,
    rewrite_id: int | None = None, title: str = "",
    reason: str = "",
) -> None:
    """标记这一段已经执行过（幂等的锚点）。

    ★ 连同结果一起写：界面要显示「已生成 → 卡 #123」，
      只写一个时间戳的话老师还得点进去才知道生了什么。
    """
    from django.utils import timezone as _tz

    seg.applied_at = _tz.now()
    seg.applied_result = {
        "kind": kind,
        "entry_id": entry_id,
        "rewrite_id": rewrite_id,
        "title": (title or "")[:120],
        "reason": reason[:120],
    }
    seg.save(update_fields=["applied_at", "applied_result", "updated_at"])


def _apply_new(
    seg: KnowledgeDocumentSegment, *, doc: KnowledgeDocument,
    org_id: int, operator_id: int | None,
) -> dict[str, Any]:
    """NEW 段：写一张 DRAFT 卡 + 出处区间（不发布）。"""
    # ★ 幂等前置：该段已经有卡（出处区间落在这里）就不再建。
    #   判据用 `(document, start, end)` 而不是"标题相同"——标题会被老师改。
    from apps.knowledge.models import KnowledgeEntrySourceSpan

    existing = KnowledgeEntrySourceSpan.objects.filter(
        document=doc, start=seg.char_start, end=seg.char_end,
        entry__deleted_at__isnull=True,
    ).select_related("entry").first()
    if existing is not None:
        # ★ 跳过也要标记：否则这一段永远留在待执行队列里，
        #   每轮 apply 都白算一次模型（钱照付、结果还是跳过）。
        _mark_applied(
            seg, kind="skipped", entry_id=existing.entry_id,
            title=existing.entry.title, reason="这一段已经有卡",
        )
        return {
            "segment_id": seg.pk, "ordinal": seg.ordinal, "kind": "skipped",
            "reason": "这一段已经有卡", "entry_id": existing.entry_id,
        }

    composed = _compose_new_card(doc, seg, org_id=org_id, operator_id=operator_id)
    if composed is None:
        return {
            "segment_id": seg.pk, "ordinal": seg.ordinal, "kind": "skipped",
            "reason": "模型没能从这一段写出可用的卡正文",
        }

    node_ids = composed["node_ids"] or _node_ids_for(doc, seg)
    entry = KnowledgeEntryService.create_entry(
        org_id=org_id,
        content=composed["content"],
        node_ids=node_ids,
        title=composed["title"],
        entry_type=composed["entry_type"],
        source_type="UPLOADED_DOC",
        source_ref=composed["source_ref"],
        created_by_id=operator_id,
        change_note="按资料段落生成",
        document_id=doc.pk,
        allow_unmatched=True,
        course=doc.course,
        # ★ DRAFT：等审核页采纳再发布（见模块 docstring）
        status="DRAFT",
    )
    spans = _bind_entry_source_spans(
        entry=entry,
        document_id=doc.pk,
        current_revision=doc.current_revision,
        section_no=seg.ordinal,
        heading_path=seg.heading_path or "",
        org_id=org_id,
    )
    seg.candidate_count = 1
    _mark_applied(seg, kind="created", entry_id=entry.pk, title=entry.title)
    return {
        "segment_id": seg.pk, "ordinal": seg.ordinal, "kind": "created",
        "entry_id": entry.pk, "title": entry.title,
        "nodes": node_ids, "spans": len(spans),
        "warnings": composed["warnings"][:5],
    }


def _apply_update(
    seg: KnowledgeDocumentSegment, *, doc: KnowledgeDocument,
    org_id: int, operator_id: int | None,
) -> dict[str, Any]:
    """UPDATE 段：依据**这一段新原文**给匹配到的卡产重构候选。"""
    entry = seg.matched_entry
    if entry is None or entry.deleted_at is not None:
        return {
            "segment_id": seg.pk, "ordinal": seg.ordinal, "kind": "skipped",
            "reason": "没有匹配到可更新的卡",
        }

    # ★★ 依据是**这一段的原文**，不是卡的历史出处。
    #   场景是「新资料里有一段讲的就是这张老卡，用新表述更新老卡」，
    #   拿旧出处去重构等于把新原文丢了。
    from apps.knowledge.segments import excerpt_of

    quote = excerpt_of(seg.text)
    span = {
        "document_id": doc.pk,
        "start": int(seg.char_start),
        "end": int(seg.char_end),
        "heading_path": seg.heading_path or "",
        "quote": quote,
        "primary": True,
    }
    from apps.knowledge.reforge_service import reforge_entry

    out = reforge_entry(
        entry, org_id=org_id, operator_id=operator_id, source_override=[span],
    )
    _mark_applied(
        seg, kind="rewrite", entry_id=entry.pk, rewrite_id=out["rewrite_id"],
        title=entry.title,
    )
    return {
        "segment_id": seg.pk, "ordinal": seg.ordinal, "kind": "rewrite",
        "entry_id": entry.pk, "rewrite_id": out["rewrite_id"],
        "title": entry.title,
        "content_chars": out.get("content_chars"),
        "warnings": (out.get("warnings") or [])[:5],
    }
