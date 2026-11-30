# -*- coding: utf-8 -*-
"""准备「五步精准作业闭环」截图演示数据（幂等，可重复运行）。

只做新增：演示卷 → 演示作业 → 作答/部分批改 → 学情 → 回流练习。
所有对象使用固定标题/编号识别，重复运行不会再造第二套。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import timedelta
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

from django.utils import timezone  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.analytics.models import KnowledgeMastery  # noqa: E402
from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.assignment.services import AssignmentService  # noqa: E402
from apps.common.config import get_config  # noqa: E402
from apps.common.constants import (  # noqa: E402
    AssignmentStudentStatus,
    ComposeMode,
    PaperStatus,
)
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.services import GradingService  # noqa: E402
from apps.knowledge.models import KnowledgeNode  # noqa: E402
from apps.org.models import Classroom, ClassroomStudent  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.practice.models import PracticeSet, PracticeSetItem, STRUCTURE_CONSTRAINT  # noqa: E402
from apps.practice.services import PracticeService  # noqa: E402
from apps.practice.tokens import issue_entry_code  # noqa: E402
from apps.response.models import Response  # noqa: E402

ORG_ID = 1
CLASSROOM_ID = 257
STUDENT_ID = 625
SOURCE_PAPER_ID = 404

PAPER_TITLE = "演示·机械基础·齿轮传动专项卷"
ASSIGNMENT_TITLE = "演示作业·齿轮传动随堂练"
PRACTICE_PAPER_TITLE = "演示·个性化练习卷·齿轮传动"
PRACTICE_SERIAL = "DEMO-PRACTICE-001"
NODES = [2841, 2839, 4]

OUT = r"D:\tiku\.cache\demo_flow.json"


def clone_paper(*, src: Paper, title: str, rationale: dict,
                personalized: bool = False, owner=None, source_paper=None) -> Paper:
    paper = Paper.objects.filter(org_id=ORG_ID, title=title).first()
    if paper is not None:
        return paper
    paper = Paper.objects.create(
        org_id=ORG_ID,
        course=src.course,
        subject=src.subject,
        grade_band=src.grade_band,
        title=title,
        purpose=src.purpose,
        total_score=src.total_score,
        target_total_score=src.target_total_score,
        item_count=src.item_count,
        difficulty_expect=src.difficulty_expect,
        compose_mode=ComposeMode.RULE,
        compose_config=dict(src.compose_config or {}),
        random_seed=src.random_seed,
        compose_rationale=rationale,
        knowledge_coverage=dict(src.knowledge_coverage or {}),
        layout_config=dict(src.layout_config or {}),
        is_personalized=personalized,
        owner_student=owner,
        source_paper=source_paper,
        status=PaperStatus.FINALIZED,
        finalized_at=timezone.now(),
        created_by_id=ADMIN_ID,
    )
    for it in src.items.all().order_by("seq"):
        PaperItem.objects.create(
            org_id=ORG_ID,
            paper=paper,
            question=it.question,
            section_title=it.section_title,
            seq=it.seq,
            score=it.score,
            snapshot_json=dict(it.snapshot_json or {}),
            layout_flags=list(it.layout_flags or []),
            figure_display_scale=dict(it.figure_display_scale or {}),
            option_order=list(it.option_order or []),
            group_key=it.group_key,
        )
    return paper


def ensure_mastery(student, calc_version: str) -> None:
    for nid in NODES:
        KnowledgeMastery.objects.update_or_create(
            org_id=ORG_ID, student=student, knowledge_node_id=nid,
            defaults={
                "mastery": Decimal("0.350"),
                "confidence": Decimal("0.900"),
                "effective_samples": Decimal("20.00"),
                "answered_count": 20,
                "correct_rate": Decimal("0.3500"),
                "calc_version": calc_version,
            },
        )


def main() -> None:
    global ADMIN_ID
    admin = User.objects.get(username="admin")
    ADMIN_ID = admin.id
    student = User.objects.get(pk=STUDENT_ID)
    classroom = Classroom.objects.get(pk=CLASSROOM_ID)
    roster = ClassroomStudent.objects.filter(
        org_id=ORG_ID, classroom=classroom, student=student, status="ACTIVE"
    ).first()
    if roster is None:
        raise RuntimeError("演示学生不在班级 257 的 ACTIVE 名册中")

    src = Paper.objects.get(pk=SOURCE_PAPER_ID)
    paper = clone_paper(
        src=src,
        title=PAPER_TITLE,
        rationale={
            "mode": "RULE",
            "note": "演示用：按机械基础章节与题型配额组卷，覆盖齿轮传动薄弱点",
        },
    )

    assignment = Assignment.objects.filter(org_id=ORG_ID, title=ASSIGNMENT_TITLE).first()
    if assignment is None:
        now = timezone.now()
        assignment = AssignmentService.create_assignment(
            org_id=ORG_ID,
            paper_id=paper.id,
            classroom_id=CLASSROOM_ID,
            title=ASSIGNMENT_TITLE,
            start_at=now - timedelta(hours=1),
            end_at=now + timedelta(days=7),
            shuffle_questions=True,
            shuffle_options=False,
            auto_grade_on_submit=False,
            auto_practice=True,
            created_by_id=ADMIN_ID,
        )
        AssignmentService.publish(
            org_id=ORG_ID,
            assignment_id=assignment.id,
            operator_id=ADMIN_ID,
            student_ids=[student.id],
        )

    calc_version = get_config("mastery.calc_version")
    ensure_mastery(student, calc_version)

    scored_item_ids: list[int] = []
    if not Response.objects.filter(org_id=ORG_ID, assignment=assignment, student=student).exists():
        items = list(PaperItem.objects.filter(paper=paper).order_by("seq")[:12])
        now = timezone.now()
        for idx, it in enumerate(items):
            Response.objects.create(
                org_id=ORG_ID,
                assignment=assignment,
                student=student,
                paper_item=it,
                source="ONLINE",
                answer_raw="A",
                answer_normalized="A",
                answer_json={},
                answered_at=now,
            )
            # 前 10 题给终态分，后 2 题留待批改工作台演示人工处理。
            if idx < 10:
                is_correct = idx % 2 == 0
                ScoreResult.objects.create(
                    org_id=ORG_ID,
                    assignment=assignment,
                    student=student,
                    paper_item=it,
                    response=Response.objects.filter(
                        org_id=ORG_ID, assignment=assignment,
                        student=student, paper_item=it,
                    ).first(),
                    score=it.score if is_correct else Decimal("0"),
                    max_score=it.score,
                    is_correct=is_correct,
                    method="AUTO_EXACT",
                    state="AUTO_GRADED",
                    graded_at=now,
                )
                scored_item_ids.append(it.id)
        AssignmentStudent.objects.filter(org_id=ORG_ID, assignment=assignment, student=student).update(
            status=AssignmentStudentStatus.SUBMITTED,
            submitted_at=now,
            entered_at=now,
        )
        GradingService.after_score_change(
            org_id=ORG_ID,
            student_id=student.id,
            paper_item_ids=scored_item_ids,
            assignment_id=assignment.id,
            trigger="DEMO_SETUP",
        )

    practice_paper = clone_paper(
        src=src,
        title=PRACTICE_PAPER_TITLE,
        rationale={
            "mode": "WEAK_FIRST",
            "note": "演示回流：针对齿轮传动、润滑与密封等薄弱知识点生成",
        },
        personalized=True,
        owner=student,
        source_paper=src,
    )

    ps = PracticeSet.objects.filter(org_id=ORG_ID, serial_no=PRACTICE_SERIAL).first()
    if ps is None:
        ps = PracticeSet.objects.create(
            org_id=ORG_ID,
            student=student,
            source_assignment=assignment,
            source_paper=src,
            paper=practice_paper,
            target_nodes=NODES,
            status="TEACHER_APPROVED",
            serial_no=PRACTICE_SERIAL,
            gen_config={
                "constraint": STRUCTURE_CONSTRAINT,
                "mastery_snapshot": {str(nid): "0.35" for nid in NODES},
                "strategy": "WEAK_FIRST",
            },
            created_by_id=ADMIN_ID,
        )
        node_objs = [KnowledgeNode.objects.get(pk=nid) for nid in NODES]
        for idx, it in enumerate(practice_paper.items.all().order_by("seq")):
            PracticeSetItem.objects.create(
                org_id=ORG_ID,
                practice_set=ps,
                paper_item=it,
                target_node=node_objs[idx % len(node_objs)],
                reason=f"演示回流：{node_objs[idx % len(node_objs)].name} 掌握度偏低，优先巩固",
            )

    publish_res = PracticeService.publish(
        org_id=ORG_ID,
        practice_set_id=ps.id,
        operator_id=ADMIN_ID,
        title="演示回流·专属精准练习",
    )

    # 让教师端「效果追踪」有可读数字；这是演示数据，不参与任何验收台账。
    ps.effect_delta = {
        "nodes": {
            str(nid): {
                "before": 0.35,
                "after": 0.55 + idx * 0.05,
                "delta": 0.20 + idx * 0.05,
            }
            for idx, nid in enumerate(NODES)
        },
        "completed": True,
        "final_scores": 10,
        "total_items": 20,
    }
    ps.effect_measured_at = timezone.now()
    ps.save(update_fields=["effect_delta", "effect_measured_at", "updated_at"])

    result = {
        "paper_id": paper.id,
        "assignment_id": assignment.id,
        "assignment_publish_token": assignment.publish_token,
        "practice_set_id": ps.id,
        "practice_assignment_id": publish_res["assignment_id"],
        "practice_publish_token": publish_res["publish_token"],
        "entry_code": issue_entry_code(org_id=ORG_ID, classroom_id=CLASSROOM_ID),
        "classroom_id": CLASSROOM_ID,
        "classroom_name": classroom.name,
        "student_id": student.id,
        "student_no": roster.student_no,
        "student_name": roster.name,
        "scored_items": len(scored_item_ids),
        "pending_items": 2,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n演示数据已写入 {OUT}")


if __name__ == "__main__":
    main()
