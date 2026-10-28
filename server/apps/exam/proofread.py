"""真题 OCR 校对（P1-1 / P1-2）· 业务实现。

★★ 这个模块只做一件事：指出「哪几个字认错了」，**不碰字段本身**。

   产出是候选 + 字级差异，老师逐条采纳。`apply()` 才写库，
   且必须带审计与 `ai_applied.before`。

★ 五条不能让步的口径（§18.7 已拍板，改这里之前先读）：

  1. **不就地改字段** —— 真题的硬约束是「原样照录，改写过就不能算命题规范」
     （`exam/models.py` 的 `stem_text`）。AI 就地改 = 拿 AI 措辞污染
     ground truth，而且污染后**看不出来**（改的正是形近字）。
  2. **字形级与内容级分开** —— `GLYPH` 可批量采纳，`CONTENT` 永远逐条。
     因为「AI 说公式方向反了」本身可能就是错的。
  3. **数字 / 单位 / 运算符是黑名单** —— AI 动了这些 token，整条建议**丢弃**，
     连弹都不弹给老师。一条「45 钢」被改成「46 钢」的建议，
     比十条漏纠更伤信任。
  4. **只送当前字段**（截 2000 字），不送整卷。
  5. **失败不阻塞录入** —— 写 `AI_PROOFREAD_UNAVAILABLE: {why}`，
     题照常存。校对是附加信号，不是门禁。

★★ 坐标是怎么算出来的（这里最容易写出「不报错的错」）：

  送出去的是**脱敏后**的文本（`sanitize` 会把校名/人名换成等长不定的 token），
  所以模型返回的 `start/end` 是**脱敏文本**的偏移，**不是**原文的偏移。

  若直接拿它去切原文，轻则整片错位、重则切出半句话 —— 而两者都只是
  「差异高亮位置怪怪的」，没有任何异常。

  所以这里刻意**不用模型的偏移去切原文**：
    · `before` 一律从**脱敏文本**的 `[start,end)` 取（不信模型复述的原文）
    · 再 `restore()` 还原成明文
    · 最后在原文里**按游标顺序 `find`** 定位（span 有序不重叠，游标单调向前）
    · 找不到就丢弃并计数（`dropped.unlocated`）
  「找不到就丢」是这里的正确行为：丢一条建议只是少帮一次忙，
  错位地应用一条建议是改坏原文。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import (
    STATUS_SUCCESS,
    AIOrchestrator,
    AIResult,
    CallContext,
)
from apps.ai.prompts import scene_key
from apps.common.exceptions import ErrorCode, ZfError

logger = logging.getLogger(__name__)

TASK = AITask.PROOFREAD_OCR

#: 只送这么长。整卷批量是 P1-3 的异步任务，不在这里顺手做。
MAX_CHARS = 2000

#: 单次最多接受多少条建议。★ 上限不是省钱，是**防脏输出**：
#: 模型跑飞时会给几十条，一条条弹给老师等于让这个功能不可用。
MAX_SPANS = 40

#: 字段规格：`field` → (中文名, 读取器, 写入器名)。
#:
#: ★ 选项用 `option:<label>` 表示（`option:A`），不是下标：
#:   下标会随「老师删掉一个空选项」整体平移，而 label 是卷面上的字。
SIMPLE_FIELDS: dict[str, str] = {
    "stem": "题干",
    "answer": "答案",
    "analysis": "解析",
}

OPTION_PREFIX = "option:"

#: 受保护的 token（数字、单位、运算符、LaTeX 公式）。
#:
#: ★★ 判定方式是「**这份 token 序列变了没有**」，不是「有没有出现」：
#:   一条合法的字形纠正（「公\n差」→「公差」）里当然也有数字/符号，
#:   只要它们**一字未动**就放行；只要有一个 token 变了，整条拒绝。
_PROTECTED_RE = re.compile(
    r"""
      \$[^$]{1,200}\$                     # LaTeX 行内公式整体
    | \d+(?:\.\d+)?(?:[eE][+-]?\d+)?      # 数字（含小数、科学计数）
    | ± | × | ÷ | ≤ | ≥ | ≠ | ≈ | ∕
    | [=<>+\-*/^%]                        # 运算符
    | ° | ℃ | ‰
    | (?:mm|cm|dm|km|kg|mg|MPa|kPa|Pa|kN|Hz|mL|kW|r/min|min|N·m|N)
    """,
    re.VERBOSE,
)


# ══════════════════════════════════════════════════════════════
#  字段读写
# ══════════════════════════════════════════════════════════════


def parse_field(field: str) -> tuple[str, str | None]:
    """把 `stem` / `option:A` 拆成 (字段名, 选项 label)。"""
    f = str(field or "").strip()
    if f in SIMPLE_FIELDS:
        return f, None
    if f.startswith(OPTION_PREFIX):
        label = f[len(OPTION_PREFIX):].strip()
        if not label:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="选项字段要写成 `option:A` 这种形式（冒号后是选项字母）",
            )
        return "option", label
    raise ZfError(
        ErrorCode.COMMON_VALIDATION_ERROR,
        detail=(
            f"不支持校对的字段 {f!r}；"
            f"可选 {sorted(SIMPLE_FIELDS)} 或 `option:<字母>`"
        ),
    )


def field_label(field: str) -> str:
    name, label = parse_field(field)
    if name == "option":
        return f"选项 {label}"
    return SIMPLE_FIELDS[name]


def read_field(item, field: str) -> str:
    """取字段当前文本。取不到（选项不存在）→ 400，不是返回空串。

    ★ 返回空串会让上游一路走到「没有可校对的内容」，
      而真正的原因是「这个选项根本没有」——两件事要分开报。
    """
    name, label = parse_field(field)
    if name == "option":
        for row in (item.options or []):
            if isinstance(row, dict) and str(row.get("label", "")) == label:
                return str(row.get("text") or "")
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"这道题没有选项 {label}",
        )
    return str(getattr(item, f"{name}_text", "") or "")


def write_field(item, field: str, text: str) -> None:
    """把校好的文本写回字段（**不 save**，由 service 在事务里落库）。"""
    name, label = parse_field(field)
    if name == "option":
        rows = [dict(r) if isinstance(r, dict) else r for r in (item.options or [])]
        for row in rows:
            if isinstance(row, dict) and str(row.get("label", "")) == label:
                row["text"] = text
                item.options = rows
                return
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"这道题没有选项 {label}",
        )
    setattr(item, f"{name}_text", text)


# ══════════════════════════════════════════════════════════════
#  黑名单与定位
# ══════════════════════════════════════════════════════════════


def protected_tokens(text: str) -> tuple[str, ...]:
    """取出文本里所有受保护 token（保序）。"""
    return tuple(m.group(0) for m in _PROTECTED_RE.finditer(text or ""))


def touches_protected(before: str, after: str) -> bool:
    """这条建议有没有动到「数字 / 单位 / 运算符」。

    ★ 判据是**序列不等**，不是「出现了吗」：
      两者都含 `45` 时序列相同 → 没动；`45` 变 `46` → 序列不同 → 动过。
    """
    return protected_tokens(before) != protected_tokens(after)


def _locate(text: str, needle: str, cursor: int) -> int:
    """在 `text[cursor:]` 里找 `needle`，返回绝对下标；找不到返回 -1。"""
    if not needle:
        return -1
    idx = text.find(needle, cursor)
    return idx


# ══════════════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════════════


def _output_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["spans"],
        "properties": {
            "spans": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["start", "end", "before", "after", "kind"],
                    "properties": {
                        "start": {"type": "integer"},
                        "end": {"type": "integer"},
                        "before": {"type": "string"},
                        "after": {"type": "string"},
                        "kind": {"type": "string", "enum": ["GLYPH", "CONTENT"]},
                        "reason": {"type": "string"},
                        "confidence": {"type": "number"},
                    },
                },
            },
        },
    }


def _clamp01(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, f))


def proofread(
    *,
    org_id: int,
    item,
    field: str,
    operator_id: int | None = None,
) -> dict[str, Any]:
    """对某一道题的某个字段做一次校对。**不写字段**，只返回候选。

    ★ 返回体的形状是给前端直接用的：`text` + `spans`（偏移指向 `text`），
      前端只负责画差异，不需要再算任何坐标。
    """
    from apps.ai.masking import restore

    name, _label = parse_field(field)
    label = field_label(field)
    raw = read_field(item, field)

    if not raw.strip():
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"{label}还是空的，没有可校对的内容",
        )

    truncated = len(raw) > MAX_CHARS
    text = raw[:MAX_CHARS] if truncated else raw

    payload, mapping, field_names = sanitize(
        {
            "text": text,
            "field": field,
            "field_label": label,
            # ★ 用 `course_name` 而不是 `subject`：`{{subject}}` 由模板行的
            #   `subject` 字段供给（平台模板恒为空串），课程名只能走 payload。
            "course_name": getattr(getattr(item.paper, "course", None), "name", "") or "",
            "truncated": truncated,
        },
        org_id=org_id,
        # ★ 不落 `pii_mapping` 表：这次调用是「校对一段文本」，
        #   还原只在本次请求内进行（`restore()` 用内存里的 mapping），
        #   没有任何跨请求回看的需要。落库等于给每个字都留一条痕迹。
        persist_mapping=False,
    )

    req = AIRequest(
        task=TASK,
        prompt_template_key=scene_key(TASK),
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        output_schema=_output_schema(),
        # ★ 不传幂等键：校对是「点一次看一次」，老师觉得结果怪会再点一次；
        #   带幂等键会让「重新校对」永远拿回第一次的结果（与解析同一个坑）。
        options={"temperature": 0.0},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type="exam_item",
        business_id=item.id,
        mapping=mapping,
        field_names=field_names,
    )

    result: AIResult = AIOrchestrator.invoke(req, ctx=ctx)

    base: dict[str, Any] = {
        "item_id": item.id,
        "field": field,
        "field_label": label,
        "text": text,
        "truncated": truncated,
        "spans": [],
        "counts": {"glyph": 0, "content": 0},
        "dropped": {"invalid": 0, "protected": 0, "unlocated": 0, "overflow": 0},
        "status": "OK",
        "call_log_id": result.call_log_id,
        "provider": result.provider,
        "model": result.model,
        "prompt_version": ctx.prompt_version,
        "tokens": {
            "input": result.usage.input_tokens,
            "output": result.usage.output_tokens,
        },
        "cost_yuan": float(result.cost_yuan or 0.0),
        "latency_ms": result.latency_ms,
        "retries": result.retries,
        "degraded_from": list(result.degraded_from or []),
        "warnings": [],
    }

    if result.status != STATUS_SUCCESS:
        # ★ 失败不阻塞录入：`status=UNAVAILABLE` + 一句人话原因。
        #   前端据此在面板上写「本次校对不可用」，而不是弹一个红叉。
        why = result.error_message or result.reject_reason or result.status
        base["status"] = "UNAVAILABLE"
        base["error"] = str(why)
        base["warnings"].append(f"AI_PROOFREAD_UNAVAILABLE: {why}")
        return base

    data = result.data or {}
    rows = data.get("spans")
    if not isinstance(rows, list):
        rows = []

    masked_text = str((payload.data or {}).get("text") or "")
    spans: list[dict[str, Any]] = []
    dropped = base["dropped"]
    cursor = 0

    for row in rows:
        if len(spans) >= MAX_SPANS:
            dropped["overflow"] += 1
            continue
        if not isinstance(row, dict):
            dropped["invalid"] += 1
            continue
        try:
            start = int(row.get("start"))
            end = int(row.get("end"))
        except (TypeError, ValueError):
            dropped["invalid"] += 1
            continue
        if not (0 <= start < end <= len(masked_text)):
            dropped["invalid"] += 1
            continue

        # ★ before 从**脱敏文本**取，不信模型复述的原文：
        #   模型改写 `before` 会让整片差异错位，而这种错位不报错。
        before_masked = masked_text[start:end]
        before = restore(before_masked, mapping)
        after = restore(str(row.get("after") or ""), mapping)

        if before == after:
            dropped["invalid"] += 1
            continue
        if touches_protected(before, after):
            # ★ 动了数字/单位/运算符 → 整条丢弃，连弹都不弹。
            logger.warning(
                "校对建议被动拒绝（动了受保护 token）stem=%s before=%r after=%r",
                item.id, before[:40], after[:40],
            )
            dropped["protected"] += 1
            continue

        idx = _locate(text, before, cursor)
        if idx < 0:
            # ★ 找不到就丢：见模块头「坐标是怎么算出来的」。
            dropped["unlocated"] += 1
            continue

        cursor = idx + len(before)
        kind = str(row.get("kind") or "").upper()
        if kind not in ("GLYPH", "CONTENT"):
            # 认不出的枚举 → 按 CONTENT 处理（更保守：逐条人工确认）。
            kind = "CONTENT"
        spans.append({
            "start": idx,
            "end": idx + len(before),
            "before": before,
            "after": after,
            "kind": kind,
            "reason": str(row.get("reason") or "")[:200],
            "confidence": _clamp01(row.get("confidence")),
        })

    base["spans"] = spans
    base["counts"] = {
        "glyph": sum(1 for s in spans if s["kind"] == "GLYPH"),
        "content": sum(1 for s in spans if s["kind"] == "CONTENT"),
    }
    if not spans and any(dropped.values()):
        # ★ 有建议但全被丢弃时，必须说清为什么 —— 否则老师看到的是
        #   「什么都没发现」，而实际是「发现了但都被安全阀拦了」。
        base["warnings"].append(
            "AI_PROOFREAD_ALL_DROPPED: "
            + " / ".join(f"{k}={v}" for k, v in dropped.items() if v)
        )
    return base


# ══════════════════════════════════════════════════════════════
#  采纳
# ══════════════════════════════════════════════════════════════


def build_applied_text(text: str, spans: list[dict[str, Any]]) -> str:
    """按偏移把若干条建议应用上去。

    ★ 从后往前拼：前面的偏移不会影响后面的位置。
      从前向后拼必须每次重算偏移，而重算是这个函数最容易写错的地方。

    ★★ 写之前先过两道闸门，**都不许跳过**：

      1. `before` 必须与当前文本 `[start,end)` 逐字一致。
         老师在校对之后又手改了题干时，偏移已经整体失效；
         照着旧偏移写下去会改在段落里**另一个位置**，
         而改的正好是形近字 —— 界面上完全看不出错。
      2. 不许动数字 / 单位 / 运算符。`proofread()` 已经拦过一次，
         这里再拦一次：不信「前端只会回传校对接口给的那几条」。
         前端有 bug 时，数字被静默改掉是没人能发现的。
    """
    for i, s in enumerate(spans):
        start, end = int(s["start"]), int(s["end"])
        if not (0 <= start <= end <= len(text)):
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"第 {i + 1} 条建议的字符偏移超出文本范围，请重新校对",
            )
        before = str(s.get("before") or "")
        if before and text[start:end] != before:
            raise ZfError(
                ErrorCode.EXAM_ITEM_AI_STALE,
                detail=(
                    f"第 {i + 1} 条建议对不上原文"
                    f"（期望「{before[:20]}」，实际「{text[start:end][:20]}」）；"
                    "这段文字在校对之后被改过了，请重新校对"
                ),
            )
        if touches_protected(before or text[start:end], str(s.get("after") or "")):
            raise ZfError(
                ErrorCode.EXAM_ITEM_AI_PROTECTED,
                detail=(
                    f"第 {i + 1} 条建议改动了数字/单位/运算符"
                    f"（「{before[:20]}」→「{str(s.get('after'))[:20]}」），已拦下"
                ),
            )

    out = text
    for s in sorted(spans, key=lambda x: int(x["start"]), reverse=True):
        start, end = int(s["start"]), int(s["end"])
        out = out[:start] + str(s["after"]) + out[end:]
    return out


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
