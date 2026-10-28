"""资源（asset）与对象存储 · 视图层。

职责：参数校验、权限、调 Service/Selector、序列化。
★ 禁止业务计算、禁止直接 ORM 写。

★ 本文件只实现三件事：
  · `GET /api/v1/media/assets/{id}/content/` 取原始字节（**本机构**）
  · `GET /api/v1/media/public-figures/{id}/content/` 取公共题配图
    （**跨机构**，五道闸门见 `MediaService.read_public_figure_bytes()`）
  · `POST /api/v1/media/assets/`              上传一张图片

  ★ 前端拿 `asset_id` 后必须**用已认证的 fetch 取字节**再
    `URL.createObjectURL`，不能直接 `<img src="/api/v1/media/...">` ——
    `<img>` 不带 `Authorization` 头，会 401（JWT 存在 localStorage）。
"""

from __future__ import annotations

import io
import logging

from django.http import HttpResponse
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import created

logger = logging.getLogger(__name__)


#: 允许经 HTTP 上传的资源类型。
#:
#: ★ 只有一个，不是遗漏。其余类型都由各自模块的**专用入口**收：
#:     UPLOAD_SOURCE / PAPER_PDF → `/ingest/...`
#:     SCAN_CARD (200MB)         → `/omr/batches/*/upload/`
#:   这里一旦放开，配图 5MB 的限额就能被一个 `kind` 参数绕过去。
UPLOADABLE_KINDS = frozenset({"QUESTION_FIGURE"})


def _image_size(data: bytes) -> tuple[int | None, int | None]:
    """读图片像素尺寸（排版需要宽高算比例）。

    ★ 解析失败**不阻断上传**：魔数已由 `validate_upload` 校验过，
      能通过那一关的图基本都能被 Pillow 打开；打不开的多半是新格式
      （如 HEIC），此时图仍应能存下来供人看，只是 PDF 排版拿不到
      原始比例、按栏宽缩放。这里记 WARNING 而不是静默返回。
    """
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return int(im.width), int(im.height)
    except Exception as exc:  # noqa: BLE001
        logger.warning("图片尺寸解析失败（不影响上传）：%s", exc)
        return None, None


class AssetUploadView(APIView):
    """`POST /api/v1/media/assets/` —— 上传一张图，返回 `asset_id`。

    ★ 为什么需要它：`MediaService.upload_directly()` 早就写好了，
      但此前**没有任何 HTTP 入口**。于是「建题时给选项传图」在界面上
      根本无处可传，`question_image` 长期 0 行。
      ★ 能力有、调用方无 —— 这也是本轮 B2 之前「服务层静默丢弃」的上游。

    ★ 机构只从 JWT 的 `request.user.org_id` 取，**不读请求头/表单**：
      否则换个 `org_id` 就能往别人机构的库里塞对象。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request):
        org_id = getattr(request.user, "org_id", None)
        if not org_id:
            raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                          detail="当前账号未绑定机构，无法上传资源")

        upload = request.FILES.get("file")
        if upload is None:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="缺少文件（表单字段名 file）")

        kind = str(request.data.get("kind") or "QUESTION_FIGURE").strip().upper()
        if kind not in UPLOADABLE_KINDS:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"不支持经此入口上传 {kind}（可选 {sorted(UPLOADABLE_KINDS)}）",
            )

        data = upload.read()

        from apps.media.services import MediaService
        from apps.media.storage import validate_upload

        # ★ 先校验、再解析尺寸。
        #   顺序反过来会出现一条**误导性**的 WARNING：传个 .docx 上来，
        #   日志先报「图片尺寸解析失败」，真正的原因（扩展名不允许）
        #   反而埋在后面的 400 里 —— 排查时先看到的是假线索。
        #   校验本身很便宜（只看魔数前几字节），`upload_directly` 内部
        #   还会再校验一次，重复的代价可以忽略。
        validate_upload(
            kind=kind, filename=upload.name or "", mime=upload.content_type or "",
            data=data,
        )
        width, height = _image_size(data)

        asset = MediaService.upload_directly(
            org_id=int(org_id),
            kind=kind,
            filename=upload.name or "figure.png",
            data=data,
            mime=upload.content_type or "",
            created_by_id=getattr(request.user, "pk", None),
            width=width,
            height=height,
        )
        return created({
            "id": asset.id,
            "kind": asset.kind,
            "mime": asset.mime,
            "byte_size": asset.byte_size,
            "width": asset.width,
            "height": asset.height,
        })


class AssetContentView(APIView):
    """`GET /api/v1/media/assets/{id}/content/` 取资源**原始字节**。

    ★ 认证 + **本机构校验**：`Asset.objects.for_org()` 过滤，
      跨机构取图返回 404（不泄露「该 id 存在」）。

    ★ `Cache-Control: private, max-age=300`：
      图按 `asset_id` 缓存，前端离开页面时统一 `revokeObjectURL`。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int):
        org_id = getattr(request.user, "org_id", None)
        if not org_id:
            raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                          detail="当前账号未绑定机构，无法访问资源")

        from apps.media.models import Asset
        from apps.media.services import MediaService

        asset = Asset.objects.for_org(int(org_id)).filter(pk=pk).first()
        if asset is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资源不存在")
        try:
            data = MediaService.read_bytes(org_id=int(org_id), asset_id=pk)
        except ZfError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail=f"资源字节读取失败：{exc}",
            ) from exc

        resp = HttpResponse(
            data, content_type=asset.mime or "application/octet-stream")
        resp["Cache-Control"] = "private, max-age=300"
        resp["Content-Length"] = str(len(data))
        return resp


class PublicFigureContentView(APIView):
    """`GET /api/v1/media/public-figures/{id}/content/` 取**公共题配图**字节。

    ★★ 为什么单独开一个端点，而不是放宽上面那个的 `for_org()`：

      1. **授权口径要能单独关停**。这一个是「跨机构读取」，上面那个是
         「本机构读取」；写在同一个视图里，将来出问题只能整条关掉，
         连自己的图也看不了。
      2. **前端缓存键会串**。`figureImage.ts` 的缓存键是 `assetId`，
         而 `assetId` 只在**机构内**唯一：A 校自己的 12 号图，和平台
         公共题的 12 号图，是两个完全不同的文件。同一个端点、同一个
         数字键，先看哪个就缓存哪个 —— 表现是「图显示了，但不是这张」，
         比裂图难查十倍。两个端点 = 两个 URL = 天然分开的缓存键。

    ★ 判据全在 `MediaService.read_public_figure_bytes()` 里（五道闸门）。
      本视图**不做任何额外判断**，尤其是**不看调用者是哪个学校** ——
      放行理由与「谁在看」无关。

    ★ 404 而不是 403：不满足白名单时连「该 id 存在」都不能泄露。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int):
        from apps.media.services import MediaService

        asset, data = MediaService.read_public_figure_bytes(asset_id=pk)

        resp = HttpResponse(
            data, content_type=asset.mime or "application/octet-stream")
        # ★ 与上面一致：`private` 是因为响应只对已认证会话有意义，
        #   不是为了省缓存 —— 公共图在**同校多台电脑**上必然要各取一次。
        resp["Cache-Control"] = "private, max-age=300"
        resp["Content-Length"] = str(len(data))
        return resp
