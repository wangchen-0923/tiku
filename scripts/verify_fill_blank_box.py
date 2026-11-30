# -*- coding: utf-8 -*-
"""填空「封闭小方框」（P0.5）专项验证。

★ 判据必须能红：
  · sections normalize 不吞 box；非法 box 显式报错
  · layout_json 有 box / 无 box 两种 blank 共存，几何自洽
  · PDF 有 box 出矩形、无 box 仍是线段
  · 切图有 box 走内缩 0.3mm 的直接裁、标记 from_box；无 box 老几何逐字段不变
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:      # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

import fitz  # noqa: E402

from apps.omr.crops import (  # noqa: E402
    FILL_BLANK_ASCENT_MM, FILL_BLANK_DESCENT_MM,
    _inset_box_rect, blocks_for_page,
)
from apps.sheet.constants import FILL_BOX_CROP_INSET_MM  # noqa: E402
from apps.sheet.layout import build_layout  # noqa: E402
from apps.sheet.render import render_sheet_pdf  # noqa: E402
from apps.sheet.sections import (  # noqa: E402
    SectionValidationError, normalize_sections,
)

PASS: list[str] = []
FAIL: list[str] = []
PT_PER_MM = 72.0 / 25.4


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'[OK]  ' if ok else '[FAIL]'} {name}"
          + (f"  —— {detail}" if detail else ""))


def mm(v: float) -> float:
    return v / PT_PER_MM


def _sections() -> list[dict]:
    return normalize_sections([{
        "order": 1, "type": "FILL_BLANK", "title": "三、填空题",
        "count": 2, "score": 4,
        "items": [
            {"blanks": 2, "chars": 6, "blank_scores": [2, 2],
             "box": {"h_mm": 8}},
            {"blanks": 1, "chars": 8, "blank_scores": [4]},
        ],
    }])


def _build(sections: list[dict]):
    return build_layout(
        style={"page_size": "A4", "title_text": "方框专项验证卡"},
        sections=sections, template_name="方框专项", version=1,
    )


def test_normalize() -> None:
    print("\n【B1】sections 白名单往返")
    secs = _sections()
    items = secs[0]["items"]
    check("有 box 的 item 保留 box.h_mm",
          items[0].get("box") == {"h_mm": 8.0}, str(items[0].get("box")))
    check("★ 无 box 的 item 不新增 box 键（存量形状不变）",
          "box" not in items[1], str(sorted(items[1])))
    check("box 不改变分值合计",
          items[0]["score"] == 4.0 and items[1]["score"] == 4.0,
          f'{items[0]["score"]}/{items[1]["score"]}')

    for bad, label in (
        ({"h_mm": 1}, "高度越界"),
        ({"h_mm": "abc"}, "非数字"),
        ("yes", "非对象"),
    ):
        try:
            normalize_sections([{
                "order": 1, "type": "FILL_BLANK", "title": "三、填空题",
                "count": 1, "score": 2,
                "items": [{"blanks": 1, "chars": 6,
                           "blank_scores": [2], "box": bad}],
            }])
            raised = False
        except SectionValidationError:
            raised = True
        check(f"★ 非法 box 显式报错：{label}", raised)


def test_layout() -> None:
    print("\n【B2】layout_json 几何")
    r = _build(_sections())
    entries = r.layout["pages"][0]["fill_blanks"]
    check("两道填空题都在第一页", len(entries) == 2, str(len(entries)))
    boxed, plain = entries[0], entries[1]
    check("★ boxed 题每个空都有 box",
          all(b.get("box") for ln in boxed["lines"] for b in ln["blanks"]))
    check("★ plain 题一个 box 都没有",
          all("box" not in b for ln in plain["lines"] for b in ln["blanks"]))
    b = boxed["lines"][0]["blanks"][0]
    bx = b["box"]
    check("box 左边 = 下划线起点",
          abs(bx["x_mm"] - b["x1_mm"]) < 0.02, str(bx))
    check("box 宽 = 空宽",
          abs(bx["w_mm"] - (b["x2_mm"] - b["x1_mm"])) < 0.02, str(bx))
    check("box 底边 = 下划线 + 0.4mm",
          abs(bx["y_mm"] + bx["h_mm"] - (b["y_mm"] + 0.4)) < 0.03,
          f'box底={round(bx["y_mm"] + bx["h_mm"], 2)} '
          f'线={round(b["y_mm"] + 0.4, 2)}')
    check("box 高 = 8mm", abs(bx["h_mm"] - 8.0) < 0.02, str(bx))


def test_pdf() -> None:
    print("\n【B3】PDF 渲染分化")
    r = _build(_sections())
    pdf = render_sheet_pdf(r.layout)
    doc = fitz.open(stream=pdf, filetype="pdf")
    page = doc[0]
    entries = r.layout["pages"][0]["fill_blanks"]
    b = entries[0]["lines"][0]["blanks"][0]
    bx = b["box"]
    # PDF 的 y 是从顶往下，layout 的 mm 坐标同样从顶往下（见 render._x/_y）
    found_rect = False
    for d in page.get_drawings():
        rr = d["rect"]
        if (abs(mm(rr.x0) - bx["x_mm"]) < 0.3
                and abs(mm(rr.y0) - bx["y_mm"]) < 0.3
                and abs(mm(rr.width) - bx["w_mm"]) < 0.3
                and abs(mm(rr.height) - bx["h_mm"]) < 0.3):
            found_rect = True
            break
    check("★ 有 box 的 PDF 画出封闭矩形", found_rect,
          f'box={bx}')
    # 无 box 的那道题仍画单线段
    plain = entries[1]["lines"][0]["blanks"][0]
    found_line = False
    for d in page.get_drawings():
        items = d.get("items") or []
        if len(items) == 1 and items[0][0] == "l":
            p1, p2 = items[0][1], items[0][2]
            if (abs(mm(p1.x) - plain["x1_mm"]) < 0.2
                    and abs(mm(p2.x) - plain["x2_mm"]) < 0.2
                    and abs(mm(p1.y) - plain["y_mm"]) < 0.2):
                found_line = True
                break
    check("★ 无 box 的 PDF 仍是下划线", found_line,
          f'({plain["x1_mm"]},{plain["y_mm"]})-({plain["x2_mm"]})')
    doc.close()


def test_crop() -> None:
    print("\n【B4】切图几何：有 box 直接裁 / 无 box 老逻辑")
    layout = {
        "page_width_mm": 210.0, "page_height_mm": 297.0,
        "pages": [{
            "page_no": 1, "subjective": [], "essays": [],
            "fill_blanks": [
                {"seq": 1, "lines": [{"y_mm": 60.0, "blanks": [
                    {"x1_mm": 30.0, "x2_mm": 60.0, "y_mm": 60.0,
                     "box": {"x_mm": 30.0, "y_mm": 52.4,
                             "w_mm": 30.0, "h_mm": 8.0}},
                ]}]},
                {"seq": 2, "lines": [{"y_mm": 80.0, "blanks": [
                    {"x1_mm": 30.0, "x2_mm": 60.0},
                ]}]},
            ],
        }],
    }
    parts = blocks_for_page(layout, 1)
    boxed = parts[1][0]
    plain = parts[2][0]
    r = boxed["rect"]
    i = FILL_BOX_CROP_INSET_MM
    check("有 box：四边各内缩 0.3mm",
          (round(r["x_mm"], 2), round(r["y_mm"], 2),
           round(r["w_mm"], 2), round(r["h_mm"], 2))
          == (round(30 + i, 2), round(52.4 + i, 2),
              round(30 - 2 * i, 2), round(8 - 2 * i, 2)),
          str(r))
    check("★ 有 box：part 标记 from_box（跳过墨迹扩张）",
          boxed.get("from_box") is True, str(boxed))
    check("无 box：仍按 y-7.6 / y+0.4 老几何",
          (round(plain["rect"]["y_mm"], 2),
           round(plain["rect"]["h_mm"], 2))
          == (round(80.0 - FILL_BLANK_ASCENT_MM, 2),
              round(FILL_BLANK_ASCENT_MM + FILL_BLANK_DESCENT_MM, 2)),
          str(plain["rect"]))
    check("★ 无 box：from_box 为假", not plain.get("from_box"),
          str(plain))

    for bad in ({"x_mm": 1, "y_mm": 2, "w_mm": 0.2, "h_mm": 8},
                {"x_mm": "x", "y_mm": 2, "w_mm": 30, "h_mm": 8}):
        try:
            _inset_box_rect({"box": bad})
            raised = False
        except ValueError:
            raised = True
        check("★ 非法/过小 box 显式报错，不静默回退", raised, str(bad))


def main() -> int:
    test_normalize()
    test_layout()
    test_pdf()
    test_crop()
    print("\n" + "=" * 70)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    print("=" * 70)
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        return 1
    print("  ✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
