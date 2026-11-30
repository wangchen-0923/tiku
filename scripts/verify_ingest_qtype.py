"""验收：题型识别（G1 · Q-INGEST-QTYPE）。

    <py3.12> scripts/verify_ingest_qtype.py

**离线纯函数，不连库、不连 AI**：判据全部打在
`patterns.match_group_title` / `patterns.infer_section_type` /
`pipeline._infer_qtype` / `pipeline.normalize_item` /
`segmenter.assign_group_titles` 上。跑一次不到 1 秒。

★★ 为什么需要它（2026-11-02 实测 #1882）：
   「二、判断题」12 道全部落成 `SINGLE_CHOICE`，答案 0/12 识别到。
   真因不是分支顺序（`_infer_qtype` 早就标题优先），而是**标题在到达
   题型层之前就丢了**：Level1/Level2 质量门失败 → 落到 Level 3 视觉切题，
   而 `segment_by_vision` 从不写 `group_title`。标题丢了、答案这轮也没拿到，
   判断题只能靠「选项数」猜，一猜就是单选。

   所以本脚本分两半：一半守**标题能不能被认出来**，一半守**认不出来时
   兜底是不是显性的**（按分析题 + 告警，而不是静默猜单选）。

判据：
  Q01 组标题形态：`二、判断正误` / `二、判断对错` 能被 `match_group_title` 认领
  Q02 组标题形态：`二、是非题` / `二、判断题（每题 2 分）` 不回归
  Q03 `infer_section_type`：是非 / 正误 / 对错 → TRUE_FALSE
  Q04 判据 1：选择 5 道全 SINGLE_CHOICE、判断 5 道全 TRUE_FALSE，答案都对
  Q05 判据 2a：无标题 3 个选项 → SINGLE_CHOICE
  Q06 判据 2b：无标题无选项无空位无对错 → ANALYSIS + `TYPE_UNKNOWN_AS_ANALYSIS` 告警
  Q07 判据 2c：无标题且有 `____` → FILL_BLANK
  Q08 判据 2d：无标题无空位无对错（同一形态的另一条）→ ANALYSIS + 告警
  Q09 判据 3：判断段里切出 3 个伪选项 → 仍 TRUE_FALSE + `OPTIONS_IN_JUDGE_SECTION`
  Q10 判据 4：分析段带 4 个共用选项 → 仍 ANALYSIS
  Q11 无标题、两选项是「对/错」→ TRUE_FALSE
  Q12 无标题、答案给了 AC 两个字母 → MULTIPLE_CHOICE
  Q13 收紧：无标题 + `____` + 答案是 `t` → FILL_BLANK（不是判断题）
  Q14 视觉路径：`assign_group_titles` 能把标题回填给「没有 group_title」的题
  Q15 视觉路径端到端：回填后，无答案的判断题仍判 TRUE_FALSE
  Q16 `normalize_item`：判断段 3 伪选项的告警码真的进了 warnings
  Q17 前端映射：`TYPE_UNKNOWN_AS_ANALYSIS` / `OPTIONS_IN_JUDGE_SECTION` 已登记
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from apps.ingest import segmenter  # noqa: E402
from apps.ingest.pipeline import _infer_qtype, normalize_item  # noqa: E402
from apps.ingest.patterns import (  # noqa: E402
    infer_section_type,
    match_group_title,
)

WARNINGS_TS = ROOT / "web" / "src" / "constants" / "ingestWarnings.ts"

FAILS: list[str] = []
PASSED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


O4 = [
    {"label": "A", "content_text": "加大主动力"},
    {"label": "B", "content_text": "加大阻力"},
    {"label": "C", "content_text": "减小阻力"},
    {"label": "D", "content_text": "多组机构错位排列"},
]
O3 = O4[:3]
O2_BOOL = [
    {"label": "A", "content_text": "对"},
    {"label": "B", "content_text": "错"},
]


def qtype(stem: str, options, answer: str, group: str = "") -> str:
    return _infer_qtype(stem, options, answer, group)[0]


def main() -> int:
    print("【Q01 · 组标题形态：无「题」字的判断题标题】")
    for t in ("二、判断正误", "二、判断对错", "二、判断正误（每题 1 分）"):
        got = match_group_title(t)
        check(f"`{t}` 被认成组标题", bool(got), f"实际返回 {got!r}")

    print("\n【Q02 · 已有形态不回归】")
    for t in ("二、是非题", "二、判断题（每题 2 分）", "一、选择题",
              "3、分析题", "三、填空题"):
        check(f"`{t}` 仍能认", bool(match_group_title(t)))

    print("\n【Q03 · 标题 → 题型信号】")
    for t, want in (("二、是非题", "TRUE_FALSE"),
                    ("二、判断正误", "TRUE_FALSE"),
                    ("二、判断对错", "TRUE_FALSE"),
                    ("二、判断题", "TRUE_FALSE"),
                    ("三、分析题", "ANALYSIS"),
                    ("一、单项选择题", "SINGLE_CHOICE")):
        got = infer_section_type(t)
        check(f"`{t}` → {want}", got == want, f"实际 {got!r}")

    print("\n【Q04 · 判据 1：选择 5 / 判断 5】")
    for i in range(1, 6):
        got = qtype(f"选择第{i}题", O4, "A", "一、选择题")
        check(f"选择第{i}题 → SINGLE_CHOICE", got == "SINGLE_CHOICE", got)
    for i in range(1, 6):
        got = qtype(f"判断第{i}题", [], "对", "二、判断题")
        check(f"判断第{i}题 → TRUE_FALSE", got == "TRUE_FALSE", got)

    print("\n【Q05-Q08 · 判据 2：无任何大题标题】")
    check("3 个选项 → SINGLE_CHOICE", qtype("某题干", O3, "A") == "SINGLE_CHOICE",
          qtype("某题干", O3, "A"))
    got = qtype("某题干", [], "")
    check("无选项无空位无对错 → ANALYSIS", got == "ANALYSIS", got)
    got = qtype("公差值是____", [], "")
    check("有 `____` → FILL_BLANK", got == "FILL_BLANK", got)
    got = qtype("试述互换性的意义", [], "")
    check("长问句无空位 → ANALYSIS", got == "ANALYSIS", got)

    print("\n【Q09 · 判据 3：判断段混入 3 个伪选项】")
    t, why = _infer_qtype("某客观陈述", O3, "对", "二、判断题")
    check("仍判 TRUE_FALSE（标题赢）", t == "TRUE_FALSE", t)
    check("理由里带 `OPTIONS_IN_JUDGE_SECTION`",
          "OPTIONS_IN_JUDGE_SECTION" in (why or ""), f"why={why!r}")

    print("\n【Q10 · 判据 4：分析段带 4 个共用选项】")
    got = qtype("某分析题", O4, "", "三、分析题")
    check("仍是 ANALYSIS，不是单选", got == "ANALYSIS", got)

    print("\n【Q11-Q13 · 无标题时的答案形态】")
    got = qtype("某陈述", O2_BOOL, "A")
    check("两选项是「对/错」→ TRUE_FALSE", got == "TRUE_FALSE", got)
    got = qtype("某题干", O4, "AC")
    check("答案给了两个字母 → MULTIPLE_CHOICE", got == "MULTIPLE_CHOICE", got)
    got = qtype("公差值是____", [], "t")
    check("`____` + 答案 `t` → FILL_BLANK（不许判判断题）",
          got == "FILL_BLANK", got)

    print("\n【Q14-Q15 · 视觉切题的组标题回填】")
    assign = getattr(segmenter, "assign_group_titles", None)
    scan = getattr(segmenter, "scan_group_spans", None)
    check("`scan_group_spans` 已实现", scan is not None,
          "Level3 不产 group_title，必须有东西把标题找回来")
    check("`assign_group_titles` 已实现", assign is not None)

    if scan is not None and assign is not None:
        lines = [
            "一、选择题（每题 2 分）",          # 0
            "1. 机构中传递运动的零件叫（  ）",   # 1
            "A. 构件  B. 机架",                  # 2
            "2. 活塞属于（  ）",                 # 3
            "A. 构件  B. 机架",                  # 4
            "二、判断题（每题 1 分）",          # 5
            "3. 机构是具有确定相对运动的构件系统。",  # 6
            "4. 高副的接触应力一般较小。",        # 7
        ]
        ys = [60.0, 100.0, 120.0, 160.0, 180.0, 260.0, 300.0, 340.0]
        spans = scan(lines, lines_y=ys,
                     page_of=[1] * len(lines))
        check("扫出 2 个大题标题", len(spans) == 2, f"实际 {len(spans)}")

        items = []
        for idx in (1, 3, 6, 7):
            it = segmenter.SegmentItem(
                seq=idx, stem_text=lines[idx], page=1,
                source_line=idx, line_end=idx,
            )
            items.append(it)
        filled = assign(items, spans)
        check("回填 4 条", filled == 4, f"实际 {filled}")
        check("第 3 行归「一、选择题」",
              items[0].group_title == "一、选择题（每题 2 分）",
              items[0].group_title)
        check("第 7 行归「二、判断题」",
              items[2].group_title == "二、判断题（每题 1 分）",
              items[2].group_title)

        # 端到端：回填后判断题没有答案也判 TRUE_FALSE
        got = qtype(items[2].stem_text, [], "", items[2].group_title)
        check("回填后无答案的判断题仍判 TRUE_FALSE", got == "TRUE_FALSE", got)
    else:
        check("回填后无答案的判断题仍判 TRUE_FALSE", False, "函数不存在，无从验证")

    print("\n【Q16 · normalize_item 端到端】")
    norm = normalize_item({
        "seq": 1, "stem_text": "某客观陈述",
        "options": [{"label": o["label"], "content": o["content_text"]}
                    for o in O3],
        "answer": "对", "group_title": "二、判断题", "warnings": [],
    })
    check("题型 TRUE_FALSE", norm["qtype"] == "TRUE_FALSE", norm["qtype"])
    ws = norm["warnings"]
    check("告警里有 `OPTIONS_IN_JUDGE_SECTION`",
          any(w.startswith("OPTIONS_IN_JUDGE_SECTION") for w in ws), str(ws))

    norm2 = normalize_item({
        "seq": 1, "stem_text": "试述互换性的意义", "options": [],
        "answer": "", "group_title": "", "warnings": [],
    })
    check("无信号兜底 → ANALYSIS", norm2["qtype"] == "ANALYSIS", norm2["qtype"])
    ws2 = norm2["warnings"]
    check("告警里有 `TYPE_UNKNOWN_AS_ANALYSIS`",
          any(w.startswith("TYPE_UNKNOWN_AS_ANALYSIS") for w in ws2), str(ws2))

    print("\n【Q17 · 视觉模型返回的字段真的被接住】")
    # ★ 这条是实测逼出来的：#1882 那批视觉切题的 `source_line` 全是 -1、
    #   `bbox`/`y0` 全是 None —— 因为 `build_vision_fn` 根本没往外传 bbox。
    #   没有锚点，标题回填与配图绑定都是「盲的」。所以模型必须回
    #   `line_start`，后端必须把它变成 0-based 的 source_line。
    fake = [{
        "seq": 1, "stem": "3. 机构是具有确定相对运动的构件系统。",
        "type": "判断题", "group_title": "二、判断题（每题 1 分）",
        "line_start": 7, "page": 1, "answer": "",
    }]
    vis = segmenter.segment_by_vision(lambda _p="": fake)
    check("视觉切题保留 group_title",
          vis[0].group_title == "二、判断题（每题 1 分）", vis[0].group_title)
    check("视觉切题把 line_start 转成 0-based source_line",
          vis[0].source_line == 6, f"实际 {vis[0].source_line}")
    check("视觉切题的 type 仍写进 qtype", vis[0].qtype == "判断题", vis[0].qtype)

    print("\n【Q18 · 前端告警映射已登记】")
    src = WARNINGS_TS.read_text(encoding="utf-8") if WARNINGS_TS.exists() else ""
    for code in ("TYPE_UNKNOWN_AS_ANALYSIS", "OPTIONS_IN_JUDGE_SECTION",
                 "ANSWER_UNPARSED", "SEGMENT_BY_VISION"):
        check(f"`{code}` 有中文文案", code in src,
              "没登记就会显示「有一条提示未能显示说明」，等于没告警")
    check("`NO_ANSWER_Q` 走前缀表（带题号后缀的码）",
          "NO_ANSWER_Q" in src)
    check("`OPTION_COUNT_ANOMALY_Q` 走前缀表",
          "OPTION_COUNT_ANOMALY_Q" in src)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("\n失败清单：")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
