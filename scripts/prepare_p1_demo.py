# -*- coding: utf-8 -*-
"""P1 演示造数：主观题建议分 + 双评 + 答案聚类的可连续演示数据。

★ 幂等：按固定标题 / 固定作答文本定位，重复运行不会造第二套。

★★ 这套数据刻意做成「真实工作的第一天」：

   · 8 名学生全部已交卷；
   · 第 1 题（整题，2 个小问）**大部分没有评分记录** —— 主观题在教师
     动手前本来就没有行，这正是判断「按坐标取建议」是否可用的场景；
   · 3 名学生已人工录过逐问分，且**同一簇内分数不同**（10 与 6），
     用来演示「同簇分数分散 = 评分标准可能有歧义」这个信号；
   · 作答分成 4 组：完全一致 ×3、写法相近 ×1、另一答案 ×2、白卷 ×1。

   第 2 题（独立计算题，8 分）**一条评分记录都没有**，专门验证
   「后端先补 PENDING 空行再出建议」这条路径。
"""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1",
    "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou",
    "ZF_DB_USER": "zhifou",
    "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

_db = settings.DATABASES["default"]
print(f"连库自检 {_db['HOST']}:{_db['PORT']}/{_db['NAME']}")
assert str(_db["PORT"]) == "15433", "端口不是 15433，拒绝继续（会连到别的库）"

from django.utils import timezone  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.assignment.services import AssignmentService  # noqa: E402
from apps.common.constants import (  # noqa: E402
    AssignmentStatus,
    AssignmentStudentStatus,
    ComposeMode,
    PaperStatus,
)
from apps.grading.services import GradingService  # noqa: E402
from apps.org.models import Classroom, ClassroomStudent  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.paper.services import PaperService  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402
from apps.questionbank.stem import stem_hash  # noqa: E402
from apps.response.models import Response  # noqa: E402

ORG_ID = 1
CLASSROOM_ID = 257
SOURCE_PAPER_ID = 404
STUDENT_LIMIT = 8

PAPER_TITLE = "演示·P1·齿轮传动简答专项卷"
ASSIGNMENT_TITLE = "演示作业·P1·主观题建议与聚类"

Q1_STEM = (
    "【演示·整题】一对标准直齿圆柱齿轮，z1=20，z2=60。"
    "写出传动比的计算方法，并判断该对齿轮是减速还是增速传动。"
)
Q2_STEM = (
    "【演示·独立题】一对标准直齿圆柱齿轮，模数 m=3mm，z1=20，z2=60。"
    "求两轮分度圆直径 d1、d2 与中心距 a，写出计算过程。"
)

Q1_SUBS = [
    {
        "no": 1, "qtype": "SHORT_ANSWER", "score": "4",
        "stem_text": "写出传动比 i 的计算公式。",
        "answer_text": "i = n1/n2 = z2/z1（齿数比）",
    },
    {
        "no": 2, "qtype": "SHORT_ANSWER", "score": "6",
        "stem_text": "代入 z1=20、z2=60 计算 i，并判断减速还是增速。",
        "answer_text": "i = 60/20 = 3 > 1，故为减速传动",
    },
]
Q1_TOTAL = "10"

Q2_ANSWER = (
    "d1 = m·z1 = 3×20 = 60mm；d2 = m·z2 = 3×60 = 180mm；"
    "a = (d1+d2)/2 = (60+180)/2 = 120mm"
)

# ── 作答分组（相似度已实测：A↔Ap ≈ 0.67 → 合并为「写法相近」；
#    A↔B ≈ 0.24、A↔C ≈ 0.08 → 各自成簇）──
ANS_A = ("i=n1/n2=z2/z1",
         "i=z2/z1=60/20=3，i>1，故为减速传动")
ANS_A_NEAR = ("i=n1/n2=z2/z1",
              "i=60/20=3，因为 i>1，所以是减速传动")
ANS_B = ("i=z1/z2，也就是主动轮齿数除以被动轮齿数",
         "i=20/60=0.333，i<1，属于增速传动，转速升高扭矩下降")
ANS_C = ("齿轮传动比等于被动轮齿数比主动轮齿数",
         "60除以20等于3，大于1是减速")

#: 第 1 题逐问分（键是学生序号，从 0 起）——只给需要演示「同簇分数分散」的三个人
Q1_SCORES = {1: ("4", "6"), 2: ("2", "4"), 5: ("2", "2")}

