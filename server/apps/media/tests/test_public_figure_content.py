"""公共题配图跨机构读取 `GET /api/v1/media/public-figures/{id}/content/`。

★★ 这个端点给「放开媒体授权」开了一个口子，所以它**不是一个功能测试**，
   而是一组**越权测试**：每一条都在问「什么情况下必须还是 404」。

   放行的场景只有一个：图**随一道已审核通过的公共题**公开了。
   除此之外全部要 404 —— 包括那些「看起来也像公共题」的情况：

   | 场景 | 期望 | 不拦住会怎样 |
   |---|---|---|
   | 公共题的图 `PENDING`（没确认归属） | 404 | 可能是页眉、别的题的图、整页扫描 |
   | 公共题还是 `PENDING_REVIEW` | 404 | 没上架的东西先被看见了 |
   | 公共题被驳回 / 归档 | 404 | 已下架的内容还能取到图 |
   | `asset.kind=SCAN_RAW` 被公共题引用 | 404 | 整页原始试卷（含他人答卷）外泄 |
   | 私有题的图 | 404 | 那就等于没有机构隔离 |
   | 库 `kind` 手改成 `PUBLIC` 但 org 是学校 | 404 | 脏数据直接把全校私有图公开 |
   | 已软删的图 / 已软删的引 | 404 | 清理过的图还能被旧链接取到 |

★ 老端点 `/media/assets/{id}/content/` **一行没改**，本文件的第 2 条专门
  钉住这件事：同一个 asset，学校账号走老端点必须还是 404。
  否则「新开一个端点」就退化成「悄悄放宽了原来那个」。
"""

from __future__ import annotations

import io

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import (
    AssetKind,
    FigureConfirmMethod,
    FigureReviewStatus,
    QuestionStatus,
)
from apps.knowledge.models import Course
from apps.media.models import Asset
from apps.media.services import MediaService
from apps.media.storage import MemoryStorage, set_backend
from apps.org.models import Org, OrgType
from apps.org.services import OrgService
from apps.questionbank.models import Question, QuestionImage
from apps.questionbank.services import QuestionBankService, QuestionService

pytestmark = pytest.mark.django_db

PUBLIC_URL = "/api/v1/media/public-figures/{}/content/"
ORG_URL = "/api/v1/media/assets/{}/content/"


# ══════════════════════════════════════════════════════════════
#  夹具
# ══════════════════════════════════════════════════════════════


@pytest.fixture
def memory_storage():
    set_backend(MemoryStorage())
    yield
    set_backend(None)


def _png(color: tuple[int, int, int] = (30, 90, 200)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (120, 80), color).save(buf, format="PNG")
    return buf.getvalue()


def _school(name: str) -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _teacher(org: Org, tag: str = "") -> User:
    return User.objects.create_user(
        username=f"pf-{org.id}{tag}", password="x", org=org,
        real_name="测试教师", role=Role.TEACHER,
    )


_OPTIONS = [
    {"label": "A", "content_text": "甲", "is_correct": True},
    {"label": "B", "content_text": "乙", "is_correct": False},
    {"label": "C", "content_text": "丙", "is_correct": False},
    {"label": "D", "content_text": "丁", "is_correct": False},
]


def _private_question(org: Org, teacher: User, stem: str) -> Question:
    course, _ = Course.objects.get_or_create(
        org=org, code="JXJC", defaults={"name": "机械基础"})
    return QuestionService.create_question(
        org_id=org.id,
        course_id=course.id,
        question_type="SINGLE_CHOICE",
        stem_text=stem,
        answer={"value": "A"},
        options=_OPTIONS,
        created_by_id=teacher.pk,
    )


