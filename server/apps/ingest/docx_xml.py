"""原生 .docx XML 增强解析器（保留 OMML 数学公式、表格与段落顺序）。"""

from __future__ import annotations

import io
from typing import Any

from docx import Document
from lxml import etree

_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _omml_to_latex(elem: etree._Element) -> str:
    """将 Word 原生 OMML 公式树转为简洁可读的 LaTeX 片段。"""
    tag = _local(elem.tag)

    if tag in ("oMath", "oMathPara", "e", "r"):
        parts: list[str] = []
        for ch in elem:
            ct = _local(ch.tag)
            if ct == "t":
                parts.append(ch.text or "")
            else:
                parts.append(_omml_to_latex(ch))
        return "".join(parts)

    if tag == "t":
        return elem.text or ""

    if tag == "f":  # 分式
        num = elem.find(f"{{{_M_NS}}}num")
        den = elem.find(f"{{{_M_NS}}}den")
        n_tex = _omml_to_latex(num) if num is not None else ""
        d_tex = _omml_to_latex(den) if den is not None else ""
        return f"\\frac{{{n_tex}}}{{{d_tex}}}"

    if tag == "sSup":  # 上标
        base = elem.find(f"{{{_M_NS}}}e")
        sup = elem.find(f"{{{_M_NS}}}sup")
        b_tex = _omml_to_latex(base) if base is not None else ""
        s_tex = _omml_to_latex(sup) if sup is not None else ""
        return f"{b_tex}^{{{s_tex}}}"

    if tag == "sSub":  # 下标
        base = elem.find(f"{{{_M_NS}}}e")
        sub = elem.find(f"{{{_M_NS}}}sub")
        b_tex = _omml_to_latex(base) if base is not None else ""
        s_tex = _omml_to_latex(sub) if sub is not None else ""
        return f"{b_tex}_{{{s_tex}}}"

    if tag == "sSubSup":  # 上下标（公差上下偏差常用）
        base = elem.find(f"{{{_M_NS}}}e")
        sub = elem.find(f"{{{_M_NS}}}sub")
        sup = elem.find(f"{{{_M_NS}}}sup")
        b_tex = _omml_to_latex(base) if base is not None else ""
        sb_tex = _omml_to_latex(sub) if sub is not None else ""
        sp_tex = _omml_to_latex(sup) if sup is not None else ""
        return f"{b_tex}_{{{sb_tex}}}^{{{sp_tex}}}"

    if tag == "rad":  # 根式
        deg = elem.find(f"{{{_M_NS}}}deg")
        base = elem.find(f"{{{_M_NS}}}e")
        d_tex = _omml_to_latex(deg).strip() if deg is not None else ""
        b_tex = _omml_to_latex(base) if base is not None else ""
        return f"\\sqrt[{d_tex}]{{{b_tex}}}" if d_tex else f"\\sqrt{{{b_tex}}}"

    if tag == "d":  # 括号
        pr = elem.find(f"{{{_M_NS}}}dPr")
        beg = "("
        end = ")"
        if pr is not None:
            b_el = pr.find(f"{{{_M_NS}}}begChr")
            e_el = pr.find(f"{{{_M_NS}}}endChr")
            if b_el is not None:
                beg = b_el.get(f"{{{_M_NS}}}val") or "("
            if e_el is not None:
                end = e_el.get(f"{{{_M_NS}}}val") or ")"
        inner = "".join(
            _omml_to_latex(c) for c in elem if _local(c.tag) != "dPr"
        )
        return f"{beg}{inner}{end}"

    return "".join(_omml_to_latex(c) for c in elem)


def _paragraph_to_text(p_elem: etree._Element) -> tuple[str, int]:
    """提取段落文本，并将其中 OMML 公式包成 `$...$`。"""
    chunks: list[str] = []
    omml_count = 0
    for child in p_elem:
        lt = _local(child.tag)
        if lt in ("oMath", "oMathPara"):
            tex = _omml_to_latex(child).strip()
            if tex:
                chunks.append(f"${tex}$")
                omml_count += 1
        elif lt == "r":
            for t in child.findall(f".//{{{_W_NS}}}t"):
                if t.text:
                    chunks.append(t.text)
            for tab in child.findall(f".//{{{_W_NS}}}tab"):
                _ = tab
                chunks.append(" ")
        elif lt == "hyperlink":
            for t in child.findall(f".//{{{_W_NS}}}t"):
                if t.text:
                    chunks.append(t.text)
    return "".join(chunks).strip(), omml_count


def extract_docx_native(data: bytes) -> dict[str, Any]:
    """直接读取 .docx XML 结构，返回 {lines, omml_count, image_count}。"""
    doc = Document(io.BytesIO(data))
    lines: list[str] = []
    omml_total = 0

    for block in doc.element.body:
        lt = _local(block.tag)
        if lt == "p":
            txt, cnt = _paragraph_to_text(block)
            omml_total += cnt
            if txt:
                lines.append(txt)
        elif lt == "tbl":
            for tr in block.findall(f".//{{{_W_NS}}}tr"):
                cells: list[str] = []
                for tc in tr.findall(f"{{{_W_NS}}}tc"):
                    cell_parts: list[str] = []
                    for p in tc.findall(f"{{{_W_NS}}}p"):
                        ptxt, cnt = _paragraph_to_text(p)
                        omml_total += cnt
                        if ptxt:
                            cell_parts.append(ptxt)
                    if cell_parts:
                        cells.append(" ".join(cell_parts))
                if cells:
                    lines.append(" | ".join(cells))

    image_count = sum(
        1
        for rel in doc.part.rels.values()
        if "image" in (rel.reltype or "")
    )
    return {
        "lines": lines,
        "omml_count": omml_total,
        "image_count": image_count,
    }
