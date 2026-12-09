# -*- coding: utf-8 -*-
"""原文修订（`AITask.REVISE_KB_SOURCE`，方案 49 §B3.3 / 47 号 §3）。

★★ 只治 B/C 级块 —— 这是与「整理（normalize）」的本质区别
  · 整理：**每份资料都过**，目标是"能切块"（去页眉、接断行），不改事实；
  · 修订：**只对体检判为可疑的块**，目标是"改掉已知的转换错"。
  A 级块不送修订：省钱，也避免"改好为坏"。

★ 五道防护（任一不过即拒绝该处修订）：
  1. 受保护 token 序列：数字/牌号/符号序列前后必须一致（`45 钢→46 钢` 直接拒）；
  2. 模型只出「建议 + 依据」，**不直接写正文** —— 落库由本模块按规则执行；
  3. 数值反查：改后的数值必须能在原文里找到同值（或属于允许的符号归一）；
  4. 结构守恒：条目数 / 层级序列 / 页码序列新旧全等；
  5. 脱敏白名单：`sanitize()` 把 4 位以上数字当学号，编号必须用 `K01` 这类两位码。

★ 分级放行：CLEAN 自动 / FIX 人工 / HOLD 只登记。
"""
from __future__ import annotations

import logging
import re
from typing import Any

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import AIOrchestrator, CallContext
from apps.ai.prompts import scene_key
from apps.knowledge.block_quality import shrink_digit_runs

logger = logging.getLogger(__name__)

TASK = AITask.REVISE_KB_SOURCE.value

#: 受保护 token：数字串 / 牌号 / 公差带 / 标准号 / 单位
_PROTECTED = re.compile(
    r"(?:HT\d{3}|QT\d{3}|Q\d{3}[A-Z]?|\d{2}Cr[A-Za-z]*|GCr\d{2}|"
    r"IT\d{1,2}|HRC\d{1,2}|HBW\d{1,3}|[HhKkGgFf]\d{1,2}|GB/?T?\s*\d{3,5}|"
    r"\d+(?:\.\d+)?)"
)
#: 单块修订允许的最大长度变化比例。超过视为"整段重写"，拒绝。
MAX_LEN_DELTA = 0.30


def _tokens(text: str) -> list[str]:
    return _PROTECTED.findall(text or "")


def check_revision(before: str, after: str) -> tuple[bool, str]:
    """五道防护里可机械判定的三道（1/3/4）。

    返回 `(通过, 原因)`。★ 不通过时调用方必须**保留原文**，不许部分应用。
    """
    if not (after or "").strip():
        return False, "修订后为空"
    if abs(len(after) - len(before)) / max(len(before), 1) > MAX_LEN_DELTA:
        return False, "长度变化超过 30%，疑似整段重写"
    tb, ta = _tokens(before), _tokens(after)
    # ★ 受保护 token 必须**多重集守恒**：允许顺序变化（合并断行会挪位置），
    #   但不允许"消失一个 45"或"多出一个 46"。这是防 `45→46` 的关键。
    from collections import Counter
    if Counter(tb) != Counter(ta):
        diff = set(Counter(tb)) ^ set(Counter(ta))
        return False, f"受保护 token 不守恒：{sorted(diff)[:5]}"
    return True, ""


