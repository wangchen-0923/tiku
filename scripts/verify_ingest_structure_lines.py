"""验收：切题前的行预处理 + 题组结构（P1 · 题型与题组）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_structure_lines.py

★★ 修的是什么（三件都不报错，只是**结果悄悄错**）：

  页脚进了题干：
     `机械类试题卷 第9页(共10页)` 没有题号，切题层按「无题号行并入上一题」
     写进第 40 题的题干尾巴。题干是命题规范的 ground truth，多一行就是脏数据。
  `38.` 单独成行 → 整题消失：
     PDF 抽层在题号后的空格处断行，`38.` 与内容成了两行。切题正则要求
     「题号 + 内容」同行，于是 38 题整题并进 37 题（37 题因此有两个答案括号）。
  共用先决条件被挂到错题：
     「识读轴承座零件图，分析并判断第 36 题～40 题。」印在 35 题之后、
     36 题之前，被并进**第 35 题**的题干 —— 而那张图属于 36~40 题。
  题组小题占用全局题号：
     小题卷面上只有 `(1)(2)`，`printed_seq` 却填成组内序号 1..8，
     与真正的第 1~8 题**重号**。按题号唯一定位的地方全部失准，且不报错。

判据（每条都能单独失败）：
  S01 页眉页脚：页码+共N页 → 是；只有页码且贴页边 → 是；正文提页码 → 不是
  S02 独立题号行：`38.` + 内容 → 合并成一行；两个题号行相邻 → 不合并；行数不变
  S03 `_prepare_lines`：页脚行被置空，其余行一字不动
  S04 共用先决条件：摘成材料头、题干剥净、`y0` 为空、不占题号
  S05 反例：整题只有声明句时**不摘**（摘走会得到空题干）
  S06 `normalize_item` 白名单不丢新字段（`parent_seq`/`sub_seq`/`material_range`）
  S07 2688 真文件：题干无页码、38 题存在、题号唯一、材料头存在
"""

from __future__ import annotations

import json
import os
import re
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

from apps.ingest import pipeline as PL  # noqa: E402

FIXTURE = (ROOT / "scripts" / "fixtures" / "figures"
           / "case_2688_p1_structure.json")
PAGE_H = 756.67

FAILS: list[str] = []
PASSED = 0
SKIPPED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def skip(name: str, why: str) -> None:
    SKIPPED.append(name)
    print(f"  SKIP  {name} —— {why}")


# ══════════════════════════════════════════════════════════════════
#  S01 页眉页脚
# ══════════════════════════════════════════════════════════════════
print("\nS01 页眉页脚判据")
check("★★ 页码 + 共N页（2688 真实页脚）→ 是页脚",
      PL._is_page_furniture("机械类试题卷 第9页(共10页)",
                            [214.8, 701.2, 371.0, 725.7], PAGE_H))
check("全角括号也对", PL._is_page_furniture("第 3 页（共 8 页）", None, None))
check("只有页码、贴在页底 → 是页脚",
      PL._is_page_furniture("第 9 页", [300.0, 730.0, 380.0, 745.0], PAGE_H))
check("只有页码、贴在页顶 → 是页眉",
      PL._is_page_furniture("第 9 页", [300.0, 10.0, 380.0, 24.0], PAGE_H))
check("★ 正文里提到页码（在页面中部）→ **不是**页脚",
      not PL._is_page_furniture("参考第 9 页的附表", [300.0, 400.0, 500.0, 414.0],
                                PAGE_H))
check("没有页码的行一律不是页脚",
      not PL._is_page_furniture("36.图中宽度为45mm", [0, 0, 200, 20], PAGE_H))
check("空行不是页脚（否则会把空行也当页脚，语义混淆）",
      not PL._is_page_furniture("", [0, 0, 10, 10], PAGE_H))
check("页高缺失时不猜（只有页码但没坐标 → 不是）",
      not PL._is_page_furniture("第 9 页", None, None))

