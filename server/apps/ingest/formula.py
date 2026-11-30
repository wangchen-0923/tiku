"""公式文本增强（第十轮第 3 项）。

## 为什么需要这一层

中职专业课卷子（机械基础、机械制图）的题干与选项里全是公式与符号：
`F=3n-2P_L-P_H`、`φ40H7`、`≤0.05mm`、`3×5`。而 OCR 与文本层各有一半问题：

* **文本层 PDF**：上下标被拉平（`PL` 其实是 `P_L`）、全角运算符混着半角；
* **扫描件 OCR**：`≤` 认成 `<`、`×` 认成 `x`、`φ` 认成 `0` 或 `O`。

前两类（全角/ASCII 混写）是**无歧义**的，可以直接改，改了只会更接近原意；
后一类（`O` 到底是字母还是零）**有歧义**，自动改就是往命题规范的
ground truth 里掺猜的东西 —— 而老师看不出来哪个字是猜的。

所以这一层只做三件事：

1. `normalize()` —— **只改无歧义**的写法，并把每一处改动记进 `fixes`
   （谁改的、改成什么，可复核）；
2. `to_tex()` —— 把**结构明确**的尺寸标注（`φ50+0.025-0.013`、`φ50±0.05`、
   `φ50H7/g6`）包成 TeX。它解决的是「符号认出来了，但没变成公式」：
   上下偏差本来是上下两行印的，平文本里只能写成 `+a-b`，读起来像算式。
   ★ 只换**写法**、不**增删数字** —— 认不出的（`+0.06` 单独漂着、
   位数不齐）一律不动，由 `suspects()` 标出来交给人；
3. `suspects()` —— 有歧义的地方**只标记**，交给老师在核对界面看一眼。

## 硬约束（与本项目既有判据一致）

* **数字序列不许变**：出去之后，文本里的数字串必须与进来时
  完全一致（`digits_of()` 逐位比）。任何规则若要动数字，一律不执行并记
  `REJECTED_DIGITS` —— 公式改错比不改难查得多。
* **不做「算式求值」**：`3+5` 绝不变成 `8`。
* **不合并空格/换行**：题干是照录原文，行结构属于卷面。

## 为什么不交给大模型

大模型改写公式会顺手「修正」它认为错的公式 —— 而这个平台录的是
**别人出的卷子**，卷面写错了也得以原样进去。规则层能保证「只换写法，
不换内容」，这正是 `proofread_ocr` 那条场景的边界（见 07 号规格）。

★ 2026-11-07 补充这条边界的另一半：`proofread_ocr` 的提示词里明确写着
  「不动数字、单位、运算符、`$…$` 里的任何符号」。所以「AI 也识别不出
  公式」不是模型不行 —— 是它被要求**不许碰**。公式由这一层的规则负责，
  模型只负责字形与断行。两边职责写清，才不会互相指望。
"""

from __future__ import annotations

import re
from typing import Any

