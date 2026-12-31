"""发布任务、逐生乱序映射 · 模型测试。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import Role, User
from apps.assignment.models import Assignment, AssignmentStudent
from apps.common.constants import (
    AssignmentStatus,
    AssignmentStudentStatus,
    HandInSource,
    HandInStatus,
    PaperStatus,
)
from apps.common.exceptions import ValidationFailed, ZfError
from apps.org.models import Classroom, Org, OrgType
from apps.paper.models import Paper

pytestmark = pytest.mark.django_db


def _make_base():
    org = Org.objects.create(name="模型测试校", type=OrgType.SCHOOL)
    teacher = User.objects.create(
        username="m_assign_t1", org=org, role=Role.TEACHER, real_name="张老师"
    )
    classroom = Classroom.objects.create(
        org=org, name="机电1班", academic_year="2026-2027", owner=teacher
    )
    draft_paper = Paper.objects.create(
        org=org, title="草稿卷", status=PaperStatus.DRAFT, created_by=teacher
    )
    ready_paper = Paper.objects.create(
        org=org, title="定稿卷", status=PaperStatus.FINALIZED, created_by=teacher
    )
    return org, teacher, classroom, draft_paper, ready_paper


def test_assignment_is_open_at_left_closed_right_open():
    org, teacher, classroom, _, ready_paper = _make_base()
    now = timezone.now()
    a = Assignment.objects.create(
        org=org,
        paper=ready_paper,
        classroom=classroom,
        title="边界测验",
        start_at=now,
        end_at=now + timedelta(hours=1),
        created_by=teacher,
    )
    assert a.is_open_at(now) is True
    assert a.is_open_at(now - timedelta(seconds=1)) is False
    assert a.is_open_at(now + timedelta(hours=1)) is False


def test_assignment_model_publish_gates():
    org, teacher, classroom, draft_paper, ready_paper = _make_base()
    now = timezone.now()
    a_draft = Assignment.objects.create(
        org=org,
        paper=draft_paper,
        classroom=classroom,
        title="未定稿作业",
        start_at=now,
        end_at=now + timedelta(hours=1),
        shuffle_questions=True,
        created_by=teacher,
    )
    with pytest.raises(ZfError) as exc:
        a_draft.publish()
    assert exc.value.zf_code == "ASSIGNMENT.PAPER_NOT_FINALIZED"

    a_no_card = Assignment.objects.create(
        org=org,
        paper=ready_paper,
        classroom=classroom,
        title="缺卡无乱序",
        start_at=now,
        end_at=now + timedelta(hours=1),
        created_by=teacher,
    )
    with pytest.raises(ZfError) as exc2:
        a_no_card.publish()
    assert exc2.value.zf_code == "SHEET.BIND_MISMATCH"

    a_online = Assignment.objects.create(
        org=org,
        paper=ready_paper,
        classroom=classroom,
        title="纯线上乱序",
        start_at=now,
        end_at=now + timedelta(hours=1),
        shuffle_questions=True,
        created_by=teacher,
    )
    a_online.publish()
    assert a_online.status == AssignmentStatus.PUBLISHED
    assert a_online.published_at is not None


def test_assignment_student_mapping_and_effective_hand_in():
    org, teacher, classroom, _, ready_paper = _make_base()
    now = timezone.now()
    a = Assignment.objects.create(
        org=org,
        paper=ready_paper,
        classroom=classroom,
        title="映射与收交",
        start_at=now,
        end_at=now + timedelta(hours=1),
        created_by=teacher,
    )
    stu = User.objects.create(
        username="m_assign_s1", org=org, role=Role.STUDENT, real_name="学生甲"
    )
    row = AssignmentStudent.objects.create(
        org=org,
        assignment=a,
        student=stu,
        student_no="2026001",
        student_name="学生甲",
        question_order=[101, 102],
        option_order={"101": ["C", "A", "B", "D"]},
    )

    assert row.paper_item_id_at(1) == 101
    assert row.paper_item_id_at(2) == 102
    assert row.paper_item_id_at(0) is None
    assert row.paper_item_id_at(3) is None
    assert row.option_labels_for(101) == ["C", "A", "B", "D"]
    assert row.option_labels_for(999) == []
    assert row.is_shuffled() is True

    # 收交四态优先级：未登记 → 教师未交 → 教师已交 → 系统提交覆盖教师未交
    assert row.effective_hand_in() == HandInStatus.UNKNOWN
    row.hand_in = HandInStatus.MISSING
    row.hand_in_source = HandInSource.TEACHER
    assert row.effective_hand_in() == HandInStatus.MISSING

    row.status = AssignmentStudentStatus.SUBMITTED
    assert row.effective_hand_in() == HandInStatus.HANDED
