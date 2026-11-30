"""卷面题块转录（`grading_crop_transcribe`）：精确裁切图 → 手写内容线索。

★★ 本模块只回答「学生写了什么」，**不判分、不改状态、不写统计**。

   87% 的评分错误来自转录失败（arXiv:2605.19043）而不是 rubric 误用。
   知否有模板毫米级坐标，能直接从 `SubjectiveCrop.asset_id` 取到精确题块图，
   所以这里不搞图像识别定位，只把图送给视觉模型做一次保守转录。

★★ 三条硬约束：

   ① 绝不改写作答写法（「70—80」不能润色成「70~80」）——等价判定是另一条链。
   ② 看不清返回 `transcription=null`，不根据标准答案猜测。
   ③ 提示词只从模板表取；缺模板显式失败，不落内置代码 prompt。

落库、状态、界面都在 `apps/grading/crop_vision.py` 与阅卷页调用方。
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

TASK = AITask.GRADING_CROP_TRANSCRIBE
PROMPT_KEY = scene_key(TASK.value)

MAX_STEM_CHARS = 800
MAX_STD_CHARS = 400
MAX_NOTE_CHARS = 200

STATUS_OK = "OK"
STATUS_UNSURE = "UNSURE"
STATUS_UNKNOWN = "UNKNOWN"
STATUS_FAILED = "FAILED"

#: `transcription` 允许 null —— 看不清时 null 是**正确答案**，不是调用失败。
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["transcription"],
    "properties": {
        "transcription": {"type": ["string", "null"]},
        "legible": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "note": {"type": "string"},
    },
}


def transcribe(
    *,
    org_id: int,
    images: list[str],
    stem: str,
    standard_answers: list[str] | None = None,
    question_type: str = "",
    course_code: str = "",
    grade_band: str = "",
    score_result_id: int | None = None,
    image_digest: str = "",
    operator_id: int | None = None,
    max_cost_yuan: float | None = None,
) -> dict[str, Any]:
    """转录一次题块图。不抛普通业务异常（余额不足等 ZfError 原样上抛）。"""
    import hashlib

    pics = [str(x) for x in (images or []) if str(x or "").strip()]
    if not pics:
        return _result(STATUS_FAILED, error="没有可识别的题块图")
    pics = pics[:3]   # 成本闸门：最多一题块 + 两页上下文

    stds = [str(x or "").strip() for x in (standard_answers or []) if str(x or "").strip()]
    payload, mapping, field_names = sanitize(
        {
            "question_type": str(question_type or "")[:30],
            "course_code": str(course_code or "")[:20],
            "stem": str(stem or "")[:MAX_STEM_CHARS],
            "standard_answers": [s[:MAX_STD_CHARS] for s in stds],
        },
        org_id=org_id,
        grade_band=grade_band,
        persist_mapping=False,
        # ★ 图像走 SanitizedPayload.images → provider 的 image_url parts。
        images=pics,
    )

    tpl = PromptTemplateSelector.get_active(
        org_id, task=TASK.value, grade_band=grade_band or "")
    if tpl is None:
        tpl = load_template(PROMPT_KEY, org_id=org_id)
    if tpl is None:
        logger.error(
            "卷面转录缺少生效模板 org=%s task=%s key=%s",
            org_id, TASK.value, PROMPT_KEY)
        return _result(
            STATUS_FAILED,
            error=f"缺少提示词模板 {PROMPT_KEY}，请先运行 seed_prompt_templates")
    template_key = getattr(tpl, "key", "") or PROMPT_KEY
    system_prompt = (getattr(tpl, "system_prompt", "") or "").strip()
    prompt_version = getattr(tpl, "version", None)

    idem = ""
    if score_result_id:
        digest = image_digest or hashlib.sha1(
            "|".join(pics).encode("utf-8")).hexdigest()[:12]
        idem = (f"{TASK.value}:{int(score_result_id)}-{digest}"
                f":{prompt_version or 0}")

    req = AIRequest(
        task=TASK.value,
        prompt_template_key=template_key,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        idempotency_key=idem,
        output_schema=OUTPUT_SCHEMA,
        max_cost_yuan=max_cost_yuan,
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
            "卷面转录调用异常 org=%s score_result=%s", org_id, score_result_id)
        return _result(STATUS_FAILED, error=f"{type(exc).__name__}: {exc}"[:200])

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
            "卷面转录失败 org=%s score_result=%s status=%s: %s",
            org_id, score_result_id, result.status, reason)
        return _result(STATUS_FAILED, error=reason[:200], meta=base)

    data = result.data or {}
    raw = data.get("transcription", "__MISSING__")
    if raw is None or (isinstance(raw, str)
                       and raw.strip().lower() in ("null", "none", "")):
        return _result(
            STATUS_UNSURE, confidence=_as_confidence(data.get("confidence")),
            note=str(data.get("note") or "")[:MAX_NOTE_CHARS], meta=base)
    if not isinstance(raw, str):
        forget_idempotent(req)
        return _result(
            STATUS_UNKNOWN,
            error=f"模型的 transcription 不是字符串：{raw!r}"[:200], meta=base)

    return _result(
        STATUS_OK,
        transcription=raw.strip()[:1000],
        legible=bool(data.get("legible", True)),
        confidence=_as_confidence(data.get("confidence")),
        note=str(data.get("note") or "")[:MAX_NOTE_CHARS],
        meta=base)


def _as_confidence(raw: Any) -> float | None:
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
    transcription: str | None = None,
    legible: bool = False,
    confidence: float | None = None,
    note: str = "",
    error: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    m = meta or {}
    return {
        "status": status,
        "transcription": transcription,
        "legible": legible,
        "confidence": confidence,
        "note": note[:MAX_NOTE_CHARS],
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