def _attach(
    org: Org,
    q: Question,
    teacher: User,
    *,
    kind: str = AssetKind.QUESTION_FIGURE,
    confirm: bool = True,
) -> QuestionImage:
    """给题挂一张图。`kind` 可换成 `SCAN_RAW` 试越权。"""
    asset = MediaService.upload_directly(
        org_id=org.id, kind=AssetKind.QUESTION_FIGURE, filename="f.png",
        data=_png(), mime="image/png", created_by_id=teacher.pk,
        width=120, height=80,
    )
    if kind != AssetKind.QUESTION_FIGURE:
        # 上传口只收 QUESTION_FIGURE（5MB 限额防绕过），所以改 kind 要直接写库
        Asset.objects.filter(pk=asset.pk).update(kind=kind)
        asset.refresh_from_db()

    img = QuestionService.attach_figure(
        org_id=org.id, question_id=q.id, asset_id=asset.id,
        attach_point="STEM", seq_in_question=1,
    )
    if confirm:
        img.confirm(FigureConfirmMethod.CLICK, user=teacher)
        img.refresh_from_db()
    return img


def _publish(org: Org, teacher: User, *, approve: bool = True) -> Question:
    """本校题 → 提交公共库 →（可选）审核通过。返回公共题。"""
    q = _private_question(org, teacher, "如图所示的阶梯轴，主视图漏画了哪条线？")
    _attach(org, q, teacher)
    out = QuestionBankService.submit_to_public(
        org_id=org.id, question_id=q.id, operator=teacher)
    pub = Question.objects.all_orgs().get(pk=out["public_question_id"])

    if approve:
        reviewer = _teacher(OrgService.require_platform_org(), "-rv")
        QuestionBankService.review_public(
            question_id=pub.id, action="APPROVE", operator=reviewer)
        pub.refresh_from_db()
    return pub