#: 无歧义替换（模式, 替换, 说明）。**顺序有意义**：先处理双字符运算符，
#: 否则 `<=` 会先被单字符规则拆开。
_SAFE_RULES: tuple[tuple[str, str, str], ...] = (
    # 全角运算符 → 半角。全角出现在公式里一定是 OCR/排版产物，不是老师手写。
    (r"[\uFF1D]", "=", "全角等号"),
    (r"[\uFF0B]", "+", "全角加号"),
    (r"[\uFF0D\u2212]", "-", "全角/长减号"),
    (r"[\uFF0A]", "*", "全角星号"),
    (r"[\uFF0F]", "/", "全角斜杠"),
    (r"[\uFF08]", "(", "全角左括号"),
    (r"[\uFF09]", ")", "全角右括号"),
    (r"[\uFF1C]", "<", "全角小于号"),
    (r"[\uFF1E]", ">", "全角大于号"),
    (r"[\u2266]", "≤", "≦ → ≤"),
    (r"[\u2267]", "≥", "≧ → ≥"),
    # ASCII 近似写法 → 数学符号。**必须带边界**：`a<=b` 里的 `<=` 才是符号，
    # 而「尺寸<10」这种中文语境里的单个 `<` 可能是原样，保留不动。
    (r"(?<=[\w\u4e00-\u9fff])\s*<=\s*(?=[\w\u4e00-\u9fff])", "≤", "<= → ≤"),
    (r"(?<=[\w\u4e00-\u9fff])\s*>=\s*(?=[\w\u4e00-\u9fff])", "≥", ">= → ≥"),
    (r"(?<=[\w\u4e00-\u9fff])\s*!=\s*(?=[\w\u4e00-\u9fff])", "≠", "!= → ≠"),
    # ★ `+-` 与 `+/-` 都要认：公差标注里两种印法都常见（`40+-0.05`）。
    #   第一版只写了 `\+/-`，于是 `40+-0.05` 一条都不匹配、
    #   而判据里也没有它的用例 —— 直到写验收才露出来。
    (r"(?<=[\w\u4e00-\u9fff])\s*(?:\+/-|\+-)\s*(?=[\w\u4e00-\u9fff])", "±",
     "+- / +/- → ±"),
    # 直径符号：Φ/Ф/∅/Ø 都是同一个意思，卷面统一印 `φ`。
    (r"[\u03A6\u0424\u2205\u00D8]", "φ", "直径符号统一为 φ"),
)

#: 数字之间的字母 x / X / * → 乘号。`3x5` `3X5` `3*5` 只可能是乘法；
#: 而 `x` 出现在字母旁边（`x轴`、`变量x`）时不动。
_MULDOT_RE = re.compile(r"(?<=\d)\s*[xX*×]\s*(?=\d)")
_MULDOT_SUB = "×"

_DIGITS_RE = re.compile(r"\d")

#: 已经写在 `$…$` 里的公式段。`to_tex()` 只处理**段外**的文本 ——
#: 段内是老师/上游写好的 TeX，再套一层就成 `$ $\varphi 50$ $`。
_MATH_SPAN_RE = re.compile(r"\$\$[\s\S]{1,2000}?\$\$|\$[^$\n]{1,400}?\$")

# ══════════════════════════════════════════════════════════════
#  尺寸标注 → TeX（`to_tex`）
# ══════════════════════════════════════════════════════════════
#
#  ★★ 为什么必须有这一层（2026-11-07 反馈：「公式符号识别不出来」）：
#
#     `_SAFE_RULES` 只把 `Φ` 统一成 `φ`，**不动结构**。于是卷面上的
#     尺寸公差进来是 `φ50+0.025-0.013` 这么一串平文本：
#       · 上下偏差本来就是**上下两行**印的，平文本里只能写成 `+a-b`，
#         读起来像算式；
#       · `φ` 是 CJK 字体的 φ，不是数学习字，与数字不等高、不匹配。
#     而 KaTeX 一渲染 `$\varphi 50^{+0.025}_{-0.013}$` 就全对了 ——
#     差的只是「谁来加这对 `$`」。
#
#  ★ 只做**结构明确**的写法，且**一个数字都不增不减**（与 `normalize()`
#    同一条硬约束）。认不出的（`+0.06` 单独漂着、公差位数不齐）一律不动，
#    由 `suspects()` 标出来交给人。

#: 直径符号的所有常见印法（`_SAFE_RULES` 已先统一成 `φ`，这里兜住直调）
_DIA_CLS = "φΦФфøØ∅"

