"""阅卷「保存并下一位」顺序的专项验证（2026-11-21）。

覆盖 N1–N8：
  N1 待复核优先于未批（本题既有待复核又有未批时，先给待复核）
  N2 名单顺序推进（按 student_no，不是主键大小）
  N3 到末尾绕回开头
  N4 没有待复核时给未批（**PENDING 空行算未批**）
  N5 无评分行的学生算未批
  N6 VOID（作废）算未批，要重批
  N7 AUTO_GRADED / 教师定稿一律跳过
  N8 全部有定论 → None（这时前端才允许跳下一题）
  N9 `review_item_progress_one` 与 `review_item_progress` 同口径

★★ 全部数据在 `transaction.atomic()` 里自建并回滚：
   不允许按名字找活库既有实体（活数据会变，写死数字下次必红）。
★ 连库自检必须打印 host:port/name（漏 ZF_DB_PORT 会连到 5432 的同名库）。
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
from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.common.constants import GradingMethod, ScoreState  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.selectors import (  # noqa: E402
    review_item_progress,
    review_item_progress_one,
)
from apps.grading.services import GradingService  # noqa: E402
from apps.org.models import Classroom, Org, OrgType  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402

STEM = "解释自锁现象，并写出所需力矩的表达式。"
TAG = "nextorder"

with transaction.atomic():
    org = Org.objects.create(name="ZFTEST 下一份顺序", type=OrgType.SCHOOL)
    teacher = User.objects.create_user(
        username=f"zf_next_teacher_{TAG}", password="x",
        role=Role.TEACHER, org=org, real_name="顺序老师")
    classroom = Classroom.objects.create(
        org=org, name=f"顺序班 {TAG}", grade="2025",
        academic_year="2025-2026", owner=teacher)
    q = Question.objects.create(
        org=org, subject="JXJC", type="SHORT_ANSWER",
        stem_html=f"<p>{STEM}</p>", stem_text=STEM,
        stem_hash=hashlib.sha256(f"{STEM}{TAG}".encode()).hexdigest(),
            created_by=teacher,
        answer_text="升角小于当量摩擦角")
    paper = Paper.objects.create(
        org=org, subject="JXJC", title="顺序卷", purpose="HOMEWORK")
    item = PaperItem.objects.create(
        org=org, paper=paper, question=q, seq=1, score=Decimal("10"),
        snapshot_json={"stem_text": STEM, "type": "SHORT_ANSWER"},
    )
    assignment = Assignment.objects.create(
        org=org, paper=paper, classroom=classroom, title="顺序任务",
        start_at=timezone.now(), end_at=timezone.now() + timedelta(days=7))

    #: 5 名学生，学号 101..105（**故意让主键顺序与学号一致但 name 乱序**，
    #: 另有 N2b 用一组学号倒挂的数据验证「按名单位置推进」）
    students: dict[str, User] = {}
    for i, no in enumerate(["101", "102", "103", "104", "105"]):
        u = User.objects.create_user(
            username=f"zf_next_s{i}_{TAG}", password="x",
            role=Role.STUDENT, org=org, real_name=f"学生{i + 1}")
        AssignmentStudent.objects.create(
            org=org, assignment=assignment, student=u,
            student_no=no, student_name=f"学生{i + 1}", status="SUBMITTED")
        students[f"s{i + 1}"] = u

    def mk_score(sid: str, state: str, score: str = "0") -> ScoreResult:
        return ScoreResult.objects.create(
            org=org, assignment=assignment, student=students[sid],
            paper_item=item, score=Decimal(score), max_score=Decimal("10"),
            method=GradingMethod.MANUAL, state=state, score_points={})

    # s1 已定稿 / s2 待复核 / s3 PENDING 空行 / s4 待复核 / s5 无行
    sr1 = mk_score("s1", ScoreState.TEACHER_MODIFIED, "8")
    sr2 = mk_score("s2", ScoreState.NEEDS_REVIEW, "5")
    sr3 = mk_score("s3", ScoreState.PENDING)
    sr4 = mk_score("s4", ScoreState.NEEDS_REVIEW, "6")

    def nxt(after: str):
        return GradingService._next_review_student(
            org_id=org.id, assignment_id=assignment.id,
            paper_item_id=item.id, after_student_id=students[after].id)

    # ── N1–N3 基本顺序 ──
    r = nxt("s1")
    check("N1 定稿之后 → s2 待复核",
          r is not None and r["student_id"] == students["s2"].id
          and r["kind"] == "review", str(r))

    r = nxt("s2")
    check("N2 待复核优先：s2 之后跳 s3(未批) 先给 s4(待复核)",
          r is not None and r["student_id"] == students["s4"].id
          and r["kind"] == "review", str(r))

    r = nxt("s4")
    check("N3 到末尾绕回开头（s1 定稿跳过 → s2）",
          r is not None and r["student_id"] == students["s2"].id, str(r))

    # ── N4/N5 没有待复核时给未批 ──
    ScoreResult.objects.filter(pk__in=[sr2.id, sr4.id]).update(
        state=ScoreState.TEACHER_MODIFIED)
    sr2.refresh_from_db()
    sr4.refresh_from_db()

    r = nxt("s1")
    check("N4 PENDING 空行算未批（s3）",
          r is not None and r["student_id"] == students["s3"].id
          and r["kind"] == "pending", str(r))

    r = nxt("s3")
    check("N5 无评分行也算未批（s5）",
          r is not None and r["student_id"] == students["s5"].id
          and r["kind"] == "pending", str(r))

    # ── N6 VOID 算未批 ──
    ScoreResult.objects.filter(pk=sr3.id).update(state=ScoreState.VOID)
    r = nxt("s1")
    check("N6 VOID 算未批（作废要重批）",
          r is not None and r["student_id"] == students["s3"].id
          and r["kind"] == "pending", str(r))

    # ── N7 AUTO_GRADED 跳过 ──
    mk_score("s5", ScoreState.AUTO_GRADED, "9")
    ScoreResult.objects.filter(pk=sr3.id).update(
        state=ScoreState.TEACHER_CONFIRMED)
    r = nxt("s1")
    check("N7 全部有定论（s3 确认 / s5 自动批）→ None",
          r is None, str(r))

    # ── N8 单题进度与整卷口径一致 ──
    items, _overall = review_item_progress(org.id, assignment.id)
    mine = next(i for i in items if i["paper_item_id"] == item.id)
    one = review_item_progress_one(org.id, assignment.id, item.id)
    check("N8 review_item_progress_one 与整卷同口径",
          one["graded"] == mine["graded"]
          and one["needs_review"] == mine["needs_review"]
          and one["pending"] == mine["pending"]
          and one["total"] == mine["total_students"],
          f"one={one} item={mine}")
    check("N8b 四个数满足 graded+needs_review+pending = total",
          one["graded"] + one["needs_review"] + one["pending"] == one["total"],
          str(one))

    # ── N9 名单顺序 ≠ 主键顺序时按名单位置推进 ──
    # 把 s5 的学号改成 "100"（排到最前），验证从 s4 之后推进到 s5 而不是按 id
    AssignmentStudent.objects.filter(
        assignment=assignment, student=students["s5"]).update(student_no="100")
    ScoreResult.objects.filter(pk__in=[sr1.id]).update(
        state=ScoreState.TEACHER_MODIFIED)
    # 当前：s5(AUTO_GRADED, 学号100) s1,s2,s4 定稿 s3 确认 → 全定论
    r = nxt("s4")
    check("N9 改学号后仍无待处理 → None", r is None, str(r))

    # 把 s5 恢复成未批，验证「从 s4 出发，名单顺序绕回 s5（学号最小）」
    ScoreResult.objects.filter(
        assignment=assignment, student=students["s5"]).delete()
    r = nxt("s4")
    check("N9b 名单顺序绕回（s5 学号 100 排最前 → 从 s4 绕回 s5）",
          r is not None and r["student_id"] == students["s5"].id
          and r["kind"] == "pending", str(r))

    transaction.set_rollback(True)

print(f"\n合计：{passed} 通过 / {len(failed)} 失败")
if failed:
    print("失败项：", "、".join(failed))
    sys.exit(1)
