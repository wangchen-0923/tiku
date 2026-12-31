"""机械专业国标公式清洗与 JSON 防转义（后端唯一事实源）。

职责：
1. `safe_json_loads()`：防止大模型在 JSON 里输出单反斜杠 LaTeX（如 `\\text`/`\\times`/`\\backsim`）
   被 `json.loads` 当成控制字符吞掉。
2. `normalize_mechanical_tex()`：
   - 直径统一国标穿圆 `\\phi`（消除裸 Unicode `φ` 渲染成花体 `\\varphi`）；
   - GB/T 4458.5 极限偏差上下 `0` 位自动补 `\\phantom{+}`/`\\phantom{-}` 对齐；
   - 质量分数规范为 `w_{\\mathrm{C}}` / `w_{\\mathrm{Si}}` / `w_{\\mathrm{Mn}}`；
   - 单位正体化（`\\mu\\mathrm{m}`、`\\mathrm{r/min}`）；
   - 形位公差三格框格化（`◎ \\phi 0.03 B`、`// 0.02 A`）；
   - 禁用 `\\sqrt{Ra x}` 冒充粗糙度、`\\textcircled`、剥离纯数字/单位冗余 `$...$`。
"""

from __future__ import annotations

import json
import re
from typing import Any

_TEX_CMD_RE = re.compile(
    r"(?<!\\)\\(text|textit|textbf|textrm|mathrm|times|tau|theta|to|top|triangle|"
    r"backsim|bar|beta|boldsymbol|big|raisebox|right|rho|frac|phi|varphi|omega|"
    r"alpha|mu|pi|circ|overline|pm|le|ge|neq|approx|sim|cdot|sqrt|phantom|begin|end)\b"
)

_CTRL_TEX_FIXES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\t(?=ext|imes|au|heta|o\b|op|riangle)"), r"\\t"),
    (re.compile(r"\x08(?=acksim|oldsymbol|eta|ar\b|ig|egin)"), r"\\b"),
    (re.compile(r"\r(?=aisebox|ight|ho)"), r"\\r"),
    (re.compile(r"\x0c(?=rac)"), r"\\f"),
)

_GREEK_MAP: dict[str, str] = {
    "φ": r"\phi ",
    "α": r"\alpha ",
    "β": r"\beta ",
    "γ": r"\gamma ",
    "δ": r"\delta ",
    "θ": r"\theta ",
    "π": r"\pi ",
    "ω": r"\omega ",
    "μ": r"\mu ",
    "°": r"\circ ",
}


def safe_json_loads(txt: str) -> Any:
    """安全解析含 LaTeX 的 JSON 字符串，防止单反斜杠被当成控制字符吞掉。"""
    if not txt:
        raise ValueError("JSON 文本为空")
    fixed = _TEX_CMD_RE.sub(r"\\\\\1", txt)
    try:
        return json.loads(fixed)
    except json.JSONDecodeError:
        fixed2 = re.sub(r'(?<!\\)\\(?![\\/"bfnrtu])', r"\\\\", fixed)
        return json.loads(fixed2)


def _align_tolerance_zeros(inner: str) -> str:
    """GB/T 4458.5：一边为 0、另一边带 +/- 时补 \\phantom{+} 或 \\phantom{-} 对齐 0 位。"""
    def _repl(tm: re.Match[str]) -> str:
        a_kind, a_val, b_kind, b_val = tm.group(1), tm.group(2).strip(), tm.group(3), tm.group(4).strip()
        sup = a_val if a_kind == "^" else b_val
        sub = b_val if b_kind == "_" else a_val
        if sup == "0" and sub and sub[0] in ("+", "-"):
            sup = f"\\phantom{{{sub[0]}}}0"
        elif sub == "0" and sup and sup[0] in ("+", "-"):
            sub = f"\\phantom{{{sup[0]}}}0"
        return f"^{{{sup}}}_{{{sub}}}"

    return re.sub(
        r"([_^])\{([+\-]?0|[+\-]\d+(?:\.\d+)?)\}\s*([_^])\{([+\-]?0|[+\-]\d+(?:\.\d+)?)\}",
        _repl,
        inner,
    )