#: 直径符号的 **TeX 写法**（`\varphi` / `\phi` / `\Phi`）。
#:
#: ★★ 为什么必须认它（2026-11-10 实测踩到）：大模型与视觉识别给出的已经是
#:    成品 TeX —— `\varphi 80^{+0.025}_{-0.013}`。原来 `dia` 组只认字形，
#:    于是 `\varphi ` 匹配不上，`_tex_struct` 拿到空的 `dia`，只把
#:    `80^{+0.025}_{-0.013}` 包进 `$…$`，**φ 被留在 `$` 外面**：
#:
#:        `\varphi 80^{+0.025}_{-0.013}`  →  `\varphi $80^{+0.025}_{-0.013}$`
#:
#:    渲染出来是一串「\varphi」字母加一个公式，接口 200、库照样存进去。
#:    这正是 `_DIA_SPLIT_RE` 治的「φ 进公式、数字在外」的**镜像错误**。
#:
#: ★ 用 `(?![A-Za-z])` 而不是 `\b`：`\varphi80` 这种不带空格的写法，
#:   `a` 与 `8` 之间不构成词边界，`\b` 会判失败；而 `\varphifoo` 这种
#:   别的命令又必须排除 —— 恰好是前瞻能同时满足的两件事。
_DIA_TEX = r"\\varphi(?![A-Za-z])|\\phi(?![A-Za-z])|\\Phi(?![A-Za-z])"

#: 偏差项：`+0.025` / `- 0.01` / `+.05`，**小数位固定 2–3 位**。
#: ★ 限定 2–3 位是关键：`3+0.5-0.2` 这种算式里的小数只有 1 位，
#:   不会被误当成公差。
_TOL = r"[+\-]\s*\d*\.\d{2,3}"

#: 尺寸 + **上下两个偏差**（GB 的标准印法被拍平后的样子）。
_DIM_TWO_TOL_RE = re.compile(
    rf"(?<![\d.])(?:(?P<dia>[{_DIA_CLS}])\s*)?(?P<dim>\d+(?:\.\d+)?)"
    rf"\s*(?P<up>{_TOL})\s*(?P<down>{_TOL})(?![\d.])"
)

#: 尺寸 + 一个偏差 + 另一侧为 `0`（`φ50+0.025-0` / `φ50+0.025/0`）。
_DIM_ZERO_TOL_RE = re.compile(
    rf"(?<![\d.])(?:(?P<dia>[{_DIA_CLS}])\s*)?(?P<dim>\d+(?:\.\d+)?)"
    rf"\s*(?P<up>{_TOL})\s*[-/]\s*0(?![\d.])"
)

#: 尺寸 ± 偏差（`φ50±0.05`）。`±` 由 `_SAFE_RULES` 从 `+-`/`+/-` 转来。
_DIM_PM_RE = re.compile(
    rf"(?<![\d.])(?:(?P<dia>[{_DIA_CLS}])\s*)?(?P<dim>\d+(?:\.\d+)?)"
    rf"\s*±\s*(?P<tol>\d*\.?\d{{1,3}})(?![\d.])"
)

#: 直径 + 尺寸 +（可选）配合代号 `H7` / `H7/g6`。
_DIA_DIM_RE = re.compile(
    rf"(?<![{_DIA_CLS}A-Za-z0-9\\])(?P<dia>[{_DIA_CLS}])\s*"
    rf"(?P<dim>\d+(?:\.\d+)?)"
    rf"(?:\s*(?P<fit>[A-Za-z]{{1,2}}\d{{1,2}}(?:\s*/\s*[A-Za-z]{{1,2}}\d{{1,2}})?))?"
    rf"(?![\d.])"
)

#: 单位的上标写成普通数字（`mm2` / `m3`）。
_UNIT_POWER_RE = re.compile(
    r"(?<![A-Za-z])(?P<u>mm|cm|dm|km|kg|m|g)(?P<p>[23])(?![\dA-Za-z])"
)

#: 上游把 φ 单独包进公式、数字留在外面（`$\varphi $80mm`）—— 这是
#: 大模型「顺手帮个忙」的典型产物：φ 进了数学环境，80 没进去。
#: 先拆回 `φ80`，再让下面的规则整体重包。
_DIA_SPLIT_RE = re.compile(r"\$\s*\\varphi\s*\$\s*(?=\d)")

