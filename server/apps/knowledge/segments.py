"""知识点段（`KnowledgeDocumentSegment`）的切分、落库与读取。

★★ 这一层为什么存在（方案 51 §S4）

  旧链路：`normalized_text` → `split_document()` → `KnowledgeSourceBlock` 落库
          → parse 读块 → 候选 → commit 时按 `seq` 绑块。
  问题：块的 `seq` 是切块算法的**输出**。切块参数一改（1800 字上限、标题栈合并、
        体检判据），seq 全变；卡的 `KnowledgeEntryBlockRef` 随之悬空。
        真实后果已经发生过：496→491 块重建后 2460 条引用全部指向旧 revision。

  新链路：`normalized_text` → `split_document()` → **段落落库（带字符区间）**
          → parse 读段 → 候选 → 采纳时写 `KnowledgeEntrySourceSpan`（也带字符区间）。

  段与块的关键差别：段的身份是 `(document, revision, ordinal)` **加字符区间**，
  区间落在原文上；块的身份只是 `(document, revision, seq)`。前者换切分器仍然
  指向同一段原文，后者换切分器就指错。所以段能接住块的活，块不能。

★ 停写边界：本模块**不创建** `KnowledgeSourceBlock`。上传整理完成后调
  `ensure_segments()`，块表从此只减不增（方案 51 §S6 归档删表的前置）。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError

from .models import (
    KnowledgeDocument,
    KnowledgeDocumentSegment,
    KnowledgeEntry,
    KnowledgeSegmentAction,
    KnowledgeSegmentStatus,
)

logger = logging.getLogger(__name__)

#: 自然段分隔（空行）。合并块的块间在原文里还夹着标题行，摘录不能跨它。
_PARA_SPLIT = re.compile(r"\n\s*\n")

#: 单份资料的段数上限。段是**结构单元**不是切块单元，正常一册教材 300~700 段；
#: 超过 3000 说明切分器把正文按行切碎了（判据失效），此时不该继续花钱调模型。
MAX_SEGMENTS = 3000

#: 段落正文进提示词的上限。
#:
#: ★ 为什么不设 1800/6000 这类"看起来干净"的值：切分器对**纲领类小节**
#:   （`项目描述` / `任务目标` / `二、测量步骤`）刻意整节不切——它们切开只是
#:   碎片。真库实测最长一段 6 791 字（`任务七 对称度的测量` 的目标清单 +
#:   附表）。把闸门压到 6000 会把这些正常段判成故障，逼着人去改切分器，
#:   而切分器的行为是对的。所以闸门只挡真正异常的输入（整章并成一段）。
MAX_SEGMENT_CHARS = 12000


def excerpt_of(text: str, limit: int = 200) -> str:
    """取段落摘录：**只取第一个自然段**，压成一行，超长退到句末标点。

    ★★ 为什么不能直接 `" ".join(text.split())[:200]`：
      合并块（`_combine_sections` 用 `\\n\\n` 拼接两块）的正文里，
      两块之间在原文中还夹着 Markdown 标题行，而合并后的正文**没有**这些标题。
      所以跨块的摘录在原文里根本不存在——`verify_quote` 会说「找不到」，
      而人看摘录又觉得"明明就是原文"。实测 doc26 有 9/14 段栽在这里。
      只取第一个自然段就不会跨块（标题出现在块与块之间，不在段内）。
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    first = _PARA_SPLIT.split(raw, maxsplit=1)[0].strip()
    flat = " ".join(first.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    # 退到最近的句末标点，避免摘录停在半个短语上
    for i in range(len(cut) - 1, max(0, len(cut) - 60), -1):
        if cut[i] in "。！？；":
            return cut[: i + 1]
    return cut


def segment_source_text(doc: KnowledgeDocument) -> tuple[str, str]:
    """取「用来切段的正文」与其来源标记。

    优先 `normalized_text`（AI 整理稿）：卡的出处区间必须锚在模型读到的
    那一份文本上，否则「引用核对」会拿整理前的错字去比整理后的句子。

    ★ 整理稿为空时**不静默回退**到 `full_text` 当"已整理"——
      回退要如实标记 `normalized`，让调用方知道这份资料还没整理过。
    """
    norm = (doc.normalized_text or "").replace("\r\n", "\n").replace("\r", "\n")
    if norm.strip():
        return norm, "normalized"
    raw = (doc.full_text or "").replace("\r\n", "\n").replace("\r", "\n")
    return raw, "full_text"


def plan_segments(
    doc: KnowledgeDocument, *,
    sections: list[Any] | None = None,
    source_text: str | None = None,
) -> list[dict[str, Any]]:
    """把资料切成段落计划（**不写库**）。

    返回 `[{ordinal, heading_path, text, char_start, char_end, char_count}]`。
    切分器复用 `import_service.split_document()`：段的边界与旧块的边界
    是同一套判据（标题层级 + 语义边界 + 合并规则），差别只在落库形态。

    ★ `sections` / `source_text` 供上传链路直接传入手上的切片，
      避免「刚切一次又切一次」（109k 教材切一遍约 0.3 秒，两次不难看，
      但两份结果必需基于**同一份文本**——传 `source_text` 就是钉住这一点）。
    """
    from .import_service import split_document

    if sections is None:
        text, _source = segment_source_text(doc)
        sections = split_document(text)
    else:
        sections = list(sections)
        text = source_text if source_text is not None else segment_source_text(doc)[0]
        text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    if len(sections) > MAX_SEGMENTS:
        raise ValidationFailed(
            detail=(
                f"单份资料切出 {len(sections)} 段，超过上限 {MAX_SEGMENTS}；"
                "切分判据可能失效，请检查整理稿的标题层级"
            ),
            extra={"segments": len(sections), "max_segments": MAX_SEGMENTS},
        )
    out: list[dict[str, Any]] = []
    for sec in sections:
        body = (sec.text or "").strip("\n")
        if not body.strip():
            continue
        if len(body) > MAX_SEGMENT_CHARS:
            # ★ 不静默截断：截断会让段正文与原文字符区间对不上，
            #   之后所有卡的出处都错位。宁可报错让人看切分器。
            raise ValidationFailed(
                detail=(
                    f"第 {sec.index} 段 {len(body)} 字超过单段上限 "
                    f"{MAX_SEGMENT_CHARS}；请检查切分器是否把整章并成了一段"
                ),
            )
        start = int(getattr(sec, "char_start", 0) or 0)
        end = int(getattr(sec, "char_end", 0) or 0)
        # ★ 区间自检：`text[start:end]` 必须与正文一致。外部传入的 `Section`
        #   可能没带区间（0/0）或带的是另一份文本的偏移——这里用正文反查一次，
        #   查不到就保留原值（合并块夹了标题行，`find` 本来就找不到）。
        if not (end > start) or text[start:end] != body:
            at = text.find(body)
            if at >= 0:
                start, end = at, at + len(body)
        out.append({
            "ordinal": len(out) + 1,
            "heading_path": (sec.heading_path or "")[:500],
            "text": body,
            "char_start": start,
            "char_end": end,
            "char_count": len(body),
        })
    return out


@transaction.atomic
def ensure_segments(
    doc: KnowledgeDocument, *, revision: int | None = None, refresh: bool = False,
    sections: list[Any] | None = None, source_text: str | None = None,
) -> dict[str, Any]:
    """确保该资料当前修订号下的段落已落库（幂等）。

    ★ 幂等键 `(document, revision, ordinal)`：同一份资料重跑不会新增行，
      只更新正文与区间（整理稿重跑后区间会变，必须更新而不是保留旧值）。
    ★ `refresh=False` 时若已有段直接返回，不再切分（省一次全文切分）；
      `refresh=True` 用于整理稿更新后的重建。
    """
    rev = revision if revision is not None else doc.current_revision
    existing = KnowledgeDocumentSegment.objects.filter(
        document=doc, revision=rev,
    ).count()
    if existing and not refresh:
        return {"document_id": doc.pk, "revision": rev, "created": 0,
                "updated": 0, "total": existing, "skipped": True}

    plan = plan_segments(doc, sections=sections, source_text=source_text)
    now = timezone.now()
    created = updated = 0
    for item in plan:
        _, was_created = KnowledgeDocumentSegment.objects.update_or_create(
            document=doc, revision=rev, ordinal=item["ordinal"],
            defaults={
                "org_id": doc.org_id,
                "heading_path": item["heading_path"],
                "text": item["text"],
                "char_start": item["char_start"],
                "char_end": item["char_end"],
                "char_count": item["char_count"],
            },
        )
        created += 1 if was_created else 0
        updated += 0 if was_created else 1
    # 整理稿变短后旧的多余段必须删掉，否则界面会显示已经不存在的段落。
    stale = KnowledgeDocumentSegment.objects.filter(
        document=doc, revision=rev, ordinal__gt=len(plan),
    )
    removed = stale.count()
    if removed:
        stale.delete()
    doc.segment_count = len(plan)
    doc.segment_revision = rev
    doc.segmented_at = now
    doc.save(update_fields=[
        "segment_count", "segment_revision", "segmented_at", "updated_at",
    ])
    logger.info(
        "资料 %s 段落落库 revision=%s 共 %s 段（新增 %s / 更新 %s / 清理 %s）",
        doc.pk, rev, len(plan), created, updated, removed,
    )
    return {
        "document_id": doc.pk, "revision": rev, "created": created,
        "updated": updated, "removed": removed, "total": len(plan),
        "skipped": False,
    }


def segments_of(
    doc: KnowledgeDocument, *, revision: int | None = None,
) -> list[KnowledgeDocumentSegment]:
    rev = revision if revision is not None else doc.current_revision
    return list(
        KnowledgeDocumentSegment.objects.filter(document=doc, revision=rev)
        .select_related("matched_entry")
        .order_by("ordinal")
    )


_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_NUMERAL_CHARS = "零〇一二两三四五六七八九十"
_TASK_NUMBER_RE = re.compile(rf"^任务\s*([{_CN_NUMERAL_CHARS}]+)")


def _cn_number(token: str) -> int | None:
    """把「一」..「九十九」转整数；不能确定就返回 None，不猜。"""
    if not token:
        return None
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    if "十" not in token or token.count("十") != 1:
        return None
    left, right = token.split("十", 1)
    tens = _CN_DIGITS.get(left) if left else 1
    ones = _CN_DIGITS.get(right) if right else 0
    if tens is None or ones is None or tens < 1 or tens > 9 or ones > 9:
        return None
    return tens * 10 + ones


def _heading_parts(path: str) -> list[str]:
    return [p.strip() for p in (path or "").split(" / ") if p.strip()]


def segment_task_map(
    doc: KnowledgeDocument, *, segments: list[KnowledgeDocumentSegment] | None = None,
) -> dict[int, int]:
    """把一份**归一版教材**的当前段映射到任务 id（只读、确定性）。

    P0 需要「按任务分批」：错误只影响一个任务，抽检也能定位。段没有 task 外键，
    但 heading_path 的第一段是章名、第二段以「任务一/二/…」开头；库里的 Task
    同时有 chapter 与 seq。故按 **章名去空白相等 + 任务序号** 映射，不按相似度猜。

    项目/章的导语段（heading_path 只有章名）按教材顺序属于该章第一个任务。
    任何一段映射不上都抛 ValidationFailed（带 ordinal），绝不静默丢段。
    不适用于没有「项目章 / 任务序号」结构的旧短资料——调用方会退回整份资料。
    """
    from .models import Task

    segs = list(segments) if segments is not None else segments_of(doc)
    if not segs:
        return {}
    if not doc.course_id:
        raise ValidationFailed(
            detail=f"资料 #{doc.pk} 未归属课程，无法按任务映射",
        )
    tasks = list(
        Task.objects.filter(
            course_id=doc.course_id, deleted_at__isnull=True,
        )
        .select_related("chapter")
        .order_by("chapter__seq", "chapter_id", "seq", "id")
    )
    by_chapter: dict[str, dict[int, "Task"]] = {}
    for task in tasks:
        if task.chapter_id is None or task.chapter is None:
            continue
        by_chapter.setdefault(re.sub(r"\s+", "", task.chapter.name or ""), {}).setdefault(
            task.seq, task,
        )
    if not by_chapter:
        raise ValidationFailed(
            detail=f"资料 #{doc.pk} 所属课程没有可用的章/任务结构",
        )

    mapping: dict[int, int] = {}
    errors: list[str] = []
    unmapped: list[int] = []
    for seg in segs:
        parts = _heading_parts(seg.heading_path)
        chapter_key = re.sub(r"\s+", "", parts[0] if parts else "")
        chapter_tasks = by_chapter.get(chapter_key)
        if chapter_tasks is None:
            errors.append(f"第 {seg.ordinal} 段章名「{(parts or [''])[0][:40]}」匹配不到任务")
            unmapped.append(seg.ordinal)
            continue
        if len(parts) == 1:
            # 项目/章导语：属于该章第一个任务（与旧原文块映射口径一致）。
            task = chapter_tasks[min(chapter_tasks)]
        else:
            match = _TASK_NUMBER_RE.match(parts[1])
            seq = _cn_number(match.group(1)) if match else None
            task = chapter_tasks.get(seq) if seq is not None else None
        if task is None:
            errors.append(f"第 {seg.ordinal} 段任务标题「{parts[1][:50] if len(parts) > 1 else ''}」匹配不到任务")
            unmapped.append(seg.ordinal)
            continue
        mapping[seg.pk] = task.pk
    if errors:
        raise ValidationFailed(
            detail="；".join(errors[:4]) + (f"（共 {len(errors)} 段）" if len(errors) > 4 else ""),
            extra={"unmapped_ordinals": unmapped[:50]},
        )
    return mapping


def select_parse_segments(
    doc: KnowledgeDocument,
    segments: list[KnowledgeDocumentSegment],
    segment_ids: list[int] | None,
) -> list[KnowledgeDocumentSegment]:
    """解析范围：None=整份资料；显式列表必须是非空、全属于当前修订的真实段。

    ★ 不能把空列表/全是不存在的 id 当成「没传」而回落全量：那一次误传就可能
      让 600 段全部调模型。坏范围一律 400 并带缺失 id；合法范围按 ordinal 排。
    """
    segs = list(segments)
    if segment_ids is None:
        return segs
    if not isinstance(segment_ids, (list, tuple)) or not segment_ids:
        raise ValidationFailed(
            detail="segment_ids 必须是非空整数数组（不传才表示整份资料）",
        )
    try:
        ids = [int(v) for v in segment_ids]
    except (TypeError, ValueError):
        raise ValidationFailed(detail="segment_ids 必须是整数数组") from None
    by_id = {seg.pk: seg for seg in segs}
    missing = [sid for sid in dict.fromkeys(ids) if sid not in by_id]
    if missing:
        raise ValidationFailed(
            detail=(
                f"segment_ids 有 {len(missing)} 个不存在或不属于资料 #{doc.pk} "
                "当前修订的段"
            ),
            extra={"missing_segment_ids": missing[:50]},
        )
    wanted = set(ids)
    return [seg for seg in segs if seg.pk in wanted]


#: 允许老师手动改判的动作。`PENDING` 不是可设值——它是「还没判」的初始态。
SETTABLE_ACTIONS = {
    KnowledgeSegmentAction.NEW.value,
    KnowledgeSegmentAction.UPDATE.value,
    KnowledgeSegmentAction.SKIP.value,
}


def set_segment_action(
    *, org_id: int, segment_id: int, action: str,
    entry_id: int | None = None, operator_id: int | None = None,
) -> KnowledgeDocumentSegment:
    """老师就地改判一段的卡动作（方案 51 §7.3「改判就地改，不弹窗」）。

    ★ 校验三条，缺一即 400（不静默忽略）：
      1. 动作必须是 NEW/UPDATE/SKIP；
      2. `UPDATE` 必须给 `entry_id`，且该卡属于本机构、未删、属于同一门课；
      3. 非 `UPDATE` 不接受 `entry_id`（传了就报错，避免"设了但没生效"）。
    """
    action = (action or "").strip().upper()
    if action not in SETTABLE_ACTIONS:
        raise ValidationFailed(
            detail=f"卡动作只能是 {'/'.join(sorted(SETTABLE_ACTIONS))}",
            extra={"action": action},
        )
    seg = (
        KnowledgeDocumentSegment.objects.select_related("document")
        .filter(pk=segment_id, org_id=org_id).first()
    )
    if seg is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="段落不存在")
    if seg.document_id and seg.document.deleted_at is not None:
        raise ValidationFailed(detail="资料已删除，不能改判")

    matched: KnowledgeEntry | None = None
    if action == KnowledgeSegmentAction.UPDATE.value:
        if not entry_id:
            raise ValidationFailed(detail="改为「更新卡」必须指定要更新的卡")
        matched = KnowledgeEntry.objects.filter(
            pk=entry_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if matched is None:
            raise ValidationFailed(detail="要更新的卡不存在或已删除")
        if seg.document.course_id and matched.course_id != seg.document.course_id:
            raise ValidationFailed(
                detail="要更新的卡不属于这本资料所属的课程",
                extra={
                    "entry_course": matched.course_id,
                    "document_course": seg.document.course_id,
                },
            )
    elif entry_id:
        raise ValidationFailed(detail="只有「更新卡」可以指定卡")

    seg.action = action
    seg.matched_entry = matched
    # ★★ 改判 = 重新来过：清掉执行标记，否则这一段的「已生成」还挂着，
    #   新动作再也不会被执行（`_pending_segments` 按 applied_at 过滤）。
    done = seg.applied_result or {}
    if done.get("entry_id") and not (done.get("kind") == "skipped"):
        # ★ 改判不删旧产物（删数据风险高），但必须让老师知道它还在：
        #   否则「改成新建卡 → 又建一张」之后，同一段会留下两张卡。
        seg.warnings = (list(seg.warnings or []) + [
            f"改判前已生成过 #{done['entry_id']}（{done.get('kind')}），"
            "旧产物仍在，如需清理请到审核页驳回"
        ])[:10]
    seg.applied_at = None
    seg.applied_result = {}
    seg.save(update_fields=[
        "action", "matched_entry", "applied_at", "applied_result",
        "warnings", "updated_at",
    ])
    logger.info(
        "段落 %s 改判为 %s（卡 %s）by %s", seg.pk, action, entry_id, operator_id,
    )
    return seg


def apply_parse_actions(
    doc: KnowledgeDocument, *,
    actions: dict[int, dict[str, Any]],
    candidates: list[dict[str, Any]],
    segments: list[KnowledgeDocumentSegment] | None = None,
) -> dict[str, Any]:
    """把一次解析结果写回段落（状态 / 卡动作 / 匹配卡 / 候选数 / 建议知识点）。

    ★ 只写**模型真的跑到**的段：`actions` 里没有的段保持 `PENDING`，
      这样「模型漏了这一段」和「模型判了跳过」在界面上是两件事
      （前者待解析、后者已跳过），不会把漏检伪装成有效结论。

    ★ 批量 `bulk_update`：一册教材 500+ 段，逐条 `save()` 会写 500 次
      单行 UPDATE，在解析收尾阶段能占掉几秒——而这几秒正好卡在
      前端轮询的最后一格上。
    """
    segs = segments if segments is not None else segments_of(doc)
    per_seg: dict[int, int] = {}
    nodes_per_seg: dict[int, list[int]] = {}
    for cand in candidates:
        try:
            sno = int(cand.get("section_no") or 0)
        except (TypeError, ValueError):
            continue
        if sno:
            per_seg[sno] = per_seg.get(sno, 0) + 1
            bucket = nodes_per_seg.setdefault(sno, [])
            raw_nodes = cand.get("suggested_node_ids") or []
            if isinstance(raw_nodes, (list, tuple)):
                for raw_nid in raw_nodes:
                    try:
                        nid = int(raw_nid)
                    except (TypeError, ValueError):
                        continue
                    if nid and nid not in bucket:
                        bucket.append(nid)

    valid_entry_ids = set()
    wanted = {
        int(a.get("matched_entry_id") or 0)
        for a in actions.values() if a.get("matched_entry_id")
    }
    if wanted:
        valid_entry_ids = set(
            KnowledgeEntry.objects.filter(
                pk__in=wanted, org_id=doc.org_id, deleted_at__isnull=True,
            ).values_list("id", flat=True)
        )

    now = timezone.now()
    touched: list[KnowledgeDocumentSegment] = []
    counts = {"updated": 0, "missing_action": 0, "bad_entry": 0}
    for seg in segs:
        act = actions.get(seg.ordinal)
        if not act:
            counts["missing_action"] += 1
            continue
        action = str(act.get("action") or "").strip().upper()
        if action not in {
            KnowledgeSegmentAction.NEW.value,
            KnowledgeSegmentAction.UPDATE.value,
            KnowledgeSegmentAction.SKIP.value,
        }:
            counts["missing_action"] += 1
            continue
        eid = 0
        try:
            eid = int(act.get("matched_entry_id") or 0)
        except (TypeError, ValueError):
            eid = 0
        if action == KnowledgeSegmentAction.UPDATE.value:
            if eid and eid in valid_entry_ids:
                seg.matched_entry_id = eid
            else:
                # ★ 卡不存在/被删/跨机构：退成 NEW 并留痕，不写一个悬空外键。
                action = KnowledgeSegmentAction.NEW.value
                seg.matched_entry_id = None
                counts["bad_entry"] += 1
                seg.warnings = list(seg.warnings or []) + [
                    f"要更新的卡 {eid or '（空）'} 不可用，已按新建处理"
                ]
        else:
            seg.matched_entry_id = None

        reason = str(act.get("reason") or "").strip()
        warns = list(seg.warnings or [])
        if reason and reason not in warns:
            warns.append(reason)
        # ★★ 重新解析 = 重新判定，旧的执行结果不再对应这次判定：
        #   不清空的话，段从 SKIP 变成 NEW 之后 `applied_at` 还挂着，
        #   `_pending_segments` 会一直跳过它——「新判定永远不执行」，
        #   而界面上显示的是"已生成"，看不出问题。
        if seg.applied_at is not None:
            done = seg.applied_result or {}
            if done.get("entry_id"):
                warns.append(
                    f"重新解析前已生成过卡 #{done['entry_id']}，旧产物仍在，"
                    "如需清理请到审核页驳回"
                )
            seg.applied_at = None
            seg.applied_result = {}
        seg.status = KnowledgeSegmentStatus.PARSED.value
        seg.action = action
        seg.confidence = float(act.get("confidence") or 0)
        seg.candidate_count = per_seg.get(seg.ordinal, 0)
        # ★ 段落上的建议知识点必须持久化：`apply` 的 NEW 生成只把
        #   `seg.node_ids` / 资料挂点当 node_hints（`_node_ids_for`）。
        #   只把建议留在 parse 的临时响应里，下一次调用就丢了，新建 DRAFT
        #   会因为没有任何候选点而无挂点，审核过不了 D2 门禁。
        seg.node_ids = list(nodes_per_seg.get(seg.ordinal, []))
        seg.warnings = warns[:10]
        seg.parsed_at = now
        # ★ `bulk_update` 不触发 `auto_now`：不显式赋值会写入旧时间戳
        seg.updated_at = now
        touched.append(seg)
        counts["updated"] += 1

    if touched:
        KnowledgeDocumentSegment.objects.bulk_update(
            touched,
            ["matched_entry", "status", "action", "confidence", "warnings",
             "node_ids", "candidate_count", "parsed_at", "applied_at",
             "applied_result",
             "updated_at"],
        )
    counts["total"] = len(segs)
    return counts


def segment_payload(
    seg: KnowledgeDocumentSegment, *, full: bool = False,
) -> dict[str, Any]:
    """段的接口形态（前后端唯一口径）。

    ★ `full=False` 时 `text` 只给前 200 字：一册教材 624 段全文约 528 KB，
      列表一次全给会让首屏渲染卡顿（实测 6–12 秒）。行内展示只需要开头，
      要看全文时按段取（`?full=1`）。
    """
    entry = seg.matched_entry
    return {
        "id": seg.pk,
        "document_id": seg.document_id,
        "revision": seg.revision,
        "ordinal": seg.ordinal,
        "heading_path": seg.heading_path,
        "text": seg.text if full else (seg.text or "")[:200],
        "text_truncated": (not full) and len(seg.text or "") > 200,
        "char_start": seg.char_start,
        "char_end": seg.char_end,
        "char_count": seg.char_count,
        "status": seg.status,
        "action": seg.action,
        "matched_entry_id": seg.matched_entry_id,
        "matched_entry_title": (entry.title or entry.content[:30]) if entry else "",
        "confidence": round(float(seg.confidence or 0), 4),
        "node_ids": list(seg.node_ids or []),
        "candidate_count": seg.candidate_count,
        #: 这段的动作为什么被执行过（或为什么还没执行）
        "applied_at": seg.applied_at.isoformat() if seg.applied_at else None,
        "applied_result": seg.applied_result or {},
        "warnings": list(seg.warnings or []),
        "parsed_at": seg.parsed_at.isoformat() if seg.parsed_at else None,
    }