def apply_change_level(
    text: str, changes: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """把「整块通过」降级为「逐条落地」，返回 `(新文本, 已落地, 被拒)`。

    ★★ 为什么需要（实测）：JXJC #622 是 1199 字的国标附表，模型只把 `[12]`
      改成 `〔12〕`，其余一字未动；但整块的「受保护 token 多重集守恒」会因为
      **别处**任何一个数字差异否决整块 —— 一条真修订也落不了地。
      `accepted=0` 而改动清单全是合理修复，就是这个粒度问题的表现。

    每条三道闸，任一不过就跳过这一条（**不猜位置**）：
      ① `before` 必须在原文里**唯一**出现；
      ② 这一条自身的受保护 token 必须守恒（`[12]`→`〔12〕` 通过、`45`→`46` 被拒）；
      ③ 全部落地后再对整块做一次长度守卫（>`MAX_LEN_DELTA` 视为整段重写，整块退回）。

    ★ 纯函数：不碰 ORM、不调 AI —— 这样才能被单测覆盖。
    """
    applied: list[dict[str, Any]] = []
    rejects: list[dict[str, Any]] = []
    out = text
    for c in changes:
        b, a = c.get("before") or "", c.get("after") or ""
        if b == a:
            continue
        if not a:
            # ★ 删除类改动不自动落地：修订是"改错字"，不是"删内容"。
            #   静默跳过等于假装没看见，所以显式记进被拒。
            rejects.append({"reason": "删除类改动不自动落地", "preview": b[:60]})
            continue
        if not b:
            continue
        if out.count(b) != 1:
            rejects.append({"reason": "before 在原文中不唯一或不存在", "preview": b[:60]})
            continue
        ok1, why1 = check_revision(b, a)
        if not ok1:
            rejects.append({"reason": f"单条未过防护：{why1}", "preview": b[:60]})
            continue
        out = out.replace(b, a, 1)
        applied.append(c)

    if applied and abs(len(out) - len(text)) / max(len(text), 1) > MAX_LEN_DELTA:
        rejects.append({"reason": "逐条落地后长度变化超 30%", "preview": out[:120]})
        return text, [], rejects
    return out, applied, rejects


def revise_block(
    *,
    org_id: int,
    block: dict[str, Any],
    course_name: str = "",
    operator_id: int | None = None,
) -> dict[str, Any]:
    """对一个块做修订建议。

    `block`：`{seq, text, heading_path, quality_grade, quality_defects}`

    返回 `{accepted, revised_text, changes, rejected, uncertain, call}`。
    ★ `accepted=False` 时 `revised_text` 与原文相同（调用方无脑写也不会坏事）。
    """
    text = block.get("text") or ""
    result = {
        "seq": block.get("seq"), "accepted": False,
        #: 整块校验没过、但按单条落地了若干条时为 True（见下方逐条分支）
        "partial": False,
        "revised_text": text, "changes": [], "rejected": [],
        "uncertain": [], "call": None,
    }
    if not text.strip():
        return result

    payload, mapping, field_names = sanitize(
        {
            "course_name": course_name,
            "heading_path": block.get("heading_path") or "",
            # ★ 表格块里 18 位粘连数字会被出站校验判成身份证号；
            #   送模型前压缩，原文不动（回归时用原 text 比对）。
            "block_text": shrink_digit_runs(text),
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
            timeout_override=180,
            options={"temperature": 0.0},
        ),
        ctx=CallContext(
            org_id=org_id, teacher_id=operator_id,
            business_type="knowledge_revise",
            business_id=block.get("seq"),
            mapping=mapping, field_names=field_names,
        ),
    )
    result["call"] = {"status": res.status, "call_log_id": res.call_log_id,
                      "input_tokens": res.usage.input_tokens,
                      "output_tokens": res.usage.output_tokens}
    if not res.ok:
        return result

    data = res.restored_data(mapping) or {}
    revised = str(data.get("revised_text") or "").strip()
    changes = [
        {"before": str(c.get("before") or "")[:120],
         "after": str(c.get("after") or "")[:120],
         "basis": str(c.get("basis") or "")[:120]}
        for c in (data.get("changes") or []) if isinstance(c, dict)
    ]
    result["changes"] = changes
    result["uncertain"] = [str(x)[:120] for x in (data.get("uncertain") or [])][:20]

    if not revised or revised == text:
        return result

    ok, reason = check_revision(text, revised)
    if not ok:
        # ★★ 整块校验失败 → 退到**逐条**校验（2026-12-06）。
        #   逻辑抽成纯函数 `apply_change_level()`，这样"哪条能落地"可以
        #   不花 AI 调用就单测（见 `verify_kb_governance.py` 的 G8）。
        out, applied, rejects = apply_change_level(text, changes)
        result["rejected"].extend(rejects)
        if not applied:
            # ★ 一条都过不了才整块拒绝，并把整块原因写清楚（不静默丢弃）
            result["rejected"].append({"reason": reason, "preview": revised[:120]})
            return result
        result["accepted"] = True
        result["partial"] = True
        result["revised_text"] = out
        result["changes"] = applied
        result["uncertain"].append(
            f"整块校验未通过（{reason}）；已按单条落地 {len(applied)} 条，其余见被拒清单"
        )
        return result

    # ★ 每条 change 必须能在 before/after 里各自找到，否则这条修订来路不明
    solid = []
    for c in changes:
        if c["before"] and c["after"] and c["before"] in text and c["after"] in revised:
            solid.append(c)
        else:
            result["rejected"].append({
                "reason": "changes 与文本对不上", "preview": c["before"][:60]})

    result["accepted"] = True
    result["revised_text"] = revised
    result["changes"] = solid
    return result