def _clean_inline_tex(m: re.Match[str]) -> str:
    inner = m.group(1).strip()

    # 1. 禁用 \sqrt{Ra x} / \textcircled 冒充专业符号
    m_ra = re.fullmatch(r"\\sqrt\{Ra\s*([0-9.]+)\}", inner)
    if m_ra:
        return f"Ra {m_ra.group(1)}"
    m_circ = re.fullmatch(r"\\textcircled\{([^}]+)\}", inner)
    if m_circ:
        return m_circ.group(1)

    # 2. 裸 Unicode 希腊字母 / 角度 → 标准 TeX 命令（直径统一穿圆 \phi）
    inner = inner.replace("^°", r"^{\circ}")
    for ch, cmd in _GREEK_MAP.items():
        if ch in inner:
            inner = inner.replace(ch, cmd)
    inner = re.sub(r"\\phi(?=[A-Za-z0-9])", r"\\phi ", inner)
    inner = re.sub(r"\\alpha(?=[A-Za-z0-9=])", r"\\alpha ", inner)

    # 3. 质量分数 \omega_C / \omega_{Si} → w_{\mathrm{C}} / w_{\mathrm{Si}}
    inner = re.sub(
        r"\\omega_\{?([Cc]|Si|Mn|Cr|Ni|Mo|V|W)\}?",
        lambda mm: f"w_{{\\mathrm{{{mm.group(1).upper() if mm.group(1).lower() == 'c' else mm.group(1)}}}}}",
        inner,
    )

    # 4. 单位正体化
    inner = re.sub(r"\\mu\s*m\b", r"\\mu\\mathrm{m}", inner)
    inner = re.sub(r"\\text\{(r/min|f|H)\}", r"\\mathrm{\1}", inner)

    # 5. 公差上下 0 位严格对齐
    inner = _align_tolerance_zeros(inner)

    # 6. 机械形位公差三格框格化（含 \boxed{◎ \phi 0.015 C}）
    m_boxed = re.fullmatch(r"\\boxed\{(.+)\}", inner)
    if m_boxed:
        inner = m_boxed.group(1).strip()
    m_gdt_c = re.fullmatch(r"([◎⊥∥○⌒∠⌖])\s*(\\phi\s*[0-9.]+|[0-9.]+)\s*([A-Z])", inner)
    if m_gdt_c:
        sym = m_gdt_c.group(1)
        return f"$\\begin{{array}}{{|c|c|c|}}\\hline \\text{{{sym}}} & {m_gdt_c.group(2)} & \\mathrm{{{m_gdt_c.group(3)}}} \\\\ \\hline\\end{{array}}$"
    m_gdt_p = re.fullmatch(r"//\s*(\\phi\s*[0-9.]+|[0-9.]+)\s*([A-Z])", inner)
    if m_gdt_p:
        return f"$\\begin{{array}}{{|c|c|c|}}\\hline /\\!/ & {m_gdt_p.group(1)} & \\mathrm{{{m_gdt_p.group(2)}}} \\\\ \\hline\\end{{array}}$"

    # 7. 仅含普通纯数字 / 纯单位 / 纯尺寸代号 → 剥离冗余 $...$
    if not re.search(
        r"[_^\\]|\\frac|\\phi|\\omega|\\alpha|\\pi|\\overline|\\sim|\\times|\\pm",
        re.sub(r"\\text\{[^}]*\}", "", inner),
    ):
        plain = re.sub(r"\\text\{([^}]*)\}", r"\1", inner).replace(" ", "")
        if re.fullmatch(
            r"[+\-]?\d+(?:\.\d+)?(?:mm|μm|um|r/min|MPa|HRC)?|[A-Za-z]{1,2}\d{0,2}|mm|μm|Ra\s*\d+(?:\.\d+)?",
            plain,
        ):
            return re.sub(r"(\d)(mm|μm|um|r/min|MPa)\b", r"\1 \2", plain)

    # 8. 公差公式末尾自带 \text{mm} / \text{μm} → 把单位移到 $ 外侧
    m_unit = re.match(r"^(.*?)\\text\{(mm|μm|um)\}\s*$", inner)
    if m_unit and m_unit.group(1).strip():
        return f"${m_unit.group(1).strip()}$ {m_unit.group(2)}"

    inner = re.sub(r"\s{2,}", " ", inner).strip()
    return f"${inner}$"


def normalize_mechanical_tex(s: str) -> str:
    """全卷机械公式与专业符号规范化清洗（保留原始换行结构）。"""
    if not s:
        return ""
    out = str(s)
    for pat, rep in _CTRL_TEX_FIXES:
        out = pat.sub(rep, out)
    out = re.sub(r"\\raisebox\{[^}]*\}\{[^}]*\}", " ", out)
    out = (
        out.replace(r"\textit{ϕ}", r"\phi")
        .replace(r"\text{φ}", r"\phi")
        .replace(r"\varphi", r"\phi")
        .replace(r"\backsim", r"\sim")
        .replace("ϕ", r"\phi")
        .replace(r"\boldsymbol{\pi}", r"\pi")
    )
    out = re.sub(r"\$\s*\\sqrt\{Ra\s*([0-9.]+)\}\s*\$", r"Ra \1", out)
    out = re.sub(r"\$\s*\\textcircled\{([^}]+)\}\s*\$", r"\1", out)
    out = re.sub(r"\$[^$]*bigtriangleup[^$]*\$(?=\s*取\s*3\.14)", r"$\\pi$", out)
    out = re.sub(r"\\text\{\s*([A-Za-z0-9_.\-+]+)\s*\}", r"\\text{\1}", out)
    out = re.sub(r"\$([^$\n]+)\$", _clean_inline_tex, out)
    # 仅压缩非代码块行内部的连续半角空格，严格保留 Markdown 代码围栏与行首缩进
    lines_out: list[str] = []
    in_fence = False
    _code_indent_re = re.compile(
        r"^([ \t]{2,})((?:def|class|for|while|if|elif|else|return|print|import|from|try|except|with|SELECT|CREATE|INSERT|DELETE|<|#)\b|.)"
    )
    for ln in out.splitlines():
        if ln.strip().startswith("```"):
            in_fence = not in_fence
            lines_out.append(ln.rstrip())
            continue
        if in_fence:
            lines_out.append(ln.rstrip())
            continue
        m_ci = _code_indent_re.match(ln)
        if m_ci and not re.search(r"^[\s\u3000]*[\u4e00-\u9fff]{3,}", ln):
            lead = m_ci.group(1)
            body = re.sub(r"[ \t]{2,}", " ", ln[len(lead):]).rstrip()
            lines_out.append(lead + body)
        else:
            lines_out.append(re.sub(r"[ \t]{2,}", " ", ln).rstrip())
    return "\n".join(lines_out).strip()
