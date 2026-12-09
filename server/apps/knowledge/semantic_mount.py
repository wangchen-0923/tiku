# -*- coding: utf-8 -*-
"""知识卡语义回挂（`AITask.MOUNT_KB_BLOCK`，方案 49 §B3.1）。

★★ 为什么规则做不了

  知识卡正文是 30–80 字的**概括**，原文块是 167–1400 字的**原文**：
  字面重合天然低。实测：限域后 `SequenceMatcher` top1 最高 0.41；
  换标题 bigram 后同任务内仍有 69（JXJC）/ 113（LJCL）条达不到 0.38。
  这不是阈值问题，是语义问题。

★ 三道闸门（缺一不可）：
  1. **限域**：候选块必须同任务（用 `(chapter_seq, task_seq)` 意图上等价，
     实际用 `heading_path` 反查不可靠 → 调用方传入候选块，本模块不自己找）。
  2. **证据反查**：`evidence` 必须是候选块文本的子串（归一化后）。
     这条把「AI 幻觉」变成**可判定失败**——不是"看起来像"，是逐字可验。
  3. **置信**：SUPPORT 且 ≥0.80 才自动写；PARTIAL 只登记；NONE 不写。

★ 失败态：整批失败 → 不写任何引用（不许部分写入）。
"""
from __future__ import annotations

import logging
from typing import Any

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import AIOrchestrator, CallContext
from apps.ai.prompts import scene_key
from apps.knowledge.block_quality import shrink_digit_runs
from apps.knowledge.services import _norm_for_quote_match

logger = logging.getLogger(__name__)

TASK = AITask.MOUNT_KB_BLOCK.value

#: 单片送模型的候选块上限。★ 超过会让模型「只读前几个」，
#: 反而把最佳候选漏掉；超过时按标题相关度截断（调用方负责排序）。
MAX_CANDIDATES = 8
#: 单个候选块送模型的字数上限（块本身可能 1400 字）
MAX_BLOCK_CHARS = 600
#: 自动落库阈值
AUTO_CONFIDENCE = 0.80


def _candidates_text(blocks: list[dict[str, Any]]) -> str:
    parts = []
    for b in blocks[:MAX_CANDIDATES]:
        parts.append(
            f"[block_id={b['block_id']}] 页码 {b.get('page_no') or '?'} · "
            f"{b.get('heading_path') or ''}\n"
            f"{shrink_digit_runs((b.get('text') or '')[:MAX_BLOCK_CHARS])}"
        )
    return "\n\n---\n\n".join(parts)


def mount_entries(
    *,
    org_id: int,
    items: list[dict[str, Any]],
    operator_id: int | None = None,
) -> dict[str, Any]:
    """给一批知识卡判语义归属。

    `items` 元素：`{entry_id, title, content, candidates: [{block_id, text, page_no, heading_path}]}`

    返回 `{results: [{entry_id, block_ids, verdict, evidence_ok, reason}], calls: [...]}`。
    ★ 不写库 —— 落库由调用方按 `AUTO_CONFIDENCE` 执行（保持"AI 只建议"的边界）。
    """
    results: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []

    for it in items:
        cands = it.get("candidates") or []
        if not cands:
            results.append({
                "entry_id": it["entry_id"], "block_ids": [],
                "verdict": "NONE", "evidence_ok": False,
                "reason": "同任务内无候选块",
            })
            continue

        payload, mapping, field_names = sanitize(
            {
                "card_title": (it.get("title") or "")[:120],
                "card_body": shrink_digit_runs((it.get("content") or "")[:600]),
                "candidates_text": _candidates_text(cands),
            },
            org_id=org_id,
            persist_mapping=False,
        )
        res = AIOrchestrator.invoke(
            AIRequest(
                task=TASK,
                prompt_template_key=scene_key(TASK),
                payload=payload,
                org_id=org_id,
                teacher_id=operator_id,
                timeout_override=120,
                options={"temperature": 0.0},
            ),
            ctx=CallContext(
                org_id=org_id,
                teacher_id=operator_id,
                business_type="knowledge_mount",
                business_id=it["entry_id"],
                mapping=mapping,
                field_names=field_names,
            ),
        )
        calls.append({
            "entry_id": it["entry_id"], "status": res.status,
            "call_log_id": res.call_log_id,
            "input_tokens": res.usage.input_tokens,
            "output_tokens": res.usage.output_tokens,
        })
        if not res.ok:
            results.append({
                "entry_id": it["entry_id"], "block_ids": [],
                "verdict": "ERROR", "evidence_ok": False,
                "reason": f"{res.status} {res.error_message or ''}"[:200],
            })
            continue

        data = res.restored_data(mapping) or {}
        by_id = {c["block_id"]: c for c in cands}
        picked: list[dict[str, Any]] = []
        for m in (data.get("matches") or [])[:MAX_CANDIDATES]:
            if not isinstance(m, dict):
                continue
            try:
                bid = int(m.get("block_id"))
            except (TypeError, ValueError):
                continue
            blk = by_id.get(bid)
            if blk is None:
                # ★ 编造块号：直接丢弃（模型只能从给定候选里选）
                continue
            verdict = str(m.get("verdict") or "NONE").upper()
            if verdict not in ("SUPPORT", "PARTIAL", "NONE"):
                verdict = "NONE"
            quote = str(m.get("evidence") or "").strip()
            # ── 闸门 2：证据必须能在块里逐字找到 ──
            evidence_ok = bool(quote) and (
                _norm_for_quote_match(quote) in _norm_for_quote_match(blk.get("text") or "")
            )
            if verdict == "SUPPORT" and not evidence_ok:
                # ★ 声称支持但拿不出原文 → 降为 PARALLEL 级别，不许自动写
                verdict = "PARTIAL"
            picked.append({
                "block_id": bid, "verdict": verdict,
                "evidence": quote[:80], "evidence_ok": evidence_ok,
                "reason": str(m.get("reason") or "")[:60],
            })

        sup = [p for p in picked if p["verdict"] == "SUPPORT" and p["evidence_ok"]]
        results.append({
            "entry_id": it["entry_id"],
            "block_ids": [p["block_id"] for p in sup][:3],
            "verdict": "SUPPORT" if sup else (
                "PARTIAL" if any(p["verdict"] == "PARTIAL" for p in picked) else "NONE"
            ),
            "evidence_ok": bool(sup),
            "matches": picked,
            "reason": str(data.get("reason") or "")[:120],
        })

    return {
        "results": results,
        "calls": calls,
        "auto_threshold": AUTO_CONFIDENCE,
        "total": len(items),
        "supported": sum(1 for r in results if r["verdict"] == "SUPPORT"),
        "errors": sum(1 for r in results if r["verdict"] == "ERROR"),
    }
