"""上传文件 → 文本行 / 结构化题目行。

★ 这一层只做「把字节变成文本」，**不做切题**（切题在 `segmenter.py`）。
  分开的理由：切题算法已经有一套可测的纯函数（`segment_questions`），
  把「解析文件」混进去会让它依赖 python-docx / PyMuPDF，纯函数就不纯了。

## OCR（扫描件 / 拍照）

用 **rapidocr-onnxruntime**（PaddleOCR 模型的 onnx 版本）：
  · 模型随 wheel 打包（约 16MB），**不需要联网下载、不依赖系统组件**
  · Windows 上装完即用；真实试卷实测中文置信度 0.99+（A4@200dpi ≈ 20 秒/页）

★★ 三条刻意的处理：

  1. **不静默返回空**：识别不出文字时抛 `OCR_EMPTY`，而不是「切出 0 道题」——
     否则老师会以为是文件问题。
  2. **低置信度块丢弃**（`OCR_MIN_CONF`）：装订线、污点会被识别成随机字符，
     混进题干比漏字更难排查。
  3. **按 y 聚行、再按 x 排序**：OCR 返回的是**文本块**不是行；
     直接按返回顺序会得到错位的题干。
"""

from __future__ import annotations

import io
import logging
import re
import threading
from typing import Any, Callable

from apps.ingest import formula_lexicon
from apps.ingest.patterns import match_question_number

logger = logging.getLogger(__name__)

#: 扩展名 → `IngestSourceType`
_EXT_MAP: dict[str, str] = {
    ".docx": "DOCX",
    # ★ 老 `.doc`（OLE 复合文档）也走 DOCX 分支：`docx_convert` 会把它交给
    #   Word/soffice 转 PDF，与 .docx 同一条路（`is_word_bytes` 认 `D0CF11E0` 魔数）。
    #   ★ 2026-11-16 补：前端 `<input accept>` 一直写着 `.doc`，而这里没有 ——
    #     老师选了 .doc 会得到「不支持的文件类型 .doc」，界面与后端口径不一致。
    ".doc": "DOCX",
    ".pdf": "PDF",
    ".xlsx": "XLSX",
    ".xls": "XLSX",
    ".png": "IMAGE",
    ".jpg": "IMAGE",
    ".jpeg": "IMAGE",
    ".webp": "IMAGE",
}

#: PDF 文本层判据：整份文档字符数少于这个值，视为扫描件
PDF_MIN_CHARS = 80

#: OCR 渲染 DPI。★ 200 是实测的平衡点：
#:   150 时小号字（试卷常见五号）开始糊；300 的耗时翻倍而识别率提升很小。
OCR_DPI = 200

#: OCR 置信度下限。低于它的块直接丢（装订线、污点、页脚噪点）
OCR_MIN_CONF = 0.50

#: OCR 行聚类容差（像素）：同一行内的块 y 差小于它就算同一行
OCR_ROW_TOLERANCE_PX = 12

#: 配图最小边长（像素）。小于它的多半是页眉装饰/项目符号，不当配图
MIN_IMAGE_PX = 24

#: 配图在**页面上**的最小边长（PDF 点）。小于它的一律不当配图（L9）。
#:
#: ★★ 为什么必须另立一条「放置尺寸」判据（2026-11-02 · L9）：
#:   内在像素尺寸只说明图是怎么存的，不说明它在卷面上占多大。
#:   批次 2688 的「公差上下偏差」符号是 `45×69 px` 的内嵌位图，
#:   在页面上只占 **5×8 pt** —— 它既不是页眉装饰（不是 24px 以下），
#:   也不满足旧的「w<=64 且 h<=64 且重复>2」守卫（h=69 越界），
#:   于是被当成配图，一口气挂到第 27/28/29 题的选项上。
#:   一道题四个选项各挂一个「公式」，界面上看起来像选项图。
#:   12pt ≈ 小四号字的一个半字高；真配图最小的（2688 第 17 题）也有 69pt 高。
MIN_FIGURE_PT = 12.0

#: 填空横线的长度区间（pt）。
#
# ★★ 为什么要认它（2026-11-02 · 2688 实测）：
#   卷面上的填空位是**矢量画的短横线**，不是文本里的 `____`。
#   PDF 文本层完全不含它，于是题干变成「系统有 / 种传动比，」——
#   空位整段消失，填空题无法判分，且不报任何错。
#   左侧 20pt 起（再短的是下划线/着重号），右侧 200pt 止
#   （再长的是分栏线/分数线）。
MIN_FILL_RULE_PT = 20.0
MAX_FILL_RULE_PT = 200.0

#: 行内公式位图的渲染 dpi（L9）。
#:
#: ★ 为什么要 900 而不是复用配图的 300：5pt 高的小图在 300dpi 只有
#:   ~20 px 高，OCR 基本认不出；900dpi 约 62 px，才落在常规 OCR 的
#:   工作区间。代价是单张渲染多花几十毫秒 —— 一张卷子这类图通常 <20 张。
INLINE_FORMULA_DPI = 900

#: 行内公式文本的最大长度。一行公式不会更长，超了说明把题干文字裁进来了。
INLINE_FORMULA_MAX_LEN = 12

#: 图注里的题号：`第3题` / `第 3 题` / `第3题图`，以及**区间** `第12-15题图`。
#: ★★ 必须是**独立的一行**（可带「图」字与句末标点）。
#:   旧实现用 `search` 扫任意行，导致题干里的「第6题图…」被当成图注；
#:   更糟的是图注行本身又被题号正则匹配成一道新题，切题结果整体错位。
#:   这里锚定整行，并在抽取阶段**不把它写进 lines**。
#:
#: ★★ 2026-11-06（第十轮）加区间：高考/职教真题里「一张图服务连续几道题」
#:   是常态，卷面就写「第 12-15 题图」。旧正则只认单个题号，
#:   于是「第12-15题图」整行匹配不上 → 它被当作**正文**进了 `lines`，
#:   然后被题号正则切出一道以「12-15题图」为题干的新题 ——
#:   表现是「凭空多出一道题，且多道题都少了那张图」。
#:   `group(2)` 是区间末题号（单题时为 `None`）。
#:
#: ★★ 2026-11-06 补：首段的「第」**不是必需**。真卷里 `图 3-5 题图`、
#:   `第3-5题图`、`3-5 题图` 三种写法都出现过，旧正则只认第二种。
#:   但放开前缀会顺带把 `3-5 题` 这种**正文残行**也吃进来（它跟图注长得
#:   一模一样，只是卷面没写「图」），所以另加 `_looks_like_caption()`：
#:   整行里必须出现「图」或「第」，二者都没有就不算图注 ——
#:   这条恰好与旧行为对 `12题` 的拒绝一致，不会放宽成「任何以题结尾的行」。
_CAPTION_RE = re.compile(
    r"^\s*(?:图\s*第\s*|图\s*|第\s*)?(\d{1,2})"
    r"(?:\s*[-–—~～至]\s*(\d{1,2}))?"
    r"\s*题\s*图?\s*[.。:：、]?\s*$")


def _looks_like_caption(text: str):
    """图注行判定（唯一入口）。返回 `re.Match` 或 `None`。

    ★ 判据是「整行」+「有图/第字样」，不是 `search`：
      题干里的「见第12-15题图所示」必须以 `$` 排除掉，
      否则那张图会被挂到题干提到的题上，而不是图注真正指的区间。
    """
    m = _CAPTION_RE.match(text)
    if m is None:
        return None
    if "图" not in text and "第" not in text:
        return None
    return m

#: 选项图片旁的字母标记：`A` / `A.` / `A、`。
#: ★ 需求方口径：选项图片大多数在图的**左侧或下侧**标注 ABCD。
_LETTER_LABEL_RE = re.compile(r"^([A-Da-d])\s*[.、．]?$")

#: 选项行（带内容）：`A. xxx` / `A、xxx`。配图归属用它拿**选项字母的坐标**。
_OPTION_LABEL_RE = re.compile(
    r"^\s*([A-Ha-h])\s*[.、．:：]\s*(?P<content>.+)$")

#: OCR 引擎单例。
#:
#: ★ 必须复用：构造一次要加载 3 个 onnx 模型（约 4 秒、几百 MB 内存）。
#:   每个请求构造一次会让「导入一份 3 页扫描件」花掉十几秒。
_OCR_ENGINE: Any = None
_OCR_LOCK = threading.Lock()


