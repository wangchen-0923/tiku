"""独立答案 PDF 渲染（契约 v3 `POST /papers/{id}/export/answer/`）。

★ 只印答案：
  · 标题：`《卷面标题》参考答案`
  · 按大题分组，组标题与试卷一致（含 `show_score` 的汇总行）
  · 组内逐题 `12. A`；选择题/判断题一行 5 条等宽列
  · 填空题多个空用 `；` 连接；主观题印答案文本，过长折行
  · 不含题干、不含解析

★ 版式固定 A4 纵向；边距、正文字号、页脚对齐取 `layout_config`；
  不要求与试卷逐页一致。
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdf_canvas

from apps.common.mathtext import strip_math_in_text
from apps.paper import layout as L
from apps.paper.textutil import register_cjk_font
from apps.questionbank.answer_text import answer_text_of

_PT_TO_MM = 25.4 / 72.0
GRAY_DIM = colors.HexColor("#6b7280")


def _format_item_answer(it: dict[str, Any], qtype: str) -> str:
    """统一抽取单个题目的参考答案展示文本。"""
    answer = it.get("answer") or {}
    ans = str(it.get("answer_text") or "").strip()
    if qtype == L.TRUE_FALSE:
        val = answer.get("value")
        if isinstance(val, bool):
            ans = "正确" if val else "错误"
        elif isinstance(val, str) and val.upper() in ("A", "B"):
            ans = "正确" if val.upper() == "A" else "错误"
        elif ans in ("A", "B"):
            ans = "正确" if ans == "A" else "错误"
        elif ans not in ("正确", "错误"):
            ans = ans or "—"
    elif qtype == L.FILL_BLANK and answer.get("blanks"):
        ans = answer_text_of(qtype, answer) or ans
    ans = ans or "—"
    return strip_math_in_text(ans)


def _format_item_options_inline(it: dict[str, Any]) -> str:
    opts = it.get("options") or []
    parts = []
    for o in opts:
        lab = str(o.get("label") or "").strip()
        txt = str(o.get("content_text") or "").strip()
        if lab and txt:
            parts.append(f"{lab}. {strip_math_in_text(txt)}")
    return "   ".join(parts)


@dataclass
class AnswerRenderResult:
    data: bytes
    issues: list[dict[str, Any]] = field(default_factory=list)
    page_count: int = 0


def render_answer_pdf(
    data: Any,
    *,
    mode: str = "answer",
    include_stem: bool = True,
) -> AnswerRenderResult:
    """`data` 是 `PaperRenderData`；`mode='answer'|'analysis'` 返回答案或答案与解析 PDF。"""
    mode = str(mode or "answer").lower()
    cfg = data.config
    pw, ph = L.page_size_mm("A4", "PORTRAIT")
    margin = float(cfg["margin_mm"])
    uw = pw - 2 * margin
    base = float(cfg["base_font_pt"])
    line_h = round(base * cfg["line_spacing"] * _PT_TO_MM, 2)
    title_font = float(cfg["title_font_pt"])

    doc_suffix = "答案与解析" if mode == "analysis" else "参考答案"
    title = f"《{cfg.get('title_text') or data.title}》{doc_suffix}"
    title_lines = L.wrap_text_lines(title, uw, title_font)
    title_line_h = round(title_font * 1.45 * _PT_TO_MM, 2)

    #: pages[i] = [op, ...]；op: {kind, y_mm, ...}
    pages: list[list[dict[str, Any]]] = [[]]
    y = margin
    bottom = ph - margin

    def new_page() -> None:
        nonlocal y
        pages.append([])
        y = margin

    def ensure(h: float) -> None:
        nonlocal y
        if y + h > bottom + 0.01:
            new_page()

    def emit(op: dict[str, Any]) -> None:
        nonlocal y
        op["y_mm"] = round(y, 2)
        pages[-1].append(op)
        y = round(y + float(op["height_mm"]), 2)

    # ── 标题 ──
    for ln in title_lines:
        ensure(title_line_h)
        emit({"kind": "title", "text": ln, "font_pt": title_font,
              "height_mm": title_line_h, "y_mm": y})
    y = round(y + 3.0, 2)

    def flush_grid(cells: list[str]) -> None:
        """选择题/判断题：一行 5 条等宽列。"""
        nonlocal y
        if not cells:
            return
        col_w = uw / 5
        wrapped = [L.wrap_text_lines(c, col_w, base) or [""] for c in cells]
        h = max(len(x) for x in wrapped) * line_h
        ensure(h)
        ops = []
        for i, lines in enumerate(wrapped):
            ops.append({"x_mm": i * col_w, "lines": lines})
        emit({"kind": "grid", "cells": ops, "font_pt": base,
              "line_h_mm": line_h, "height_mm": h, "y_mm": y})

    for sec in data.sections:
        seqs = list(sec.get("seqs") or [])
        if not seqs:
            continue
        scores = [sec.get("scores", {}).get(sq) for sq in seqs]
        t_lines, t_line_h = L.section_title_lines(
            str(sec.get("title") or ""), scores, cfg, uw)
        if t_lines:
            h = len(t_lines) * t_line_h
            ensure(h)
            emit({"kind": "section", "lines": t_lines,
                  "line_h_mm": t_line_h, "font_pt": base + 1.5,
                  "height_mm": h, "y_mm": y})

        grid: list[str] = []
        for sq in seqs:
            it = data.items.get(sq) or {}
            qtype = str(it.get("type") or sec.get("type") or "").upper()
            ans = _format_item_answer(it, qtype)
            if mode == "analysis":
                if include_stem:
                    stem = strip_math_in_text(str(it.get("stem_text") or "").strip())
                    head = f"{sq}. {stem}" if stem else f"{sq}."
                    for ln in L.wrap_text_lines(head, uw, base) or [head]:
                        ensure(line_h)
                        emit({"kind": "text", "text": ln, "font_pt": base,
                              "height_mm": line_h, "y_mm": y})
                    if qtype in L.CHOICE_TYPES and not it.get("force_letter"):
                        opt_line = _format_item_options_inline(it)
                        if opt_line:
                            for ln in L.wrap_text_lines(opt_line, uw, max(base - 1, 6.0)):
                                ensure(line_h)
                                emit({"kind": "text", "text": ln,
                                      "font_pt": max(base - 1, 6.0),
                                      "height_mm": line_h, "y_mm": y})
                ans_prefix = f"【答案】{ans}" if include_stem else f"{sq}. 【答案】{ans}"
                for ln in L.wrap_text_lines(ans_prefix, uw, base) or [ans_prefix]:
                    ensure(line_h)
                    emit({"kind": "text", "text": ln, "font_pt": base,
                          "bold": True, "height_mm": line_h, "y_mm": y})
                expl = strip_math_in_text(
                    str(it.get("explanation_text") or "").strip()
                ) or "暂无解析"
                for ln in L.wrap_text_lines(f"【解析】{expl}", uw, base) or [f"【解析】{expl}"]:
                    ensure(line_h)
                    emit({"kind": "text", "text": ln, "font_pt": base,
                          "height_mm": line_h, "y_mm": y})
                nodes = [str(n) for n in (it.get("knowledge_nodes") or []) if n]
                if nodes:
                    kline = f"【考点】{'、'.join(nodes)}"
                    for ln in L.wrap_text_lines(kline, uw, max(base - 1, 6.0)):
                        ensure(line_h)
                        emit({"kind": "text", "text": ln,
                              "font_pt": max(base - 1, 6.0), "dim": True,
                              "height_mm": line_h, "y_mm": y})
                y = round(y + 2.5, 2)
                continue

            text = f"{sq}. {ans}"
            if qtype in L.CHOICE_TYPES or qtype == L.TRUE_FALSE:
                grid.append(text)
                if len(grid) >= 5:
                    flush_grid(grid)
                    grid = []
            else:
                flush_grid(grid)
                grid = []
                # 长答案逐行排版（不截断）
                for ln in L.wrap_text_lines(text, uw, base) or [text]:
                    ensure(line_h)
                    emit({"kind": "text", "text": ln, "font_pt": base,
                          "height_mm": line_h, "y_mm": y})
        flush_grid(grid)

    if not any(pages):
        return AnswerRenderResult(data=b"")

    # ── 绘制 ──
    font = register_cjk_font()
    if font is None:
        return AnswerRenderResult(
            data=b"",
            issues=[{
                "code": "PAPER.NO_CJK_FONT",
                "message": "系统里找不到可用的中文字体，答案 PDF 会变成方块，"
                           "已中止。",
                "blocking": True,
            }],
        )

    buf = io.BytesIO()
    c = pdf_canvas.Canvas(buf, pagesize=(pw * mm, ph * mm))
    c.setTitle(f"{data.title} 参考答案")
    total = len(pages)
    pn_y = ph - margin / 2.0
    pn_align = cfg.get("page_number_align", "center")
    show_pn = bool(cfg.get("show_page_number", True))

    for pi, ops in enumerate(pages, 1):
        if pi > 1:
            c.showPage()
        for op in ops:
            y_mm = op["y_mm"]
            kind = op["kind"]
            if kind == "title":
                c.setFillColor(colors.black)
                c.setFont(font, op["font_pt"])
                c.drawCentredString(pw / 2 * mm, (ph - y_mm) * mm,
                                    op["text"])
            elif kind == "section":
                c.setFillColor(colors.black)
                c.setFont(font, op["font_pt"])
                for i, ln in enumerate(op["lines"]):
                    c.drawString(
                        margin * mm,
                        (ph - y_mm - i * op["line_h_mm"]) * mm, ln)
            elif kind == "grid":
                c.setFillColor(colors.black)
                c.setFont(font, op["font_pt"])
                for cell in op["cells"]:
                    for i, ln in enumerate(cell["lines"]):
                        c.drawString(
                            (margin + cell["x_mm"]) * mm,
                            (ph - y_mm - i * op["line_h_mm"]) * mm, ln)
            elif kind == "text":
                c.setFillColor(GRAY_DIM if op.get("dim") else colors.black)
                c.setFont(font, op["font_pt"])
                if op.get("bold"):
                    c.setLineWidth(op["font_pt"] * 0.022)
                    c.setStrokeColor(colors.black)
                    c.drawString(margin * mm, (ph - y_mm) * mm, op["text"], mode=2)
                else:
                    c.drawString(margin * mm, (ph - y_mm) * mm, op["text"])

        if show_pn:
            c.setFillColor(GRAY_DIM)
            c.setFont(font, 8)
            ptxt = f"第 {pi} 页 / 共 {total} 页"
            if pn_align == "right":
                c.drawRightString((pw - margin) * mm, (ph - pn_y) * mm, ptxt)
            else:
                c.drawCentredString(pw / 2 * mm, (ph - pn_y) * mm, ptxt)

    c.save()
    return AnswerRenderResult(data=buf.getvalue(), page_count=total)


def render_answer_docx(
    data: Any,
    *,
    mode: str = "answer",
    include_stem: bool = True,
) -> AnswerRenderResult:
    """生成可编辑的参考答案 / 答案与解析 Word 文档（`.docx`）。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Mm

    from apps.paper.render_docx import (
        BODY_FONT,
        TITLE_FONT,
        _add_footer_page_number,
        _add_paragraph,
        _enable_update_fields,
        _set_run_font,
        _style_paragraph,
    )

    mode = str(mode or "answer").lower()
    cfg = data.config
    pw, ph = L.page_size_mm("A4", "PORTRAIT")
    margin = float(cfg["margin_mm"])
    base = float(cfg["base_font_pt"])
    title_font = float(cfg["title_font_pt"])
    doc_suffix = "答案与解析" if mode == "analysis" else "参考答案"
    title = f"《{cfg.get('title_text') or data.title}》{doc_suffix}"

    doc = Document()
    sec_doc = doc.sections[0]
    sec_doc.page_width = Mm(pw)
    sec_doc.page_height = Mm(ph)
    sec_doc.left_margin = Mm(margin)
    sec_doc.right_margin = Mm(margin)
    sec_doc.top_margin = Mm(margin)
    sec_doc.bottom_margin = Mm(margin)

    normal = doc.styles["Normal"]
    normal.font.name = BODY_FONT
    from docx.oxml.ns import qn
    from docx.shared import Pt
    normal.font.size = Pt(base)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)

    _add_paragraph(
        doc, title, size=title_font, cfg=cfg, bold=True,
        align=WD_ALIGN_PARAGRAPH.CENTER, space_after=6.0, font=TITLE_FONT,
    )

    def flush_grid(cells: list[str]) -> None:
        if not cells:
            return
        t = doc.add_table(rows=1, cols=5)
        t.autofit = False
        col_w = (pw - 2 * margin) / 5.0
        for ci in range(5):
            t.columns[ci].width = Mm(col_w)
            cell = t.cell(0, ci)
            cell.text = ""
            p = cell.paragraphs[0]
            _style_paragraph(p, cfg=cfg)
            if ci < len(cells):
                r = p.add_run(cells[ci])
                _set_run_font(r, name=BODY_FONT, size_pt=base)

    for sec in data.sections:
        seqs = list(sec.get("seqs") or [])
        if not seqs:
            continue
        scores = [sec.get("scores", {}).get(sq) for sq in seqs]
        t_lines, _ = L.section_title_lines(
            str(sec.get("title") or ""), scores, cfg, pw - 2 * margin)
        for ln in t_lines:
            _add_paragraph(
                doc, ln, size=base + 1.5, cfg=cfg, bold=True,
                space_before=6.0, space_after=2.0,
            )

        grid: list[str] = []
        for sq in seqs:
            it = data.items.get(sq) or {}
            qtype = str(it.get("type") or sec.get("type") or "").upper()
            ans = _format_item_answer(it, qtype)
            if mode == "analysis":
                if include_stem:
                    stem = strip_math_in_text(str(it.get("stem_text") or "").strip())
                    head = f"{sq}. {stem}" if stem else f"{sq}."
                    _add_paragraph(doc, head, size=base, cfg=cfg, space_before=4.0)
                    if qtype in L.CHOICE_TYPES and not it.get("force_letter"):
                        opt_line = _format_item_options_inline(it)
                        if opt_line:
                            _add_paragraph(doc, opt_line, size=max(base - 1, 6.0), cfg=cfg)
                ans_line = f"【答案】{ans}" if include_stem else f"{sq}. 【答案】{ans}"
                _add_paragraph(
                    doc, ans_line, size=base, cfg=cfg, bold=True,
                    space_before=(0.0 if include_stem else 4.0),
                )
                expl = strip_math_in_text(
                    str(it.get("explanation_text") or "").strip()
                ) or "暂无解析"
                _add_paragraph(doc, f"【解析】{expl}", size=base, cfg=cfg)
                nodes = [str(n) for n in (it.get("knowledge_nodes") or []) if n]
                if nodes:
                    _add_paragraph(
                        doc, f"【考点】{'、'.join(nodes)}",
                        size=max(base - 1, 6.0), cfg=cfg, space_after=3.0,
                    )
                continue

            text = f"{sq}. {ans}"
            if qtype in L.CHOICE_TYPES or qtype == L.TRUE_FALSE:
                grid.append(text)
                if len(grid) >= 5:
                    flush_grid(grid)
                    grid = []
            else:
                flush_grid(grid)
                grid = []
                _add_paragraph(doc, text, size=base, cfg=cfg)
        flush_grid(grid)

    if cfg.get("show_page_number", True):
        _add_footer_page_number(doc, cfg=cfg)
        _enable_update_fields(doc)

    buf = io.BytesIO()
    doc.save(buf)
    return AnswerRenderResult(data=buf.getvalue(), page_count=1)
