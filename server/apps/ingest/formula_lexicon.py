"""从 PDF 文本层的 span 结构还原上下标（L0 · 矢量层）。

## 为什么需要这一层

`extract.py` 把一行里所有 span 的文本 `"".join(...)` 成一个字符串，
**上下标在这一步就没了**。之后无论 `formula.to_tex()` 的正则写得多聪明、
VLM 把那一块图看多少遍，都只能**猜**「`+0.025` 与 `-0.013` 是上下偏差
还是两个加数」。

而这件事在 PDF 里是**确定的**：上标的字号更小、基线更高。
`get_text("dict")` 本来就把 `size` / `flags` / `origin` 都给了，
只是从来没人读过（2026-11-10 全仓 grep：零命中）。

所以本模块**只有一个职责**：判断哪几个字是上标 / 下标，
输出带 `^{}` `_{}` 的**中间形态**。

    φ80  [+0.025(小号,基线偏高)]  [-0.013(小号,基线偏低)]
        →  `φ80^{+0.025}_{-0.013}`

`φ → \\varphi`、`H7 → \\mathrm`、包 `$…$`、数字守恒检查**仍然全部由
`formula.to_tex()` 一处负责** —— 语义只许有一个出口。

## 硬约束

· **字符一个不增不删**：`flat` 必须是原文的连续子串（块内 span 在行内
  连续，而 `lines[i]` 就是同一批 span 的 join，所以天然成立）。
· **不明结构不猜**：字号虽小但基线没偏移（小号字、脚注）一律判 `sup=0`。
  宁可退回正则启发式，也不给一个「看起来像上标」的东西 —— 因为它的下游
  是 `$…$`，写错了老师看不出来。
· **OCR 通道没有 `size`/`origin`** → 本模块**不产出任何块**（`build()`
  返回空 dict）。调用方据此走原路，**不许**用「行内最小字号」这类推测
  去伪造结构。
· **同一拍平串有两种结构 → 整条放弃**（记 `clash`）。一份卷子里同一个
  数字串出现在两种上下标形态下，说明它不唯一，交回 `_TOL` 位数启发式。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

#: 小于主字号的这个比例，才可能是上下标。Word/WPS 导出的上下标通常是
#: 主字号的 **58%**，0.86 留了足够余量给「排版微调过字号」的卷子。
MIN_SUP_RATIO = 0.86

#: 基线抬升 / 下降相对**主字号**的阈值（PDF 坐标 y 向下，故上标 y 更小）。
SUP_RISE = 0.12
SUB_DROP = 0.10

#: 上下标与基准 span 在 x 上的最大间隙（相对主字号）。
#: 超过就不挂 —— 否则行尾一个小号字会被挂到行首的尺寸上去。
MAX_GAP_RATIO = 1.2

#: 上下标文本的合法形态：纯数字、带符号小数。**不带字母** ——
#: `mm` 后面的 `2` 是幂次、`R` 后面的 `1` 是下标，都在这个范围内；
#: 而 `φ50` 后面跟的 `H7` 是配合代号（同字号、同基线），根本走不到这里。
_TOL_RE = re.compile(r"^[+\-]?\s*\d*\.?\d+$")


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out


def _text(span: dict[str, Any]) -> str:
    return str(span.get("text") or "")


#: 主字号至少要占版面宽度的这个比例，才当得起「正文」。
#:
#: ★ 这个数是被两次翻车逼出来的，别再随手改：
#:   · 按**字符数**加权中位数 → `φ80^{+0.025}_{-0.013}` 里上下标占 10/17 个字符，
#:     中位数落到 6.1，正文被判成上标，整行零产出；
#:   · 改按**墨迹宽度**加权中位数 → `φ50+0.02-0.1` 里上下标合计 32pt、
#:     正文只有 30pt，中位数**又一次**落到小字号上。
#:   两次都是同一种错：**上下标可以比正文更宽、字数更多**，
#:   任何「加权中位数」都会被它们拖过去。
#:
#:   真正的定义是「这一行**主体**用的字号」= 覆盖版面达到显著份额的**最大**
#:   字号。取「最大」是因为上下标恒小于正文（正向不可能）；而「达到份额」
#:   这一步把「个别误标成大字的 span」挡在外面。
MIN_BODY_SHARE = 0.25

#: 词典键的最短长度。低于它的块只有在「基准带数字」时才放行 ——
#: 见 `blocks_of()` 里那条安全阀的说明（`Z1` vs `Z10`）。
MIN_SAFE_FLAT = 4


def dominant_size(spans: Iterable[dict[str, Any]]) -> float:
    """行主字号 = 覆盖版面达到 `MIN_BODY_SHARE` 的**最大**字号。

    没有任何字号达到份额时退回「最大字号」—— 那种情况下上下标占了绝大部分
    版面，正文本来就只能是最大的那个。
    """
    widths: dict[float, float] = {}
    for span in spans:
        size = _num(span.get("size"))
        text = _text(span)
        if size <= 0 or not text.strip():
            continue
        width = _num(span.get("x1")) - _num(span.get("x0"))
        weight = width if width > 0 else float(len(text))
        widths[size] = widths.get(size, 0.0) + max(weight, 0.0)
    if not widths:
        return 0.0
    total = sum(widths.values())
    if total <= 0:
        return max(widths)
    for size in sorted(widths, reverse=True):
        if widths[size] / total >= MIN_BODY_SHARE:
            return size
    return max(widths)


def dominant_origin(spans: Iterable[dict[str, Any]]) -> float:
    """主基线：主字号那一档 span 的 `origin_y` 中位数。

    ★ 只取「字号接近主字号」的 span 算基线 —— 把上标也平均进来会让基线
      向中间靠，抬升量变小，上下标反而判不出来。
    """
    items = [(_num(s.get("origin_y")), _num(s.get("size"))) for s in spans]
    items = [(y, z) for y, z in items if y > 0 and z > 0]
    if not items:
        return 0.0
    base = dominant_size(spans)
    if base <= 0:
        return 0.0
    main = sorted(y for y, z in items if z >= base * MIN_SUP_RATIO)
    if not main:
        main = sorted(y for y, _z in items)
    return main[len(main) // 2]


def classify(spans: list[dict[str, Any]]) -> list[int]:
    """给一行里的每个 span 判上下标：`1` 上标 / `-1` 下标 / `0` 正常。

    ## 判据的优先级（被真实卷子教出来的）

    1. **字号必须更小**，才有资格被讨论。这一条是前置条件，不是并列条件。
    2. 再比基线：抬升 → 上标，下降 → 下标。
    3. `flags & 1`（PDF 自标的「上标」）只在「字号已经更小、但基线偏移
       不明显」时兜底。

    ★★ `flags & 1` **绝不能单独采信** —— 真实卷子上它经常是反的，
      而且反得毫无规律：
        · asset 13836（2022 浙江省高校招生职业技能理论考试·机械识图）
          1285 个 span 里 **509 个带 `flags=5`**（serifed + 上标位），
          逐行看全是 `'答题前'` `'准考证号'` 这类**同字号正文**；
        · 第一版把这条放在最前面（「PDF 自己标的就采信」），结果整行
          正文被判成上标，`blocks_of()` 再因为「基准必须以数字结尾」
          全部丢弃 —— 表现是 `lexicon = 0`，看着像「这卷子本来就没有
          上下标」，**完全查不出来**。
      Word/WPS 导出时把上标位设到整段正文上，是这类 PDF 的通病。
    """
    base_size = dominant_size(spans)
    base_y = dominant_origin(spans)
    out: list[int] = []
    for span in spans:
        size = _num(span.get("size"))
        # ① 前置条件：字号必须更小。不小就一定是正文，不管 flags 说什么。
        if base_size <= 0 or size <= 0 or size > base_size * MIN_SUP_RATIO:
            out.append(0)
            continue
        oy = _num(span.get("origin_y"))
        rise = base_y - oy if (oy > 0 and base_y > 0) else 0.0
        # ② 基线：这是唯一「物理」的证据
        if base_y > 0 and oy > 0:
            if rise >= base_size * SUP_RISE:
                out.append(1)
                continue
            if rise <= -base_size * SUB_DROP:
                out.append(-1)
                continue
        # ③ 字号小 + 基线不明显 + PDF 自标上标 → 采信
        if int(_num(span.get("flags"))) & 1:
            out.append(1)
        else:
            # 字号小但基线没动、也没自标：小号注释、脚注、缩放正文 → 不是上下标
            out.append(0)
    return out


def _gap_ok(left: dict[str, Any], right: dict[str, Any], size: float) -> bool:
    """判定「这个上下标紧跟着那个基准」。

    ★★ 下界必须有**负数余量**：真卷子上 `Z` 与下标 `1` 的 x 区间是**重叠**的
      （`Z` 斜体出锋、下标往里收），实测 asset 13836：`Z` 结束在 781.39、
      下标 `1` 从 778.27 开始 → 间隙 **-3.12**。第一版下界写成 `-0.6`，
      于是所有下标都被判成「不相邻」，`Z₁ Z₂ Z₃` 一个都提不出来，
      而 `lexicon` 只是安静地等于 0。
    """
    gap = _num(right.get("x0")) - _num(left.get("x1"))
    if size <= 0:
        size = 1.0
    return -0.6 * size <= gap <= max(MAX_GAP_RATIO * size, 1.5)


def _block_tex(base: str, sups: str, subs: str) -> str:
    """拼中间形态。**只加结构，不加/不减任何字符。**"""
    out = base
    if sups:
        out += "^{%s}" % sups
    if subs:
        out += "_{%s}" % subs
    return out


def blocks_of(spans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把一行拆成若干「基准 + 上下标」块。返回 `[{flat, tex, sup, sub}]`。

    块内 span 在行内**连续**，所以 `flat`（按视觉顺序 join）一定是原文的
    连续子串 —— 这是后面能在 `raw_segment` 里 `replace` 命中的前提。
    """
    flags = classify(spans)
    base_size = dominant_size(spans)
    if base_size <= 0:
        return []

    out: list[dict[str, Any]] = []
    i = 0
    n = len(spans)
    while i < n:
        # 孤儿的上下标（前面没有基准）→ 跳过，不猜它属于谁
        if flags[i] != 0:
            i += 1
            continue
        base = spans[i]
        sups: list[str] = []
        subs: list[str] = []
        prev = base
        j = i + 1
        while j < n and flags[j] != 0:
            if not _gap_ok(prev, spans[j], base_size):
                break
            piece = _text(spans[j])
            if not _TOL_RE.match(piece.strip()):
                break
            (sups if flags[j] > 0 else subs).append(piece)
            prev = spans[j]
            j += 1
        if not sups and not subs:
            i += 1
            continue

        sup_text = "".join(sups).strip()
        sub_text = "".join(subs).strip()
        base_text = _text(base)
        # 基准必须具备「尺寸/量值」的形状：以数字或字母结尾
        if not re.search(r"[0-9A-Za-z]$", base_text.strip()):
            i = j
            continue
        # 结构必须明确：上下标各最多一段，且拼起来都是数字形态
        if (sup_text and not _TOL_RE.match(sup_text)) or (
                sub_text and not _TOL_RE.match(sub_text)):
            i = j
            continue

        flat = "".join(_text(s) for s in spans[i:j])
        # ★★ 安全阀（很短但要命）：词典最终靠 `str.replace` 落到题干上，
        #    太短的键会从更长的词里被切走 —— `Z1` 在 `Z10` 里也会命中，
        #    变成 `Z_{1}0`。所以「键短于 4 且基准不含数字」的块一律不产出。
        #    代价是齿轮齿数 `Z₁ Z₂ Z₃` 这类短变量下标提不出来（保持原样，
        #    是**漏**不是**错**）；收益是绝不会把 `Z10` 改成 `Z₁0`。
        if len(flat) < MIN_SAFE_FLAT and not re.search(r"\d", base_text):
            i = j
            continue
        out.append({
            "flat": flat,
            "tex": _block_tex(base_text, sup_text, sub_text),
            "sup": sup_text,
            "sub": sub_text,
        })
        i = j
    return out


def build(line_spans: Iterable[list[dict[str, Any]]]) -> dict[str, str]:
    """整份文件 → `{拍平原串: 中间形态}`。

    ★ 冲突（同一拍平串对应两种结构）整条丢弃：宁可退回正则启发式，
      也不许在两种可能里挑一个 —— 挑错了就是题干里的静默错字。
    """
    out: dict[str, str] = {}
    clash: set[str] = set()
    for spans in line_spans:
        if not spans:
            continue
        for blk in blocks_of(list(spans)):
            flat = blk["flat"]
            tex = blk["tex"]
            if not flat or flat == tex:
                continue
            if flat in clash:
                continue
            if flat in out and out[flat] != tex:
                out.pop(flat, None)
                clash.add(flat)
                continue
            out[flat] = tex
    return out