class ExtractError(Exception):
    """取文本失败。`code` 给视图层映射成可照做的提示。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail or code
        super().__init__(self.detail)


def detect_source_type(filename: str) -> str:
    """按扩展名判源类型。未知扩展名抛 `ExtractError`。"""
    m = re.search(r"(\.[A-Za-z0-9]+)$", filename or "")
    ext = m.group(1).lower() if m else ""
    st = _EXT_MAP.get(ext)
    if not st:
        raise ExtractError(
            "UNSUPPORTED_FORMAT",
            f"不支持的文件类型 {ext or '(无扩展名)'}；"
            f"支持 {sorted(_EXT_MAP)}",
        )
    return st


def _notify(
    cb: Callable[[int, int], None] | None, done: int, total: int,
) -> None:
    """进度回调的**唯一出口**：回调坏了不许影响抽取。

    ★ 抽取是导入的前置条件，进度只是界面装饰。所以这里吞异常、
      只写一条 warning —— 但**必须**留下这条 warning：
      「进度条不动」若连日志都没有，排查时只能靠猜。
    """
    if cb is None:
        return
    try:
        cb(int(done), int(total))
    except Exception:  # noqa: BLE001
        logger.warning("抽取进度回调失败 done=%s total=%s", done, total)


def extract_lines(data: bytes, filename: str, *,
                  symbol_dict: dict[str, str] | None = None,
                  progress_cb: Callable[[int, int], None] | None = None,
                  column_map: dict[str, int] | None = None,
                  ) -> dict[str, Any]:
    """取文本行。

    返回 `{"lines": [...], "pages": n, "meta": {...}}`。
    ★ `lines` 是**按阅读顺序**的纯文本行；页码信息放在 `meta["page_of"]`
      （与 lines 等长），供切题层做跨页判断。

    `symbol_dict`：**符号字典**（`symbol_key` → 老师标注的文本）。
      ★ 只有 PDF 用得上（行内符号位图），其余分支忽略。
      ★ 空字典与不传**行为完全一致** —— 没标注过就一个字都不改，
        这样「字典是老师手工建立的增量为」这句话才成立（2688 就是空字典）。

    `progress_cb(done, total)`：**逐页**推进回调（F2 补）。
      ★★ 为什么要在这里给：抽取是唯一「页数已知、要一页一页做」的阶段
        （扫描件要逐页渲染 + OCR，10 页卷子一两分钟）。不给这个回调，
        上传后界面上就只能显示「读取文件 已处理 0」—— 那和卡死看不出区别。
      ★ `total` 恒为页数（真实总数，不是估的）；单页文件的 docx/xlsx
        只在收尾报一次 `(1, 1)`，不编造中间值。
      ★ Word（2026-11-16 起）先转 PDF：转换期间**一帧都不报**，转完按
        **转换出来的**页数逐页推进 —— 转换前不知道几页，报 `(0,1)` 会让
        `total` 中途变大（进度条回缩）。
    """
    st = detect_source_type(filename)
    if st == "DOCX":
        # ★★ Word 走「先转 PDF、再按 PDF 抽」这一条路（2026-11-16）。
        #   理由见 `docx_convert` 模块头：docx 是流式格式，没有页、没有行坐标、
        #   内嵌图片也不在文本流里 —— 只读文字的话，图片一张都拿不到，
        #   页表是空的，框选裁题永远打不开（这正是修复前的状态）。
        #   ★ 转换阶段**不报进度**：转换是外部程序黑盒，只知道「开始」不知道
        #     「第几页」。硬报一个 `(0, 1)` 会让界面先显示 1 页、转完再跳成 4 页
        #     —— `total` 中途变大 = 进度条往回缩（`verify_ingest_progress.py`
        #     的「同一阶段内 total 恒定」正是拦这个）。转完由 `_extract_pdf`
        #     按真实页数逐页推进，一帧谎话都不用说。
        out = _extract_docx(data, filename, symbol_dict=symbol_dict,
                            progress_cb=progress_cb)
        return out
    if st == "PDF":
        return _extract_pdf(data, symbol_dict=symbol_dict,
                            progress_cb=progress_cb)
    if st == "XLSX":
        out = _extract_xlsx(data, column_map=column_map)
        _notify(progress_cb, 1, 1)
        return out
    if st == "IMAGE":
        out = _extract_image(data)
        _notify(progress_cb, 1, 1)
        return out
    raise ExtractError("UNSUPPORTED_FORMAT", f"未实现的源类型 {st}")


# ══════════════════════════════════════════════════════════════
#  OCR（图片 / 扫描版 PDF 共用）
# ══════════════════════════════════════════════════════════════


def _ocr_engine() -> Any:
    """懒加载 OCR 引擎（单例）。"""
    global _OCR_ENGINE
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    with _OCR_LOCK:
        if _OCR_ENGINE is not None:
            return _OCR_ENGINE
        try:
            from rapidocr_onnxruntime import RapidOCR
        except Exception as exc:  # noqa: BLE001
            raise ExtractError(
                "OCR_UNAVAILABLE",
                "OCR 引擎不可用（未安装 rapidocr-onnxruntime）；"
                "请先上传电子版文件，或让管理员安装 OCR 依赖",
            ) from exc
        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _ocr_text_lines(image_bytes: bytes, *, page: int = 1,
                    with_bbox: bool = False
                    ) -> tuple[list[str], list[int]] | tuple[
                        list[str], list[int], list[list[float]]]:
    """对一张图做 OCR，返回（按阅读顺序的行，逐行页码[, 逐行 bbox]）。

    ★ 排序口径：先按 y 聚行（容差 `OCR_ROW_TOLERANCE_PX`），
      同一行内再按 x 左→右。OCR 的返回顺序**不是**阅读顺序。

    ★★ `with_bbox=True` 时额外返回**行 bbox（图 px，非 PDF 点）**。
      为什么必须给：框选切题要把老师的框吸附到「最近的一行字」，
      没有行 bbox 就只能按字符数估位置 —— 那等于没有吸附。
      只画框、不做吸附的话，手抖 2px 就把下一行带进题干。

      ★ 返回的单位是**该图自身的像素**。扫描件按 `OCR_DPI=200` 渲染，
        所以这里就是 200dpi px；与文本层 PDF 的 `line_bboxes`（PDF 点）
        **不是同一个坐标系**，混用会静默错位（见 `pages.pts_to_px`）。
    """
    engine = _ocr_engine()
    try:
        result, _elapse = engine(image_bytes)
    except Exception as exc:  # noqa: BLE001
        raise ExtractError("OCR_FAILED", f"OCR 识别失败：{exc}") from exc

    # ★ 每个块除了「排序用的 y/x」还要留住完整 bbox：
    #   行 bbox 是各块 bbox 的并集，丢了就拼不回来。
    blocks: list[tuple[float, float, str, tuple[float, float, float, float]]] = []
    for row in (result or []):
        try:
            box, text, score = row[0], row[1], float(row[2])
        except (IndexError, TypeError, ValueError):
            continue
        if score < OCR_MIN_CONF:
            continue
        t = (text or "").strip()
        if not t:
            continue
        ys = [float(p[1]) for p in box]
        xs = [float(p[0]) for p in box]
        blocks.append(
            (min(ys), min(xs), t, (min(xs), min(ys), max(xs), max(ys)))
        )

    if not blocks:
        return ([], [], []) if with_bbox else ([], [])

    blocks.sort(key=lambda b: (b[0], b[1]))
    lines: list[list[Any]] = []       # [y, [(x, text, bbox)]]
    for y, x, t, bb in blocks:
        if lines and abs(y - lines[-1][0]) <= OCR_ROW_TOLERANCE_PX:
            lines[-1][1].append((x, t, bb))
        else:
            lines.append([y, [(x, t, bb)]])

    out: list[str] = []
    out_bboxes: list[list[float]] = []
    for _y, parts in lines:
        parts.sort(key=lambda p: p[0])
        # ★ 同一行内多块按 x 排序后直接拼接：中文题面里块之间通常没有空格，
        #   而选择题选项（A.xxx）本来就是分开的块。
        text = " ".join(p[1] for p in parts).strip()
        if not text:
            continue
        out.append(text)
        out_bboxes.append([
            min(p[2][0] for p in parts), min(p[2][1] for p in parts),
            max(p[2][2] for p in parts), max(p[2][3] for p in parts),
        ])
    page_of = [page] * len(out)
    if with_bbox:
        return out, page_of, out_bboxes
    return out, page_of


def _image_px_size(data: bytes) -> tuple[int, int]:
    """图片像素尺寸。取不到就返回 (0, 0) —— 不为一个辅助值打断导入。"""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return int(im.width), int(im.height)
    except Exception:  # noqa: BLE001
        return 0, 0


def _extract_image(data: bytes) -> dict[str, Any]:
    """图片（拍照/扫描）→ OCR 文本行。"""
    lines, page_of, bboxes = _ocr_text_lines(data, page=1, with_bbox=True)
    if not lines:
        raise ExtractError(
            "OCR_EMPTY",
            "图片里没有识别出文字：请确认图片清晰、亮度正常、文字方向正确",
        )
    w, h = _image_px_size(data)
    return {"lines": lines, "pages": 1,
            "meta": {"page_of": page_of, "kind": "IMAGE", "ocr": True,
                     "strategy_hint": "VISION",
                     # ★ 框选要用的三种「图 px」坐标，与文本层 PDF 的
                     #   `line_bboxes`（PDF 点）**不同坐标系**，所以另起 key。
                     "line_bboxes_px": bboxes,
                     "line_y_px": [b[1] for b in bboxes],
                     "page_px": {1: [w, h]} if w and h else {}}}


# ══════════════════════════════════════════════════════════════
#  Word
# ══════════════════════════════════════════════════════════════


def _extract_docx(
    data: bytes,
    filename: str = "",
    *,
    symbol_dict: dict[str, str] | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Word：**先转 PDF，再走 PDF 抽取**。

    ★★ 2026-11-16 之前这里是「用 python-docx 读段落与表格文字」，后果：
      `meta` 里没有 `images`、没有 `line_bboxes`、`pages` 恒为 1。
      于是 ①题干/选项图片一张都进不了归属（`figures` 恒为 `[]`）；
      ②`pages.lines_per_page` 判「既无 px 也无 pts」直接返回空页表；
      ③没有 `IngestPage` 行 → 页图接口报「没有第 N 页」→ 裁题、框选、
        重新切题全部打不开，界面只说「这一页没有可用页图」。
      三处症状同一个根因，实测一份 Word 卷子里的 9 张题图全部丢失，
      其中两道题（选项是图片）选项数为 0。

    ★ 转成 PDF 后，`_extract_pdf` 会一次性产全 images / line_bboxes /
      page_heights / anchors / captions / option_labels —— 下游的配图归属、
      页表吸附、框选裁题、卷面预览全部是现成的成熟逻辑，**一行都不用改**。

    ★ `meta["kind"]` 保持 `"PDF"`（或 `"PDF_SCANNED"`）：下游只有
      `kind == "PDF_SCANNED"` 一个分支（决定 `source_type` 与 OCR 提示），
      Word 转出来的电子版就是普通 PDF，冒充 `"DOCX"` 反而会绕开那些判据。
      源头是 Word 这件事记在 `source_kind` 里。

    ★ `render_pdf` 挂在**返回值顶层**（不进 `meta`）：`meta` 会随
      `parse_log` 落库，几百 KB 的 PDF 放进去会撑爆那一列。
      `pipeline.start_batch` 取它上传成 `PAPER_PDF` 资产后就不会再用。
    """
    from apps.ingest.docx_convert import DocxConvertError, docx_to_pdf

    try:
        pdf = docx_to_pdf(data, filename or "source.docx")
    except DocxConvertError as exc:
        # ★ 不静默退回「只读文字」：那会让题目进来、图全丢、界面还说成功。
        #   错误里必须带**替代做法**，否则老师只知道"导不进来"。
        raise ExtractError(exc.code, exc.detail) from exc

    out = _extract_pdf(pdf, symbol_dict=symbol_dict, progress_cb=progress_cb)
    if not out.get("lines"):
        # ★ 与修复前同一条保护：空白 Word（或纯图且 OCR 失败）要**明确报错**，
        #   不能返回一个 0 行的结果 —— 那会切成 0 道题、批次停在「已切题 0 道」，
        #   而老师看不出是"文件是空的"还是"解析坏了"。
        raise ExtractError("EMPTY_DOCUMENT",
                           "Word 转成 PDF 后没有读到任何文字（文档可能是空白页）")
    out["render_pdf"] = pdf
    meta = out.get("meta")
    if isinstance(meta, dict):
        meta["source_kind"] = "DOCX"
        # ★★ 记下转换器的名字，排查「图为什么没了」时先看这里
        from apps.ingest.docx_convert import detect_backend

        meta["converted_by"] = detect_backend()
        # ★★ 跳过 Level2 版面聚类（2026-11-16 实测）：
        #
        #   L2（HYBRID）的前提是「题号不可靠，只能靠版面块兜底」——
        #   它是为 OCR 弄坏题号的扫描件准备的。Word 转出来的 PDF 里，
        #   题号是**原始输入的字符**，L1 的题号正则比任何版面聚类都准。
        #
        #   实测一份 27 题的 Word 卷子（零件测量期中卷）：
        #     · 原 docx 路径：L1 切 34 题（含 4 条「考生须知」编号被误当题）
        #       → 因「选项是图片的题选项数为 0」被判不通过 → 无坐标，跳过 L2
        #       → L3 视觉兜底切成 27 题（`strategy=VISION`）。
        #     · 改成「转 PDF 走全链路」后：多出了 L2，它把连续多题并成 8 个大块，
        #       而这 8 块的 `qtype` 全是空串 → `quality_gate` 的逐题检查
        #       （`if it.qtype in CHOICE_TYPES`）**整段跳过** → 8 个错块
        #       拿到 `blocking=[]`、`ok=True` → 直接采用。
        #       净效果：27 题变成 7 题，而且每道题的题干里混进了别的题。
        #
        #   ★ 这不是「Word 特殊照顾」，而是「L1 的前提成立时不启用 L2」：
        #     题号来自原始文本，就没有「题号不可靠」这件事。
        #   ★ 不静默：`attempts` 里会留下一条「无版面坐标（Word 转换件，
        #     题号来自原始文本）」，老师问「为什么用了视觉模型」时能答出来。
        meta["skip_layout_clustering"] = True
    return out


