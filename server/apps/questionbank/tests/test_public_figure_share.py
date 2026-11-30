"""公共库带图（B4·方案三）· 服务层单测。

★★ 这一组守的是「跨机构复制配图」的四个坑，它们**全都不报错**：

  ① **共享 asset 行而不复制**
     源校清理一次媒体库，公共库/下游校的题全裂 —— 而删除当时
     没有任何提示，要等图片 404 才发现。所以必须断言「新 asset 归
     目标机构」「oss_key 不在源机构命名空间下」「字节真拷了一份」。

  ② **`ref_count` 沿用源值**
     新行「凭空有引用」，`delete_asset()` 那条「`ref_count > 0` 就拒删」
     的铁律会永远拦住它 —— 而它一个引用者都没有。所以断言
     副本 asset 的 `ref_count` 恰好是「被挂了几次」。

  ③ **上传方向带未确认的图**
     下游被 `usable_for_paper()` 的配图门禁拦住，而那时没人知道
     原因是「上游那所学校没确认」。所以断言未确认即拒，且拒完
     **公共库里没有半成品**。

  ④ **下载方向把图落成 PENDING**
     方案三立刻退化成方案一（还要手工逐张点 4 次确认），
     而下载接口照样 200 —— 老师只会觉得「这个功能没什么用」。
     所以断言下载后 `approve()` 能过门禁、题能进组卷池。

★ 全部用 `MemoryStorage`：单测不该往磁盘 `.zf-storage/` 写对象。
"""

from __future__ import annotations

import io

import pytest

from apps.accounts.models import Role, User
from apps.common.constants import FigureConfirmMethod, FigureReviewStatus
from apps.common.exceptions import ZfError
from apps.knowledge.models import Course
from apps.media.models import Asset, AssetKind
from apps.media.services import MediaService
from apps.media.storage import MemoryStorage, get_backend, set_backend
from apps.org.models import Org, OrgType
from apps.org.services import OrgService
from apps.questionbank.models import (
    FigureAttachPoint,
    Question,
    QuestionImage,
)
from apps.questionbank.services import (
    QuestionBankService,
    QuestionService,
)

pytestmark = pytest.mark.django_db


# ══════════════════════════════════════════════════════════════
#  夹具
# ══════════════════════════════════════════════════════════════


@pytest.fixture
def memory_storage():
    set_backend(MemoryStorage())
    yield get_backend()
    set_backend(None)


def _png(color: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    """造一张真 PNG。

    ★ 必须是真图：`upload_directly()` 会逐字节校验魔数，
      随手 `b"fake png"` 会被 `ContentTypeMismatch` 拒掉，
      而那个异常**不继承 `ZfError`**，排查时会误以为是服务缺陷。
    """
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (120, 80), color).save(buf, format="PNG")
    return buf.getvalue()


def _school(name: str) -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _teacher(org: Org, tag: str = "") -> User:
    return User.objects.create_user(
        username=f"t-{org.id}{tag}", password="x", org=org,
        real_name="测试教师", role=Role.TEACHER,
    )


def _course(org: Org, code: str = "JXJC") -> Course:
    return Course.objects.create(org=org, name="机械基础", code=code)


_OPTIONS = [
    {"label": "A", "content_text": "选项甲", "is_correct": True},
    {"label": "B", "content_text": "选项乙", "is_correct": False},
    {"label": "C", "content_text": "选项丙", "is_correct": False},
    {"label": "D", "content_text": "选项丁", "is_correct": False},
]


def _question(org: Org, course: Course, teacher: User, stem: str) -> Question:
    return QuestionService.create_question(
        org_id=org.id,
        course_id=course.id,
        question_type="SINGLE_CHOICE",
        stem_text=stem,
        answer={"value": "A"},
        options=_OPTIONS,
        created_by_id=teacher.pk,
    )