OUT = r"D:\tiku\.cache\p1_demo.json"


def _ensure_question(*, course, subject, grade_band, qtype, stem,
                     answer_text, sub_questions, created_by) -> Question:
    q = Question.objects.for_org(ORG_ID).filter(stem_hash=stem_hash(stem)).first()
    if q is not None:
        return q
    return Question.objects.create(
        org_id=ORG_ID,
        course=course,
        subject=subject,
        grade_band=grade_band,
        type=qtype,
        stem_html=stem,
        stem_text=stem,
        stem_hash=stem_hash(stem),
        answer={},
        answer_text=answer_text,
        explanation_text="",
        explanation_html="",
        sub_questions=sub_questions,
        sub_count=len(sub_questions),
        created_by_id=created_by,
    )


def _ensure_paper(*, src: Paper, created_by, q1: Question, q2: Question) -> Paper:
    paper = Paper.objects.filter(org_id=ORG_ID, title=PAPER_TITLE).first()
    if paper is not None:
        return paper
    paper = Paper.objects.create(
        org_id=ORG_ID,
        course=src.course,
        subject=src.subject,
        grade_band=src.grade_band,
        title=PAPER_TITLE,
        purpose=src.purpose,
        total_score=Decimal(Q1_TOTAL) + Decimal("8"),
        target_total_score=Decimal(Q1_TOTAL) + Decimal("8"),
        item_count=2,
        difficulty_expect=src.difficulty_expect,
        compose_mode=ComposeMode.MANUAL
        if hasattr(ComposeMode, "MANUAL") else ComposeMode.RULE,
        compose_config={"note": "P1 演示卷：2 道主观题（1 整题 + 1 独立题）"},
        random_seed=src.random_seed,
        layout_config={},
        status=PaperStatus.FINALIZED,
        finalized_at=timezone.now(),
        created_by_id=created_by,
    )
    for seq, (q, score, section) in enumerate(
        [(q1, Q1_TOTAL, "四、简答题"), (q2, "8", "五、计算题")], 1
    ):
        PaperItem.objects.create(
            org_id=ORG_ID,
            paper=paper,
            question=q,
            section_title=section,
            seq=seq,
            score=Decimal(score),
            snapshot_json=PaperService._build_snapshot(q),
            layout_flags=[],
        )
    paper.recalc_totals(save=True)
    return paper