# ══════════════════════════════════════════════════════════════
#  PDF
# ══════════════════════════════════════════════════════════════


def _extract_pdf(data: bytes, *, symbol_dict: dict[str, str] | None = None,
                 progress_cb: Callable[[int, int], None] | None = None
                 ) -> dict[str, Any]:
    import pymupdf

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise ExtractError("FILE_UNREADABLE",
                           f"PDF 解析失败：{exc}") from exc

    lines: list[str] = []
    page_of: list[int] = []
    line_y: list[float] = []
    line_bboxes: list[list[float]] = []
    #: ★★ 与 `lines` **等长**的 span 几何表（L9 · 符号字典）。
    #:
    #:   为什么要多留一份：行内符号（φ / ≤ / ▽）是**位图**，不在文本层里，
    #:   所以题干里缺这几个字。要把老师标注的文本补回题干，就必须知道
    #:   「补在这一行的第几个字符之前」—— 而这只能靠 span 的 x 区间
    #:   与符号位图的 x 区间做**结构性比较**得出（见 `_apply_symbol_text`）。
    #:
    #:   不留这一份的替代方案是「按比例估位置」：拿符号的 x 在线宽里
    #:   占比乘以字数。比例字体下那会插到隔壁字之间，而且**不报错** ——
    #:   题干是命题规范的 ground truth，宁可标「需人工补」也不许估。
    line_spans: list[list[dict[str, Any]]] = []
    anchors: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    letter_labels: list[dict[str, Any]] = []
    option_labels: list[dict[str, Any]] = []
    page_heights: dict[int, float] = {}
    # ★ P1/L0：分栏检测要页宽（见 `pipeline._page_column_cuts`）。
    #   与 `page_heights` 同一口径（PDF 点），不能混 px。
    page_widths: dict[int, float] = {}
    for i, page in enumerate(doc, 1):
        page_heights[i] = float(page.rect.height)
        page_widths[i] = float(page.rect.width)
        # ★★ 用 `dict` 而不是 `text`：需要**每一行的 y 坐标**。
        #   有 y 才能把页面上的配图绑到「它上方最近的那道题」。
        block_dict = page.get_text("dict")
        for block in block_dict.get("blocks") or []:
            if block.get("type") != 0:
                continue
            for ln in block.get("lines") or []:
                text = "".join(
                    str(sp.get("text") or "") for sp in ln.get("spans") or []
                ).strip()
                if not text:
                    continue
                bbox = [float(v) for v in (ln.get("bbox") or (0, 0, 0, 0))]
                y = bbox[1]
                # ★ 图注（`第6题图`）单独收进 captions，**不进入 lines**。
                #   否则它会被题号正则匹配成新题，导致题目序号整体错位。
                cm = _looks_like_caption(text)
                if cm is not None:
                    _seq = int(cm.group(1))
                    _end = int(cm.group(2)) if cm.group(2) else _seq
                    # ★ 区间写反了（「第15-12题图」）就按小→大归一，
                    #   不拒绝：这类卷面是印错，不是老师录错，拒了等于把图丢掉。
                    if _end < _seq:
                        _seq, _end = _end, _seq
                    captions.append({"page": i, "y": y, "bbox": bbox,
                                     "seq": _seq, "seq_end": _end, "text": text,
                                     "line_index": len(lines)})
                    continue
                lines.append(text)
                # ★ 与 `lines` 严格同序：图注行上面 `continue` 掉了，
                #   这里也必须不为它追加，否则整卷 span 与行错位一格
                #   —— 符号会被补进上一行，且不报错。
                line_spans.append([
                    {
                        "text": str(sp.get("text") or ""),
                        "x0": float((sp.get("bbox") or (0, 0, 0, 0))[0]),
                        "x1": float((sp.get("bbox") or (0, 0, 0, 0))[2]),
                        # ★★ 2026-11-10（L0 · 矢量层）：这三个字段是**上下标
                        #   唯一的一手证据**，以前一个都没采 —— 于是
                        #   `φ80^{+0.025}_{-0.013}` 在 join 那一刻就拍平成
                        #   `φ80+0.025-0.013`，后面只能靠「公差必须 2–3 位
                        #   小数」这类启发式去猜，而猜错的后果是题干里的
                        #   静默错字（老师看不出来）。
                        #   · `size`      —— 上下标比主字号小（约 58%）
                        #   · `origin_y`  —— 基线；上标更小、下标更大
                        #   · `flags`     —— bit0 = PDF 自标的上标
                        #   ★ 只采不判：判定在 `formula_lexicon`，那里是
                        #     唯一实现，也唯一可测。
                        "size": float(sp.get("size") or 0.0),
                        "origin_y": float(
                            (sp.get("origin") or (0, 0))[1] or 0.0),
                        "flags": int(sp.get("flags") or 0),
                    }
                    for sp in ln.get("spans") or []
                    if str(sp.get("text") or "")
                ])
                page_of.append(i)
                line_y.append(y)
                line_bboxes.append(bbox)
                qm = match_question_number(text)
                if qm is not None:
                    anchors.append({"page": i, "y": y, "seq": qm["seq"],
                                    "line_index": len(lines) - 1})
                # ★ 选项字母的坐标：图在字母旁边/下方 → 挂到对应选项
                lm = _LETTER_LABEL_RE.match(text)
                om = _OPTION_LABEL_RE.match(text)
                label = (lm.group(1) if lm else
                         (om.group(1) if om else ""))
                if label:
                    item = {
                        "page": i, "text": label.upper(), "bbox": bbox,
                        "y": y, "line_index": len(lines) - 1,
                    }
                    option_labels.append(item)
                    if lm is not None:
                        letter_labels.append(item)
        # ★ 逐页推进（F2 补）：文本层的逐页工作是「取文本块 + 逐行判图注/题号/字母」，
        #   单页几十毫秒；扫描件那条路才是大头（见 `_extract_scanned_pdf`）。
        #   两条路报的是**同一个口径**（已读页数 / 总页数），界面不用分情况。
        _notify(progress_cb, i, doc.page_count)

    chars = sum(len(x) for x in lines)
    if chars < PDF_MIN_CHARS:
        # ★★ 扫描件：文本层几乎为空 → 逐页渲染走 OCR。
        #   不返回空列表（会被当成「文件有问题」），也不直接报错
        #   （那样扫描件就永远导不进来）。
        logger.info("PDF 无文本层，转 OCR：%s 页", doc.page_count)
        return _extract_scanned_pdf(doc, progress_cb=progress_cb)

    small_figs: list[dict[str, Any]] = []
    images = _pdf_images(doc, small=small_figs)
    # ★★ L9：行内公式单独一路。**不进 `images`** —— 它们不是配图，
    #   进了就会被「悬挂/一键拆分/裁剪」当成图处理（用户的第 27/28/29 题
    #   就是这么变成「四个选项各挂一个公式」的）。
    #   ★★ 默认**不改写 lines**：题干是命题规范的 ground truth。
    #     只有在**老师标注过这个符号**（`symbol_dict` 命中）时，才按
    #     「span 区间关系」这个结构性判据把字补回题干 —— 位置唯一的才补，
    #     读不出位置的记 `SYMBOL_TEXT_UNPLACED` 交人工（见 `_apply_symbol_text`）。
    #     未标注的符号一个字都不动，2688 这类空字典批次因此**逐字节不变**。
    formula_runs = _ocr_inline_formulas(doc, small_figs,
                                       symbol_dict=symbol_dict)
    # ★★ E 组（2026-11-03）：在补字**之前**给「还没标注」的符号算插入点。
    #   顺序不能反：`_apply_symbol_text` 会原地改写 lines（补进 DICT 的字），
    #   之后拿到的锚文本就带着刚补的字，与校对页里的题干对不上。
    symbol_slots, symbol_unlocatable = _build_symbol_slots(
        lines=lines, page_of=page_of, line_bboxes=line_bboxes,
        line_spans=line_spans, runs=formula_runs)
    symbol_applied, symbol_unplaced = _apply_symbol_text(
        lines=lines, page_of=page_of, line_bboxes=line_bboxes,
        line_spans=line_spans, runs=formula_runs)
    # ★ `placed` 由 `_apply_symbol_text` 逐条写在 run 上，这里不重算 ——
    #   重算等于把「补字成功没有」这件事讲两遍，两处迟早不一致。
    # ★★ P2（2026-11-02）：矢量表格单独一路。
    #   附表 1/2/3 是**线条画的表**，`get_image_info()` 一个都拿不到：
    #   它们既不是位图，也不是本批之前认过的任何东西 —— 结果是表的数据
    #   全部并进第 35 题的题干，而老师在答题页看不到表。
    #   ★ 表格图与配图**同一套字段**（`page`/`bbox`/`data`），所以能直接
    #     进 `images` 走同一套归属判据；`kind="TABLE"` 只用于界面文案。
    tables = _pdf_tables(doc)
    fill_rules = _pdf_fill_rules(doc, tables)
    if tables:
        images.extend(_table_images(doc, tables))
    # ★★ L0 · 矢量层（2026-11-10）：把「哪几个字是上下标」这个**确定性事实**
    #   从 span 里提出来，做成一张小词典随 `meta` 走。
    #
    #   为什么是词典而不是「改 lines」：`lines` 是所有下游（题号正则、选项
    #   字母、图注识别、切题锚点、符号补字）的共同输入，改一个字符就会
    #   连锁改变七八处判据 —— 而这张词典是**纯增量**的：命中就替换，
    #   不命中就与原逻辑逐字节一致。零回归靠的是这个形状，不是靠小心。
    #
    #   ★ 只有文本层这条路有 `size`/`origin`；OCR 通道 `build()` 返回空
    #     dict（那里没有任何结构证据），**不许**用推测补 —— 见模块注释。
    lexicon = formula_lexicon.build(line_spans)
    if lexicon:
        logger.info("公式结构词典：%s 条（上下标由 span 结构还原）",
                    len(lexicon))
    return {"lines": lines, "pages": doc.page_count,
            "meta": {"page_of": page_of, "kind": "PDF",
                     "pages_count": doc.page_count,
                     "line_y": line_y, "line_bboxes": line_bboxes,
                     # ★ L0：`{拍平原串: 带 ^{} _{} 的中间形态}`。
                     #   消费方是 `formula.enhance_fields(..., lexicon=)`。
                     "formula_lexicon": lexicon,
                     "page_heights": page_heights,
                     "page_widths": page_widths,
                     "anchors": anchors,
                     "captions": captions,
                     "letter_labels": letter_labels,
                     "option_labels": option_labels,
                     "formula_runs": formula_runs,
                     # ★★ E 组：切题阶段算出的「符号插入点」定位（未标注符号）。
                     #   带 page/bbox/unit + 锚文本，落到 item 的
                     #   `source_ref.symbol_slots`，标注时才能**直接改写**对应
                     #   位置而不用重新导入（见 `symbols.assign_slots`）。
                     #   位置读不出的数量单独记，不静默当 0。
                     "symbol_slots": symbol_slots,
                     "symbol_unlocatable": symbol_unlocatable,
                     # ★ 符号字典（P5）：补进题干的处数，以及「认出来但位置
                     #   读不出、要人工补」的那几条 —— 后者一个字都没动题干，
                     #   界面必须显示出来，否则老师以为已经补好了。
                     "symbol_applied": symbol_applied,
                     "symbol_unplaced": [
                         {"page": r.get("page"), "bbox": r.get("bbox"),
                          "key": r.get("symbol_key"), "text": r.get("text")}
                         for r in symbol_unplaced
                     ],
                     # ★ 表格：`bbox` 是网格范围（剔题干文字用），
                     #   `text_bbox` 含标题（渲染附图用）。
                     "tables": tables,
                     # ★ 填空横线：这一批只量化（界面提示「此处有 N 个空」），
                     #   插入文本需要字级坐标，见 `_pdf_fill_rules` 的说明。
                     "fill_rules": fill_rules,
                     "images": images}}


