"""批改中心跨班待批队列测试。"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.assignment.models import AssignmentStudent
from apps.assignment.services import AssignmentService
from apps.common.constants import PaperStatus, QuestionStatus, QuestionType, ScoreState
from apps.grading.models import ScoreResult
from apps.org.models import Classroom, ClassroomStudent, Org, OrgType
from apps.paper.models import Paper, PaperItem
from apps.questionbank.models import Question, QuestionOption
from apps.questionbank.services import QuestionBankService

pytestmark = pytest.mark.django_db


def test_grading_board_scopes_to_owner_and_aggregates_pending_counts():
    org = Org.objects.create(name="批改中心测试校", type=OrgType.SCHOOL)
    t1 = User.objects.create(username="gb_t1", org=org, role=Role.TEACHER, real_name="甲师")
    t2 = User.objects.create(username="gb_t2", org=org, role=Role.TEACHER, real_name="乙师")
    c1 = Classroom.objects.create(org=org, name="一班", academic_year="2026-2027", owner=t1)
    c2 = Classroom.objects.create(org=org, name="二班", academic_year="2026-2027", owner=t2)
    ClassroomStudent.objects.create(org=org, classroom=c1, student_no="202601", name="生A")
    ClassroomStudent.objects.create(org=org, classroom=c2, student_no="202602", name="生B")

    bank = QuestionBankService.require_private_bank(org.id)
    q1 = Question.objects.create(
        org=org,
        bank=bank,
        type=QuestionType.SHORT_ANSWER,
        stem_text="简答题",
        stem_html="<p>简答题</p>",
        answer={"text": "标准答案"},
        status=QuestionStatus.APPROVED,
        created_by=t1,
    )
    q2 = Question.objects.create(
        org=org,
        bank=bank,
        type=QuestionType.SINGLE_CHOICE,
        stem_text="选择题",
        stem_html="<p>选择题</p>",
        answer={"value": "A"},
        status=QuestionStatus.APPROVED,
        created_by=t2,
    )
    for j, lbl in enumerate(("A", "B", "C", "D")):
        QuestionOption.objects.create(org=org, question=q2, label=lbl, content_text=lbl, sort_order=j)

    p1 = Paper.objects.create(org=org, title="甲卷", status=PaperStatus.FINALIZED, created_by=t1)
    pi1 = PaperItem.objects.create(
        org=org, paper=p1, question=q1, seq=1, score=10,
        snapshot_json={"type": QuestionType.SHORT_ANSWER, "stem_text": "简答题"},
    )
    p2 = Paper.objects.create(org=org, title="乙卷", status=PaperStatus.FINALIZED, created_by=t2)
    PaperItem.objects.create(
        org=org, paper=p2, question=q2, seq=1, score=5,
        snapshot_json={"type": QuestionType.SINGLE_CHOICE, "stem_text": "选择题"},
    )

    now = timezone.now()
    a1 = AssignmentService.create_assignment(
        org_id=org.id, paper_id=p1.id, classroom_id=c1.id, title="甲的待批作业",
        start_at=now - timedelta(hours=1), end_at=now + timedelta(hours=2),
        shuffle_questions=True, created_by_id=t1.id,
    )
    a2 = AssignmentService.create_assignment(
        org_id=org.id, paper_id=p2.id, classroom_id=c2.id, title="乙的作业",
        start_at=now - timedelta(hours=1), end_at=now + timedelta(hours=2),
        shuffle_questions=True, created_by_id=t2.id,
    )
    AssignmentService.publish(org_id=org.id, assignment_id=a1.id, operator_id=t1.id)
    AssignmentService.publish(org_id=org.id, assignment_id=a2.id, operator_id=t2.id)

    s1 = AssignmentStudent.objects.for_org(org.id).filter(assignment=a1).first()
    AssignmentService.mark_submitted(org_id=org.id, assignment_id=a1.id, student_id=s1.student_id)

    # 创建一条 NEEDS_REVIEW 且带待核实 AI 错因线索的评分
    ScoreResult.objects.create(
        org=org,
        assignment=a1,
        student_id=s1.student_id,
        paper_item=pi1,
        score=0,
        max_score=10,
        state=ScoreState.NEEDS_REVIEW,
        deduction_reasons=[{"tag": "概念混淆", "tag_kind": "LEARNING", "tag_source": "AI"}],
    )

    client = APIClient()
    client.force_authenticate(user=t1)
    res = client.get("/api/v1/grading/board/?scope=todo")
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["totals"]["assignments_todo"] == 1
    assert data["totals"]["needs_review"] == 1
    assert data["totals"]["pending_ai_tags"] == 1
    assert [it["assignment_id"] for it in data["items"]] == [a1.id]
