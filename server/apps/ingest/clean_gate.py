"""导入批次健康预检、AI 一键补全、一键确认无异常与入库去向报告。

★ 单一事实源：前后端共用同一套「无异常（Clean）」判据，不在前端另写一套。
"""

from __future__ import annotations

import csv
import io
import logging
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.common.constants import QuestionType
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.ingest.models import IngestBatch, IngestItem, IngestItemStatus
from apps.knowledge.models import KnowledgeNode

logger = logging.getLogger(__name__)

_CHOICE_TYPES = frozenset({
    QuestionType.SINGLE_CHOICE,
    QuestionType.MULTIPLE_CHOICE,
})
_OBJECTIVE_TYPES = _CHOICE_TYPES | frozenset({QuestionType.TRUE_FALSE})


def _item_has_valid_answer(raw: dict[str, Any]) -> bool:
    kind = raw.get("kind") or "single"
    if kind == "multi":
        return bool(raw.get("sub_questions"))
    qtype = str(raw.get("qtype") or "").strip().upper()
    ans = raw.get("answer")
    ans_raw = str(raw.get("answer_raw") or "").strip()
    if qtype == QuestionType.SINGLE_CHOICE:
        v = ans.get("value") if isinstance(ans, dict) else ans_raw
        opts = {str(o.get("label") or "").strip().upper() for o in (raw.get("options") or [])}
        return bool(v) and str(v).strip().upper() in (opts or {"A", "B", "C", "D"})
    if qtype == QuestionType.MULTIPLE_CHOICE:
        vals = ans.get("values") if isinstance(ans, dict) else None
        if isinstance(vals, list) and len(vals) >= 2:
            return True
        return len(ans_raw) >= 2
    if qtype == QuestionType.TRUE_FALSE:
        if isinstance(ans, dict) and isinstance(ans.get("value"), bool):
            return True
        return ans_raw in ("对", "错", "正确", "错误", "T", "F", "True", "False", "√", "×")
    if qtype == QuestionType.FILL_BLANK:
        if isinstance(ans, dict) and isinstance(ans.get("blanks"), list) and ans["blanks"]:
            return True
        return bool(ans_raw)
    if isinstance(ans, dict) and str(ans.get("text") or "").strip():
        return True
    return bool(ans_raw)


_BROKEN_REASON_CODES = frozenset({
    "STEM_TOO_SHORT",
    "STEM_TOO_LONG",
    "MISSING_QTYPE",
    "OPTIONS_INCOMPLETE",
    "FIGURE_NEEDS_REVIEW",
    "SEGMENT_UNCERTAIN",
    "MISSING_FIGURE",
    "DUPLICATE",
    "VISION_PAGE_FALLBACK",
})


def evaluate_item_health(item: IngestItem) -> dict[str, Any]:
    """评估单道导入题目的健康度（单一事实源）。"""
    raw = item.raw_segment or {}
    kind = raw.get("kind") or "single"
    if kind == "group":
        return {
            "is_clean": True,
            "severity": "clean",
            "reasons": [],
            "broken_reasons": [],
            "incomplete_reasons": [],
        }

    reasons: list[dict[str, str]] = []
    stem = str(raw.get("stem_text") or "").strip()
    if len(stem) < 6:
        reasons.append({"code": "STEM_TOO_SHORT", "label": "题干过短(<6字)"})
    elif len(stem) > 1500:
        reasons.append({"code": "STEM_TOO_LONG", "label": "题干过长(>1500字)"})

    qtype = str(raw.get("qtype") or "").strip().upper()
    if not qtype:
        reasons.append({"code": "MISSING_QTYPE", "label": "未识别题型"})

    if qtype in _CHOICE_TYPES:
        opts = [o for o in (raw.get("options") or []) if str(o.get("content_text") or "").strip()]
        opt_figs = {
            str(f.get("attach_point") or "").upper()
            for f in (raw.get("figures") or [])
            if str(f.get("attach_point") or "").upper().startswith("OPTION_")
        }
        if len(opts) < 2 and len(opt_figs) < 2:
            reasons.append({"code": "OPTIONS_INCOMPLETE", "label": "选择题选项不足2项"})

    if not _item_has_valid_answer(raw):
        reasons.append({"code": "MISSING_OR_INVALID_ANSWER", "label": "答案缺失或与题型冲突"})

    if raw.get("node_id") is None:
        reasons.append({"code": "MISSING_KNOWLEDGE", "label": "未挂知识点"})
    else:
        conf = raw.get("node_confidence")
        if conf is not None:
            try:
                if float(conf) < 0.6:
                    reasons.append({"code": "LOW_KNOWLEDGE_CONF", "label": "知识点低置信度待复核"})
            except (TypeError, ValueError):
                pass

    diff = raw.get("difficulty")
    if diff is None:
        reasons.append({"code": "MISSING_DIFFICULTY", "label": "未设难度"})

    warnings = raw.get("warnings") or []
    for w in warnings:
        wcode = w.get("code") if isinstance(w, dict) else str(w)
        if wcode in ("SEGMENT_UNCERTAIN", "MISSING_FIGURE", "DUPLICATE", "VISION_PAGE_FALLBACK"):
            reasons.append({"code": wcode, "label": f"告警:{wcode}"})

    figs = raw.get("figures") or []
    unconfirmed_figs = [
        f for f in figs
        if isinstance(f, dict) and not f.get("confirmed_at") and (
            f.get("needs_review") or f.get("binding_method") in ("SEQUENCE", "AMBIGUOUS")
        )
    ]
    if unconfirmed_figs:
        reasons.append({"code": "FIGURE_NEEDS_REVIEW", "label": f"{len(unconfirmed_figs)}张配图待确认"})

    broken_reasons = [r for r in reasons if r["code"] in _BROKEN_REASON_CODES]
    incomplete_reasons = [r for r in reasons if r["code"] not in _BROKEN_REASON_CODES]
    if broken_reasons:
        severity = "broken"
    elif incomplete_reasons:
        severity = "incomplete"
    else:
        severity = "clean"

    return {
        "is_clean": len(reasons) == 0,
        "severity": severity,
        "reasons": reasons,
        "broken_reasons": broken_reasons,
        "incomplete_reasons": incomplete_reasons,
    }