def _symbol_key(page: Any, xref: int, bbox: list[float]) -> str:
    """符号位图的指纹（`sha1(原始字节)`），用于分组与复用标注。

    ★ 为什么按 xref+页面取原始字节而不是渲染结果：这些位图是 1-bit
      `ImageMask`（抽出来是黑底 `mode=L`），**黑底白底不影响 sha1 的稳定性**
      —— 同一个 xref 抽出来永远一样。渲染结果反而会随 dpi 变。
    ★ 取不到就返回空串，由调用方把这一条当「无法分组」处理（不静默合并）。
    """
    import hashlib

    try:
        info = page.get_images(full=True)
        for row in info:
            if int(row[0]) != int(xref):
                continue
            pix = page.parent.extract_image(int(xref))
            raw = pix.get("image") or b""
            if raw:
                return hashlib.sha1(raw).hexdigest()  # noqa: S303
        return ""
    except Exception:  # noqa: BLE001
        return ""


def _inline_formula_text(raw: str) -> tuple[str, str]:
    """OCR 出来的一段文字 → `(可用文本, 拒绝原因)`。

    ★★ 为什么要形状闸门（L9 · 2026-11-02）：
      行内公式的位图只有 5×8 pt，放大到 900dpi 也只有几十像素高，
      OCR 认错是常态。把它当文字直接写进题干，等于往**命题规范的
      ground truth** 里掺脏数据 —— 而老师看不出来哪个字是 OCR 猜的。
      所以：像公式的才收，不像的**记原因拒绝**（不是静默丢弃）。

    判据（全部满足才收）：
      1. 非空、长度 ≤ `INLINE_FORMULA_MAX_LEN`（一行公式不会更长）；
      2. **不含汉字** —— 公式里出现汉字，多半是把旁边的题干文字裁进来了；
      3. 至少含一个公式字符（数字 / 拉丁字母 / 运算符）。
    ★ 不用「置信度阈值」：`score` 对 5pt 高的图没有区分力，拿它做闸门
      等于用噪声筛噪声。用**形状**筛，理由可复核。
    """
    text = (raw or "").strip()
    if not text:
        return "", "EMPTY"
    if len(text) > INLINE_FORMULA_MAX_LEN:
        return "", "TOO_LONG"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "", "HAS_CJK"
    if not re.search(r"[0-9A-Za-z=+\-×÷*/%±≈≤≥<>()[\]{}]", text):
        return "", "NO_FORMULA_CHAR"
    return text, ""


