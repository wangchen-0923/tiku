"""验收：切题与配图识别（C 组 · C1/C2/C3/C4）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_segment_quality.py

★★ 修的是什么（四条都不报错，只是**结果悄悄错**）：

  C1 题型推断让「选项数」压过「大题标题」：
     `三、分析题` 段里带小问选项的题被判成单选；OCR 漏掉 A 行又掉进填空。
  C2 选项只有字母没有内容（`B.`）时整行被丢：
     四个选项变三个，界面标着「可出题」。
  C3 选项图跨了本题/下一题的边界：整组挂到**下一题**（缺陷 6 的原型）。
  C4 缺一块的拼图按「每块各找最近字母」对号：出现两个 C、一个 B 空缺。

判据：
  C01 标题优先：主观题 / 判断题 / 多选 / 单选 各按标题来
  C02 填空段答案 `x` 不许被判成判断题（否则写成「答案：错误」）
  C03 标题说「选择」但零选项 + 答案「对」→ 判断题，并给出理由
  C04 只有字母的选项行保留成占位，字母跳号能报出来
  C05 跨边界的四张选项图全部归本题（并用旧判据复现「归下一题」）
  C06 缺 B 的拼图一对一配对 → A / 未知 / C / D
  C07 前端登记了新告警码（否则又变成裸代码或「有一条提示未能显示说明」）
  C08 质量门判的页号必须是**最终页号**（修前全算第 1 页 → 每页都报零题）
  C09 题组块占用的页不算零题（第 44 题小问续到第 5 页，页上有题）
  C10 调用点真传了 `page_of` / `occupied_pages`，且回填在 quality_gate 之前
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

from apps.ingest import figures, pages, patterns, pipeline  # noqa: E402

PASSED = 0
FAILS: list[str] = []

WARN_TS = ROOT / "web" / "src" / "constants" / "ingestWarnings.ts"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


OPTS4 = [
    {"label": "A", "content_text": "甲"},
    {"label": "B", "content_text": "乙"},
    {"label": "C", "content_text": "丙"},
    {"label": "D", "content_text": "丁"},
]


def qtype(stem: str, options, answer: str, title: str) -> tuple[str, str]:
    return pipeline._infer_qtype(stem, options, answer, title)  # noqa: SLF001


def main() -> int:  # noqa: C901
    print("\n【C01 · 标题优先于选项数】")
    t, why = qtype("简述淬火的目的。① ② ③", OPTS4, "提高硬度", "三、分析题")
    check("分析题段里带选项 → 仍是 ANALYSIS", t == "ANALYSIS", f"{t} / {why}")
    check("并说明「按主观题处理」", "主观题" in why, why)

    t, _ = qtype("钢的含碳量越高硬度越大。", [], "对", "二、判断题")
    check("判断题段 → TRUE_FALSE（无选项也算对）", t == "TRUE_FALSE", t)

    t, _ = qtype("下列属于合金钢的是。", OPTS4, "AC", "一、多项选择题")
    check("多项选择题段 + 多字母答案 → MULTIPLE_CHOICE", t == "MULTIPLE_CHOICE", t)

    t, _ = qtype("下列属于合金钢的是。", OPTS4, "A", "一、单项选择题")
    check("单项选择题段 → SINGLE_CHOICE", t == "SINGLE_CHOICE", t)

    t, _ = qtype("下列属于合金钢的是。", OPTS4, "A", "")
    check("无标题 + 4 选项 → 按选项数兜底 SINGLE_CHOICE", t == "SINGLE_CHOICE", t)

    t, _ = qtype("45 钢的含碳量是 ____%。", [], "0.45", "")
    check("无标题 + 填空线 → FILL_BLANK", t == "FILL_BLANK", t)

    print("\n【C02 · 填空答案 `x` 不许被判成判断题】")
    t, _ = qtype("设长度为 ____ mm。", [], "x", "三、填空题")
    check("填空段 + 答案 x → FILL_BLANK（不是 TRUE_FALSE）",
          t == "FILL_BLANK", t)
    t, _ = qtype("该说法是否正确。", [], "x", "二、判断题")
    check("判断题段的 x 仍按判断题处理", t == "TRUE_FALSE", t)
    parsed, _warns = pipeline._parse_answer("FILL_BLANK", "x")  # noqa: SLF001
    check("填空题答案 x 被当成文字，不是布尔",
          parsed is not None and "x" in str(parsed), str(parsed))

    print("\n【C03 · 标题说「选择」但零选项 + 答案「对」】")
    t, why = qtype("45 钢属于中碳钢。", [], "对", "一、选择题")
    check("→ TRUE_FALSE（否则答案会被判成「无法识别」）", t == "TRUE_FALSE", t)
    check("理由里点出了标题与实际不符", "按判断题处理" in why, why)

    print("\n【C04 · 只有字母的选项行】")
    check("`B.` 被识别成「只有字母」", patterns.match_option_label_only("B.") == "B",
          str(patterns.match_option_label_only("B.")))
    check("`match_option` 对空内容仍返回 None（职责分开）",
          patterns.match_option("B.") is None,
          str(patterns.match_option("B.")))
    check("`B. 乙` 正常识别出内容",
          (patterns.match_option("B. 乙") or {}).get("content") == "乙",
          str(patterns.match_option("B. 乙")))

    item = {"options": [
        {"label": "A", "content_text": "甲"},
        {"label": "C", "content_text": ""},
        {"label": "B", "content_text": ""},
        {"label": "D", "content_text": "丁"},
    ]}
    fixed = pipeline._options_from_item(item)  # noqa: SLF001
    labels = [o["label"] for o in fixed]
    check("空内容占位被保留（不是被 _resplit 丢掉）", len(fixed) == 4, labels)
    check("按字母排好序", labels == ["A", "B", "C", "D"], labels)
    check("占位项内容为空串", fixed[1]["content_text"] == "", str(fixed[1]))

    print("\n【C05 · 跨边界的选项图归本题】")
    # 第 1 题 y 0–500，第 2 题 y 500–900；四张图 y 480–560（跨过 500）
    items = [
        {"index": 0, "page": 1, "y0": 0.0, "y1": 500.0},
        {"index": 1, "page": 1, "y0": 500.0, "y1": 900.0},
    ]
    labels = [
        {"page": 1, "text": "A", "bbox": [40, 380, 70, 400], "line_index": 1},
        {"page": 1, "text": "B", "bbox": [240, 380, 270, 400], "line_index": 2},
        {"page": 1, "text": "C", "bbox": [440, 380, 470, 400], "line_index": 3},
        {"page": 1, "text": "D", "bbox": [640, 380, 670, 400], "line_index": 4},
    ]
    fig = (40.0, 480.0, 120.0, 560.0)

    def old_pick_by_center():
        """修前的判据：按**图片中心**看落在哪道题的 y 区间。"""
        cy = (fig[1] + fig[3]) / 2.0
        for it in items:
            if it["y0"] <= cy <= it["y1"]:
                return int(it["index"])
        return None

    owner = figures._option_band_owner(  # noqa: SLF001
        fig, 1, items, labels)
    check("新判据把图判给本题（index=0）",
          owner is not None and int(owner[0]["index"]) == 0,
          str(owner and owner[0]["index"]))
    check("并给出选项字母 A",
          owner is not None and owner[1] == "A",
          str(owner and owner[1]))
    check("旧判据（图中心）会判给下一题 —— 证明修前是红的",
          old_pick_by_center() == 1, str(old_pick_by_center()))

    print("\n【C06 · 缺 B 的拼图一对一配对】")
    blocks = [
        {"rect": [40, 100, 140, 200]},
        {"rect": [300, 421, 400, 521]},
        {"rect": [520, 100, 620, 200]},
        {"rect": [700, 100, 800, 200]},
    ]
    letters = [
        {"text": "A", "bbox": [45, 60, 75, 80]},
        {"text": "C", "bbox": [525, 60, 555, 80]},
        {"text": "D", "bbox": [705, 60, 735, 80]},
    ]
    pages._assign_letters(blocks, letters)  # noqa: SLF001
    got = [b.get("label") for b in blocks]
    check("配对结果是 A / 未知 / C / D", got == ["A", None, "C", "D"], str(got))
    check("没有出现两个 C（一对一）", got.count("C") == 1, str(got))
    check("未知那块留空，交给老师指定", got[1] is None, str(got))

    print("\n【C06b · 选项字母标记行（四图并排）】")
    # ★ 真机验收才发现的：卷面把 A B C D 横排标在四图上方，切题器把
    #   这一行吃成「选项 A，内容是 `B   C   D`」；随后真正的 `A. A 类零件`
    #   因字母重复被跳过、掉进题干 —— 一道四选一变成「A 的选项是 B C D、
    #   题干尾部多一行 A. A 类零件」，而接口全 200、质量门也报 ok。
    from apps.ingest.segmenter import _is_letter_marks_row  # noqa: PLC0415

    letter_row_cases = [
        ("A            B            C            D", True, "四图并排的字母行"),
        ("a  b  c  d", True, "小写也认"),
        ("A. A 类零件", False, "带分隔符的选项行（不许被吃掉）"),
        ("A、B 两组数据比较", False, "正文里的字母列举"),
        ("ABC 分析法", False, "连写的缩写"),
        ("A A A", False, "重复字母（多半是答题卡标号）"),
        ("A", False, "单个字母（竖排走 match_option_label_only）"),
        ("对", False, "汉字"),
    ]
    for s, exp, why in letter_row_cases:
        check(f"`{s.strip()[:16]}` → {exp}（{why}）",
              _is_letter_marks_row(s) is exp)

    print("\n【C06c · 一行多个字母也能配上拼图块】")
    # 旧实现 `len(text) > 3` 直接跳过，于是 `suggest_montage` 切完四块
    # 一块也配不到字母，界面写「有 4 块没找到字母」—— 看起来像卷面没标。
    from types import SimpleNamespace  # noqa: PLC0415

    fake_page = SimpleNamespace(lines=[
        {"text": "A            B            C            D",
         "bbox": [100.0, 300.0, 700.0, 320.0]},
    ])
    letters = pages._page_option_letters(fake_page, 0, 0, 1000, 1000)  # noqa: SLF001
    got_letters = [x["text"] for x in letters]
    check("四个字母都取到", got_letters == ["A", "B", "C", "D"], str(got_letters))
    xs = [float(x["bbox"][0]) for x in letters]
    check("x 递增（按字符位置比例估算）", xs == sorted(xs), str(xs))
    check("A 在最左、D 在最右", xs[0] < 200 and xs[-1] > 600, str(xs))
    check("bbox 宽度为正（不是退化成零宽的点）",
          all(float(x["bbox"][2]) > float(x["bbox"][0]) for x in letters),
          str([x["bbox"] for x in letters]))

    print("\n【C07 · 前端登记了新告警码】")
    ts = WARN_TS.read_text(encoding="utf-8")
    for code in ("OPTION_LABEL_GAP", "OPTION_CONTENT_MISSING"):
        check(f"登记了 {code}", code in ts)
    check("后缀码走前缀表（`OPTION_CONTENT_MISSING_B`）",
          "['OPTION_CONTENT_MISSING'" in ts)
    check("前缀表首条就是它（免得落到泛化文案上）",
          ts.index("['OPTION_CONTENT_MISSING'")
          < ts.index("['FIGURE_UNBOUND'"))

    print("\n【C08 · 质量门判的页号必须是最终页号】")
    # ★★ 2026-11-02 实测批次 2451：`SegmentItem.page` 默认 **1**，而切题
    #   函数拿不到 `page_of` —— 40+ 道题全记在第 1 页。质量门的「单页 0 题」
    #   判据看到第 2/3/4/5 页一道题都没有，报 ZERO_QUESTIONS_ON_PAGE_2..5
    #   并进 blocking。真实分布是 4→20/3→12/1→9/2→7/5→4，每页都有题。
    #   这类告警比不报更糟：老师会回原件上找根本不存在的漏页。
    from apps.ingest.quality import SegmentItem, quality_gate  # noqa: PLC0415
    from apps.ingest.segmenter import _stamp_pages  # noqa: PLC0415

    # 5 行、分布在 1/2/3 页，每题一行（题号递增）
    q_lines = ["1. 甲零件材料选型说明" + "。" * 6,
               "2. 乙零件热处理工艺说明" + "。" * 6,
               "3. 丙零件公差配合说明" + "。" * 6]
    q_page_of = [1, 2, 3]
    q_items = [
        SegmentItem(seq=i, stem_text=s, qtype="SHORT_ANSWER",
                    answer="略", source_line=i - 1)
        for i, s in enumerate(q_lines, 1)
    ]
    raw_gate = quality_gate(q_items, page_count=3)
    check("修前：不传页号 → 报第 2/3 页零题（这就是缺陷本身）",
          "ZERO_QUESTIONS_ON_PAGE_2" in raw_gate["issues"]
          and "ZERO_QUESTIONS_ON_PAGE_3" in raw_gate["issues"],
          str(raw_gate["issues"]))

    _stamp_pages(q_items, q_page_of)
    check("回填后页号是 1/2/3（不是全 1）",
          [it.page for it in q_items] == [1, 2, 3],
          str([it.page for it in q_items]))
    stamped_gate = quality_gate(q_items, page_count=3)
    zero = [i for i in stamped_gate["issues"] if "_PAGE_" in i]
    check("回填后不再报零题", zero == [], str(zero))

    # ★ 反向断言：**没被题组占用**的页仍然要报 —— 修的是误报，不是关掉告警
    lonely = quality_gate(
        [SegmentItem(seq=1, stem_text=q_lines[0], qtype="SHORT_ANSWER",
                     answer="略", source_line=0, page=1)],
        page_count=3)
    check("真的空页（第 2/3 页）仍然报零题 —— 告警没被关掉",
          "ZERO_QUESTIONS_ON_PAGE_2" in lonely["issues"],
          str(lonely["issues"]))

    print("\n【C09 · 题组块占用的页不算零题】")
    # 第 44 题：题干在第 4 页，第 (5)–(8) 小问续到第 5 页。题组在切题**之前**
    # 就被 `_extract_group_blocks()` 摘走，`quality_gate` 看不到它们 ——
    # 修前报 ZERO_QUESTIONS_ON_PAGE_5，而第 5 页两行是
    # `（5）读数______ （6）读数______`，页上明明有题。
    blocks = [{"kind": "group", "page": 4,
               "children": [{"page": 4}, {"page": 5}]}]
    occupied = pipeline._group_block_pages(blocks)  # noqa: SLF001
    check("题组页算出来是 {4, 5}", occupied == {4, 5}, str(occupied))
    with_occ = quality_gate(q_items, page_count=5,
                            extra_pages=occupied)
    zero2 = [i for i in with_occ["issues"] if "_PAGE_" in i]
    check("题组占用的第 5 页不再报零题", zero2 == [], str(zero2))
    without_occ = quality_gate(q_items, page_count=5)
    check("不传题组页就会报第 4/5 页 —— 证明修前是红的",
          "ZERO_QUESTIONS_ON_PAGE_5" in without_occ["issues"],
          str(without_occ["issues"]))

    print("\n【C10 · 调用点必须真传这两个参数】")
    # ★ 判据不看「函数支持不支持」，看**调用点传没传**：参数加了却不传，
    #   缺陷原样存在，而且不会有任何报错。
    src = (ROOT / "server" / "apps" / "ingest" / "pipeline.py").read_text(
        encoding="utf-8")
    seg_call = src[src.index("seg = segment_questions("):][:900]
    check("pipeline 传了 page_of", "page_of=page_of" in seg_call, seg_call)
    check("pipeline 传了 occupied_pages",
          "occupied_pages=_group_block_pages(group_blocks)" in seg_call,
          seg_call)
    seg_src = (ROOT / "server" / "apps" / "ingest" / "segmenter.py").read_text(
        encoding="utf-8")
    check("四个 quality_gate 调用都带 extra_pages",
          seg_src.count("extra_pages=occupied") == 4,
          str(seg_src.count("extra_pages=occupied")))
    check("在 quality_gate **之前**回填页号（顺序错了等于没修）",
          seg_src.index("_stamp_pages(items, page_of)")
          < seg_src.index("q = quality_gate(items"))

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  · {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
