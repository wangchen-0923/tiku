# -*- coding: utf-8 -*-
"""切块边界语义确认（`AITask.SPLIT_KB_BOUNDARY`，方案 49 §B3.2）。

★★ 为什么需要

  规则切块器靠「流程动词表」区分**流程小节**（`二、测量步骤` → 整节一块）
  与**知识单元组**（`活动二认识偏差、公差相关术语` → 照常按编号切）。
  这套判据是针对这两册调出来的：机械基础 89 个 level3 与零件测量 270 个
  结构完全不同。第三本教材进来必然失效，而失效方式是**静默的**
  （切碎了只是引用变散，不报错）。

★ 铁律：AI **不产出、不改写任何文本**，只产出 `MERGE` / `KEEP` 决策。
  原文由程序按决策搬运，一个字都不会变——这样"AI 介入切块"就不可能
  引入内容漂移。

★ 落地约束（调用方执行，本模块只给决策）：
  1. MERGE 后块长必须 ≤ MAX_CHARS，且**不得跨任务、不得跨表格**；
  2. MERGE 后仍要做一遍质量体检（合并可能引入新的缺陷带）；
  3. AI 不可用时**保守不合并**，并在块上打 `boundary_source=RULE`
     —— 不静默降级成"看起来一样"。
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

logger = logging.getLogger(__name__)

TASK = AITask.SPLIT_KB_BOUNDARY.value

#: 一次送多少对相邻块。★ 12 对约 1.5k–3k 字，落在 deepseek-flash 的稳定区；
#: 再多模型会开始"只判前几对"（实测输出条数少于输入对数）。
PAIRS_PER_CALL = 12
#: 每块送模型的开头与结尾各取多少字（判"是否接上"看首尾就够）
HEAD_CHARS = 120
TAIL_CHARS = 80


def _pair_text(idx: int, left: dict[str, Any], right: dict[str, Any]) -> str:
    lt = (left.get("text") or "")
    rt = (right.get("text") or "")
    return (
        f"### 第 {idx} 对\n"
        f"[前] {left.get('anchor') or ''}（{len(lt)} 字）\n"
        f"首：{shrink_digit_runs(lt[:HEAD_CHARS])}\n"
        f"尾：{shrink_digit_runs(lt[-TAIL_CHARS:])}\n"
        f"[后] {right.get('anchor') or ''}（{len(rt)} 字）\n"
        f"首：{shrink_digit_runs(rt[:HEAD_CHARS])}\n"
        f"尾：{shrink_digit_runs(rt[-TAIL_CHARS:])}\n"
    )


def decide_boundaries(
    *, org_id: int, blocks: list[dict[str, Any]], operator_id: int | None = None,
) -> dict[str, Any]:
    """对一串块判「相邻是否该合并」。

    `blocks` 元素：`{seq, anchor, text, task(可选), kind(可选)}`，按文档顺序。

    返回 `{decisions: [{pair_index, left_seq, right_seq, action, reason}], calls, stats}`。
    ★ 不合并"跨任务"的对：调用方传入的块应已按任务分段（本模块也会二次拦截）。
    """
    decisions: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []

    pairs: list[tuple[dict, dict]] = []
    for a, b in zip(blocks, blocks[1:]):
        # 跨任务 / 任一表格块 → 直接判 KEEP，不进 AI（省成本且不可能合并）
        if (a.get("task") or "") != (b.get("task") or ""):
            decisions.append({
                "pair_index": 0, "left_seq": a["seq"], "right_seq": b["seq"],
                "action": "KEEP", "reason": "跨任务，程序直判", "source": "RULE",
            })
            continue
        if a.get("kind") == "table" or b.get("kind") == "table":
            decisions.append({
                "pair_index": 0, "left_seq": a["seq"], "right_seq": b["seq"],
                "action": "KEEP", "reason": "涉及表格块，程序直判", "source": "RULE",
            })
            continue
        pairs.append((a, b))

    for start in range(0, len(pairs), PAIRS_PER_CALL):
        chunk = pairs[start:start + PAIRS_PER_CALL]
        body = "\n".join(
            _pair_text(i + 1, a, b) for i, (a, b) in enumerate(chunk)
        )
        payload, mapping, field_names = sanitize(
            {"pairs_text": body}, org_id=org_id, persist_mapping=False,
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
                org_id=org_id, teacher_id=operator_id,
                business_type="knowledge_boundary",
                mapping=mapping, field_names=field_names,
            ),
        )
        calls.append({"start": start, "status": res.status,
                      "call_log_id": res.call_log_id,
                      "input_tokens": res.usage.input_tokens,
                      "output_tokens": res.usage.output_tokens})
        if not res.ok:
            # ★ 失败 → 全部 KEEP（保守不合并），并标 source=AI_FAILED
            for i, (a, b) in enumerate(chunk):
                decisions.append({
                    "pair_index": i + 1, "left_seq": a["seq"], "right_seq": b["seq"],
                    "action": "KEEP", "reason": f"AI 失败({res.status})，保守不合并",
                    "source": "AI_FAILED",
                })
            continue

        data = res.restored_data(mapping) or {}
        by_idx = {i + 1: (a, b) for i, (a, b) in enumerate(chunk)}
        seen: set[int] = set()
        for d in (data.get("decisions") or [])[:PAIRS_PER_CALL]:
            if not isinstance(d, dict):
                continue
            try:
                pi = int(d.get("pair_index"))
            except (TypeError, ValueError):
                continue
            if pi not in by_idx or pi in seen:
                continue
            seen.add(pi)
            a, b = by_idx[pi]
            action = str(d.get("action") or "KEEP").upper()
            if action not in ("MERGE", "KEEP"):
                action = "KEEP"
            decisions.append({
                "pair_index": pi, "left_seq": a["seq"], "right_seq": b["seq"],
                "action": action,
                "reason": str(d.get("reason") or "")[:60],
                "source": "AI",
            })
        # ★ 模型漏答的对一律 KEEP —— 不许"没答就当合并"
        for pi, (a, b) in by_idx.items():
            if pi not in seen:
                decisions.append({
                    "pair_index": pi, "left_seq": a["seq"], "right_seq": b["seq"],
                    "action": "KEEP", "reason": "模型未作答，保守不合并",
                    "source": "AI_MISSING",
                })

    return {
        "decisions": decisions,
        "calls": calls,
        "stats": {
            "pairs": len(blocks) - 1 if blocks else 0,
            "judged_by_ai": len(pairs),
            "merge": sum(1 for d in decisions if d["action"] == "MERGE"),
            "keep": sum(1 for d in decisions if d["action"] == "KEEP"),
            "ai_failed": sum(1 for d in decisions if d["source"] == "AI_FAILED"),
        },
    }