# ── 上下标结构（L0 · 矢量层，2026-11-10）──────────────────────────
#
# `formula_lexicon` 从 PDF span 的**字号 + 基线**判出「哪几个字是上标/下标」，
# 产出的是**中间形态**：`φ80^{+0.025}_{-0.013}`。
# 语义（`φ → \varphi`、`H7 → \mathrm`、包 `$…$`）仍然只在本文件一处。
#
# ★ 这两个正则只服务「外面已经是文本、里面带 `^{}`/`_{}`」这一种输入；
#   已写成 `\varphi 80^{+…}` 的（含反斜杠）由 `_DIA_TEX` 一并认下 ——
#   否则「模型给的是对的、我们反而把它拆坏」（见 `_DIA_TEX` 注释）。
_STRUCT_BASE_RE = re.compile(
    rf"(?<![\d.])(?:(?P<dia>[{_DIA_CLS}]|{_DIA_TEX})\s*)?"
    r"(?P<num>\d+(?:\.\d+)?)(?P<unit>mm|cm|dm|km|kg|g|m)?"
)

#: 紧跟在基准后面的上下标组。**必须紧邻**（不允许空格）—— 中间隔了空格的
#: `80 ^{2}` 更像排版失误，不是我们这一层能下结论的东西。
_STRUCT_GROUP_RE = re.compile(r"\^\{([^{}]{1,16})\}|_\{([^{}]{1,16})\}")

#: 上下标里只接受数值形态：`+0.025` / `-0.013` / `2`。
#: 含字母的一律不动（`^{H7}` 这种多半是别的东西被挂上来了）。
_STRUCT_VAL_RE = re.compile(r"^[+\-]?\s*\d*\.?\d+$")



def _split_math(text: str) -> list[tuple[bool, str]]:
    """把文本切成 `[(是否公式段, 片段)]`，公式段原样保留。"""
    out: list[tuple[bool, str]] = []
    pos = 0
    for m in _MATH_SPAN_RE.finditer(text):
        if m.start() > pos:
            out.append((False, text[pos:m.start()]))
        out.append((True, m.group(0)))
        pos = m.end()
    if pos < len(text):
        out.append((False, text[pos:]))
    return out


def _tol(s: str) -> str:
    """`- 0.01` → `-0.01`（TeX 里空格会被吃掉，留着只是干扰阅读）。"""
    return re.sub(r"\s+", "", s)


def _tex_dim(dia: str, dim: str, up: str = "", down: str = "",
             pm: str = "", fit: str = "") -> str:
    """拼一条尺寸标注的 TeX。`dia` 为空时按「无直径符号的尺寸」处理。"""
    head = f"\\varphi {dim}" if dia else dim
    if up or down:
        head += f"^{{{_tol(up)}}}_{{{_tol(down)}}}"
    elif pm:
        head += f"\\pm {pm}"
    if fit:
        # 配合代号要**正体**：`H7` 不是变量 H。斜体 H 在机加工语境里是错的。
        head += f"\\mathrm{{{_tol(fit)}}}"
    return f"${head}$"


def _tex_struct(dia: str, num: str, unit: str,
                up: str, down: str) -> str:
    """拼一条「已带上下标结构」的尺寸标注的 TeX。

    `dia` 为空 → 无直径符号；`unit` 为空 → 无量纲单位。
    """
    head = f"\\varphi {num}" if dia else num
    if unit:
        # 单位要正体：`mm` 不是三个变量相乘
        head += f"\\mathrm{{{unit}}}"
    if up:
        head += f"^{{{_tol(up)}}}"
    if down:
        head += f"_{{{_tol(down)}}}"
    return f"${head}$"