def _figure(
    org: Org,
    q: Question,
    teacher: User,
    *,
    attach_point: str = FigureAttachPoint.STEM,
    seq: int = 1,
    confirmed: bool = True,
    color: tuple[int, int, int] = (200, 30, 30),
) -> QuestionImage:
    """给题挂一张图；`confirmed=True` 时顺手确认。"""
    asset = MediaService.upload_directly(
        org_id=org.id,
        kind=AssetKind.QUESTION_FIGURE,
        filename="fig.png",
        data=_png(color),
        mime="image/png",
        created_by_id=teacher.pk,
        width=120,
        height=80,
    )
    img = QuestionService.attach_figure(
        org_id=org.id,
        question_id=q.id,
        asset_id=asset.id,
        attach_point=attach_point,
        seq_in_question=seq,
    )
    if confirmed:
        img.confirm(FigureConfirmMethod.CLICK, user=teacher)
    return img


# ══════════════════════════════════════════════════════════════
#  上传方向：本校 → 公共库
# ══════════════════════════════════════════════════════════════


def test_submit_copies_figure_assets_to_platform_org(memory_storage):
    """带 1 张已确认图提交 → 公共题的图是**平台机构自己的** asset。"""
    org = _school("ZF 共享校 A")
    course = _course(org)
    teacher = _teacher(org)
    q = _question(org, course, teacher, "如图所示的阶梯轴，主视图漏画了哪条线？")
    src_img = _figure(org, q, teacher)

    out = QuestionBankService.submit_to_public(
        org_id=org.id, question_id=q.id, operator=teacher,
    )

    assert out["shared_figures"] == 1
    assert out["dropped_figures"] == 0

    pub = Question.objects.all_orgs().get(pk=out["public_question_id"])
    imgs = list(pub.images.filter(deleted_at__isnull=True))
    assert len(imgs) == 1
    got = imgs[0]

    # ① 归平台机构所有 —— 不是共享源校那一行
    platform = OrgService.require_platform_org()
    assert got.org_id == platform.id
    assert got.asset_id != src_img.asset_id, "图 asset 被共享了，没有复制"
    assert got.asset.org_id == platform.id
    # oss_key 不在源校命名空间下：否则源校清理命名空间会连带删掉
    assert got.asset.oss_key.startswith(f"zf/{platform.id}/")
    assert got.asset.oss_key != src_img.asset.oss_key

    # ② 元数据跟着内容走
    assert got.attach_point == src_img.attach_point
    assert got.asset.mime == "image/png"
    assert (got.asset.width, got.asset.height) == (120, 80)
    assert got.asset.byte_size == src_img.asset.byte_size
    assert got.asset.phash == src_img.asset.phash
    assert got.asset.sha256 == src_img.asset.sha256

    # ③ 引用计数从 0 起算再挂 1 次（不是沿用源校的 1）
    assert got.asset.ref_count == got.asset.question_images.count() == 1

    # ④ 已确认，且留痕「随题导入」
    assert got.review_status == FigureReviewStatus.CONFIRMED
    assert got.confirm_method == FigureConfirmMethod.IMPORT
    # ★ 不是本校任何人确认的 —— 填个名字会让「图不对找谁」指向无关的人
    assert got.confirmed_by_id is None
    assert got.confirmed_at is not None

    # ⑤ 反规范化缓存对齐
    pub.refresh_from_db()
    assert pub.has_figure is True
    assert pub.figure_count == 1


def test_submit_copies_bytes_not_just_metadata(memory_storage):
    """复制的是**字节**：从目标 key 读回来必须与源图一模一样。"""
    org = _school("ZF 共享校 B")
    course = _course(org)
    teacher = _teacher(org)
    q = _question(org, course, teacher, "如图所示的机构，AB 是曲柄吗？")
    src_img = _figure(org, q, teacher, color=(10, 200, 10))

    out = QuestionBankService.submit_to_public(
        org_id=org.id, question_id=q.id, operator=teacher,
    )

    pub = Question.objects.all_orgs().get(pk=out["public_question_id"])
    got = pub.images.filter(deleted_at__isnull=True).first()
    raw = memory_storage.get(got.asset.oss_key)
    assert raw == memory_storage.get(src_img.asset.oss_key)
    assert len(raw) > 0


