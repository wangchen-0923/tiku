"""页图与行表：框选切题的取景底座（P0-1 / P0-2）。

这个模块只做三件事，全部是**坐标与页面**的活，不碰业务：

  1. `pts_to_px()` —— PDF 点 → 图 px。**唯一**的换算入口。
  2. `lines_per_page()` —— 把「全卷行 + 逐行页码 + 逐行 bbox」摊成按页的行表。
  3. `ensure_page_asset()` —— 页图按需渲染并落 `media.Asset`（`INGEST_PAGE`）。

★ 为什么不把这些散在 `pipeline.start_batch()` 里：
  换算用错一次（少乘 200/72）就会**整体偏移且不报错**，
  这种错只能靠"只有一个入口"来防，靠人记住是防不住的。
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from apps.ingest.extract import OCR_DPI

logger = logging.getLogger(__name__)

#: 页图 kind。★ 加 kind 必须同时进 `media.services.RETAIN_DAYS`，
#: 否则 `retain_until_for()` 返回 None → 被当成**永久资产**（V-67 同族）。
PAGE_KIND = "INGEST_PAGE"


def px_per_pt(dpi: int = OCR_DPI) -> float:
    """1 PDF 点 = 多少图 px。72 点是 1 英寸，`dpi` 是每英寸像素。"""
    return float(dpi) / 72.0


def pts_to_px(value: float, dpi: int = OCR_DPI) -> float:
    """PDF 点 → 图 px（保留 2 位，取整会在小字号行上丢吸附精度）。"""
    return round(float(value) * px_per_pt(dpi), 2)


def rect_pts_to_px(bbox: Iterable[float], dpi: int = OCR_DPI) -> list[float]:
    """整条 bbox（x0,y0,x1,y1）从点换 px。"""
    return [pts_to_px(v, dpi) for v in bbox]


def lines_per_page(
    *,
    lines: list[str],
    page_of: list[int],
    bboxes_px: list[list[float]] | None,
    bboxes_pts: list[list[float]] | None,
    dpi: int = OCR_DPI,
) -> dict[int, list[dict[str, Any]]]:
    """按页摊开行表，**统一成图 px**。

    入参二选一：
      · `bboxes_px`  —— OCR 路径（图片 / 扫描件）已是 200dpi 图 px，直接用；
      · `bboxes_pts` —— 文本层 PDF 的 `line_bboxes` 是 **PDF 点**，要换算。

    ★ 两个都给时**只用 px**：OCR 的 px 是那次渲染的真实像素，
      把点再换一遍只会在 DPI 不同的批次上错位。
    """
    out: dict[int, list[dict[str, Any]]] = {}
    has_px = bool(bboxes_px) and len(bboxes_px) == len(lines)
    has_pts = bool(bboxes_pts) and len(bboxes_pts) == len(lines)
    if not (has_px or has_pts):
        return out

    for i, text in enumerate(lines):
        page = int(page_of[i]) if i < len(page_of) else 1
        if has_px:
            bbox = [round(float(v), 2) for v in bboxes_px[i]]
        else:
            bbox = rect_pts_to_px(bboxes_pts[i], dpi)
        out.setdefault(page, []).append(
            {"text": text, "bbox": bbox, "y": bbox[1]}
        )
    return out


def ensure_page_asset(batch, page_no: int, *, dpi: int = OCR_DPI):
    """按需渲染第 `page_no` 页的页图，返回 `(asset, width, height)`。

    ★ 只在**第一次**被要时渲染并落库；之后直接复用 `IngestPage.asset`。
      不预渲染的原因：导入时预渲染 20 页 = 20 张 PNG 落存储，
      而多数批次老师一眼就看完、根本不会打开框选。

    ★ 源文件取自 `IngestBatch.file_keys`（P0-1 起才有值）。
      没有源文件 → 抛 `ValueError`，由调用方转成明确的 4xx，
      不静默返回空图（空图会让前端画布空白，看着像"页面加载失败"）。
    """
    import pymupdf

    from apps.ingest.models import IngestPage
    from apps.media.services import MediaService
    from apps.media.storage import get_backend

    page = IngestPage.objects.filter(batch=batch, page_no=page_no).first()
    if page is None:
        raise ValueError(f"批次 {batch.id} 没有第 {page_no} 页")

    if page.asset_id and page.width and page.height:
        return page.asset, page.width, page.height

    keys = list(batch.file_keys or [])
    if not keys:
        raise ValueError(
            "这个批次没有留档源文件，无法渲染页图（导入时源文件留档失败）"
        )

    from apps.media.models import Asset

    src = Asset.objects.filter(pk=int(keys[0])).first()
    if src is None:
        raise ValueError("源文件资源已被清理，无法渲染页图")
    data = get_backend().get(src.oss_key)

    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        if not (1 <= page_no <= doc.page_count):
            raise ValueError(f"源文件只有 {doc.page_count} 页")
        pix = doc[page_no - 1].get_pixmap(dpi=dpi)
        png = pix.tobytes("png")
        width, height = int(pix.width), int(pix.height)
    finally:
        doc.close()

    asset = MediaService.upload_directly(
        org_id=batch.org_id,
        kind=PAGE_KIND,
        filename=f"batch{batch.id}-p{page_no}.png",
        data=png,
        mime="image/png",
        width=width,
        height=height,
        dpi=dpi,
    )
    page.asset = asset
    page.width = width
    page.height = height
    page.dpi = dpi
    page.save(update_fields=["asset", "width", "height", "dpi"])
    logger.info("渲染页图 批次%s 第%s页 %sx%s", batch.id, page_no, width, height)
    return asset, width, height


#: 配图裁剪 DPI。★ 比页图高：200dpi 下细实线与虚线糊成一片，
#: 而「虚线画成实线」正是机械制图题的核心考点，裁糊了这张图就是废的。
FIGURE_CROP_DPI = 300


def px_to_pts(value: float, dpi: int = OCR_DPI) -> float:
    """图 px → PDF 点。**`pts_to_px` 的逆运算**，裁剪回写坐标时必须用它。

    ★ 把 200dpi 的框直接当"点"传给 `get_pixmap(clip=...)`，
      裁出来的区域会缩到原来的 36%（72/200），而且不报错 ——
      老师看到的是"裁到了一块别的地方"。
    """
    return float(value) / px_per_pt(dpi)


def crop_figure(batch, page_no: int, rect, *, dpi: int = FIGURE_CROP_DPI):
    """按框裁剪配图，落 `QUESTION_FIGURE`，返回 `(asset, width, height)`。

    ★ 裁的是**源文件**（`file_keys` 里的原卷 PDF）而不是 200dpi 页图：
      页图本身已经是对原卷的一次降采样，再放大回去只会更糊。
      这也是 P0-1 必须先把源文件留档的原因。

    ★★ 「按内嵌图对象的 bbox 精裁」这次**不做**，理由：
      · 扫描件整页就是一张位图，对象精裁给不出更高分辨率；
      · 文本层 PDF 的内嵌图本来就 ≥300dpi，按框渲染 300dpi 几乎无损；
      · 而做它要把 `_pdf_images` 的**点** bbox 与框做匹配，多一处换算就多一个静默错点。
      真需要时再补，那时应当连同「矢量图矢量化」一起做（那是另一期）。

    图归属**以框为准**，不跑 `bind_figures()` 的空间推断 —— 老师已经用框
    说明了"这张图属于这道题"，再让算法按坐标猜，两套判据必然打架。
    """
    import pymupdf

    from apps.media.models import Asset
    from apps.media.services import MediaService
    from apps.media.storage import get_backend

    keys = list(batch.file_keys or [])
    if not keys:
        raise ValueError("这个批次没有留档源文件，无法裁剪配图")
    src = Asset.objects.filter(pk=int(keys[0])).first()
    if src is None:
        raise ValueError("源文件资源已被清理，无法裁剪配图")
    data = get_backend().get(src.oss_key)

    x0, y0, x1, y1 = [float(v) for v in rect]
    if x1 <= x0 or y1 <= y0:
        raise ValueError("裁剪框的右下角必须大于左上角")

    clip = pymupdf.Rect(
        px_to_pts(x0, OCR_DPI), px_to_pts(y0, OCR_DPI),
        px_to_pts(x1, OCR_DPI), px_to_pts(y1, OCR_DPI),
    )
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        if not (1 <= page_no <= doc.page_count):
            raise ValueError(f"源文件只有 {doc.page_count} 页")
        page = doc[page_no - 1]
        pix = page.get_pixmap(clip=clip, dpi=dpi)
        png = pix.tobytes("png")
        width, height = int(pix.width), int(pix.height)
    finally:
        doc.close()

    asset = MediaService.upload_directly(
        org_id=batch.org_id,
        kind="QUESTION_FIGURE",
        filename=f"batch{batch.id}-p{page_no}-crop.png",
        data=png,
        mime="image/png",
        width=width,
        height=height,
        dpi=dpi,
    )
    logger.info("裁剪配图 批次%s 第%s页 %sx%s", batch.id, page_no, width, height)
    return asset, width, height
