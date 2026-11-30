"""认知层级（D1）· 字段与服务层 · 单测。

★★ 这一组盯的是「加了字段但数据是编的」这一类失败：

  认知层级的价值全在**统计分布**上（教研组要问「这次月考是不是只考了记诵」）。
  所以只要有任何一处把「没标注」悄悄变成某个默认档，
  这个统计就永久失去意义 —— 而且**看不出来**：报表照样有数字，
  只是有一半是系统编的。

  三条必须守住：
    1. 不传 = NULL，**不是**「理解」；
    2. 非法值直接拒，**不是**存成一个不在枚举里的脏值
       （`CharField(choices=)` 在数据库层零约束，存进去不报错）；
    3. 传空字符串 = 显式清空（老师标错了要能去掉）。
"""

from __future__ import annotations

import pytest

from apps.common.constants import CognitiveLevel
from apps.common.exceptions import ValidationFailed
from apps.knowledge.models import Course
from apps.org.models import Org, OrgType
from apps.questionbank.models import Question
from apps.questionbank.services import (
    QuestionBankService,
    QuestionEditService,
    QuestionService,
)

pytestmark = pytest.mark.django_db

_OPTIONS = [
    {"label": "A", "content_text": "升角小于当量摩擦角", "is_correct": True},
    {"label": "B", "content_text": "升角大于当量摩擦角", "is_correct": False},
    {"label": "C", "content_text": "与升角无关", "is_correct": False},
    {"label": "D", "content_text": "取决于螺母材料", "is_correct": False},
]


