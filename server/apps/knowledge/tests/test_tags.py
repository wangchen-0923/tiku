"""知识点个性标签（批次 C）· 服务与组卷口径单测。

★★ 这一组盯的是「标签做成看起来全能、实际只覆盖一半」那一类失败：

  标签是**个人**分类。一旦某一层把归属判松了，后果都不是报错，而是：
    · 按 id 就能取别人的标签 → 别人的知识点范围被看见；
    · 空标签不过滤 → 「按标签出题」变成「出全库」；
    · 覆盖式写成增量 → 取消勾选永远不生效（界面看起来是好的）。

  四条都**不会抛异常**，只能靠断言守。
"""

from __future__ import annotations

import uuid

import pytest

from apps.accounts.models import Role, User
from apps.common.exceptions import ZfError
from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task
from apps.knowledge.tags import KnowledgeTagService
from apps.org.models import Org, OrgType
from apps.questionbank.models import (
    Question, QuestionKnowledge, QuestionStatus,
)
from apps.questionbank.selectors import QuestionSelector

pytestmark = pytest.mark.django_db


def _user(org: Org, name: str) -> User:
    return User.objects.create_user(
        username=name, password="x", org=org,
        real_name=name, role=Role.TEACHER,
    )


def _tree(org: Org, owner: User):
    suffix = uuid.uuid4().hex[:6].upper()
    course = Course.objects.create(
        org=org, name="机械基础", code=f"JX{suffix}", created_by=owner,
        kind="PERSONAL",
    )
    chapter = Chapter.objects.create(
        org=org, course=course, subject=course.code, seq=1, name="第一章",
        created_by=owner, kind="PERSONAL",
    )
    task = Task.objects.create(
        org=org, course=course, chapter=chapter, seq=1, name="任务一",
        code=f"JX{suffix}T01", created_by=owner, kind="PERSONAL",
    )
    nodes = [
        KnowledgeNode.objects.create(
            org=org, course=course, task=task, name=f"知识点{i}",
            code=f"JX{suffix}T01K{i:02d}", seq_in_task=i,
            created_by=owner, kind="PERSONAL",
        )
        for i in (1, 2, 3)
    ]
    return course, task, nodes


def _has_link(node_id: int, tag_id: int) -> bool:
    from apps.knowledge.models import KnowledgeNodeTag

    return KnowledgeNodeTag.objects.filter(
        node_id=node_id, tag_id=tag_id).exists()


def _question(org: Org, course, task, node, owner: User) -> Question:
    q = Question.objects.create(
        org=org, course=course, task=task, subject=course.code,
        type="SINGLE_CHOICE", stem_html="<p>验收题</p>",
        stem_text="验收题", stem_hash=uuid.uuid4().hex,
        created_by=owner, status=QuestionStatus.APPROVED,
    )
    QuestionKnowledge.objects.create(
        org=org, question=q, knowledge_node=node,
        is_primary=True, source="TEACHER", weight=1.0,
    )
    return q


# ══════════════════════════════════════════════════════════════
#  标签本身
# ══════════════════════════════════════════════════════════════


def test_same_name_for_two_teachers_is_fine():
    """两个老师都可以有「重点」——按人归属，不是机构唯一。"""
    org = Org.objects.create(name="ZFTAG 同名校", type=OrgType.SCHOOL)
    a, b = _user(org, "tag-a"), _user(org, "tag-b")

    ta = KnowledgeTagService.create_tag(org.id, a, name="重点")
    tb = KnowledgeTagService.create_tag(org.id, b, name="重点")

    assert ta["id"] != tb["id"]


def test_duplicate_name_rejected_with_hint():
    """同一个老师重名 → 400，并且说「直接用它」，不是静默返回旧的。"""
    org = Org.objects.create(name="ZFTAG 重名校", type=OrgType.SCHOOL)
    a = _user(org, "tag-dup")
    KnowledgeTagService.create_tag(org.id, a, name="重点")

    with pytest.raises(ZfError) as ei:
        KnowledgeTagService.create_tag(org.id, a, name="重点")
    assert ei.value.status_code == 400
    assert "已经有一个" in str(ei.value.detail)


def test_bad_color_rejected():
    org = Org.objects.create(name="ZFTAG 颜色校", type=OrgType.SCHOOL)
    a = _user(org, "tag-color")
    with pytest.raises(ZfError) as ei:
        KnowledgeTagService.create_tag(org.id, a, name="重点", color="red")
    assert ei.value.status_code == 400


# ══════════════════════════════════════════════════════════════
#  打标
# ══════════════════════════════════════════════════════════════


