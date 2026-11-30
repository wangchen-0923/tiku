"""验收：矢量表格识别与附表归属（P2 · 图源发现）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_tables.py

★★ 修的是什么（四件都不报错，只是**结果悄悄错**）：

  附表根本不是「图」：
     附表 1/2/3 是**矢量画的表格**（线条 + 文本层），`get_image_info()`
     一个都拿不到 —— 它们不是位图。于是老师在答题页看不到表，
     而第 35 题（查表计算螺纹中径）**离不开表**。
  表的数据全进了题干：
     表里每个单元格都是独立文本行且没有题号，切题层按「无题号行并入
     上一题」把它们全部写进第 35 题题干（几十行数字）——
     题干是命题规范的 ground truth，这样等于这道题废了。
  附表被判成选项：
     第 35 题是判断题，选项由 `canonical_true_false_options` 补成
     A=正确 / B=错误 两个；末尾兜底判据「图数 == 选项数 → 按阅读顺序
     配字母」于是把两张附表配成 OPTION_A / OPTION_B。
  附表 3 挂到了隔壁题：
     它印在**第 9 页顶部**，服务的是**第 8 页底部**的第 35 题。
     「图在整页第一题上方 → 归本页第一题」把它挂给了第 36 题
     （「识读轴承座零件图」），与螺纹公差表毫无关系。

判据（每条都能单独失败）：
  T01 零厚度线段必须收得进 `_vector_rules`（`rect.is_empty` 那个坑）
  T02 网格聚类：横竖交叉成表；孤立横线不是表
  T03 表格标题行并进 `text_bbox`（渲染附表要带表名）
  T04 填空横线：20–200pt 的孤立横线；表格线不算
  T05 `_prepare_lines` 剔掉表格单元格，其余行不动
  T06 `_material_host` 四种形态：包含 / 同栏之前 / 跨栏 / 跨页
  T07 表格图一律挂 STEM，不被「图数=选项数」配成字母
  T08 2688 真文件：三张表都认出来、35 题题干无表格数据、三张表挂 35 题
"""

from __future__ import annotations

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

from apps.ingest import extract as E  # noqa: E402
from apps.ingest import figures as F  # noqa: E402
from apps.ingest import pipeline as PL  # noqa: E402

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
#  T01 零厚度线段
# ══════════════════════════════════════════════════════════════════
print("\nT01 零厚度线段收得进")


class _R:
    """假 Rect：只带 x0/y0/x1/y1（真 Rect 的 is_empty 在零厚度时为 True）。"""

    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1

    @property
    def is_empty(self):
        # ★ 复刻 PyMuPDF 的语义：零宽或零高即「空」
        return self.x0 == self.x1 or self.y0 == self.y1


class _Page:
    def __init__(self, rects):
        self._rects = rects

    def get_drawings(self):
        return [{"rect": r, "type": "s"} for r in self._rects]


class _Doc:
    def __init__(self, pages):
        self._pages = pages

    def __iter__(self):
        return iter(self._pages)

    def __getitem__(self, i):
        return self._pages[i]


doc = _Doc([_Page([
    _R(100, 200, 300, 200),   # 水平线（零高度）
    _R(100, 200, 100, 260),   # 竖直线（零宽度）
])])
rules = E._vector_rules(doc)
check("★★ 零高度的水平线被收进 h（`rect.is_empty` 会把它判成空）",
      len(rules.get(1, {}).get("h", [])) == 1, str(rules))
check("★★ 零宽度的竖直线被收进 v",
      len(rules.get(1, {}).get("v", [])) == 1, str(rules))

# ══════════════════════════════════════════════════════════════════
#  T02 网格聚类
# ══════════════════════════════════════════════════════════════════
print("\nT02 网格聚类")


def _grid(x0, y0, x1, y1, rows, cols):
    """画一个 rows×cols 的网格线。"""
    hs, vs = [], []
    for r in range(rows + 1):
        y = y0 + (y1 - y0) * r / rows
        hs.append(_R(x0, y, x1, y))
    for c in range(cols + 1):
        x = x0 + (x1 - x0) * c / cols
        vs.append(_R(x, y0, x, y1))
    return hs + vs


grid_doc = _Doc([_Page(_grid(100, 300, 400, 400, 3, 2))])
tables = E._pdf_tables(grid_doc)
check("★★ 3×2 网格 → 1 张表", len(tables) == 1, str(len(tables)))
if tables:
    box = tables[0]["bbox"]
    check("表格范围就是网格范围",
          [round(v) for v in box] == [100, 300, 400, 400],
          str([round(v) for v in box]))

