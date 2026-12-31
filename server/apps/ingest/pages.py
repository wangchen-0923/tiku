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
import re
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


def _png_on_white(png: bytes) -> bytes:
    """把 PNG 合成到**白底**并去掉 alpha 通道，返回新的 PNG 字节。

    ★★ 为什么必须有这一步（2026-11-02 · P0）：
      反馈「打开裁剪，初始图背景是黑色」。逐条排掉了 CSS、越界、页面背景，
      真因在字节流：原卷的内嵌图是 PDF 的 **1-bit stencil mask**
      （`ImageMask`，`colorspace=''`、`smask=0`），`doc.extract_image()`
      抽原始字节得到的是 `mode=L` 且 **0 = 黑** 的图 —— 线条被画成白色、
      背景铺成黑色。批次 2688 全部 46 张配图都是这个形态
      （`asset 5807: mode=L 1134x808 corner=(0,0,0)`）。

      ★ 这种情况**没有 alpha 可合成**，光「合成白底」救不回来；
        真正的修法是「不吃原始字节，按 bbox 渲染页面」
        （见 `render_clip_png`）。本函数处理另一类：
        带 SMask/alpha 的图（PNG 截图、Office 导出的图），
        合成到白底后才能与页图背景一致。

    ★ 幂等：已是 RGB 的 PNG 原样返回（只重编码一次），
      方便三处调用点无条件走它，不必各自判断 mode。
    """
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(png))
    has_alpha = im.mode in ("RGBA", "LA", "PA") or (
        im.mode == "P" and "transparency" in im.info)
    if has_alpha:
        rgba = im.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.split()[-1])
        im = base
    elif im.mode != "RGB":
        im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def render_clip_png(page, clip=None, *, dpi: int = OCR_DPI):
    """渲染整页或页面上的**一块**，返回 `(png, width, height)`，白底 RGB。

    ★★ 这是全项目**唯一**的「页面 → PNG」入口（2026-11-02 · P0）：
      页图（`ensure_page_asset`）、手工裁剪（`crop_figure`）、
      导入配图（`extract._pdf_images`）三处共用它。三处各写一遍的代价
      已经在 2688 上出现过：页图白底、裁剪白底、导入配图黑底。

    ★ `clip` 先与 `page.rect` **求交**再渲染：越界部分不产生黑边
      （实测 PyMuPDF 自己也会求交，但依赖库行为等于把「不黑」交给运气）。
    ★ `alpha=False` → 渲染时直接铺白底；再过一遍 `_png_on_white` 是兜底，
      保证输出**永远不含 alpha 通道**（前端 `<img>` 在深色容器里叠 alpha
      会透出容器底色，看起来像「又黑了」）。
    """
    import pymupdf

    rect = None
    if clip is not None:
        rect = pymupdf.Rect(clip) & page.rect
        if rect.is_empty or rect.width < 0.5 or rect.height < 0.5:
            raise ValueError("裁剪框与页面没有交集")
    pix = page.get_pixmap(clip=rect, dpi=dpi, alpha=False)
    return _png_on_white(pix.tobytes("png")), int(pix.width), int(pix.height)