def _ocr_inline_formulas(doc: Any, small: list[dict[str, Any]],
                         *, symbol_dict: dict[str, str] | None = None
                         ) -> list[dict[str, Any]]:
    """行内**符号位图** → 文字（L9）。

    ★★ 实测结论先说（2026-11-02 · 批次 2688，15 张）：
      这批 5×8pt 的小图**不是公式**，是单个制图符号 —— 打开看是
      **φ（直径）** 那个字形（内在 45×69 px、15 张同尺寸）。
      用 RapidOCR 认它们的结果是 **13 张空、2 张猜成 '1' 和 'm'**。
      这不是参数没调好：RapidOCR 做的是**文字行**识别，
      单个被压到 5pt 的图形符号本来就不在它的能力范围内。
      所以这里**不假装能认**：认不出的记 `REJECTED/EMPTY` 并留证据。

    ★★ 因此每条都带 `symbol_key`（内在位图字节的 sha1）：
      同一个符号在一张卷子里会重复出现十几次、在别的卷子里还会再出现。
      按 key 分组后，老师**标注一次**（例如「这是 φ」）就能覆盖全部，
      这比逐张 OCR 猜要可靠得多。标注结果落在 `ingest_symbol` 表
      （`org + symbol_key` 唯一），下次导入通过 `symbol_dict` 直接命中，
      不再走 OCR —— 见 `symbols.load_dict()`。

    ★ 与配图**分开返回**：这些不是配图，不许进 `images`，
      否则「悬挂/一键拆分/裁剪」会去拆一个符号。
    """
    out: list[dict[str, Any]] = []
    if not small:
        return out
    from apps.ingest.pages import render_clip_png

    known = symbol_dict or {}
    for item in small:
        rec = {
            "page": item["page"],
            "bbox": item["bbox"],
            "placed_width": item["placed_width"],
            "placed_height": item["placed_height"],
            "symbol_key": item.get("symbol_key") or "",
            "text": "",
            "source": "OCR",
            "detail": "",
        }
        # ★★ 字典命中就**不调 OCR**：这个符号老师已经标过写法，
        #   再让模型猜一遍只可能猜错（实测 15 张里 2 张猜成 '1' 和 'm'），
        #   而且「标注一次全批复用」的意义就是把这一次调用省掉。
        hit = known.get(rec["symbol_key"] or "")
        if hit:
            rec["text"] = hit
            rec["source"] = "DICT"
            out.append(rec)
            continue
        try:
            png, _w, _h = render_clip_png(
                doc[item["page"] - 1], item["bbox"], dpi=INLINE_FORMULA_DPI)
        except Exception as exc:  # noqa: BLE001
            rec["source"] = "UNAVAILABLE"
            rec["detail"] = f"渲染失败：{exc}"
            out.append(rec)
            continue
        try:
            lines, _pages = _ocr_text_lines(png, page=item["page"])
        except ExtractError as exc:
            # ★ 引擎缺失是**环境问题**，不是这张图的问题：
            #   记一条就停，不要每张都刷同样的告警。
            rec["source"] = "UNAVAILABLE"
            rec["detail"] = f"{exc.code}: {exc.detail}"
            out.append(rec)
            break
        except Exception as exc:  # noqa: BLE001
            rec["source"] = "UNAVAILABLE"
            rec["detail"] = f"OCR 异常：{exc}"
            out.append(rec)
            continue
        text, why = _inline_formula_text("".join(lines))
        if not text:
            rec["source"] = "REJECTED"
            rec["detail"] = why
            out.append(rec)
            continue
        rec["text"] = text
        out.append(rec)
    return out


# ── 行内符号补字（P5 · 符号字典）────────────────────────────────
#
# ★★ 要解决的问题：行内符号（φ / ≤ / ▽）是**位图**，不在 PDF 文本层里，
#   所以题干读起来是「32H8」而不是「φ32H8」。老师标注过一次之后，
#   这些字要能补回题干 —— 否则「标注一次全批复用」只复用了一句提示。
#
# ★★ 为什么可以补、而 `lines` 仍然算 ground truth：位置不是猜的。
#   一个符号位图的 x 区间与这一行每个 span 的 x 区间都是**精确坐标**，
#   两者的相对关系只有三种：在某个 span 左侧、落在 span 内部、在所有
#   span 右侧。前两种之外，插入点是唯一确定的 —— 没有任何阈值可调。
#   落进 span 内部（读不出「在哪个字之间」）就**不插**，记一条
#   `SYMBOL_TEXT_UNPLACED` 让老师手工补。宁可少补，不许补错位置。


def _symbol_slot(spans: list[dict[str, Any]], x0: float, x1: float
                 ) -> tuple[int, bool]:
    """符号落在这一行的哪个 span **之前**。返回 `(下标, 是否可确定)`。

    ★ 判据是区间包含关系，不是距离阈值：
        · `x1 <= span.x0`：符号整体在这个 span 左边 → 插在它之前；
        · `x0 <  span.x1`：与这个 span 有重叠 → **读不出在哪个字之间**，
          返回 `(下标, False)`，调用方不许插；
        · 都不满足（符号在全部 span 右边）→ `(len(spans), True)`。
    """
    for k, sp in enumerate(spans):
        if x1 <= float(sp["x0"]):
            return k, True
        if x0 < float(sp["x1"]):
            return k, False
    return len(spans), True


def _symbol_line(page_start: int, page_end: int, cy: float,
                 line_bboxes: list[list[float]]) -> int:
    """在这一页的行里找**竖直区间包含 `cy`** 且**最矮**的那一行。

    ★ 为什么取最矮：一页里行的 bbox 可能互相包含（行内公式所在行常常
      与上下行有交叠）。取最矮的是「最小包含区间」，它唯一且不需要容差。
    ★ 找不到返回 -1 —— 说明这个符号不在任何一行里（例如压在图上），
      由调用方记「需人工补」，不硬塞进最近的一行。
    """
    best = -1
    best_h = 0.0
    for li in range(page_start, page_end):
        lb = line_bboxes[li]
        if lb[1] <= cy <= lb[3]:
            h = lb[3] - lb[1]
            if best < 0 or h < best_h:
                best, best_h = li, h
    return best


def _apply_symbol_text(
    *,
    lines: list[str],
    page_of: list[int],
    line_bboxes: list[list[float]],
    line_spans: list[list[dict[str, Any]]],
    runs: list[dict[str, Any]],
) -> tuple[int, list[dict[str, Any]]]:
    """把已标注的符号文本补回 `lines`。返回 `(补了几处, 补不进去的)`。

    ★★ 只处理 **`source == "DICT"`** 的 run（= 老师标注过的）。理由：
      OCR 通道那 2/15 条「认出来了」实测是把 φ 猜成 `1`/`m` —— 把它补进
      题干就是在命题规范的 ground truth 里掺一个看不出来的错字。
      认不出可以补，**猜错不能补**。OCR 结果仍留在 `formula_runs` 里
      当建议给人看（`placed=False`），一个字都不进题干。
    ★ 空文本的 run 同样不动（没什么可补）。
    ★ 同一行可能有多个符号：按 `slot` 归并后**一次性重建整行**，
      而不是逐个 `str.insert` —— 逐个插会在前面的插入改变后面的偏移后
      悄悄挪位（这正是「不报错的错」那一族）。
    """
    if not runs or not line_spans:
        return 0, []

    # ★ `placed` = 「这段文本真的补进了题干」。界面用它区分「已补字」与
    #   「认出来了但这道题要人工补」—— 两者长得一样，处理方式完全不同。
    for run in runs:
        run["placed"] = False
    runs = [r for r in runs
            if str(r.get("source") or "") == "DICT" and str(r.get("text") or "")]
    if not runs:
        return 0, []

    # 每页的行下标区间（`page_of` 与 `lines` 等长且按页连续）
    bounds: dict[int, list[int]] = {}
    for li, p in enumerate(page_of):
        b = bounds.setdefault(int(p), [li, li])
        b[1] = li

    #: 行下标 → {slot: [run...]}
    plan: dict[int, dict[int, list[dict[str, Any]]]] = {}
    unplaced: list[dict[str, Any]] = []
    for run in runs:
        text = str(run.get("text") or "")
        if not text:
            continue
        page = int(run.get("page") or 0)
        span = bounds.get(page)
        bbox = run.get("bbox") or [0, 0, 0, 0]
        if span is None:
            # 页号对不上（OCR 通道没有 span 表）：不猜，记「需人工补」
            unplaced.append(run)
            continue
        li = _symbol_line(span[0], span[1] + 1,
                          (float(bbox[1]) + float(bbox[3])) / 2.0, line_bboxes)
        if li < 0 or not line_spans[li]:
            unplaced.append(run)
            continue
        slot, ok = _symbol_slot(line_spans[li], float(bbox[0]), float(bbox[2]))
        if not ok:
            unplaced.append(run)
            continue
        plan.setdefault(li, {}).setdefault(slot, []).append(run)

    applied = 0
    for li, slots in plan.items():
        spans = line_spans[li]
        parts: list[str] = []
        for k, sp in enumerate(spans):
            for run in sorted(slots.get(k, []), key=lambda r: float(r["bbox"][0])):
                parts.append(str(run["text"]))
                run["placed"] = True
                applied += 1
            parts.append(str(sp["text"]))
        for run in sorted(slots.get(len(spans), []),
                          key=lambda r: float(r["bbox"][0])):
            parts.append(str(run["text"]))
            run["placed"] = True
            applied += 1
        new = "".join(parts).strip()
        if new:
            lines[li] = new
    return applied, unplaced


