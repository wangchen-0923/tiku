"""主观题切图服务（21 文档任务一 · 2.3）。

★★ 这个模块只做一件事：**把答题区从整页校正图上裁下来**。

  它不做识别、不做评分、不碰状态机。切图是「给老师省一次找位置」，
  所以它的失败必须**可降级**——切不出来不影响阅卷（前端回退整页图 +
  按 `rect_json` 高亮），只记告警。

★★ 几何的单一事实源是答题卡的 `layout_json`（`apps/sheet/layout.py` 产出）：

    pages[i].subjective[]   {seq, x_mm, y_mm, w_mm, h_mm, sub_blocks[]}
    pages[i].essays[]       {seq, x_mm, y_mm, start_row, end_row,
                             cell_mm, cell_gap_mm, cols}
    pages[i].fill_blanks[]  {seq, lines:[{y_mm, blanks:[{x1_mm,x2_mm}]}]}

  ★ 这里**不重新算排版**。一旦重算，切图位置就会与实际印出来的卡
    差半个字——而这类偏差在界面上看起来像「图片没对齐」，实际是
    「老师批的不是那个人写的那一题」。

★★ 幂等键 `(scan_card, paper_item, part_index)`：

  · 同模板版本重复调用 → 跳过（不算失败，计入 `skipped`）
  · 模板版本变了 → 先删旧切图再生成（版式变了，旧坐标就是错的）
  · `force=True` → 无条件重建
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import transaction

from apps.common.constants import AssetKind
from apps.omr.models import ScanCard, SubjectiveCrop
from apps.sheet.constants import FILL_BOX_CROP_INSET_MM

logger = logging.getLogger(__name__)

#: 四周留白（mm）。★ 2mm 是「不把相邻题的笔迹框进来」与
#: 「不把本行末尾的字切掉」之间的折中，实测有效。
CROP_PAD_MM = 2.0

#: 填空题：从下划线（= 行 `y_mm`）往**上**取多高。
#:
#: ★★ 为什么单独给填空题一套纵向规则（作业板块优化 · 需求 6）：
#:
#:   `fill_blanks.lines[].y_mm` 是**画线的 y**，不是行的顶边。
#:   老师写字是压在线上、往上长；按「四周各 2mm」统一外扩，
#:   下边会多出 3.6mm 空白（够到下一行），上边只有 6.6mm
#:   （行距实测 8.30mm，距上一行的线只剩 1.7mm，上一行的字就被切进来）。
#:
#:   改成「下边贴线 + 上边按字高」后，切图恰好一行：
#:     bottom = y + 0.4   （线宽 0.5pt ≈ 0.18mm，不切线）
#:     top    = y - 7.6   （距上一行线 0.7mm，够容纳学生写满一行；
#:                          实测行距 8.30mm，再往上就会带上上一行的线）
#:
#:   ★ 6.0mm 试过：中职学生手写常超过 6mm，字顶会被切掉。
#:     7.6mm 是「装得下一个字」与「不串到上一行」之间的实测折中。
FILL_BLANK_ASCENT_MM = 7.6

#: 填空题：下划线**下方**留白。只为保住线本身，不框进下一行。
FILL_BLANK_DESCENT_MM = 0.4

#: 切图最小边长（px）。小于它说明坐标或资产尺寸有问题，记告警但不阻断。
CROP_MIN_PX = 80

#: 填空题的最小**高度**（px）。
#:
#: ★ 单行填空按「线下 0.4 + 线上 6.0」只有 6.4mm，300dpi 下 ≈ 76px，
#:   用 `CROP_MIN_PX` 判会每次都刷「切图过小」告警 —— 而它是正常几何。
#:   这里只判高度；宽度仍用 `CROP_MIN_PX`（太窄说明 x 坐标算错了）。
CROP_MIN_PX_FILL_BLANK = 40

#: 切图最大宽度（px）。超过则等比缩小——手机端看 300dpi 整宽图是浪费流量。
CROP_MAX_WIDTH = 2000

#: JPEG 质量
CROP_JPEG_QUALITY = 85

# ── 填空题书写越界自适应扩张（2026-11-20）────────────────────────
# 学生写字压着下划线往上长，常超出固定 7.6mm 的裁剪上沿。
# 这里在**按行切图**的基础上做「检测到触边 → 单侧定向扩张」：
# 只扩张被墨迹触碰的那一侧，且受相邻行中线**硬上限**约束——
# 多行填空行距本就按字高设计，向上扩多了会把上一行的答案框进来。
# 顶到上限仍切不住时，交给阅卷页「看整体」兜底（合并整道大题）。
#: 相对几何框最多扩张的量（mm）。单行/首尾行可向题干方向扩这么多。
FILL_INK_EXPAND_MAX_MM = 4.0
#: 下划线下方（向下）最多扩张的量（mm）。学生字往上写，向下留白有限。
FILL_INK_EXPAND_DOWN_MM = 1.5
#: 左右两侧最多扩张（mm）。防串到相邻空/相邻题。
FILL_INK_EXPAND_SIDE_MM = 1.5
#: 检测到墨迹后，墨迹外接框外再留的空白（mm）。
FILL_INK_PAD_MM = 0.8
#: 连通域最小面积（px²）。300dpi 一个字约 30×30=900，取小值滤噪点。
FILL_INK_MIN_AREA_PX = 60
#: 判定「触边」的最小越界像素：小于它视为二值化抖动，不扩。
FILL_INK_TOUCH_PX = 2

#: 客观题题型：这些不切图。
OBJECTIVE_TYPES: frozenset[str] = frozenset({
    "SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE",
})

#: 告警码（与 21 文档 2.3 一致）
W_NO_DISPLAY = "PAPER.CROP_NO_DISPLAY"
W_TOO_SMALL = "PAPER.CROP_TOO_SMALL"
W_NO_GEOMETRY = "PAPER.CROP_NO_GEOMETRY"


# ══════════════════════════════════════════════════════════════
#  几何：layout_json → 矩形（mm）
# ══════════════════════════════════════════════════════════════


def _clamp_rect(
    rect: dict[str, float], page_w: float, page_h: float, *,
    pad_x: float = CROP_PAD_MM, pad_y: float = CROP_PAD_MM,
) -> dict[str, float]:
    """把矩形夹进页面范围，并按 `pad_x` / `pad_y` 往外留白。

    ★ 横向与纵向的留白**分开传**：填空题的下边必须贴着自己的下划线
      （见 `FILL_BLANK_ASCENT_MM` 的说明），统一 2mm 会把下一行框进来。
    """
    x = float(rect["x_mm"]) - pad_x
    y = float(rect["y_mm"]) - pad_y
    w = float(rect["w_mm"]) + pad_x * 2
    h = float(rect["h_mm"]) + pad_y * 2

    x = max(0.0, min(x, page_w))
    y = max(0.0, min(y, page_h))
    w = max(0.0, min(w, page_w - x))
    h = max(0.0, min(h, page_h - y))
    return {
        "x_mm": round(x, 2), "y_mm": round(y, 2),
        "w_mm": round(w, 2), "h_mm": round(h, 2),
    }


def _rect_of_answer(block: dict[str, Any]) -> dict[str, float] | None:
    """解答题：整块矩形（含小题分区）。"""
    if "x_mm" not in block or "w_mm" not in block:
        return None
    if not block.get("w_mm") or not block.get("h_mm"):
        return None
    return {
        "x_mm": float(block["x_mm"]), "y_mm": float(block["y_mm"]),
        "w_mm": float(block["w_mm"]), "h_mm": float(block["h_mm"]),
    }


def _rect_of_essay_part(part: dict[str, Any]) -> dict[str, float] | None:
    """作文：一段（一页上的若干行方格）。

    ★ 高度必须按 `end_row - start_row + 1` 算，不能用 `total_chars`：
      跨页时每页只有一部分行，用总字数算会把整页都框进去。
    """
    rows = int(part.get("end_row", 0)) - int(part.get("start_row", 0)) + 1
    cell = float(part.get("cell_mm") or 0)
    gap = float(part.get("cell_gap_mm") or 0)
    cols = int(part.get("cols") or 0)
    if rows <= 0 or cell <= 0 or cols <= 0:
        return None
    width = cell * cols + gap * (cols - 1)
    return {
        "x_mm": float(part["x_mm"]), "y_mm": float(part["y_mm"]),
        "w_mm": width, "h_mm": rows * (cell + gap),
    }


def _inset_box_rect(seg: dict[str, Any]) -> dict[str, float] | None:
    """封闭小方框 → 直接裁切矩形（四边内缩，避免把印刷虚线框送进 AI）。

    ★ 有 box 就**不再做墨迹扩张**：box 的四边是排版时写死的确定坐标，
      比「检测出来的墨迹外接框」更可靠（87% 错误来自转录而非评分）。
    ★ 坐标不合法时显式报错，绝不退回下划线逻辑——那会悄悄切错位置。
    """
    box = seg.get("box")
    if not box:
        return None
    try:
        x = float(box["x_mm"])
        y = float(box["y_mm"])
        w = float(box["w_mm"])
        h = float(box["h_mm"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"填空 box 坐标非法：{box!r}") from exc
    inset = FILL_BOX_CROP_INSET_MM
    if w <= 2 * inset or h <= 2 * inset:
        raise ValueError(
            f"填空 box 太小（{w}×{h}mm），内缩 {inset}mm 后无有效面积")
    return {
        "x_mm": x + inset, "y_mm": y + inset,
        "w_mm": w - 2 * inset, "h_mm": h - 2 * inset,
    }


def _rects_of_fill_line(line: dict[str, Any]) -> list[dict[str, float]]:
    """一行里每个空的有效矩形：有 box 用 box，否则走老下划线几何。"""
    y = line.get("y_mm")
    rects: list[dict[str, float]] = []
    for seg in line.get("blanks") or []:
        r = _inset_box_rect(seg)
        if r is not None:
            rects.append(r)
            continue
        if y is None or seg.get("x1_mm") is None or seg.get("x2_mm") is None:
            continue
        x1, x2 = float(seg["x1_mm"]), float(seg["x2_mm"])
        top = float(y) - FILL_BLANK_ASCENT_MM
        rects.append({
            "x_mm": x1, "y_mm": top,
            "w_mm": x2 - x1,
            "h_mm": FILL_BLANK_ASCENT_MM + FILL_BLANK_DESCENT_MM,
        })
    return rects


def _union_rects(rects: list[dict[str, float]]) -> dict[str, float] | None:
    if not rects:
        return None
    xs1 = [r["x_mm"] for r in rects]
    ys1 = [r["y_mm"] for r in rects]
    xs2 = [r["x_mm"] + r["w_mm"] for r in rects]
    ys2 = [r["y_mm"] + r["h_mm"] for r in rects]
    return {
        "x_mm": min(xs1), "y_mm": min(ys1),
        "w_mm": max(xs2) - min(xs1), "h_mm": max(ys2) - min(ys1),
    }


def _line_has_box(line: dict[str, Any]) -> bool:
    return any(seg.get("box") for seg in (line.get("blanks") or []))


def _rect_of_fill_line(line: dict[str, Any]) -> dict[str, float] | None:
    """填空题：**单行**的外接矩形（纵向已含书写高度留白）。

    ★ 一行里的多个空是 `x1_mm/x2_mm`，行只有 `y_mm`（**下划线的 y**）。
      所以横向取 min(x1)/max(x2)，纵向从线下 0.4mm 到线上 7.6mm。

    ★★ 为什么按行切而不是整题一图（2026-10-21 决议）：
      一个大题下 (1)(2)(3) 共用一个 seq 时，整题一图会让老师
      无法逐空给分——而 `sections.py` 的 `blank_scores` 早就存了
      每空分值，数据层支持却被切图粒度卡住。
      按行切后，`part_index` = 行号，前端竖向拼接即可还原整题。

    ★ 这个矩形依赖真实行距：`layout` 的 `fill_line_spacing` 从 1.9 提到
      2.3 之后，相邻两行的切图区之间才有 2mm 以上的白带。
      行距若被老师调得过小，切图会切到上一行的笔迹——
      ★ 安全下限**由字号推导**，不是写死 1.6：
        本函数按 8.0mm 高切一行，两行之间还要留 2.0mm 白带，
        所以 line_h ≥ 10.0mm，即 ratio ≥ (10.0 - 1.6) / font_mm。
        见 `apps/sheet/layout.fill_line_ratio_min()`；排版侧行高低于本函数
        的 8.0mm 切图高时出 `FILL_LINE_OVERLAP` 告警，UI 输入框按同一公式
        夹紧。（1.6 只是绝对下限，10pt 下真正的安全下限是 2.39 倍。）
    """
    return _union_rects(_rects_of_fill_line(line))


def _rect_of_fill_blank(entry: dict[str, Any]) -> dict[str, float] | None:
    """填空题：该题**所有行**的外接矩形（单行时等价于单行矩形）。

    保留这个函数是为了「一行里有多个空」与「只有一行的题」两种情况
    ——它们切出来本来就是同一块，不需要拆 part。
    """
    rects: list[dict[str, float]] = []
    for line in entry.get("lines") or []:
        rects.extend(_rects_of_fill_line(line))
    return _union_rects(rects)


def blocks_for_page(
    layout: dict[str, Any], page_no: int,
) -> dict[int, list[dict[str, Any]]]:
    """该页的**全部主观题块**，按卷面题号归组。

    返回 `{seq: [{kind, rect, part_index, part_count, page_no}, ...]}`。

    ★ 三种块可能在**同一份卡的不同页**上，所以 `part_index` 按
      「该题在整份卡里的第几段」全局编号——前端按它排序即可拼回整题。
    """
    pages = layout.get("pages") or []
    if not 1 <= page_no <= len(pages):
        return {}
    page = pages[page_no - 1]

    # 先把整份卡的段数算出来（跨页作文要 part_count）
    counts: dict[int, int] = {}
    for pg in pages:
        for e in pg.get("essays") or []:
            counts[int(e.get("seq") or 0)] = counts.get(
                int(e.get("seq") or 0), 0) + 1

    out: dict[int, list[dict[str, Any]]] = {}

    for blk in page.get("subjective") or []:
        seq = int(blk.get("seq") or 0)
        rect = _rect_of_answer(blk)
        if seq and rect:
            out.setdefault(seq, []).append({
                "kind": SubjectiveCrop.KIND_ANSWER, "rect": rect,
                "part_index": 1, "part_count": 1, "page_no": page_no,
            })

    # 作文的段号要按全卡顺序数，所以从第 1 页重新走一遍
    essay_seen: dict[int, int] = {}
    for pno, pg in enumerate(pages, start=1):
        for e in pg.get("essays") or []:
            seq = int(e.get("seq") or 0)
            if not seq:
                continue
            essay_seen[seq] = essay_seen.get(seq, 0) + 1
            if pno != page_no:
                continue
            rect = _rect_of_essay_part(e)
            if rect:
                out.setdefault(seq, []).append({
                    "kind": SubjectiveCrop.KIND_ESSAY, "rect": rect,
                    "part_index": essay_seen[seq],
                    "part_count": counts.get(seq, 1),
                    "page_no": page_no,
                })

    # ★★ 同一道填空题的多个空可能被拆成**多个 entry**（一个空一个 entry，
    #   `seq` 相同）。这里按 seq 合成本页的行列表。
    #
    #   不合并会踩一个静默的数据错误：`part_index` 全是 1，
    #   `update_or_create(scan_card, paper_item, part_index)` 于是互相覆盖，
    #   最后只剩**最后一个空**的切图，前几个空在阅卷页根本看不到。
    fill_by_seq: dict[int, list[dict[str, Any]]] = {}
    for entry in page.get("fill_blanks") or []:
        seq = int(entry.get("seq") or 0)
        if not seq:
            continue
        fill_by_seq.setdefault(seq, []).extend(entry.get("lines") or [])

    # 跨页要正确编号：先统计全卡每道填空题共几行、本页之前已排了几行。
    # （作文的 part_index 也是这么算的，两者同一个语义。）
    fill_total: dict[int, int] = {}
    for pg in pages:
        for entry in pg.get("fill_blanks") or []:
            seq = int(entry.get("seq") or 0)
            if seq:
                fill_total[seq] = (fill_total.get(seq, 0)
                                   + len(entry.get("lines") or []))
    fill_before: dict[int, int] = {}
    for pno, pg in enumerate(pages, start=1):
        if pno >= page_no:
            break
        for entry in pg.get("fill_blanks") or []:
            seq = int(entry.get("seq") or 0)
            if seq:
                fill_before[seq] = (fill_before.get(seq, 0)
                                    + len(entry.get("lines") or []))

    # ★★ 全页物理行的下划线 y（跨 seq）。答题卡上「31/35/39」各是一道独立题
    #   却上下相邻，只按本 seq 算上限会漏掉跨题串扰，必须用全页行算。
    page_line_ys: list[float] = []
    for entry in page.get("fill_blanks") or []:
        for line in entry.get("lines") or []:
            if line.get("y_mm") is not None:
                page_line_ys.append(float(line["y_mm"]))

    for seq, lines in fill_by_seq.items():
        total = fill_total.get(seq, len(lines))
        base = fill_before.get(seq, 0)
        if len(lines) <= 1:
            # 只有一行（或一行里多个空）：切一块就够，不人为拆 part。
            rect = _rect_of_fill_blank({"lines": lines})
            if rect:
                line_y = float(lines[0].get("y_mm")) if lines else 0.0
                upper, lower = neighbor_limits_for_fill_y(
                    page_line_ys, line_y, rect)
                out.setdefault(seq, []).append({
                    "kind": SubjectiveCrop.KIND_FILL_BLANK, "rect": rect,
                    "part_index": base + 1, "part_count": max(total, 1),
                    "page_no": page_no,
                    "top_limit_mm": upper, "bottom_limit_mm": lower,
                    "from_box": any(_line_has_box(ln) for ln in lines),
                })
            continue
        # ★ 多行 → 一行一个 part。老师能逐空/逐行看，前端竖向拼接还原整题。
        for offset, line in enumerate(lines):
            rect = _rect_of_fill_line(line)
            if not rect:
                continue
            upper, lower = neighbor_limits_for_fill(lines, offset, rect)
            # 同 seq 的上限宽松时，用全页物理行上限再夹一次（防跨题串扰）
            page_upper, page_lower = neighbor_limits_for_fill_y(
                page_line_ys, float(line.get("y_mm") or 0), rect)
            if page_upper is not None:
                upper = page_upper if upper is None else min(upper, page_upper)
            if page_lower is not None:
                lower = page_lower if lower is None else min(lower, page_lower)
            out.setdefault(seq, []).append({
                "kind": SubjectiveCrop.KIND_FILL_BLANK, "rect": rect,
                "part_index": base + offset + 1,
                "part_count": max(total, len(lines)),
                "page_no": page_no,
                # ★ 自适应扩张的硬上限（mm），防串到相邻行答案
                "top_limit_mm": upper, "bottom_limit_mm": lower,
                "from_box": _line_has_box(line),
            })

    return out


def rect_to_pixels(
    rect: dict[str, float], *, page_w_mm: float, scale: float,
) -> tuple[int, int, int, int]:
    """mm 矩形 → 像素框 `(left, top, right, bottom)`。

    ★ `scale` 由**资产实测宽度 / 页面宽度**得出，不用固定 300dpi：
      手机拍的卡校正后可能不是 300dpi，写死会让切图整体偏移。

    ★ 越界要夹住（`rect_to_pixels` 是纯函数，不做 IO，
      方便单元测试穷举边界）。
    """
    x, y = float(rect["x_mm"]), float(rect["y_mm"])
    w, h = float(rect["w_mm"]), float(rect["h_mm"])
    left = int(round(x * scale))
    top = int(round(y * scale))
    right = int(round((x + w) * scale))
    bottom = int(round((y + h) * scale))
    if left < 0:
        left = 0
    if top < 0:
        top = 0
    if right < left:
        right = left
    if bottom < top:
        bottom = top
    return left, top, right, bottom


def detect_ink_bbox(
    image, box: tuple[int, int, int, int], *,
    min_area: int = FILL_INK_MIN_AREA_PX,
) -> tuple[int, int, int, int] | None:
    """在像素框里找**手写墨迹**的外接框 `(l,t,r,b)`（相对 image 的绝对坐标）。

    ★ 关键一步：先剔除印刷的下划线。下划线是一条横贯整行的长直线，
      若不当成背景去掉，连通域会把它和学生的字连成一片，
      外接框就恒等于整行——既无法判断「有没有触边」，也无法定向扩张。
      做法：Otsu 二值化 → 水平形态学开运算提取长横线 → 从墨迹里减掉。

    ★ 返回 `None`（没检测到墨迹）是完全正常的结果：学生这一行可能空着，
      此时调用方应保持原矩形，绝不"凭空扩张"。

    纯函数，不写库、不改 image。cv2/numpy 延迟导入，几何调用方不受影响。
    """
    import cv2

    left, top, right, bottom = box
    if right <= left or bottom <= top:
        return None
    crop = image.crop(box)
    gray = __import__("numpy").asarray(
        crop.convert("L") if crop.mode != "L" else crop)
    # 反二值：墨迹（深色）→ 255。Otsu 自动定阈值，适应深浅不同的扫描件。
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # 水平长线 = 下划线：核宽取框宽的 1/3（至少 15px），只吃得下横线。
    kw = max(15, int((right - left) / 3))
    horizontal = cv2.morphologyEx(
        bw, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1)),
    )
    ink = cv2.subtract(bw, horizontal)
    # 连通域过滤：只留面积够大的（排除噪点/纸面杂点，保留字）。
    n, labels, stats, _centers = cv2.connectedComponentsWithStats(ink, 8)
    # ★ 用字面量 4 而不是 cv2.CC_STAT_AREA：cv2 5.x 起移除了这些别名常量，
    #   统计列顺序（x,y,w,h,area）是 OpenCV 稳定契约，索引 4 即面积。
    keep = None
    for i in range(1, n):
        if int(stats[i, 4]) < min_area:
            continue
        mask = labels == i
        keep = mask if keep is None else (keep | mask)
    if keep is None:
        return None
    ys, xs = __import__("numpy").where(keep)
    if xs.size == 0:
        return None
    return (
        left + int(xs.min()), top + int(ys.min()),
        left + int(xs.max()) + 1, top + int(ys.max()) + 1,
    )


def expand_fill_rect_by_ink(
    rect: dict[str, float], ink: tuple[int, int, int, int] | None,
    *, box: tuple[int, int, int, int], scale: float,
    page_w_mm: float, page_h_mm: float,
    top_limit_mm: float | None = None,
    bottom_limit_mm: float | None = None,
) -> tuple[dict[str, float], dict[str, Any]]:
    """按墨迹外接框**单侧定向**扩张填空矩形，返回 `(新矩形, 元信息)`。

    ★ 只朝被墨迹触碰的边扩张：墨迹顶越界就扩上边、底越界就扩下边，
      左右同理。**绝不整体等比放大**——等比放大会横向串进相邻空，
      而"字顶被切"跟宽度毫无关系。这是对用户原始设想的关键修正。

    ★ 硬上限（`top_limit_mm` / `bottom_limit_mm`）来自相邻行的中线：
      多行填空向上扩过头会把上一行答案框进来，形成静默错分。
      传 `None` 表示该方向无相邻行（单行题/首尾行），用 `EXPAND_MAX_MM`。
      元信息里回传 `clamped` 标志，供日志与「看整体」提示使用。

    纯函数：不读图、不写库，便于用合成墨迹框做单元测试穷举边界。
    """
    meta: dict[str, Any] = {
        "ink": bool(ink), "expanded": False, "clamped": False,
        "sides": [],
    }
    if not ink:
        return dict(rect), meta

    left, top, right, bottom = box
    il, it, ir, ib = ink
    x0 = float(rect["x_mm"])
    y0 = float(rect["y_mm"])
    w = float(rect["w_mm"])
    h = float(rect["h_mm"])
    pad_mm = FILL_INK_PAD_MM
    touch_px = FILL_INK_TOUCH_PX

    new_l, new_t, new_r, new_b = x0, y0, x0 + w, y0 + h

    # 上：墨迹顶高于裁剪顶，且越界超过抖动阈值 → 向上扩
    if top - it > touch_px:
        cap = top_limit_mm if top_limit_mm is not None \
            else y0 - FILL_INK_EXPAND_MAX_MM
        want = it / scale - pad_mm
        new_t = max(cap, min(y0, want))
        if want < cap:
            meta["clamped"] = True
        meta["sides"].append("top")
    # 下：墨迹底低于裁剪底 → 向下扩（幅度受限）
    if ib - bottom > touch_px:
        cap = bottom_limit_mm if bottom_limit_mm is not None \
            else y0 + h + FILL_INK_EXPAND_DOWN_MM
        want = ib / scale + pad_mm
        new_b = min(cap, max(y0 + h, want))
        if want > cap:
            meta["clamped"] = True
        meta["sides"].append("bottom")
    # 左 / 右：幅度更小，防串到相邻空
    if left - il > touch_px:
        want = il / scale - pad_mm
        new_l = max(x0 - FILL_INK_EXPAND_SIDE_MM, min(x0, want))
        meta["sides"].append("left")
    if ir - right > touch_px:
        want = ir / scale + pad_mm
        new_r = min(x0 + w + FILL_INK_EXPAND_SIDE_MM, max(x0 + w, want))
        meta["sides"].append("right")

    # 夹进页面 + 保底尺寸（mm 与像素口径都要守）
    new_l = max(0.0, min(new_l, page_w_mm))
    new_r = max(new_l, min(new_r, page_w_mm))
    new_t = max(0.0, min(new_t, page_h_mm))
    new_b = max(new_t, min(new_b, page_h_mm))
    if new_r - new_l < 1.0:
        new_r = min(page_w_mm, new_l + 1.0)
    if new_b - new_t < 1.0:
        new_b = min(page_h_mm, new_t + 1.0)

    meta["expanded"] = bool(meta["sides"])
    return ({
        "x_mm": round(new_l, 2), "y_mm": round(new_t, 2),
        "w_mm": round(new_r - new_l, 2), "h_mm": round(new_b - new_t, 2),
    }, meta)


def neighbor_limits_for_fill(
    lines: list[dict[str, Any]], index: int, rect: dict[str, float],
) -> tuple[float | None, float | None]:
    """算某填空行的上下硬上限（mm）：相邻行下划线中点，防串到上一行答案。

    ★ 用相邻行**书写区顶**（下一行 y - ASCENT）与本行底的中点作为下界，
      用本行顶与上一行书写区底（上一行 y + DESCENT）的中点作为上界。
      首尾行返回 None，调用方改用 `EXPAND_MAX_MM`。

    ★★ 注意：这里只覆盖**同一个 seq** 的多行。答题卡上「第31、35、39题」
       往往各占一整行、是三个独立 seq，物理上却是相邻行——那种情况
       必须用 `neighbor_limits_for_fill_y(page_line_ys, ...)` 按全页物理行算，
       否则跨 seq 的相邻题会被误框进来。
    """
    y = float(lines[index].get("y_mm") or 0)
    top = float(rect["y_mm"])
    bottom = top + float(rect["h_mm"])
    upper: float | None = None
    lower: float | None = None
    if index > 0 and lines[index - 1].get("y_mm") is not None:
        prev_bottom = float(lines[index - 1]["y_mm"]) + FILL_BLANK_DESCENT_MM
        upper = (top + prev_bottom) / 2
    if index < len(lines) - 1 and lines[index + 1].get("y_mm") is not None:
        next_top = float(lines[index + 1]["y_mm"]) - FILL_BLANK_ASCENT_MM
        lower = (bottom + next_top) / 2
    return upper, lower


def neighbor_limits_for_fill_y(
    page_line_ys: list[float], line_y: float, rect: dict[str, float],
    *, tol_mm: float = 0.5,
) -> tuple[float | None, float | None]:
    """按**全页物理行**算上下硬上限（2026-11-20 跨 seq 修复）。

    ★★ 为什么必须有这个函数：`blocks_for_page` 按 `seq` 分组，而答题卡上
       一行常常对应一道独立题（seq31/35/39 各一行）。此时同一个 seq 只有
       一行，`neighbor_limits_for_fill` 返回 `(None, None)`，扩张就没有上限，
       会把上一道题的答案框进来——这在成绩单上完全看不出来。

    入参 `page_line_ys` 是本页所有 fill_blanks 行的下划线 `y_mm`（可重复，
    函数内部去重排序）；`line_y` 是当前行的下划线 y。用容差匹配，匹配不到
    就返回 `(None, None)`，由调用方按默认上限处理，绝不猜。
    """
    ordered = sorted(set(float(y) for y in page_line_ys))
    if not ordered:
        return None, None
    idx = min(range(len(ordered)), key=lambda i: abs(ordered[i] - float(line_y)))
    if abs(ordered[idx] - float(line_y)) > tol_mm:
        return None, None
    top = float(rect["y_mm"])
    bottom = top + float(rect["h_mm"])
    upper: float | None = None
    lower: float | None = None
    if idx > 0:
        prev_bottom = ordered[idx - 1] + FILL_BLANK_DESCENT_MM
        upper = (top + prev_bottom) / 2
    if idx < len(ordered) - 1:
        next_top = ordered[idx + 1] - FILL_BLANK_ASCENT_MM
        lower = (bottom + next_top) / 2
    return upper, lower


def ink_search_box(
    box: tuple[int, int, int, int], *, scale: float,
    page_w_mm: float, page_h_mm: float,
    top_limit_mm: float | None = None,
    bottom_limit_mm: float | None = None,
    image_size: tuple[int, int] | None = None,
) -> tuple[int, int, int, int]:
    """把裁切框扩成**墨迹检测窗**：向外扩到最大可扩张范围。

    ★★ 修复的死区（2026-11-20）：
       原来直接 `detect_ink_bbox(image, (left, top, right, bottom))`，
       只在裁切框**内部**找墨迹。学生越界写的字在框外，根本进不了检测窗，
       于是 `top - it > touch_px` 恒为假——「自适应扩张」永远不会触发。
       合成单测之所以能过，是因为测试直接把框外坐标喂给了扩张函数。

    检测窗的上/下边界取相邻行中线（若有）或固定 MAX_MM，左右各扩 SIDE_MM，
    再夹进页面与图像尺寸。这样既看得见越界字，又不会把相邻行的字算进来。
    """
    left, top, right, bottom = box
    y_top_mm = (top_limit_mm if top_limit_mm is not None
                else float(top) / scale - FILL_INK_EXPAND_MAX_MM)
    y_bot_mm = (bottom_limit_mm if bottom_limit_mm is not None
                else float(bottom) / scale + FILL_INK_EXPAND_DOWN_MM)
    x_left_mm = float(left) / scale - FILL_INK_EXPAND_SIDE_MM
    x_right_mm = float(right) / scale + FILL_INK_EXPAND_SIDE_MM
    sl = int(round(max(0.0, x_left_mm) * scale))
    st = int(round(max(0.0, y_top_mm) * scale))
    sr = int(round(min(page_w_mm, x_right_mm) * scale))
    sb = int(round(min(page_h_mm, y_bot_mm) * scale))
    if image_size:
        sr = min(sr, image_size[0])
        sb = min(sb, image_size[1])
    return (max(0, sl), max(0, st), max(sl, sr), max(st, sb))


# ══════════════════════════════════════════════════════════════
#  切图
# ══════════════════════════════════════════════════════════════


def _load_image(data: bytes):
    """解码为 PIL RGB 图。★ PIL 延迟导入：本模块的几何函数不依赖它。"""
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(data))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    return img


def _crop_bytes(image, box: tuple[int, int, int, int]) -> tuple[bytes, int, int]:
    """裁一块、必要时缩小、编码为 JPEG。返回 `(bytes, w, h)`。"""
    import io

    piece = image.crop(box)
    w, h = piece.size
    if w > CROP_MAX_WIDTH:
        ratio = CROP_MAX_WIDTH / float(w)
        piece = piece.resize(
            (CROP_MAX_WIDTH, max(1, int(round(h * ratio)))),
            resample=1,                      # Image.LANCZOS
        )
        w, h = piece.size
    buf = io.BytesIO()
    if piece.mode != "RGB":
        piece = piece.convert("RGB")
    piece.save(buf, format="JPEG", quality=CROP_JPEG_QUALITY, optimize=True)
    return buf.getvalue(), w, h


def _ensure_display(org_id: int, card: ScanCard) -> int | None:
    """确保有整页校正图。返回 asset_id；失败返回 None（记告警）。"""
    if card.display_asset_id:
        return card.display_asset_id
    if card.rectified_asset_id:
        return card.rectified_asset_id
    try:
        from apps.omr.services import ScanDisplayService

        ScanDisplayService.ensure_display_asset(org_id, card.id)
        card.refresh_from_db(fields=["display_asset", "rectified_asset"])
    except Exception as exc:      # noqa: BLE001 —— 切图是降级功能，不许抛
        logger.warning(
            "%s 卡 %s 无法生成整页校正图：%s", W_NO_DISPLAY, card.id, exc)
        return None
    return card.display_asset_id or card.rectified_asset_id


def _subjective_items(org_id: int, assignment_id: int) -> dict[int, Any]:
    """该任务的**主观题**卷面题：`{seq: PaperItem}`。"""
    from apps.assignment.models import Assignment
    from apps.paper.models import PaperItem

    a = Assignment.objects.for_org(org_id).filter(
        pk=assignment_id).only("paper_id").first()
    if a is None:
        return {}
    rows = (
        PaperItem.objects.for_org(org_id)
        .filter(paper_id=a.paper_id)
        .select_related("question")
        .order_by("seq")
    )
    return {
        int(it.seq): it for it in rows
        if str(it.question.type or "") not in OBJECTIVE_TYPES
    }


def clear_crops_for_card(org_id: int, card_id: int, *, keep_assets: bool = True) -> int:
    """删掉一张卡的全部切图记录（重新识别时先清）。

    ★ 默认**不删资产**：切图 Asset 可能已被导出包引用，
      且删除要走 `MediaService.delete_asset` 的引用计数。
      这里只解除绑定关系，垃圾回收交给媒体清理任务。
    """
    n = SubjectiveCrop.objects.for_org(org_id).filter(scan_card_id=card_id).delete()
    return int(n[0]) if isinstance(n, tuple) else int(n)


def generate_crops_for_card(
    org_id: int,
    card_id: int,
    *,
    force: bool = False,
    write_when_missing_student: bool = False,
) -> list[SubjectiveCrop]:
    """为一张卡生成主观题切图。

    返回**本次实际生成/更新**的切图列表。无图、无布局、无主观题、
    学生未归属时返回空列表（不抛错——切图缺失是允许的状态）。

    ★ 学生未归属时默认**不生成**：切图按学生聚合展示，
      没有学生就无处可放；等到复核指定学生后再生成（`review_card` 会调）。
    """
    card = (
        ScanCard.objects.for_org(org_id)
        .filter(pk=card_id)
        .select_related("sheet_template", "assignment")
        .first()
    )
    if card is None:
        return []
    if card.status == "VOID":
        return []
    if not card.student_id and not write_when_missing_student:
        return []

    layout = (card.sheet_template.layout_json or {}) if card.sheet_template_id else {}
    if not layout.get("pages"):
        logger.warning("%s 卡 %s 的模板没有展开坐标", W_NO_GEOMETRY, card.id)
        return []

    page_no = int(card.page_no or 1)
    blocks = blocks_for_page(layout, page_no)
    if not blocks:
        return []

    items = _subjective_items(org_id, card.assignment_id)
    if not items:
        return []

    display_id = _ensure_display(org_id, card)
    if not display_id:
        return []

    from apps.media.models import Asset
    from apps.media.services import MediaService

    asset = Asset.objects.for_org(org_id).filter(pk=display_id).first()
    if asset is None or not asset.width:
        logger.warning("%s 卡 %s 的展示图缺少尺寸元数据", W_NO_DISPLAY, card.id)
        return []

    page_w_mm = float(layout.get("page_width_mm") or 210.0)
    page_h_mm = float(layout.get("page_height_mm") or 297.0)
    scale = float(asset.width) / page_w_mm if page_w_mm else 0.0
    if scale <= 0:
        return []

    existing = {
        (c.paper_item_id, c.part_index): c
        for c in SubjectiveCrop.objects.for_org(org_id).filter(scan_card_id=card.id)
    }

    # ★ 只在有活要干时才读整页图（45 人 × 5 题 ≈ 45 次读盘）
    image = None
    out: list[SubjectiveCrop] = []

    for seq, parts in blocks.items():
        item = items.get(seq)
        if item is None:
            # 卡上有块、卷面没有这道主观题：模板与试卷不匹配，跳过
            continue
        # ★★ 段数变化必须重切，即使 `template_version` 没变。
        #   2026-10-21 起填空题由「整题一图」改为「一行一段」：
        #   同一道题的旧记录 part_count=1、新方案 part_count=3。
        #   若只按 template_version 判断复用，会得到「第 1 段是整题图、
        #   第 2/3 段是行图」的混合结果，老师在阅卷页看到的是错位的三段。
        new_count = int(parts[0]["part_count"]) if parts else 1
        old_counts = {
            int(c.part_count or 1)
            for (pid, _pi), c in existing.items() if pid == item.id
        }
        force_item = force or bool(old_counts and new_count not in old_counts)
        for part in parts:
            key = (item.id, int(part["part_index"]))
            old = existing.get(key)
            if old is not None and not force_item \
                    and int(old.template_version) == int(card.template_version):
                continue
            # ★ 填空题的纵向留白已在 `_rect_of_fill_line` /
            #   `_rect_of_fill_blank` 里算好（下边贴线 / 上边一个字高），
            #   这里不能再加 2mm。
            pad_y = (0.0 if part["kind"] == SubjectiveCrop.KIND_FILL_BLANK
                     else CROP_PAD_MM)
            rect = _clamp_rect(
                part["rect"], page_w_mm, page_h_mm, pad_y=pad_y)
            if rect["w_mm"] <= 0 or rect["h_mm"] <= 0:
                continue

            if image is None:
                data = MediaService.read_bytes(org_id=org_id, asset_id=display_id)
                image = _load_image(data)

            left, top, right, bottom = rect_to_pixels(
                rect, page_w_mm=page_w_mm, scale=scale)
            right = min(right, image.size[0])
            bottom = min(bottom, image.size[1])

            # ★★ 填空题书写越界自适应扩张（2026-11-20）：
            #   在固定几何框里检测手写墨迹，只对被触碰的边定向扩张，
            #   受相邻行中线硬上限约束。检测/扩张都是纯函数，失败就保持原矩形
            #   （切图是降级功能，绝不让一次 cv2 异常阻断整张卡的切图）。
            #: ★ P0.5 封闭方框：坐标是排版写死的，直接裁，不再猜墨迹边界。
            if part.get("from_box"):
                ink_meta = {"ink": False, "box": True}
            else:
                ink_meta = None
            if (part["kind"] == SubjectiveCrop.KIND_FILL_BLANK
                    and not part.get("from_box")):
                try:
                    # ★★ 检测窗必须扩到裁切框外（否则越界字看不见，
                    #   扩张永远不触发）；上/下界取相邻行中线，防串答案。
                    search_box = ink_search_box(
                        (left, top, right, bottom),
                        scale=scale, page_w_mm=page_w_mm, page_h_mm=page_h_mm,
                        top_limit_mm=part.get("top_limit_mm"),
                        bottom_limit_mm=part.get("bottom_limit_mm"),
                        image_size=image.size,
                    )
                    ink = detect_ink_bbox(image, search_box)
                    expanded, ink_meta = expand_fill_rect_by_ink(
                        rect, ink,
                        box=(left, top, right, bottom), scale=scale,
                        page_w_mm=page_w_mm, page_h_mm=page_h_mm,
                        top_limit_mm=part.get("top_limit_mm"),
                        bottom_limit_mm=part.get("bottom_limit_mm"),
                    )
                    if ink_meta.get("expanded"):
                        rect = expanded
                        left, top, right, bottom = rect_to_pixels(
                            rect, page_w_mm=page_w_mm, scale=scale)
                        right = min(right, image.size[0])
                        bottom = min(bottom, image.size[1])
                        logger.info(
                            "卡 %s 第 %s 题第 %s 段书写越界，扩张方向=%s%s",
                            card.id, seq, part["part_index"],
                            ",".join(ink_meta["sides"]),
                            "（已顶到相邻行上限）" if ink_meta["clamped"] else "",
                        )
                except Exception as exc:      # noqa: BLE001 —— 降级，不阻断
                    logger.warning(
                        "%s 卡 %s 第 %s 题墨迹检测失败，用原矩形：%s",
                        W_TOO_SMALL, card.id, seq, exc)
                    ink_meta = None
            min_h = (CROP_MIN_PX_FILL_BLANK
                     if part["kind"] == SubjectiveCrop.KIND_FILL_BLANK
                     else CROP_MIN_PX)
            if right - left < CROP_MIN_PX or bottom - top < min_h:
                logger.warning(
                    "%s 卡 %s 第 %s 题切图仅 %sx%s px（矩形 %s）",
                    W_TOO_SMALL, card.id, seq,
                    right - left, bottom - top, rect,
                )

            jpg, w, h = _crop_bytes(image, (left, top, right, bottom))
            new_asset = MediaService.upload_directly(
                org_id=org_id, kind=AssetKind.SUBJECTIVE_CROP,
                filename=(f"card-{card.id}-q{seq}-p{part['page_no']}"
                          f"-{part['part_index']}.jpg"),
                data=jpg, mime="image/jpeg", width=w, height=h,
            )
            with transaction.atomic():
                obj, _created = SubjectiveCrop.objects.update_or_create(
                    scan_card_id=card.id,
                    paper_item_id=item.id,
                    part_index=int(part["part_index"]),
                    defaults={
                        "org_id": org_id,
                        "assignment_id": card.assignment_id,
                        "student_id": card.student_id,
                        "sheet_seq": seq,
                        "kind": part["kind"],
                        "page_no": int(part["page_no"]),
                        "part_count": int(part["part_count"]),
                        # `rect_json` 仍以 x/y/w/h 为主键供前端高亮；
                        # `_ink` 是诊断元信息（是否被扩/方向/是否触上限），
                        # 前端 rectStyle 只读四个 mm 键，多一个命名空间键不影响。
                        "rect_json": {
                            **rect,
                            "_ink": ink_meta or {"ink": False},
                        },
                        "asset_id": new_asset.id,
                        "template_version": int(card.template_version),
                    },
                )
            out.append(obj)

    return out


def ensure_crops_for_student_item(
    org_id: int, assignment_id: int, student_id: int, paper_item_id: int,
) -> list[SubjectiveCrop]:
    """阅卷接口的**按需补切图**：缺就现生成。

    ★ 为什么阅卷时要兜：历史卡没跑过 `backfill`，或者复核后才指定学生。
      老师点开一道题发现「没有切图」，不该让他去跑命令行。
    """
    have = list(
        SubjectiveCrop.objects.for_org(org_id).filter(
            assignment_id=assignment_id, student_id=student_id,
            paper_item_id=paper_item_id, asset__isnull=False,
        )
    )
    if have:
        return sorted(have, key=lambda c: (c.page_no, c.part_index))

    cards = list(
        ScanCard.objects.for_org(org_id).filter(
            assignment_id=assignment_id, student_id=student_id,
        ).exclude(status="VOID").order_by("page_no", "id")
    )
    for card in cards:
        generate_crops_for_card(org_id, card.id)
    return sorted(
        SubjectiveCrop.objects.for_org(org_id).filter(
            assignment_id=assignment_id, student_id=student_id,
            paper_item_id=paper_item_id, asset__isnull=False,
        ),
        key=lambda c: (c.page_no, c.part_index),
    )


def generate_crops_for_assignment(
    org_id: int, assignment_id: int, *, limit: int = 0, force: bool = False,
) -> dict[str, int]:
    """批量生成（backfill 命令与演示脚本用）。"""
    qs = (
        ScanCard.objects.for_org(org_id)
        .filter(assignment_id=assignment_id, student__isnull=False)
        .exclude(status="VOID")
        .order_by("id")
    )
    if limit:
        qs = qs[:limit]
    ok = fail = skipped = created = 0
    for card in qs:
        try:
            rows = generate_crops_for_card(
                org_id, card.id, force=force, write_when_missing_student=False)
            if rows:
                ok += 1
                created += len(rows)
            else:
                skipped += 1
        except Exception as exc:      # noqa: BLE001 —— 单卡失败不拖垮整批
            logger.warning("生成切图失败 card=%s: %s", card.id, exc)
            fail += 1
    return {"cards_ok": ok, "cards_failed": fail,
            "cards_skipped": skipped, "crops": created}