lonely = _Doc([_Page([_R(100, 300, 400, 300), _R(100, 400, 400, 400)])])
check("★★ 只有横线、没有竖线 → **不是**表格（那是填空位/分栏线）",
      E._pdf_tables(lonely) == [], str(E._pdf_tables(lonely)))

# ══════════════════════════════════════════════════════════════════
#  T03 标题并进 text_bbox
# ══════════════════════════════════════════════════════════════════
print("\nT03 表格标题")


class _TextPage(_Page):
    def __init__(self, rects, text_blocks):
        super().__init__(rects)
        self._tb = text_blocks

    def get_text(self, kind):
        return {"blocks": self._tb}


def _blk(text, x0, y0, x1, y1):
    return {"type": 0, "bbox": (x0, y0, x1, y1),
            "lines": [{"spans": [{"text": text}]}]}


titled = _Doc([_TextPage(
    _grid(100, 300, 400, 400, 2, 2),
    [_blk("附表 2 梯形螺纹中径基本偏差表", 120, 270, 380, 290),
     _blk("正文里提到表 2 的地方", 120, 100, 380, 120)])])
t = E._pdf_tables(titled)
check("认出一张表", len(t) == 1, str(len(t)))
if t:
    check("★★ 标题行被并进 text_bbox（渲染附表要带表名）",
          t[0]["text_bbox"][1] < t[0]["bbox"][1],
          str([round(v) for v in t[0]["text_bbox"]]))
    check("距离太远/不是「表」开头的行不被并进来",
          t[0]["text_bbox"][1] > 200,
          str([round(v) for v in t[0]["text_bbox"]]))

# ══════════════════════════════════════════════════════════════════
#  T04 填空横线
# ══════════════════════════════════════════════════════════════════
print("\nT04 填空横线")
fill_doc = _Doc([_Page([_R(100, 500, 141, 500),    # 41pt → 填空位
                        _R(100, 600, 700, 600),    # 600pt → 太长，是分栏线
                        _R(100, 700, 110, 700)])])  # 10pt → 太短
fr = E._pdf_fill_rules(fill_doc, [])
check("★★ 41pt 孤立横线 → 一个填空位", len(fr) == 1, str(fr))
check("太长的（分栏线）与太短的（着重号）都不算",
      all(round(x["width"]) == 41 for x in fr), str([x["width"] for x in fr]))

inside = _Doc([_Page(_grid(100, 300, 400, 400, 2, 2))])
tbl = E._pdf_tables(inside)
fr2 = E._pdf_fill_rules(inside, tbl)
check("★★ 表格里的横线**不算**填空位", fr2 == [], str(fr2[:3]))

# ══════════════════════════════════════════════════════════════════
#  T05 _prepare_lines 剔表格
# ══════════════════════════════════════════════════════════════════
print("\nT05 表格单元格不进题干")
lines = ["35.查表计算可得。", "附表1 梯形螺纹基本尺寸数值表", "公称直径",
         "36", "34.500", "36.图中宽度为45mm。"]
bbox = [[78, 460, 466, 484], [120, 505, 380, 520], [130, 550, 200, 565],
        [130, 570, 160, 585], [130, 590, 200, 605], [78, 620, 466, 640]]
tabs = [{"page": 1, "bbox": [117, 547, 244, 627],
         # ★ `text_bbox` 横向要覆盖表标题（标题比表格宽）——
         #   `_table_title_box()` 现在两个方向都扩，这里照它的输出构造。
         "text_bbox": [117, 501, 380, 627]}]
prep = PL._prepare_lines(lines, [1] * 6, [460.0] * 6, bbox, {1: 756.7}, tabs)
check("★★ 表格单元格被置空", prep[2] == "" and prep[3] == "" and prep[4] == "",
      repr(prep))
check("★ 表标题（在 text_bbox 内）也被置空", prep[1] == "", repr(prep[1]))
check("★★ 表格**之外**的行一字不动",
      prep[0] == "35.查表计算可得。" and prep[5] == "36.图中宽度为45mm。",
      repr(prep[0]) + " / " + repr(prep[5]))
check("长度不变", len(prep) == len(lines))

# ══════════════════════════════════════════════════════════════════
#  T06 _material_host 四种形态
# ══════════════════════════════════════════════════════════════════
print("\nT06 表格宿主")


def it(index, page, y0, y1, *, kind="single", bbox=None, col=0):
    return {"index": index, "page": page, "y0": y0, "y1": y1,
            "kind": kind, "bbox": bbox or [78, y0, 400, y1],
            "printed_seq": index + 1, "options": [], "col": col}