def _build_symbol_slots(
    *,
    lines: list[str],
    page_of: list[int],
    line_bboxes: list[list[float]],
    line_spans: list[list[dict[str, Any]]],
    runs: list[dict[str, Any]],
    anchor_chars: int = 10,
) -> tuple[list[dict[str, Any]], int]:
    """给**还没标注**的符号位图算「插入点定位」（E 组）。

    返回 `(slots, unlocatable)`。每条 slot 带：
      `{key, page, bbox, unit, before, after, char_offset, line_index, slot}`

    ★ 只对「需要标记」的符号生成：`source == "DICT"` 且 text 非空的已经
      在 `_apply_symbol_text` 里补进题干，不需要（也不该）再定位一次。
    ★ `before` / `after` 从**原始行文本**取（此时还没补字），是插入点左右
      各若干字符。改写时拿它们与当前文本逐字比对，位置变了就一个字不改
      —— 与 OCR 校对「过期建议 → 409」是同一族判据。
    ★ `unit` 恒为 `pt`：这里的 bbox 与 `line_bboxes` 都是 PDF 点。
      页级落库时 `persist_pages` 会换成 px 并改标 `unit`，两者不混用。
    ★ 位置读不出（不在任何行 / 落在 span 内部 / 锚全空）→ 不生成 slot，
      计 `unlocatable`。**不按比例估位置**：估出来会插到隔壁字之间，
      而且不报错 —— 题干是命题规范的 ground truth。
    """
    slots: list[dict[str, Any]] = []
    unlocatable = 0
    bounds: dict[int, list[int]] = {}
    for li, p in enumerate(page_of):
        b = bounds.setdefault(int(p), [li, li])
        b[1] = li

    for run in runs:
        if (str(run.get("source") or "") == "DICT"
                and str(run.get("text") or "")):
            continue
        key = str(run.get("symbol_key") or "")
        if not key:
            unlocatable += 1
            continue
        page = int(run.get("page") or 0)
        span = bounds.get(page)
        bbox = run.get("bbox") or [0, 0, 0, 0]
        if span is None:
            unlocatable += 1
            continue
        li = _symbol_line(span[0], span[1] + 1,
                          (float(bbox[1]) + float(bbox[3])) / 2.0,
                          line_bboxes)
        if li < 0 or not line_spans[li]:
            unlocatable += 1
            continue
        slot, ok = _symbol_slot(line_spans[li], float(bbox[0]),
                                float(bbox[2]))
        if not ok:
            unlocatable += 1
            continue
        char_offset = sum(
            len(str(sp["text"])) for sp in line_spans[li][:slot])
        line_text = lines[li]
        before = line_text[max(0, char_offset - anchor_chars):char_offset]
        after = line_text[char_offset:char_offset + anchor_chars]
        if not before and not after:
            unlocatable += 1
            continue
        slots.append({
            "key": key,
            "page": page,
            "bbox": [float(v) for v in bbox],
            "unit": "pt",
            "before": before,
            "after": after,
            "char_offset": char_offset,
            "line_index": li,
            "slot": slot,
        })
    return slots, unlocatable


def _pdf_images(doc: Any, *, small: list[dict[str, Any]] | None = None
                ) -> list[dict[str, Any]]:
    """抽取 PDF 里的内嵌图片（含位置），**按 bbox 渲染成白底 PNG**。

    ★ 只取**页面上的位图对象**（`get_image_info(xrefs=True)`）。
      矢量图（线条/箭头）不在其中 —— 那属于「视觉路径」，是二期的事。

    ★★ 2026-11-02（P0）：不再 `doc.extract_image(xref)` 取原始字节。
      原卷的内嵌图大量是 PDF 的 1-bit `ImageMask`（`colorspace=''`、
      `smask=0`、`bpc=1`），抽出来是 `mode=L` 且 **0=黑** 的图 →
      「裁剪预览背景是黑的」。批次 2688 全部 46 张都是这个形态。
      `_png_on_white()` 对它无效（没有 alpha），所以改吃**按 bbox 渲染**
      页面 —— 与手工裁剪 `crop_figure()` 走同一个 `render_clip_png()`。

    ★ 同一 xref 在页面上出现多次时，**每个位置单独渲染**：
      渲染结果各不相同（裁的是不同的位置），共用一个 asset 会把位置信息
      丢掉。这也顺带修掉「同一 asset 被同一题引用 4 次」的 trace 噪音。

    ★ 附带做了**放置尺寸过滤**（L9）：`bbox` 的宽或高 < `MIN_FIGURE_PT`
      直接不认。内嵌位图的内在像素尺寸与它在页面上的实际大小无关 ——
      2688 的「公差上下偏差」符号是 `45×69 px` 但只占 `5×8 pt`，
      旧的 `w<=64 and h<=64 and 重复>2` 守卫正好被它漏过去
      （h=69 > 64），于是公式被当成配图挂进选项。
    """
    out: list[dict[str, Any]] = []
    # ★ 延迟导入：`pages` 依赖 `extract.OCR_DPI`，模块级互引会成环。
    from apps.ingest.pages import FIGURE_CROP_DPI, render_clip_png

    for pageno, page in enumerate(doc, 1):
        try:
            infos = page.get_image_info(xrefs=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("读第 %s 页图片信息失败：%s", pageno, exc)
            continue
        for info in infos or []:
            xref = info.get("xref") or 0
            w = int(info.get("width") or 0)
            h = int(info.get("height") or 0)
            if not xref or w < MIN_IMAGE_PX or h < MIN_IMAGE_PX:
                continue
            bbox = [float(v) for v in (info.get("bbox") or (0, 0, 0, 0))]
            placed_w = max(0.0, bbox[2] - bbox[0])
            placed_h = max(0.0, bbox[3] - bbox[1])
            if min(placed_w, placed_h) < MIN_FIGURE_PT:
                # ★ 行内公式 / 项目符号 / 页码装饰：内在像素可能很大，
                #   但落在页面上的高度只有几个点。判据用**放置尺寸**，
                #   不用内在像素 —— 见 `MIN_FIGURE_PT` 的注释。
                # ★★ L9（2026-11-02）：不再**直接丢**。这些位图里有
                #   真内容（例如「i₂₁₄=C」这种下标公式），丢掉等于题干缺字。
                #   收进 `small`，由 `_ocr_inline_formulas()` 认成文字。
                #   这里只收集，不判断「是不是公式」—— 判断要在拿到
                #   OCR 文本之后（看形状），不是看尺寸猜。
                if small is not None:
                    small.append({
                        "page": pageno,
                        "bbox": bbox,
                        "xref": xref,
                        # ★ L9：按**内在位图**取指纹，不按位置。
                        #   同一个符号在一张卷子里出现十几次、在别的卷子里
                        #   还会再出现；按图元分组后，老师标注一次就够了。
                        #   取 sha1 而不是 phash：这类符号是 1-bit 黑字白底，
                        #   同一个字形渲染出来逐字节相同，不需要近似匹配。
                        "symbol_key": _symbol_key(page, xref, bbox),
                        "placed_width": placed_w,
                        "placed_height": placed_h,
                        "intrinsic_width": w,
                        "intrinsic_height": h,
                    })
                continue
            try:
                png, pw, ph = render_clip_png(
                    page, bbox, dpi=FIGURE_CROP_DPI)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "渲染配图失败 xref=%s bbox=%s：%s", xref, bbox, exc)
                continue
            out.append({
                "page": pageno,
                "y": bbox[1],
                "bbox": bbox,
                "xref": xref,
                "data": png,
                "ext": "png",
                "width": pw,
                "height": ph,
                # ★ 页面上的实际占位（pt）：界面「为什么挂在这」与
                #   单测都要能看出「这张图实际有多大」。
                "placed_width": placed_w,
                "placed_height": placed_h,
                "intrinsic_width": w,
                "intrinsic_height": h,
            })
    return out


# ── 矢量：表格识别（P2 · 2026-11-02）──────────────────────────────
#
# ★★ 为什么必须认矢量表格（2688 实测）：
#   附表 1/2/3 是**矢量画的表格**（线条 + 文本层），`get_image_info()`
#   一个都拿不到 —— 它们不是位图。于是：
#     ① 题干里留下了整张表的数据（「36 3 34.500 6 33.000 …」全部并进
#        第 35 题的题干，因为那些行没有题号）；
#     ② 老师在答题页看不到附表，而这道题（查表计算螺纹中径）**离不开表**。
#   ★ 判据只看「线条自己」：横线 + 竖线互相交叉成一簇 = 表格。
#     不按「有文字就叫表格」判 —— 正文也有文字。