def test_submit_f3_copies_option_attach_points(memory_storage):
    """F3 题：4 个选项各一张图 → 挂载点 `OPTION_A~D` 原样带过去。

    ★ 挂载点丢了，公共题会变成「四张图全挂在题干上」——
      题还能打开、还能下，但四个选项都是空白，而整套图躺在题干下面。
    """
    org = _school("ZF 共享校 C")
    course = _course(org)
    teacher = _teacher(org)
    q = _question(org, course, teacher, "如图所示，哪个是正确的主视图？")
    points = [
        FigureAttachPoint.OPTION_A, FigureAttachPoint.OPTION_B,
        FigureAttachPoint.OPTION_C, FigureAttachPoint.OPTION_D,
    ]
    for i, p in enumerate(points, start=1):
        _figure(org, q, teacher, attach_point=p, seq=i,
                color=(30 * i, 60, 90))

    out = QuestionBankService.submit_to_public(
        org_id=org.id, question_id=q.id, operator=teacher,
    )

    assert out["shared_figures"] == 4
    pub = Question.objects.all_orgs().get(pk=out["public_question_id"])
    got = sorted(
        pub.images.filter(deleted_at__isnull=True).values_list(
            "attach_point", flat=True),
    )
    assert got == sorted(points)
    pub.refresh_from_db()
    assert pub.figure_count == 4


def test_submit_refuses_unconfirmed_figure_and_leaves_nothing(memory_storage):
    """有一张图没确认 → 拒，且公共库里**不留半成品**。

    ★ 半成品的表现：「公共库里已经有这道题了，但图少一张」。
      它不会报错，只会让平台审核员收到一道看不清的题。
    """
    org = _school("ZF 共享校 D")
    course = _course(org)
    teacher = _teacher(org)
    q = _question(org, course, teacher, "如图所示的零件图，尺寸标注有几处错误？")
    _figure(org, q, teacher, attach_point=FigureAttachPoint.OPTION_A, seq=1)
    _figure(org, q, teacher, attach_point=FigureAttachPoint.OPTION_B, seq=2,
            confirmed=False)

    before = Question.objects.all_orgs().filter(
        bank__kind="PUBLIC").count()

    with pytest.raises(ZfError) as exc:
        QuestionBankService.submit_to_public(
            org_id=org.id, question_id=q.id, operator=teacher,
        )

    assert "还没确认" in str(exc.value.detail)
    assert exc.value.extra.get("unconfirmed_count") == 1
    assert Question.objects.all_orgs().filter(bank__kind="PUBLIC").count() == before


def test_submit_drop_figures_still_available_as_escape_hatch(memory_storage):
    """`drop_figures=True` 仍是逃生门：不带图提交，且如实记数。"""
    org = _school("ZF 共享校 E")
    course = _course(org)
    teacher = _teacher(org)
    q = _question(org, course, teacher, "如图所示，该机构的自锁条件是什么？")
    _figure(org, q, teacher)

    out = QuestionBankService.submit_to_public(
        org_id=org.id, question_id=q.id, operator=teacher, drop_figures=True,
    )

    assert out["shared_figures"] == 0
    assert out["dropped_figures"] == 1
    pub = Question.objects.all_orgs().get(pk=out["public_question_id"])
    assert pub.images.filter(deleted_at__isnull=True).count() == 0
    assert pub.has_figure is False


def test_no_figure_question_submits_without_figure_noise(memory_storage):
    """无图题：`shared_figures == dropped_figures == 0`。

    ★ 两个都是 0 才分得清「本来没图」——用一个字段的话，
      0 既可能是「没图」也可能是「有图但丢了」。
    """
    org = _school("ZF 共享校 F")
    course = _course(org)
    teacher = _teacher(org)
    q = _question(org, course, teacher, "螺纹连接的自锁条件是什么？")

    out = QuestionBankService.submit_to_public(
        org_id=org.id, question_id=q.id, operator=teacher,
    )

    assert out["shared_figures"] == 0
    assert out["dropped_figures"] == 0
    pub = Question.objects.all_orgs().get(pk=out["public_question_id"])
    assert pub.figure_count == 0


