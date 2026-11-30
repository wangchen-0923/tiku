"""组卷池配图门禁（B3）· 单测。

★★ 这组测试守的是**判据分叉**，不是功能缺失。

 `usable_for_paper()` 是唯一合法的取题入口，而同一件事有三处判据：

   · `QuestionQuerySet.usable_for_paper()` —— 真正决定谁能进组卷池
   · `Question.is_usable_for_paper`       —— 单题属性，脚本与工作台读它
   · `FIGURE_BLOCKING_STATUSES`           —— 工作台/题库筛选读它

 三处分叉时**没有任何异常**：组卷放行一张未确认的图，卷子照常定稿，
 老师直到印出来才发现选项是空白。2026-10-27 实测就存在两处分叉：

   1. `usable_for_paper()` 读 `FIGURE_GATE_PASSED_STATUSES`（补集口径），
      另两处读 `FIGURE_BLOCKING_STATUSES`（阻断口径）。当前数值恰好等价，
      但新增一个 `FigureReviewStatus` 时只有一边会跟上 —— 这种"暂时对得上"
      比直接写错更危险。
   2. 单题属性**缺「题干提到图但无配图」这一条**，而它的 docstring 明写
      "两处都显式写出来"。注释说谎，代码没有。

 B2 落地后选项图全部落成 `QuestionImage(attach_point=OPTION_X)`，
 于是本文件同时锁住：**选项图必须与题干图走同一道门禁**。
"""

from __future__ import annotations

import pytest

from apps.common.constants import (
    FIGURE_GATE_PASSED_STATUSES,
    FigureReviewStatus,
    QuestionStatus,
    QuestionType,
)
from apps.media.models import Asset, AssetKind
from apps.org.models import Org, OrgType
from apps.questionbank.figures import option_attach_point
from apps.questionbank.models import (
    FIGURE_BLOCKING_STATUSES,
    Question,
    QuestionBank,
    QuestionBankKind,
    QuestionImage,
)

pytestmark = pytest.mark.django_db


# ══════════════════════════════════════════════════════════════
#  构造
# ══════════════════════════════════════════════════════════════
def _org(name: str) -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _bank(org: Org, kind: str = QuestionBankKind.PRIVATE) -> QuestionBank:
    # 同一 org 内 (org, kind, name) 唯一，重复取用不得再建
    bank, _ = QuestionBank.objects.get_or_create(
        org=org, kind=kind, name=f"{kind} 库-{org.id}"
    )
    return bank


def _owner(org: Org):
    """该机构的题目归属人（`question.created_by_id` 为 NOT NULL，V-189）。"""
    from apps.accounts.models import Role, User

    user = User.objects.filter(org_id=org.id).order_by("id").first()
    if user is not None:
        return user
    return User.objects.create_user(
        username=f"pgf_owner_{org.id}", password="x",
        role=Role.TEACHER, org=org,
    )


def _approved(org: Org, stem: str, bank: QuestionBank | None = None) -> Question:
    return Question.objects.create(
        org=org,
        bank=bank or _bank(org),
        subject="JXJC",
        type=QuestionType.SINGLE_CHOICE,
        stem_html=f"<p>{stem}</p>",
        stem_text=stem,
        stem_hash=f"h-{stem}-{org.id}-{Question.objects.count()}",
        status=QuestionStatus.APPROVED,
        created_by=_owner(org),
    )


def _asset(org: Org, key: str) -> Asset:
    return Asset.objects.create(
        org=org,
        kind=AssetKind.QUESTION_FIGURE,
        oss_key=f"zf/{org.id}/figure/{key}.png",
        mime="image/png",
        byte_size=1024,
    )


def _attach(org: Org, q: Question, point: str, asset: Asset | None = None) -> QuestionImage:
    return QuestionImage.objects.create(
        org=org,
        question=q,
        attach_point=point,
        asset=asset or _asset(org, f"{q.id}-{point}"),
        seq_in_question=0,
        review_status=FigureReviewStatus.PENDING,
    )


def _pool_ids(org: Org) -> set[int]:
    return set(
        Question.objects.for_org(org.id)
        .usable_for_paper()
        .values_list("id", flat=True)
    )


# ══════════════════════════════════════════════════════════════
#  1 · 常量互补（防"新增状态后单边跟进"）
# ══════════════════════════════════════════════════════════════
def test_gate_status_sets_are_complementary():
    """两个常量必须是**互补**的，且合起来覆盖枚举全集。

    `usable_for_paper()` 用 `.exclude(review_status__in=通过集合)`，
    其余三处用 `review_status__in=阻断集合`。两者只有互为补集时才等价。

    ★ 新增一个 `FigureReviewStatus` 而忘了同步其中一个，这条立刻红。
      否则症状是：组卷放行一张该状态被设计为「阻断」的图，
      或者反过来把正常题永久排除出组卷池。
    """
    passed = set(FIGURE_GATE_PASSED_STATUSES)
    blocking = set(FIGURE_BLOCKING_STATUSES)
    everything = set(FigureReviewStatus.values)

    assert not (passed & blocking), f"两个集合不得重叠：{passed & blocking}"
    assert passed | blocking == everything, (
        "两集合之并未覆盖全部状态，漏掉的会成为判据盲区："
        f"{everything - (passed | blocking)}"
    )