#: 判定一条矢量是「水平/垂直线段」的厚度容差（pt）。
#: 表格线在 PDF 里是零厚度描边，偶尔带 0.5pt 的线宽。
RULE_TOL = 0.5
#: 表格网格的下限：至少几条横线、几条竖线。
TABLE_MIN_H_RULES = 2
TABLE_MIN_V_RULES = 2
#: 表格的最小面积（pt²）。低于它的「网格」多半是下划线/装饰框。
TABLE_MIN_AREA = 900.0
#: 两条线段算「连在一起」的端点间隙（pt）。
TABLE_JOIN_GAP = 4.0
#: 表格标题行在网格上方多远以内（pt）。
TABLE_TITLE_GAP = 40.0
#: 表格标题的起始词（「附表 1 …」「表 3 …」）。
_TABLE_TITLE_RE = re.compile(r"^\s*(附\s*)?表\s*\d*")


def _vector_rules(doc: Any) -> dict[int, dict[str, list[list[float]]]]:
    """逐页收集矢量**线段**（只有水平/垂直两种，其他形状不参与）。

    返回 `{页号: {"h": [[x0,y0,x1,y1], …], "v": [...]}}`。
    """
    out: dict[int, dict[str, list[list[float]]]] = {}
    for pageno, page in enumerate(doc, 1):
        try:
            drawings = page.get_drawings()
        except Exception as exc:  # noqa: BLE001
            # ★ 不静默：读不到矢量只影响表格识别，但必须留痕 ——
            #   否则「这页没有表格」与「这页读失败了」在结果上一样。
            logger.warning("读第 %s 页矢量失败：%s", pageno, exc)
            continue
        hs: list[list[float]] = []
        vs: list[list[float]] = []
        for d in drawings or []:
            r = d.get("rect")
            if r is None:
                continue
            # ★★ 这里**绝不能**用 `r.is_empty` 判空（2026-11-02 踩到）：
            #   PyMuPDF 的 `Rect.is_empty` 在 `x0 == x1` 或 `y0 == y1` 时为
            #   True —— 而表格线、填空横线**全都是零厚度**的，
            #   于是 `if r.is_empty: continue` 会把 100% 的表格线过滤掉，
            #   返回空列表且不报错（`_pdf_tables()` 于是永远 0 张表）。
            #   判据改用「宽/高各自的绝对长度」。
            w = abs(float(r.x1) - float(r.x0))
            h = abs(float(r.y1) - float(r.y0))
            if h <= RULE_TOL and w > RULE_TOL:
                hs.append([float(r.x0), float(r.y0), float(r.x1), float(r.y0)])
            elif w <= RULE_TOL and h > RULE_TOL:
                vs.append([float(r.x0), float(r.y0), float(r.x0), float(r.y1)])
        if hs or vs:
            out[pageno] = {"h": hs, "v": vs}
    return out


def _segments_touch(a: tuple[str, list[float]], b: tuple[str, list[float]],
                    gap: float) -> bool:
    """两条线段是否「连着」（相交或端点相距 ≤ gap）。"""
    ka, sa = a
    kb, sb = b
    if ka != kb:
        hz, vt = (sa, sb) if ka == "h" else (sb, sa)
        return (hz[0] - gap <= vt[0] <= hz[2] + gap
                and vt[1] - gap <= hz[1] <= vt[3] + gap)
    # 同向：按包围盒间隙判（两条平行的表格线通过竖线相连，不靠这个）
    dx = max(0.0, max(sa[0], sb[0]) - min(sa[2], sb[2]))
    dy = max(0.0, max(sa[1], sb[1]) - min(sa[3], sb[3]))
    return dx <= gap and dy <= gap


def _rule_clusters(
    segs: list[tuple[str, list[float]]], gap: float = TABLE_JOIN_GAP,
) -> list[list[tuple[str, list[float]]]]:
    """把相互连接的线段并成一簇（并查集）。"""
    n = len(segs)
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(n):
        for j in range(i + 1, n):
            if _segments_touch(segs[i], segs[j], gap):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    groups: dict[int, list[tuple[str, list[float]]]] = {}
    for i, seg in enumerate(segs):
        groups.setdefault(find(i), []).append(seg)
    return list(groups.values())


def _pdf_tables(doc: Any) -> list[dict[str, Any]]:
    """矢量表格 → `[{page, bbox, text_bbox, h_rules, v_rules}]`。

    `bbox` 是**网格**范围（判「这一行是不是表格数据」用）；
    `text_bbox` 再向上扩到标题行（渲染附图时要把「附表 1 …」带上，
    否则老师只看到一张没有表名的网格）。
    """
    out: list[dict[str, Any]] = []
    for page_no, rules in sorted(_vector_rules(doc).items()):
        segs = ([("h", s) for s in rules["h"]]
                + [("v", s) for s in rules["v"]])
        for cluster in _rule_clusters(segs):
            hs = [s for k, s in cluster if k == "h"]
            vs = [s for k, s in cluster if k == "v"]
            if len(hs) < TABLE_MIN_H_RULES or len(vs) < TABLE_MIN_V_RULES:
                continue
            xs = [s[0] for s in hs + vs] + [s[2] for s in hs + vs]
            ys = [s[1] for s in hs + vs] + [s[3] for s in hs + vs]
            box = [min(xs), min(ys), max(xs), max(ys)]
            if (box[2] - box[0]) * (box[3] - box[1]) < TABLE_MIN_AREA:
                continue
            out.append({
                "page": page_no,
                "bbox": box,
                "text_bbox": _table_title_box(doc[page_no - 1], box),
                "h_rules": len(hs),
                "v_rules": len(vs),
            })
    return out


def _table_title_box(page: Any, box: list[float]) -> list[float]:
    """把表格网格向上扩展到它自己的标题行（「附表 1 …」「表 3 …」）。

    ★ 横向也要扩：表标题往往比表格**宽**（「附表 1 梯形螺纹基本尺寸数值表」
      比表格的 127pt 宽一倍）。只扩 y 的话，标题行的中心点在横向落在
      表格外面，`_in_table()` 的「中心点在内」判据就抓不到它 ——
      表的数据剔干净了，表标题还留在题干里。
    ★ 找不到标题就原样返回 —— 不猜。有的表格（续表）本来就没有标题。
    """
    try:
        blocks = page.get_text("dict")["blocks"]
    except Exception:  # noqa: BLE001
        return list(box)
    best: list[float] | None = None
    for blk in blocks:
        if blk.get("type") != 0:
            continue
        bb = blk.get("bbox") or (0, 0, 0, 0)
        if bb[3] > box[1] + 2 or box[1] - bb[3] > TABLE_TITLE_GAP:
            continue
        text = " ".join(
            sp.get("text", "")
            for ln in blk.get("lines") or []
            for sp in ln.get("spans") or []
        ).strip()
        if not _TABLE_TITLE_RE.match(text):
            continue
        if best is None or bb[1] < best[1]:
            best = [float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])]
    if best is None:
        return list(box)
    return [
        min(box[0], best[0]), best[1] - 1.0,
        max(box[2], best[2]), box[3],
    ]


def _table_images(doc: Any, tables: list[dict[str, Any]]
                  ) -> list[dict[str, Any]]:
    """把表格渲染成图（与配图同一套字段），供「附表挂 STEM」。"""
    from apps.ingest.pages import FIGURE_CROP_DPI, render_clip_png

    out: list[dict[str, Any]] = []
    for idx, t in enumerate(tables):
        box = t.get("text_bbox") or t["bbox"]
        try:
            png, pw, ph = render_clip_png(
                doc[t["page"] - 1], box, dpi=FIGURE_CROP_DPI)
        except Exception as exc:  # noqa: BLE001
            logger.warning("渲染表格失败 page=%s bbox=%s：%s",
                           t["page"], box, exc)
            continue
        out.append({
            "page": t["page"],
            "y": box[1],
            "bbox": box,
            "xref": 0,
            "data": png,
            "ext": "png",
            "width": pw,
            "height": ph,
            # ★ 与位图区分：界面文案要说「附表」，不是「配图」。
            "kind": "TABLE",
            "table_index": idx,
            "placed_width": max(0.0, box[2] - box[0]),
            "placed_height": max(0.0, box[3] - box[1]),
            "intrinsic_width": pw,
            "intrinsic_height": ph,
        })
    return out


def _pdf_fill_rules(doc: Any, tables: list[dict[str, Any]]
                    ) -> list[dict[str, Any]]:
    """孤立短横线 → 填空位（**只量化，不改写文本**）。

    ★★ 为什么只量化不插字（2026-11-02 实测）：
      2688 第 5 页题组 8 个小题各有一条 41pt 的横线，那就是 `____`。
      文本层里没有下划线，所以题干变成「系统有 / 种传动比，」——
      **空位整段消失**，填空题无法判分。
      ★ 但「把横线插回哪个字符位置」需要字级坐标（PDF 只给了行框），
        硬插会把「10」变成「1____0」。这一批先把位置与长度量化出来，
        界面按「此处有 N 个空」提示，插字留给后续（需要 char 级 bbox）。
    """
    out: list[dict[str, Any]] = []
    for page_no, rules in sorted(_vector_rules(doc).items()):
        for seg in rules["h"]:
            width = seg[2] - seg[0]
            if width < MIN_FILL_RULE_PT or width > MAX_FILL_RULE_PT:
                continue
            # 落在任何表格网格里的横线是表格线，不是填空位
            if any(t["page"] == page_no and _box_contains(t["bbox"], seg)
                   for t in tables):
                continue
            out.append({"page": page_no, "bbox": seg, "width": width})
    return out