def summarize_batch_health(*, org_id: int, batch_id: int) -> dict[str, Any]:
    """统计整批健康分桶：无异常可确认 / 异常待修 / 已确认 / 已丢弃。"""
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    items = list(batch.items.order_by("seq"))
    real = [it for it in items if (it.raw_segment or {}).get("kind") != "group"]

    clean_pending = 0
    issue_count = 0
    broken_count = 0
    incomplete_count = 0
    confirmed_count = 0
    discarded_count = 0
    issue_groups_map: dict[str, dict[str, Any]] = {}
    item_health: dict[int, dict[str, Any]] = {}

    for it in real:
        h = evaluate_item_health(it)
        item_health[it.id] = h
        if it.status == IngestItemStatus.DISCARDED:
            discarded_count += 1
            continue
        if it.status in (IngestItemStatus.CONFIRMED, IngestItemStatus.EDITED):
            confirmed_count += 1
        elif h["is_clean"]:
            clean_pending += 1
        if not h["is_clean"]:
            issue_count += 1
            if h["severity"] == "broken":
                broken_count += 1
            elif h["severity"] == "incomplete":
                incomplete_count += 1
            for r in h["reasons"]:
                g = issue_groups_map.setdefault(
                    r["code"],
                    {"code": r["code"], "label": r["label"], "count": 0, "seqs": []},
                )
                g["count"] += 1
                if len(g["seqs"]) < 50:
                    g["seqs"].append(it.seq)

    return {
        "batch_id": batch.id,
        "total": len(real),
        "clean_pending_count": clean_pending,
        "issue_count": issue_count,
        "broken_count": broken_count,
        "incomplete_count": incomplete_count,
        "confirmed_count": confirmed_count,
        "discarded_count": discarded_count,
        "issue_groups": sorted(
            issue_groups_map.values(), key=lambda x: (-x["count"], x["code"])
        ),
        "item_health": item_health,
    }