# ══════════════════════════════════════════════════════════════
#  下载方向：公共库 → 本校
# ══════════════════════════════════════════════════════════════


def _shared_question(
    *, tag: str, points: list[str] | None = None,
) -> tuple[Org, Course, User, Question, Question]:
    """造一道「本校题 → 提交到公共库 → 平台审核通过」的完整链路。"""
    org = _school(f"ZF 下载校 {tag}")
    course = _course(org)
    teacher = _teacher(org, tag)
    q = _question(org, course, teacher, f"如图所示，该零件的主视图怎么看？{tag}")
    for i, p in enumerate(points or [FigureAttachPoint.STEM], start=1):
        _figure(org, q, teacher, attach_point=p, seq=i,
                color=(40 + i, 80, 120))

    out = QuestionBankService.submit_to_public(
        org_id=org.id, question_id=q.id, operator=teacher,
    )
    pub = Question.objects.all_orgs().get(pk=out["public_question_id"])
    # 平台审核通过（下载只收 APPROVED）；`q.approve()` 会再查一次配图门禁，
    # 所以这一步同时验证了「上传带过去的图是已确认的」
    QuestionBankService.review_public(
        question_id=pub.id, action="APPROVE", operator=teacher,
    )
    pub.refresh_from_db()
    return org, course, teacher, q, pub


def test_download_copies_figures_to_school_org(memory_storage):
    """下载 → 本校副本带图，asset 归本校，字节一致，状态 CONFIRMED。"""
    org, course, teacher, _src, pub = _shared_question(tag="A")

    out = QuestionBankService.download_public(
        org_id=org.id, question_id=pub.id, operator=teacher,
        course_id=course.id,
    )

    assert out["copied_figures"] == 1
    assert out["missing_figures"] == []
    assert out["lost_figures"] == 0

    new_q = Question.objects.for_org(org.id).get(pk=out["question_id"])
    assert new_q.has_figure is True and new_q.figure_count == 1
    img = new_q.images.get(deleted_at__isnull=True)

    assert img.org_id == org.id
    assert img.asset.org_id == org.id
    assert img.asset.oss_key.startswith(f"zf/{org.id}/")
    assert img.asset.oss_key != pub.images.get().asset.oss_key
    assert img.asset.ref_count == 1

    assert img.review_status == FigureReviewStatus.CONFIRMED
    assert img.confirm_method == FigureConfirmMethod.IMPORT
    assert img.confirmed_by_id is None

    # 字节与公共库那份一致
    pub_asset = pub.images.get(deleted_at__isnull=True).asset
    assert memory_storage.get(img.asset.oss_key) == memory_storage.get(
        pub_asset.oss_key)


def test_downloaded_f3_question_passes_figure_gate(memory_storage):
    """F3 题下载后 `approve()` 能过门禁、能进组卷池。

    ★★ 这是方案三存在的**唯一理由**：下载来就能用。
      若图落成 PENDING，`approve()` 会抛「配图未确认」——
      老师得先找齐 4 张图逐张点确认，方案三等于没做。
    """
    points = [
        FigureAttachPoint.OPTION_A, FigureAttachPoint.OPTION_B,
        FigureAttachPoint.OPTION_C, FigureAttachPoint.OPTION_D,
    ]
    org, course, teacher, _src, pub = _shared_question(tag="B", points=points)

    # ★★ 2026-11-22（批次 B）：下载**必须**绑定知识点才能进组卷池。
    #   以前按 `node.code` 自动匹配，一人一棵树之后必然挂错/挂空，
    #   改为教师手动选；没绑的题进不了池（`usable_for_paper` 条件 4）。
    #   这里建一个自己的知识点再下载 —— 否则这个用例会变成
    #   「图过了、题却不在池里」，而原因与配图毫无关系。
    from apps.knowledge.models import KnowledgeNode

    node = KnowledgeNode.objects.create(
        org=org, course=course, subject=course.code,
        name="主视图", code=f"{course.code}-B-K01", level=4,
        created_by=teacher,
    )

    out = QuestionBankService.download_public(
        org_id=org.id, question_id=pub.id, operator=teacher,
        course_id=course.id, node_ids=[node.id],
    )
    assert out["copied_figures"] == 4
    assert out["needs_knowledge_binding"] is False

    new_q = Question.objects.for_org(org.id).get(pk=out["question_id"])
    # 挂载点原样，且 4 个选项都点得到图
    assert sorted(
        new_q.images.filter(deleted_at__isnull=True).values_list(
            "attach_point", flat=True),
    ) == sorted(points)

    # 审核通过不报「配图未确认」
    QuestionService.approve_question(
        org_id=org.id, question_id=new_q.id, operator=teacher,
    )
    # 进得了组卷池
    pool = Question.objects.for_org(org.id).usable_for_paper()
    assert pool.filter(pk=new_q.id).exists()


