"""座位表导出（CSV / PDF）。

★★ 两个格式、两种版式，**互不替代**：

    版式 style   podium（讲台版·只印姓名）/ exam（考场版·含学号座号）
    格式 format  csv（数据表）/ pdf（贴墙上的图）

  ★ 第一版曾把「CSV」塞进版式三选一 —— 等于问「CSV 要横版还是竖版」。
    现在两者正交：CSV 也有两种列集合，PDF 也有两种排版，
    所以 `style` 在两种格式下都**真的有用**，不是一个被忽略的参数。

★★ `blank=1`（打印空位）必须是默认：不印空位，贴到讲台上整排会左移，
  座位全错 —— 而且错得「看起来很整齐」，没人会怀疑。

★★ 地址与顺序**不在这里算**：入参是 `SeatmapSelector.payload()` 的结果。
  导出另算一遍就是第二套地址算法，迟早与屏幕上的不一致。
"""

from __future__ import annotations

import csv
import io
from datetime import date
from typing import Any

from apps.common.exceptions import ErrorCode, ZfError

#: 文件名里不能出现的字符（`Content-Disposition` 会被引号截断）
_UNSAFE = set('/\\:*?"<>|')

#: 两种版式的 CSV 列。
_CSV_HEADERS = {
    "podium": ["排", "列", "姓名"],
    "exam": ["排", "列", "桌", "桌内序号", "座位地址", "姓名", "学号",
             "座号", "状态", "已绑账号"],
}


def safe_filename(classroom_name: str, ext: str, *, today: date | None = None) -> str:
    """`机械制造1班-座位表-20261106.pdf`。"""
    name = "".join("_" if ch in _UNSAFE else ch for ch in (classroom_name or "班级"))
    stamp = (today or date.today()).strftime("%Y%m%d")
    return f"{name.strip() or '班级'}-座位表-{stamp}.{ext}"


def _rows(payload: dict, blank: bool) -> list[dict[str, Any]]:
    """按**渲染顺序**铺开整张表：网格 → 讲台两侧。空位也占一行。"""
    seats = {s["slot"]: s for s in payload.get("seats", [])}
    out: list[dict[str, Any]] = []
    for slot in payload.get("slots", []):
        if slot["kind"] != "GRID":
            continue
        seat = seats.get(slot["key"])
        if seat is None and not blank:
            continue
        out.append({"slot": slot, "student": seat["student"] if seat else None})
    for slot in payload.get("slots", []):
        if slot["kind"] != "SIDE":
            continue
        seat = seats.get(slot["key"])
        if seat is None and not blank:
            continue
        out.append({"slot": slot, "student": seat["student"] if seat else None})
    return out


# ══════════════════════════════════════════════════════════════
#  CSV
# ══════════════════════════════════════════════════════════════


def build_csv(payload: dict, *, style: str = "podium", blank: bool = True
              ) -> tuple[str, str]:
    """返回 `(文件名, 文本)`。文本带 BOM（与 `analytics` 导出同契约）。"""
    style = "exam" if style == "exam" else "podium"
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(_CSV_HEADERS[style])

    for row in _rows(payload, blank):
        slot, stu = row["slot"], row["student"]
        is_side = slot["kind"] == "SIDE"
        head = ["讲台左" if slot.get("side") == "L" else "讲台右", "", ] \
            if is_side else [slot["row"], slot["col"]]
        if style == "podium":
            w.writerow(head + [stu["display_name"] if stu else "空位"])
            continue

        w.writerow(head + [
            "—" if is_side else slot["group"] + 1,
            slot["index"] + 1,
            slot["key"],
            stu["display_name"] if stu else "",
            stu["student_no"] if stu else "",
            stu["seat_no"] if stu and stu.get("seat_no") else "",
            "在读" if stu else "空位",
            ("是" if stu.get("is_bound") else "否") if stu else "",
        ])

    name = payload["classroom"]["name"]
    return safe_filename(name, "csv"), "\ufeff" + buf.getvalue()


# ══════════════════════════════════════════════════════════════
#  PDF
# ══════════════════════════════════════════════════════════════


