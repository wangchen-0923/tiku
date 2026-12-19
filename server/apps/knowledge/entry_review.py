"""段落 → 知识卡 匹配复核（`match_kb_entry`，方案 51 §五 第 ③ 环）。

★★ 它防的是哪一种错

  `parse_kb_document` 判「这段讲的就是 E123 那张卡」时会遵守两条规则：
  ① 只能从 `existing_entries` 里挑；② 挑不到就 NEW。规则能挡住"编一个不存在的 id"，
  但挡不住**语义错配**——同一知识点下「齿轮传动的类型」和「齿轮传动的特点」
  两张卡都在清单里，模型完全可能挑错。

  错配的后果不是"少一张卡"，而是**教师的教学依据被悄悄换成另一段原文**：
  段落动作是 UPDATE，apply 时产重构候选，采纳后老卡的正文与出处
  一起被换掉，而界面上每一步看起来都对。

★★ 为什么单独一次调用，而不是让 parse 自己更谨慎

  parse 的上下文里已经有 8 类类型、兄弟标题、知识点候选、体检结论……
  再要求它"自我复核"只会让它更倾向于给一个看起来合理的答案（同一次生成里
  纠自己的错，成功率很低）。换一次独立调用、只带判 MATCH/MISMATCH 所需的信息，
  才有可能真纠错。

★ 成本边界：只在**存在 UPDATE 段**时调用；每 10 段一次、遍历全部 UPDATE。
  `review_document_update_actions(limit=...)` 是分块大小，不是总上限——
  旧实现只审前 10 条，后面的 UPDATE 悄悄漏审仍落库。
"""

from __future__ import annotations

import logging
from typing import Any

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.prompts import scene_key
from apps.knowledge.models import KnowledgeDocument, KnowledgeEntry

logger = logging.getLogger(__name__)

TASK = AITask.MATCH_KB_ENTRY.value

#: 单批复核几段。10 段 × 300 字 + 30 张卡 ≈ 6k token，模型还能逐条比对；
#: 再多它会开始"抽样回答"（漏掉的段就没被复核，比不复核更危险）。
BATCH_SIZE = 10

#: 段落正文进复核的截断长度。判"是不是同一件事"看标题 + 开头足够；
#: 给全文会让长段落挤掉其它段的篇幅。
MAX_SEGMENT_CHARS = 300