def test_set_node_tags_is_overwrite_not_increment():
    """覆盖式：提交的数组就是最终结果（取消勾选必须生效）。"""
    org = Org.objects.create(name="ZFTAG 覆盖校", type=OrgType.SCHOOL)
    a = _user(org, "tag-over")
    _, _, nodes = _tree(org, a)
    t1 = KnowledgeTagService.create_tag(org.id, a, name="重点")
    t2 = KnowledgeTagService.create_tag(org.id, a, name="易错")

    KnowledgeTagService.set_node_tags(org.id, a, nodes[0].pk, [t1["id"], t2["id"]])
    res = KnowledgeTagService.set_node_tags(org.id, a, nodes[0].pk, [t2["id"]])

    assert [x["name"] for x in res["tags"]] == ["易错"]


def test_foreign_tag_cannot_be_attached():
    org = Org.objects.create(name="ZFTAG 串人校", type=OrgType.SCHOOL)
    a, b = _user(org, "tag-own-a"), _user(org, "tag-own-b")
    _, _, nodes = _tree(org, a)
    tb = KnowledgeTagService.create_tag(org.id, b, name="别人的重点")

    with pytest.raises(ZfError) as ei:
        KnowledgeTagService.set_node_tags(org.id, a, nodes[0].pk, [tb["id"]])
    assert ei.value.status_code == 403
    # 拒绝之后不能留下脏关联
    assert not _has_link(nodes[0].pk, tb["id"])


# ══════════════════════════════════════════════════════════════
#  组卷
# ══════════════════════════════════════════════════════════════


def test_paper_pool_by_tag_only_returns_tagged_nodes():
    org = Org.objects.create(name="ZFTAG 组卷校", type=OrgType.SCHOOL)
    a = _user(org, "tag-paper")
    course, task, nodes = _tree(org, a)
    q1 = _question(org, course, task, nodes[0], a)
    q2 = _question(org, course, task, nodes[1], a)
    t1 = KnowledgeTagService.create_tag(org.id, a, name="重点")
    KnowledgeTagService.set_node_tags(org.id, a, nodes[0].pk, [t1["id"]])

    got = set(
        QuestionSelector.usable_for_paper(
            org.id, tag_ids=[t1["id"]], tag_owner=a)
        .values_list("id", flat=True)
    )

    assert got == {q1.id}
    assert q2.id not in got


def test_empty_tag_returns_nothing_not_whole_bank():
    """★★ 挂了 0 个知识点的标签 → 0 道题。

    如果实现写成 `if node_ids:` 跳过过滤，这里会返回**全库**的题：
    接口 200、题目一大堆，老师以为标签很好用。
    """
    org = Org.objects.create(name="ZFTAG 空标签校", type=OrgType.SCHOOL)
    a = _user(org, "tag-empty")
    course, task, nodes = _tree(org, a)
    _question(org, course, task, nodes[0], a)
    empty = KnowledgeTagService.create_tag(org.id, a, name="空标签")

    got = QuestionSelector.usable_for_paper(
        org.id, tag_ids=[empty["id"]], tag_owner=a).count()
    whole = QuestionSelector.usable_for_paper(org.id).count()

    assert whole >= 1
    assert got == 0


def test_tag_and_node_ids_intersect():
    """标签与知识点同时给 = 取交集（都是筛选条件，不是并集）。"""
    org = Org.objects.create(name="ZFTAG 交集校", type=OrgType.SCHOOL)
    a = _user(org, "tag-inter")
    course, task, nodes = _tree(org, a)
    _question(org, course, task, nodes[0], a)
    q2 = _question(org, course, task, nodes[1], a)
    t1 = KnowledgeTagService.create_tag(org.id, a, name="重点")
    # 标签只挂在 nodes[0]，与 nodes[1] 无交集
    KnowledgeTagService.set_node_tags(org.id, a, nodes[0].pk, [t1["id"]])

    got = list(
        QuestionSelector.usable_for_paper(
            org.id, tag_ids=[t1["id"]], node_ids=[nodes[1].pk], tag_owner=a)
        .values_list("id", flat=True)
    )

    assert got == []
    assert q2.id not in got


def test_foreign_tag_rejected_in_paper_pool():
    org = Org.objects.create(name="ZFTAG 组卷串人校", type=OrgType.SCHOOL)
    a, b = _user(org, "tag-pa"), _user(org, "tag-pb")
    tb = KnowledgeTagService.create_tag(org.id, b, name="他的重点")

    with pytest.raises(ZfError) as ei:
        QuestionSelector.usable_for_paper(
            org.id, tag_ids=[tb["id"]], tag_owner=a).count()
    assert ei.value.status_code == 403


def test_tag_ids_require_owner():
    """编程错误：给标签却不给归属人，必须**当场炸**，不能默默全库。"""
    org = Org.objects.create(name="ZFTAG 缺归属校", type=OrgType.SCHOOL)
    with pytest.raises(ValueError):
        QuestionSelector.usable_for_paper(org.id, tag_ids=[1])
