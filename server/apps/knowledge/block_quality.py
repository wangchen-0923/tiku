# -*- coding: utf-8 -*-
"""块质量档案与引文四档归因（方案 49 §B5）。

★★ 为什么要有这一层

  现状 `verify_quote()` 是**纯子串匹配**：只问「这串字在不在块里」，
  不问「这句话对不对」。于是块里错一个字时：

      块原文：…安装时将内圈压人轴颈…
      引文「…压人轴颈」→ QUOTE_FOUND      （照抄错字，满分通过）
      引文「…压入轴颈」→ QUOTE_NOT_FOUND  （纠正错字，反判伪证据 + 降权）

  越严格越糟。所以必须把「二值判定」改成「先归因、再定分」：
  先看差异有多小、再看命中位置是不是污染带、最后才决定罚谁。

★ 分工边界（不可越界）：
  · 字符级差异 → **规则**（滑动窗口相似度）。向量对错字不敏感、对改写过敏。
  · 「意思是否等价」→ **AI**（PARAPHRASE 档才调用）。
"""
from __future__ import annotations

import difflib
import re
import unicodedata

# ── 匹配档 ──
TIER_EXACT = "EXACT"            # 逐字命中
TIER_NEAR = "NEAR_MISS"         # 疑似块错字/标点差异（0.90–0.999）
TIER_PARAPHRASE = "PARAPHRASE"  # 同义改写（0.60–0.90）
TIER_FABRICATED = "FABRICATED"  # 无出处（<0.60）

#: 阈值。★ 用真库 40 块抽样标定（`tmp/_exp_calib.py`）：
#:   照抄 40/40 全 1.00；1 个形近字 0.92–0.96；3 字扰动 0.80–0.96；
#:   跨块抄一句中位 0.17。
#: 0.90 把「错字级差异」与「改写」分开，0.60 把「改写」与「编造」分开。
NEAR_THRESHOLD = 0.90
PARAPHRASE_THRESHOLD = 0.60

#: 引文因子的取值（最终 confidence 是四因子加权，见 `confidence_of`）
TIER_FACTOR = {
    TIER_EXACT: 1.00,
    TIER_NEAR: 0.95,        # 命中干净区间时：算模型的轻微改写
    TIER_PARAPHRASE: 0.80,
    TIER_FABRICATED: 0.00,
}

#: 四因子权重（初值，不是真理；调参判据见方案 §B5.11）
W_CITATION = 0.40
W_BLOCK = 0.25
W_ANCHOR = 0.20
W_CONSISTENCY = 0.15


def norm_for_match(s: str) -> str:
    """与 `services._norm_for_quote_match` 完全同构（索引前先保持行为一致）。"""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).lower()
    return "".join(
        ch for ch in s
        if not ch.isspace() and unicodedata.category(ch)[0] not in ("P", "S")
    )


def best_ratio(quote: str, block_text: str) -> float:
    """引文与块内**等长窗口**的最佳相似度。

    ★ 为什么不用整块相似度：块 167–1400 字、引文 20–80 字，
      整块比会被长度差稀释到 0.4 以下（实测旧的 SequenceMatcher 最高 0.41）。
    ★ 为什么不用 `find_longest_match` 覆盖率：它把「引文有一半没出现」
      也算高分，分不清「改了几个字」与「只抄了半句」。
    """
    nq = norm_for_match(quote)
    nb = norm_for_match(block_text)
    if not nq or not nb:
        return 0.0
    if nq in nb:
        return 1.0
    L = len(nq)
    if len(nb) <= L:
        return difflib.SequenceMatcher(None, nq, nb, autojunk=False).ratio()
    best = 0.0
    sm = difflib.SequenceMatcher(None, autojunk=False)
    sm.set_seq2(nq)
    for i in range(0, len(nb) - L + 1):
        sm.set_seq1(nb[i:i + L])
        r = sm.ratio()
        if r > best:
            best = r
            if best >= 0.999:
                break
    return best


def tier_of(quote: str, block_text: str) -> tuple[str, float]:
    """返回 (档位, 相似度)。"""
    ratio = best_ratio(quote, block_text)
    if ratio >= 0.999:
        return TIER_EXACT, 1.0
    if ratio >= NEAR_THRESHOLD:
        return TIER_NEAR, round(ratio, 4)
    if ratio >= PARAPHRASE_THRESHOLD:
        return TIER_PARAPHRASE, round(ratio, 4)
    return TIER_FABRICATED, round(ratio, 4)


