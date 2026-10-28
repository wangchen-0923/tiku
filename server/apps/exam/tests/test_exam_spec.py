"""真题库 · 命题规范与「真题不进题库」的结构性约束。

★ 命题规范这一层的价值不在代码，在**能改**：教研组觉得「干扰项太像了」
  就改一行 JSON，不用重训任何东西。因此这里钉住的是「改得动、改不坏、
  改完知道谁改的」，而不是规则内容本身。

★ 最后一条测的是**结构**而不是功能：录 100 道真题，`question` 表必须一行不长。
  一旦真题落进题库，组卷池会被污染、`usable_for_paper()` 判据会失效，
  而这一切在当时**都不会报错**。
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.exam.models import DEFAULT_SPEC_RULES, ExamItem, ExamSpec
from apps.exam.services import ExamItemService, ExamPaperService
from apps.knowledge.models import Course
from apps.org.models import Org, OrgType
from apps.questionbank.models import Question

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    org = Org.objects.create(name="柳市职校", type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    teacher = User.objects.create_user(
        username="spec-t1", password="x", org=org,
        real_name="王老师", role=Role.TEACHER)
    stranger = User.objects.create_user(
        username="spec-t2", password="x",
        org=Org.objects.create(name="隔壁职校", type=OrgType.SCHOOL),
        real_name="李老师", role=Role.TEACHER)

    def client_of(u):
        c = APIClient()
        c.force_authenticate(user=u)
        return c

    return {
        "org": org, "course": course, "teacher": teacher,
        "c": client_of(teacher), "stranger_client": client_of(stranger),
    }


def test_spec_defaults_when_never_configured(world):
    r = world["c"].get(f"/api/v1/exams/specs/{world['course'].id}/")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["is_default"] is True
    assert data["rules"] == DEFAULT_SPEC_RULES
    # 6 条一组，一条不少
    assert set(data["rules"]) == {
        "single_choice", "stem", "judge", "calc",
        "cognitive_default", "avoid_repeat_window",
    }


def test_spec_save_and_read_back(world):
    rules = {
        "single_choice": {"option_count": 4, "distractor_rules": ["同范畴"]},
        "stem": {"max_chars": 100},
        "cognitive_default": "APPLY",
    }
    r = world["c"].put(
        f"/api/v1/exams/specs/{world['course'].id}/",
        {"rules": rules}, format="json")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["rules"] == rules
    assert data["is_default"] is False
    assert data["updated_by"] == "王老师"

    # 再取一次必须还是改过的版本（不是又回默认）
    again = world["c"].get(f"/api/v1/exams/specs/{world['course'].id}/").json()["data"]
    assert again["rules"] == rules


def test_spec_upsert_keeps_single_row(world):
    url = f"/api/v1/exams/specs/{world['course'].id}/"
    world["c"].put(url, {"rules": {"a": 1}}, format="json")
    world["c"].put(url, {"rules": {"a": 2}}, format="json")
    rows = ExamSpec.objects.for_org(world["org"].id).filter(course=world["course"])
    assert rows.count() == 1
    assert rows.first().rules == {"a": 2}


def test_spec_empty_rules_rejected(world):
    r = world["c"].put(
        f"/api/v1/exams/specs/{world['course'].id}/", {"rules": {}}, format="json")
    assert r.status_code == 400, r.content
    # ★ 不能把「提交空」解释成「恢复默认」——那就是一次静默的数据覆盖
    assert ExamSpec.objects.for_org(world["org"].id).count() == 0


def test_spec_reset_restores_defaults(world):
    url = f"/api/v1/exams/specs/{world['course'].id}/"
    world["c"].put(url, {"rules": {"only": "one"}}, format="json")
    r = world["c"].post(url + "reset/", {}, format="json")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["rules"] == DEFAULT_SPEC_RULES
    assert data["is_default"] is True


def test_spec_is_org_scoped(world):
    """别校的课程 id 拿来写规范 → 404（不是「给别校建了一条」）。"""
    r = world["stranger_client"].put(
        f"/api/v1/exams/specs/{world['course'].id}/",
        {"rules": {"x": 1}}, format="json")
    assert r.status_code == 404, r.content
    assert ExamSpec.objects.count() == 0


def test_derived_from_is_kept(world):
    """规范要能追溯「从哪批真题统计来的」。"""
    url = f"/api/v1/exams/specs/{world['course'].id}/"
    r = world["c"].put(url, {
        "rules": {"a": 1},
        "derived_from": {"paper_ids": [1, 2, 3], "item_count": 75},
    }, format="json")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["derived_from"]["item_count"] == 75


# ══════════════════════════════════════════════════════════════
#  结构性约束：真题不进题库
# ══════════════════════════════════════════════════════════════


def test_recording_exam_items_never_touches_question_table(world):
    """录 30 道真题，`question` 表必须一行不长。

    ★ 这是「真题不进 question 表」唯一可机器判定的证据。
      一旦有人图省事把真题写进题库，组卷池会混进没有配图确认态、
      没有审核人的题 —— 而且当时一切正常，直到某次组卷抽出一道错题。
    """
    org, course = world["org"], world["course"]
    before = Question.objects.count()

    paper = ExamPaperService.create(
        org_id=org.id, course_id=course.id, title="2019 省联考",
        exam_type="PROVINCE", year=2019)
    for i in range(1, 31):
        ExamItemService.create(
            org_id=org.id, paper_id=paper.id, seq=i,
            question_type="SINGLE_CHOICE",
            stem_text=f"第 {i} 题：……",
            options=[{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}],
            answer_text="A",
        )

    assert Question.objects.count() == before
    assert ExamItem.objects.for_org(org.id).filter(paper=paper).count() == 30