def build_pdf(payload: dict, *, style: str = "podium", blank: bool = True
              ) -> tuple[str, bytes]:
    """A4 横向、一页装完（≤60 座）。讲台条每页都画。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdf_canvas

    from apps.paper.textutil import register_cjk_font

    font = register_cjk_font()
    if not font:
        # ★ 绝不静默降级成 Helvetica —— 那会产出满页黑方块。
        raise ZfError(
            ErrorCode.COMMON_INTERNAL_ERROR,
            detail="服务器缺少中文字体，无法生成 PDF，请改用 CSV 导出",
        )

    layout = payload["layout"]
    rows, lanes = int(layout["rows"]), int(layout["groups"]) * int(layout["per"])
    per, groups = int(layout["per"]), int(layout["groups"])
    seats = {s["slot"]: s["student"] for s in payload.get("seats", [])}
    exam = style == "exam"

    page_w, page_h = landscape(A4)
    margin = 12 * mm
    buf = io.BytesIO()
    c = pdf_canvas.Canvas(buf, pagesize=(page_w, page_h))
    c.setTitle(f"{payload['classroom']['name']} 座位表")

    ink = colors.HexColor("#111827")
    dim = colors.HexColor("#6b7280")
    line = colors.HexColor("#9aa3ad")
    solid_fill = colors.HexColor("#EEF2FF")   # 已排座：极浅蓝底
    empty_fill = colors.white

    # ── 标题 ──
    y = page_h - margin - 6 * mm
    c.setFillColor(ink)
    c.setFont(font, 16)
    c.drawCentredString(page_w / 2, y, payload["classroom"]["name"])
    y -= 5 * mm
    c.setFont(font, 9.5)
    c.setFillColor(dim)
    sub = f"{payload['classroom'].get('academic_year') or ''} · " \
          f"{'考场版' if exam else '讲台版'} · 在册 {payload['summary']['active']} 人"
    c.drawCentredString(page_w / 2, y, sub)

    # ── 讲台条（宽度 = 讲桌 + 两侧座位，居中）──
    y -= 8 * mm
    strip_h = 8 * mm
    strip_w = (page_w - 2 * margin) * 0.42
    x0 = (page_w - strip_w) / 2
    c.setStrokeColor(line)
    c.setDash(3, 2)
    c.setLineWidth(0.8)
    c.rect(x0, y - strip_h, strip_w, strip_h)
    c.setDash()
    c.setFillColor(dim)
    c.setFont(font, 11)
    c.drawCentredString(page_w / 2, y - strip_h + 2.4 * mm, "讲　台")

    # ── 两侧座位（印在讲台条两端外侧）──
    side_w = 12 * mm
    for side, count in (("L", int(layout["side"]["l"])), ("R", int(layout["side"]["r"]))):
        for i in range(count):
            key = f"{side}{i}"
            if side == "L":
                sx = x0 - (i + 1) * side_w - 2 * mm * i
            else:
                sx = x0 + strip_w + i * (side_w + 2 * mm) + 2 * mm
            _cell(c, sx, y - strip_h, side_w, strip_h, seats.get(key),
                  font, ink, dim, line, solid_fill, empty_fill,
                  exam=exam, blank=blank, small=True)

    # ── 座位网格 ──
    y -= strip_h + 6 * mm
    avail_w = page_w - 2 * margin
    gap = 4 * mm
    cell_w = (avail_w - (groups - 1) * gap) / lanes
    avail_h = y - margin - 10 * mm          # 留出页脚
    # ★ 撑满可用高度（上限 32mm）：固定 18mm 时一间 5 排教室只用掉上半页，
    #   下半页空白 —— 贴到墙上字太小，反而看不清。
    cell_h = min(32 * mm, avail_h / rows)
    top = y - max(0.0, (avail_h - cell_h * rows) / 2)

    for r in range(rows):
        for g in range(groups):
            dx = margin + g * (per * cell_w + gap)
            desk_top = top - r * cell_h
            # 座位底色（不描边）——描边交给桌容器，这样「一张桌」看得出来
            for i in range(per):
                key = f"{r + 1}-{g * per + i + 1}"
                _cell(c, dx + i * cell_w, desk_top - cell_h, cell_w, cell_h,
                      seats.get(key), font, ink, dim, line,
                      solid_fill, empty_fill, exam=exam, blank=blank, outline=False)
            # 桌容器：一张桌一个边框，里面 per 个座位用细分隔线（这才是物理单元）
            c.setStrokeColor(line)
            c.setLineWidth(0.8)
            c.rect(dx, desk_top - cell_h, per * cell_w, cell_h, stroke=1, fill=0)
            c.setLineWidth(0.4)
            for i in range(1, per):
                c.line(dx + i * cell_w, desk_top - cell_h, dx + i * cell_w, desk_top)

    # ── 页脚 ──
    c.setFillColor(dim)
    c.setFont(font, 8)
    c.drawString(margin, margin - 2 * mm,
                 f"{payload['classroom']['name']} · "
                 f"{payload['classroom'].get('academic_year') or ''}")
    c.drawRightString(page_w - margin, margin - 2 * mm, "第 1 / 1 页")

    c.showPage()
    c.save()
    return safe_filename(payload["classroom"]["name"], "pdf"), buf.getvalue()


def _cell(c, x, y, w, h, stu, font, ink, dim, line,
          solid_fill, empty_fill, *, exam: bool, blank: bool,
          small: bool = False, outline: bool = True):
    """画一个座位。空位用虚线白底 + 「空」。

    `outline=False` 时只铺底色、不描边 —— 网格里由**桌容器**描边，
    这样「一张桌 = 一个框、里面 2 个人」才看得出来（与界面同一套语义）。
    """
    from reportlab.lib.units import mm

    if stu is None:
        if not blank:
            return
        c.setFillColor(empty_fill)
        c.setStrokeColor(line)
        c.setLineWidth(0.5)
        if outline:
            c.setDash(2, 2)
            c.rect(x, y, w, h, stroke=1, fill=1)
            c.setDash()
        else:
            c.rect(x, y, w, h, stroke=0, fill=1)
        c.setFillColor(dim)
        c.setFont(font, 7.5)
        c.drawCentredString(x + w / 2, y + h / 2 - 2, "空")
        return

    c.setFillColor(solid_fill)
    c.setStrokeColor(line)
    c.setLineWidth(0.5)
    if outline:
        c.rect(x, y, w, h, stroke=1, fill=1)
    else:
        c.rect(x, y, w, h, stroke=0, fill=1)

    c.setFillColor(ink)
    if exam and not small:
        c.setFont(font, 10)
        c.drawCentredString(x + w / 2, y + h / 2 + 1.2 * mm, stu["display_name"])
        c.setFillColor(dim)
        c.setFont(font, 7)
        c.drawCentredString(x + w / 2, y + h / 2 - 3.4 * mm, stu["student_no"])
        if stu.get("seat_no"):
            c.drawRightString(x + w - 1.2 * mm, y + h - 3.4 * mm, stu["seat_no"])
    else:
        c.setFont(font, 8.5 if small else 11)
        c.drawCentredString(x + w / 2, y + h / 2 - 3, stu["display_name"])
