"""导入流水线 · 视图层。

职责：参数校验、权限、调 `pipeline`、序列化输出。
★ 不做业务计算（切题、题型推断、重复判定都在 `pipeline.py` / `segmenter.py`）。
"""

from __future__ import annotations

import logging

from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.ingest import pipeline
from apps.ingest.models import (
    PURPOSE_BANK,
    PURPOSE_MANUAL,
    IngestBatch,
    IngestItem,
)
from apps.ingest.serializers import (
    IngestApplySerializer,
    IngestFigureMoveSerializer,
    IngestItemPatchSerializer,
    IngestUploadSerializer,
)

logger = logging.getLogger(__name__)

#: 单份上传上限（MB）。★ 单老师一次一份，20MB 够装 100 页带图 Word
MAX_UPLOAD_MB = 20


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                      detail="当前账号未绑定机构")
    return int(org_id)


class IngestBatchListCreateView(APIView):
    """`GET /api/v1/ingest/batches/` 列表 · `POST` 上传并切题。

    `POST` 是 `multipart/form-data`，字段名 `file`。
    ★ 同步处理：单老师一次一份（几十题），排队反而让老师看不到进度。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        # ★★ 默认只列**题库导入**批次。框选录入（MANUAL）的批次也在这张表里，
        #   但它没有 `IngestItem`、「待确认题」永远是 0 —— 混进这个列表
        #   只会让老师以为有一批活没干。要看就显式 `?purpose=MANUAL`。
        purpose = request.query_params.get("purpose") or "BANK"
        qs = (IngestBatch.objects.for_org(org_id)
              .filter(purpose=purpose)
              .order_by("-created_at")[:50])
        return ok({"items": [{
            "id": b.id,
            "purpose": b.purpose,
            "source_type": b.source_type,
            "status": b.status,
            "detected_count": b.detected_count,
            "confirmed_count": b.confirmed_count,
            "created_at": b.created_at,
            "warnings": b.warnings or [],
        } for b in qs]})

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = IngestUploadSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        f = s.validated_data["file"]

        if f.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise ValidationFailed(
                detail=f"文件过大（{f.size // 1024 // 1024}MB），"
                       f"上限 {MAX_UPLOAD_MB}MB")

        data = f.read()
        if not data:
            raise ValidationFailed(detail="文件是空的")

        purpose = s.validated_data.get("purpose") or PURPOSE_BANK
        res = pipeline.start_batch(
            org_id=org_id, user=request.user,
            filename=f.name or "upload.docx", data=data,
            ai_scope=list(s.validated_data.get("ai_scope") or []),
            purpose=purpose,
        )
        if purpose == PURPOSE_MANUAL:
            # ★ 框选录入没有「切出几道题」这回事，别把 0 说成结果
            return ok(res, message=f"已准备好 {res.get('pages') or 1} 页，可以开始框选")
        return ok(res, message=(
            f"已切出 {res['detected']} 道题，请逐题确认后入库"))


class IngestBatchDetailView(APIView):
    """`GET /api/v1/ingest/batches/{id}/` 批次 + 逐题校对数据。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        items = [pipeline.serialize_item(it)
                 for it in batch.items.order_by("seq")]
        counts: dict[str, int] = {}
        for it in items:
            counts[it["status"]] = counts.get(it["status"], 0) + 1
        return ok({
            "id": batch.id,
            "source_type": batch.source_type,
            "status": batch.status,
            "detected_count": batch.detected_count,
            "confirmed_count": batch.confirmed_count,
            "warnings": batch.warnings or [],
            "parse_log": batch.parse_log or {},
            "counts": counts,
            "items": items,
        })


class IngestItemDetailView(APIView):
    """`PATCH /api/v1/ingest/items/{id}/` 校对单题（改字段 / 确认 / 丢弃）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def patch(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = IngestItemPatchSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = pipeline.update_item(
            org_id=org_id, user=request.user, item_id=pk,
            patch=dict(s.validated_data),
        )
        return ok(res, message="已保存")


class IngestItemFigureView(APIView):
    """`GET /api/v1/ingest/items/{id}/figures/{index}/` 取校对页配图的字节流。

    ★ 为什么不让 `<img src>` 直连：本项目的鉴权是 **JWT 存在 localStorage**，
      浏览器发 `<img>` 请求不会带 `Authorization` 头。前端用 `fetch` 带
      token 取回 blob 再显示 —— 这个端点就是给那条路径用的。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, index: int):
        from django.http import HttpResponse

        from apps.media.services import MediaService

        org_id = _org_id(request)
        item = IngestItem.objects.for_org(org_id).filter(pk=pk).first()
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
        figs = (item.raw_segment or {}).get("figures") or []
        if index < 0 or index >= len(figs):
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")
        asset_id = figs[index].get("asset_id")
        if not asset_id:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图未保存")
        data = MediaService.read_bytes(org_id=org_id, asset_id=int(asset_id))
        asset = MediaService._must_get(org_id, int(asset_id))  # noqa: SLF001
        return HttpResponse(data, content_type=asset.mime or "image/png")