# ══════════════════════════════════════════════════════════════
#  2 · 选项图与题干图走同一道门禁
# ══════════════════════════════════════════════════════════════
def test_option_figure_pending_blocks_paper_pool():
    """四个选项各一张图、全部 PENDING → 该题不进组卷池。

    ★ 这是 B2 之后必须成立的：选项图落成 `QuestionImage(OPTION_X)`，
      就自动被逐图确认门禁覆盖。若哪天有人把选项图改回
      `QuestionOption.image_asset`（外键），这条立刻红 ——
      那等于给配图门禁开了一个后门。
    """
    org = _org("ZFTEST 选项图门禁")
    q = _approved(org, "下列四项三视图中正确的是________。")
    for label in "ABCD":
        _attach(org, q, option_attach_point(label))

    assert q.images.filter(deleted_at__isnull=True).count() == 4
    assert q.id not in _pool_ids(org), "有未确认的选项图，不该进组卷池"


def test_option_figures_confirmed_one_by_one_enters_pool():
    """逐图确认（不是一次全过）→ 只有最后一张确认完才进池。

    ★ 断言"确认 3 张仍被拦"，是为了排除「只检查第一张图」这类实现。
    """
    org = _org("ZFTEST 逐图确认")
    q = _approved(org, "四张图里哪一个是对的？")
    imgs = [_attach(org, q, option_attach_point(lb)) for lb in "ABCD"]

    for i, img in enumerate(imgs, 1):
        img.confirm(method="CLICK")
        if i < len(imgs):
            assert q.id not in _pool_ids(org), (
                f"确认了 {i}/4 张就放行，说明门禁只看了部分图"
            )
    assert q.id in _pool_ids(org), "四张全部确认后必须进池"


def test_deleted_option_figure_does_not_block():
    """DELETED（判定为非配图）放行 —— 否则老师删错图会永久锁死这道题。"""
    org = _org("ZFTEST 删图放行")
    q = _approved(org, "这两张图哪个是主视图？")
    keep = _attach(org, q, "OPTION_A")
    drop = _attach(org, q, "OPTION_B")

    keep.confirm(method="CLICK")
    drop.mark_deleted()          # 判定为非配图

    assert q.id in _pool_ids(org)


# ══════════════════════════════════════════════════════════════
#  3 · 单题属性 ≡ QuerySet（两处分叉的哨兵）
# ══════════════════════════════════════════════════════════════
@pytest.mark.parametrize(
    "case",
    ["plain", "option_pending", "option_confirmed", "mentions_missing", "public_bank", "draft"],
)
def test_single_question_property_matches_queryset(case: str):
    """单题属性与组卷池判据必须逐例一致。

    ★ 为什么用参数化而不是各写一条：判据以后再加条件（比如「附件题」），
      只需在 `case` 里加一个名字，一致性由同一条断言统一守。
    ★ `mentions_missing` 是历史上真实分叉过的那个方向，必须留着。
    """
    org = _org(f"ZFTEST 一致性-{case}")
    stem = "下图所示齿轮的模数为________。"
    bank_kind = QuestionBankKind.PUBLIC if case == "public_bank" else QuestionBankKind.PRIVATE
    q = _approved(org, stem if case == "mentions_missing" else "普通题干，没有提到图。",
                  bank=_bank(org, bank_kind))

    if case == "draft":
        q.status = QuestionStatus.DRAFT
        q.save(update_fields=["status"])
    elif case in ("option_pending", "option_confirmed"):
        img = _attach(org, q, "OPTION_A")
        if case == "option_confirmed":
            img.confirm(method="CLICK")
    # `plain` / `mentions_missing` / `public_bank` / `draft` 不挂图

    in_pool = q.id in _pool_ids(org)
    single = Question.objects.for_org(org.id).get(pk=q.id).is_usable_for_paper
    assert single == in_pool, (
        f"[{case}] 单题属性={single} 但组卷池={in_pool} —— "
        "两处判据分叉，老师会在「能抽到却定不了稿」之间来回试"
    )


def test_group_subquestion_not_in_pool():
    """题组小题不单独进池（否则会抽出"没有材料的小题"）。

    ★ 判据在 QuerySet 是 `.filter(group__isnull=True)`；
      单题属性若自己重写条件、漏了这一条，这条会红。
    """
    from apps.accounts.models import User
    from apps.knowledge.models import Course
    from apps.questionbank.models import QuestionGroup

    org = _org("ZFTEST 题组小题")
    teacher = User.objects.create_user(
        username=f"t-{org.id}", password="x", org=org, real_name="题组测试"
    )
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    parent = QuestionGroup.objects.create(
        org=org,
        course=course,
        stem_text="【材料】某机构工作循环如下。",
        created_by=teacher,
    )
    child = _approved(org, "（1）该机构的自由度是多少？")
    child.group = parent
    child.group_seq = 1
    child.save(update_fields=["group", "group_seq"])

    assert child.id not in _pool_ids(org)
    assert Question.objects.for_org(org.id).get(pk=child.id).is_usable_for_paper is False