def paper_pdf_bytes(batch, *, purpose: str = "渲染页图") -> bytes:
    """取「**页图坐标所依据的那一份** PDF」的字节 —— 全项目唯一口径。

    ★★ 三个取页面的地方（页图 `ensure_page_asset`、视觉框内图
      `clip_png_for_vision`、配图裁剪 `crop_figure`）**必须取同一份**。
      原因：`bbox_px` / 框选坐标都是**按页图**量出来的 px，而 px→pt 换算是
      按 `OCR_DPI=200` 硬算的。一旦裁剪用的 PDF 与页图不是同一份、且页
      尺寸不同，`render_clip_png` 里的 `clip & page.rect` 就会**静默求交**
      把越界部分切掉：实测批次 11262 的页图是 A4（1654×2339，即 595×842pt），
      而裁剪取到的那份是 400×600pt，同一块 322px 宽的框裁出来只有 **61px**，
      不报任何错（V-162，2026-11-16）。

    ★ 选法照抄 `ensure_page_asset`：先 Word 的**渲染件**（`PAPER_PDF`），
      再退回源文件（`PAPER`）。存量 Word 批次没有渲染件，拿原 `.docx` 直接
      `pymupdf.open(filetype="pdf")` 也能出页，但**内嵌图片会全部丢失**，
      所以退回源文件时要先 `ensure_pdf` 转一次。
    """
    from apps.ingest import filekeys
    from apps.media.models import Asset
    from apps.media.storage import get_backend

    render_ids = filekeys.render_asset_ids(batch.file_keys)
    keys = render_ids or filekeys.paper_asset_ids(batch.file_keys)
    if not keys:
        raise ValueError(
            f"这个批次没有留档源文件，无法{purpose}（导入时源文件留档失败）"
        )
    src = Asset.objects.filter(pk=int(keys[0])).first()
    if src is None:
        raise ValueError(f"源文件资源已被清理，无法{purpose}")
    data = get_backend().get(src.oss_key)
    if not render_ids:
        # 源文件可能是 Word：转成 PDF 再用（`ensure_pdf` 对 PDF 是幂等的）
        from apps.ingest.docx_convert import DocxConvertError, ensure_pdf

        try:
            data = ensure_pdf(
                data, f"batch{batch.id}{src.oss_key.rsplit('.', 1)[-1]}")
        except DocxConvertError as exc:
            raise ValueError(
                f"这个批次的源文件需要先转成 PDF 才能{purpose}：{exc.detail}"
            ) from exc
    return data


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

    page = IngestPage.objects.filter(batch=batch, page_no=page_no).first()
    if page is None:
        raise ValueError(f"批次 {batch.id} 没有第 {page_no} 页")

    if page.asset_id and page.width and page.height:
        return page.asset, page.width, page.height

    # ★★ 取哪一份 PDF 由 `paper_pdf_bytes()` 一个函数说了算：
    #   页图、视觉框内图、配图裁剪三处**必须同一份**，否则 px 坐标对不上
    #   （V-162：同一块 322px 宽的框裁出 61px，还不报错）。
    data = paper_pdf_bytes(batch, purpose="渲染页图")

    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        if not (1 <= page_no <= doc.page_count):
            raise ValueError(f"源文件只有 {doc.page_count} 页")
        # ★ 唯一渲染入口：白底、无 alpha，页图与裁剪图口径一致
        png, width, height = render_clip_png(doc[page_no - 1], None, dpi=dpi)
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

#: 发给多模态模型的框内图**长边上限**（px）。
#:
#: ★ 为什么不能直接发 200dpi 原图：一块半页的 200dpi 区域约 1650×1200，
#:   PNG 一到两兆，base64 之后 3 MB 上下 —— 多数厂商会按最大分辨率二次
#:   压缩（等于白传），有的直接 413。压到 1600 长边仍然看得清上下偏差与
#:   公差代号，这是「够用且稳定」的那一档。
VISION_MAX_SIDE = 1600


def _crop_page_rect_png(
    batch,
    page_no: int,
    rect,
    *,
    dpi: int = FIGURE_CROP_DPI,
    purpose: str = "裁剪配图",
) -> tuple[bytes, int, int]:
    """按页图 px 坐标裁剪区域 PNG（单一事实源：同时服务 crop_figure 与 clip_png_for_vision）。

    当批次经过横版拆页（IngestPage 总页数 != 源 PDF 页数）或 IngestPage 像素尺寸
    与源 PDF OCR_DPI 渲染尺寸不一致时，直接从对应的 IngestPage.asset 按 1:1 像素坐标
    裁剪，杜绝框选第 N 页却裁到原始未拆页 PDF 另一页的错位问题。
    """
    import io

    import pymupdf
    from PIL import Image

    from apps.ingest.models import IngestPage
    from apps.media.services import MediaService

    x0, y0, x1, y1 = [float(v) for v in rect]
    if x1 <= x0 or y1 <= y0:
        raise ValueError("裁剪框的右下角必须大于左上角")

    ingest_page = IngestPage.objects.filter(batch=batch, page_no=page_no).first()
    page_total = IngestPage.objects.filter(batch=batch).count()

    data: bytes | None = None
    try:
        data = paper_pdf_bytes(batch, purpose=purpose)
    except Exception:
        data = None

    need_page_asset = False
    if ingest_page and ingest_page.asset_id:
        if data is None:
            need_page_asset = True
        else:
            doc_probe = pymupdf.open(stream=data, filetype="pdf")
            try:
                if page_total != doc_probe.page_count or not (1 <= page_no <= doc_probe.page_count):
                    need_page_asset = True
                elif ingest_page.width and ingest_page.height:
                    pr = doc_probe[page_no - 1].rect
                    exp_w = pr.width * px_per_pt(OCR_DPI)
                    exp_h = pr.height * px_per_pt(OCR_DPI)
                    if abs(float(ingest_page.width) - exp_w) > 12 or abs(float(ingest_page.height) - exp_h) > 12:
                        need_page_asset = True
            finally:
                doc_probe.close()

    if need_page_asset and ingest_page and ingest_page.asset_id:
        page_bytes = MediaService.read_bytes(org_id=batch.org_id, asset_id=ingest_page.asset_id)
        im = Image.open(io.BytesIO(page_bytes)).convert("RGB")
        cx0 = max(0, min(im.width - 2, int(round(x0))))
        cy0 = max(0, min(im.height - 2, int(round(y0))))
        cx1 = max(cx0 + 2, min(im.width, int(round(x1))))
        cy1 = max(cy0 + 2, min(im.height, int(round(y1))))
        crop = im.crop((cx0, cy0, cx1, cy1))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        return buf.getvalue(), crop.width, crop.height

    if data is None:
        raise ValueError("缺少源文件且无对应页图，无法裁剪")

    clip = pymupdf.Rect(
        px_to_pts(x0, OCR_DPI), px_to_pts(y0, OCR_DPI),
        px_to_pts(x1, OCR_DPI), px_to_pts(y1, OCR_DPI),
    )
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        if not (1 <= page_no <= doc.page_count):
            raise ValueError(f"源文件只有 {doc.page_count} 页")
        return render_clip_png(doc[page_no - 1], clip, dpi=dpi)
    finally:
        doc.close()


