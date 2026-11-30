"""验收：切题时「分析题」这一类不被漏掉（V-99）。

    <py3.12> scripts/verify_ingest_section_title.py

★★ 修的是什么（一句话）：
   前三条大题标题模式都要求「一/二/三」或「第X部分」开头。
   有些卷子写成 `3、分析题（共 20 分）` —— 这一行会先被
   `match_question_number` 抢成「第 3 题，题干=分析题」，
   于是整个「分析题」段的题型继承上一段（选择/判断），
   切出来的题 **全是单选，且界面不报错**。

★★ 为什么不去改 `segmenter` 的主循环：
   `patterns.py` 里「标题 → 题型」的映射本来就是对的，顺序也对
   （「分析」排在「选择题」之前）。真因只在「标题没被认成标题」。
   动主循环会把已经修好的边界（多选题在选择题之前、判断题无选项行）
   一并弄坏 —— 这是我在只读诊断阶段就排除过的三条路。

判据：
  T01 七种写法都能被认成大题标题
  T02 七种写法的题型推断都对
  T03 含阿拉伯数字标题的整卷能切出 ANALYSIS 段
  T04 反向：长得像标题的**题目正文**不许被误判
  T05 分析题段不因「没有 ABCD 选项」被反推成单选
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.ingest.patterns import (  # noqa: E402
    infer_section_type,
    match_group_title,
)
from apps.ingest.segmenter import segment_by_patterns  # noqa: E402

PASSED = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


#: 七种写法 → 期望题型（需求方点名要穷举的）
TITLES: list[tuple[str, str]] = [
    ("一、选择题", "SINGLE_CHOICE"),
    ("三、分析题", "ANALYSIS"),
    ("三．分析题（共20分）", "ANALYSIS"),
    ("三、分析题：", "ANALYSIS"),
    ("（一）单选题", "SINGLE_CHOICE"),
    ("第二部分 计算题", "CALCULATION"),
    ("3、分析题", "ANALYSIS"),
]

#: 长得像标题、其实是题目正文 —— 认错了会把整段题型带歪
NOT_TITLES = [
    "3、分析下列材料，回答问题。",
    "3、选择题：A. 铸铁 B. 塑料",
    "1、计算题的解法和步骤请写在答题卡上",
    "2、判断题下列说法是否正确并说明理由。",
    "4、分析图示零件的受力情况，并说明危险截面位置。",
]


def main() -> int:
    print("\n【T01 · 七种写法都能认成大字标题】")
    for title, _ in TITLES:
        got = match_group_title(title)
        check(f"{title!r} → 认成标题", got is not None, f"得到 {got!r}")

    print("\n【T02 · 七种写法的题型推断】")
    for title, want in TITLES:
        got = match_group_title(title)
        qtype = infer_section_type(got) if got else None
        check(f"{title!r} → {want}", qtype == want, f"得到 {qtype!r}")

    print("\n【T03 · 整卷切题：阿拉伯数字标题的分析题段】")
    lines = [
        "一、选择题（每题 2 分，共 20 分）",
        "1、下列属于金属材料的是（  ）",
        "A. 铸铁", "B. 塑料", "C. 木材", "D. 橡胶",
        "2、钢的含碳量一般小于（  ）",
        "A. 0.5%", "B. 2.11%", "C. 4%", "D. 6%",
        "二、判断题（每题 1 分）",
        "1、淬火可以提高钢的硬度。",
        "答案：对",
        "3、分析题（共 20 分）",
        "1、分析图示零件的受力情况，并说明危险截面位置。",
        "2、简述提高疲劳强度的三条措施。",
    ]
    items = segment_by_patterns(lines)
    by_group: dict[str, list[str]] = {}
    for it in items:
        by_group.setdefault(it.group_title or "", []).append(it.qtype)
    analysis_groups = [g for g in by_group if "分析" in g]
    check("切出了「分析题」这一段（标题被认出来了）",
          bool(analysis_groups), f"实际分到的大题：{list(by_group)}")
    if analysis_groups:
        types = by_group[analysis_groups[0]]
        check("该段的题全部是 ANALYSIS",
              all(t == "ANALYSIS" for t in types), str(types))
        check("该段至少 2 道题（不是被上一段吞掉）",
              len(types) >= 2, str(types))
    check("选择题段仍是 SINGLE_CHOICE",
          all(t == "SINGLE_CHOICE" for g, ts in by_group.items()
              if "选择" in g for t in ts) if by_group else False,
          str(by_group))
    check("判断题段仍是 TRUE_FALSE",
          all(t == "TRUE_FALSE" for g, ts in by_group.items()
              if "判断" in g for t in ts) if by_group else False,
          str(by_group))

    print("\n【T04 · 反向：题目正文不许被认成标题】")
    for line in NOT_TITLES:
        got = match_group_title(line)
        check(f"{line[:22]!r}… → 不是标题", got is None, f"误判成 {got!r}")

    print("\n【T05 · 分析题段不被反推成单选】")
    from apps.ingest.pipeline import _infer_qtype

    qtype, _why = _infer_qtype(
        "分析图示零件的受力情况，并说明危险截面位置。", [], "", "3、分析题（共 20 分）")
    check("没有 ABCD 选项也判成 ANALYSIS", qtype == "ANALYSIS", qtype)
    qtype2, _why2 = _infer_qtype("简述提高疲劳强度的三条措施。", [], "", "三、分析题")
    check("中文序号的标题同样不退回单选", qtype2 == "ANALYSIS", qtype2)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：" + "；".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