# ══════════════════════════════════════════════════════════════════
#  S02 只有题号的行
# ══════════════════════════════════════════════════════════════════
print("\nS02 只有题号的行与下一行合并")
src = ["30.前一句", "38.", "32H8表示公称尺寸为32mm。", "(  )", "39.后一句"]
out = PL._merge_bare_seq_lines(src)
check("★ `38.` 与下一行合并成 `38. 32H8表示…`",
      out[1] == "38. 32H8表示公称尺寸为32mm。", repr(out[1]))
check("被并掉的那一行**置空**（不是删除）", out[2] == "", repr(out[2]))
check("行数不变（行号是配图/图注/字母的公共坐标系）",
      len(out) == len(src), f"{len(out)} vs {len(src)}")
check("没被并的行一字不动", out[0] == "30.前一句" and out[4] == "39.后一句",
      repr(out))
check("两个题号行相邻时不合并（各自是空题，不是断行）",
      PL._merge_bare_seq_lines(["38.", "39.", "内容"])[0] == "38.",
      repr(PL._merge_bare_seq_lines(["38.", "39.", "内容"])))
check("顿号/全角句号也认", PL._merge_bare_seq_lines(["7、", "内容"])[0]
      == "7、 内容")
check("`38.1` 这种小数标题**不是**独立题号行",
      PL._merge_bare_seq_lines(["38.1 细分", "内容"])[0] == "38.1 细分")

# ══════════════════════════════════════════════════════════════════
#  S03 _prepare_lines 组合
# ══════════════════════════════════════════════════════════════════
print("\nS03 行预处理组合")
lines = ["36.题干", "(  )", "机械类试题卷 第9页(共10页)", "38.", "32H8 内容"]
bbox = [[0, 100, 900, 120], [0, 120, 900, 140], [214, 701, 371, 725],
        [566, 498, 589, 521], [566, 520, 900, 540]]
prep = PL._prepare_lines(lines, [1] * 5, [100.0, 120.0, 701.0, 498.0, 520.0],
                         bbox, {1: PAGE_H})
check("页脚行被置空", prep[2] == "", repr(prep[2]))
check("题号行被合并", prep[3] == "38. 32H8 内容", repr(prep[3]))
check("长度不变（下游下标映射才成立）", len(prep) == len(lines),
      f"{len(prep)} vs {len(lines)}")

# ══════════════════════════════════════════════════════════════════
#  S04 共用先决条件 → 材料头
# ══════════════════════════════════════════════════════════════════
print("\nS04 共用先决条件摘成材料头")


def mk_item(seq, stem, kind="single", **kw):
    base = {
        "seq": seq, "stem_text": stem, "qtype": "", "options": [],
        "answer": None, "answer_raw": "", "explanation": "",
        "group_title": "二、是非选择题", "page": 4, "warnings": [],
        "source_line": seq * 10, "line_end": seq * 10 + 5,
        "printed_seq": seq, "y0": 460.0, "bbox": [78, 460, 466, 484],
        "figures": [], "kind": kind, "group_no": None,
        "parent_group_no": None, "group_seq": 0, "group_kind": "",
    }
    base.update(kw)
    return base


DECL = "识读轴承座零件图\n,分析并判断第\n36题\n~\n40题\n。"
items = [mk_item(35, "35.螺纹公差。\n(  )\n" + DECL),
         mk_item(36, "36.图中宽度为45mm。\n(  )")]
n = PL._split_shared_material(items)
check("摘出 1 条", n == 1, str(n))
check("★ 原题题干不再含这句",
      "识读" not in items[0]["stem_text"], repr(items[0]["stem_text"][-40:]))
check("★ 原题其余内容一字不动",
      items[0]["stem_text"].startswith("35.螺纹公差。")
      and "(  )" in items[0]["stem_text"], repr(items[0]["stem_text"]))
heads = [i for i in items if i.get("material_range")]
check("材料头存在且范围为 [36,40]",
      len(heads) == 1 and heads[0]["material_range"] == [36, 40],
      str([h.get("material_range") for h in heads]))