def clip_png_for_vision(batch, page_no: int, rect, *, dpi: int = OCR_DPI) -> bytes:
    """按框渲染一块 PNG，**不落库**，专供多模态模型使用。"""
    import io

    png, width, height = _crop_page_rect_png(
        batch, page_no, rect, dpi=dpi, purpose="取框内图像",
    )

    longest = max(width, height)
    if longest <= VISION_MAX_SIDE:
        return png
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 - 没装 PIL 时宁可发原图，也不静默返回空
        logger.warning("没装 PIL，框内图未压缩（%sx%s）", width, height)
        return png
    img = Image.open(io.BytesIO(png))
    if img.mode != "RGB":
        img = img.convert("RGB")
    img.thumbnail((VISION_MAX_SIDE, VISION_MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()



def px_to_pts(value: float, dpi: int = OCR_DPI) -> float:
    """图 px → PDF 点。**`pts_to_px` 的逆运算**，裁剪回写坐标时必须用它。

    ★ 把 200dpi 的框直接当"点"传给 `get_pixmap(clip=...)`，
      裁出来的区域会缩到原来的 36%（72/200），而且不报错 ——
      老师看到的是"裁到了一块别的地方"。
    """
    return float(value) / px_per_pt(dpi)


def crop_figure(batch, page_no: int, rect, *, dpi: int = FIGURE_CROP_DPI):
    """按框裁剪配图，落 `QUESTION_FIGURE`，返回 `(asset, width, height)`。"""
    from apps.media.services import MediaService

    png, width, height = _crop_page_rect_png(
        batch, page_no, rect, dpi=dpi, purpose="裁剪配图",
    )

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


# ══════════════════════════════════════════════════════════════
#  拼图自动拆分（C4）
# ══════════════════════════════════════════════════════════════

#: 判成「空白带」的列/行：该列（行）上**所有**像素都亮于此值。
#: ★ 257 级灰度里 240 已经覆盖扫描件的纸底噪点；取 250 会把淡淡的
#:   扫描阴影当成内容，于是永远切不开。
MONTAGE_WHITE = 240

#: 空白带的最小宽度（占区域宽/高的比例）。
#: ★★ 0.03 → 0.02（2026-11-02 实测纠正）：
#:   原注释的理由是「3% 比最窄的真实间隙还窄，宁可多切一刀也不漏切」，
#:   但实测方向是**反的**。批次 2451 第 2 页那张四图并排的量具图
#:   （区域 1153×291 px）：
#:     · gap=0.03（34 px）→ 只切出 3 列（左二图被当成一块）
#:     · gap=0.02（23 px）→ 切出 4 列，正好四个选项图
#:   四图并排时图与图之间的真实间隙约 20–25 px，而 3% 要 34 px ——
#:   间隙「不够宽」就切不开，于是「切不出 4 块」被误报成「这不是拼图」。
#: ★ 为什么不再往下（0.01 = 11 px）：图内部的留白（尺寸线旁、
#:   剖面线间隙）常在 10–15 px，再小会把一张图劈成两半。
MONTAGE_GAP_RATIO = 0.02

#: 每个图块的面积下限（占区域比例）。低于它的碎块是文字/噪点，不是图。
MONTAGE_MIN_BLOCK_RATIO = 0.01

#: 「四格拼图」里最大块与最小块的**面积比**上限。
#:
#: ★★ 为什么需要这条（2026-11-02 实测，批次 2688）：
#:   `montage_block_count` 最早要求「图内有底部字母行」才算拼图，
#:   但字母的排版有三种，只有第一种能靠像素看见：
#:     · 字母印在**图内**底部（第 5/6/7/9/10 题）→ `_ribbon_columns` 认得出；
#:     · 字母印在图**外**、只被裁掉一半（第 3/8 题的 A./B./C./D. 贴裁剪框
#:       下沿）→ 图内根本没有完整的字母行；
#:     · 字母印在图**上方**（第 30 题的 A/B/C/D 在拼图之上 35pt）
#:       且是 2×2，底部只有 C/D 两个簇、跨度 42% 页宽 → 也被跨度判据否掉。
#:   于是第 30 题那张 2×2 拼图被判「不可切」，退回宽高比老判据，
#:   最终只挂到 OPTION_C —— 正是用户说的「AC 一起挂 C、BD 一起挂 D」。
#:
#:   ★ 改用几何判据：**四块尺寸相当**（面积比 ≤ 1.6）才是「一格一个选项」。
#:     实测分得很开：
#:       真拼图 1.00 / 1.00 / 1.00 / 1.05 / 1.06 / 1.11 / 1.20 / 1.29（第 30/8/7/9/10 题…）
#:       题干图 16.80（第 16 题的 (a)(b)(c)(d) 四幅示意图尺寸差一个数量级）
#:     所以阈值取在两簇中间，不靠调数值蒙。
MONTAGE_UNIFORM_RATIO = 1.6

#: 没有图内字母行时，**至少**几块才认作拼图。
#:
#: ★ 2–3 块在机械制图卷里几乎全是「三视图 / 主视图+俯视图」这种**题干图**
#:   （实测第 1 题 3 块、第 21 题 2 块、第 27 题 3 块），
#:   而选项拼图是四个选项 → 四块。所以这条下限就是「选项数 ≥ 4」的代理。
MONTAGE_MIN_BLOCKS_NO_LETTER = 4


def _ink_mask(region):
    """区域 → `bool` 矩阵（True = 有墨）。

    ★★ 为什么返回矩阵而不是两个投影（2026-11-02 修）：
      旧实现 `_ink_projection` 返回 `(col_ink, row_ink)` 两个**一维**
      聚合结果，而 `suggest_montage` 之后又写了
      `row_ink[cx0:cx1]` —— `row_ink` 的长度是**行数**（height），
      却按**列**下标去切。切出来的是「第 cx0..cx1 行」，与那片列毫无关系。
      表现是：列切得对，行边界全错，四块图各自的行范围都取自
      同一段无关的行，于是块高忽大忽小、面积校验把真图当碎块丢掉。
      （实测批次 2451 第 3 页：只切出 2 块，且高度是 133/48 px，
        而四个图实际都是 ~110 px 高。）
      ★ 铁律：一维投影只能用于**它自己那个轴**的判断；
        要「某列区间内的行分布」必须回到二维矩阵上切片。
    """
    import numpy as np

    arr = np.asarray(region.convert("L"))
    return arr < MONTAGE_WHITE


def _bands(has_ink, *, min_gap: int) -> list[tuple[int, int]]:
    """把「有内容/空白」的一维序列切成若干内容段，返回 `[(start, end), …]`。

    ★ 只把**宽度 ≥ `min_gap`** 的空白当成切分点：细缝是图内部的留白，
      一刀切下去会把一张图劈成两半。
    """
    spans: list[tuple[int, int]] = []
    start: int | None = None
    gap = 0
    for i, ink in enumerate(has_ink):
        if ink:
            if start is None:
                start = i
            gap = 0
        else:
            if start is not None:
                gap += 1
                if gap >= min_gap:
                    spans.append((start, i - gap + 1))
                    start = None
                    gap = 0
    if start is not None:
        spans.append((start, len(has_ink)))
    return spans


def _ribbon_columns(ink, min_area: float) -> list[list[float]]:
    """用底部的**字母行**把拼图按列切开（`split_blocks` 的回退判据）。

    判据三步，全部来自卷面事实：
      ① 最后一条行带是「横条」—— 高 < 15% 区域高、横跨 > 70% 宽；
      ② 这条横条里能分出 ≥2 个墨迹簇（每个字母一簇）；
      ③ 以相邻两簇的中点为列边界，把整幅图按列切开。
    ★ 字母簇**不要求被 OCR 认成文字**：这里只看墨迹，A/B/C/D 印在栅格里
      也照样分得开（2688 的字母全部没被 OCR 识别，但墨迹在）。
    """
    import numpy as np

    height, width = ink.shape
    row_bands = _bands(ink.sum(axis=1) > 0, min_gap=max(2, int(height * 0.02)))
    if len(row_bands) < 2:
        return []
    y0, y1 = row_bands[-1]
    if (y1 - y0) > height * 0.15:
        return []
    strip = ink[y0:y1]
    col_ink = strip.sum(axis=0) > 0
    if not col_ink.any():
        return []
    # ★ 判的是「这一行的**跨度**够不够宽」，不是「墨迹像素够不够多」：
    #   一行 A./B./C./D. 的墨迹只占全宽的 9%，但跨度是 79%。
    #   写成 `col_ink.sum() < width*0.7` 会把所有字母行都判掉（实测 Q5）。
    xs_strip = np.flatnonzero(col_ink)
    if (int(xs_strip[-1]) - int(xs_strip[0]) + 1) < width * 0.7:
        return []
    clusters = _bands(col_ink, min_gap=max(4, int(width * 0.01)))
    if len(clusters) < 2:
        return []
    bounds = [0]
    for (a0, a1), (b0, b1) in zip(clusters, clusters[1:]):
        bounds.append((a1 + b0) // 2)
    bounds.append(width)
    out: list[list[float]] = []
    for i in range(len(bounds) - 1):
        cx0, cx1 = bounds[i], bounds[i + 1]
        sub = ink[:, cx0:cx1]
        rows_ink = sub.sum(axis=1) > 0
        cols_ink = sub.sum(axis=0) > 0
        if not rows_ink.any() or not cols_ink.any():
            continue
        ys = np.flatnonzero(rows_ink)
        xs = np.flatnonzero(cols_ink)
        bx0, bx1 = cx0 + int(xs[0]), cx0 + int(xs[-1]) + 1
        by0, by1 = int(ys[0]), int(ys[-1]) + 1
        if (bx1 - bx0) * (by1 - by0) < min_area:
            continue
        out.append([float(bx0), float(by0), float(bx1), float(by1)])
    return out if 2 <= len(out) <= 6 else []


def split_blocks(
    img,
    *,
    max_blocks: int = 6,
    min_ratio: float = MONTAGE_MIN_BLOCK_RATIO,
) -> list[list[float]]:
    """把一张拼图切成若干块，返回每块的 `[x0, y0, x1, y1]`（**图内 px**）。

    ★★ 为什么必须**双轴**（2026-11-02 · L4/L5）：
      `suggest_montage()` 原来只按列投影切。批次 2688 第 30 题是
      **2 行 2 列**（A 左上 / B 右上 / C 左下 / D 右下），只切列得到
      「A 上 C 下」和「B 上 D 下」两块，再各取列底字母 → 判成 C 和 D。
      用户的原话是「错误的将 AC 的图片一起裁剪匹配到 C，BD 一起匹配到 D」。
      双轴：先按列分，**每列内部再按行分**，得到 4 块，顺序按行优先。

    ★ 切分依据是**空白带**而不是等分：四个选项图的宽度常常不一样
      （两个视图宽、两个窄），等分会把每块都切歪半个图。

    ★ 返回空列表 = 「这不是拼图」（只有 1 块或块数超过 `max_blocks`）。
      调用方据此决定「可切 ≠ 已拆」：给建议、由老师确认后才落 N 个 asset。
    """
    ink = _ink_mask(img)
    if ink.size == 0:
        return []
    return _split_ink(ink, max_blocks=max_blocks, min_ratio=min_ratio)


def _split_ink(ink, *, max_blocks: int = 6,
               min_ratio: float = MONTAGE_MIN_BLOCK_RATIO) -> list[list[float]]:
    """`split_blocks` 的纯矩阵版本（便于单测与复用，不碰 PIL）。"""
    import numpy as np

    height, width = ink.shape
    col_gap = max(4, int(width * MONTAGE_GAP_RATIO))
    row_gap = max(4, int(height * MONTAGE_GAP_RATIO))
    min_area = width * height * min_ratio

    cols = _bands(ink.sum(axis=0) > 0, min_gap=col_gap)
    blocks: list[list[float]] = []
    for cx0, cx1 in cols:
        # ★ 在**二维矩阵**上切列再算行投影（见 `_ink_mask` 的注释：
        #   拿整行的投影去切列区间是「把行下标当列下标」）
        sub = ink[:, cx0:cx1]
        rows = _bands(sub.sum(axis=1) > 0, min_gap=row_gap)
        for ry0, ry1 in rows:
            if (cx1 - cx0) * (ry1 - ry0) < min_area:
                continue
            # 再在本格内部收紧到真实墨迹边界（空白带本身有宽度，
            # 不收紧会让每个块四周带一圈白边，拼起来后选项图偏小）
            cell = sub[ry0:ry1, :]
            col_ink = cell.sum(axis=0) > 0
            if not col_ink.any():
                continue
            xs = np.flatnonzero(col_ink)
            x0 = cx0 + int(xs[0])
            x1 = cx0 + int(xs[-1]) + 1
            row_ink = cell.sum(axis=1) > 0
            ys = np.flatnonzero(row_ink)
            y0 = ry0 + int(ys[0])
            y1 = ry0 + int(ys[-1]) + 1
            if (x1 - x0) * (y1 - y0) < min_area:
                continue
            # ★ 横条过滤：**字母行 / 说明行**不是选项图。
            #   2688 第 5 题的拼图里，四个图下面还印着一行 `A.  B.  C.  D.`，
            #   那一行被单独切成一块（1211×31 px），于是「四图」变「两图」。
            #   判据用「占满宽度但只有一丝高」，不写死像素值 ——
            #   正文行高与选项图高度差一个数量级，这条对扫描件同样成立。
            if (y1 - y0) < height * 0.15 and (x1 - x0) > width * 0.70:
                continue
            blocks.append([float(x0), float(y0), float(x1), float(y1)])

    # ★★ 两条切法取**块数较多的那一侧**（上限 6）。
    #
    #   2688 第 5/9/10 题的四个选项图都是「主视图 + 俯视图」上下叠成一组，
    #   四组之间在**行的投影上**没有贯穿空白带（俯视图比主视图宽，列投影被
    #   它们连成一片），于是双轴切分只切出「上视图一排、下视图一排」两块；
    #   而卷面在每组下方印了 A./B./C./D. —— 字母的 x 位置就是列边界。
    #   反过来，第 30 题是 2 行 2 列：双轴切分给 4 块正确，
    #   而底部字母行只有 C/D 两个簇 → 按字母切只会得 2 列。
    #   所以不能固定先后，只能比块数：**块多的那一侧**更接近真实分栏。
    by_letter = _ribbon_columns(ink, min_area)
    if by_letter and len(by_letter) > len(blocks):
        return by_letter
    if len(blocks) < 2 or len(blocks) > max_blocks:
        return []
    # ★ 行优先：先按 y 分行（行内 y 起点接近），行内再按 x
    line_h = max(1.0, sum(b[3] - b[1] for b in blocks) / len(blocks))
    blocks.sort(key=lambda b: (round(b[1] / (line_h * 0.6)), b[0]))
    return blocks


def montage_block_count(img, *, max_blocks: int = 6) -> int:
    """这张图**像不像「几个选项图拼在一起」** → 返回可切块数（0 = 不像）。

    ★★ 为什么要与 `split_blocks` 分开（2026-11-02 实测）：
      「能沿空白带切开」≠「这是选项拼图」。机械制图题里的三视图、
      主视图+俯视图、局部放大图，随便一张都能切出 2–3 块 ——
      批次 2688 的第 1/2/3/4/6 题的**题干图**全部被判成「可切」，
      于是「同题有拼图」的结论把真正的题干图也算进去了，
      选项拼图反而分不出来。

      **两条证据，任一成立即可**（2026-11-02 补第二条）：
        ① 图内有**底部字母行**（`_ribbon_columns`，只看墨迹簇，不看 OCR）：
           「每格下面印着 A./B./C./D.」是最直接的证据，2–6 块都算；
        ② **≥4 块且四块面积相当**（`MONTAGE_UNIFORM_RATIO`）：
           字母印在图外/图上方的拼图靠这条 —— 四个选项图是同一套版
           复制四份，尺寸必然接近；而三视图/多示意图的块大小相差一个
           数量级（实测 16.8 倍）。

      ★ 只有 2–3 块又看不见字母行的图，一律返回 0（不可切）：
        那个形状在制图卷里是「主视+俯视」，不是选项。
        第 8 题那种字母被裁在框外的拼图仍有 ≥4 块，走②照样认得出来。
    """
    ink = _ink_mask(img)
    if ink.size == 0:
        return 0
    height, width = ink.shape
    min_area = float(width * height * MONTAGE_MIN_BLOCK_RATIO)
    ribbon = _ribbon_columns(ink, min_area)
    blocks2d = _split_ink(ink, max_blocks=max_blocks)
    if ribbon:
        n = max(len(ribbon), len(blocks2d))
        return n if 2 <= n <= max_blocks else 0
    if len(blocks2d) >= MONTAGE_MIN_BLOCKS_NO_LETTER and _cells_uniform(blocks2d):
        return len(blocks2d)
    return 0


def _cells_uniform(blocks: list[list[float]]) -> bool:
    """这些块是不是「同一套版复制几份」→ 面积比在 `MONTAGE_UNIFORM_RATIO` 内。"""
    areas = [
        max(1.0, (b[2] - b[0]) * (b[3] - b[1])) for b in blocks
    ]
    if len(areas) < 2:
        return False
    return max(areas) / min(areas) <= MONTAGE_UNIFORM_RATIO


def suggest_montage(
    batch, page_no: int, rect: list[float] | None = None,
) -> dict[str, Any]:
    """把一张「四图并排」的拼图切成 N 块，并按 A/B/C/D 字母归属。

    返回 `{"is_montage": bool, "blocks": [{"rect","label"}], "reason": str}`。
    `rect` 是**页图 px**（与裁剪接口同一口径），`None` 表示整页。

    ★★ 为什么按空白投影而不是四等分（C4）：
      卷面上的四个选项图**宽度常常不一样**（「哪个图是正确的」这类题里，
      两个视图宽、两个窄），四等分会把每一块都切歪半个图。
      空白带是卷面自己给出的边界，比任何固定比例都可靠。

    ★★ 为什么按字母坐标归属而不是左右顺序：
      缺 B 的拼图（只有 A/C/D 三图）按顺序排会把 C 的图挂到 B 上
      —— 表现为「选项图文对不上」，而且入库不报错。
      字母坐标是唯一能证明「这块是 C」的证据。

    ★ 几何只在这里算：前端只拿结果画框，不许自己裁（AGENTS.md 2.3）。
    """
    import io

    from PIL import Image

    from apps.ingest.models import IngestPage
    from apps.media.storage import get_backend

    asset, width, height = ensure_page_asset(batch, page_no)
    raw = get_backend().get(asset.oss_key)
    img = Image.open(io.BytesIO(raw))
    if img.width != width or img.height != height:
        # ★ 页图尺寸与库里的对不上时**不许继续**：
        #   后面所有坐标都是按 `width/height` 换算的，差一点点就整体偏移。
        raise ValueError(
            f"页图尺寸不一致（库 {width}×{height}，实际 {img.width}×{img.height}）")

    x0, y0, x1, y1 = (rect if rect else [0, 0, width, height])
    x0, y0 = max(0, int(x0)), max(0, int(y0))
    x1, y1 = min(width, int(x1)), min(height, int(y1))
    if x1 - x0 < 20 or y1 - y0 < 20:
        raise ValueError("框选区域太小，无法识别拼图")

    region = img.crop((x0, y0, x1, y1))
    # ★★ 切分只走 `split_blocks()`（双轴投影）。这里原来自己写了一版
    #   只按列切的逻辑，2 行 2 列的第 30 题被切成「AC 一块、BD 一块」。
    raw_blocks = split_blocks(region)
    if not raw_blocks:
        return {
            "is_montage": False, "blocks": [],
            "reason": "没找到贯穿的空白带（或切出的块数不在 2–6），请手动裁剪",
        }
    blocks: list[dict[str, Any]] = [
        {
            "rect": [x0 + b[0], y0 + b[1], x0 + b[2], y0 + b[3]],
            "label": None,
        }
        for b in raw_blocks
    ]

    # ③ 按字母坐标归属（同一页行表里的 A–D）
    page = IngestPage.objects.filter(batch=batch, page_no=page_no).first()
    letters = _page_option_letters(page, x0, y0, x1, y1)
    _assign_letters(blocks, letters)
    labelled = [b["label"] for b in blocks]
    return {
        "is_montage": len(blocks) >= 2,
        "blocks": blocks,
        "reason": (
            f"切成 {len(blocks)} 块，命中字母 {','.join(x for x in labelled if x)}"
            if any(labelled) else
            f"切成 {len(blocks)} 块，但没找到字母，请手动指定归属"
        ),
    }


def _assign_letters(blocks: list[dict[str, Any]],
                    letters: list[dict[str, Any]]) -> None:
    """把字母**一对一**分给图块（按距离贪心），就地写 `block["label"]`。

    ★★ 为什么必须一对一（C4 · 2026-11-01 实测）：
      缺 B 的拼图（只有 A/C/D 三图）里，中间那块离 A 和 C 都不远。
      如果每块各自找「最近的字母」，第二块会拿到 C —— 而它其实是 C 的位置
      还是「没有字母」？
        实测：块 (300,421) 的最近字母是 C（520），于是 A/C/C/D 两个 C、
        第三块（真正的 C）反而没标签 —— 之后按顺序落库，C 的图挂到 B 上。
      一对一配对 + 「距离上限」两件事一起做，第二块才会诚实地保持未知，
      交给老师手动指定 —— 那比一个错的标签好得多。
    """
    pairs: list[tuple[float, int, int]] = []
    for bi, b in enumerate(blocks):
        rx0, ry0, rx1, ry1 = b["rect"]
        fig_h = max(1.0, ry1 - ry0)
        for li, lb in enumerate(letters):
            bx0, by0, bx1, by1 = lb["bbox"]
            dx = max(rx0 - bx1, bx0 - rx1, 0.0)
            dy = max(ry0 - by1, by0 - ry1, 0.0)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > fig_h * 1.2:
                continue
            pairs.append((dist, bi, li))
    pairs.sort(key=lambda p: p[0])
    used_block: set[int] = set()
    used_letter: set[int] = set()
    for _dist, bi, li in pairs:
        if bi in used_block or li in used_letter:
            continue
        blocks[bi]["label"] = letters[li]["text"]
        used_block.add(bi)
        used_letter.add(li)


def _page_option_letters(page, x0, y0, x1, y1) -> list[dict[str, Any]]:
    """页行表里落在区域内的 A–D 字母（带 bbox）。

    ★ 两种排布都要认（原先只认第一种，于是「四图并排」永远配不上字母）：
      ① **一行一个字母**：竖排选项图，字母在每块左上角。
      ② **一行多个字母**：`A        B        C        D` —— 四图并排时
         卷面就是这么写的。旧实现按 `len(text) > 3` 直接跳过，
         结果 `suggest_montage` 切完四块却一块也配不到字母，
         界面上写「有 4 块没找到字母」——看起来像卷面没标，
         其实是识别漏了这一种写法。
    """
    out: list[dict[str, Any]] = []
    for ln in (page.lines if page else []) or []:
        raw = str(ln.get("text") or "")
        text = raw.strip().upper()
        bbox = ln.get("bbox") or []
        if len(bbox) != 4:
            continue
        if not (x0 - 20 <= bbox[0] <= x1 + 20 and y0 - 20 <= bbox[1] <= y1 + 20):
            continue
        # ① 一行一个字母
        if text[:1] in {"A", "B", "C", "D"} and len(text) <= 3:
            out.append({"text": text[:1], "bbox": [float(v) for v in bbox]})
            continue
        # ② 一行多个字母。判据要严：去掉空白后必须**整体**由 A–D 组成、
        #   2~6 个且互不重复 —— 否则 `Diagram A` 这类正文会被拆成字母。
        compact = re.sub(r"\s", "", text)
        if not (2 <= len(compact) <= 6):
            continue
        if not all(c in "ABCD" for c in compact) or len(set(compact)) != len(compact):
            continue
        # 行内没有逐字 bbox，按字母在原文里的字符位置比例估算 x。
        # ★ 这对「横向并排」足够（块宽 ~150px、行宽 ~600px，误差 < 半块），
        #   对竖排不适用 —— 竖排本来就是一行一个字母，走 ① 那条。
        span = bbox[2] - bbox[0]
        denom = max(len(raw) - 1, 1)
        box_w = max(float(bbox[3]) - float(bbox[1]), 4.0)
        for m in re.finditer(r"(?<![A-Za-z])[A-Da-d](?![A-Za-z])", raw):
            frac = m.start() / denom
            cx = float(bbox[0]) + frac * span
            out.append({
                "text": m.group().upper(),
                "bbox": [cx, float(bbox[1]), cx + box_w, float(bbox[3])],
            })
    return out

