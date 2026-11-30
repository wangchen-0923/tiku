"""填空等价判定（`fill_blank_equiv`）：学生答案 vs 标准答案 → 语义是否等价。

★★ 本模块只产出**一条带置信度的判定**，不直接落分、不写统计。

   判分主链（`grading.judge`）是纯规则函数，走完「精确→归一化→同义词→
   模糊」四步后，相似度落在 `fuzzy_review`~`fuzzy_accept` 的存疑区间时
   规则拿不准。本模块就是给那一窄条区间补一次**语义等价**判断：

     · 规则比的是字面，这里比的是语义（0.5 ≡ 1/2、屈服极限 ≡ ReL）
     · 拿不准返回 `equivalent=null`，绝不硬猜
     · `confidence` 如实给，由编排层的 `ai_min_confidence` 闸门决定
       「直接改分」还是「转 NEEDS_REVIEW」

   落分、状态流转、审计全部在 `apps.grading.services.FillBlankEquivService`。

═══════════════════════════════════════════════════════════════════
 三件本模块**故意不做**的事
═══════════════════════════════════════════════════════════════════

 ① **不做字面比对**：那是 `judge.py` 的职责，重复做只会与规则口径分叉。
 ② **不改分**：等价与否是事实判断，给不给分是教学决策（含闸门与复核）。
 ③ **不绕过闸门**：低置信度不是「失败」，是一条有效返回，交编排层转人工。
"""
from __future__ import annotations

import logging
from typing import Any

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import (
    AIOrchestrator,
    AIResult,
    CallContext,
    forget_idempotent,
)
from apps.ai.prompts import load_template, scene_key
from apps.ai.selectors import PromptTemplateSelector

logger = logging.getLogger(__name__)

TASK = AITask.FILL_BLANK_EQUIV

#: 模板 key 走 `scene_key()` 统一命名（与库里 seed 的基线一致）。
#: ★ 与 error_tag 的历史 key「judge_error_tag.v1」不同，新场景不留旧命名。
PROMPT_KEY = scene_key(TASK.value)

MAX_STEM_CHARS = 800
MAX_STD_CHARS = 400
MAX_STUDENT_CHARS = 300

#: 返回状态（沿用与 error_tag 一致的语义：状态直通，调用方不重新发明）
STATUS_OK = "OK"                # 判出来了，equivalent 是 bool
STATUS_UNSURE = "UNSURE"        # 模型自述判不出来（equivalent=null）——有效返回
STATUS_UNKNOWN = "UNKNOWN"      # 输出不合法（equivalent 非 bool/null）
STATUS_FAILED = "FAILED"        # 调用失败/限流/输出不合 schema

