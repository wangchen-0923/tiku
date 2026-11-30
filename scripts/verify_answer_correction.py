"""阅卷页「更正标准答案」的专项验证（2026-11-21）。

覆盖 C1–C12：
  C1  改前：学生写同义答案 → 按旧答案判 0 分（复现老师遇到的问题）
  C2  改后：快照 `answer` 变、`answer_text` 重新派生为 `定位/定位基准`
  C3  同一学生答案**立刻判对**（判分走 `_std_answer`，与线上链路一致）
  C4  已落库的成绩**一条都没变**（改答案不静默改历史分）
  C5  默认**不**回写题库
  C6  勾 `sync_to_question` 后题库同步（answer + answer_text）
  C7  跨作业的 `paper_item_id` 被拒（不能改到别的卷上）
  C8  空答案被拒
  C9  选择题填了不存在的选项字母被拒
  C10 判断题非布尔被拒
  C11 审计落痕：`question.answer_correct`，before/after 都有值
  C12 多选题数组答案正常写入并派生 `AC`

★★ 全部数据在 `transaction.atomic()` 里自建并回滚：
   活库里别人点过按钮就会让断言变红（见 `verify_review_fixes` F1 的教训）。
★ 连库自检打印 host:port/name（漏 ZF_DB_PORT 会连到 5432 的同名库）。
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


from apps.accounts.models import Role, User  # noqa: E402
from apps.assignment.models import Assignment  # noqa: E402
from apps.audit.models import AuditLog  # noqa: E402
from apps.common.constants import GradingMethod, ScoreState  # noqa: E402
from apps.common.exceptions import ValidationFailed, ZfError  # noqa: E402
from apps.grading.judge import grade_fill_blank_question  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.services import GradingService  # noqa: E402
from apps.org.models import Classroom, Org, OrgType  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.paper.services import PaperService  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402

TAG = "ansfix"
STEM = "定位元件的作用是________。"

with transaction.atomic():
    org = Org.objects.create(name="ZFTEST 更正答案", type=OrgType.SCHOOL)
    teacher = User.objects.create_user(
        username=f"zf_{TAG}_teacher", password="x",
        role=Role.TEACHER, org=org, real_name="更正老师")
    classroom = Classroom.objects.create(
        org=org, name=f"更正班 {TAG}", grade="2025",
        academic_year="2025-2026", owner=teacher)

    # ── 填空题：旧答案只认「定位」 ──
    q_fill = Question.objects.create(
        org=org, subject="JXJC", type="FILL_BLANK",
        stem_html=f"<p>{STEM}</p>", stem_text=STEM,
        stem_hash=hashlib.sha256(f"{STEM}{TAG}".encode()).hexdigest(),
        answer={"blanks": [{"index": 1, "accepted": ["定位"]}]},
            created_by=teacher,
        answer_text="定位")
    # ── 多选题（C9/C12）：选项由快照带出 ──
    q_multi = Question.objects.create(
        org=org, subject="JXJC", type="MULTIPLE_CHOICE",
        stem_html="<p>下列属于夹具组成的是</p>", stem_text="下列属于夹具组成的是",
        stem_hash=hashlib.sha256(f"multi{TAG}".encode()).hexdigest(),
            created_by=teacher,
        answer={"value": ["A"]}, answer_text="A")
    q_multi.options.create(org=org, label="A", content_text="定位元件",
                           is_correct=True, sort_order=1)
    q_multi.options.create(org=org, label="B", content_text="夹紧元件",
                           is_correct=True, sort_order=2)
    q_multi.options.create(org=org, label="C", content_text="无关项",
                           is_correct=False, sort_order=3)
    # ── 判断题（C10） ──
    q_bool = Question.objects.create(
        org=org, subject="JXJC", type="TRUE_FALSE",
        stem_html="<p>夹紧力越大越好</p>", stem_text="夹紧力越大越好",
        stem_hash=hashlib.sha256(f"bool{TAG}".encode()).hexdigest(),
            created_by=teacher,
        answer={"value": False}, answer_text="错误")

    paper = Paper.objects.create(
        org=org, subject="JXJC", title="更正卷", purpose="HOMEWORK")
    item_fill = PaperItem.objects.create(
        org=org, paper=paper, question=q_fill, seq=1, score=Decimal("10"),
        snapshot_json=PaperService._build_snapshot(q_fill))
    item_multi = PaperItem.objects.create(
        org=org, paper=paper, question=q_multi, seq=2, score=Decimal("5"),
        snapshot_json=PaperService._build_snapshot(q_multi))
    item_bool = PaperItem.objects.create(
        org=org, paper=paper, question=q_bool, seq=3, score=Decimal("5"),
        snapshot_json=PaperService._build_snapshot(q_bool))

    assignment = Assignment.objects.create(
        org=org, paper=paper, classroom=classroom, title="更正任务",
        start_at=timezone.now(), end_at=timezone.now() + timedelta(days=7))
    # 另一份作业：只为了造「跨作业 paper_item」
    paper2 = Paper.objects.create(
        org=org, subject="JXJC", title="别的卷", purpose="HOMEWORK")
    item_other = PaperItem.objects.create(
        org=org, paper=paper2, question=q_fill, seq=1, score=Decimal("10"),
        snapshot_json=PaperService._build_snapshot(q_fill))
    assignment2 = Assignment.objects.create(
        org=org, paper=paper2, classroom=classroom, title="别的任务",
        start_at=timezone.now(), end_at=timezone.now() + timedelta(days=7))

    student = User.objects.create_user(
        username=f"zf_{TAG}_stu", password="x",
        role=Role.STUDENT, org=org, real_name="更正学生")
    #: 已按旧答案判过的一份（0 分）——C4 要守的正是它
    sr = ScoreResult.objects.create(
        org=org, assignment=assignment, student=student, paper_item=item_fill,
        score=Decimal("0"), max_score=Decimal("10"),
        method=GradingMethod.AUTO_EXACT, state=ScoreState.AUTO_GRADED,
        score_points={})

    STUDENT_ANSWER = ["定位基准"]

    # ── C1 改前：同义答案判 0 ──
    before = grade_fill_blank_question(
        STUDENT_ANSWER, GradingService._std_answer(item_fill))
    check("C1 改前：写「定位基准」被判 0 分（复现问题）",
          before.ratio == 0, f"ratio={before.ratio}")

    # ── C2/C3 改答案 ──
    res = GradingService.correct_answer(
        org_id=org.id, assignment_id=assignment.id,
        paper_item_id=item_fill.id,
        answer={"blanks": [{"index": 1,
                            "accepted": ["定位", "定位基准", "定位件"]}]},
        reason="参考答案漏了同义写法", sync_to_question=False,
        operator_id=teacher.id)
    item_fill.refresh_from_db()
    snap = item_fill.snapshot_json or {}
    check("C2 快照 answer 写入三条可接受答案",
          [b["accepted"] for b in snap["answer"]["blanks"]]
          == [["定位", "定位基准", "定位件"]], str(snap.get("answer")))
    check("C2b 快照 answer_text 重新派生（/ 分同义）",
          snap.get("answer_text") == "定位/定位基准/定位件",
          str(snap.get("answer_text")))
    check("C2c 返回体与快照一致",
          res["answer_text"] == "定位/定位基准/定位件"
          and res["affected_scores"] == 1, str(res))

    after = grade_fill_blank_question(
        STUDENT_ANSWER, GradingService._std_answer(item_fill))
    check("C3 同一学生答案立刻判对（判分走快照）",
          after.ratio == 1, f"ratio={after.ratio} detail={after.detail}")

    # ── C4 历史成绩不变 ──
    sr.refresh_from_db()
    check("C4 已落库的分数没被静默改动（仍是 0）",
          sr.score == Decimal("0") and sr.state == ScoreState.AUTO_GRADED,
          f"{sr.score} / {sr.state}")

    # ── C5 默认不回写题库 ──
    q_fill.refresh_from_db()
    check("C5 默认不回写题库（题库仍是旧答案）",
          q_fill.answer == {"blanks": [{"index": 1, "accepted": ["定位"]}]},
          str(q_fill.answer))

    # ── C6 显式勾选才回写题库 ──
    GradingService.correct_answer(
        org_id=org.id, assignment_id=assignment.id,
        paper_item_id=item_fill.id,
        answer={"blanks": [{"index": 1, "accepted": ["定位", "定位基准"]}]},
        reason="同步给下届", sync_to_question=True, operator_id=teacher.id)
    q_fill.refresh_from_db()
    check("C6 勾选后题库同步（answer + answer_text）",
          q_fill.answer == {"blanks": [{"index": 1,
                                        "accepted": ["定位", "定位基准"]}]}
          and q_fill.answer_text == "定位/定位基准",
          f"{q_fill.answer} / {q_fill.answer_text}")

    # ── C7 跨作业被拒 ──
    try:
        GradingService.correct_answer(
            org_id=org.id, assignment_id=assignment.id,
            paper_item_id=item_other.id,
            answer={"blanks": [{"index": 1, "accepted": ["X"]}]},
            operator_id=teacher.id)
        cross_ok = False
        cross_detail = "没有抛错"
    except ZfError as e:
        cross_ok = True
        cross_detail = str(e)
    check("C7 别的卷的 paper_item 被拒", cross_ok, cross_detail)

    # ── C8 空答案 ──
    try:
        GradingService.correct_answer(
            org_id=org.id, assignment_id=assignment.id,
            paper_item_id=item_fill.id, answer={}, operator_id=teacher.id)
        empty_ok = False
        empty_detail = "没有抛错"
    except ValidationFailed as e:
        empty_ok = True
        empty_detail = str(e)
    check("C8 空答案被拒", empty_ok, empty_detail)

    # ── C9 选择题非法字母 ──
    try:
        GradingService.correct_answer(
            org_id=org.id, assignment_id=assignment.id,
            paper_item_id=item_multi.id,
            answer={"value": ["Z"]}, operator_id=teacher.id)
        bad_letter = False
        bad_detail = "没有抛错"
    except ValidationFailed as e:
        bad_letter = True
        bad_detail = str(e)
    check("C9 不存在的选项字母被拒", bad_letter, bad_detail)

    # ── C12 多选题正常写入 ──
    r12 = GradingService.correct_answer(
        org_id=org.id, assignment_id=assignment.id,
        paper_item_id=item_multi.id,
        answer={"value": ["A", "B"]}, operator_id=teacher.id)
    item_multi.refresh_from_db()
    check("C12 多选题数组答案写入并派生 AB",
          r12["answer_text"] == "AB"
          and (item_multi.snapshot_json or {}).get("answer_text") == "AB",
          str(r12))

    # ── C10 判断题非布尔 ──
    try:
        GradingService.correct_answer(
            org_id=org.id, assignment_id=assignment.id,
            paper_item_id=item_bool.id,
            answer={"value": "对"}, operator_id=teacher.id)
        bad_bool = False
        bad_detail = "没有抛错"
    except ValidationFailed as e:
        bad_bool = True
        bad_detail = str(e)
    check("C10 判断题非布尔值被拒", bad_bool, bad_detail)

    # ── C11 审计落痕 ──
    # ★ 必须按**本次自建的 org** 过滤：活库里演示作业也写过同一个动作，
    #   只按 action 取第一条会拿到别人的旧记录（与 verify_review_fixes F1
    #   是同一族问题：活数据不能进断言）。
    logs = list(
        AuditLog.objects.filter(org=org, action="question.answer_correct")
        .order_by("id"))
    first = logs[0] if logs else None
    check("C11 审计落痕（动作 + before/after + 理由）",
          len(logs) >= 2 and first is not None
          and str(first.target_id) == str(item_fill.id)
          and first.before.get("answer") is not None
          and first.after.get("answer_text") == "定位/定位基准/定位件"
          and "同义" in (first.reason or ""),
          f"logs={len(logs)}")

    # ── C13/C14/C15 端点层：路由、权限、序列化（service 绿不代表端点通）──
    from rest_framework.test import APIClient

    c = APIClient()
    c.force_authenticate(user=teacher)
    r = c.post(
        f"/api/v1/grading/assignments/{assignment2.id}/review/items/"
        f"{item_other.id}/answer/",
        {"answer": {"blanks": [{"index": 1, "accepted": ["定位"]}]},
         "reason": "端点自检"},
        format="json")
    body = r.json() if r.status_code < 500 else {}
    check("C13 端点可用（200 + answer_text 返回）",
          r.status_code == 200
          and (body.get("data") or {}).get("answer_text") == "定位",
          f"{r.status_code} {str(body)[:200]}")

    # 学生账号一律拒绝（IsTeacherAccount）
    c2 = APIClient()
    c2.force_authenticate(user=student)
    r2 = c2.post(
        f"/api/v1/grading/assignments/{assignment2.id}/review/items/"
        f"{item_other.id}/answer/",
        {"answer": {"blanks": [{"index": 1, "accepted": ["定位"]}]}},
        format="json")
    check("C14 学生账号不能改答案（403）", r2.status_code == 403,
          str(r2.status_code))

    # 别的机构的老师看不到这份作业（作用域校验）
    other_org = Org.objects.create(name="ZFTEST 别校", type=OrgType.SCHOOL)
    other_t = User.objects.create_user(
        username=f"zf_{TAG}_other", password="x",
        role=Role.TEACHER, org=other_org, real_name="别校老师")
    c3 = APIClient()
    c3.force_authenticate(user=other_t)
    r3 = c3.post(
        f"/api/v1/grading/assignments/{assignment2.id}/review/items/"
        f"{item_other.id}/answer/",
        {"answer": {"blanks": [{"index": 1, "accepted": ["定位"]}]}},
        format="json")
    check("C15 跨机构老师被拒（4xx）", 400 <= r3.status_code < 500,
          str(r3.status_code))

    # ── 收尾：主动回滚（不留测试数据） ──
    transaction.set_rollback(True)

print()
print(f"通过 {passed} 项 / 失败 {len(failed)} 项")
if failed:
    print("失败清单：", failed)
    sys.exit(1)