def _box_contains(box: list[float], seg: list[float]) -> bool:
    """线段是否落在盒子内（容 2pt，线在边框上算在内）。"""
    return (box[0] - 2 <= seg[0] <= box[2] + 2
            and box[1] - 2 <= seg[1] <= box[3] + 2)


def _extract_scanned_pdf(
    doc: Any, *, progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """扫描版 PDF：逐页渲染成图再 OCR。

    ★ 这是**唯一真正慢的抽取路径**（一页 A4@200dpi 约 20 秒），
      所以逐页回调放在这里：10 页扫描卷能让老师看到 1/10 → 10/10，
      而不是「读取文件 已处理 0」等到天荒地老。
      ★ 回调在**每页 OCR 完成之后**发，不预发 —— 预发等于报假进度。
    """
    lines: list[str] = []
    page_of: list[int] = []
    line_bboxes_px: list[list[float]] = []
    page_px: dict[int, list[int]] = {}
    total = int(doc.page_count or 0)
    for i, page in enumerate(doc, 1):
        pix = page.get_pixmap(dpi=OCR_DPI)
        img = pix.tobytes("png")
        page_lines, _, page_bboxes = _ocr_text_lines(
            img, page=i, with_bbox=True)
        page_px[i] = [int(pix.width), int(pix.height)]
        lines.extend(page_lines)
        page_of.extend([i] * len(page_lines))
        line_bboxes_px.extend(page_bboxes)
        _notify(progress_cb, i, total)

    if not lines:
        raise ExtractError(
            "OCR_EMPTY",
            f"这份 PDF 没有文本层，OCR 也没识别出文字（共 {doc.page_count} 页）；"
            f"请确认扫描清晰度与页面方向",
        )
    return {"lines": lines, "pages": doc.page_count,
            "meta": {"page_of": page_of, "kind": "PDF_SCANNED", "ocr": True,
                     "strategy_hint": "VISION",
                     "pages_count": doc.page_count,
                     # ★ 框选用的图 px 坐标（OCR_DPI=200 渲染出来的像素）。
                     #   不要塞进 `line_bboxes`：那个 key 是**PDF 点**，
                     #   两处单位不同，塞混了框会整体偏移且不报错。
                     "line_bboxes_px": line_bboxes_px,
                     "line_y_px": [b[1] for b in line_bboxes_px],
                     "page_px": page_px}}


# ══════════════════════════════════════════════════════════════
#  Excel（题目表）
# ══════════════════════════════════════════════════════════════


def build_excel_template() -> bytes:
    """生成标准题库导入 Excel 模板（含填写说明与 3 行示例）。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "题库导入模板"
    headers = [
        "题型", "题干", "选项A", "选项B", "选项C", "选项D",
        "答案", "解析", "难度", "知识点", "标签",
    ]
    ws.append(headers)
    head_fill = PatternFill("solid", fgColor="EEF2FF")
    head_font = Font(bold=True, color="1E293B")
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col_idx)
        c.fill = head_fill
        c.font = head_font

    ws.append([
        "单选/多选/判断/填空/简答/计算/作图/分析",
        "必填，支持 $LaTeX$ 公式",
        "选择题必填", "选择题必填", "选填", "选填",
        "单选填A；多选填AB；判断填对或错；填空多空用；隔开",
        "选填", "1-5（默认3）", "知识点名称（选填）", "逗号分隔（选填）",
    ])
    ws.append([
        "单选", "下列配合中，属于基孔制间隙配合的是（ ）。",
        "H7/f6", "H7/k6", "H7/s6", "K7/h6",
        "A", "f6 基本偏差为负值，处于零线下方。", "2", "", "配合,期中",
    ])
    ws.append([
        "判断", "表面粗糙度符号 Ra 的单位是毫米（mm）。",
        "", "", "", "",
        "错", "Ra 的单位是微米（μm）。", "1", "", "表面粗糙度",
    ])
    ws.append([
        "填空", "标准公差等级分为____个等级。",
        "", "", "", "",
        "20", "GB/T 1800 规定共 20 个等级。", "2", "", "公差",
    ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def inspect_xlsx(data: bytes) -> dict[str, Any]:
    """探查 Excel 表头与前 3 行样本，供前端列映射使用。"""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ExtractError("FILE_UNREADABLE", f"Excel 解析失败：{exc}") from exc
    ws = wb.active
    rows: list[list[str]] = []
    for row in ws.iter_rows(values_only=True):
        vals = [("" if v is None else str(v)).strip() for v in row]
        if any(vals):
            rows.append(vals)
        if len(rows) >= 5:
            break
    if not rows:
        raise ExtractError("EMPTY_DOCUMENT", "Excel 里没有读到任何内容")
    header = rows[0]
    guessed = _guess_columns([h.lower() for h in header]) or {}
    return {
        "headers": header,
        "sample_rows": rows[1:4],
        "guessed_map": guessed,
    }


def _extract_xlsx(
    data: bytes,
    *,
    column_map: dict[str, int] | None = None,
) -> dict[str, Any]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ExtractError("FILE_UNREADABLE",
                           f"Excel 解析失败：{exc}") from exc

    ws = wb.active
    rows: list[list[str]] = []
    for row in ws.iter_rows(values_only=True):
        vals = [("" if v is None else str(v)).strip() for v in row]
        if any(vals):
            rows.append(vals)

    if not rows:
        raise ExtractError("EMPTY_DOCUMENT", "Excel 里没有读到任何内容")

    header = [h.lower() for h in rows[0]]
    col = dict(column_map) if column_map and "stem" in column_map else _guess_columns(header)
    if col is None:
        raise ExtractError(
            "XLSX_NO_HEADER",
            "Excel 首行未识别出题目列；请包含「题干」列或使用列映射指定表头",
        )

    items: list[dict[str, Any]] = []
    for i, row in enumerate(rows[1:], 1):
        stem = _cell(row, col.get("stem"))
        if not stem or stem.startswith("必填，支持"):
            continue
        opts: list[dict[str, str]] = []
        for lbl, key in (("A", "opt_a"), ("B", "opt_b"), ("C", "opt_c"), ("D", "opt_d")):
            val = _cell(row, col.get(key))
            if val:
                opts.append({"label": lbl, "content": val})
        if not opts:
            opts = _split_options(_cell(row, col.get("options")))

        diff_raw = _cell(row, col.get("difficulty"))
        diff_val: int | None = None
        if diff_raw:
            try:
                d_int = int(float(diff_raw))
                if 1 <= d_int <= 5:
                    diff_val = d_int
            except ValueError:
                diff_val = None

        items.append({
            "seq": len(items) + 1,
            "stem_text": stem,
            "options": opts,
            "answer": _cell(row, col.get("answer")),
            "explanation": _cell(row, col.get("explanation")),
            "qtype": _cell(row, col.get("qtype")),
            "difficulty": diff_val,
            "knowledge_name": _cell(row, col.get("knowledge")),
            "tags_raw": _cell(row, col.get("tags")),
            "group_title": "",
            "warnings": [],
        })
    if not items:
        raise ExtractError("EMPTY_DOCUMENT", "Excel 里没有有效题目行")
    return {"lines": [], "pages": 1,
            "meta": {"kind": "XLSX", "items": items,
                     "page_of": [1] * len(items)}}


def _guess_columns(header: list[str]) -> dict[str, int] | None:
    """按表头猜列。★ 兼容单列选项与独立 4 列选项，猜不到返回 None。"""
    names = {
        "stem": ("题干", "题目", "试题", "stem", "question"),
        "options": ("选项", "options", "option"),
        "opt_a": ("选项a", "a选项", "option_a"),
        "opt_b": ("选项b", "b选项", "option_b"),
        "opt_c": ("选项c", "c选项", "option_c"),
        "opt_d": ("选项d", "d选项", "option_d"),
        "answer": ("答案", "answer"),
        "explanation": ("解析", "explanation", "analysis"),
        "qtype": ("题型", "type", "qtype"),
        "difficulty": ("难度", "difficulty"),
        "knowledge": ("知识点", "knowledge", "node"),
        "tags": ("标签", "tags", "tag"),
    }
    out: dict[str, int] = {}
    for key, words in names.items():
        for i, h in enumerate(header):
            if any(w in h for w in words):
                out[key] = i
                break
    return out if "stem" in out else None


def _cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return (row[idx] or "").strip()


def _split_options(raw: str) -> list[dict[str, str]]:
    """把 Excel 的「选项」列拆成 `[{label, content}]`。

    支持 `A.xxx B.xxx` / `A、xxx；B、xxx` / 换行分隔。
    """
    if not raw:
        return []
    s = raw.replace("\u3000", " ")
    parts = re.split(r"(?<![0-9A-Za-z])([A-Ha-h])\s*[.．、,]\s*", s)
    out: list[dict[str, str]] = []
    for i in range(1, len(parts) - 1, 2):
        label = parts[i].upper()
        content = parts[i + 1].strip(" ;；\n\t")
        if content:
            out.append({"label": label, "content": content})
    return out