def _client(user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    return c


# ══════════════════════════════════════════════════════════════
#  放行：唯一的一条正路
# ══════════════════════════════════════════════════════════════


def test_approved_public_figure_readable_by_other_school(memory_storage):
    """A 校提交并过审后，B 校能取到图，且**字节完全一致**。"""
    a = _school("ZF 公共图 A 校")
    teacher_a = _teacher(a)
    pub = _publish(a, teacher_a)
    img = pub.images.first()
    asset = img.asset

    b = _school("ZF 公共图 B 校")
    teacher_b = _teacher(b, "-b")

    resp = _client(teacher_b).get(PUBLIC_URL.format(asset.id))

    assert resp.status_code == 200, resp.content[:200]
    assert resp["Content-Type"] == "image/png"
    body = b"".join(resp.streaming_content) if resp.streaming else resp.content
    assert body == memory_storage_get(asset)
    assert len(body) == asset.byte_size


def memory_storage_get(asset: Asset) -> bytes:
    """直接从对象存储取原始字节，用来比对响应体。"""
    from apps.media.storage import get_backend

    return get_backend().get(asset.oss_key)


# ══════════════════════════════════════════════════════════════
#  老端点不受影响（这条一红就说明「放宽了原来的口径」）
# ══════════════════════════════════════════════════════════════


def test_org_endpoint_still_404_for_cross_org_asset(memory_storage):
    """同一个 asset：新端点 200，老端点对别校必须还是 404。"""
    a = _school("ZF 公共图 C 校")
    pub = _publish(a, _teacher(a))
    asset_id = pub.images.first().asset_id

    b = _school("ZF 公共图 D 校")
    teacher_b = _teacher(b, "-b")
    client = _client(teacher_b)

    assert client.get(PUBLIC_URL.format(asset_id)).status_code == 200
    # ★ 老端点一行没改
    assert client.get(ORG_URL.format(asset_id)).status_code == 404


def test_platform_admin_org_endpoint_cannot_read_school_asset(memory_storage):
    """反向也不能顺带放开：平台机构读学校的图仍然 404。"""
    a = _school("ZF 公共图 E 校")
    q = _private_question(a, _teacher(a), "只在本校的题")
    img = _attach(a, q, _teacher(a, "-2"))

    platform = OrgService.require_platform_org()
    admin = _teacher(platform, "-adm")
    assert _client(admin).get(ORG_URL.format(img.asset_id)).status_code == 404


# ══════════════════════════════════════════════════════════════
#  拒绝：六种「看起来像公共题」的情况
# ══════════════════════════════════════════════════════════════


def test_pending_public_figure_is_404(memory_storage):
    """公共题的图 `PENDING`（归属没确认）→ 404。"""
    a = _school("ZF 公共图 F 校")
    teacher_a = _teacher(a)
    q = _private_question(a, teacher_a, "图还没确认")
    img = _attach(a, q, teacher_a, confirm=False)

    # 直接造一道已审公共题引用它，绕过 `submit_to_public`（那里会拦未确认）
    pub = _publish(a, teacher_a)
    QuestionImage.objects.create(
        org_id=OrgService.require_platform_org().id,
        question=pub,
        asset_id=img.asset_id,
        attach_point="STEM",
        review_status=FigureReviewStatus.PENDING,
    )

    b = _school("ZF 公共图 G 校")
    assert _client(_teacher(b, "-b")).get(
        PUBLIC_URL.format(img.asset_id)).status_code == 404


def test_unreviewed_public_question_figure_is_404(memory_storage):
    """公共题还在待审 → 图不可见。"""
    a = _school("ZF 公共图 H 校")
    pub = _publish(a, _teacher(a), approve=False)
    assert pub.status == QuestionStatus.PENDING_REVIEW
    asset_id = pub.images.first().asset_id

    b = _school("ZF 公共图 I 校")
    assert _client(_teacher(b, "-b")).get(
        PUBLIC_URL.format(asset_id)).status_code == 404


def test_rejected_public_question_figure_is_404(memory_storage):
    """公共题被驳回 → 图不可见（驳回后原来的链接必须立刻失效）。"""
    a = _school("ZF 公共图 J 校")
    teacher_a = _teacher(a)
    pub = _publish(a, teacher_a, approve=False)
    asset_id = pub.images.first().asset_id

    # 先确认过审时能读，再驳回
    b = _school("ZF 公共图 K 校")
    teacher_b = _teacher(b, "-b")
    reviewer = _teacher(OrgService.require_platform_org(), "-rv2")
    QuestionBankService.review_public(
        question_id=pub.id, action="APPROVE", operator=reviewer)
    pub.refresh_from_db()
    assert _client(teacher_b).get(PUBLIC_URL.format(asset_id)).status_code == 200

    # 撤回成待审再驳回（状态机只允许从 PENDING_REVIEW 审）
    Question.objects.all_orgs().filter(pk=pub.pk).update(
        status=QuestionStatus.PENDING_REVIEW)
    QuestionBankService.review_public(
        question_id=pub.id, action="REJECT", operator=reviewer,
        reason="配图与题干不符")
    pub.refresh_from_db()
    assert pub.status == QuestionStatus.REJECTED
    assert _client(teacher_b).get(
        PUBLIC_URL.format(asset_id)).status_code == 404


def test_scan_raw_asset_is_404_even_if_referenced(memory_storage):
    """`kind=SCAN_RAW`（整页扫描原图）即使被已审公共题引用也不能读。

    ★ 这是最贵的一条：整页扫描图里有别人的答卷、姓名、学号。
      只判「有没有公共题引用」是不够的，必须连 kind 一起判。
    """
    a = _school("ZF 公共图 L 校")
    teacher_a = _teacher(a)
    q = _private_question(a, teacher_a, "题目引用了整页扫描图")
    img = _attach(a, q, teacher_a, kind=AssetKind.SCAN_RAW)

    pub = _publish(a, teacher_a)
    QuestionImage.objects.create(
        org_id=OrgService.require_platform_org().id,
        question=pub,
        asset_id=img.asset_id,
        attach_point="STEM",
        review_status=FigureReviewStatus.CONFIRMED,
    )

    b = _school("ZF 公共图 M 校")
    assert _client(_teacher(b, "-b")).get(
        PUBLIC_URL.format(img.asset_id)).status_code == 404


def test_private_question_figure_is_404(memory_storage):
    """本校私有题（已审通过）的图，别校读不到 —— 机构隔离仍在。"""
    a = _school("ZF 公共图 N 校")
    teacher_a = _teacher(a)
    q = _private_question(a, teacher_a, "本校私有题")
    img = _attach(a, q, teacher_a)

    b = _school("ZF 公共图 O 校")
    assert _client(_teacher(b, "-b")).get(
        PUBLIC_URL.format(img.asset_id)).status_code == 404


def test_bank_kind_flipped_to_public_on_school_org_is_404(memory_storage):
    """库 `kind` 被手改成 `PUBLIC` 但 org 还是学校 → 404（深度防御）。

    ★ 只判 `bank.kind == PUBLIC` 是不够的：那是数据库里一个字符串，
      改错一行（或在 admin 里点错）就能把整校私有图挂上公共端点。
      必须再判 `bank.org.type == PLATFORM`。
    """
    a = _school("ZF 公共图 P 校")
    teacher_a = _teacher(a)
    q = _private_question(a, teacher_a, "脏数据：kind 被改成 PUBLIC")
    img = _attach(a, q, teacher_a)

    from apps.questionbank.models import QuestionBank, QuestionBankKind

    QuestionBank.objects.filter(pk=q.bank_id).update(
        kind=QuestionBankKind.PUBLIC)
    Question.objects.filter(pk=q.pk).update(status=QuestionStatus.APPROVED)

    b = _school("ZF 公共图 Q 校")
    assert _client(_teacher(b, "-b")).get(
        PUBLIC_URL.format(img.asset_id)).status_code == 404


def test_soft_deleted_figure_is_404(memory_storage):
    """图被软删（判定为非配图）→ 404，哪怕题还是已审公共题。"""
    a = _school("ZF 公共图 R 校")
    teacher_a = _teacher(a)
    pub = _publish(a, teacher_a)
    img = pub.images.first()
    asset_id = img.asset_id

    b = _school("ZF 公共图 S 校")
    teacher_b = _teacher(b, "-b")
    assert _client(teacher_b).get(PUBLIC_URL.format(asset_id)).status_code == 200

    img.delete()
    assert _client(teacher_b).get(
        PUBLIC_URL.format(asset_id)).status_code == 404


def test_requires_authentication(memory_storage):
    """未登录 → 401（不是 404）。公共图不等于公开图。"""
    a = _school("ZF 公共图 T 校")
    pub = _publish(a, _teacher(a))
    asset_id = pub.images.first().asset_id

    assert APIClient().get(PUBLIC_URL.format(asset_id)).status_code in (401, 403)


# ══════════════════════════════════════════════════════════════
#  序列化：`content_url` 必须指向对的端点
# ══════════════════════════════════════════════════════════════


def test_detail_content_url_uses_public_endpoint_for_public_figure(
    memory_storage,
):
    """公共题详情里，图的 `content_url` 走新端点。"""
    a = _school("ZF 公共图 U 校")
    pub = _publish(a, _teacher(a))
    asset_id = pub.images.first().asset_id

    b = _school("ZF 公共图 V 校")
    teacher_b = _teacher(b, "-b")
    resp = _client(teacher_b).get(f"/api/v1/questions/{pub.id}/")

    assert resp.status_code == 200, resp.content[:300]
    figs = resp.json()["data"]["figures"]
    assert len(figs) == 1
    assert figs[0]["content_url"] == PUBLIC_URL.format(asset_id)


def test_detail_content_url_uses_org_endpoint_for_private_figure(
    memory_storage,
):
    """本校私有题详情里，图的 `content_url` 仍走老端点。"""
    a = _school("ZF 公共图 W 校")
    teacher_a = _teacher(a)
    q = _private_question(a, teacher_a, "本校私有题，走老端点")
    img = _attach(a, q, teacher_a)

    resp = _client(teacher_a).get(f"/api/v1/questions/{q.id}/")

    assert resp.status_code == 200, resp.content[:300]
    figs = resp.json()["data"]["figures"]
    assert figs[0]["content_url"] == ORG_URL.format(img.asset_id)
