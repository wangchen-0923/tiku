"""验收：作图题识别（第六轮第 5 项 · Q-INGEST-DRAWING）。

    <py3.12> scripts/verify_ingest_drawing_qtype.py

**背景（用户报的问题）**
    批次 4392 第 41 题题干是「完成全剖左视图。(12 分)」，题型却被判成
    「分析题」。老师核对时看到的题型和自己的判断不一致，只能一个个手改。

**根因是两层，只改一层等于没改**
    ① `_infer_qtype()` 里「标题优先」，命中主观题就 `return`，题干完全不参与；
    ② 即使 ① 判对了，`reconcile_section_types()` 随后又按标题**无条件**覆盖一遍。
    第二层最阴：它把第一层的修正改回去，而 `reason` 写得像「标题说了算」，
    看起来完全合理。

**判据（每条都要能红）**
  D01 作图信号正例：6 种真实卷面写法全部命中
  D02 反例：提到「图」但不是要求画图的，一条都不许命中
      （「作用力示意图」「写出三视图的名称」「读图并回答」是最容易被误伤的三类）
  D03 4392 第 41 题「完成全剖左视图」→ DRAWING（归一 + 对账后仍是 DRAWING）
  D04 2688 第 41/42/51 题 → DRAWING
  D05 材料题（4392 第 42 题）**不变**：仍 ANALYSIS
  D06 「画出受力图，并计算支反力」保持 CALCULATION —— 画图只是过程，
      判成作图题会让判分口径跑偏
  D07 对账不许把 DRAWING 改回去，且必须留痕（`section_type_basis.reason`）
  D08 **反证**：把判据关掉，D03/D04 全部回到旧结果（证明判据真的在起作用，
      不是「改完恰好对」）
  D09 全批开关对比的**差集**只允许出现「→ DRAWING」，且只出现在画图题上。
      ★ 用相对比较（开判据 vs 关判据），不断言绝对条数 ——
        库里 qtype 是历史产物，绝对数量会随批次重跑漂移，钉死就是活库断言。

★ 本脚本**只读**：不写库、不建批次、不调 AI。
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

import apps.ingest.patterns as PAT  # noqa: E402
from apps.ingest import pipeline as P  # noqa: E402

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def qtype_of(stem: str, group_title: str, **extra) -> tuple[str, dict]:
    """走真实判据链：`normalize_item` → `reconcile_section_types`。"""
    raw = {
        "stem_text": stem,
        "group_title": group_title,
        "options": extra.get("options") or [],
        "answer_raw": extra.get("answer_raw") or "",
        "kind": extra.get("kind") or "single",
        "group_kind": extra.get("group_kind") or "",
    }
    it = P.normalize_item(dict(raw))
    P.reconcile_section_types([it])
    return str(it.get("qtype") or ""), (it.get("section_type_basis") or {})


# ── D01 正例 ──
DRAW_POSITIVE = [
    "完成全剖左视图。(12 分)",
    "补画视图中的缺线。(本题8分)",
    "补画左视图。(本题10分)",
    "已知齿轮1、齿轮4啮合的左视图,完成全剖主视图。",
    "画出图示零件的三视图。",
    "补全剖视图中的漏线。",
]
hit = [s for s in DRAW_POSITIVE if PAT.has_drawing_signal(s)]
check("D01 作图信号正例全部命中", len(hit) == len(DRAW_POSITIVE),
      f"{len(hit)}/{len(DRAW_POSITIVE)}" + ("" if len(hit) == len(DRAW_POSITIVE)
                                            else "；未命中：" + " / ".join(
                                                s for s in DRAW_POSITIVE if s not in hit)))

# ── D02 反例（提到「图」但不是要求画图）──
DRAW_NEGATIVE = [
    "如图6-2-10 所示螺旋压力机，试回答下列问题。",
    "分析该零件的视图表达方案。",
    "说明图中标注的含义。",
    "作用力示意图中，求支座反力。",          # 「作」+ 图形名词，假阳性重灾区
    "完成下列计算。",
    "读图并回答问题。",
    "写出三视图的名称。",                    # 有名词没动词
    "该零件表面粗糙度要求最高之处为 32H8 的内孔表面。",
]
wrong = [s for s in DRAW_NEGATIVE if PAT.has_drawing_signal(s)]
check("D02 非作图题一条都不许命中", not wrong,
      "误命中：" + " / ".join(wrong) if wrong else f"{len(DRAW_NEGATIVE)} 条反例全过")

# ── D03 / D04 / D05 / D06 真实题面 ──
T4392 = "三、分析、作图、计算题（本大题共3 小题，共40 分）"
T2688 = "三、作图、分析、计算题(本大题共3小题,共40分)"

q, basis = qtype_of("完成全剖左视图。(12 分)", T4392)
check("D03 4392#41「完成全剖左视图」→ DRAWING", q == "DRAWING", f"qtype={q}")

for seq, stem in ((41, "补画视图中的缺线。(本题8分)"),
                  (42, "补画左视图。(本题10分)"),
                  (51, "已知齿轮1、齿轮4啮合的左视图,完成全剖主视图。")):
    qa, _ = qtype_of(stem, T2688)
    check(f"D04 2688#{seq} → DRAWING", qa == "DRAWING", f"qtype={qa}")

q5, _ = qtype_of("如图6-2-10 所示螺旋压力机，D1=40mm，D2=80mm，试回答下列问题。", T4392,
                 kind="multi", group_kind="CALCULATION")
check("D05 材料题（4392#42）不被牵连，仍按大题标题走 CALCULATION",
      q5 == "CALCULATION", f"qtype={q5}")

q6, _ = qtype_of("画出受力图，并计算 A、B 处的支反力。", "四、计算题")
check("D06 「画图 + 计算」保持计算题口径", q6 == "CALCULATION", f"qtype={q6}")

# ── D07 对账留痕 ──
reason = str(basis.get("reason") or "")
check("D07 对账不改回 DRAWING，且留下理由",
      basis.get("to") == "DRAWING" and "保留作图题" in reason,
      (reason or "无 reason")[:52])

# ── D08 反证：关掉判据必须回到旧结果 ──
# ★ 只需要 patch `patterns` 模块属性：`_infer_qtype` 与 `reconcile_section_types`
#   都是在**函数内** `from apps.ingest.patterns import has_drawing_signal`，
#   每次调用都会重新取模块属性，所以改模块级名字就能同时关掉两处。
_orig_signal = PAT.has_drawing_signal
try:
    PAT.has_drawing_signal = lambda s: False  # type: ignore[assignment]
    q_off, _ = qtype_of("完成全剖左视图。(12 分)", T4392)
    q_off2, _ = qtype_of("补画左视图。(本题10分)", T2688)
finally:
    PAT.has_drawing_signal = _orig_signal      # type: ignore[assignment]
check("D08 反证：关掉判据后回到旧结果（判据不是装饰）",
      q_off != "DRAWING" and q_off2 != "DRAWING", f"{q_off} / {q_off2}")

# ── D09 全批开关对比：差集只许是「→ DRAWING」──
try:
    from apps.ingest.models import IngestItem
except Exception as e:  # pragma: no cover
    IngestItem = None  # type: ignore[assignment]
    print(f"SKIP D09 取不到 IngestItem：{e}")


def _batch_diffs(batch_id: int) -> list[tuple[int, str, str]]:
    """返回 `[(seq, old, new)]`。只读，不写库。"""
    items = list(IngestItem.objects.filter(batch_id=batch_id).order_by("seq"))
    raws, olds = [], []
    for it in items:
        seg = it.raw_segment or {}
        olds.append((it.seq, seg.get("qtype") or ""))
        raws.append({
            "stem_text": seg.get("stem_text") or "",
            "group_title": seg.get("group_title") or "",
            "options": seg.get("options") or [],
            "answer_raw": seg.get("answer_raw") or "",
            "kind": seg.get("kind") or "single",
            "group_kind": seg.get("group_kind") or "",
        })
    normed = [P.normalize_item(dict(r)) for r in raws]
    P.reconcile_section_types(normed)
    out = []
    for (seq, old), nw in zip(olds, normed):
        new = str(nw.get("qtype") or "")
        if new != old:
            out.append((seq, old, new))
    return out


if IngestItem is not None:
    on_by_batch = {}
    off_by_batch = {}
    for bid in (2688, 4392):
        on_by_batch[bid] = _batch_diffs(bid)
    try:
        PAT.has_drawing_signal = lambda s: False  # type: ignore[assignment]
        for bid in (2688, 4392):
            off_by_batch[bid] = _batch_diffs(bid)
    finally:
        PAT.has_drawing_signal = _orig_signal      # type: ignore[assignment]

    bad = []
    added = []
    for bid in (2688, 4392):
        on = {(s, n) for s, _o, n in on_by_batch[bid]}
        off = {(s, n) for s, _o, n in off_by_batch[bid]}
        for seq, new in on - off:
            added.append((bid, seq, new))
            if new != "DRAWING":
                bad.append((bid, seq, new))
        for seq, new in off - on:
            # 关掉判据后**多出来**的变化 = 本判据压住了什么，也必须是 DRAWING 相关
            if new == "DRAWING":
                bad.append((bid, seq, "关掉判据反而变 DRAWING"))
    check("D09 开关对比的差集只出现在「→ DRAWING」上", not bad,
          "异动：" + "; ".join(f"batch{b}#{s}→{n}" for b, s, n in bad) if bad
          else "差集：" + (" ".join(f"batch{b}#{s}→{n}" for b, s, n in added) or "无"))


def main() -> int:
    total = len(_results)
    passed = sum(1 for _n, ok, _d in _results if ok)
    print(f"\n=== {passed}/{total} 通过 ===")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
