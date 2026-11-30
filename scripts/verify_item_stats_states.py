# -*- coding: utf-8 -*-
"""T0 判据：未批（PENDING）与待复核（NEEDS_REVIEW）的行**不进任何算分的取数**。

★★ 为什么必须有这个脚本（2026-11-21）：

  上线 AI 出建议 / AI 自动批改后，「每题每份都有一行 `score_result`」成为常态。
  而多处取数写的是 `.exclude(state="VOID")` —— 那条口径把
  `PENDING`（score 字段默认值 0）与 `NEEDS_REVIEW`（暂记分）当成**真实得分**：

    · 学情题分析：n 虚增、难度 P 被 0 分拉低、区分度 D 与点二列同向失真
    · 总分重算：暂记分被算进 `total_score`，而它是「AI 不敢定稿」的分
    · 错题统计：`wrong_count` 虚增、`correct_rate` 被压低（老师据此讲评会讲错重点）
    · 掌握度：暂记 0 分被当成「这题不会」的样本
    · 错题本：待复核题被塞进个性化练习

  ★ 这些全部**不报错**，只是数字悄悄错。所以用真库结构做判据。

★ 自建数据一律在**必定回滚**的事务里（`transaction.set_rollback(True)`），
  跑完不留任何痕迹，也不需要清理脚本。

★ 连库自检：打印 host:port/name，避免漏 `ZF_DB_PORT` 连到另一套库。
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
from apps.assignment.models import (  # noqa: E402
    Assignment,
    AssignmentStudent,
)
from apps.grading.models import ScoreResult  # noqa: E402
from apps.org.models import Classroom, Org, OrgType  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402
from apps.response.models import Response  # noqa: E402

ITEM_SCORE = Decimal("6")
STEM = "螺纹连接的自锁条件是＿＿＿＿"


def build(org):
    """自建一套最小可算的作业：1 题 6 分，3 名学生三种状态。"""
    teacher = User.objects.create_user(
        username="zf_t0_teacher", password="x", role=Role.TEACHER,
        org=org, real_name="T0 老师")
    students = [
        User.objects.create_user(
            username=f"zf_t0_s{i}", password="x", role=Role.STUDENT,
            org=org, real_name=f"T0 学生{i}")
        for i in (1, 2, 3)
    ]
    classroom = Classroom.objects.create(
        org=org, name="T0 班", grade="2025", academic_year="2025-2026",
        owner=teacher)

    q = Question.objects.create(
        org=org, subject="JXJC", type="FILL_BLANK",
        stem_html=f"<p>{STEM}</p>", stem_text=STEM,
        stem_hash=hashlib.sha256(STEM.encode("utf-8")).hexdigest(),
        answer_text="升角小于当量摩擦角",
        created_by=teacher,
    )
    paper = Paper.objects.create(
        org=org, subject="JXJC", title="T0 口径卷", purpose="HOMEWORK")
    item = PaperItem.objects.create(
        org=org, paper=paper, question=q, seq=1, score=ITEM_SCORE,
        snapshot_json={
            "stem_text": STEM,
            "type": "FILL_BLANK",
            "sub_questions": [
                {"no": 1, "qtype": "FILL_BLANK", "score": 6,
                 "stem_text": STEM},
            ],
        },
    )
    assignment = Assignment.objects.create(
        org=org, paper=paper, classroom=classroom, title="T0 口径卷",
        start_at=timezone.now(), end_at=timezone.now() + timedelta(days=7))

    # 名册：三人都算交了卷（否则 recalc_total 会走「未参加」闸门删行）
    for stu in students:
        AssignmentStudent.objects.create(
            org=org, assignment=assignment, student=stu, status="SUBMITTED")

    s1, s2, s3 = students
    # ① 已自动批改：6 分（唯一「真实得分」）
    r1 = Response.objects.create(
        org=org, assignment=assignment, student=s1, paper_item=item,
        source="ONLINE", answer_raw="升角小于当量摩擦角",
        answer_normalized="升角小于当量摩擦角",
        answer_json={"value": "升角小于当量摩擦角"})
    sr1 = ScoreResult.objects.create(
        org=org, assignment=assignment, student=s1, paper_item=item,
        response=r1, score=Decimal("6"), max_score=ITEM_SCORE,
        is_correct=True, method="MANUAL", state="AUTO_GRADED",
        graded_at=timezone.now(),
        score_points={"subs": [{"no": 1, "score": 6, "max": 6}]})

    # ② 未批：只有 PENDING 占位行，score 是字段默认值 0，**没有任何作答**
    ScoreResult.objects.create(
        org=org, assignment=assignment, student=s2, paper_item=item,
        score=Decimal("0"), max_score=ITEM_SCORE,
        is_correct=None, method="PENDING", state="PENDING")

    # ③ 待复核：AI 暂记 2 分（不敢定稿），有作答
    r3 = Response.objects.create(
        org=org, assignment=assignment, student=s3, paper_item=item,
        source="SCAN", answer_raw="升角小于摩擦角",
        answer_normalized="升角小于摩擦角",
        answer_json={"value": "升角小于摩擦角"})
    sr3 = ScoreResult.objects.create(
        org=org, assignment=assignment, student=s3, paper_item=item,
        response=r3, score=Decimal("2"), max_score=ITEM_SCORE,
        is_correct=False, method="AI_TRANSCRIBE", state="NEEDS_REVIEW",
        graded_at=timezone.now(),
        score_points={"subs": [{"no": 1, "score": 2, "max": 6}]})

    return dict(teacher=teacher, students=students, classroom=classroom,
                item=item, assignment=assignment,
                sr1=sr1, sr3=sr3)


with transaction.atomic():
    org = Org.objects.create(name="ZFTEST T0 口径", type=OrgType.SCHOOL)
    env = build(org)
    item = env["item"]
    aid = env["assignment"].id
    s1, s2, s3 = env["students"]

    # ═══════════════════════════════════════════════════════
    #  A. 题分析：n / mean 只算终态
    # ═══════════════════════════════════════════════════════
    from apps.analytics.item_analysis import compute_item_stats  # noqa: E402

    stats = compute_item_stats(org.id, aid, persist=False)
    row = stats["items"][0]
    check("A1 n 只数终态（3 行中只有 1 行是 AUTO_GRADED）",
          row["n"] == 1, f"n={row['n']}")
    check("A2 mean 不被 PENDING 的 0 分与 NEEDS_REVIEW 的 2 分拉低",
          row["mean"] == 6.0, f"mean={row['mean']}")
    check("A3 难度 P 用 6/6 算（不是 8/18）",
          row["p"] == 1.0, f"p={row['p']}")
    sub = (row["sub_items"] or [{}])[0]
    check("A4 小问明细只取终态（暂记 2 分不进小问均值）",
          sub.get("n") == 1 and sub.get("mean") == 6.0,
          f"sub={sub}")

    # ═══════════════════════════════════════════════════════
    #  B. 成绩汇总：总分不吞暂记分
    # ═══════════════════════════════════════════════════════
    from apps.response.services import ResponseService  # noqa: E402

    t1 = ResponseService.recalc_total(
        org_id=org.id, assignment_id=aid, student_id=s1.id)
    t2 = ResponseService.recalc_total(
        org_id=org.id, assignment_id=aid, student_id=s2.id)
    t3 = ResponseService.recalc_total(
        org_id=org.id, assignment_id=aid, student_id=s3.id)
    check("B1 已自动批改：总分 6", t1 is not None and t1.total_score == 6,
          f"{getattr(t1, 'total_score', None)}")
    check("B2 未批：总分 0 且 blank_count=1（未作答是真未作答）",
          t2 is not None and t2.total_score == 0 and t2.blank_count == 1,
          f"total={getattr(t2, 'total_score', None)} "
          f"blank={getattr(t2, 'blank_count', None)}")
    check("B3 待复核：暂记 2 分**不**进总分",
          t3 is not None and t3.total_score == 0,
          f"total={getattr(t3, 'total_score', None)}")
    check("B4 待复核不计入 wrong_count（它不是定论）",
          t3 is not None and t3.wrong_count == 0,
          f"wrong={getattr(t3, 'wrong_count', None)}")

    # ═══════════════════════════════════════════════════════
    #  C. 错题统计：answered / wrong / correct_rate
    # ═══════════════════════════════════════════════════════
    from apps.analytics.models import QuestionErrorStat  # noqa: E402
    from apps.analytics.services import (  # noqa: E402
        recalc_question_error_stats,
    )

    recalc_question_error_stats(org_id=org.id, assignment_id=aid)
    qes = QuestionErrorStat.objects.for_org(org.id).filter(
        scope_id=aid, question_id=item.question_id).first()
    check("C1 answered = 有作答 ∪ 有终态判分 = 2（未批那份不算作答）",
          qes is not None and qes.answered_count == 2,
          f"answered={getattr(qes, 'answered_count', None)}")
    check("C2 wrong_count = 0（待复核不是答错）",
          qes is not None and qes.wrong_count == 0,
          f"wrong={getattr(qes, 'wrong_count', None)}")
    check("C3 correct_rate 的分母是判过的人（1 人全对 → 1.0）",
          qes is not None and qes.correct_rate == Decimal("1"),
          f"rate={getattr(qes, 'correct_rate', None)}")
    check("C4 blank_count = 1",
          qes is not None and qes.blank_count == 1,
          f"blank={getattr(qes, 'blank_count', None)}")

    # ═══════════════════════════════════════════════════════
    #  D. 试卷信度/难度：样本人数只数有终态成绩的人
    # ═══════════════════════════════════════════════════════
    from apps.analytics.selectors import MeasurementSelector  # noqa: E402

    rep = MeasurementSelector.for_assignment(org.id, aid)
    check("D1 student_count 只数有终态成绩的人（1 人，不是 3 人）",
          rep.get("student_count") == 1,
          f"student_count={rep.get('student_count')}")

    # ═══════════════════════════════════════════════════════
    #  E. 掌握度取样：待复核那份不产生样本
    # ═══════════════════════════════════════════════════════
    from apps.analytics.services import _fetch_answer_rows  # noqa: E402

    rows_s1 = _fetch_answer_rows(
        org_id=org.id, student_id=s1.id, paper_item_ids=[item.id],
        since=timezone.now() - timedelta(days=30))
    rows_s3 = _fetch_answer_rows(
        org_id=org.id, student_id=s3.id, paper_item_ids=[item.id],
        since=timezone.now() - timedelta(days=30))
    check("E1 已自动批改的那份有掌握度样本", len(rows_s1) == 1,
          f"len={len(rows_s1)}")
    check("E2 待复核那份**不**产生掌握度样本", len(rows_s3) == 0,
          f"len={len(rows_s3)}")

    # ★ 无论上面成败，一律回滚：真库里不留这套自建机构
    transaction.set_rollback(True)

print(f"\n== 统计口径判据：{passed} 通过 / {len(failed)} 失败 ==")
if failed:
    for name in failed:
        print("  -", name)
    sys.exit(1)