if heads:
    h = heads[0]
    check("★ `y0` 为空（不参与配图归属，图仍归第 36 题）",
          h.get("y0") is None and h.get("bbox") is None,
          f"y0={h.get('y0')} bbox={h.get('bbox')}")
    check("★ 不占全局题号（卷面上只有「第36~40题」这个范围）",
          h.get("printed_seq") is None, repr(h.get("printed_seq")))
    check("题干并成一行（不留 PDF 断行）",
          "\n" not in (h.get("stem_text") or ""), repr(h.get("stem_text")))
    check("kind=group / group_kind=MATERIAL",
          h.get("kind") == "group" and h.get("group_kind") == "MATERIAL",
          f"{h.get('kind')}/{h.get('group_kind')}")
    check("带 SHARED_MATERIAL 留痕（老师能看到它管辖哪几题）",
          any(w.startswith("SHARED_MATERIAL") for w in h.get("warnings") or []),
          str(h.get("warnings")))
    check("题组头不报「答案未填」（组头本来没有答案）",
          not any(w.startswith("ANSWER_MISSING") for w in h.get("warnings") or []),
          str(h.get("warnings")))

check("★ 材料头不改变「题」的数量（group 不计入题数）",
      len([i for i in items if i.get("kind") == "single"]) == 2,
      str(len(items)))

# ══════════════════════════════════════════════════════════════════
#  S05 反例：整题就是声明句
# ══════════════════════════════════════════════════════════════════
print("\nS05 反例")
only = [mk_item(1, DECL)]
check("★ 整题只有声明句时不摘（摘走会得到空题干，入库直接失败）",
      PL._split_shared_material(only) == 0 and only[0]["stem_text"] == DECL,
      repr(only[0]["stem_text"]))
no_range = [mk_item(1, "1.识读零件图，回答下列问题。")]
check("没有「第 N 题~M 题」范围的，不当成共用声明",
      PL._split_shared_material(no_range) == 0)
bad_range = [mk_item(1, "1.前言\n识读零件图，回答第 8 题至 3 题。")]
PL._split_shared_material(bad_range)
rng = [i.get("material_range") for i in bad_range if i.get("material_range")]
check("范围起止写反时自动纠正（8→3 变 3→8）", rng == [[3, 8]], str(rng))

# ══════════════════════════════════════════════════════════════════
#  S06 normalize_item 白名单
# ══════════════════════════════════════════════════════════════════
print("\nS06 normalize_item 不丢新字段")
norm = PL.normalize_item({
    "stem_text": "(1)系统有____种传动比。", "options": [], "page": 5,
    "kind": "child", "parent_group_no": 1, "group_seq": 1,
    "printed_seq": None, "parent_seq": 43, "sub_seq": 1,
})
check("★ `parent_seq` 保留（白名单不登记就会静默丢弃）",
      norm.get("parent_seq") == 43, repr(norm.get("parent_seq")))
check("★ `sub_seq` 保留", norm.get("sub_seq") == 1, repr(norm.get("sub_seq")))
check("★ `printed_seq` 为空时**不**被兜底成别的号",
      norm.get("printed_seq") is None, repr(norm.get("printed_seq")))
mat = PL.normalize_item({"stem_text": "识读零件图。", "options": [], "page": 4,
                         "kind": "group", "material_range": [36, 40]})
check("★ `material_range` 保留", mat.get("material_range") == [36, 40],
      repr(mat.get("material_range")))

# ══════════════════════════════════════════════════════════════════
#  S07 2688 真文件回归
# ══════════════════════════════════════════════════════════════════
print("\nS07 2688 真文件")

try:
    from apps.ingest.models import IngestBatch
    from apps.media.models import Asset
    from apps.media.storage import get_backend
    from apps.ingest import extract

    batch = IngestBatch.objects.filter(pk=2688).first()
    asset = None
    if batch is not None:
        keys = batch.file_keys or []
        asset = Asset.objects.filter(pk=keys[0]).first() if keys else None
except Exception as exc:  # noqa: BLE001
    skip("2688 真文件回归", f"库不可用：{exc}")
    batch = asset = None

