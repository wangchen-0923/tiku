"""主观题评分建议（`subjective_score_suggest`）：逐评分点给「建议分 + 置信度 + 理由」。

★★ 本模块只产出**建议**，一个分数都不落库、不改状态。

   判分主链对主观题的结论是 `grade_objective()` 返回 `None`（交人工），
   这是刻意的设计选择。本模块不推翻它，而是在教师**动手之前**先给一份
   「逐点建议 + 依据」，把「从零想起」变成「审核 + 微调」。

   落库、状态流转、审计全部在
   `apps.grading.services.SubjectiveScoreService`，且只写
   `ScoreResult.score_points["ai_suggest"]` 这一个独立键。

═══════════════════════════════════════════════════════════════════
 四件本模块**故意不做**的事
═══════════════════════════════════════════════════════════════════

 ① **不写 `score_points["subs"]`**：`subs` 是「已确认的小问得分」，
    学情报表（`analytics/item_analysis`）与统计（`selectors._sub_scores_of`）
    都无条件把它当真分读。把 AI 猜的分写进去，学生会凭空得到得分率。
 ② **不改 `score` / `state` / `method`**：主观题永不自动落分。
 ③ **不自己算总分**：模型给的总分会被丢弃，一律由各点之和派生。
    否则「AI 说 7 分、逐点加起来 8 分」时教师不知道该信哪个。
 ④ **不做越界截断**：单点超过该点满分属于模型错误，服务层会把该点
    标为不可用并说明；悄悄截到满分等于把错误输出伪装成合法建议。
"""
from __future__ import annotations

import hashlib
import logging
from decimal import Decimal, InvalidOperation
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

TASK = AITask.SUBJECTIVE_SCORE_SUGGEST
PROMPT_KEY = scene_key(TASK.value)

MAX_STEM_CHARS = 2000
MAX_ANSWER_CHARS = 1200
MAX_STUDENT_CHARS = 3000
MAX_POINTS = 12

STATUS_OK = "OK"                # 至少有一个评分点给出了建议
STATUS_UNSURE = "UNSURE"        # 模型自述判不了（全是 null）
STATUS_PARTIAL = "PARTIAL"      # 部分点越界/编号不存在，已剔除并注明
STATUS_UNKNOWN = "UNKNOWN"      # 输出结构不合法（无法解析出建议）
STATUS_FAILED = "FAILED"        # 调用失败/限流/缺模板

#: 输出结构。★ `suggest` 允许 null：看不清、超范围时宁可说不知道。
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["subs", "confidence"],
    "properties": {
        "subs": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["no", "suggest"],
                "properties": {
                    "no": {"type": "integer"},
                    "suggest": {"type": ["number", "null"]},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "reason": {"type": "string"},
                    "error_point": {"type": "string"},
                },
            },
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "summary": {"type": "string"},
    },
}


