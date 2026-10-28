"""真题库 · 考点画像口径。

★★ 画像的每一条都可能悄悄算错，且**错了看不出来**：
   「考了 5 次」不会报错，它只是错的。所以这里每条断言都成对：
   一条钉「数字必须是这个」，一条钉「另一种看起来也合理的算法会给出什么」。

本文件钉住的四条口径（与 `selectors.py` 顶部注释一一对应）：

1. 只算 `verified=True` 的卷子（未校卷不进统计）
2. 「近 3 年」锚点 = **库里最新一年**，不是今年
3. 一题挂多点 → 每个点各算一次；没挂点的题单独报 `unassigned_items`
4. 层级四档全列 + 「未标」单列；题型只列出现过的
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import CognitiveLevel, QuestionType
from apps.exam.models import ExamItem
from apps.exam.selectors import ExamProfile
from apps.exam.services import ExamItemService, ExamPaperService
from apps.knowledge.models import Course, KnowledgeNode
from apps.media.models import Asset
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db


# ══════════════════════════════════════════════════════════════
#  造数
# ══════════════════════════════════════════════════════════════


def _client(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


@pytest.fixture
def world():
    org = Org.objects.create(name="柳市职校", type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    n_main = KnowledgeNode.objects.create(
        org=org, course=course, name="带传动 · 传动比", subject="JXJC", code="JXJC-K01")
    n_side = KnowledgeNode.objects.create(
        org=org, course=course, name="螺纹连接 · 自锁", subject="JXJC", code="JXJC-K02")
    n_platform = KnowledgeNode.objects.create(
        org=None, course=course, name="通用 · 安全操作", subject="JXJC", code="JXJC-K99")

    teacher = User.objects.create_user(
        username="pf-t1", password="x", org=org, real_name="王老师", role=Role.TEACHER)
    stranger = User.objects.create_user(
        username="pf-t2", password="x",
        org=Org.objects.create(name="隔壁职校", type=OrgType.SCHOOL),
        real_name="李老师", role=Role.TEACHER)
    return {
        "org": org, "course": course, "n_main": n_main, "n_side": n_side,
        "n_platform": n_platform, "teacher": teacher, "c": _client(teacher),
        "stranger_client": _client(stranger),
    }


def _paper(org, course, *, year, title=None):
    """建一套**未校**的卷子。校对要等题录完再走 `_finalize`。"""
    return ExamPaperService.create(
        org_id=org.id, course_id=course.id,
        title=title or f"{year} 学年期末卷", exam_type="SCHOOL", year=year,
    )


def _item(org, paper, *, seq, level="", qtype=QuestionType.SINGLE_CHOICE, nodes=(), figures=()):
    return ExamItemService.create(
        org_id=org.id, paper_id=paper.id, seq=seq, question_type=qtype,
        stem_text=f"第 {seq} 题：某车间一台带式输送机……",
        cognitive_level=level,
        node_ids=[n.id for n in nodes],
        primary_node_id=nodes[0].id if nodes else None,
        figure_asset_ids=[f.id for f in figures],
    )


def _finalize(org, paper, *, verified=True):
    """题录完了：按实际题数填卷面题数，再标记已校（走真实闸门，不直写字段）。"""
    recorded = paper.items.count()
    ExamPaperService.update(org_id=org.id, paper_id=paper.id, item_count=recorded)
    if verified:
        ExamPaperService.set_verified(org_id=org.id, paper_id=paper.id, verified=True)
    paper.refresh_from_db()
    return paper


@pytest.fixture
def sample(world):
    """五个年份的真题：2016 / 2018 / 2020 已校，2019 未校，外加一道没归点的题。

    故意让年份止于 2020 —— 今天是 2026 年。若画像用「今年」当窗口锚点，
    近 3 年（2024–2026）会是 0 次，结论完全反了。这条数据布局就是为它准备的。
    """
    org, course = world["org"], world["course"]
    n_main, n_side = world["n_main"], world["n_side"]

    img1 = Asset.objects.create(
        org=org, kind="QUESTION_FIGURE", oss_key="zf/exam/a.png",
        mime="image/png", byte_size=10)
    img2 = Asset.objects.create(
        org=org, kind="QUESTION_FIGURE", oss_key="zf/exam/b.png",
        mime="image/png", byte_size=10)

    p2016 = _paper(org, course, year=2016)
    _item(org, p2016, seq=1, level=CognitiveLevel.APPLY,
          qtype=QuestionType.CALCULATION, nodes=[n_main], figures=[img1])
    _finalize(org, p2016)

    p2018 = _paper(org, course, year=2018)
    _item(org, p2018, seq=1, level=CognitiveLevel.UNDERSTAND, nodes=[n_main])
    _item(org, p2018, seq=2, level=CognitiveLevel.APPLY,
          qtype=QuestionType.CALCULATION, nodes=[n_main])
    # 一题同时挂两个点 → 两个点的画像各算它一次
    _item(org, p2018, seq=3, level=CognitiveLevel.UNDERSTAND, nodes=[n_main, n_side])
    _finalize(org, p2018)

    p2020 = _paper(org, course, year=2020)
    _item(org, p2020, seq=1, level=CognitiveLevel.APPLY,
          qtype=QuestionType.CALCULATION, nodes=[n_main], figures=[img2])
    _item(org, p2020, seq=2, level="", qtype=QuestionType.TRUE_FALSE, nodes=[n_main])
    # 一道题谁都没挂 → 只进 unassigned_items
    _item(org, p2020, seq=3, level=CognitiveLevel.REMEMBER)
    _finalize(org, p2020)

    # 未校卷：10 道题全部挂主考点 —— 若口径错，画像会多出 10 次
    p2019 = _paper(org, course, year=2019)
    for i in range(1, 11):
        _item(org, p2019, seq=i, level=CognitiveLevel.REMEMBER, nodes=[n_main])
    ExamPaperService.update(org_id=org.id, paper_id=p2019.id, item_count=10)

    return {"papers": (p2016, p2018, p2019, p2020), "imgs": (img1, img2)}


def _profile(world, node, **kw):
    return ExamProfile.node_profile(
        org_id=world["org"].id, node_id=node.id,
        course_id=world["course"].id, **kw,
    )


# ══════════════════════════════════════════════════════════════
#  口径 1：只算已校卷
# ══════════════════════════════════════════════════════════════


def test_unverified_papers_stay_out_of_stats(world, sample):
    data = _profile(world, world["n_main"])
    # 已校三套：2016 一题 + 2018 三题 + 2020 两题（第三题没归点）= 6
    assert data["total"] == 6, data["years"]
    included = _profile(world, world["n_main"], verified_only=False)
    assert included["total"] == 16
    assert included["scope"]["verified_only"] is False
    # ★ 两种口径都要在回执里说清楚，前端才可能提示「这份数字含未校卷」
    assert data["scope"]["verified_only"] is True


def test_unverified_items_do_not_shift_level_distribution(world, sample):
    """★ 只看总数不够：未校那 10 题全是「识记」，一旦漏算会把分布扭成
      「识记最多」，出题建议跟着变成「优先出识记题」—— 完全反了。"""
    data = _profile(world, world["n_main"])
    assert data["level_distribution"]["REMEMBER"] == 0
    assert data["top_level"] == "APPLY"
    assert "应用" in data["hint"]


# ══════════════════════════════════════════════════════════════
#  口径 2：近 3 年锚点 = 库里最新一年
# ══════════════════════════════════════════════════════════════


def test_recent_window_anchored_at_latest_year_not_today(world, sample):
    data = _profile(world, world["n_main"])
    assert data["years"]["last"] == 2020
    assert data["recent"] == {
        "from": 2018, "to": 2020, "count": 5,
        "by_year": {"2018": 3, "2019": 0, "2020": 2},
    }
    # 焦点：若拿 2026 当锚点，这里会是 0
    assert data["recent"]["count"] != 0


def test_trend_compares_two_non_overlapping_windows(world, sample):
    data = _profile(world, world["n_main"])
    # 前窗 2015–2017 = 1（2016 那题），近窗 2018–2020 = 5
    assert data["previous"]["count"] == 1
    assert data["trend"] == "UP"
    assert "5" in data["trend_note"] and "1" in data["trend_note"]


def test_trend_unknown_when_span_too_short(world):
    """跨度不足 5 年就说「判不了」。两年数据说「上升」等于造结论。"""
    org, course = world["org"], world["course"]
    for year in (2019, 2020):
        p = _paper(org, course, year=year)
        _item(org, p, seq=1, nodes=[world["n_side"]])
        _finalize(org, p)

    data = _profile(world, world["n_side"])
    assert data["total"] == 2
    assert data["trend"] == "UNKNOWN"
    assert "跨度" in data["trend_note"]


def test_trend_new_when_previous_window_empty(world):
    """跨度够 5 年、但前窗（2019–2021）一道没有 → NEW（「近 3 年才开始考」）。"""
    org, course = world["org"], world["course"]
    p_old = _paper(org, course, year=2018)
    _item(org, p_old, seq=1, nodes=[world["n_main"]])   # 只用来把跨度撑开
    _finalize(org, p_old)
    for year in (2023, 2024):
        p = _paper(org, course, year=year)
        _item(org, p, seq=1, nodes=[world["n_main"]])
        _finalize(org, p)

    data = _profile(world, world["n_main"])
    assert data["previous"]["count"] == 0
    assert data["trend"] == "NEW"
    assert "才开始考" in data["hint"]


# ══════════════════════════════════════════════════════════════
#  口径 3：多点各算一次 / 未归点单列
# ══════════════════════════════════════════════════════════════


def test_multi_node_item_counts_for_each_node(world, sample):
    main = _profile(world, world["n_main"])
    side = _profile(world, world["n_side"])
    # ★ 各点 total 之和 ≥ 课程题数是正常的：一题挂两点就算两次。
    #   反过来说，如果这里是 0，说明 join 写成了「只认主考点」，
    #   那么「次要涉及」的知识点永远显示「没考过」。
    assert side["total"] == 1
    assert main["total"] > side["total"]


def test_unassigned_items_are_reported_separately(world, sample):
    data = _profile(world, world["n_main"])
    # 课程里已校 7 题，其中 1 道没归点
    assert data["unassigned_items"] == 1
    heat = ExamProfile.course_heat(
        org_id=world["org"].id, course_id=world["course"].id)
    assert heat["unassigned_items"] == 1
    # ★ 0 与「没查」必须能分开：不给 course_id 时是 None，不是 0
    none_scope = ExamProfile.node_profile(
        org_id=world["org"].id, node_id=world["n_main"].id)
    assert none_scope["unassigned_items"] is None


# ══════════════════════════════════════════════════════════════
#  口径 4：分布形状
# ══════════════════════════════════════════════════════════════


def test_level_distribution_lists_all_four_plus_unlabeled(world, sample):
    data = _profile(world, world["n_main"])
    assert data["level_distribution"] == {
        "REMEMBER": 0, "UNDERSTAND": 2, "APPLY": 3, "ANALYZE": 0,
    }
    # ★ 未标单独一个数，不塞进四档，也不悄悄丢掉
    assert data["unlabeled_level"] == 1
    assert sum(data["level_distribution"].values()) + data["unlabeled_level"] == data["total"]


def test_type_distribution_only_lists_what_occurred(world, sample):
    data = _profile(world, world["n_main"])
    assert data["type_distribution"] == {
        "CALCULATION": 3, "SINGLE_CHOICE": 2, "TRUE_FALSE": 1,
    }
    assert "FILL_BLANK" not in data["type_distribution"]
    assert data["top_type"] == "CALCULATION"


def test_figure_stats_and_hint(world, sample):
    data = _profile(world, world["n_main"])
    assert data["figure"]["with_figure"] == 2
    assert data["figure"]["ratio"] == pytest.approx(0.333, abs=0.001)
    assert data["figure"]["hot"] is False
    assert "偶尔配图" in data["hint"]


def test_empty_node_says_never_tested(world, sample):
    """一个从没被考过的点：「还没考过」+ 判不了趋势，而不是空白或 0 分档。"""
    fresh = KnowledgeNode.objects.create(
        org=world["org"], course=world["course"],
        name="齿轮 · 失效形式", subject="JXJC", code="JXJC-K03")
    data = _profile(world, fresh)
    assert data["total"] == 0
    assert data["trend"] == "UNKNOWN"
    assert "还没考过" in data["hint"]


# ══════════════════════════════════════════════════════════════
#  课程热度榜
# ══════════════════════════════════════════════════════════════


def test_course_heat_orders_by_count(world, sample):
    heat = ExamProfile.course_heat(
        org_id=world["org"].id, course_id=world["course"].id)
    assert heat["scope"]["items"] == 7
    assert heat["node_count"] == 2
    assert [n["node_id"] for n in heat["nodes"]] == [
        world["n_main"].id, world["n_side"].id,
    ]
    top = heat["nodes"][0]
    assert top["name"] == "带传动 · 传动比"
    assert top["total"] == 6
    assert top["top_level"] == "APPLY"
    assert top["top_level_label"] == "应用"
    assert top["figure"]["ratio"] == pytest.approx(0.333, abs=0.001)
    assert top["untagged_level"] == 1


def test_course_heat_limit(world, sample):
    heat = ExamProfile.course_heat(
        org_id=world["org"].id, course_id=world["course"].id, limit=1)
    assert len(heat["nodes"]) == 1


def test_soft_deleted_paper_drops_out_of_stats(world, sample):
    """★★ 删卷不级联删题（留着可恢复），但**必须退出统计**。

    否则老师删掉一套录错的卷子，画像里那几次还在 ——
    「这套卷我明明删了，怎么还显示考了 20 次」。这种错不报错，只是数不对。
    """
    p2020 = sample["papers"][3]
    before = _profile(world, world["n_main"])
    assert before["total"] == 6

    ExamPaperService.remove(org_id=world["org"].id, paper_id=p2020.pk)

    after = _profile(world, world["n_main"])
    assert after["total"] == 4, after["total"]
    # 那道没归点的题也跟着消失
    assert after["unassigned_items"] == 0
    # 卷内题还在库里（可恢复），但不再被 for_org 取到
    assert ExamItem._base_manager.filter(paper=p2020).count() == 3
    assert ExamItem.objects.for_org(world["org"].id).filter(paper=p2020).count() == 0


# ══════════════════════════════════════════════════════════════
#  HTTP 层：机构隔离与参数契约
# ══════════════════════════════════════════════════════════════


def test_profile_api_returns_node_and_numbers(world, sample):
    r = world["c"].get(
        f"/api/v1/exams/profile/nodes/{world['n_main'].id}/"
        f"?course_id={world['course'].id}")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["node"]["name"] == "带传动 · 传动比"
    assert data["total"] == 6
    assert data["scope"]["verified_only"] is True
    assert data["recent"]["count"] == 5


def test_profile_api_verified_param(world, sample):
    base = f"/api/v1/exams/profile/nodes/{world['n_main'].id}/"
    assert world["c"].get(base + "?verified=0").json()["data"]["total"] == 16
    assert world["c"].get(base + "?verified=1").json()["data"]["total"] == 6

    # ★ 乱写参数必须报错，不能当默认值 —— 静默降级会把「含未校卷」的数字
    #   当成「只算已校」给出去
    bad = world["c"].get(base + "?verified=maybe")
    assert bad.status_code == 400, bad.content


def test_foreign_node_404(world, sample):
    """别校的知识点 id 直接返回 404，而不是「给一个全 0 的画像」。"""
    foreign_org = Org.objects.create(name="第三职校", type=OrgType.SCHOOL)
    foreign_course = Course.objects.create(org=foreign_org, name="机械基础", code="JXJC2")
    foreign_node = KnowledgeNode.objects.create(
        org=foreign_org, course=foreign_course, name="外来知识点", subject="JXJC2")

    r = world["c"].get(f"/api/v1/exams/profile/nodes/{foreign_node.id}/")
    assert r.status_code == 404, r.content


def test_platform_node_is_readable(world, sample):
    """平台通用点（org 为空）可以被任何学校看 —— 它不是别校的私有资产。"""
    r = world["c"].get(f"/api/v1/exams/profile/nodes/{world['n_platform'].id}/")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["total"] == 0


def test_heat_api_requires_course_id(world):
    r = world["c"].get("/api/v1/exams/profile/nodes/")
    assert r.status_code == 400, r.content
    assert "course_id" in r.json()["message"]