def _struct_pass(text: str) -> tuple[str, int]:
    """把 `φ80^{+0.025}_{-0.013}` 这类**已确定结构**的片段包成 TeX。

    ★★ 必须在 `to_tex()` 里**第一个**跑。否则 ⑤ `_DIA_DIM_RE` 会先把
      `φ80` 吃掉包成 `$\\varphi 80$`，剩下的 `^{+0.025}_{-0.013}` 漂在
      公式外面 —— 那正是「φ 进了公式、数字没进」的**镜像错误**
      （`_DIA_SPLIT_RE` 治的就是它的另一半）。
    """
    if "^{" not in text and "_{" not in text:
        return text, 0
    out: list[str] = []
    pos = 0
    count = 0
    for m in _STRUCT_BASE_RE.finditer(text):
        if m.start() < pos:
            continue
        up = down = ""
        cur = m.end()
        while True:
            g = _STRUCT_GROUP_RE.match(text, cur)
            if g is None:
                break
            val = (g.group(1) if g.group(1) is not None else g.group(2))
            is_up = g.group(1) is not None
            if not _STRUCT_VAL_RE.match(val.strip()):
                break
            if is_up:
                if up:
                    break
                up = val
            else:
                if down:
                    break
                down = val
            cur = g.end()
        if not up and not down:
            continue
        out.append(text[pos:m.start()])
        out.append(_tex_struct(m.group("dia") or "", m.group("num"),
                               m.group("unit") or "", up, down))
        pos = cur
        count += 1
    if not count:
        return text, 0
    out.append(text[pos:])
    return "".join(out), count


def to_tex(text: str) -> tuple[str, list[dict[str, Any]]]:
    """把**段外**的尺寸标注写成 TeX。返回 `(新文本, 改动明细)`。

    覆盖五种写法（都要求结构明确、不猜数字）：

    | 卷面 | TeX |
    | --- | --- |
    | `φ50+0.025-0.013` | `$\\varphi 50^{+0.025}_{-0.013}$` |
    | `φ50+0.025-0`     | `$\\varphi 50^{+0.025}_{0}$` |
    | `φ50±0.05`        | `$\\varphi 50\\pm 0.05$` |
    | `φ50H7/g6`        | `$\\varphi 50\\mathrm{H7/g6}$` |
    | `φ50`             | `$\\varphi 50$` |
    | `5mm2`            | `5$\\mathrm{mm}^{2}$` |

    ★ 幂等：改完的都在 `$…$` 里，第二次调用看不见它们。
    ★ 段外只认「结构明确」的形态；`+0.06` 单独漂着的不动（见 `suspects`
      的 `FORMULA_TOL_ORPHAN`）。
    """
    if not text:
        return text, []
    fixes: list[dict[str, Any]] = []
    out: list[str] = []

    def _note(label: str, n: int) -> None:
        if n:
            fixes.append({"rule": label, "count": n})

    # ① 先把「φ 进了公式、数字没进」拆回来。**必须在切段之前做** ——
    #    `$\varphi $` 本身就是一段合法的公式段，切完段就再也看不见它了
    #    （第一版就是这么写的，用例 `$\varphi $80mm` 原样返回）。
    n_split = len(_DIA_SPLIT_RE.findall(text))
    text = _DIA_SPLIT_RE.sub("φ", text)
    _note("拆回被 $ 切开的 φ", n_split)

    for is_math, seg in _split_math(text):
        if is_math:
            out.append(seg)
            continue
        s = seg

        # ①.5 已带上下标结构的尺寸（`φ80^{+0.025}_{-0.013}`）。
        #      来源：`formula_lexicon` 依据 PDF span 的**字号 + 基线**判出
        #      「哪几个字是上标/下标」—— 那是确定性证据，不是启发式。
        #      ★ 必须排在 ② 之前，理由见 `_struct_pass` 的注释。
        s, cnt = _struct_pass(s)
        _note("上下标结构 → $…^{+a}_{-b}$", cnt)

        # ② 尺寸 + 上下两个偏差
        cnt = 0
        def _two(m: re.Match[str]) -> str:
            nonlocal cnt
            cnt += 1
            return _tex_dim(m.group("dia") or "", m.group("dim"),
                            up=m.group("up"), down=m.group("down"))
        s = _DIM_TWO_TOL_RE.sub(_two, s)
        _note("尺寸+上下偏差 → $…^{+a}_{b}$", cnt)

        # ③ 尺寸 + 偏差 + 0
        cnt = 0
        def _zero(m: re.Match[str]) -> str:
            nonlocal cnt
            cnt += 1
            return _tex_dim(m.group("dia") or "", m.group("dim"),
                            up=m.group("up"), down="0")
        s = _DIM_ZERO_TOL_RE.sub(_zero, s)
        _note("尺寸+单偏差+0 → $…^{+a}_{0}$", cnt)

        # ④ 尺寸 ± 偏差
        cnt = 0
        def _pm(m: re.Match[str]) -> str:
            nonlocal cnt
            cnt += 1
            return _tex_dim(m.group("dia") or "", m.group("dim"),
                            pm=m.group("tol"))
        s = _DIM_PM_RE.sub(_pm, s)
        _note("尺寸±偏差 → $…\\pm a$", cnt)

        # ⑤ 直径 + 尺寸（+ 配合代号）
        cnt = 0
        def _dia(m: re.Match[str]) -> str:
            nonlocal cnt
            cnt += 1
            return _tex_dim(m.group("dia"), m.group("dim"),
                            fit=(m.group("fit") or "").replace(" ", ""))
        s = _DIA_DIM_RE.sub(_dia, s)
        _note("直径+尺寸 → $\\varphi 50$", cnt)

        # ⑥ 单位上标
        cnt = 0
        def _unit(m: re.Match[str]) -> str:
            nonlocal cnt
            cnt += 1
            return f"$\\mathrm{{{m.group('u')}}}^{{{m.group('p')}}}$"
        s = _UNIT_POWER_RE.sub(_unit, s)
        _note("单位上标 → $\\mathrm{mm}^{2}$", cnt)

        out.append(s)

    new_text = "".join(out)
    if digits_of(new_text) != digits_of(text):
        # ★ 与 `normalize()` 同一条：动了数字就整条退回，并把事实说出来。
        return text, []
    if not fixes:
        return text, []
    return new_text, fixes


