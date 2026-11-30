"""选项图（F3）· 快照键名与读侧解析 · 单测。

★★ 这组测试守的是三个**键名对不上却不报错**的缺陷（2026-10-27 实测）：

  1. `_build_snapshot()` 写的键是 `images`，三个读取方却读 `snap.get("figures")`
     → 对外永远返回空数组，配图 0 行数据；
  2. 读取方读 `o.get("image_asset_id")`，而快照 `options[]` 从来没这个键
     → 恒 None，F3 题在卷面/答题页上四个选项全空白；
  3. 选项图真正的事实源是 `QuestionImage.attach_point`（字符串 `OPTION_A`）。

  三种形态的共同点是**没有异常、没有日志**，只能靠断言守住。
  这就是本文件存在的理由 —— 任何一次「顺手改回 `snap.get("figures")`」都必须让它变红。
"""

from __future__ import annotations

import pytest

from apps.common.constants import QuestionStatus, QuestionType
from apps.media.models import Asset, AssetKind
from apps.org.models import Org, OrgType
from apps.paper.services import PaperService
from apps.questionbank.figures import (
    option_attach_point,
    option_image_map,
    resolve_option_images,
    snapshot_images,
)
from apps.questionbank.models import (
    FigureAttachPoint,
    Question,
    QuestionBank,
    QuestionBankKind,
    QuestionImage,
    QuestionOption,
)

pytestmark = pytest.mark.django_db


def _org(name: str) -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _teacher(org: Org):
    """造一个测试教师（题目必须归到人）。

    ★ 2026-11-23 起 `create_question()` 与 `Question` 的 `created_by`
      都是**必填且非空**：无主的题在题库列表里对谁都不显示
      （「题目不见了」那个故障就是这么来的）。
      username 带随机后缀，同一次测试里可能被调多次，不能撞唯一约束。
    """
    import uuid

    from apps.accounts.models import Role, User

    return User.objects.create_user(
        username=f"ofr_{uuid.uuid4().hex[:8]}", password="x",
        role=Role.TEACHER, org=org,
    )


def _question(org: Org, stem: str = "下列哪张图是正确的三视图？") -> Question:
    bank = QuestionBank.objects.create(
        org=org, name="默认私有库", kind=QuestionBankKind.PRIVATE
    )
    return Question.objects.create(
        org=org,
        bank=bank,
        subject="JXJC",
        type=QuestionType.SINGLE_CHOICE,
        stem_html=f"<p>{stem}</p>",
        stem_text=stem,
        stem_hash=f"h-{stem}-{org.id}",
        status=QuestionStatus.APPROVED,
        created_by=_teacher(org),
    )


def _option(org: Org, q: Question, label: str, order: int) -> QuestionOption:
    return QuestionOption.objects.create(
        org=org,
        question=q,
        label=label,
        content_text="",
        content_html="",
        is_correct=(label == "A"),
        sort_order=order,
    )


def _asset(org: Org, key: str) -> Asset:
    return Asset.objects.create(
        org=org,
        kind=AssetKind.QUESTION_FIGURE,
        oss_key=f"zf/{org.id}/figure/{key}.png",
        mime="image/png",
        byte_size=1024,
    )


# ══════════════════════════════════════════════════════════════
#  1 · 拼法
# ══════════════════════════════════════════════════════════════
def test_attach_point_normalizes_label():
    assert option_attach_point("a") == "OPTION_A"
    assert option_attach_point(" A ") == "OPTION_A"
    # 判断题卷面标签是 T/F，但挂载点仍是位置字母；传进来什么就规整成什么
    assert option_attach_point("b") == "OPTION_B"
    assert option_attach_point(None) == "OPTION_"


def test_option_image_map_only_takes_option_points():
    images = [
        {"asset_id": 11, "attach_point": "STEM"},
        {"asset_id": 12, "attach_point": "OPTION_A"},
        {"asset_id": None, "attach_point": "OPTION_B"},   # 图已删
        {"asset_id": 14, "attach_point": "OPTION_C"},
        {"asset_id": 15, "attach_point": "OPTION_C"},     # 同点第二张
    ]
    assert option_image_map(images) == {"OPTION_A": 12, "OPTION_C": 14}


def test_resolve_option_images_fills_missing_only():
    options = [
        {"label": "A", "content_text": ""},
        {"label": "B", "content_text": "", "image_asset_id": 999},
        {"label": "C", "content_text": "文字选项"},
        {"label": "D", "content_text": ""},
    ]
    images = [
        {"asset_id": 12, "attach_point": "OPTION_A"},
        {"asset_id": 22, "attach_point": "OPTION_B"},
        {"asset_id": 42, "attach_point": "OPTION_D"},
    ]
    got = resolve_option_images(options, images)
    assert [o.get("image_asset_id") for o in got] == [12, 999, None, 42]
    # 入参不得被就地修改（读侧解析不该有副作用）
    assert "image_asset_id" not in options[0]


def test_resolve_option_images_without_figures_is_identity():
    options = [{"label": "A", "content_text": "x"}]
    assert resolve_option_images(options, []) == options


