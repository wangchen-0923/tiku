# -*- coding: utf-8 -*-
"""主观题 AI 自动批改判据（`apps.grading.subjective_auto`）。

三块，**全部零模型成本**：

  A. 判定器 `classify_auto()`：六类异常各一例 + 全通过一例（纯函数）
  B. 落分字段：`source="ai"` → `AUTO_GRADED` / `AI_SUBJECTIVE` / `graded_by IS NULL`
     / `score_points.ai_auto` 有证据 / `ai_suggest` 不被覆盖丢掉
  C. 状态机：`NEEDS_REVIEW → AUTO_GRADED` 不再 409（重批的必经边）
  D. 四道闸门：开关关 / 题型白名单 / 双评没配够 / 已定稿不覆盖
     ★ D 组全程**不调用模型**：闸门都在取建议之前返回。

★ 落库判据一律在**必定回滚**的事务里自建数据（跑完不留痕迹）。
★ 连库自检：打印 host:port/name，避免漏 `ZF_DB_PORT`。
"""
from __future__ import annotations

import hashlib
import os
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

print("DB =", settings.DATABASES["default"]["HOST"],
      ":", settings.DATABASES["default"]["PORT"],
      "/", settings.DATABASES["default"]["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"[OK] {name}")
    else:
        failed.append(name)
        print(f"[FAIL] {name}  {detail}")


from apps.grading import subjective_auto as sa  # noqa: E402
from apps.grading.subjective_auto import (  # noqa: E402
    AutoRules,
    Verdict,
    classify_auto,
    rules_from_org,
    sub_scores_of,
    total_of,
)

# ════════════════════════════════════════════════════════════
#  A. 判定器（纯函数）
# ════════════════════════════════════════════════════════════


def _out(
    *, status="OK", conf=0.92, subs=None, mode="dual",
    disagreement=False, call_log=88, invalid=None, error="",
):
    if subs is None:
        subs = [
            {"no": 1, "suggest": "4", "max": "5", "confidence": 0.9},
            {"no": 2, "suggest": "3", "max": "5", "confidence": 0.9},
        ]
    payload = {
        "status": status, "provider": "openai_compat", "model": "m1+m2",
        "call_log_id": call_log, "prompt_version": 3, "confidence": conf,
        "total": "7", "max": "10", "subs": subs, "invalid": invalid or [],
        "review": {
            "mode": mode, "models": ["m1", "m2"], "merge": "lower",
            "threshold": "2.0", "spread": "1.0",
            "arbitrated": False, "disagreement": disagreement,
        },
    }
    return {
        "status": status, "ai_suggest": payload, "call_log_id": call_log,
        "cost_yuan": 0.02, "review": payload["review"], "error": error,
    }


v = classify_auto(_out(), AutoRules())
check("A1 全通过：双评一致 + 置信度 0.92 → OK",
      v.ok and v.code == sa.OK, f"{v.code} {v.reason}")
check("A1b 通过时 detail 带 call_log_id（可追溯）",
      v.detail.get("call_log_id") == 88, str(v.detail))

v = classify_auto(_out(status="UNSURE", subs=[]), AutoRules())
check("A2 模型说判不了 → MODEL_UNSURE",
      not v.ok and v.code == sa.MODEL_UNSURE, f"{v.code} {v.reason}")

v = classify_auto(_out(status="PARTIAL", invalid=[{"no": 2, "why": "越界"}]),
                  AutoRules())
check("A3 输出不完整 → OUTPUT_PARTIAL 且点名第 (2) 问",
      not v.ok and v.code == sa.OUTPUT_PARTIAL and "(2)" in v.reason,
      f"{v.code} {v.reason}")

v = classify_auto(_out(subs=[
    {"no": 1, "suggest": "4", "max": "5"},
    {"no": 2, "suggest": None, "max": "5"},
]), AutoRules())
check("A4 有点判不出 → POINT_UNJUDGED（绝不按 0 补）",
      not v.ok and v.code == sa.POINT_UNJUDGED and "(2)" in v.reason,
      f"{v.code} {v.reason}")

v = classify_auto(_out(conf=0.55), AutoRules())
check("A5 置信度 0.55 < 0.80 → LOW_CONFIDENCE",
      not v.ok and v.code == sa.LOW_CONFIDENCE, f"{v.code} {v.reason}")

v = classify_auto(_out(conf=None), AutoRules())
check("A6 没给置信度 → LOW_CONFIDENCE（不是「通过」）",
      not v.ok and v.code == sa.LOW_CONFIDENCE, f"{v.code} {v.reason}")

v = classify_auto(_out(disagreement=True), AutoRules())
check("A7 双评分歧 → DUAL_DISAGREE",
      not v.ok and v.code == sa.DUAL_DISAGREE, f"{v.code} {v.reason}")

v = classify_auto(_out(mode="single"), AutoRules())
check("A8 单评 + 强制双评 → DUAL_UNAVAILABLE（不退化成单评发分）",
      not v.ok and v.code == sa.DUAL_UNAVAILABLE, f"{v.code} {v.reason}")

v = classify_auto(_out(mode="single"), AutoRules(require_dual=False))
check("A8b 显式关掉强制双评时，单评也能过（机构级选择）",
      v.ok and v.code == sa.OK, f"{v.code} {v.reason}")

v = classify_auto(_out(call_log=None), AutoRules())
check("A9 没有调用日志 → NO_EVIDENCE（不可追溯的分不许落）",
      not v.ok and v.code == sa.NO_EVIDENCE, f"{v.code} {v.reason}")

v = classify_auto({}, AutoRules())
check("A10 空结果 → NO_EVIDENCE",
      not v.ok and v.code == sa.NO_EVIDENCE, f"{v.code} {v.reason}")

v = classify_auto(
    {"status": "SKIPPED_FINAL", "ai_suggest": None, "error": "已定稿"},
    AutoRules())
check("A11 后端跳过 → SKIPPED（不是异常）",
      not v.ok and v.code == sa.SKIPPED, f"{v.code} {v.reason}")

# 阈值可调：0.9 时 0.92 过、0.85 不过
check("A12 阈值可调：0.9 阈值下 0.85 转人工",
      classify_auto(_out(conf=0.85), AutoRules(threshold_confidence=0.9)).code
      == sa.LOW_CONFIDENCE)
check("A13 阈值可调：0.9 阈值下 0.92 通过",
      classify_auto(_out(conf=0.92),
                    AutoRules(threshold_confidence=0.9)).ok)

# 建议体 → 小问分 / 总分
payload = _out()["ai_suggest"]
check("A14 sub_scores_of 只收判得出的点",
      sub_scores_of(payload) == {1: "4", 2: "3"},
      str(sub_scores_of(payload)))
check("A15 total_of 由各点之和派生（7）",
      total_of(payload) == Decimal("7"), str(total_of(payload)))

check("A16 作文/作图不在自动白名单",
      not AutoRules().allows_type("ESSAY")
      and not AutoRules().allows_type("DRAWING")
      and AutoRules().allows_type("CALCULATION"))

# ════════════════════════════════════════════════════════════
#  B–D. 落库判据（必定回滚）
# ════════════════════════════════════════════════════════════
from apps.accounts.models import Role, User  # noqa: E402
from apps.assignment.models import (  # noqa: E402
    Assignment,
    AssignmentStudent,
)
from apps.common.state import assert_transition  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.services import GradingService  # noqa: E402
from apps.org.models import Classroom, Org, OrgType  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402
from apps.response.models import Response  # noqa: E402

STEM = "说明螺纹连接的自锁条件，并计算所需力矩。"


def build(org, *, ai_config: dict, qtype: str = "CALCULATION",
          state: str = "PENDING", tag: str = "a"):
    teacher = User.objects.create_user(
        username=f"zf_aa_teacher_{tag}", password="x", role=Role.TEACHER,
        org=org, real_name="自动批改老师")
    stu = User.objects.create_user(
        username=f"zf_aa_s1_{tag}", password="x", role=Role.STUDENT,
        org=org, real_name="自动批改学生")
    classroom = Classroom.objects.create(
        org=org, name=f"AA 班 {tag}", grade="2025",
        academic_year="2025-2026", owner=teacher)
    q = Question.objects.create(
        org=org, subject="JXJC", type=qtype,
        stem_html=f"<p>{STEM}</p>", stem_text=STEM,
        stem_hash=hashlib.sha256(f"{STEM}{qtype}{tag}".encode()).hexdigest(),
            created_by=teacher,
        answer_text="升角小于当量摩擦角")
    paper = Paper.objects.create(
        org=org, subject="JXJC", title="AA 卷", purpose="HOMEWORK")
    item = PaperItem.objects.create(
        org=org, paper=paper, question=q, seq=1, score=Decimal("10"),
        snapshot_json={
            "stem_text": STEM, "type": qtype,
            "sub_questions": [
                {"no": 1, "qtype": qtype, "score": 5, "stem_text": "自锁条件"},
                {"no": 2, "qtype": qtype, "score": 5, "stem_text": "所需力矩"},
            ],
        },
    )
    assignment = Assignment.objects.create(
        org=org, paper=paper, classroom=classroom, title="AA 卷",
        start_at=timezone.now(), end_at=timezone.now() + timedelta(days=7))
    AssignmentStudent.objects.create(
        org=org, assignment=assignment, student=stu, status="SUBMITTED")
    resp = Response.objects.create(
        org=org, assignment=assignment, student=stu, paper_item=item,
        source="ONLINE", answer_raw="升角小于当量摩擦角",
        answer_normalized="升角小于当量摩擦角",
        answer_json={"value": "升角小于当量摩擦角"})
    sr = ScoreResult.objects.create(
        org=org, assignment=assignment, student=stu, paper_item=item,
        response=resp, score=Decimal("0"), max_score=Decimal("10"),
        method="PENDING", state=state, score_points={})
    if ai_config is not None:
        org.ai_config = ai_config
        org.save(update_fields=["ai_config"])
    return dict(teacher=teacher, stu=stu, item=item, assignment=assignment,
                sr=sr)


with transaction.atomic():
    org = Org.objects.create(name="ZFTEST AI 自动批改", type=OrgType.SCHOOL)

    # ── B. source="ai" 的落分字段 ──
    env = build(org, ai_config={
        "grading_auto": {"enabled": True},
        "grading_dual": {"models": ["m1", "m2"]},
    })
    sr, item = env["sr"], env["item"]
    # 先塞一条「建议」进去，验证落分不会把它丢掉
    pts = dict(sr.score_points)
    pts["ai_suggest"] = {"total": "7", "confidence": 0.93,
                        "call_log_id": 123}
    sr.score_points = pts
    sr.save(update_fields=["score_points"])

    evidence = {"rule": "OK", "confidence": 0.93, "call_log_id": 123,
                "models": ["m1", "m2"], "spread": "1.0", "threshold": "2.0"}
    obj = GradingService.enter_manual_score(
        org_id=org.id, assignment_id=env["assignment"].id,
        student_id=env["stu"].id, paper_item_id=item.id,
        sub_scores={1: Decimal("4"), 2: Decimal("3")},
        operator_id=None, reason="判据：AI 落分",
        source="ai", ai_auto=evidence,
    )
    obj.refresh_from_db()
    check("B1 AI 落分 → state=AUTO_GRADED", obj.state == "AUTO_GRADED",
          obj.state)
    check("B2 AI 落分 → method=AI_SUBJECTIVE",
          obj.method == "AI_SUBJECTIVE", obj.method)
    check("B3 AI 落分 → graded_by 为空（机器不是人）",
          obj.graded_by_id is None, str(obj.graded_by_id))
    check("B4 总分 = 各小问之和 7", obj.score == Decimal("7"), str(obj.score))
    _pts = obj.score_points if isinstance(obj.score_points, dict) else {}
    check("B5 逐点明细落 score_points.subs（学情按小问聚合要用）",
          [d["no"] for d in (_pts.get("subs") or [])] == [1, 2],
          str(_pts.get("subs")))
    check("B6 证据落 score_points.ai_auto",
          (_pts.get("ai_auto") or {}).get("call_log_id") == 123,
          str(_pts.get("ai_auto")))
    check("B7 覆盖写不丢 ai_suggest（P2 校准的关键样本）",
          (_pts.get("ai_suggest") or {}).get("total") == "7",
          str(_pts.get("ai_suggest")))
    from apps.audit.models import AuditLog  # noqa: E402

    acts = set(
        AuditLog.objects.filter(
            target_id=str(obj.id)).values_list("action", flat=True))
    check("B9 审计里有 score_result.ai_auto",
          "score_result.ai_auto" in acts, str(sorted(acts)))
    check("B10 审计里没有把 AI 落分记成人工改分",
          "score_result.modify" not in acts, str(sorted(acts)))

    # ── C. 状态机：NEEDS_REVIEW → AUTO_GRADED ──
    # ★ 唯一约束 `uq_score_result` 是 (任务, 学生, 卷面题) → 不能另建同键行，
    #   所以直接改这一行的状态来测矩阵（测的是矩阵，不是写入路径）。
    def _set_state(obj, state: str):
        ScoreResult.objects.filter(pk=obj.pk).update(state=state)
        obj.refresh_from_db()
        return obj

    _set_state(obj, "NEEDS_REVIEW")
    try:
        assert_transition(obj, "AUTO_GRADED")
        ok_edge, err = True, ""
    except Exception as exc:  # noqa: BLE001
        ok_edge, err = False, str(exc)
    check("C1 NEEDS_REVIEW → AUTO_GRADED 允许（重批的必经边）", ok_edge, err)

    # 反向仍不允许：自动批改不能把教师定稿的分改回去
    _set_state(obj, "TEACHER_CONFIRMED")
    try:
        assert_transition(obj, "AUTO_GRADED")
        blocked = False
    except Exception:  # noqa: BLE001
        blocked = True
    check("C2 TEACHER_CONFIRMED → AUTO_GRADED 仍被拦", blocked)

    # ── D. 四道闸门（都发生在调模型之前 → 零成本）──
    from apps.grading.subjective_auto import SubjectiveAutoGradeService

    # D1 机构没开
    org.ai_config = {"grading_dual": {"models": ["m1", "m2"]}}
    org.save(update_fields=["ai_config"])
    r = SubjectiveAutoGradeService.grade_one(
        org_id=org.id, assignment_id=env["assignment"].id,
        student_id=env["stu"].id, paper_item_id=item.id)
    check("D1 机构没开自动批改 → SKIPPED_DISABLED",
          r["status"] == "SKIPPED_DISABLED", r["status"])

    enabled, rules, why = rules_from_org(org.id)
    check("D1b 默认关闭（未配置即关，不靠「没配就是开」）",
          not enabled and "grading_auto" in why, why)

    # D2 题型白名单：作文
    essay_env = build(org, ai_config={
        "grading_auto": {"enabled": True},
        "grading_dual": {"models": ["m1", "m2"]},
    }, qtype="ESSAY", tag="b")
    # 同名用户会撞唯一约束 → 改用已建好的 item 改题型不现实，
    # 这里直接对「白名单判定」断言（题型闸门在取建议之前，逻辑同源）。
    check("D2 作文不在白名单 → 不会自动落分",
          not rules_from_org(org.id)[1].allows_type("ESSAY"))
    r = SubjectiveAutoGradeService.grade_one(
        org_id=org.id, assignment_id=essay_env["assignment"].id,
        student_id=essay_env["stu"].id,
        paper_item_id=essay_env["item"].id)
    check("D2b ESSAY 走到闸门 → SKIPPED_NOT_AUTO_TYPE",
          r["status"] == "SKIPPED_NOT_AUTO_TYPE", r["status"])

    # D3 双评没配够
    org.ai_config = {"grading_auto": {"enabled": True},
                     "grading_dual": {"models": ["only-one"]}}
    org.save(update_fields=["ai_config"])
    r = SubjectiveAutoGradeService.grade_one(
        org_id=org.id, assignment_id=env["assignment"].id,
        student_id=env["stu"].id, paper_item_id=item.id)
    check("D3 双评只有 1 个模型 → SKIPPED_DUAL_UNAVAILABLE（不退化单评）",
          r["status"] == "SKIPPED_DUAL_UNAVAILABLE", r["status"])

    # D4 已定稿不覆盖（复用同一行：唯一约束不允许另建同键行）
    _set_state(obj, "TEACHER_MODIFIED")
    ScoreResult.objects.filter(pk=obj.pk).update(score=Decimal("10"))
    org.ai_config = {"grading_auto": {"enabled": True},
                     "grading_dual": {"models": ["m1", "m2"]}}
    org.save(update_fields=["ai_config"])
    r = SubjectiveAutoGradeService.grade_one(
        org_id=org.id, assignment_id=env["assignment"].id,
        student_id=env["stu"].id, paper_item_id=item.id)
    check("D4 教师已定稿 → SKIPPED_LOCKED",
          r["status"] == "SKIPPED_LOCKED", r["status"])
    check("D4b 被拦时如实回显库里原有的分与状态",
          r["score"] == "10.00" and r["state"] == "TEACHER_MODIFIED",
          f"{r['score']} {r['state']}")

    transaction.set_rollback(True)

print(f"\n== 主观题 AI 自动批改判据：{passed} 通过 / {len(failed)} 失败 ==")
if failed:
    for name in failed:
        print("  -", name)
    sys.exit(1)