def judge(
    *,
    org_id: int,
    question_type: str,
    stem: str,
    max_score: str,
    score_points: list[dict[str, Any]],
    student_answer: str,
    images: list[str] | None = None,
    course_code: str = "",
    grade_band: str = "",
    score_result_id: int | None = None,
    operator_id: int | None = None,
    max_cost_yuan: float | None = None,
    routes: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """给一份主观题作答出一组**逐评分点建议分**。

    `score_points` 每项：`{"no": int, "qtype": str, "max": str,
    "answer_text": str, "stem_text": str}`（由 `GradingService._item_subs()`
    派生，**不在这里另写取法**）。

    `routes`：双评/仲裁时**显式指定**的候选 `(provider, model)`。
      ★ 为空时按任务路由表选（单评，既有行为）。
      ★ 给定时 `respect_route_model=True`——否则机构自带 Key 的
        `cred.model` 会把两条路由塌缩成同一个模型，双评**静默退化为单评**。

    ★ **不抛普通业务异常**：余额不足等 `ZfError` 原样上抛（视图转 402），
      其余失败收进 `status`。

    ★ 幂等键含「作答摘要 + 各点满分」：重批换了作答、或改了配分，
      都必须重新建议，不能命中旧结论。
      ★★ 双评的两次调用幂等键必须**不同**，否则第二次直接命中第一次的
        缓存，两次拿到同一份输出——「双评」变成了「读了一遍缓存」。
        所以 `routes` 非空时把模型名并进摘要。
    """
    pts: list[dict[str, Any]] = []
    for p in (score_points or [])[:MAX_POINTS]:
        try:
            no = int(p.get("no") or 0)
        except (TypeError, ValueError):
            continue
        if no <= 0:
            continue
        pts.append({
            "no": no,
            "qtype": str(p.get("qtype") or "")[:30],
            "max": str(p.get("max") or "0")[:12],
            "answer_text": str(p.get("answer_text") or "")[:MAX_ANSWER_CHARS],
            "stem_text": str(p.get("stem_text") or "")[:600],
        })
    if not pts:
        return _result(STATUS_FAILED, error="没有可用的评分点，无法给建议")

    student = str(student_answer or "").strip()
    if not student and not images:
        # 没作答也没卷面图：给不出建议，但这是**正常结论**（学生交白卷），
        # 不是失败——调用方按 UNSURE 处理，不重试。
        return _result(STATUS_UNSURE, note="学生未作答且无卷面图，无从建议")

    # ── ① 脱敏（第一重强制）──
    payload, mapping, field_names = sanitize(
        {
            "question_type": str(question_type or "")[:30],
            "course_code": str(course_code or "")[:20],
            "stem": str(stem or "")[:MAX_STEM_CHARS],
            "max_score": str(max_score or "0")[:12],
            "score_points": [
                {
                    "no": p["no"],
                    "qtype": p["qtype"],
                    "max": p["max"],
                    "answer": p["answer_text"],
                }
                for p in pts
            ],
            "student_answer": student[:MAX_STUDENT_CHARS],
        },
        org_id=org_id,
        grade_band=grade_band,
        images=list(images or []),
        persist_mapping=False,
    )

    # ── ② 提示词模板（唯一事实源，不回落内置常量）──
    tpl = PromptTemplateSelector.get_active(
        org_id, task=TASK.value, grade_band=grade_band or "")
    if tpl is None:
        # 与 fill_blank_equiv 同一处理：题目 grade_band 为空时
        # `get_active` 的学段精确档会落空，按 key 再取一次。
        # 拿到的仍是**模板表里的 prompt**，不是代码里的常量。
        tpl = load_template(PROMPT_KEY, org_id=org_id)
    if tpl is None:
        logger.error(
            "主观题建议分缺少生效模板 org=%s task=%s key=%s",
            org_id, TASK.value, PROMPT_KEY)
        return _result(
            STATUS_FAILED,
            error=f"缺少提示词模板 {PROMPT_KEY}，请先运行 seed_prompt_templates",
        )
    template_key = getattr(tpl, "key", "") or PROMPT_KEY
    system_prompt = (getattr(tpl, "system_prompt", "") or "").strip()
    prompt_version = getattr(tpl, "version", None)

    # ── ③ 幂等键（作答 + 配分 + 图摘要 + 本次模型）──
    idem = ""
    if score_result_id:
        tag = "|".join(f"{p}:{m}" for p, m in (routes or []))
        digest = hashlib.sha1(
            (
                student
                + "||" + "|".join(f"{p['no']}:{p['max']}" for p in pts)
                + "||" + "|".join(images or [])
                + "||" + tag
            ).encode("utf-8")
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
        # ★ 建议分要稳定：同一份卷子点两次不该给出两套差异很大的建议。
        #   P2 的「重复运行一致性检测」也依赖这个值真的生效。
        options={"temperature": 0.1},
    )

    ctx_kwargs: dict[str, Any] = {
        "org_id": org_id,
        "teacher_id": operator_id,
        "business_type": "score_result" if score_result_id else None,
        "business_id": score_result_id,
        "system_prompt": system_prompt,
        "prompt_version": prompt_version,
        "mapping": mapping,
        "field_names": field_names,
    }
    if routes:
        from apps.ai.providers import ModelRoute

        ctx_kwargs["route_override"] = [
            ModelRoute(p, m, 2.0, 8.0) for p, m in routes
        ]
        # ★★ 关键：不让凭据里的 model 覆盖路由 model。
        #   不设这一位，机构自带 Key 时两条 route 会塌缩成同一个 model，
        #   两次输出完全一样，「双评」看起来在做，实际什么都没做。
        ctx_kwargs["respect_route_model"] = True
    ctx = CallContext(**ctx_kwargs)

    try:
        result: AIResult = AIOrchestrator.invoke(req, ctx=ctx)
    except Exception as exc:  # noqa: BLE001
        from apps.common.exceptions import ZfError

        if isinstance(exc, ZfError):
            raise
        logger.exception(
            "主观题建议分调用异常 org=%s score_result=%s",
            org_id, score_result_id)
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
            "主观题建议分失败 org=%s score_result=%s status=%s: %s",
            org_id, score_result_id, result.status, reason)
        return _result(STATUS_FAILED, error=reason[:200], meta=base)

    data = result.data or {}
    raw_subs = data.get("subs")
    if not isinstance(raw_subs, list):
        forget_idempotent(req)
        logger.warning(
            "主观题建议分返回的 subs 不是数组 org=%s score_result=%s",
            org_id, score_result_id)
        return _result(
            STATUS_UNKNOWN, error=f"模型返回的 subs 不是数组：{type(raw_subs).__name__}",
            meta=base)

    known = {p["no"]: p for p in pts}
    subs: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for item in raw_subs:
        if not isinstance(item, dict):
            continue
        try:
            no = int(item.get("no"))
        except (TypeError, ValueError):
            dropped.append({"no": None, "why": "no 不是整数"})
            continue
        if no not in known:
            # ★ 编号不存在必须剔除并留痕：模型多编一个评分点，
            #   若直接落库，教师会看到一道不存在的「第 5 问」。
            dropped.append({"no": no, "why": "评分点不存在"})
            continue
        sug = _as_decimal(item.get("suggest"))
        subs.append({
            "no": no,
            "suggest": None if sug is None else str(sug),
            "confidence": _as_confidence(item.get("confidence")),
            "reason": str(item.get("reason") or "")[:300],
            "error_point": str(item.get("error_point") or "")[:200],
        })

    if not subs:
        forget_idempotent(req)
        return _result(
            STATUS_UNKNOWN,
            error="模型未返回任何可用评分点",
            meta={**base, "dropped": dropped},
        )

    conf = _as_confidence(data.get("confidence"))
    return _result(
        STATUS_OK,
        subs=subs,
        dropped=dropped,
        confidence=conf,
        note=str(data.get("summary") or "")[:200],
        meta=base,
    )


def _as_decimal(raw: Any) -> Decimal | None:
    """把建议分收敛成十进制；无法解析或为负返回 None（调用方拒收该点）。

    ★ 明确区分「模型给了 0 分」与「模型说不知道」：
      前者是 `Decimal("0")`，后者是 `None`。把 null 当 0 落库，
      等于凭空给学生判了零分。
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    try:
        v = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if v < 0:
        return None
    return v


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
    subs: list[dict[str, Any]] | None = None,
    dropped: list[dict[str, Any]] | None = None,
    confidence: float | None = None,
    note: str = "",
    error: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一返回结构——字段一次给全，调用方不必按状态分支取值。"""
    m = meta or {}
    return {
        "status": status,
        "subs": list(subs or []),
        "dropped": list(dropped or []),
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