def hit_dirty_span(quote: str, block_text: str, defects: list[dict]) -> bool:
    """引文的最佳命中窗口是否与「污染带」交叠。

    ★ 判据：找到引文在块中的最佳窗口起点，看它与任一 HEADER/NOISE 缺陷带
      是否相交。交叠 → 这次"不命中"很可能是块的问题，不该罚模型。
    ★ 只看 HEADER/NOISE：TAIL 是零宽边界标记，它说明"结尾被切断"，
      不影响窗口内的字是否可信。
    """
    spans = [(d["start"], d["end"]) for d in (defects or [])
             if d.get("code") in ("HEADER", "NOISE") and d.get("end", 0) > d.get("start", 0)]
    if not spans:
        return False
    nq = norm_for_match(quote)
    nb = norm_for_match(block_text)
    if not nq or not nb:
        return False
    # ★ 坐标必须统一：缺陷带是**原文坐标**，归一化坐标要先按比例映射回去。
    #   直接拿归一化位置去比原文区间，会把「命中脏带」判成 False（实测坑）。
    scale = len(block_text) / max(len(nb), 1)
    if nq in nb:
        pos = nb.find(nq)
        lo = int(pos * scale)
        hi = int((pos + len(nq)) * scale) + 1
        return any(lo < e and hi > s for s, e in spans)
    L = len(nq)
    best_i, best_r = 0, 0.0
    sm = difflib.SequenceMatcher(None, autojunk=False)
    sm.set_seq2(nq)
    for i in range(0, max(1, len(nb) - L + 1)):
        sm.set_seq1(nb[i:i + L])
        r = sm.ratio()
        if r > best_r:
            best_r, best_i = r, i
    if best_r < PARAPHRASE_THRESHOLD:
        return False
    lo, hi = int(best_i * scale), int((best_i + L) * scale) + 1
    return any(lo < e and hi > s for s, e in spans)


def block_factor(grade: str, dirty_hit: bool) -> float:
    """块质量因子。

    ★ 只有**结构性废块（C）**才记 0；B（有污染但正文完整）仍可引用，
      只是引文落在污染带时不归罪模型。
    """
    if grade == "C":
        return 0.0
    if dirty_hit:
        return 0.85
    return 1.0 if grade == "A" else 0.95


def consistency_factor(question_type: str, stem: str, options: dict, answer: str) -> float:
    """题设参数自洽因子（规则，不走 AI）。

    ★ 判据：题面出现 ≥2 个数、正确选项是纯数值时，该数值必须能由题面参数
      的**基础运算**（两两相减/相加）得到。
    ★ 它的能力边界必须说清：**只能判「不可能」，不能判「正确」**——
      干扰项若恰好等于某两个参数的差，同样会给 1.0（例如 40.018−40=0.018）。
      这是刻意的：判"哪个答案对"需要解题，那是 AI 的活；这里只拦
      「题面参数推不出这个数」这类硬错。
    ★ 非计算题（选项含文字）一律给 1.0——不惩罚，因为「自洽」对它无意义。
    """
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", stem or "")]
    if len(nums) < 2:
        return 1.0
    try:
        raw = re.sub(r"[^\d.]", "", (options or {}).get(answer) or "")
        if not raw:
            return 1.0
        val = float(raw)
    except (TypeError, ValueError):
        return 1.0
    cands = set()
    for a in nums:
        for b in nums:
            if a == b:
                continue
            cands.add(round(abs(a - b), 6))
            cands.add(round(a + b, 6))
    return 1.0 if any(abs(val - c) < 1e-6 for c in cands) else 0.0


def anchor_factor(fact_anchors: list[str], block_anchors: list[dict]) -> float:
    """事实锚点因子。

    ★ 只判**事实锚点**（牌号/标准号/公差等级/材料硬度）：必须在所引块的
      `quality_anchors` 里出现。
    ★ **题设参数不在此列**——`φ40 mm`、`40.018 mm` 这类是题目自设条件，
      要求它们有出处等于禁止出计算题（实测 94% 的生成题数值都是自设的）。
    """
    if not fact_anchors:
        return 1.0
    have = {str(a.get("value") or "") for a in (block_anchors or [])}
    miss = [a for a in fact_anchors if a not in have]
    return 0.3 if miss else 1.0


def confidence_of(
    *, model_confidence: float, citation_factor: float, block: float,
    anchor: float = 1.0, consistency: float = 1.0,
) -> float:
    """四因子加权置信度。

    ★ 与旧实现的本质差别：旧的是「模型自报 0–1，失败就 ×0.7」——
      不可解释、无法复算；这里是**校验产出**，每一项都能单独落库、单独解释。
    """
    val = (
        W_CITATION * citation_factor
        + W_BLOCK * block
        + W_ANCHOR * anchor
        + W_CONSISTENCY * consistency
    )
    return round(max(0.0, min(1.0, val)), 4)


#: 连续 ≥12 位数字：表格被 OCR 拉平后，一行尺寸值会连成 18 位串，
#: 与身份证号形态完全一致 —— 出站校验（`audit_leak`）会判成 PII 泄漏并拦下整次调用。
#: 这对模型毫无信息量（它读不出「112 132 152」这种粘连串的含义），
#: 故在**送模型前**把它压成占位符。★ 不是放宽 PII 闸门，是喂进去的文本更干净。
_LONG_DIGITS = re.compile(r"\d{12,}")


def shrink_digit_runs(text: str) -> str:
    """把 ≥12 位的连续数字压成 `<N位数字>`。

    ★ 只在**送模型**的文本上做；原文块一个字不动（`block.text` 是引文基准）。
    """
    return _LONG_DIGITS.sub(lambda m: f"<{len(m.group(0))}位数字>", text or "")