def main() -> None:
    admin = User.objects.get(username="admin")
    classroom = Classroom.objects.get(pk=CLASSROOM_ID)
    src = Paper.objects.get(pk=SOURCE_PAPER_ID)

    roster = list(
        ClassroomStudent.objects.filter(
            org_id=ORG_ID, classroom=classroom, status="ACTIVE"
        ).order_by("student_no")[:STUDENT_LIMIT]
    )
    if len(roster) < STUDENT_LIMIT:
        raise RuntimeError(
            f"班级 {CLASSROOM_ID} 的 ACTIVE 学生不足 {STUDENT_LIMIT} 人")

    q1 = _ensure_question(
        course=src.course, subject=src.subject, grade_band=src.grade_band,
        qtype="SHORT_ANSWER", stem=Q1_STEM,
        answer_text="i = z2/z1 = 60/20 = 3 > 1，减速传动",
        sub_questions=Q1_SUBS, created_by=admin.id,
    )
    q2 = _ensure_question(
        course=src.course, subject=src.subject, grade_band=src.grade_band,
        qtype="CALCULATION", stem=Q2_STEM,
        answer_text=Q2_ANSWER, sub_questions=[], created_by=admin.id,
    )
    paper = _ensure_paper(src=src, created_by=admin.id, q1=q1, q2=q2)
    item1, item2 = list(paper.items.order_by("seq"))

    assignment = Assignment.objects.filter(
        org_id=ORG_ID, title=ASSIGNMENT_TITLE).first()
    if assignment is None:
        now = timezone.now()
        assignment = AssignmentService.create_assignment(
            org_id=ORG_ID,
            paper_id=paper.id,
            classroom_id=CLASSROOM_ID,
            title=ASSIGNMENT_TITLE,
            start_at=now - timezone.timedelta(hours=2),
            end_at=now + timezone.timedelta(days=7),
            # ★ 纯线上作业：不绑答题卡也能发布（发布门禁要求「绑卡或开乱序」，
            #   两者都不满足会被拒绝）。本演示只走线上作答。
            shuffle_questions=True,
            shuffle_options=False,
            auto_grade_on_submit=False,
            auto_practice=False,
            created_by_id=admin.id,
        )
    # ★ 上一次可能建好了作业但发布失败（例如门禁未过），这里补发。
    #   只在「还没发布」时发，重复跑不会重复发。
    if assignment.status != AssignmentStatus.PUBLISHED:
        # 发布门禁要求「绑了答题卡」或「开了逐生乱序」（二选一）。
        # 本演示是纯线上作业，显式打开乱序以满足门禁。
        if not assignment.shuffle_questions:
            assignment.shuffle_questions = True
            assignment.save(update_fields=["shuffle_questions", "updated_at"])
        AssignmentService.publish(
            org_id=ORG_ID,
            assignment_id=assignment.id,
            operator_id=admin.id,
            student_ids=[r.student_id for r in roster],
        )
        assignment.refresh_from_db()

    # ── 作答 ──
    now = timezone.now()
    answers = [ANS_A, ANS_A, ANS_A, ANS_A_NEAR, ANS_B, ANS_B, None, ANS_C]
    created_resp = 0
    for idx, r in enumerate(roster):
        pair = answers[idx]
        if pair is not None:
            aj = {"subs": {
                "1": {"text": pair[0]},
                "2": {"text": pair[1]},
            }}
            _resp, made = Response.objects.get_or_create(
                org_id=ORG_ID, assignment=assignment, student_id=r.student_id,
                paper_item=item1,
                defaults={
                    "source": "ONLINE",
                    "answer_raw": json.dumps(aj, ensure_ascii=False),
                    "answer_normalized": "",
                    "answer_json": aj,
                    "answered_at": now,
                },
            )
            created_resp += int(made)

        # 第 2 题：全班都答了，但一条评分记录都没有（验证补行路径）
        q2_aj = {"text": Q2_ANSWER if idx % 3 else
                 "d1=3×20=60mm，d2=3×60=180mm，a=120mm"}
        Response.objects.get_or_create(
            org_id=ORG_ID, assignment=assignment, student_id=r.student_id,
            paper_item=item2,
            defaults={
                "source": "ONLINE",
                "answer_raw": json.dumps(q2_aj, ensure_ascii=False),
                "answer_normalized": "",
                "answer_json": q2_aj,
                "answered_at": now,
            },
        )

    AssignmentStudent.objects.filter(
        org_id=ORG_ID, assignment=assignment,
    ).update(
        status=AssignmentStudentStatus.SUBMITTED,
        entered_at=now, submitted_at=now,
    )

    # ── 第 1 题：三个人已录逐问分（同簇内 10 / 6 分 → 分散信号）──
    scored = 0
    for idx, (s1, s2) in Q1_SCORES.items():
        r = roster[idx]
        GradingService.enter_manual_score(
            org_id=ORG_ID,
            assignment_id=assignment.id,
            student_id=r.student_id,
            paper_item_id=item1.id,
            sub_scores={1: Decimal(s1), 2: Decimal(s2)},
            operator_id=admin.id,
            reason="P1 演示：人工逐问录分",
        )
        scored += 1

    result = {
        "paper_id": paper.id,
        "assignment_id": assignment.id,
        "item1_id": item1.id,
        "item1_max": str(item1.score),
        "item2_id": item2.id,
        "item2_max": str(item2.score),
        "classroom_id": CLASSROOM_ID,
        "classroom_name": classroom.name,
        "students": [
            {"idx": i, "student_id": r.student_id, "no": r.student_no,
             "name": r.name,
             "q1_scored": (Q1_SCORES.get(i)),
             "answer_group": ["A", "A", "A", "A~", "B", "B", "blank", "C"][i]}
            for i, r in enumerate(roster)
        ],
        "responses_created": created_resp,
        "q1_rows_created": scored,
        "q2_rows_created": 0,
        "expected_clusters": [
            {"method": "near", "size": 4, "note": "A 组 3 人 + 写法相近 1 人"},
            {"method": "exact", "size": 2, "note": "B 组（判成增速）"},
            {"method": "exact", "size": 1, "note": "C 组（口语化）"},
            {"method": "blank", "size": 1, "note": "白卷"},
        ],
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n演示数据已写入 {OUT}")


if __name__ == "__main__":
    main()
