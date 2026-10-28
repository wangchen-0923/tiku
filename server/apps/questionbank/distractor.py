"""干扰项四规则（D5）· 确定性检查，零 AI 成本。

★★ 为什么需要这个文件

  题库有「难度」这个浮点字段，但没有任何**干扰项质量**的度量。
  而弱干扰项的特征是公认的、可机械判定的：

    1. **送分项**         「以上都对」「都不正确」——学生不用懂也能排除
    2. **答案回显**       正确选项的原文直接出现在题干里
    3. **长度泄题**       正确项比所有干扰项长一倍以上（或短一半以下）
    4. **极性一边倒**     全部干扰项都是否定说法，只有正确项是肯定的

  这四类都不需要模型、不需要统计，纯字符串规则就能查出来。
  在此之前**一条都没有**：AI 提示词里写了「不能出现以上都对这类送分项」，
  但落库时没有任何校验，模型写了就存了。

★★ 为什么只告警、不阻断

  这四条都是**可疑**而不是**错误**：
    · 数学题的「以上都不对」有时是唯一正确的表述方式；
    · 判断题改编成选择题时，干扰项天然会带否定词；
    · 正确项长一点常常是因为它需要给出完整条件。

  阻断会把老师逼到「为了让系统放行而改写本来正确的题」，
  那比不检查更糟。所以产出的是**提示**，由老师决定要不要改。

★ 也不写进数据库：题干一改，结论就过期。每次按当前内容现算。
"""

from __future__ import annotations

import statistics
import unicodedata
from typing import Any

#: 送分项的字面特征。命中即报 —— 这类选项**没有任何判别力**。
#: ★ 不收「都」「全」这类单字：它们会误伤「都是铝合金」这种正常表述。
SENTINEL_PATTERNS: tuple[str, ...] = (
    "以上都", "以上均", "以上各项", "以上答案", "以上说法",
    "都不对", "都不正确", "均不正确", "全部正确", "全都不",
    "以上皆", "都正确", "都错误",
)

#: 否定词。用于判断「极性一边倒」。
#: ★ 单字「不」会命中「不断」「不同」这类正常词，所以先查双字词，
#:   再看单字 —— 见 `_has_negation`。
NEGATION_PHRASES: tuple[str, ...] = (
    "不是", "不能", "不会", "不对", "不可", "不要", "不用",
    "没有", "无关", "无法", "不应", "不必", "不宜", "不允许",
)

#: 正确项回显的最小长度：太短的选项（「A」「是」）本来就会出现在题干里。
ECHO_MIN_CHARS = 4

#: 长度泄题的倍数：正确项 ≥ 干扰项中位数的 N 倍，或 ≤ 1/N。
LENGTH_RATIO = 2.0

#: 长度判据只在选项有足够长度差时才用（都很短时倍数没有意义）。
LENGTH_MIN_GAP = 6

RULE_SENTINEL = "SENTINEL"
RULE_ECHO = "ECHO"
RULE_LENGTH = "LENGTH"
RULE_POLARITY = "POLARITY"

#: 题型白名单：只有选择题才有「干扰项」这个东西。
_CHOICE_TYPES = frozenset({"SINGLE_CHOICE", "MULTIPLE_CHOICE"})


def _norm(text: str) -> str:
    """归一化：全半角统一 + 去掉所有标点与空白。

    ★ 为什么要去标点：`「升角小于当量摩擦角。」` 与
      `「升角小于当量摩擦角」` 在老师眼里是同一句话，
      只差一个句号就判不出回显，等于漏检。
    """
    s = unicodedata.normalize("NFKC", text or "")
    out = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat.startswith("P") or cat.startswith("Z") or cat.startswith("S"):
            continue
        out.append(ch)
    return "".join(out).strip().lower()


def _has_negation(norm: str) -> bool:
    if any(p in norm for p in NEGATION_PHRASES):
        return True
    # ★ 兜底看单字「不」：中文里「不」几乎只作否定用。
    #   会误伤「不断」「不同」，但那两个词的语境里「选项是错的」
    #   这个判断仍然成立得八九不离十 —— 这里只要「可疑」不需要精确。
    return "不" in norm