if batch is None or asset is None:
    skip("2688 真文件回归",
         "批次 2688 或其源文件不在本库（活库数据不能做断言前提）")
else:
    raw = get_backend().get(asset.oss_key)
    res = extract.extract_lines(raw, (batch.parse_log or {}).get("filename") or "p.pdf")
    meta = res["meta"]
    items, _q, _s, _a, _g = PL._segment_document(
        all_lines=res["lines"], page_of=meta["page_of"], meta=meta,
        pages=meta["pages_count"], scope=[], org_id=1, user=None)
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    by_seq = {i.get("printed_seq"): i for i in items
              if i.get("kind") == "single"}

    dirty = [s for s, i in by_seq.items()
             if re.search(r"第\s*\d+\s*页", i.get("stem_text") or "")
             or "试题卷" in (i.get("stem_text") or "")]
    check("★★ 全卷没有一道题的题干含页码/卷名", not dirty, str(dirty))

    multi = [s for s, i in by_seq.items()
             if (i.get("stem_text") or "").count("(  )") >= 2]
    check("★★ 没有题干含两个以上答案括号（两题被合并的痕迹）",
          not multi, str(multi))

    q38 = by_seq.get(38)
    check("★★ 第 38 题存在（`38.` 独立成行时曾整题消失）", q38 is not None)
    if q38 is not None:
        check("第 38 题题干以 `32H8` 开头（题号与内容已合并）",
              (q38.get("stem_text") or "").strip().startswith("32H8"),
              repr((q38.get("stem_text") or "")[:30]))

    q36 = by_seq.get(36)
    check("★★ 第 36 题题型 = TRUE_FALSE（「二、是非选择题」）",
          q36 is not None and q36.get("qtype") == "TRUE_FALSE",
          repr(q36.get("qtype") if q36 else None))

    seqs = list(by_seq)
    check("★★ 全局题号唯一（小题不再占用 1~8）",
          len(seqs) == len(set(seqs)), str(len(seqs)))
    children = [i for i in items if i.get("kind") == "child"]
    check("★ 题组小题的 printed_seq 全为空",
          all(c.get("printed_seq") is None for c in children),
          str([c.get("printed_seq") for c in children][:8]))
    check("★ 小题靠 parent_seq + sub_seq 表达位置",
          all(c.get("parent_seq") and c.get("sub_seq") for c in children),
          str([(c.get("parent_seq"), c.get("sub_seq")) for c in children][:3]))

    heads = [i for i in items if i.get("material_range")]
    check("★★ 共用先决条件成了材料头（范围 36~40）",
          any(h["material_range"] == [36, 40] for h in heads),
          str([h.get("material_range") for h in heads]))
    for h in heads:
        if h["material_range"] == [36, 40]:
            check("★ 材料头文本就是卷面那句話",
                  "识读轴承座零件图" in (h.get("stem_text") or ""),
                  repr(h.get("stem_text")))
            check("★ 材料头不抢配图（y0 为空）", h.get("y0") is None,
                  repr(h.get("y0")))

    # ★ 把 fixture 里声明的期望逐条对一遍，避免「断言写死了某个题号、
    #   而 fixture 说的是另一件事」这种漂移。
    covered = {"p4#35", "p4#36", "p4#38", "p4#40", "p4#material",
               "p5#group_children"}
    keys = {c["key"] for c in fixture["cases"]}
    check("fixture 声明的用例都被本脚本覆盖到", covered <= keys,
          str(covered - keys))

# ══════════════════════════════════════════════════════════════════
print("\n" + "=" * 76)
print(f"通过 {PASSED} / 失败 {len(FAILS)} / 跳过 {len(SKIPPED)}")
if FAILS:
    print("失败项：")
    for f in FAILS:
        print("   -", f)
if SKIPPED:
    print("跳过项：")
    for s in SKIPPED:
        print("   -", s)
print("=" * 76)

if __name__ == "__main__":
    raise SystemExit(1 if FAILS else 0)