# ★ 必须带 `col`：`_same_col` 对 `col is None` 的项**恒为真**（那是为了兼容
#   单栏页/老批次）。构造里不给 col，左右栏的题就会被当成同一栏，
#   「图落在哪道题」的断言会挑到邻栏的题上去。
items = [it(0, 1, 100, 200, col=0), it(1, 1, 300, 400, col=0),
         it(2, 1, 100, 200, col=1), it(3, 1, 300, 400, col=1),
         it(4, 2, 100, 200, col=1)]
for k in (0, 1):
    items[k]["bbox"] = [78, items[k]["y0"], 400, items[k]["y1"]]
for k in (2, 3, 4):
    items[k]["bbox"] = [566, items[k]["y0"], 900, items[k]["y1"]]
cuts = {1: 500.0, 2: 500.0}

host, how = F._material_host((600, 350, 900, 420), 1, items, cuts)
check("① 图落在题区间内 → 就是这题", host is not None and host["index"] == 3
      and how == "INSIDE", f"{host and host['index']} / {how}")

host, how = F._material_host((78, 430, 400, 520), 1, items, cuts)
check("② 同栏里图在某题之后 → 取最后一题",
      host is not None and host["index"] == 1 and how == "PRECEDING",
      f"{host and host['index']} / {how}")

host, how = F._material_host((600, 40, 900, 90), 1, items, cuts)
check("★★ ③ 图在本栏最上方 → 跨栏续接到上一栏最后一题",
      host is not None and host["index"] == 1 and how == "CROSS_COLUMN",
      f"{host and host['index']} / {how}")

host, how = F._material_host((600, 40, 900, 90), 2, items, cuts)
check("★★ ④ 第 2 页第一栏顶部 → 跨页续接到第 1 页最后一题"
      "（不是本页第一题）",
      host is not None and int(host["page"]) == 1 and how == "CROSS_PAGE",
      f"page={host and host['page']} / {how}")

host, how = F._material_host((78, 40, 400, 90), 1, items, cuts)
check("★ 第 1 页第一栏顶部且前面没有页 → 归本栏第一题（不返回空）",
      host is not None and host["index"] == 0 and how == "INSIDE",
      f"{host and host['index']} / {how}")

grp = it(9, 1, 0, 0, kind="group")
grp["y0"] = None
host, _how = F._material_host((78, 430, 400, 520), 1, items + [grp], cuts)
check("★ 材料头（y0 为空）不参与表格宿主判定",
      host is not None and host["index"] == 1, str(host and host["index"]))

# ══════════════════════════════════════════════════════════════════
#  T07 表格不被配成选项
# ══════════════════════════════════════════════════════════════════
print("\nT07 表格不挂选项")
tf = {"index": 0, "page": 1, "y0": 400.0, "y1": 700.0,
      "printed_seq": 35, "kind": "single", "qtype": "TRUE_FALSE",
      "line_start": 0, "line_end": 10,
      "options": [{"label": "A", "content_text": "正确"},
                  {"label": "B", "content_text": "错误"}],
      "bbox": [78, 400, 400, 700]}
figs = [
    {"page": 1, "bbox": [117, 501, 244, 627], "kind": "TABLE"},
    {"page": 1, "bbox": [278, 501, 491, 655], "kind": "TABLE"},
]
bnd, _ = F.bind_figures(figs, items=[tf], page_heights={1: 756.7},
                        page_cuts={1: 500.0})
check("★★ 两张附表都挂 STEM（不是 OPTION_A/B）",
      [b.get("attach_point") for b in bnd] == ["STEM", "STEM"],
      str([b.get("attach_point") for b in bnd]))
check("★ 方法标成 TABLE", all(b.get("method") == F.M_TABLE for b in bnd),
      str([b.get("method") for b in bnd]))
check("★ 判断题的 A/B 选项没有被表格占用",
      all(b.get("attach_point") != "OPTION_A" for b in bnd),
      str([b.get("attach_point") for b in bnd]))

# 反例：普通位图仍按原来的判据走（表格那条不许把别的图也变成 TABLE）
plain = [{"page": 1, "bbox": [117, 501, 244, 627]}]
bnd2, _ = F.bind_figures(plain, items=[tf], page_heights={1: 756.7},
                         page_cuts={1: 500.0})
check("★ 没有 kind 标记的图仍走原判据（表格档不外溢）",
      bnd2[0].get("method") != F.M_TABLE, str(bnd2[0].get("method")))