def _setup(name: str) -> tuple[Org, Course]:
    org = Org.objects.create(name=name, type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    return org, course


def _create(org: Org, course: Course, stem: str, **kw) -> Question:
    # ★ 归给测试教师（2026-11-22 起只有创建者能改；无主题谁都改不了）。
    kw.setdefault("created_by_id", _teacher(org).pk)
    return QuestionService.create_question(
        org_id=org.id,
        course_id=course.id,
        question_type="SINGLE_CHOICE",
        stem_text=stem,
        answer={"value": "A"},
        options=_OPTIONS,
        **kw,
    )


# ══════════════════════════════════════════════════════════════
#  建题
# ══════════════════════════════════════════════════════════════


def test_absent_is_null_not_a_default_band():
    """不传就是 NULL。填默认档等于给报表注水。"""
    org, course = _setup("ZFCOG 未标注校")

    q = _create(org, course, "螺纹连接的自锁条件是什么？")

    assert q.cognitive_level is None


def test_valid_level_persists():
    org, course = _setup("ZFCOG 正常校")

    q = _create(org, course, "螺纹连接的自锁条件是什么？",
                cognitive_level=CognitiveLevel.APPLY)

    q.refresh_from_db()
    assert q.cognitive_level == "APPLY"


def test_lowercase_and_padding_are_normalized():
    """前端/js 传小写是常态，不该因此报错。

    ★ 与 `update_question` 必须同一规则：两处口径分叉的话，
      同一个 `remember`，建题报错、编辑却能存进去。
    """
    org, course = _setup("ZFCOG 小写校")

    q = _create(org, course, "螺纹连接的自锁条件是什么？",
                cognitive_level="  remember ")

    assert q.cognitive_level == "REMEMBER"


def test_illegal_value_is_rejected():
    """非法值直接拒 —— 不能存成脏值。

    ★ `CharField(choices=...)` 在数据库层**没有任何约束**，
      写 `"MEDIUM"`（那是难度档）进去也不会报错，只会让统计报表
      出现一个谁也没定义的档位。
    """
    org, course = _setup("ZFCOG 非法值校")

    with pytest.raises(ValidationFailed):
        _create(org, course, "螺纹连接的自锁条件是什么？",
                cognitive_level="MEDIUM")

    assert not Question.objects.filter(
        stem_text="螺纹连接的自锁条件是什么？").exists()


def test_every_enum_value_is_accepted():
    """四档都要能存进去（防止枚举里加了档但服务层有硬编码白名单）。"""
    org, course = _setup("ZFCOG 全档校")

    for i, level in enumerate(CognitiveLevel.values):
        q = _create(org, course, f"第 {i} 档认知层级的测试题干", cognitive_level=level)
        assert q.cognitive_level == level


# ══════════════════════════════════════════════════════════════
#  编辑
# ══════════════════════════════════════════════════════════════


def test_update_without_arg_keeps_level():
    org, course = _setup("ZFCOG 编辑保留校")
    q = _create(org, course, "螺纹连接的自锁条件是什么？",
                cognitive_level=CognitiveLevel.ANALYZE)

    QuestionEditService.update_question(
        org_id=org.id, question_id=q.id, explanation="补充解析",
    )

    q.refresh_from_db()
    assert q.cognitive_level == "ANALYZE"


def test_update_empty_string_clears_to_null():
    """标错了要能去掉。

    ★ 如果「清空」和「不传」合并成同一个判断，
      老师就只能把一个错的值改成另一个错的值 —— 永远删不掉。
    """
    org, course = _setup("ZFCOG 清空校")
    q = _create(org, course, "螺纹连接的自锁条件是什么？",
                cognitive_level=CognitiveLevel.REMEMBER)

    QuestionEditService.update_question(
        org_id=org.id, question_id=q.id, cognitive_level="",
    )

    q.refresh_from_db()
    assert q.cognitive_level is None


def test_update_illegal_value_is_rejected():
    org, course = _setup("ZFCOG 编辑非法校")
    q = _create(org, course, "螺纹连接的自锁条件是什么？",
                cognitive_level=CognitiveLevel.REMEMBER)

    with pytest.raises(ValidationFailed):
        QuestionEditService.update_question(
            org_id=org.id, question_id=q.id, cognitive_level="BLOOM_LEVEL_7",
        )

    q.refresh_from_db()
    assert q.cognitive_level == "REMEMBER", "非法值不该把原值冲掉"


# ══════════════════════════════════════════════════════════════
#  跨副本传递
# ══════════════════════════════════════════════════════════════


def test_download_public_keeps_level():
    """公共题下载成本校副本时，认知层级必须跟着走。

    ★ 它描述的是「这道题在考什么」，不是机构资产 —— 和配图不同，
      没有理由在跨机构复制时丢掉。
    """
    org, course = _setup("ZFCOG 下载校")
    src_org = Org.objects.create(name="ZFAI 平台公共库", type=OrgType.PLATFORM)
    src_course = Course.objects.create(org=src_org, name="机械基础", code="JXJC")
    src = _create(
        src_org, src_course, "公共题：螺纹连接的自锁条件是什么？",
        cognitive_level=CognitiveLevel.UNDERSTAND,
        # ★ 只有 APPROVED 的公共题能下载；DRAFT 会被拦在门口
        status="APPROVED",
    )
    # 置为公共库题：`download_public` 只接受 PUBLIC 库里的题
    from apps.questionbank.models import QuestionBank, QuestionBankKind

    pub_bank = QuestionBank.objects.create(
        org=src_org, name="平台公共库", kind=QuestionBankKind.PUBLIC,
    )
    Question.objects.filter(pk=src.pk).update(bank=pub_bank)

    QuestionBankService.download_public(
        org_id=org.id, question_id=src.id,
        operator=src.created_by, course_id=course.id,
    )

    copy = Question.objects.for_org(org.id).filter(
        source_question_id=src.id).first()
    assert copy is not None, "下载没成功，下面的断言无意义"
    assert copy.cognitive_level == "UNDERSTAND"


# ══════════════════════════════════════════════════════════════
#  列表筛选
# ══════════════════════════════════════════════════════════════


def _seed_levels(org: Org, course: Course) -> None:
    _create(org, course, "识记题：螺纹升角的定义是什么",
            cognitive_level=CognitiveLevel.REMEMBER)
    _create(org, course, "应用题：已知升角求自锁条件",
            cognitive_level=CognitiveLevel.APPLY,
            status="APPROVED")
    _create(org, course, "未标注题：预紧力如何控制")


def test_filter_unset_only_returns_null_rows():
    """★ 「未标注」与「不筛选」必须能区分。

    两者都走空串的话，老师选了「未标注」会看到**全部**题，
    于是以为所有题都没标，然后去补一遍（还补不出所以然）。
    """
    from apps.common.constants import COGNITIVE_LEVEL_UNSET
    from apps.questionbank.selectors import QuestionSelector

    org, course = _setup("ZFCOG 筛未标注校")
    _seed_levels(org, course)

    qs = QuestionSelector.list_questions(
        org.id, cognitive_levels=[COGNITIVE_LEVEL_UNSET],
    )

    assert [q.cognitive_level for q in qs] == [None]


def test_filter_by_single_level():
    from apps.common.constants import COGNITIVE_LEVEL_UNSET
    from apps.questionbank.selectors import QuestionSelector

    org, course = _setup("ZFCOG 筛单档校")
    _seed_levels(org, course)

    qs = QuestionSelector.list_questions(
        org.id, cognitive_levels=[CognitiveLevel.APPLY],
    )

    assert [q.cognitive_level for q in qs] == ["APPLY"]


def test_filter_levels_and_unset_together():
    """多选时「某两档 + 未标注」要能同时生效（OR，不是 AND）。"""
    from apps.common.constants import COGNITIVE_LEVEL_UNSET
    from apps.questionbank.selectors import QuestionSelector

    org, course = _setup("ZFCOG 筛混合校")
    _seed_levels(org, course)

    qs = QuestionSelector.list_questions(
        org.id,
        cognitive_levels=[CognitiveLevel.REMEMBER, COGNITIVE_LEVEL_UNSET],
    )

    assert sorted(q.cognitive_level or "" for q in qs) == ["", "REMEMBER"]


# ══════════════════════════════════════════════════════════════
#  HTTP 层（★ 这一段才是真端到端）
# ══════════════════════════════════════════════════════════════
#
# ★★ 为什么必须有这一段：
#
#   上面所有用例都直接调 `create_question()`，**绕过了视图**。
#   而创建视图是**逐字段列举**传参的 —— 序列化器收了、服务层支持了、
#   视图那一行没加，结果就是「接口返 201、界面显示成功、落库是 NULL」。
#
#   这不是假设：本轮就是这么漏的。真机验证时界面选好「应用」，
#   列表里那一列显示「—」。单元测试全绿，因为一条都没走视图。


def _teacher(org: Org):
    """取（或建）测试教师。★ 幂等：`_create` 与 `_api` 都要用它。"""
    from apps.accounts.models import Role, User

    name = f"cog-{org.id}"
    u = User.objects.filter(username=name).first()
    if u is not None:
        return u
    return User.objects.create_user(
        username=name, password="x", org=org,
        real_name="认知层级测试教师", role=Role.TEACHER,
    )


def _api(org: Org):
    from rest_framework.test import APIClient

    c = APIClient()
    c.force_authenticate(user=_teacher(org))
    return c


def test_api_create_persists_cognitive_level():
    org, course = _setup("ZFCOG 接口建题校")
    client = _api(org)

    resp = client.post(
        "/api/v1/questions/",
        {
            "course_id": course.id,
            "question_type": "SINGLE_CHOICE",
            "stem_text": "通过接口创建的题：自锁条件是什么？",
            "answer": {"value": "A"},
            "options": [
                {"label": o["label"], "content_text": o["content_text"],
                 "is_correct": o["is_correct"]}
                for o in _OPTIONS
            ],
            "cognitive_level": "APPLY",
        },
        format="json",
    )

    assert resp.status_code == 201, resp.content
    q = Question.objects.get(pk=resp.json()["data"]["id"])
    assert q.cognitive_level == "APPLY", (
        "接口返 201 但认知层级没落库 —— 视图层把字段丢了"
    )


def test_api_update_clears_cognitive_level():
    """接口传空串要真的清空，而不是被当成「没传」。"""
    org, course = _setup("ZFCOG 接口编辑校")
    q = _create(org, course, "接口编辑的题：自锁条件是什么？",
                cognitive_level=CognitiveLevel.ANALYZE)
    client = _api(org)

    resp = client.patch(
        f"/api/v1/questions/{q.id}/",
        {"cognitive_level": ""},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    q.refresh_from_db()
    assert q.cognitive_level is None


def test_api_rejects_illegal_cognitive_level():
    org, course = _setup("ZFCOG 接口非法校")
    client = _api(org)

    resp = client.post(
        "/api/v1/questions/",
        {
            "course_id": course.id,
            "question_type": "SINGLE_CHOICE",
            "stem_text": "非法认知层级：应该被拒的题",
            "answer": {"value": "A"},
            "options": [
                {"label": o["label"], "content_text": o["content_text"],
                 "is_correct": o["is_correct"]}
                for o in _OPTIONS
            ],
            "cognitive_level": "MEDIUM",
        },
        format="json",
    )

    assert resp.status_code == 400, resp.content
    assert not Question.objects.filter(
        stem_text="非法认知层级：应该被拒的题").exists()
