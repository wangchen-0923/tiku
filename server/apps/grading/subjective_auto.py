# -*- coding: utf-8 -*-
"""主观题 AI 自动批改：**判定闸门** + 编排（2026-11-21）。

★★ 口径变化（推翻 P1 的一条边界）：
  P1 时主观题「AI 只给建议、永不落分」。现在改为
  **高置信直接落分（`AUTO_GRADED`），异常转人工（`NEEDS_REVIEW`）**。
  依据是用户口径：AI 批改的意义是解放老师；只给建议等于把 45 次判断
  原样还给老师。

★★★ 但「自动落分」是给学生发分，闸门必须硬：

  1. 机构开关 `org.ai_config.grading_auto.enabled`（默认 **关**）
  2. **强制双评**：`grading_dual.models` 少于 2 个 → 自动落分整体不可用，
     界面写明原因（**不退化单评硬上**）
  3. 题型白名单：`SHORT_ANSWER / ANALYSIS / CALCULATION` 可自动；
     `ESSAY / DRAWING` 只给建议（作文的「好」没有唯一解，
     AI 落分最容易被质疑；作图 AI 看图本来就不可靠）
  4. 已定稿不覆盖（`TEACHER_CONFIRMED / TEACHER_MODIFIED / MANUAL_ENTERED`）

★★ 为什么「强制双评」而不是「信模型自报的置信度」：
  `confidence` 是模型**自评**，到目前为止**没有做过校准**（P2 才做）。
  拿它单独当落分依据等于赌模型的自我感觉。双评是唯一能自证的闸门：
  两个独立模型给出接近的分，才说明这份作答的评分标准本身没歧义。

★ 本模块的 `classify_auto()` 是**纯函数**（零 IO、零成本、可单测），
  这样「六类异常判定」的口径只有一处，且能在不花钱的前提下穷举测试。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

# ══════════════════════════════════════════════════════════
#  判定码（唯一口径；前端按 code 分组，不解析 reason 文本）
# ══════════════════════════════════════════════════════════
OK = "OK"
#: 不可追溯的分不许落：没有 `ai_suggest`、没有 `call_log_id`、没有逐点明细
NO_EVIDENCE = "NO_EVIDENCE"
#: 模型自述判不了（UNSURE / FAILED / UNKNOWN）
MODEL_UNSURE = "MODEL_UNSURE"
#: 输出不干净（PARTIAL：有点越界/编号不存在/被剔除）
OUTPUT_PARTIAL = "OUTPUT_PARTIAL"
#: 有点判不出（`suggest == null`）——**绝不按 0 补**
POINT_UNJUDGED = "POINT_UNJUDGED"
#: 置信度低于阈值，或压根没给置信度
LOW_CONFIDENCE = "LOW_CONFIDENCE"
#: 两个模型打架，仲裁后仍不一致
DUAL_DISAGREE = "DUAL_DISAGREE"
#: 请求了自动落分，但机构没配够双评模型 → 整体不可用
DUAL_UNAVAILABLE = "DUAL_UNAVAILABLE"
#: 后端明确跳过（已定稿 / 不是主观题）—— 不是异常，是「没轮到」
SKIPPED = "SKIPPED"

#: 判定码 → 一句人话（**带「为什么」**，老师要能据此决定要不要看一眼）
CODE_LABELS: dict[str, str] = {
    OK: "自动落分",
    NO_EVIDENCE: "证据不全，转人工",
    MODEL_UNSURE: "AI 判不了，转人工",
    OUTPUT_PARTIAL: "AI 输出不完整，转人工",
    POINT_UNJUDGED: "有评分点判不出，转人工",
    LOW_CONFIDENCE: "AI 没把握，转人工",
    DUAL_DISAGREE: "两个模型分歧，转人工",
    DUAL_UNAVAILABLE: "未配置双评，自动落分不可用",
    SKIPPED: "跳过（已定稿或非主观题）",
}

#: 可以**自动落分**的题型。
#: ★ `ESSAY`（作文）/ `DRAWING`（作图）刻意不在其中，见模块头注释第 3 条。
AUTO_TYPES: frozenset[str] = frozenset({
    "SHORT_ANSWER", "ANALYSIS", "CALCULATION",
})

#: 默认置信度阈值。★ 0.8 是**拍的**（置信度未校准）；
#: 真正的依据是 P2 的校准曲线，首周只建议单班试跑攒偏差数据。
DEFAULT_THRESHOLD_CONFIDENCE = 0.8


@dataclass(frozen=True)
class AutoRules:
    """一次自动落分的闸门参数（来自机构配置 + 调用参数）。"""

    threshold_confidence: float = DEFAULT_THRESHOLD_CONFIDENCE
    #: 是否强制要求双评一致（**默认强制**）。
    #: 关掉它等于「单评直接发分」，除非教研明确要求，否则不要关。
    require_dual: bool = True
    #: 可自动落分的题型
    types: frozenset[str] = AUTO_TYPES

    def allows_type(self, question_type: str) -> bool:
        return str(question_type or "") in self.types


@dataclass(frozen=True)
class Verdict:
    """判定结果。`ok=True` 才允许自动落分。"""

    ok: bool
    code: str
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return CODE_LABELS.get(self.code, self.code)


def _confidence_of(payload: dict[str, Any]) -> float | None:
    raw = payload.get("confidence")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def classify_auto(
    out: dict[str, Any] | None, rules: AutoRules = AutoRules(),
) -> Verdict:
    """判定一次 `suggest_one()` 的结果能否**自动落分**。

    `out` 就是 `SubjectiveScoreService.suggest_one()` 的返回值
    （含 `status` / `ai_suggest` / `review`）。

    ★ 判定顺序是刻意的：**先看证据，再看模型说了什么，最后看置信度**。
      证据不全时后面的判断都没有意义（不可追溯的分不许落）。
    """
    if not out:
        return Verdict(False, NO_EVIDENCE, "没有拿到 AI 结果")

    payload = out.get("ai_suggest")
    status = str(out.get("status") or "")

    # ── ① 后端明确跳过：不是异常，是「没轮到」 ──
    if status.startswith("SKIPPED"):
        return Verdict(
            False, SKIPPED, str(out.get("error") or "该记录不在可批改范围"))

    # ── ② 证据不全：没有建议体 ──
    if not isinstance(payload, dict) or not payload:
        if status in ("UNSURE", "FAILED", "UNKNOWN"):
            return Verdict(
                False, MODEL_UNSURE,
                str(out.get("error") or out.get("reason") or "AI 判不了"),
                {"status": status})
        return Verdict(
            False, NO_EVIDENCE,
            str(out.get("error") or "AI 没有给出可用的建议"), {"status": status})

    subs = payload.get("subs") or []

    # ── ③ 模型自述判不了 / 调用失败 ──
    if status in ("UNSURE", "FAILED", "UNKNOWN"):
        return Verdict(
            False, MODEL_UNSURE,
            str(out.get("error") or out.get("reason") or "AI 判不了"),
            {"status": status})

    # ── ④ 输出不干净（有点被剔除） ──
    if status == "PARTIAL":
        invalid = payload.get("invalid") or []
        nos = ", ".join(
            f"({d.get('no')})" for d in invalid if d.get("no") is not None)
        return Verdict(
            False, OUTPUT_PARTIAL,
            f"AI 输出不完整{f'（第 {nos} 问被剔除）' if nos else ''}，"
            f"需要人看一遍",
            {"invalid": invalid})

    # ── ⑤ 逐点明细必须齐全 ──
    if not subs:
        return Verdict(False, NO_EVIDENCE, "AI 没有给出任何评分点明细")

    unjudged = [
        int(s.get("no"))
        for s in subs
        if isinstance(s, dict) and s.get("suggest") is None
    ]
    if unjudged:
        nos = "、".join(f"({n})" for n in unjudged)
        return Verdict(
            False, POINT_UNJUDGED,
            f"第 {nos} 问 AI 判不出，不能按 0 分补",
            {"points": unjudged})

    # ── ⑥ 证据链：没有调用日志就不能落（事后无法追溯） ──
    call_log_id = payload.get("call_log_id")
    if not call_log_id:
        return Verdict(False, NO_EVIDENCE, "这次 AI 调用没有留日志，分不可追溯")

    # ── ⑦ 置信度 ──
    conf = _confidence_of(payload)
    if conf is None:
        # ★ 没给置信度不等于「有信心」：这是**缺证据**，不能当作通过。
        return Verdict(False, LOW_CONFIDENCE, "AI 没有给出置信度，不敢自动落分")
    if conf < rules.threshold_confidence:
        return Verdict(
            False, LOW_CONFIDENCE,
            f"AI 置信度 {conf:.2f}，低于 {rules.threshold_confidence:.2f}",
            {"confidence": conf, "threshold": rules.threshold_confidence})

    # ── ⑧ 双评：必须先「跑过双评」，再「一致」 ──
    review = payload.get("review") or out.get("review") or {}
    if not isinstance(review, dict):
        review = {}
    mode = str(review.get("mode") or "")
    if rules.require_dual and mode != "dual":
        reason = str(review.get("degraded_reason") or "")
        return Verdict(
            False, DUAL_UNAVAILABLE,
            "自动落分要求双评一致，本次是单评"
            + (f"（{reason}）" if reason else ""),
            {"mode": mode, "degraded_reason": reason})
    if bool(review.get("disagreement")):
        return Verdict(
            False, DUAL_DISAGREE,
            "两个模型给出的总分不一致（"
            f"分差 {review.get('spread')}，阈值 {review.get('threshold')}）",
            {"review": review})

    return Verdict(
        True, OK,
        f"双评一致，置信度 {conf:.2f}",
        {
            "confidence": conf,
            "call_log_id": call_log_id,
            "mode": mode,
            "spread": review.get("spread"),
            "threshold": review.get("threshold"),
        })


def sub_scores_of(payload: dict[str, Any]) -> dict[int, str]:
    """建议体 → `{小问号: 分数}`（给 `enter_manual_score(sub_scores=)` 用）。

    ★ 只收 `suggest is not None` 的点；调用方必须先过 `classify_auto`，
      否则会「有点判不出却照样落分」——那正是 `POINT_UNJUDGED` 要拦的。
    """
    out: dict[int, str] = {}
    for s in payload.get("subs") or []:
        if not isinstance(s, dict) or s.get("no") is None:
            continue
        if s.get("suggest") is None:
            continue
        out[int(s["no"])] = str(s["suggest"])
    return out


def total_of(payload: dict[str, Any]) -> Decimal:
    """建议总分（各点之和；不用模型自报的总分）。"""
    total = Decimal("0")
    for s in payload.get("subs") or []:
        if not isinstance(s, dict) or s.get("suggest") is None:
            continue
        try:
            total += Decimal(str(s["suggest"]))
        except Exception:  # noqa: BLE001 - 脏数据按 0 计，闸门会拦下整份
            continue
    return total


# ══════════════════════════════════════════════════════════
#  机构配置
# ══════════════════════════════════════════════════════════
def rules_from_org(org_id: int) -> tuple[bool, AutoRules, str]:
    """读机构配置，返回 `(enabled, rules, 不可用原因)`。

    `org.ai_config["grading_auto"]`：
        `{"enabled": false, "threshold_confidence": 0.8, "types": [...]}`

    ★ 未配置时**默认关闭**。自动给分是「学生直接看到分数」的动作，
      必须由机构显式打开，不能靠「没配就是开」。
    """
    from apps.org.models import Org

    rules = AutoRules()
    org = Org.objects.filter(pk=org_id).first()
    raw: Any = {}
    if org is not None and isinstance(org.ai_config, dict):
        raw = org.ai_config.get("grading_auto") or {}
    if not isinstance(raw, dict):
        raw = {}

    enabled = bool(raw.get("enabled", False))
    try:
        thr = float(raw.get("threshold_confidence",
                             DEFAULT_THRESHOLD_CONFIDENCE))
    except (TypeError, ValueError):
        thr = DEFAULT_THRESHOLD_CONFIDENCE
    types_raw = raw.get("types")
    types = (
        frozenset(str(t) for t in types_raw if str(t).strip())
        if isinstance(types_raw, (list, tuple, set)) and types_raw
        else AUTO_TYPES
    )
    require_dual = bool(raw.get("require_dual", True))
    rules = AutoRules(
        threshold_confidence=thr,
        require_dual=require_dual,
        types=types,
    )
    if not enabled:
        return False, rules, "机构未开启主观题自动批改（org.ai_config.grading_auto.enabled）"
    return True, rules, ""


def dual_ready(org_id: int) -> tuple[bool, str]:
    """双评是否可用（自动落分的**硬前置**）。"""
    from apps.grading.services import SubjectiveScoreService

    cfg = SubjectiveScoreService._dual_config(org_id)
    models = [m for m in (cfg.get("models") or []) if m]
    if len(models) < 2:
        return False, (
            "未配置双评模型（org.ai_config.grading_dual.models 至少 2 个），"
            "自动落分不可用；不会退化为单评直接给分")
    return True, ""


# ══════════════════════════════════════════════════════════
#  编排：取建议 → 判定 → 落分 / 转人工
# ══════════════════════════════════════════════════════════
#: 结果状态码（与填空题 `scan_fill_blank` 同名字面量，**前端只认这一套**）
STATUS_OK = "OK"
STATUS_NEEDS_REVIEW = "NEEDS_REVIEW"
STATUS_SKIPPED_LOCKED = "SKIPPED_LOCKED"
STATUS_SKIPPED_NOT_SUBJECTIVE = "SKIPPED_NOT_SUBJECTIVE"
STATUS_SKIPPED_DISABLED = "SKIPPED_DISABLED"
STATUS_SKIPPED_NOT_AUTO_TYPE = "SKIPPED_NOT_AUTO_TYPE"
STATUS_SKIPPED_DUAL_UNAVAILABLE = "SKIPPED_DUAL_UNAVAILABLE"
STATUS_FAILED = "FAILED"

_REVIEW_REASON_MAX = 300


class SubjectiveAutoGradeService:
    """主观题单份自动批改。

    ★★ 为什么是「单份」：每份要调 2–3 次模型（双评 + 可能的仲裁），
      一份 10–30 秒。整班塞进一个 HTTP 请求必然被网关超时切断，
      而切断时后端还在跑、钱已经花了。批量由前端逐份循环
      （与填空题同一个做法），后端只保证「一份一次」。
    """

    @staticmethod
    def grade_one(
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        paper_item_id: int,
        operator_id: int | None = None,
        max_cost_yuan: float | None = None,
    ) -> dict[str, Any]:
        """批一份。返回 `AiGradeResult`（键名与填空题结果一致）。"""
        from apps.grading.services import (
            GradingService,
            SubjectiveScoreService,
        )
        from apps.paper.models import PaperItem

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=paper_item_id)
            .select_related("question")
            .first()
        )
        if item is None:
            return _res(STATUS_FAILED, error="卷面题不存在")
        if item.paper_id != GradingService._paper_of(org_id, assignment_id):
            return _res(STATUS_FAILED, error="卷面题不属于该任务的试卷",
                        max_score=str(item.score))

        qtype = str(getattr(item.question, "type", "") or "")
        max_score = str(item.score)

        # ── 闸门 ①：只处理主观题 ──
        if qtype not in SubjectiveScoreService.SUBJECTIVE_TYPES:
            return _res(
                STATUS_SKIPPED_NOT_SUBJECTIVE, max_score=max_score,
                note=f"题型是 {qtype}，主观题自动批改不处理")

        # ── 闸门 ②：机构开关 + 题型白名单 ──
        enabled, rules, why = rules_from_org(org_id)
        if not enabled:
            return _res(STATUS_SKIPPED_DISABLED, max_score=max_score, note=why)
        if not rules.allows_type(qtype):
            return _res(
                STATUS_SKIPPED_NOT_AUTO_TYPE, max_score=max_score,
                note=f"{qtype} 不在自动落分白名单"
                     f"（只有 {sorted(rules.types)} 可自动；"
                     f"作文/作图只给建议）")

        # ── 闸门 ③：强制双评可用 ──
        if rules.require_dual:
            ok, dual_why = dual_ready(org_id)
            if not ok:
                return _res(
                    STATUS_SKIPPED_DUAL_UNAVAILABLE, max_score=max_score,
                    note=dual_why)

        # ── 闸门 ④：已定稿不覆盖（**任何参数都不例外**）──
        from apps.common.constants import ScoreState
        from apps.grading.models import ScoreResult

        existing = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id,
                    paper_item_id=paper_item_id)
            .first()
        )
        locked = {
            str(ScoreState.TEACHER_CONFIRMED),
            str(ScoreState.TEACHER_MODIFIED),
            str(ScoreState.MANUAL_ENTERED),
        }
        if existing is not None and str(existing.state) in locked:
            return _res(
                STATUS_SKIPPED_LOCKED, max_score=max_score,
                state=str(existing.state),
                score=str(existing.score),
                note="这一份已由教师定稿，AI 不覆盖")

        # ── 取建议（双评）──
        sr = SubjectiveScoreService.ensure_score_row(
            org_id=org_id, assignment_id=assignment_id,
            paper_item_id=paper_item_id, student_id=student_id,
        )
        # ★★ 按份补切图（2026-11-21）：列表与取图端点都不再现生成
        #   （打开题目时给 200 人全补要几十秒），但模型必须吃精确题块。
        #   有切图时函数内部直接返回，零额外开销。
        try:
            from apps.omr.crops import ensure_crops_for_student_item

            ensure_crops_for_student_item(
                org_id, assignment_id, student_id, paper_item_id)
        except Exception as exc:        # noqa: BLE001 —— 补不到就按无图走
            import logging
            logging.getLogger(__name__).warning(
                "主观题自动批改前补切图失败 student=%s item=%s: %s",
                student_id, paper_item_id, exc)

        out = SubjectiveScoreService.suggest_one(
            org_id=org_id, score_result_id=sr.id,
            operator_id=operator_id, force=True,
            max_cost_yuan=max_cost_yuan, dual=bool(rules.require_dual),
        )
        payload = out.get("ai_suggest") or {}
        cost = float(out.get("cost_yuan") or 0.0)
        conf = payload.get("confidence")
        verdict = classify_auto(out, rules)
        evidence = _evidence(out, payload, verdict, operator_id)

        # ── 不通过 → 暂记分 + NEEDS_REVIEW ──
        if not verdict.ok:
            if verdict.code == SKIPPED:
                return _res(
                    STATUS_SKIPPED_LOCKED if "定稿" in verdict.reason
                    else STATUS_SKIPPED_NOT_SUBJECTIVE,
                    max_score=max_score, state=str(sr.state),
                    note=verdict.reason, error=str(out.get("error") or ""),
                    cost_yuan=cost)
            if not payload:
                # 连建议都没有：**不写分**（写 0 分等于替老师判了「没分」）
                return _res(
                    STATUS_NEEDS_REVIEW, max_score=max_score,
                    state=str(sr.state), note=verdict.reason,
                    rule=verdict.code, confidence=conf,
                    error=str(out.get("error") or ""), cost_yuan=cost,
                    paper_item_id=paper_item_id, student_id=student_id)
            total = total_of(payload)
            obj = _write_review(
                org_id=org_id, item=item, sr=sr, payload=payload,
                total=total, evidence=evidence, verdict=verdict,
                assignment_id=assignment_id, student_id=student_id,
            )
            _after_change(org_id, assignment_id, student_id, paper_item_id)
            return _res(
                STATUS_NEEDS_REVIEW, max_score=max_score,
                state=str(obj.state), score=str(obj.score),
                subs=_subs_out(payload), rule=verdict.code,
                confidence=conf, note=verdict.reason,
                cost_yuan=cost, method=str(obj.method),
                paper_item_id=paper_item_id, student_id=student_id)

        # ── 通过 → 落分 ──
        total = total_of(payload)
        sub_map = sub_scores_of(payload)
        subs_of_item = GradingService._item_subs(item)
        kwargs: dict[str, Any] = {}
        if subs_of_item:
            kwargs["sub_scores"] = sub_map
        else:
            kwargs["score"] = total
        obj = GradingService.enter_manual_score(
            org_id=org_id, assignment_id=assignment_id,
            student_id=student_id, paper_item_id=paper_item_id,
            operator_id=operator_id,
            reason=f"AI 自动批改（{verdict.reason}）",
            source="ai", ai_auto=evidence,
            **kwargs,
        )
        _after_change(org_id, assignment_id, student_id, paper_item_id)
        return _res(
            STATUS_OK, max_score=max_score, state=str(obj.state),
            score=str(obj.score), subs=_subs_out(payload),
            rule=verdict.code, confidence=conf,
            note=f"AI 判 {obj.score} / {max_score} 分（{verdict.reason}）",
            cost_yuan=cost, method=str(obj.method),
            paper_item_id=paper_item_id, student_id=student_id)


# ══════════════════════════════════════════════════════════
#  内部
# ══════════════════════════════════════════════════════════
def _res(status: str, **kw: Any) -> dict[str, Any]:
    """统一结果体（键名与填空题结果**逐字一致**，前端只写一套渲染）。"""
    out: dict[str, Any] = {
        "status": status,
        "state": None,
        "score": None,
        "max_score": None,
        "subs": [],
        "transcription": None,
        "transcription_confidence": None,
        "confidence": None,
        "note": "",
        "error": "",
        "cost_yuan": 0.0,
        "method": None,
        "rule": None,
        "student_id": None,
        "paper_item_id": None,
    }
    out.update(kw)
    return out


def _subs_out(payload: dict[str, Any]) -> list[dict[str, Any]]:
    subs: list[dict[str, Any]] = []
    for s in payload.get("subs") or []:
        if not isinstance(s, dict):
            continue
        subs.append({
            "no": s.get("no"),
            "score": (str(s["suggest"]) if s.get("suggest") is not None
                      else None),
            "max": s.get("max"),
            "reason": str(s.get("reason") or "")[:200],
        })
    return subs


def _evidence(
    out: dict[str, Any], payload: dict[str, Any],
    verdict: "Verdict", operator_id: int | None,
) -> dict[str, Any]:
    """`score_points.ai_auto`：**这个分是凭什么给的**。

    ★ 没有它，事后无法回答「为什么 AI 给了 6 分」；
      而教研抽查 AI 落分的第一个问题恰恰就是这句。
    """
    from django.utils import timezone

    review = payload.get("review") or {}
    if not isinstance(review, dict):
        review = {}
    return {
        "at": timezone.now().isoformat(),
        "rule": verdict.code,
        "reason": verdict.reason[:_REVIEW_REASON_MAX],
        "provider": payload.get("provider") or out.get("provider") or "",
        "models": review.get("models") or [payload.get("model") or ""],
        "prompt_version": payload.get("prompt_version"),
        "confidence": payload.get("confidence"),
        "spread": review.get("spread"),
        "threshold": review.get("threshold"),
        "merge": review.get("merge"),
        "call_log_id": payload.get("call_log_id"),
        "initiator_id": operator_id,
        "subs": [
            {"no": s.get("no"), "suggest": s.get("suggest"),
             "reason": str(s.get("reason") or "")[:200]}
            for s in (payload.get("subs") or []) if isinstance(s, dict)
        ],
    }


def _write_review(
    *, org_id: int, item, sr, payload: dict[str, Any], total: Decimal,
    evidence: dict[str, Any], verdict: "Verdict",
    assignment_id: int, student_id: int,
):
    """把「AI 判了但不敢定稿」写成 `NEEDS_REVIEW`（暂记分 + 逐点明细）。

    ★ 必须**写分数与明细**，不能只标状态：
      界面上老师要看到「AI 判 8 分，第 (2) 问没把握」，
      而不是一条空白记录。同时因为状态不是终态，
      它不会进统计（见 T0 口径修复）。
    """
    from django.utils import timezone

    from apps.common.constants import GradingMethod
    from apps.common.state import transition

    subs = [
        {
            "no": s.get("no"),
            "score": (str(s["suggest"]) if s.get("suggest") is not None
                      else "0"),
            "max": s.get("max"),
            "ai_unjudged": s.get("suggest") is None,
        }
        for s in (payload.get("subs") or []) if isinstance(s, dict)
    ]
    pts = sr.score_points if isinstance(sr.score_points, dict) else {}
    pts = dict(pts)
    pts["subs"] = subs
    pts["ai_auto"] = evidence

    sr.score = total
    sr.max_score = item.score
    # ★ 不给「对/错」结论：转人工的意思就是「我不确定」
    sr.is_correct = None
    sr.method = str(GradingMethod.AI_SUBJECTIVE)
    sr.graded_by_id = None
    sr.graded_at = timezone.now()
    sr.score_points = pts
    sr.save(update_fields=[
        "score", "max_score", "is_correct", "method", "graded_by",
        "graded_at", "score_points", "updated_at",
    ])

    # ★ 状态走唯一入口（静态检查会拦直写）
    transition(
        sr, "NEEDS_REVIEW", actor_id=None, strict=True,
        reason=f"AI 自动批改转人工：{verdict.reason[:_REVIEW_REASON_MAX]}",
        audit=True,
    )

    from apps.audit.services import audit_log

    from apps.grading.services import A_SCORE_AI_AUTO

    # ★ 与「落分成功」同一个审计动作：`after.state` 区分是落了分还是转了人工。
    #   分成两个动作名的话，「AI 写了多少份分」要查两张表 —— 少查一张就少算一半。
    audit_log.record(
        A_SCORE_AI_AUTO, sr, None,
        before=None,
        after={
            "score": str(total),
            "state": str(sr.state),
            "method": sr.method,
            "subs": subs,
            "rule": verdict.code,
            "confidence": evidence.get("confidence"),
            "call_log_id": evidence.get("call_log_id"),
        },
        reason=f"AI 判 {total} 分但转人工（{verdict.reason[:120]}）",
    )
    return sr


def _after_change(
    org_id: int, assignment_id: int, student_id: int, paper_item_id: int,
) -> None:
    """写分后的级联重算（总分 + 掌握度 + 错题统计）。

    ★ 失败**不抛出**：重算是派生数据，不该把已经判好的分回滚。
    """
    from apps.grading.services import GradingService

    try:
        GradingService.after_score_change(
            org_id=org_id, student_id=student_id,
            paper_item_ids=[paper_item_id],
            assignment_id=assignment_id,
            trigger="AI_AUTO_SUBJECTIVE",
        )
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning(
            "AI 落分后的学情重算失败（不影响分数）assignment=%s student=%s "
            "item=%s", assignment_id, student_id, paper_item_id, exc_info=True)
