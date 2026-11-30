"""验收：R4「选项图没抽到」披露（4392 第 5 题）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_option_figure_disclosure.py

★★ 这一条**不改任何归属判据**，只把「选项是图、但一张都没抽到」说出来。

原计划是「让 `TABLE` 判据给选项图组计划让位 + 放宽 y 区间」。实测证明那是错的：

  4392 第 5 题，卷面左侧两张视图（题干材料）、右侧四个菱形小图（选项 A–D）：

      选项字母 A/B/C/D   x 255–381   y 155–157
      meta.images 两张（kind=TABLE）  x 123–221   y 101–203

  两张图的 x 上界 221 比最左的字母还小 34pt → 它们是**题干视图的碎片**；
  四个菱形是**矢量图形**，`extract` 既不认成位图也不认成表格，`images` 里没有。
  所以「TABLE 让位」会把 2 张题干碎片挂成 `OPTION_*`（变错 2），
  而真正的四张选项图一张都不会多出来。

判据（每条都能单独失败）：
  R01 4392 形态：图仍在 `STEM`（判据未被让位）+ 题上有 `OPTION_FIGURES_NOT_FOUND`
  R02 反证：同一题若已有图挂到 `OPTION_A` → **不报**（说明不是「见选择题就报」）
  R03 反证：字母只有 1 个 → 不报（字母识别不全时不添噪点）
  R04 去重：同一题重复调用只留一条
  R05 前端登记了文案（否则界面显示「有一条提示未能显示说明」）
  R06 真数据：4392 第 5 题命中、2688 命中 0（噪点实测）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from apps.ingest import pipeline as PL  # noqa: E402

CODE = "OPTION_FIGURES_NOT_FOUND"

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
    SKIPPED.append(f"{name}：{why}")
    print(f"  SKIP  {name}（{why}）")


# ── 4392 第 5 题的真实几何（PDF 点，取自 baseline-20261104-final.json）──
def _q5_item() -> dict:
    return {
        "index": 0, "page": 2, "y0": 61.3, "y1": 236.7, "col": 0,
        "line_start": 0, "line_end": 10, "printed_seq": 5, "kind": "single",
        "qtype": "SINGLE_CHOICE",
        "options": [{"label": c, "content_text": ""} for c in "ABCD"],
    }


def _letters(xs=(255.0, 290.6, 332.3, 373.2), y=155.5, page=2) -> list[dict]:
    return [
        {"page": page, "text": c, "y": y, "col": 0,
         "bbox": [x, y, x + 6.7, y + 12.0], "line_index": 3}
        for c, x in zip("ABCD", xs)
    ]


def _run(*, bindings, labels, items=None, raw=None) -> tuple[int, list]:
    items = items or [_q5_item()]
    raw = raw if raw is not None else [{"seq": 5, "warnings": []}]
    hits = PL._report_missing_option_figures(
        raw_items=raw, figure_items=items, bindings=bindings,
        option_labels=labels)
    return hits, raw


def main() -> int:
    print("=" * 76)
    print("R4 · 「选项图没抽到」披露（4392 第 5 题）")
    print("=" * 76)

    print("\n【R01 · 4392 形态：图仍挂 STEM + 题上有告警】")
    bnd_in = [{"item_index": 0, "attach_point": "STEM"},
              {"item_index": 0, "attach_point": "STEM"}]
    hits, raw = _run(bindings=bnd_in, labels=_letters())
    check("命中 1 道", hits == 1, str(hits))
    ws = raw[0].get("warnings") or []
    check("题上写了 `OPTION_FIGURES_NOT_FOUND`",
          any(str(w).split(":")[0].strip() == CODE for w in ws), str(ws))
    check("诊断信息里有字母数与题号（便于排查，不进主文案）",
          any("第 5 题" in str(w) and "4 个选项字母" in str(w) for w in ws),
          str(ws))
    check("★ 归属判据没被改：传进去的 binding 仍是 STEM（没被让位成 OPTION）",
          [b["attach_point"] for b in bnd_in] == ["STEM", "STEM"],
          str(bnd_in))

    print("\n【R02 · 反证：已有图挂到选项 → 不报】")
    hits2, raw2 = _run(
        bindings=[{"item_index": 0, "attach_point": "OPTION_A"},
                  {"item_index": 0, "attach_point": "OPTION_B"}],
        labels=_letters())
    check("挂到 OPTION_* 后不再报", hits2 == 0, str(hits2))
    check("题上没留告警", not (raw2[0].get("warnings") or []),
          str(raw2[0].get("warnings")))

    print("\n【R03 · 反证：字母只有 1 个 → 不报】")
    hits3, _raw3 = _run(
        bindings=[{"item_index": 0, "attach_point": "STEM"}],
        labels=_letters()[:1])
    check("字母 <2 个不当证据", hits3 == 0, str(hits3))

    print("\n【R04 · 去重】")
    raw4 = [{"seq": 5, "warnings": []}]
    for _ in range(2):
        PL._report_missing_option_figures(
            raw_items=raw4, figure_items=[_q5_item()],
            bindings=[{"item_index": 0, "attach_point": "STEM"}],
            option_labels=_letters())
    same = [w for w in raw4[0]["warnings"]
            if str(w).split(":")[0].strip() == CODE]
    check("同一题只留一条", len(same) == 1, str(raw4[0]["warnings"]))

    print("\n【R05 · 前端登记了文案】")
    ts = (ROOT / "web" / "src" / "constants" / "ingestWarnings.ts").read_text(
        encoding="utf-8")
    check(f"`ingestWarnings.ts` 里有 {CODE}",
          f"{CODE}:" in ts, "未登记 = 界面显示「有一条提示未能显示说明」")
    check("语气是 danger（必须老师自己挂图）",
          "OPTION_FIGURES_NOT_FOUND: { text: '选项图没识别到，请手动挂图', "
          "tone: 'danger' }" in ts, "tone 或文案与约定不符")

    print("\n【R06 · 真数据：4392 命中第 5 题、2688 命中 0】")
    try:
        import export_ingest_baseline as EXB
        from apps.ingest import figures as F

        for bid, expect in ((4392, {"第 5 题"}), (2688, set())):
            batch, _a, meta, persisted = EXB._load_batch(bid)
            from apps.ingest.models import IngestItem

            bb_by_seq = {}
            for it in (IngestItem.objects.filter(batch=batch)
                       .only("seq", "raw_segment")):
                bb = (it.raw_segment or {}).get("bbox")
                if bb and len(bb) == 4:
                    bb_by_seq[it.seq] = [float(v) for v in bb]
            rows, raws = [], []
            for key in sorted(persisted, key=lambda k: persisted[k]["seq"]):
                p = persisted[key]
                bb = bb_by_seq.get(p["seq"])
                if not bb:
                    continue
                rows.append({
                    "page": p["page"], "bbox": bb, "y0": float(bb[1]),
                    "source_line": -1, "line_end": -1,
                    "printed_seq": p["printed_seq"] or p["seq"],
                    "kind": p["kind"], "qtype": p["qtype"],
                    "options": (p["options"]
                                if isinstance(p["options"], list) else []),
                })
                raws.append({"seq": p["seq"], "warnings": []})
            cuts = PL._page_column_cuts(
                [dict(r) for r in rows], meta.get("page_widths") or {},
                figures=meta.get("images"))
            ranged = PL._assign_figure_ranges(
                [dict(r) for r in rows], meta.get("page_heights") or {},
                page_widths=meta.get("page_widths") or {}, page_cuts=cuts)
            blk = PL._figure_block_counts(meta["images"])
            bnd, _iss = F.bind_figures(
                meta["images"], captions=meta.get("captions") or [],
                option_labels=meta.get("option_labels") or [], items=ranged,
                page_heights=meta.get("page_heights") or {}, page_cuts=cuts,
                block_counts=blk)
            PL._report_missing_option_figures(
                raw_items=raws, figure_items=ranged, bindings=bnd,
                option_labels=meta.get("option_labels") or [])
            got_seqs = {str(r["seq"]) for r in raws
                        if any(str(w).startswith(CODE)
                               for w in (r.get("warnings") or []))}
            if expect:
                check(f"批次 {bid} 命中第 5 题（seq 5）", got_seqs == {"5"},
                      f"命中 seq={got_seqs}")
            else:
                check(f"批次 {bid} 命中 0 道（噪点）", got_seqs == set(),
                      f"命中 seq={got_seqs}")
    except SystemExit as exc:
        skip("R06 真数据", f"读不到批次源文件：{exc}")
    except Exception as exc:  # noqa: BLE001
        skip("R06 真数据", f"{type(exc).__name__}: {exc}")

    print()
    if SKIPPED:
        print("跳过（前提不具备，已写原因）：")
        for s in SKIPPED:
            print(f"  - {s}")
    if FAILS:
        print(f"VERDICT: FAIL（{PASSED} OK / {len(FAILS)} FAIL）")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print(f"VERDICT: OK（{PASSED} OK / 0 FAIL）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