#: 有歧义、只标记不自动改的形态。
#: 每条 = (正则, 码, 给的说明)。
#:
#: ★ `O`/`o` 夹在数字之间：机械卷里 `φ40` 被认成 `O40`、`0.05` 被认成 `O.05`
#:   都很常见；但 `M20O` 也可能真是个零件号 —— 所以只标。
#: ★ `l`/`I` 夹在数字之间：`1` 认成 `l` 是 OCR 头号错误。
#: ★ `mm2`/`m3`/`cm2`：应写成上标 `mm²`；单位里的数字不是数量，改成上标
#:   不会改变数值，但「2」到底是上标还是型号（`M8` vs `M8²`）需要人看一眼。
_SUSPECT_RULES: tuple[tuple[str, str, str], ...] = (
    (r"(?<=\d)[Oo](?=\d|\b)", "FORMULA_O_AS_ZERO", "数字中间有字母 O，可能是 0"),
    (r"(?<=\d)[lI](?=\d|\b)", "FORMULA_L_AS_ONE", "数字中间有 l/I，可能是 1"),
    # ★ 原规则是 `(?<=\d)\s*[,.，。]\s*(?=\d{2}\b)`，把 `0.85` / `50.000`
    #   这类**标准小数**也标成「写法可疑」。本平台录的是中职机械卷：
    #   公差常写三位小数（`φ50.000`），误报量极大。而误报的代价不是
    #   「多一条提示」，是老师从此忽略这一类提示 —— 同组里
    #   `FORMULA_O_AS_ZERO`（`1O` 认成 10）那类真错也会被一起忽略。
    #   只留「数字中间夹中文标点」这一种**必定是错**的形态：
    #   中文句号/逗号不会是小数点，也不会是千分位。
    (r"(?<=\d)[，。](?=\d)", "FORMULA_DECIMAL",
     "数字中间出现中文句号/逗号，应为小数点"),
    # ★ 不能用前导 `\b`：`50mm2` 里 `0` 与 `m` 都是词字符，`\b` 不成立，
    #   于是最该报的那条永远报不出来。改成「前面不是字母」。
    (r"(?<![A-Za-z])(?:mm|cm|dm|km|m|kg|g|s|min|h|N|Pa|kW|W|V|A)[23](?![0-9])",
     "FORMULA_UNIT_POWER", "单位的上标写成了普通数字（mm2 应为 mm²）"),
    (r"(?<![A-Za-z])[A-Za-z]{1,2}_\{?[A-Za-z0-9]", "FORMULA_SUBSCRIPT",
     "下标写法不统一（P_L / PL 混用）"),
    # ★★ 2026-11-07：**数字位置出现了 φ**。这不是 OCR 认错，是 PDF 文本层的
    #   字体映射坏了：卷面印的是 `+0.021`，抽出来是 `+0.φφφ`。
    #   实测批次 6039 第 31 题：卷面 `20 φ +0.021 / 0`，文本层
    #   `尺寸20φ 0φφφφ-0.021` —— 读起来像「零点 φφφ」，而任何文本手段都
    #   补不回那三位数字（`0.021` 是卷面印的，不是推得出来的）。
    #   ★ 只标记、不改：这条的价值是**让老师知道该去看原图**，而不是
    #     让程序猜一个公差值填进去。
    #   ★ 判据要**极窄**：只认「两个以上连着的 φ」与「小数点后紧跟 φ」。
    #     这两种形态在中文题干里不可能有别的意思。
    (r"φ{2,}|(?<=\d\.)φ", "FORMULA_GLYPH_LOST",
     "数字位置出现了 φ：PDF 文本层把几位数字吃成了 φ，请对照原图补"),
)