class IngestItemFigureMoveView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/{index}/move/` 人工调整配图归属。

    ★ 需求：切题后必须支持手动调整图片归属（拖拽或指定题目），
      错误匹配的图片可被人工纠正。前端两种入口都走这个端点。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, index: int):
        org_id = _org_id(request)
        s = IngestFigureMoveSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = pipeline.move_figure(
            org_id=org_id, user=request.user, item_id=pk, index=index,
            target_item_id=v.get("target_item_id"),
            target_seq=v.get("target_seq"),
            attach_point=v.get("attach_point") or "",
        )
        return ok(res, message="配图归属已调整")


class IngestBatchCanFinalizeView(APIView):
    """`GET /api/v1/ingest/batches/{id}/can-finalize/` 这套批次能不能标完成。

    ★ 单独一个查询端点而不塞进批次详情：详情是**列表/跳转**用的，
      会被频繁调用；门禁要扫该批次所有题与所有配图，塞进去等于
      每次打开批次都扫一遍。而「能不能完成」只在老师要收尾时看一次。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        return ok(pipeline.can_finalize_ingest_batch(
            org_id=org_id, batch_id=pk))


class IngestBatchFinalizeView(APIView):
    """`POST /api/v1/ingest/batches/{id}/finalize/` 把批次标成已完成。

    ★ 门禁不过一律 409 并带 `blocking` 清单，**不做静默完成**。
      配图未确认的题入库后会被 `usable_for_paper()` 排除，
      批次标完成后老师不会回来处理，那些题就永久不可组卷了。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        res = pipeline.finalize_ingest_batch(
            org_id=org_id, batch_id=pk, user=request.user)
        return ok(res, message="批次已完成")


class IngestBatchApplyView(APIView):
    """`POST /api/v1/ingest/batches/{id}/apply/` 把已确认的题写进题库。

    请求体：`{"explain_missing": true}`

    ★ 不需要 `task_id`：任务由每道题选的知识点反推。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = IngestApplySerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = pipeline.apply_batch(
            org_id=org_id, user=request.user, batch_id=pk,
            explain_missing=bool(v.get("explain_missing", True)),
        )
        msg = (f"入库 {res['created']} 道"
               f"（跳过 {res['skipped']} 道，失败 {res['failed']} 道）")
        return ok(res, message=msg)


# ══════════════════════════════════════════════════════════════
#  框选切题（P0-2）：页清单 / 页详情 / 页图字节流
# ══════════════════════════════════════════════════════════════
#
# ★ 为什么页图也要走"字节流端点"而不是给个 URL 让 `<img>` 直连：
#   本项目 JWT 存在 localStorage，`<img src>` 不会带 `Authorization`。
#   和 `IngestItemFigureView` 同一个理由，处置也要一致（fetch → blob）。


class IngestBatchPagesView(APIView):
    """`GET /api/v1/ingest/batches/{id}/pages/` 页清单（不含行表）。

    返回 `{pages: [...], rebuildable: bool}`。

    ★ `rebuildable=false` + 空 pages 不是"出错"，是**老批次**：
      P0-1 之前导入的批次没有页表（当时行坐标根本不落库）。
      这种情况要明确告诉前端"重新导入才能框选"，
      而不是让画布空白 —— 空白会被理解成"页面加载失败"。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.ingest.models import IngestPage

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        rows = list(
            IngestPage.objects.filter(batch=batch).order_by("page_no")
        )
        return ok({
            "batch_id": batch.id,
            "pages": [{
                "page_no": p.page_no,
                "width": p.width,
                "height": p.height,
                "dpi": p.dpi,
                "line_count": len(p.lines or []),
                "has_image": bool(p.asset_id),
            } for p in rows],
            "rebuildable": bool(batch.file_keys),
        })


class IngestBatchPageView(APIView):
    """`GET /api/v1/ingest/batches/{id}/pages/{no}/` 一页的行表 + 已有题目。

    行表是**吸附**的依据：老师拖一个框，后端把框吸附到最近的行 bbox，
    否则手抖 2px 就把下一行字带进来。

    ★ 同时返回这一页上**已经录好的题**（`seq` + 来源框），
      前端据此把已有的框画出来 —— 不然老师不知道哪几题已经录过，
      会重复框第二遍（而 `seq` 是唯一的，第二遍会撞 409）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, no: int) -> Response:
        from apps.ingest.models import IngestPage

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        page = IngestPage.objects.filter(batch=batch, page_no=no).first()
        if page is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {no} 页不存在（老批次需重新导入）")

        items = []
        for it in IngestItem.objects.filter(batch=batch).order_by("seq"):
            ref = it.source_ref or {}
            if int(ref.get("page") or 0) != int(no):
                continue
            items.append({
                "id": it.id,
                "seq": it.seq,
                "status": it.status,
                "bbox": ref.get("bbox"),
                "stem_preview": (it.raw_segment or {}).get("stem_text", "")[:40],
            })

        return ok({
            "page_no": page.page_no,
            "width": page.width,
            "height": page.height,
            "dpi": page.dpi,
            "has_image": bool(page.asset_id),
            "lines": page.lines or [],
            "items": items,
        })


class IngestBatchPageImageView(APIView):
    """`GET /api/v1/ingest/batches/{id}/pages/{no}/image/` 页图字节流。

    ★ 首次访问时**按需渲染**（`pages.ensure_page_asset`）：导入时不预渲染，
      因为多数批次老师一眼看完、根本不会打开框选，预渲染等于白占存储。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, no: int):
        from django.http import HttpResponse

        from apps.ingest.pages import ensure_page_asset
        from apps.media.services import MediaService

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        try:
            asset, _w, _h = ensure_page_asset(batch, no)
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=str(exc),
                          extra={"code": "INGEST.PAGE_NOT_RENDERABLE"}) from exc
        data = MediaService.read_bytes(org_id=org_id, asset_id=asset.id)
        return HttpResponse(data, content_type=asset.mime or "image/png")


class IngestBatchRecognizeView(APIView):
    """`POST /api/v1/ingest/batches/{id}/recognize/` 识别一个框（P0-3）。

    请求体：`{page, rect:[x0,y0,x1,y1], field, qtype}`，rect 是**图 px**。

    ★ 返回**原样值 + 告警**，不写库：老师看到结果后自己决定采用/修改，
      改完再走既有的校对接口（`/ingest/items/{id}/` 的部分更新）或 `/apply/`。
      识别即写库会让「框错一次」直接变成「库里错一条」，而框错很常见。
      ★ 本视图**只有 POST**：不提供局部更新，识别结果是一次性的读。
        （`verify_api_contracts.py` 会把文档里出现的大写方法名当成承诺，
        所以这里只描述、不写方法名 —— 写一个不打算实现的方法名，
        比不写更糟：读者会当真。）

    ★ `field=ITEM` 一次给全（题干/选项/答案/解析/分值），
      逐项框选只给那一格。两条路走**同一个** `manual.recognize()`。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import manual
        from apps.ingest.models import IngestPage
        from apps.ingest.serializers import IngestRecognizeSerializer

        org_id = _org_id(request)
        s = IngestRecognizeSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        page = IngestPage.objects.filter(
            batch=batch, page_no=v["page"]).first()
        if page is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {v['page']} 页不存在（老批次需重新导入）")

        res = manual.recognize(
            lines=page.lines or [],
            rect=v["rect"],
            field=v["field"],
            page_width=float(page.width or 0),
        )
        res["page_no"] = page.page_no
        res["qtype"] = v.get("qtype") or ""
        return ok(res)


class IngestBatchFigureCropView(APIView):
    """`POST /api/v1/ingest/batches/{id}/figures/` 按框裁配图（P0-4）。

    请求体：`{page, rect:[x0,y0,x1,y1]}`，rect 是**页图 px**（200dpi）。
    返回 `{asset_id, width, height, byte_size, dpi}`。

    ★ 裁出来直接是 `QUESTION_FIGURE` 资源，**不需要前端再上传一次**：
      前端上传等于把"裁得对不对"这件事交给浏览器，而裁图是几何运算，
      后端有源文件、有坐标，做这件事没有歧义。

    ★ 不要求 `CONFIRMED`：真题图是从原卷整体带过来的，不参与出题，
      逐图确认只会把"录一套卷"变成"确认 25 张图"。但前端要给缩略图，
      让老师确认"裁对了"。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest.models import IngestPage
        from apps.ingest.pages import crop_figure
        from apps.ingest.serializers import IngestRecognizeSerializer

        org_id = _org_id(request)
        s = IngestRecognizeSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        if not IngestPage.objects.filter(
                batch=batch, page_no=v["page"]).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {v['page']} 页不存在")

        try:
            asset, width, height = crop_figure(
                batch, v["page"], v["rect"])
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail=str(exc),
                          extra={"code": "INGEST.CROP_FAILED"}) from exc
        return ok({
            "asset_id": asset.id,
            "width": width,
            "height": height,
            "byte_size": asset.byte_size,
            "dpi": asset.dpi,
        })