@transaction.atomic
def confirm_clean_items(*, org_id: int, user, batch_id: int) -> dict[str, Any]:
    """一键确认全部无异常题（跳过异常题并返回阻塞明细）。"""
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    now = timezone.now()
    confirmed_ids: list[int] = []
    blocked: list[dict[str, Any]] = []

    for it in batch.items.order_by("seq"):
        raw = it.raw_segment or {}
        if raw.get("kind") == "group":
            continue
        if it.status != IngestItemStatus.PENDING:
            continue
        h = evaluate_item_health(it)
        if h["is_clean"]:
            it.status = IngestItemStatus.CONFIRMED
            it.reviewed_by = user
            it.reviewed_at = now
            it.save(update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"])
            confirmed_ids.append(it.id)
        else:
            blocked.append({"seq": it.seq, "id": it.id, "reasons": h["reasons"]})

    return {
        "confirmed_count": len(confirmed_ids),
        "confirmed_ids": confirmed_ids,
        "blocked_count": len(blocked),
        "blocked": blocked[:100],
    }


def _match_node_locally(stem: str, nodes: list[tuple[int, str, str]]) -> tuple[int | None, float]:
    """本地关键词匹配知识点（离线/无 AI 凭据时的透明兜底，带置信度）。"""
    if not nodes or not stem:
        return None, 0.0
    text = stem.lower()
    best_id = None
    best_score = 0.0
    for nid, name, _code in nodes:
        nm = (name or "").strip().lower()
        if not nm:
            continue
        if nm in text:
            score = min(0.95, 0.70 + len(nm) * 0.02)
            if score > best_score:
                best_score = score
                best_id = nid
        else:
            # 2-gram 局部重叠
            grams = {nm[i : i + 2] for i in range(max(0, len(nm) - 1))}
            if grams:
                hit = sum(1 for g in grams if g in text)
                ratio = hit / len(grams)
                if ratio >= 0.35:
                    score = round(0.45 + 0.35 * ratio, 2)
                    if score > best_score:
                        best_score = score
                        best_id = nid
    if best_id is None:
        return nodes[0][0], 0.45
    return best_id, round(best_score, 2)


@transaction.atomic
def ai_autofill_batch(
    *,
    org_id: int,
    user,
    batch_id: int,
    force: bool = False,
) -> dict[str, Any]:
    """一键补全缺失的知识点与难度（优先用 AI，无 AI 凭据时走本地匹配并标低置信度）。"""
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    node_qs = KnowledgeNode.objects.for_org(org_id).filter(task__isnull=False)
    scope_ids = batch.scope_course_ids
    if scope_ids:
        node_qs = node_qs.filter(task__chapter__course_id__in=scope_ids)
    candidates = list(node_qs.order_by("id").values_list("id", "name", "code")[:300])

    # 尝试调用既有 AI 助手（仅在配置了有效模型路由时）
    ai_mod = None
    try:
        from apps.ingest import ai_assist
        ai_mod = ai_assist
    except Exception:  # noqa: BLE001
        ai_mod = None

    filled_nodes = 0
    filled_difficulty = 0
    low_confidence_seqs: list[int] = []

    for it in batch.items.order_by("seq"):
        raw = dict(it.raw_segment or {})
        if raw.get("kind") == "group":
            continue
        changed = False
        stem = str(raw.get("stem_text") or "")

        if (force or raw.get("node_id") is None) and candidates:
            picked_id: int | None = None
            conf = 0.0
            if ai_mod is not None and hasattr(ai_mod, "suggest_node_for_item"):
                try:
                    sug = ai_mod.suggest_node_for_item(
                        org_id=org_id, stem=stem, candidates=candidates
                    )
                    if sug and sug.get("node_id"):
                        picked_id = int(sug["node_id"])
                        conf = float(sug.get("confidence") or 0.78)
                except Exception:  # noqa: BLE001
                    picked_id = None
            if picked_id is None:
                picked_id, conf = _match_node_locally(stem, candidates)
            if picked_id is not None:
                raw["node_id"] = picked_id
                raw["node_confidence"] = conf
                filled_nodes += 1
                changed = True
                if conf < 0.6:
                    low_confidence_seqs.append(it.seq)

        if force or raw.get("difficulty") is None:
            raw["difficulty"] = 3
            raw["difficulty_source"] = "DEFAULT"
            filled_difficulty += 1
            changed = True

        if changed:
            it.raw_segment = raw
            it.save(update_fields=["raw_segment", "updated_at"])

    return {
        "batch_id": batch.id,
        "filled_nodes": filled_nodes,
        "filled_difficulty": filled_difficulty,
        "low_confidence_seqs": low_confidence_seqs,
        "candidate_count": len(candidates),
    }


def build_batch_report(*, org_id: int, batch_id: int) -> dict[str, Any]:
    """生成导入批次三桶去向报告（已入库 / 已丢弃 / 待处理或异常）。"""
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    rows: list[dict[str, Any]] = []
    imported = 0
    discarded = 0
    pending = 0

    for it in batch.items.order_by("seq"):
        raw = it.raw_segment or {}
        if raw.get("kind") == "group":
            continue
        h = evaluate_item_health(it)
        if it.question_id:
            outcome = "IMPORTED"
            imported += 1
        elif it.status == IngestItemStatus.DISCARDED:
            outcome = "DISCARDED"
            discarded += 1
        else:
            outcome = "PENDING"
            pending += 1
        rows.append({
            "seq": it.seq,
            "item_id": it.id,
            "outcome": outcome,
            "question_id": it.question_id,
            "discard_reason": it.discard_reason,
            "stem_preview": str(raw.get("stem_text") or "")[:60],
            "is_clean": h["is_clean"],
            "reasons": h["reasons"],
        })

    return {
        "batch_id": batch.id,
        "status": batch.status,
        "target_collection_id": batch.target_collection_id,
        "summary": {
            "total": len(rows),
            "imported": imported,
            "discarded": discarded,
            "pending": pending,
        },
        "items": rows,
    }


def export_issues_csv(*, org_id: int, batch_id: int) -> bytes:
    """导出存在异常的题目为 UTF-8 BOM CSV，便于教师在 Excel 改完重导。"""
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["题号", "题型", "异常原因", "题干", "答案", "解析"])
    for it in batch.items.order_by("seq"):
        raw = it.raw_segment or {}
        if raw.get("kind") == "group":
            continue
        h = evaluate_item_health(it)
        if h["is_clean"]:
            continue
        reasons = "；".join(r["label"] for r in h["reasons"])
        writer.writerow([
            it.seq,
            raw.get("qtype") or "",
            reasons,
            raw.get("stem_text") or "",
            raw.get("answer_raw") or "",
            raw.get("explanation") or "",
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