def digits_of(text: str) -> str:
    """抽出所有数字字符，用来做「数字序列不许变」的判据。"""
    return "".join(_DIGITS_RE.findall(text or ""))


def normalize(text: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """只改无歧义的写法。返回 `(新文本, 改动明细, 拒绝原因)`。

    ★ 改动明细的 `rule` 是给人看的短句，不是正则 —— 老师复核时看到
      `<= → ≤` 能判断对不对，看到 `re.sub(r'...')` 不能。
    """
    if not text:
        return text, [], []

    out = text
    fixes: list[dict[str, Any]] = []
    for pattern, repl, label in _SAFE_RULES:
        new = re.sub(pattern, repl, out)
        if new == out:
            continue
        # 逐处记：只记次数与样例，不记偏移 —— 偏移在多次替换后会漂，
        # 记了也复核不了。
        hits = len(re.findall(pattern, out))
        fixes.append({"rule": label, "count": hits})
        out = new

    new = _MULDOT_RE.sub(_MULDOT_SUB, out)
    if new != out:
        fixes.append({"rule": "数字之间的 x/* → ×",
                      "count": len(_MULDOT_RE.findall(out))})
        out = new

    rejected: list[str] = []
    if digits_of(out) != digits_of(text):
        # ★ 只可能是我们自己的规则动了数字（上面的规则都不该动）。
        #   真的发生了就整条退回原样，并把这个事实说出来 ——
        #   静默回退等于「改了但没告诉你」，下次还会踩。
        rejected.append(f"REJECTED_DIGITS: {digits_of(text)!r} → {digits_of(out)!r}")
        return text, [], rejected

    return out, fixes, rejected


def _mask_math(text: str) -> str:
    """把 `$…$` 段替换成**等长空格**。

    ★ 为什么可疑项要跳过公式段：`to_tex()` 把公差写成了
      `$\varphi 50^{+0.025}_{0}$`，段里全是运算符与小数；而可疑项规则
      （下标写法、单位上标…）都是照着「平文本」写的，在 TeX 源码上命中
      只会产出**假告警**。第一版把 `FORMULA_TOL_ORPHAN` 写在段内，结果
      每道公差题都被判成「公差被拍平了」—— 修好的那批全红。
      改成等长空格是为了让 `sample` 的位置与原文对得上（不重排）。
    """
    def _blank(m: re.Match[str]) -> str:
        return " " * (m.end() - m.start())
    return _MATH_SPAN_RE.sub(_blank, text)


def suspects(text: str) -> list[dict[str, Any]]:
    """有歧义的地方，**只标记**。返回 `[{code, hint, sample}]`（同类只留一条）。

    ★ 只在**公式段之外**找：段内是已经定稿的 TeX（见 `_mask_math`）。
    """
    if not text:
        return []
    outside = _mask_math(text)
    out: list[dict[str, Any]] = []
    for pattern, code, hint in _SUSPECT_RULES:
        m = re.search(pattern, outside)
        if m is None:
            continue
        out.append({"code": code, "hint": hint, "sample": m.group(0)[:24]})
    return out


#: 一条题里最多报几条（多了等于没报，老师会整段跳过）。
MAX_SUSPECTS_PER_ITEM = 2


def _apply_lexicon(text: str, lexicon: dict[str, str] | None) -> tuple[str, int]:
    """按结构词典把「拍平串」换成带 `^{}`/`_{}` 的中间形态。

    ★ **只换 `$…$` 段外**：段内是上游/老师写好的 TeX，动它就是二次加工。
    ★ **必须在 `normalize()` 之前**：词典的键是从 PDF span 文本直接 join
      出来的，与 `raw_segment` 原文逐字节同源；一旦先跑 `normalize()`
      （`Φ→φ`、`+-→±`、全角转半角），键就对不上了，整张词典静默失效。
      变体字符交给随后的 `normalize()` 统一 —— 它本来就干这个。
    """
    if not text or not lexicon:
        return text, 0
    keys = sorted((k for k in lexicon if k), key=len, reverse=True)
    out: list[str] = []
    hits = 0
    for is_math, seg in _split_math(text):
        if is_math:
            out.append(seg)
            continue
        for key in keys:
            if key in seg:
                hits += seg.count(key)
                seg = seg.replace(key, lexicon[key])
        out.append(seg)
    return "".join(out), hits


def enhance_fields(
    fields: dict[str, str],
    lexicon: dict[str, str] | None = None,
) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]]]:
    """对一题的若干文本字段做增强。返回 `(字段, fixes, suspects)`。

    `fields` 的键是字段名（`stem` / `option_A` / `answer` / `explanation`），
    值是要处理的文本。**空值原样返回**，不新增键。

    `lexicon` 是**可选的**结构词典（`{拍平串: 带 ^{} _{} 的形态}`），
    由 `extract.py` 从 PDF span 的字号与基线算出，随 `meta` 一路传到这里。
    ★ 传 `None` 时逐字节等于旧行为 —— OCR 通道、后端重切、手动框选
      都走这条路（那里没有结构证据，不许伪造）。

    ★ 顺序是「先按原图结构还原上下标，再统一符号，最后定结构」：
      `_apply_lexicon()` 用的是**原文逐字节匹配**的键，必须最先跑；
      `normalize()` 把 `Φ`→`φ`、`+-`→`±`、`3x5`→`3×5`；
      `to_tex()` 才认得出这些符号该摆成上标还是下标 —— 反过来是先定结构、
      再统一符号，`Φ50±0.05` 就会因为写的是 `Φ` 而整条漏掉。
    """
    out: dict[str, str] = {}
    fixes: list[dict[str, Any]] = []
    marks: list[dict[str, Any]] = []
    for key, value in fields.items():
        if not isinstance(value, str) or not value:
            out[key] = value
            continue
        new, hits = _apply_lexicon(value, lexicon)
        if hits:
            # ★ 老师必须看得见「系统动了哪几个字」。这条与 `FORMULA_TEXT_FIXED`
            #   同级进 fixes，不是内部日志。
            fixes.append({"field": key,
                          "rule": "上下标按原图结构还原（字号+基线）",
                          "count": hits})
        new, f, _rej = normalize(new)
        new, tf = to_tex(new)
        out[key] = new
        for item in (*f, *tf):
            fixes.append({"field": key, **item})
        for s in suspects(new):
            if len(marks) >= MAX_SUSPECTS_PER_ITEM:
                break
            marks.append({"field": key, **s})
    return out, fixes, marks