def _build_payload(
    *, org_id: int, items: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    """拼 `items` / `entries` 两个文本块并脱敏。

    键名必须与 `MATCH_KB_ENTRY.user_prompt` 的 `{{items}}` / `{{entries}}`
    占位符逐字一致！旧实现发 `match_items` / `match_entries`，渲染器只记录
    missing 不抛错，模型实际收到字面量 `{{items}}`，于是永远回 `matches: []`
    ——一次“调用成功、零复核结论”的静默空转（2026-12-19 真调用抓到）。

    ★ 必须是**字符串**而不是 list：脱敏层对 list 元素直接放行、对
       `TEXT_KEYS` 里的字符串走正文扫描。拼成字符串并注册键名，
       才能既保住 `GB/T 1800`、卡 id 这类数字，又扫得出夹在正文里的校名/人名。
    """
    seg_lines = [
        f"[S{it['ordinal']}] 判定：更新 E{it['entry_id']}「{it.get('entry_title') or ''}」\n"
        f"标题路径：{it.get('heading_path') or '（无）'}\n"
        f"原文：{' '.join((it.get('text') or '').split())[:MAX_SEGMENT_CHARS]}"
        for it in items
    ]
    entry_ids = sorted({int(it["entry_id"]) for it in items})
    rows = (
        KnowledgeEntry.objects.for_org(org_id)
        .filter(pk__in=entry_ids, deleted_at__isnull=True)
        .values("id", "title", "content", "entry_type")
    )
    entry_lines = [
        f"[E{r['id']}] {r['entry_type']} | {r['title'] or '（无标题）'} | "
        f"{' '.join((r['content'] or '').split())[:160]}"
        for r in rows
    ]
    payload, mapping, fnames = sanitize(
        {
            "subject": "",
            "items": "\n\n".join(seg_lines),
            "entries": "\n".join(entry_lines),
        },
        org_id=org_id,
        persist_mapping=False,
    )
    return payload, mapping, fnames


def review_matches(
    *, org_id: int, items: list[dict[str, Any]], operator_id: int | None = None,
    business_id: int | None = None,
) -> dict[str, Any]:
    """复核一批「段落 → 卡」匹配。返回 `{verdicts: {ordinal: {...}}, called, error}`。

    ★ 返回 `error` 而不是抛异常：复核是**增强**，它失败不该让整份资料的
      解析作废（老师已经等了 5 分钟），但也不能假装复核过了 ——
      调用方会把 `error` 写进段落的 warnings。
    """
    if not items:
        return {"verdicts": {}, "called": False, "error": ""}
    batch = items[:BATCH_SIZE]
    payload, mapping, fnames = _build_payload(org_id=org_id, items=batch)

    from apps.ai.orchestrator import AIOrchestrator, CallContext

    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type="knowledge_match_review",
        business_id=business_id,
        mapping=mapping,
        field_names=fnames,
    )
    try:
        result = AIOrchestrator.invoke(
            AIRequest(
                task=TASK,
                prompt_template_key=scene_key(TASK),
                payload=payload,
                org_id=org_id,
                teacher_id=operator_id,
                timeout_override=120,
                options={"temperature": 0.0},
            ),
            ctx=ctx,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("匹配复核调用失败 org=%s", org_id)
        return {"verdicts": {}, "called": True, "error": str(exc)[:160]}

    if not result.ok:
        return {
            "verdicts": {}, "called": True,
            "error": f"{result.status} {result.error_message or ''}".strip()[:160],
        }

    data = result.restored_data(mapping) or {}
    raw = data.get("matches")
    if not isinstance(raw, list):
        return {"verdicts": {}, "called": True, "error": "模型返回的 matches 不是数组"}

    asked = {int(it["ordinal"]) for it in batch}
    verdicts: dict[int, dict[str, Any]] = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        try:
            ordinal = int(row.get("segment_ordinal") or 0)
            entry_id = int(row.get("entry_id") or 0)
        except (TypeError, ValueError):
            continue
        # ★ 只收**问过**的段：模型偶尔会多返回几条（自己补的），
        #   直接采信等于让它给没复核的段盖章。
        if ordinal not in asked or not entry_id:
            continue
        verdict = str(row.get("verdict") or "").strip().upper()
        if verdict not in ("MATCH", "MISMATCH"):
            continue
        try:
            confidence = round(float(row.get("confidence") or 0), 4)
        except (TypeError, ValueError):
            confidence = 0.0
        verdicts[ordinal] = {
            # ★ 以**我们问的** entry_id 为准，不用模型回填的：
            #   它回填错 id 时，按它改动作会改到另一张卡上。
            "entry_id": next(
                int(it["entry_id"]) for it in batch if int(it["ordinal"]) == ordinal
            ),
            "verdict": verdict,
            "confidence": confidence,
            "reason": str(row.get("reason") or "").strip()[:200],
        }
    return {
        "verdicts": verdicts,
        "called": True,
        "error": "",
        "missing": sorted(asked - set(verdicts)),
    }


def review_document_update_actions(
    doc: KnowledgeDocument, *,
    org_id: int, actions: dict[int, dict[str, Any]],
    segments: list[Any], operator_id: int | None = None,
    limit: int = BATCH_SIZE,
) -> dict[str, Any]:
    """复核 `doc` 这一批 TEXT 段动作里所有 `UPDATE` 判定，就地改 `actions`。

    `actions` 会被**原地修改**：判 MISMATCH、模型漏掉结论、或复核调用失败的
    UPDATE 都降为 `NEW`，并在 `reason` 后追加原因（错配/无法确认）。
    只有明确判 MATCH 的段保留 UPDATE；调用方无需再处理返回值即可落库。

    返回 `{checked, downgraded, error, missing}` 供日志与 warnings 使用。
    """
    by_ordinal = {s.ordinal: s for s in segments}
    items: list[dict[str, Any]] = []
    for ordinal, act in sorted(actions.items()):
        if str(act.get("action") or "") != "UPDATE":
            continue
        entry_id = int(act.get("matched_entry_id") or 0)
        seg = by_ordinal.get(ordinal)
        if not entry_id or seg is None:
            continue
        items.append({
            "ordinal": ordinal,
            "entry_id": entry_id,
            "heading_path": seg.heading_path,
            "text": seg.text,
            "entry_title": "",
        })

    if not items:
        return {"checked": 0, "downgraded": 0, "error": "", "missing": []}

    # ★ 全量遍历：旧实现 `items[:limit]` + `break` 只送前 10 条，第 11 条起
    #   悄悄没复核、仍按 UPDATE 落库。这里按 ≤BATCH_SIZE 分块逐块调用；
    #   review_matches 自己也会截断到 BATCH_SIZE，所以分块大小必须受它约束。
    step = max(1, min(int(limit or BATCH_SIZE), BATCH_SIZE))
    checked = 0
    downgraded = 0
    missing: list[int] = []
    errors: list[str] = []

    def _downgrade(it: dict[str, Any], why: str) -> None:
        """未证实为 MATCH 的 UPDATE 一律退回 NEW——不静默保留未复核旧判。"""
        nonlocal downgraded
        act = actions[int(it["ordinal"])]
        prev = str(act.get("reason") or "")
        act["action"] = "NEW"
        act["matched_entry_id"] = None
        act["reason"] = (prev + "；" if prev else "") + why
        downgraded += 1

    for start in range(0, len(items), step):
        batch = items[start:start + step]
        out = review_matches(
            org_id=org_id, items=batch, operator_id=operator_id, business_id=doc.pk,
        )
        if out.get("error"):
            err = str(out["error"])
            errors.append(err)
            # ★ 旧设计“失败就保留原 UPDATE”在 P0 不可接受：未复核的 UPDATE
            #   一旦 apply 会花一次 reforge 并产出依据可能错配的候选。
            #   按方案默认降级为 NEW（最坏多一张可合并草稿，不会换错依据）。
            for rest in items[start:]:
                _downgrade(rest, f"AI 复核未完成（{err}），已按新建处理")
            break
        checked += len(batch)
        missing.extend(int(x) for x in (out.get("missing") or []))
        for it in batch:
            v = out["verdicts"].get(int(it["ordinal"]))
            if v is None:
                _downgrade(it, "AI 复核未返回该段结论，无法确认匹配，已按新建处理")
                continue
            if v["verdict"] == "MISMATCH":
                _downgrade(
                    it,
                    f"AI 复核认为与 E{it['entry_id']} 不是同一件事"
                    + (f"（{v['reason']}）" if v["reason"] else "")
                    + "，已按新建处理"
                )
    return {
        "checked": checked,
        "downgraded": downgraded,
        "error": "；".join(errors)[:300],
        "missing": sorted(set(missing)),
    }