# ══════════════════════════════════════════════════════════════
#  2 · 快照键名（缺陷 1 的哨兵）
# ══════════════════════════════════════════════════════════════
def test_snapshot_key_is_images_not_figures():
    org = _org("ZFTEST 键名")
    q = _question(org)
    _option(org, q, "A", 1)

    snap = PaperService._build_snapshot(q)

    assert "images" in snap, "快照必须写 `images` 键"
    assert "figures" not in snap, (
        "快照不得出现 `figures` 键 —— 读取方读 `snap.get(\"figures\")` 会恒空"
    )
    assert snapshot_images(snap) == []


# ══════════════════════════════════════════════════════════════
#  3 · 端到端：选项图从 QuestionImage 一路走到 API 形状（缺陷 2 的哨兵）
# ══════════════════════════════════════════════════════════════
def test_option_figure_reaches_api_shape():
    org = _org("ZFTEST 选项图")
    q = _question(org)
    for order, label in enumerate("ABCD", 1):
        _option(org, q, label, order)
    a = _asset(org, "opt-a")
    QuestionImage.objects.create(
        org=org,
        question=q,
        attach_point=FigureAttachPoint.OPTION_B,
        asset=a,
        seq_in_question=1,
    )

    snap = PaperService._build_snapshot(q)
    images = snapshot_images(snap)
    assert len(images) == 1 and images[0]["attach_point"] == "OPTION_B"

    resolved = resolve_option_images(snap.get("options"), images)
    by_label = {o["label"]: o for o in resolved}
    assert by_label["B"]["image_asset_id"] == a.id
    assert by_label["A"].get("image_asset_id") is None

    # 三个读取方（试卷预览 / 答题页 / 练习）用的是同一个解析入口，
    # 这里断言的就是它们各自 options/figure 的最终形状
    assert images[0]["asset_id"] == a.id
    assert images[0]["review_status"] == "PENDING"


# ══════════════════════════════════════════════════════════════
#  4 · 写路径：建题带 image_asset_id 必须落成 QuestionImage（B2 的哨兵）
# ══════════════════════════════════════════════════════════════
def test_create_question_writes_option_figure_as_question_image():
    """★ 验收必须看 `question_image`，不能看 `QuestionOption.image_asset`。

    后者是**要废弃的字段**：组卷门禁 `usable_for_paper()` 只查
    `QuestionImage`，走 option 外键等于绕过逐图确认。
    """
    from apps.knowledge.models import Course
    from apps.questionbank.models import FigureReviewStatus, QuestionOption
    from apps.questionbank.services import QuestionService

    org = _org("ZFTEST 选项图写路径")
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    asset = _asset(org, "opt-a")

    q = QuestionService.create_question(
        org_id=org.id,
        course_id=course.id,
        question_type=QuestionType.SINGLE_CHOICE,
        stem_text="如图所示，下列四项中哪一个三视图是正确的？",
        answer={"value": "A"},
        options=[
            {"label": "A", "content_text": "", "image_asset_id": asset.id},
            {"label": "B", "content_text": ""},
            {"label": "C", "content_text": ""},
            {"label": "D", "content_text": ""},
        ],
        check_duplicate=False,
        created_by_id=_teacher(org).id,
    )

    imgs = QuestionImage.objects.filter(question=q, deleted_at__isnull=True)
    assert imgs.count() == 1
    img = imgs.first()
    assert img.attach_point == FigureAttachPoint.OPTION_A
    assert img.asset_id == asset.id
    assert img.review_status == FigureReviewStatus.PENDING, "新图必须待确认"

    q.refresh_from_db()
    assert q.has_figure is True
    assert q.figure_count == 1

    # ★ 不得写 `QuestionOption.image_asset`（双写会让两处事实源漂移）
    assert QuestionOption.objects.get(question=q, label="A").image_asset_id is None

    # 落库的图能被读侧解析成该选项的 image_asset_id —— 写读闭环
    snap = PaperService._build_snapshot(q)
    resolved = resolve_option_images(snap["options"], snapshot_images(snap))
    assert {o["label"]: o.get("image_asset_id") for o in resolved}["A"] == asset.id


def test_create_question_rejects_unknown_option_asset():
    """★ 传了不存在的图必须报错，不能静默丢弃后返 200。"""
    from apps.common.exceptions import ZfError
    from apps.knowledge.models import Course
    from apps.questionbank.services import QuestionService

    org = _org("ZFTEST 坏图号")
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")

    with pytest.raises(ZfError):
        QuestionService.create_question(
            org_id=org.id,
            course_id=course.id,
            question_type=QuestionType.SINGLE_CHOICE,
            stem_text="如图所示，哪个选项是对的？",
            answer={"value": "A"},
            options=[
                {"label": "A", "content_text": "", "image_asset_id": 99999999},
                {"label": "B", "content_text": ""},
                {"label": "C", "content_text": ""},
                {"label": "D", "content_text": ""},
            ],
            check_duplicate=False,
            # ★ 必须带创建人：否则会因「缺创建人」先抛 ZfError，
            #   `pytest.raises` 照样通过，验的却不是「未知 asset 被拒」。
            created_by_id=_teacher(org).id,
        )