def test_download_missing_object_is_recorded_not_fatal(memory_storage):
    """公共库那份图的对象没了 → 题目照常下载，但如实报 `missing_figures`。

    ★ 选「照常下载」而不是「整笔失败」：老师至少拿到题干，
      补一张图几十秒；整笔失败则连题都没有，还得重下一遍。
    ★ 但**必须留痕**：静默跳过的话，老师看到的是一道
      「题干写着『如图』但没有图」的题，而原因查不到。
    """
    org, course, teacher, _src, pub = _shared_question(tag="C")
    pub_asset = pub.images.get(deleted_at__isnull=True).asset
    # 模拟「对象存储里文件不见了」（历史清理、迁移漏拷、S3 生命周期规则）
    memory_storage.delete(pub_asset.oss_key)

    out = QuestionBankService.download_public(
        org_id=org.id, question_id=pub.id, operator=teacher,
        course_id=course.id,
    )

    assert out["copied_figures"] == 0
    assert len(out["missing_figures"]) == 1
    assert out["missing_figures"][0]["attach_point"] == FigureAttachPoint.STEM

    new_q = Question.objects.for_org(org.id).get(pk=out["question_id"])
    assert new_q.images.filter(deleted_at__isnull=True).count() == 0
    assert new_q.has_figure is False
    # ★ 题干提了图但没有图 → 组卷池不收，界面上有「提到图但没有配图」的提示
    assert new_q.referenced_figure_missing is True


def test_download_does_not_share_asset_with_public_library(memory_storage):
    """副本 asset 与公共库 asset 完全独立：改一边不影响另一边。"""
    org, course, teacher, _src, pub = _shared_question(tag="D")
    pub_asset = pub.images.get(deleted_at__isnull=True).asset

    out = QuestionBankService.download_public(
        org_id=org.id, question_id=pub.id, operator=teacher,
        course_id=course.id,
    )
    new_q = Question.objects.for_org(org.id).get(pk=out["question_id"])
    mine = new_q.images.get(deleted_at__isnull=True).asset

    assert mine.pk != pub_asset.pk
    assert mine.oss_key != pub_asset.oss_key
    # 删掉本校这份对象，公共库那份必须还在
    memory_storage.delete(mine.oss_key)
    assert memory_storage.exists(pub_asset.oss_key)


def test_copy_to_org_refuses_same_org(memory_storage):
    """同机构「复制」直接拒 —— 否则凭空多一份重复行 + 多占一份存储。"""
    org = _school("ZF 同机构校")
    course = _course(org)
    teacher = _teacher(org)
    q = _question(org, course, teacher, "如图所示的轴，属于哪一类？")
    img = _figure(org, q, teacher)

    with pytest.raises(ZfError) as exc:
        MediaService.copy_to_org(
            src_org_id=org.id, asset_id=img.asset_id,
            target_org_id=org.id, created_by_id=teacher.pk,
        )
    assert "无需复制" in str(exc.value.detail)
    assert Asset.objects.for_org(org.id).count() == 1