#: 输出结构。★ `equivalent` 是 `["boolean","null"]`：
#:   null 是**最重要的合法值**——把拿不准的硬判成等价会让学生白得分。
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["equivalent"],
    "properties": {
        "equivalent": {"type": ["boolean", "null"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"},
    },
}


def judge(
    *,
    org_id: int,
    question_type: str,
    stem: str,
    standard_answers: list[str],
    student_answer: str,
    course_code: str = "",
    grade_band: str = "",
    score_result_id: int | None = None,
    operator_id: int | None = None,
    max_cost_yuan: float | None = None,
) -> dict[str, Any]:
    """判一次填空等价。

    ★ **不抛普通业务异常**：余额不足等 `ZfError` 原样上抛（视图转 402），
      其余失败收进 `status`，调用方按状态决定是否改分。

    ★ 幂等键用 `score_result_id` + 本次判等所针对的学生答案摘要。
      与错因判定不同，这里可能「重批后答案变了再判」，所以幂等键里带上
      答案摘要——否则同一题换了作答仍命中旧结论（见 orchestrator 的
      幂等语义）。
    """
    import hashlib

    stds = [str(x or "").strip() for x in (standard_answers or []) if str(x or "").strip()]
    student = str(student_answer or "").strip()
    if not stds or not student:
        return _result(STATUS_UNSURE, note="标准答案或学生答案为空，机器判不了等价")

    # ── ① 脱敏（第一重强制）──
    payload, mapping, field_names = sanitize(
        {
            "question_type": str(question_type or "")[:30],
            "course_code": str(course_code or "")[:20],
            "stem": str(stem or "")[:MAX_STEM_CHARS],
            "standard_answers": [s[:MAX_STD_CHARS] for s in stds],
            "student_answer": student[:MAX_STUDENT_CHARS],
        },
        org_id=org_id,
        grade_band=grade_band,
        persist_mapping=False,
    )

    # ── ② 提示词模板（唯一事实源，不回落内置常量）──
    tpl = PromptTemplateSelector.get_active(
        org_id, task=TASK.value, grade_band=grade_band or "")
    if tpl is None:
        # ★ 题目没写 grade_band（空串）时，get_active 的「学段精确」档
        #   只能命中 grade_band='' 的模板；而 seed 出来的模板带
        #   SECONDARY_VOCATIONAL，于是落空。按 key 再取一次——
        #   load_template 只按 key+status+org 过滤，不带学段，能取到正式模板。
        #   这不是「静默降级」：拿到的仍是模板表里的 prompt，不落代码。
        tpl = load_template(PROMPT_KEY, org_id=org_id)
    if tpl is None:
        # 模板缺失是配置问题，必须显式失败，不能静默用内置 prompt 兜底
        # （README 铁律：prompt 存表不落代码）。
        logger.error(
            "填空判等缺少生效模板 org=%s task=%s key=%s",
            org_id, TASK.value, PROMPT_KEY)
        return _result(
            STATUS_FAILED,
            error=f"缺少提示词模板 {PROMPT_KEY}，请先运行 seed_prompt_templates",
        )
    template_key = getattr(tpl, "key", "") or PROMPT_KEY
    system_prompt = (getattr(tpl, "system_prompt", "") or "").strip()
    prompt_version = getattr(tpl, "version", None)

    # ── ③ 幂等键（含答案摘要，重批换答案后不复用旧结论）──
    idem = ""
    if score_result_id:
        digest = hashlib.sha1(
            ("|".join(stds) + "||" + student).encode("utf-8")
        ).hexdigest()[:10]
        idem = f"{TASK.value}:{int(score_result_id)}-{digest}:{prompt_version or 0}"

    req = AIRequest(
        task=TASK.value,
        prompt_template_key=template_key,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        idempotency_key=idem,
        output_schema=OUTPUT_SCHEMA,
        max_cost_yuan=max_cost_yuan,
        # ★ 稳定优先：等价判定要可复现（论文证据：LLM 重复运行会变分）。
        options={"temperature": 0.1},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type="score_result" if score_result_id else None,
        business_id=score_result_id,
        system_prompt=system_prompt,
        prompt_version=prompt_version,
        mapping=mapping,
        field_names=field_names,
    )

    try:
        result: AIResult = AIOrchestrator.invoke(req, ctx=ctx)
    except Exception as exc:  # noqa: BLE001
        from apps.common.exceptions import ZfError

        if isinstance(exc, ZfError):
            raise
        logger.exception(
            "填空判等调用异常 org=%s score_result=%s", org_id, score_result_id)
        return _result(
            STATUS_FAILED,
            error=f"{type(exc).__name__}: {exc}"[:200],
            meta={"prompt_template": template_key, "prompt_version": prompt_version},
        )

    base = {
        "call_log_id": result.call_log_id,
        "provider": result.provider,
        "model": result.model,
        "prompt_template": template_key,
        "prompt_version": prompt_version,
        "cost_yuan": float(result.cost_yuan or 0.0),
        "degraded_from": list(result.degraded_from or []),
        "latency_ms": result.latency_ms,
        "from_cache": bool(getattr(result, "from_cache", False)),
    }

    from apps.ai.orchestrator import STATUS_SUCCESS

    if result.status != STATUS_SUCCESS:
        reason = result.error_message or result.reject_reason or result.status
        logger.warning(
            "填空判等失败 org=%s score_result=%s status=%s: %s",
            org_id, score_result_id, result.status, reason)
        return _result(STATUS_FAILED, error=reason[:200], meta=base)

    data = result.data or {}
    raw = data.get("equivalent", "__MISSING__")
    conf = _as_confidence(data.get("confidence"))

    if raw is None or (isinstance(raw, str) and raw.strip().lower() in ("null", "none", "")):
        # 模型明确说判不出来——这是**有效返回**，不重试、不清幂等。
        return _result(
            STATUS_UNSURE, confidence=conf,
            note=str(data.get("reason") or "")[:200], meta=base)

    equivalent = _as_bool(raw)
    if equivalent is None:
        # 输出不合 schema（给了无法判定的值）——业务层拒收。
        # 清掉幂等，避免「重试」永远命中同一份坏输出。
        forget_idempotent(req)
        logger.warning(
            "填空判等返回非法 equivalent org=%s score_result=%s raw=%.60r",
            org_id, score_result_id, raw)
        return _result(
            STATUS_UNKNOWN, confidence=conf,
            error=f"模型返回的 equivalent 无法判定真假：{raw!r}"[:200], meta=base)

    return _result(
        STATUS_OK, equivalent=equivalent, confidence=conf,
        note=str(data.get("reason") or "")[:200], meta=base)


def _as_bool(raw: Any) -> bool | None:
    """把等价结论收敛成布尔，无法判定时返回 None（调用方拒收）。

    ★ 不是静默兜底：只有**明确**的真假表达才转换——
      · 真：`True` / 1 / "true" / "1" / "yes" / "是"
      · 假：`False` / 0 / "false" / "0" / "no" / "否"
      echo 桩对 boolean schema 会回 0/1，部分模型爱回字符串 "true"；
      这些是同一语义的常见写法，收进布尔后再进闸门。
      其余（含 null，已在调用方单独处理）一律 None → 业务层拒收。
    """
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw == 1:
            return True
        if raw == 0:
            return False
        return None
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s in ("true", "1", "yes", "y", "是"):
            return True
        if s in ("false", "0", "no", "n", "否"):
            return False
    return None


def _as_confidence(raw: Any) -> float | None:
    """置信度收敛到 [0,1]。`None` 表示模型没给（不等于 0）。"""
    if raw is None:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, v))


def _result(
    status: str,
    *,
    equivalent: bool | None = None,
    confidence: float | None = None,
    note: str = "",
    error: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一返回结构——字段一次给全，调用方不必按状态分支取值。"""
    m = meta or {}
    return {
        "status": status,
        "equivalent": equivalent,
        "confidence": confidence,
        "reason": note[:200],
        "error": error,
        "call_log_id": m.get("call_log_id"),
        "provider": m.get("provider", ""),
        "model": m.get("model", ""),
        "prompt_template": m.get("prompt_template", ""),
        "prompt_version": m.get("prompt_version"),
        "cost_yuan": float(m.get("cost_yuan") or 0.0),
        "degraded_from": list(m.get("degraded_from") or []),
        "latency_ms": m.get("latency_ms"),
        "from_cache": bool(m.get("from_cache", False)),
    }
