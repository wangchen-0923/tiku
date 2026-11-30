"""两份 `baseline-*.json` 的逐题逐图 diff（D 组双基线的判据）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    <py3.12> scripts/diff_ingest_baseline.py \
        --before artifacts/2688/baseline-20261103.json \
        --after  artifacts/2688/baseline-20261104.json \
        --out    artifacts/2688/diff-20261104.md

★★ 分类规则是**机械的、写在明处的**，不靠人眼看：
  「变错」（任意一条成立即记）——
     E1 图变少（`after` 的图数 < `before`）：丢图，卷面上就是少一张插图；
     E2 `attach_point` 由具体值变成空/None：原来挂上了，现在掉了；
     E3 `needs_review` 由 False → True，且不是新增的自动拆分：
        「已确认」被退回「待确认」，老师不知道要重看什么；
     E4 `qtype` 变了：题型是组卷/判分/统计的口径，动了就是动了。
  「变对」——
     F1 `needs_review` True → False（判据更确定了）；
     F2 `attach_point` 由空/None 变具体值（原来没挂上的挂上了）；
     F3 `method/binding_method` 变强（GUESS/TEXT_ONLY → CAPTION/ADJACENT/MANUAL）。
  「新增待确认」——
     N1 图变多；N2 出现 `EVEN_SPLIT`（按比例等分，边界要人核）；
     N3 `attach_point` 换了另一个**具体值**（可能是修正，也可能是判据顺序变了）。
  其余（含 bbox/confidence 小幅变化）= 未变。

★ 旧基线（1103）没有 `bbox` / `binding_method` / `auto_split` 三键 ——
  这三项在 1104 才补进导出脚本。diff 只比两边都有的键，缺的一律记「不可比」
  而不是当成 None 去比（拿 None 比会得到「全都变了」的假结论）。
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

STRONG_METHODS = {"CAPTION", "ADJACENT", "MANUAL", "ORDER", "SECTION"}
WEAK_METHODS = {"GUESS", "TEXT_ONLY", "NONE", ""}


def _items(path: Path) -> tuple[dict, dict[str, dict]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("items") or []
    return data.get("meta") or {}, {str(i.get("key")): i for i in items}


def _figs(item: dict, which: str) -> list[dict]:
    return list(item.get(which) or [])


def _point(f: dict) -> str:
    return str(f.get("attach_point") or "").upper()


def _method(f: dict) -> str:
    return str(f.get("binding_method") or f.get("method") or "").upper()


def _conf(f: dict) -> float | None:
    c = f.get("confidence")
    try:
        return round(float(c), 3) if c is not None else None
    except (TypeError, ValueError):
        return None


def _auto_split(f: dict) -> str:
    v = f.get("auto_split")
    if isinstance(v, str):
        return v
    if v is True:
        return "AUTO_SPLIT"
    debug = (f.get("attach_debug") or {}).get("auto_split")
    return str(debug or "")


def _options_all_text(item: dict) -> bool:
    """这道选择题的选项是不是**全部有文字**。

    ★ 用途：证据式改判。选项有文字 ⇒ 那个选项不是图 ⇒ 图不可能是选项图。
      改后把图挂回 STEM 是**修正**，不是「挂载点被乱改」。
    """
    opts = item.get("options")
    if not isinstance(opts, list) or len(opts) < 2:
        return False
    texts = []
    for o in opts:
        if not isinstance(o, dict):
            return False
        texts.append(str(o.get("text") or o.get("content_text") or "").strip())
    return all(texts)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", required=True)
    ap.add_argument("--after", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--which", default="figures_recomputed",
                    choices=["figures_recomputed", "figures_persisted"])
    args = ap.parse_args()

    pb, pa = Path(args.before), Path(args.after)
    meta_b, items_b = _items(pb)
    meta_a, items_a = _items(pa)

    keys = [k for k in items_b if k in items_a]
    only_b = sorted(set(items_b) - set(items_a))
    only_a = sorted(set(items_a) - set(items_b))

    wrong: list[str] = []
    right: list[str] = []
    review: list[str] = []
    unchanged = 0
    qtype_changed: list[str] = []
    fig_count_b = fig_count_a = 0

    for k in keys:
        ib, ia = items_b[k], items_a[k]
        fb, fa = _figs(ib, args.which), _figs(ia, args.which)
        fig_count_b += len(fb)
        fig_count_a += len(fa)
        tag = f"{k}（第{ib.get('page')}页 第{ib.get('seq')}题）"

        if str(ib.get("qtype") or "") != str(ia.get("qtype") or ""):
            qtype_changed.append(
                f"{tag} 题型 {ib.get('qtype')} → {ia.get('qtype')}")
            wrong.append(f"{tag} 题型变了：{ib.get('qtype')} → {ia.get('qtype')}")

        if len(fa) < len(fb):
            wrong.append(f"{tag} 图变少：{len(fb)} → {len(fa)}（丢图）")
            continue
        if len(fa) > len(fb):
            review.append(f"{tag} 图变多：{len(fb)} → {len(fa)}（需人工确认）")

        for idx in range(min(len(fb), len(fa))):
            b, a = fb[idx], fa[idx]
            bit = f"{tag} 图{idx + 1}"
            pb_, pa_ = _point(b), _point(a)
            mb, ma = _method(b), _method(a)
            nr_b, nr_a = bool(b.get("needs_review")), bool(a.get("needs_review"))
            as_a = _auto_split(a)

            if pa_ and not pb_:
                right.append(f"{bit} 挂载点 空 → {pa_}（原来没挂上）")
                continue
            if pb_ and not pa_:
                wrong.append(f"{bit} 挂载点 {pb_} → 空（掉了）")
                continue
            if nr_b and not nr_a:
                right.append(f"{bit} 待确认 → 已确认（{pb_}）")
                continue
            if not nr_b and nr_a:
                if as_a == "EVEN_SPLIT":
                    review.append(f"{bit} 新增按比例等分（边界需人工核对）")
                else:
                    wrong.append(f"{bit} 已确认 → 待确认（{pb_}）")
                continue
            if pb_ != pa_:
                # ★ F4（证据式改判）：图从 OPTION_x 回到 STEM，且该题选项**全是文字**
                #   —— 选项有文字就不可能是图，说明旧判定是把题干图挂到了文字选项上。
                #   这条不是「我觉得变对了」，而是「旧结论与选项文本自相矛盾」。
                if (pa_ == "STEM" and ma == "OPTION_TEXT_ONLY"
                        and pb_.startswith("OPTION_")
                        and _options_all_text(ia)):
                    right.append(f"{bit} 挂载点 {pb_} → STEM"
                                 f"（该题 {len(ia.get('options') or [])} 个选项都"
                                 f"有文字，图不可能是选项图；旧判定自相矛盾）")
                    continue
                if (mb in WEAK_METHODS and ma in STRONG_METHODS) \
                        or (_conf(b) or 0) < (_conf(a) or 0) - 0.1:
                    right.append(f"{bit} 挂载点 {pb_} → {pa_}（判据变强："
                                 f"{mb} {_conf(b)} → {ma} {_conf(a)}）")
                else:
                    review.append(f"{bit} 挂载点 {pb_} → {pa_}"
                                  f"（{mb} → {ma}，需人工确认）")
                continue
            if mb in WEAK_METHODS and ma in STRONG_METHODS:
                right.append(f"{bit} 判定方式变强：{mb} → {ma}")
                continue
            unchanged += 1

    lines: list[str] = []
    add = lines.append
    add(f"# 导入基线 diff · {Path(args.which).stem}")
    add("")
    add(f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    add(f"- 改前：`{pb.as_posix()}`（导出 {meta_b.get('exported_at')}）")
    add(f"- 改后：`{pa.as_posix()}`（导出 {meta_a.get('exported_at')}）")
    add(f"- 题数：{len(keys)} 题可比"
        + (f"，仅改前有 {len(only_b)} 题" if only_b else "")
        + (f"，仅改后有 {len(only_a)} 题" if only_a else ""))
    add(f"- 图数：{fig_count_b} → {fig_count_a}")
    add("")
    add("## 三组数字")
    add("")
    add("| 分类 | 条数 |")
    add("|---|---|")
    add(f"| 变错 | **{len(wrong)}** |")
    add(f"| 变对 | {len(right)} |")
    add(f"| 新增待确认 | {len(review)} |")
    add(f"| 未变 | {unchanged} |")
    add("")
    add(f"**结论：变错 = {len(wrong)}**"
        + ("（0 才算过）" if not wrong else "（>0 必须返工）"))
    add("")

    for title, rows in (("变错（E1–E4）", wrong),
                        ("变对（F1–F3）", right),
                        ("新增待确认（N1–N3）", review)):
        add(f"## {title}")
        add("")
        if rows:
            for r in rows:
                add(f"- {r}")
        else:
            add("（无）")
        add("")

    if qtype_changed:
        add("## 题型变化（E4，已计入「变错」）")
        add("")
        for r in qtype_changed:
            add(f"- {r}")
        add("")

    if only_b or only_a:
        add("## 只在一侧出现的题")
        add("")
        for k in only_b:
            add(f"- 仅改前：{k}")
        for k in only_a:
            add(f"- 仅改后：{k}")
        add("")

    # ★★ R3-补（2026-11-04）：拆分决策分布。
    #   原来基线里 `auto_split` 恒 None（导出脚本不跑拆分），于是「变错 0」
    #   只证明**归属**判据没变，拆分判据完全没有覆盖。这里单独列出来，
    #   **不计入三组数字**：1103 的旧基线没有这个字段，
    #   把「本来就没测」算成「变错」是另一种撒谎。
    def _dist(data: dict) -> Counter:
        c: Counter = Counter()
        for it in data.get("items") or []:
            for f in it.get("figures_recomputed") or []:
                c[_auto_split(f) or "（无此字段）"] += 1
        return c

    dist_a, dist_b = _dist(a), _dist(b)
    if dist_a != dist_b:
        add("## 拆分决策分布（不计入三组数字）")
        add("")
        add("| 决策 | 改前 | 改后 |")
        add("|---|---|---|")
        for k in sorted(set(dist_a) | set(dist_b)):
            add(f"| `{k}` | {dist_b.get(k, 0)} | {dist_a.get(k, 0)} |")
        add("")
        add("> 改前侧出现「（无此字段）」= 那次导出还没记录拆分决策，"
            "不是「当时判定为不拆」。本表只说明现在的覆盖范围。")
        add("")

    text = "\n".join(lines)
    if args.out:
        out = Path(args.out)
        if not out.is_absolute():
            out = ROOT / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"已写 {out}")
    print(f"变错 {len(wrong)} / 变对 {len(right)} / "
          f"待确认 {len(review)} / 未变 {unchanged}")
    for r in (wrong + review)[:12]:
        print(f"  · {r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
