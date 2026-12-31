"""AssignmentSelector 只读查询单元测试。"""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import Role, User
from apps.assignment.models import AssignmentStudent
from apps.assignment.selectors import AssignmentSelector
from apps.assignment.services import AssignmentService
from apps.common.constants import HandInStatus, PaperStatus, QuestionStatus, QuestionType
from apps.org.models import Classroom, ClassroomStudent, Org, OrgType
from apps.paper.models import Paper, PaperItem
from apps.questionbank.models import Question
from apps.questionbank.services import QuestionBankService


@pytest.mark.django_db
def test_assignment_selector_scoping_and_stats():
    org = Org.objects.create(name="Selector测试校", type=OrgType.SCHOOL)
    t1 = User.objects.create_user(
        username="sel_t1", password="p", role=Role.TEACHER, org_id=org.id
    )
    t2 = User.objects.create_user(
        username="sel_t2", password="p", role=Role.TEACHER, org_id=org.id
    )
    c1 = Classroom.objects.create(org=org, name="一班", academic_year="2026-2027", owner=t1)
    c2 = Classroom.objects.create(org=org, name="二班", academic_year="2026-2027", owner=t2)
    ClassroomStudent.objects.create(org=org, classroom=c1, student_no="202601", name="甲生")
    ClassroomStudent.objects.create(org=org, classroom=c1, student_no="202602", name="乙生")
    ClassroomStudent.objects.create(org=org, classroom=c2, student_no="202603", name="丙生")

    bank = QuestionBankService.require_private_bank(org.id)
    q = Question.objects.create(
        org=org,
        bank=bank,
        type=QuestionType.SINGLE_CHOICE,
        stem_text="1+1=?",
        answer={"choice": "A"},
        status=QuestionStatus.APPROVED,
        created_by=t1,
    )
    p1 = Paper.objects.create(org=org, title="卷1", status=PaperStatus.FINALIZED, created_by=t1)
    PaperItem.objects.create(org=org, paper=p1, question=q, seq=1, score=5, snapshot_json={})
    p1.recalc_totals()

    now = timezone.now()
    a1 = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=p1.id,
        classroom_id=c1.id,
        title="甲班作业",
        start_at=now - timedelta(hours=1),
        end_at=now + timedelta(hours=2),
        shuffle_questions=True,
        created_by_id=t1.id,
    )
    a2 = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=p1.id,
        classroom_id=c2.id,
        title="乙班作业",
        start_at=now - timedelta(hours=1),
        end_at=now + timedelta(hours=2),
        shuffle_questions=True,
        created_by_id=t2.id,
    )
    AssignmentService.publish(org_id=org.id, assignment_id=a1.id, operator_id=t1.id)
    AssignmentService.publish(org_id=org.id, assignment_id=a2.id, operator_id=t2.id)

    # list_assignments 隔离：t1 只看自己的 a1
    t1_list = list(AssignmentSelector.list_assignments(org.id, user=t1))
    assert [x.id for x in t1_list] == [a1.id]

    students = list(AssignmentSelector.list_assignment_students(org.id, a1.id))
    assert len(students) == 2

    # 1 人提交，1 人登记 MISSING
    AssignmentService.mark_submitted(
        org_id=org.id, assignment_id=a1.id, student_id=students[0].student_id
    )
    AssignmentService.set_hand_in(
        org_id=org.id,
        assignment_id=a1.id,
        student_ids=[students[1].student_id],
        status=HandInStatus.MISSING,
        operator_id=t1.id,
    )

    counts = AssignmentSelector.hand_in_counts_for_assignments(org.id, [a1.id])
    assert counts[a1.id] == (1, 2)

    sub_stats = AssignmentSelector.submission_stats(org.id, a1.id)
    assert sub_stats["total"] == 2
    assert sub_stats["submitted"] == 1
    assert sub_stats["pending"] == 1

    hi_stats = AssignmentSelector.hand_in_stats(org.id, a1.id)
    assert hi_stats == {"total": 2, "handed": 1, "missing": 1, "unknown": 0, "unbound": 0}
    assert AssignmentSelector.missing_list(org.id, a1.id)[0]["student_no"] == "202602"
    assert AssignmentSelector.get_assignment_student(org.id, a1.id, students[0].student_id) is not None
    assert AssignmentSelector.get_assignment(org.id, a1.id) is not None
