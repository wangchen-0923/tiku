"""答案展示文本的**唯一**派生函数。

★ 为什么抽成公共函数：
  题库创建/修订、试卷导出、答案 PDF 三处都要把 `answer`（JSON）
  变成「人能读的答案」。各写一套必然出现「卷面答案 A、答案页 AC」这种
  对不上的情况（本项目在选项排版上已经因为两套口径返工过）。

  所以 `QuestionService._answer_text()` 也委托到这里，不再保留第二套规则。
"""

from __future__ import annotations

from typing import Any

from apps.common.constants import QuestionType


def _sub_key_order(key: Any) -> tuple[int, Any]:
    """小问序号排序：数字键按数值、其余按字符串。

    ★ 不排序会按 JSON 插入顺序输出 —— 而字典在 PG 里是 `jsonb`，
      键序不保证稳定。表现是同一道题两次打开答案顺序不一样，
      且没有任何地方报错。
    """
    s = str(key)
    if s.isdigit():
        return (0, int(s))
    return (1, s)


def _sub_value_text(value: Any) -> str:
    """把一个小问的答案值转成一行文本（容忍裸串 / 数字 / 列表 / 嵌套对象）。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "".join(str(x) for x in value)
    if isinstance(value, dict):
        for k in ("text", "value", "answer"):
            if value.get(k) not in (None, ""):
                return _sub_value_text(value[k])
    return ""


def answer_text_of(question_type: str, answer: dict[str, Any] | None) -> str:
    """按题型把 `answer` JSON 派生成展示文本。

    ★★ B3（2026-11-04）· 一题多问的合并答案
      结构：`{"sub": {"1": "A", "2": "3.5mm"}, "version": 2}`。
      分隔约定固定为 **`(n) ` 前缀 + `sub` 键**，输出
      `(1) A\\n(2) 3.5mm`；**不许**把 N 个答案裸拼成一个串 ——
      那会让判分逻辑无法按小问解析，而且不报错。

    ★ 只在**主观题型**上认 `sub`：选择题的 `answer` 是 `{"value": "A"}`，
      若哪天误带了 `sub` 也不该改变展示（否则「答案 A」变成「(1) A」）。
    ★ 存量题全是 `{"text": ...}`；没有 `sub` 时输出与以前**逐字相同**。
    """
    a = answer or {}
    qtype = str(question_type or "").upper()

    if qtype == QuestionType.TRUE_FALSE:
        return "正确" if a.get("value") is True else "错误"
    if qtype in (QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE):
        v = a.get("value")
        return v if isinstance(v, str) else "".join(v or [])
    if qtype == QuestionType.FILL_BLANK:
        return "；".join(
            "/".join(b.get("accepted", [])) for b in a.get("blanks", [])
        )
    if qtype in (
        QuestionType.ANALYSIS, QuestionType.CALCULATION,
        QuestionType.SHORT_ANSWER, QuestionType.DRAWING,
        QuestionType.ESSAY,
    ):
        sub = a.get("sub")
        if isinstance(sub, dict) and sub:
            lines = []
            for key in sorted(sub, key=_sub_key_order):
                text = _sub_value_text(sub[key])
                if text:
                    lines.append(f"({key}) {text}")
            if lines:
                return "\n".join(lines)
        return str(a.get("text") or "")
    return ""
