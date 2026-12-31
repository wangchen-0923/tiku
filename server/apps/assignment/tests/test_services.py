"""发布任务、逐生乱序映射 · 服务测试。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import Role, User
from apps.assignment.models import Assignment, AssignmentStudent
from apps.assignment.services import AssignmentService
from apps.common.constants import (
    AssignmentStatus,
    AssignmentStudentStatus,
    HandInStatus,
    PaperStatus,
    QuestionStatus,
    QuestionType,
)
from apps.common.exceptions import ValidationFailed, ZfError
from apps.org.models import Classroom, ClassroomStudent, Org, OrgType
from apps.paper.models import Paper, PaperItem
from apps.questionbank.models import Question, QuestionOption
from apps.questionbank.services import QuestionBankService
from apps.sheet.services import SheetStyleService, TemplateService

pytestmark = pytest.mark.django_db


def _setup_course_fixture():
    org = Org.objects.create(name="服务测试校", type=OrgType.SCHOOL)
    teacher = User.objects.create(
        username="s_assign_t1", org=org, role=Role.TEACHER, real_name="李老师"
    )
    classroom = Classroom.objects.create(
        org=org, name="数控1班", academic_year="2026-2027", owner=teacher
    )
    ClassroomStudent.objects.create(
        org=org, classroom=classroom, student_no="20260101", name="王一"
    )
    ClassroomStudent.objects.create(
        org=org, classroom=classroom, student_no="20260102", name="赵二"
    )

    bank = QuestionBankService.require_private_bank(org.id)
    paper = Paper.objects.create(
        org=org, title="测试试卷", status=PaperStatus.FINALIZED, created_by=teacher
    )
    for idx in range(1, 3):
        q = Question.objects.create(
            org=org,
            bank=bank,
            type=QuestionType.SINGLE_CHOICE,
            stem_text=f"第{idx}题",
            stem_html=f"<p>第{idx}题</p>",
            answer={"value": "A"},
            status=QuestionStatus.APPROVED,
            created_by=teacher,
        )
        for j, lbl in enumerate(("A", "B", "C", "D")):
            QuestionOption.objects.create(
                org=org, question=q, label=lbl, content_text=f"选项{lbl}", sort_order=j
            )
        PaperItem.objects.create(
            org=org,
            paper=paper,
            question=q,
            seq=idx,
            score=5,
            snapshot_json={"type": QuestionType.SINGLE_CHOICE, "stem_text": q.stem_text},
        )
    return org, teacher, classroom, paper


def _create_matching_templates(org: Org, teacher: User):
    style = SheetStyleService.create_style(
        org_id=org.id,
        data={"name": "8位考号样式", "page_size": "A4", "info_config": {"student_no": {"enabled": True, "digits": 8}}},
    )
    sections = [{
        "order": 1,
        "type": "SINGLE_CHOICE",
        "title": "选择题",
        "count": 2,
        "options": 4,
        "on_sheet": True,
        "score": 5,
        "per_row": 4,
    }]
    tpl1 = TemplateService.create_draft(
        org_id=org.id, style_id=style.id, name="标准卡A", sections=sections
    )
    TemplateService.publish(org_id=org.id, template_id=tpl1.id)
    tpl2 = TemplateService.create_draft(
        org_id=org.id, style_id=style.id, name="标准卡B", sections=sections
    )
    TemplateService.publish(org_id=org.id, template_id=tpl2.id)
    return tpl1, tpl2


def test_build_shuffle_is_deterministic_and_supports_str_seed():
    q1, o1 = AssignmentService.build_shuffle(
        assignment_uuid="uuid-demo-1",
        student_id="20260101",
        paper_item_ids=[1, 2, 3, 4],
        option_labels={1: ["A", "B", "C", "D"], 2: ["A", "B", "C", "D"]},
        shuffle_questions=True,
        shuffle_options=True,
    )
    q2, o2 = AssignmentService.build_shuffle(
        assignment_uuid="uuid-demo-1",
        student_id="20260101",
        paper_item_ids=[1, 2, 3, 4],
        option_labels={1: ["A", "B", "C", "D"], 2: ["A", "B", "C", "D"]},
        shuffle_questions=True,
        shuffle_options=True,
    )
    assert q1 == q2
    assert o1 == o2


def test_publish_is_idempotent_and_adds_new_students():
    org, teacher, classroom, paper = _setup_course_fixture()
    now = timezone.now()
    a = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=paper.id,
        classroom_id=classroom.id,
        title="线上幂等测试",
        start_at=now,
        end_at=now + timedelta(hours=2),
        shuffle_questions=True,
        shuffle_options=True,
        created_by_id=teacher.id,
    )
    res1 = AssignmentService.publish(
        org_id=org.id, assignment_id=a.id, operator_id=teacher.id
    )
    assert res1["republished"] is False
    assert res1["students_created"] == 2

    first_orders = {
        s.student_no: (list(s.question_order), dict(s.option_order))
        for s in AssignmentStudent.objects.for_org(org.id).filter(assignment=a)
    }

    # 新增一名转入学生后再发布：已有学生乱序不变，仅补新学生
    ClassroomStudent.objects.create(
        org=org, classroom=classroom, student_no="20260103", name="孙三"
    )
    res2 = AssignmentService.publish(
        org_id=org.id, assignment_id=a.id, operator_id=teacher.id
    )
    assert res2["republished"] is True
    assert res2["students_created"] == 1
    assert res2["students_preserved"] == 2

    second_orders = {
        s.student_no: (list(s.question_order), dict(s.option_order))
        for s in AssignmentStudent.objects.for_org(org.id).filter(assignment=a)
    }
    assert second_orders["20260101"] == first_orders["20260101"]
    assert second_orders["20260102"] == first_orders["20260102"]


def test_update_settings_cannot_bypass_sheet_bind_lock():
    org, teacher, classroom, paper = _setup_course_fixture()
    tpl1, tpl2 = _create_matching_templates(org, teacher)
    now = timezone.now()
    a = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=paper.id,
        classroom_id=classroom.id,
        title="绑卡锁定测试",
        start_at=now,
        end_at=now + timedelta(hours=2),
        created_by_id=teacher.id,
    )
    AssignmentService.bind_sheet(
        org_id=org.id, assignment_id=a.id, template_id=tpl1.id, operator_id=teacher.id
    )
    assert AssignmentService.sheet_bind_locked(org.id, Assignment.objects.get(pk=a.id)) is True

    # PATCH 换成另一张卡必须被 409 SHEET.BIND_LOCKED 拦截
    with pytest.raises(ZfError) as exc1:
        AssignmentService.update_settings(
            org_id=org.id,
            assignment_id=a.id,
            changes={"sheet_template_id": tpl2.id},
            operator_id=teacher.id,
        )
    assert exc1.value.zf_code == "SHEET.BIND_LOCKED"

    # PATCH 传 None 企图解绑同样必须被 409 拦截
    with pytest.raises(ZfError) as exc2:
        AssignmentService.update_settings(
            org_id=org.id,
            assignment_id=a.id,
            changes={"sheet_template_id": None},
            operator_id=teacher.id,
        )
    assert exc2.value.zf_code == "SHEET.BIND_LOCKED"

    # 传同一张卡（幂等）允许通过
    updated = AssignmentService.update_settings(
        org_id=org.id,
        assignment_id=a.id,
        changes={"sheet_template_id": tpl1.id, "allow_late": True},
        operator_id=teacher.id,
    )
    assert updated.sheet_template_id == tpl1.id
    assert updated.allow_late is True


def test_hand_in_monotonicity_and_lifecycle_gates():
    org, teacher, classroom, paper = _setup_course_fixture()
    now = timezone.now()
    a = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=paper.id,
        classroom_id=classroom.id,
        title="收交与生命周期",
        start_at=now,
        end_at=now + timedelta(hours=2),
        shuffle_questions=True,
        created_by_id=teacher.id,
    )
    AssignmentService.publish(org_id=org.id, assignment_id=a.id, operator_id=teacher.id)
    rows = list(AssignmentStudent.objects.for_org(org.id).filter(assignment=a).order_by("student_no"))
    s1, s2 = rows[0].student_id, rows[1].student_id

    # 教师标记 s1 已交，s2 未交
    AssignmentService.set_hand_in(
        org_id=org.id, assignment_id=a.id, student_ids=[s1], status=HandInStatus.HANDED, operator_id=teacher.id
    )
    AssignmentService.set_hand_in(
        org_id=org.id, assignment_id=a.id, student_ids=[s2], status=HandInStatus.MISSING, operator_id=teacher.id
    )
    # 教师自己标的 HANDED 可以改回 MISSING
    r_flip = AssignmentService.set_hand_in(
        org_id=org.id, assignment_id=a.id, student_ids=[s1], status=HandInStatus.MISSING, operator_id=teacher.id
    )
    assert r_flip["updated"] == 1

    # s1 线上交卷后，教师不可再改判未交或撤销
    AssignmentService.mark_submitted(org_id=org.id, assignment_id=a.id, student_id=s1)
    r_block = AssignmentService.set_hand_in(
        org_id=org.id, assignment_id=a.id, student_ids=[s1], status=HandInStatus.MISSING, operator_id=teacher.id
    )
    assert r_block["skipped"] == 1

    # 已发布作业不能直接 delete_draft
    with pytest.raises(ValidationFailed):
        AssignmentService.delete_draft(org_id=org.id, assignment_id=a.id, operator_id=teacher.id)

    closed = AssignmentService.close(org_id=org.id, assignment_id=a.id, operator_id=teacher.id)
    assert closed.status == AssignmentStatus.CLOSED
    archived = AssignmentService.archive(org_id=org.id, assignment_id=a.id, operator_id=teacher.id)
    assert archived.status == AssignmentStatus.ARCHIVED
