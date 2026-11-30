"""验收：配图归属的方向判据（G2 · F-INGEST-FIGURE-DIR）。

    <py3.12> scripts/verify_ingest_figure_direction.py

**纯函数 + 造坐标 fixture，不连库、不连 AI**。

★★ 为什么必须造 fixture（2026-11-02）：
   存量 94 张图的绑定方法分布是：
       SEQUENCE@0.60   45 张（48%）
       OPTION_POS@0.90 18 张
       MANUAL@1.0      19 张
       OPTION_POS@0.75  4 张
       CAPTION@0.98     2 张
       (None, None)     6 张
   **`_option_band_owner` 那条判据（confidence=0.92）一张都没命中过** ——
   也就是说「拿真实数据校准阈值」这件事没有样本可用。所以阈值与方向
   只能靠几何确定，再用 fixture 把四条判据钉死。

判据：
  F01 判据 ①：四选项文字在上、四张小图在各自字母**右上方** → 四图全归本题 A–D
  F02 判据 ②：四张小图在各自字母**正下方** → 仍全归本题 A–D，且标次优方向
  F03 判据 ③：上一题最后一个选项字母紧邻本题第一张图 → 不许判给上一题
  F04 判据 ④：同一字母被两张图争抢 → 两张都 AMBIGUOUS 且 needs_review
  F05 `M_SEQUENCE` 兜底一律 `needs_review`
  F06 有符号偏移确实生效：同距离、反方向的两个字母，只有主方向那个命中
  F07 debug 里记了候选与有符号偏移（界面「为什么挂在这」有东西可展示）
  F08 结构：`OPTION_LABEL_MAX_DIST` 不再参与判定（无方向距离已废弃）
  F09 前端能渲染「待确认」与 debug（`needs_review` / `attach_debug` 有落点）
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

from apps.ingest import figures as F  # noqa: E402

IMPORT_VIEW = ROOT / "web" / "src" / "views" / "ImportView.vue"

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


def item(index: int, y0: float, y1: float, *, opts=("A", "B", "C", "D"),
         page: int = 1, seq: int | None = None) -> dict:
    return {
        "index": index, "page": page, "y0": y0, "y1": y1,
        "line_start": index * 10, "line_end": index * 10 + 5,
        "printed_seq": seq if seq is not None else index + 1,
        "kind": "single", "qtype": "SINGLE_CHOICE",
        "options": [{"label": x} for x in opts],
    }


def label(text: str, x0: float, y0: float, x1: float, y1: float,
          *, page: int = 1) -> dict:
    return {"page": page, "text": text, "bbox": [x0, y0, x1, y1], "y": y0}


def fig(x0: float, y0: float, x1: float, y1: float, *, page: int = 1) -> dict:
    return {"page": page, "bbox": [x0, y0, x1, y1]}


def attaches(bindings: list[dict]) -> list[str]:
    return [b.get("attach_point") for b in bindings]


def main() -> int:
    print("【F01 · 判据 ①：图在各自字母右上方】")
    items = [item(0, 100, 480), item(1, 480, 800)]
    labels = [
        label("A", 60, 200, 75, 212),
        label("B", 200, 200, 215, 212),
        label("C", 340, 200, 355, 212),
        label("D", 480, 200, 495, 212),
    ]
    figs = [
        fig(80, 150, 140, 190),
        fig(220, 150, 280, 190),
        fig(360, 150, 420, 190),
        fig(500, 150, 560, 190),
    ]
    b, issues = F.bind_figures(figs, option_labels=labels, items=items)
    check("四张图都归第 1 题",
          [x.get("item_index") for x in b] == [0, 0, 0, 0],
          str([x.get("item_index") for x in b]))
    check("挂到 A/B/C/D",
          attaches(b) == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"],
          str(attaches(b)))
    check("方法 OPTION_POS",
          all(x.get("method") == F.M_OPTION_POS for x in b),
          str([x.get("method") for x in b]))
    check("主方向不标待确认",
          not any(x.get("needs_review") for x in b),
          str([x.get("needs_review") for x in b]))

    print("\n【F02 · 判据 ②：图在各自字母正下方（次优方向）】")
    figs2 = [
        fig(55, 220, 115, 270),
        fig(195, 220, 255, 270),
        fig(335, 220, 395, 270),
        fig(475, 220, 535, 270),
    ]
    b2, _ = F.bind_figures(figs2, option_labels=labels, items=items)
    check("四张图仍全归第 1 题",
          [x.get("item_index") for x in b2] == [0, 0, 0, 0],
          str([x.get("item_index") for x in b2]))
    check("仍挂到 A/B/C/D",
          attaches(b2) == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"],
          str(attaches(b2)))
    check("全部标「待确认」（次优方向降一档）",
          all(x.get("needs_review") for x in b2),
          str([x.get("needs_review") for x in b2]))
    check("置信度低于主方向",
          all(float(x.get("confidence") or 0) < 0.90 for x in b2),
          str([x.get("confidence") for x in b2]))

    print("\n【F03 · 判据 ③：上一题的字母紧邻本题第一张图】")
    labels3 = [
        label("A", 60, 200, 75, 212),
        label("D", 480, 460, 495, 472),   # 第 1 题最后一个选项字母
        label("A", 60, 600, 75, 612),     # 第 2 题第一个选项字母
    ]
    figs3 = [fig(500, 485, 560, 535)]     # 紧贴第 1 题下边界（480），实属第 2 题
    b3, _ = F.bind_figures(figs3, option_labels=labels3, items=items)
    check("这一张图不许判给第 1 题",
          b3[0].get("item_index") != 0, str(b3[0].get("item_index")))
    check("应归第 2 题", b3[0].get("item_index") == 1,
          str(b3[0].get("item_index")))

    print("\n【F04 · 判据 ④：同一字母被两张图争抢】")
    figs4 = [
        fig(80, 150, 140, 190),   # A 的右上方
        fig(55, 230, 115, 275),   # A 的正下方
    ]
    b4, issues4 = F.bind_figures(figs4, option_labels=labels, items=items)
    check("两张都记 AMBIGUOUS",
          [x.get("method") for x in b4] == [F.M_AMBIGUOUS, F.M_AMBIGUOUS],
          str([x.get("method") for x in b4]))
    check("两张都标待确认",
          all(x.get("needs_review") for x in b4),
          str([x.get("needs_review") for x in b4]))
    check("有一条 AMBIGUOUS 告警",
          any("AMBIGUOUS" in s for s in issues4), str(issues4))

    print("\n【F05 · 顺序兜底一律待确认】")
    # 没有任何字母、没有图注 → 只能按空间位置兜底
    b5, _ = F.bind_figures([fig(300, 300, 360, 340)], items=items)
    check("走 SEQUENCE", b5[0].get("method") == F.M_SEQUENCE,
          str(b5[0].get("method")))
    check("标待确认", b5[0].get("needs_review") is True,
          str(b5[0].get("needs_review")))

    print("\n【F06 · 有符号偏移：方向真的参与判定】")
    # 同一个字母，图在左下方 40pt vs 右上方 40pt
    lb_one = [label("A", 300, 300, 315, 312)]
    items6 = [item(0, 100, 800)]
    up = F._signed_hit((330, 250, 390, 290), F._rect(lb_one[0]))
    # ★ 真正「正下方」：图中心 x 与字母中心 x 对齐（不是偏右 50pt）
    down = F._signed_hit((277, 330, 337, 370), F._rect(lb_one[0]))
    check("右上方命中且是主方向", up["ok"] and up["kind"] == "PRIMARY", str(up))
    check("正下方命中但是次优方向",
          down["ok"] and down["kind"] == "SECONDARY", str(down))
    check("次优方向得分更高（排序靠后）",
          down["score"] > up["score"], f"up={up['score']} down={down['score']}")

    print("\n【F07 · debug 记了候选与偏移】")
    dbg = (b[0].get("debug") or {}) if b else {}
    check("有 candidates 列表", bool(dbg.get("candidates")), str(dbg))
    first = (dbg.get("candidates") or [{}])[0]
    check("候选里有 dx / dy / kind",
          {"dx", "dy", "kind"}.issubset(first.keys()), str(first))
    check("有 chosen 与 reason",
          bool(dbg.get("chosen")) and bool(dbg.get("reason")), str(dbg))

    print("\n【F08 · 结构：无方向距离不再参与判定】")
    src = (ROOT / "server" / "apps" / "ingest" / "figures.py").read_text(
        encoding="utf-8")
    body = "\n".join(
        ln for ln in src.splitlines() if not ln.strip().startswith("#"))
    check("`OPTION_LABEL_MAX_DIST` 只在注释/常量里出现，不再做判据",
          body.count("OPTION_LABEL_MAX_DIST") == 1,
          f"出现 {body.count('OPTION_LABEL_MAX_DIST')} 次")
    check("存在 `M_AMBIGUOUS`", "M_AMBIGUOUS" in src)
    check("存在 `RANGE_BOTTOM_TOL`（下边界不许放宽）",
          "RANGE_BOTTOM_TOL" in src)

    print("\n【F09 · 落库与界面字段有落点】")
    pipe = (ROOT / "server" / "apps" / "ingest" / "pipeline.py").read_text(
        encoding="utf-8")
    check("pipeline 把 `needs_review` 写进 raw_segment.figures",
          '"needs_review"' in pipe)
    check("pipeline 把 `attach_debug` 写进 raw_segment.figures",
          '"attach_debug"' in pipe)
    view = IMPORT_VIEW.read_text(encoding="utf-8") if IMPORT_VIEW.exists() else ""
    check("前端渲染「待确认」", "待确认" in view)
    check("前端能展开「为什么挂在这」", "为什么挂在这" in view)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("\n失败清单：")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