def _median(values: list[int]) -> float:
    return float(statistics.median(values)) if values else 0.0


def check_distractors(
    *,
    question_type: str,
    stem_text: str,
    options: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """检查一道选择题的干扰项质量。

    参数：
        `question_type`  —— 非选择题直接返回空列表（没有干扰项）
        `stem_text`      —— 题干纯文本
        `options`        —— `[{"label": "A", "content_text": "...",
                              "is_correct": bool}, ...]`

    返回问题列表（空列表 = 没发现问题）。每项：
        `{"rule": RULE_*, "message": "给老师看的一句话",
          "labels": ["B", "C"]}`
    """
    if question_type not in _CHOICE_TYPES:
        return []

    opts = [
        {
            "label": str(o.get("label") or "").strip().upper(),
            "text": str(o.get("content_text") or o.get("text") or "").strip(),
            "is_correct": bool(o.get("is_correct")),
        }
        for o in (options or [])
    ]
    opts = [o for o in opts if o["text"]]
    if len(opts) < 2:
        return []

    issues: list[dict[str, Any]] = []
    correct = [o for o in opts if o["is_correct"]]
    wrong = [o for o in opts if not o["is_correct"]]

    # ── 规则 1：送分项 ──
    hits = [
        o["label"] for o in opts
        if any(p in _norm(o["text"]) for p in SENTINEL_PATTERNS)
    ]
    if hits:
        issues.append({
            "rule": RULE_SENTINEL,
            "message": "有「以上都对/都不对」这类选项，学生不用懂也能排除",
            "labels": hits,
        })

    # 没有正确项时后面的规则都无从谈起（那是另一类问题，由答案校验负责）
    if not correct or not wrong:
        return issues

    correct_norm = _norm(correct[0]["text"])

    # ── 规则 2：正确答案在题干里被回显 ──
    stem_norm = _norm(stem_text)
    if len(correct_norm) >= ECHO_MIN_CHARS and correct_norm in stem_norm:
        issues.append({
            "rule": RULE_ECHO,
            "message": "正确选项的原文直接出现在题干里，不用思考就能选",
            "labels": [correct[0]["label"]],
        })

    # ── 规则 3：长度泄题 ──
    correct_len = len(correct_norm)
    wrong_lens = [len(_norm(o["text"])) for o in wrong]
    mid = _median(wrong_lens)
    if mid > 0 and abs(correct_len - mid) >= LENGTH_MIN_GAP:
        if correct_len >= mid * LENGTH_RATIO:
            issues.append({
                "rule": RULE_LENGTH,
                "message": (
                    f"正确项明显比其他选项长（{correct_len} 字 vs 约 "
                    f"{mid:.0f} 字），学生看长度就能猜"
                ),
                "labels": [correct[0]["label"]],
            })
        elif correct_len * LENGTH_RATIO <= mid:
            issues.append({
                "rule": RULE_LENGTH,
                "message": (
                    f"正确项明显比其他选项短（{correct_len} 字 vs 约 "
                    f"{mid:.0f} 字），学生看长度就能猜"
                ),
                "labels": [correct[0]["label"]],
            })

    # ── 规则 4：极性一边倒 ──
    wrong_neg = [_has_negation(_norm(o["text"])) for o in wrong]
    correct_neg = _has_negation(correct_norm)
    if wrong_neg and all(wrong_neg) and not correct_neg:
        issues.append({
            "rule": RULE_POLARITY,
            "message": "所有干扰项都是否定说法、只有正确项是肯定的，挑「没有不字的」就能选对",
            "labels": [o["label"] for o in wrong],
        })
    elif wrong_neg and not any(wrong_neg) and correct_neg:
        issues.append({
            "rule": RULE_POLARITY,
            "message": "所有干扰项都是肯定说法、只有正确项是否定的，方向反了同样好猜",
            "labels": [o["label"] for o in wrong],
        })

    return issues


def quality_warnings(
    *,
    question_type: str,
    stem_text: str,
    options: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """给接口响应用的薄封装（名字更直白：这是提示，不是错误）。"""
    return check_distractors(
        question_type=question_type, stem_text=stem_text, options=options
    )
