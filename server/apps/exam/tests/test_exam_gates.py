"""真题库 · 四道闸门（HTTP 层）。

★★ 这个文件测的不是「能不能录」，而是「什么情况下必须拒绝」。
   真题库的四道闸门都属于**开门就不报错**的类型 —— 重复的卷子、缺题的卷子、
   撞号的题目、挂错课程的知识点，全都录得进去、页面也正常显示，
   只在某一天老师的画像数字对不上时才被发现。所以每条都要反向钉住。

| 闸门 | 不拦住会怎样 |
|---|---|
| 同课程同年同名重复录 | 画像里「考了 11 次」其实是 11 次里有 5 次是同一套卷录了两遍 |
| 缺题卷标已校 | 残缺真题进统计，「这个点考了几次」直接失真，且无从察觉 |
| 卷内题号冲突 | 「第 12 题解析错了」这类反馈没法落实到具体一道题 |
| 跨课程挂知识点 | A 课的画像里混进 B 课的题（热度榜按 `paper.course` 取数） |
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import CognitiveLevel
from apps.knowledge.models import Course, KnowledgeNode
from apps.media.models import Asset
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db

PAPERS = "/api/v1/exams/papers/"


# ══════════════════════════════════════════════════════════════
#  夹具
# ══════════════════════════════════════════════════════════════


@pytest.fixture
def world():
    """一个机构、一个教师、一门课、两个知识点（外加另一个机构做越权对照）。"""
    org = Org.objects.create(name="柳市职校", type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    other_course = Course.objects.create(org=org, name="机械制图", code="JXZT")
    n1 = KnowledgeNode.objects.create(
        org=org, course=course, name="带传动 · 传动比", subject="JXJC", code="JXJC-K01")
    n2 = KnowledgeNode.objects.create(
        org=org, course=course, name="螺纹连接 · 自锁", subject="JXJC", code="JXJC-K02")
    n3 = KnowledgeNode.objects.create(
        org=org, course=other_course, name="三视图", subject="JXZT", code="JXZT-K01")

    teacher = User.objects.create_user(
        username="exam-t1", password="x", org=org,
        real_name="王老师", role=Role.TEACHER,
    )
    stranger_org = Org.objects.create(name="隔壁职校", type=OrgType.SCHOOL)
    stranger = User.objects.create_user(
        username="exam-t2", password="x", org=stranger_org,
        real_name="李老师", role=Role.TEACHER,
    )

    def client_of(user: User) -> APIClient:
        c = APIClient()
        c.force_authenticate(user=user)
        return c

    return {
        "org": org, "course": course, "other_course": other_course,
        "n1": n1, "n2": n2, "n3": n3,
        "teacher": teacher, "stranger": stranger, "stranger_org": stranger_org,
        "c": client_of(teacher), "c2": client_of(stranger),
    }


def _paper(world, **kw):
    payload = {
        "course_id": world["course"].id,
        "title": "2024 学年第一学期期末",
        "exam_type": "SCHOOL",
        "year": 2024,
        "item_count": 2,
    }
    payload.update(kw)
    r = world["c"].post(PAPERS, payload, format="json")
    assert r.status_code == 201, r.content
    return r.json()["data"]


def _item(world, paper_id: int, **kw):
    payload = {
        "seq": 1,
        "question_type": "SINGLE_CHOICE",
        "stem_text": "某车间一台带式输送机，主动轮转速 1440 r/min，传动比是多少？",
        "options": [
            {"label": "A", "text": "3"},
            {"label": "B", "text": "4"},
        ],
        "answer_text": "B",
    }
    payload.update(kw)
    return world["c"].post(f"{PAPERS}{paper_id}/items/", payload, format="json")


# ══════════════════════════════════════════════════════════════
#  闸门 1：重复卷
# ══════════════════════════════════════════════════════════════


def test_duplicate_paper_is_rejected(world):
    _paper(world)
    r = world["c"].post(PAPERS, {
        "course_id": world["course"].id,
        "title": "2024 学年第一学期期末",
        "exam_type": "SCHOOL",
        "year": 2024,
    }, format="json")
    assert r.status_code == 409, r.content
    body = r.json()
    assert body["code"] == "EXAM.PAPER_DUPLICATE"
    # ★ 回执必须带已有那套的 id：老师要能点过去看「是不是真的录重了」，
    #   否则只能自己去列表里翻。
    assert body["data"]["paper_id"] > 0


def test_same_title_different_year_is_fine(world):
    """同名不同年不是重复 —— 「期末卷」每年都叫这个名字。"""
    _paper(world, year=2024)
    r = world["c"].post(PAPERS, {
        "course_id": world["course"].id,
        "title": "2024 学年第一学期期末",
        "year": 2023,
    }, format="json")
    assert r.status_code == 201, r.content


# ══════════════════════════════════════════════════════════════
#  闸门 2：缺题卷不许标已校
# ══════════════════════════════════════════════════════════════


def test_cannot_verify_when_item_count_missing(world):
    """卷面题数都没填，凭什么叫「录完了」？"""
    paper = _paper(world, item_count=None)
    _item(world, paper["id"])
    r = world["c"].post(f"{PAPERS}{paper['id']}/verify/", {"verified": True}, format="json")
    assert r.status_code == 409, r.content
    assert r.json()["code"] == "EXAM.PAPER_INCOMPLETE"
    assert "卷面题数" in r.json()["message"]


def test_cannot_verify_incomplete_paper(world):
    paper = _paper(world, item_count=25)
    _item(world, paper["id"], seq=1)
    _item(world, paper["id"], seq=2)
    r = world["c"].post(f"{PAPERS}{paper['id']}/verify/", {"verified": True}, format="json")
    assert r.status_code == 409, r.content
    # ★ 必须报「还差几题」，只说「没录完」等于没说 —— 老师不知道接着录几道。
    assert r.json()["data"] == {"item_count": 25, "recorded_count": 2, "missing": 23}


def test_verify_passes_when_complete(world):
    paper = _paper(world, item_count=2)
    _item(world, paper["id"], seq=1)
    _item(world, paper["id"], seq=2)
    r = world["c"].post(f"{PAPERS}{paper['id']}/verify/", {"verified": True}, format="json")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["verified"] is True


def test_cancel_verify_always_allowed(world):
    """收回校对不需要理由 —— 哪怕卷子后来又被删了两题。"""
    paper = _paper(world, item_count=2)
    _item(world, paper["id"], seq=1)
    _item(world, paper["id"], seq=2)
    world["c"].post(f"{PAPERS}{paper['id']}/verify/", {"verified": True}, format="json")

    items = world["c"].get(f"{PAPERS}{paper['id']}/items/").json()["data"]["items"]
    world["c"].delete(f"/api/v1/exams/items/{items[0]['id']}/")

    r = world["c"].post(f"{PAPERS}{paper['id']}/verify/", {"verified": False}, format="json")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["verified"] is False


def test_verify_cannot_be_patched_directly(world):
    """★ `verified` 不能走 PATCH 改 —— 否则上面那道闸门等于没有。"""
    paper = _paper(world, item_count=25)
    _item(world, paper["id"], seq=1)
    r = world["c"].patch(f"{PAPERS}{paper['id']}/", {"verified": True}, format="json")
    assert r.status_code in (400, 409), r.content
    assert "verified" in r.json()["message"]
    detail = world["c"].get(f"{PAPERS}{paper['id']}/").json()["data"]
    assert detail["verified"] is False


# ══════════════════════════════════════════════════════════════
#  闸门 3：卷内题号冲突
# ══════════════════════════════════════════════════════════════


def test_duplicate_seq_rejected(world):
    paper = _paper(world)
    assert _item(world, paper["id"], seq=7).status_code == 201
    r = _item(world, paper["id"], seq=7)
    assert r.status_code == 409, r.content
    assert r.json()["code"] == "EXAM.ITEM_SEQ_CONFLICT"


def test_seq_can_be_changed_to_a_free_number(world):
    paper = _paper(world)
    a = _item(world, paper["id"], seq=1).json()["data"]
    _item(world, paper["id"], seq=2)
    r = world["c"].patch(f"/api/v1/exams/items/{a['id']}/", {"seq": 3}, format="json")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["seq"] == 3


# ══════════════════════════════════════════════════════════════
#  闸门 4：跨课程挂知识点
# ══════════════════════════════════════════════════════════════


def test_node_from_other_course_rejected(world):
    paper = _paper(world)
    r = _item(world, paper["id"], node_ids=[world["n3"].id])
    assert r.status_code == 400, r.content
    assert "不属于本课程" in r.json()["message"]


def test_primary_node_must_be_in_the_list(world):
    """★ 只给主考点、不给关联列表 → 画像按关联查就看不到这道题，
      等于「录了一道题，它不属于任何点」，而且没有任何提示。"""
    paper = _paper(world)
    r = _item(world, paper["id"], primary_node_id=world["n1"].id, node_ids=[])
    assert r.status_code == 400, r.content
    assert "主考点" in r.json()["message"]


# ══════════════════════════════════════════════════════════════
#  机构隔离
# ══════════════════════════════════════════════════════════════


def test_other_org_cannot_read_or_write(world):
    paper = _paper(world)
    _item(world, paper["id"], seq=1)

    assert world["c2"].get(f"{PAPERS}{paper['id']}/").status_code == 404
    assert world["c2"].get(f"{PAPERS}{paper['id']}/items/").status_code == 404
    assert world["c2"].patch(
        f"{PAPERS}{paper['id']}/", {"title": "改个名"}, format="json"
    ).status_code == 404
    assert world["c2"].delete(f"{PAPERS}{paper['id']}/").status_code == 404
    # 自己机构的列表里不该出现别家的卷子
    assert world["c2"].get(PAPERS).json()["data"]["total"] == 0


def test_item_of_other_org_404(world):
    paper = _paper(world)
    item = _item(world, paper["id"], seq=1).json()["data"]
    assert world["c2"].get(f"/api/v1/exams/items/{item['id']}/").status_code == 404
    assert world["c2"].patch(
        f"/api/v1/exams/items/{item['id']}/", {"seq": 9}, format="json"
    ).status_code == 404


# ══════════════════════════════════════════════════════════════
#  录入细节
# ══════════════════════════════════════════════════════════════


def test_item_lists_nodes_and_figures(world):
    paper = _paper(world)
    asset = Asset.objects.create(
        org=world["org"], kind="QUESTION_FIGURE", oss_key="zf/exam/f.png",
        mime="image/png", byte_size=128,
    )
    r = _item(
        world, paper["id"],
        node_ids=[world["n1"].id, world["n2"].id],
        primary_node_id=world["n1"].id,
        figure_asset_ids=[asset.id],
        cognitive_level=CognitiveLevel.APPLY,
    )
    assert r.status_code == 201, r.content
    data = r.json()["data"]
    assert {n["id"] for n in data["nodes"]} == {world["n1"].id, world["n2"].id}
    assert [n["id"] for n in data["nodes"] if n["is_primary"]] == [world["n1"].id]
    assert data["figures"][0]["asset_id"] == asset.id
    assert data["cognitive_level"] == "APPLY"


def test_empty_patch_does_not_wipe_links(world):
    """★★ `node_ids` 缺席不等于「清空关联」。

       DRF 的 `default=list` 会让缺席字段也进 `validated_data`，
       直接透传就会把老师辛苦归好的知识点一次清掉 —— 而且返回 200。
       视图里按「请求里真的出现的字段」过滤，这条钉住那个过滤。
    """
    paper = _paper(world)
    item = _item(world, paper["id"], node_ids=[world["n1"].id],
                 primary_node_id=world["n1"].id).json()["data"]
    assert len(item["nodes"]) == 1

    r = world["c"].patch(
        f"/api/v1/exams/items/{item['id']}/", {"answer_text": "B"}, format="json"
    )
    assert r.status_code == 200, r.content
    assert len(r.json()["data"]["nodes"]) == 1, "改个答案把知识点清了"


def test_foreign_asset_rejected(world):
    """用别校的图当真题配图 —— 不拦住就是跨机构读图。"""
    paper = _paper(world)
    foreign = Asset.objects.create(
        org=world["stranger_org"], kind="QUESTION_FIGURE", oss_key="zf/x/f.png",
        mime="image/png", byte_size=1,
    )
    r = _item(world, paper["id"], figure_asset_ids=[foreign.id])
    assert r.status_code == 404, r.content


def test_removing_primary_node_clears_it_silently(world):
    """把主考点从列表里删掉是正常操作，不该被迫先跑一次「取消主考点」。"""
    paper = _paper(world)
    item = _item(
        world, paper["id"],
        node_ids=[world["n1"].id, world["n2"].id],
        primary_node_id=world["n1"].id,
    ).json()["data"]

    r = world["c"].patch(
        f"/api/v1/exams/items/{item['id']}/",
        {"node_ids": [world["n2"].id]},
        format="json",
    )
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert [n["id"] for n in data["nodes"]] == [world["n2"].id]
    # 旧主考点被移走了，就不该再有主考点（而不是留一个指向已删关联的悬空标记）
    assert [n["id"] for n in data["nodes"] if n["is_primary"]] == []


def test_explicit_primary_not_in_list_still_rejected_on_update(world):
    """★ 显式点名的主考点不在列表里仍然要拒 —— 那是调用方自己写错了。"""
    paper = _paper(world)
    item = _item(world, paper["id"], node_ids=[world["n1"].id]).json()["data"]
    r = world["c"].patch(
        f"/api/v1/exams/items/{item['id']}/",
        {"node_ids": [world["n2"].id], "primary_node_id": world["n1"].id},
        format="json",
    )
    assert r.status_code == 400, r.content
    assert "主考点" in r.json()["message"]
