"""学情班级概览人数口径测试（防止无 KnowledgeMastery 时班级人数退化为 0）。"""
from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.org.models import Classroom, ClassroomStudent, Org, OrgType


@pytest.mark.django_db
def test_classroom_overview_counts_active_roster_without_mastery():
    org = Org.objects.create(name="学情人数测试校", type=OrgType.SCHOOL)
    teacher = User.objects.create_user(
        username="ov_t1", password="p", role=Role.TEACHER, org_id=org.id
    )
    room = Classroom.objects.create(
        org=org, name="测试一班", academic_year="2026-2027", owner=teacher
    )
    ClassroomStudent.objects.create(
        org=org, classroom=room, student_no="202601", name="在读生甲", status="ACTIVE"
    )
    ClassroomStudent.objects.create(
        org=org, classroom=room, student_no="202602", name="在读生乙", status="ACTIVE"
    )
    ClassroomStudent.objects.create(
        org=org, classroom=room, student_no="202603", name="转出生丙", status="LEFT"
    )

    client = APIClient()
    client.force_authenticate(user=teacher)
    res = client.get(f"/api/v1/analytics/classrooms/{room.id}/overview/")
    assert res.status_code == 200
    cls = res.json()["data"]["class"]
    assert cls["student_count"] == 2
    assert cls["measured_count"] == 0
    assert cls["avg_mastery"] is None
