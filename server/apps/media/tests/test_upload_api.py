"""资源上传端点 `POST /api/v1/media/assets/` · 接口测试。

★★ 这个端点此前**不存在**，是「配图从未跑通一次」的上游断点：

  `MediaService.upload_directly()` 早就写好（含魔数校验、大小上限、
  扩展名白名单、路径穿越防御），但没有任何 HTTP 入口 ——
  于是界面上无处传图，`QuestionImage` 长期 0 行。

★ 断言重点不是「能传上去」，而是**四条拒绝路径都返回 400 而不是 500**：

  · 传 .docx 当配图     → MEDIA.EXTENSION_NOT_ALLOWED
  · 把 PHP 改名成 .png  → MEDIA.CONTENT_TYPE_MISMATCH
  · 传 kind=SCAN_CARD   → 参数错误（否则 5MB 限额被一个参数绕开）
  · 不带文件            → 参数错误

  这些异常定义在 storage 层、刻意不继承 `ZfError`。若统一异常处理器
  漏了映射，它们会变成 500「服务内部错误，请稍后重试」——
  老师会拿着同一个文件反复重试。
"""

from __future__ import annotations

import io

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.media.models import Asset, AssetKind
from apps.media.storage import MemoryStorage, set_backend
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db

URL = "/api/v1/media/assets/"


@pytest.fixture
def memory_storage():
    """★ 不用 LocalStorage：单测不该往磁盘 `.zf-storage/` 里写对象。"""
    set_backend(MemoryStorage())
    yield
    set_backend(None)


def _png(size: tuple[int, int] = (120, 80)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _org(name: str = "ZF 上传测试校") -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _teacher(org: Org) -> User:
    return User.objects.create_user(
        username=f"up-{org.id}", password="x", org=org,
        real_name="上传测试教师", role=Role.TEACHER,
    )


def _client(user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def _upload(client: APIClient, name: str, data: bytes, **extra):
    # ★ 必须用 SimpleUploadedFile：裸 BytesIO 没有文件名，
    #   Django 拿到的 `upload.name` 是空的 → 扩展名判定直接失败。
    from django.core.files.uploadedfile import SimpleUploadedFile

    f = SimpleUploadedFile(name, data, content_type="image/png")
    return client.post(URL, {"file": f, **extra}, format="multipart")


# ══════════════════════════════════════════════════════════════
#  正例
# ══════════════════════════════════════════════════════════════
def test_upload_png_returns_asset_with_size(memory_storage):
    org = _org()
    resp = _upload(_client(_teacher(org)), "figure.png", _png((120, 80)))

    assert resp.status_code == 201, resp.content
    body = resp.json()["data"]
    assert body["kind"] == AssetKind.QUESTION_FIGURE
    assert body["mime"] == "image/png"
    # ★ 宽高必须解析出来：`paper/export.py` 用 `a.width/a.height`
    #   算排版比例，缺了就按栏宽缩放、原图比例丢失
    assert (body["width"], body["height"]) == (120, 80)
    assert body["byte_size"] == len(_png((120, 80)))

    asset = Asset.objects.get(pk=body["id"])
    assert asset.org_id == org.id
    assert asset.kind == AssetKind.QUESTION_FIGURE


def test_upload_uses_jwt_org_not_request_field(memory_storage):
    """★ 机构只认 JWT。表单里塞别的 org_id 必须无效。

    否则换个 `org_id` 就能往别人机构的库里塞对象 —— 而且
    库里查得到、卷子上看不见，是最难排查的一类串库。
    """
    mine, other = _org("我的学校"), _org("别人的学校")
    client = _client(_teacher(mine))

    resp = _upload(client, "x.png", _png(), org_id=str(other.id))

    assert resp.status_code == 201, resp.content
    assert Asset.objects.get(pk=resp.json()["data"]["id"]).org_id == mine.id


# ══════════════════════════════════════════════════════════════
#  四条拒绝路径：必须 400 + 具体码，不能 500
# ══════════════════════════════════════════════════════════════
def test_upload_rejects_wrong_extension(memory_storage):
    org = _org()
    resp = _upload(_client(_teacher(org)), "教案.docx", b"PK\x03\x04whatever")

    assert resp.status_code == 400, resp.content
    assert resp.json()["code"] == "MEDIA.EXTENSION_NOT_ALLOWED"


def test_upload_rejects_disguised_content(memory_storage):
    """文件名 .png、内容是 PHP —— 魔数校验必须在**写盘之前**拒绝。"""
    org = _org()
    resp = _upload(_client(_teacher(org)), "x.png", b"<?php system($_GET['c']); ?>")

    assert resp.status_code == 400, resp.content
    assert resp.json()["code"] == "MEDIA.CONTENT_TYPE_MISMATCH"
    assert Asset.objects.filter(org_id=org.id).count() == 0, "被拒的文件不得留下 asset"


def test_upload_rejects_kind_outside_whitelist(memory_storage):
    """★ 不能靠传 `kind` 绕开配图 5MB 限额（SCAN_CARD 限 200MB）。"""
    org = _org()
    resp = _upload(_client(_teacher(org)), "scan.png", _png(), kind="SCAN_CARD")

    assert resp.status_code == 400, resp.content
    assert resp.json()["code"] == "COMMON.VALIDATION_ERROR"


def test_upload_requires_file(memory_storage):
    org = _org()
    resp = _client(_teacher(org)).post(URL, {}, format="multipart")

    assert resp.status_code == 400, resp.content
    assert resp.json()["code"] == "COMMON.VALIDATION_ERROR"


def test_upload_requires_org(memory_storage):
    """L3 平台管理员（org 为空）不能上传 —— 上传对象必须归属某个机构。"""
    sysadmin = User.objects.create_user(
        username="up-sys", password="x", org=None, role=Role.PLATFORM_ADMIN
    )
    resp = _upload(_client(sysadmin), "x.png", _png())

    assert resp.status_code == 403, resp.content
    assert resp.json()["code"] == "AUTH.FORBIDDEN"


def test_upload_requires_authentication(memory_storage):
    resp = _upload(APIClient(), "x.png", _png())
    assert resp.status_code == 401, resp.content