# ══════════════════════════════════════════════════════════════════
#  T08 2688 真文件
# ══════════════════════════════════════════════════════════════════
print("\nT08 2688 真文件")
try:
    from apps.ingest.models import IngestBatch
    from apps.media.models import Asset
    from apps.media.storage import get_backend

    batch = IngestBatch.objects.filter(pk=2688).first()
    asset = None
    if batch is not None:
        keys = batch.file_keys or []
        asset = Asset.objects.filter(pk=keys[0]).first() if keys else None
except Exception as exc:  # noqa: BLE001
    skip("2688 真文件", f"库不可用：{exc}")
    batch = asset = None

if batch is None or asset is None:
    skip("2688 真文件", "批次 2688 或其源文件不在本库")
else:
    raw = get_backend().get(asset.oss_key)
    res = E.extract_lines(raw, (batch.parse_log or {}).get("filename") or "p.pdf")
    meta = res["meta"]
    tabs = meta.get("tables") or []
    check("★★ 三张附表全部识别（附表1/2 在左栏、附表3 在右栏顶部）",
          len(tabs) == 3, f"{len(tabs)} 张")
    check("★ 每张表都有网格与带标题的范围",
          all(t.get("bbox") and t.get("text_bbox") for t in tabs))
    fills = meta.get("fill_rules") or []
    p5 = [f for f in fills if f["page"] == 5]
    check("★ 第 5 页题组的 8 个填空位被量化出来（题干里没有下划线字符）",
          len(p5) == 8, f"{len(p5)} 条")
    check("★ 填空横线长度在 20–200pt（41pt 是卷面实际值）",
          all(20 <= f["width"] <= 200 for f in fills),
          str([round(f["width"]) for f in fills]))

    items, _q, _s, _a, _g = PL._segment_document(
        all_lines=res["lines"], page_of=meta["page_of"], meta=meta,
        pages=meta["pages_count"], scope=[], org_id=1, user=None)
    q35 = next((i for i in items
                if i.get("kind") == "single" and i.get("printed_seq") == 35),
               None)
    check("第 35 题还在（没有被表格行撑坏）", q35 is not None)
    if q35 is not None:
        stem = q35.get("stem_text") or ""
        check("★★ 第 35 题题干**不含**表格数据",
              "34.500" not in stem and "公差等级" not in stem
              and "螺距" not in stem, repr(stem[-60:]))
        check("★ 题干保留了正文（「查表计算可得」）",
              "查表计算可得" in stem, repr(stem[:40]))
        check("★ 第 35 题题干长度回到正常量级（原先是几十行表格）",
              len(stem) < 200, f"{len(stem)} 字")

    tables = [i for i in meta["images"] if i.get("kind") == "TABLE"]
    check("★ 三张表都渲染成了图", len(tables) == 3, str(len(tables)))
    check("★★ 表格图进了 images（走同一套归属，不是另一条链路）",
          all(i.get("data") for i in tables))

    rows = [{**x, "index": k, "options": x.get("options") or []}
            for k, x in enumerate(items)]
    cuts2 = PL._page_column_cuts(rows, meta["page_widths"],
                                 figures=meta["images"])
    fi = PL._assign_figure_ranges(rows, meta["page_heights"],
                                  page_widths=meta["page_widths"],
                                  page_cuts=cuts2)
    bnd, _iss = F.bind_figures(
        meta["images"], captions=meta.get("captions") or [],
        option_labels=meta.get("option_labels") or [], items=fi,
        page_heights=meta["page_heights"], page_cuts=cuts2,
        block_counts=PL._figure_block_counts(meta["images"]))
    tb = [(k, bnd[k]) for k in range(len(meta["images"]))
          if meta["images"][k].get("kind") == "TABLE"]
    hosts = [(fi[b["item_index"]].get("printed_seq")
              if b.get("item_index") is not None else None) for _k, b in tb]
    check("★★ 三张附表全部挂到第 35 题",
          hosts == [35, 35, 35], str(hosts))
    check("★★ 附表没有一个被挂成选项字母",
          all(not str(b.get("attach_point") or "").startswith("OPTION_")
              for _k, b in tb),
          str([b.get("attach_point") for _k, b in tb]))
    check("★ 附表 3 标了跨页/跨栏（它印在第 9 页顶部，服务第 8 页的 35 题）",
          any(b.get("debug", {}).get("cross_page") for _k, b in tb),
          str([b.get("debug", {}).get("cross_page") for _k, b in tb]))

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
