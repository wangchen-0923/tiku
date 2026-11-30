# -*- coding: utf-8 -*-
"""《零件测量》知识点包特征扫描 —— 只找「容易错的那一小撮」，不是通读。

扫描思路与《机械基础》一致：681 条靠人眼通读必然漏，先用特征把风险条圈出来。

    python scripts/migrate/_scan_ljcl.py            # 打印汇总 + 明细
    python scripts/migrate/_scan_ljcl.py --cat std  # 只看某一类
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

PACK = Path("docs/教材/零件测量-知识体系包.json")

# ── 特征定义 ────────────────────────────────────────────────────────────────
# 每条：(类别, 正则, 为什么值得查)
FEATURES: list[tuple[str, re.Pattern, str]] = [
    ("std", re.compile(r"GB(?:/T)?\s*\d"),
     "标准号最容易被读成假编号，年份也会丢"),
    ("symbol", re.compile(r"[ØΦφ⌀∠⊥∥⌓◎⌒⏥⊘±≦≧≤≥≠∞]"),
     "形位公差符号/直径符号，OCR 常变成形近汉字"),
    ("units", re.compile(r"\d(?:\.\d+)?\s*(?:mm|μm|um|°|′|″|℃|%|HRC|HBW|HRB|HV)"),
     "数值与单位的对应关系会错位"),
    ("range", re.compile(r"\d+\s*[～~\-—]\s*\d+"),
     "缺位、串位、上下限颠倒的高发区"),
    ("formula", re.compile(r"[=＝]\s*[^\s，。；]{0,20}[a-zA-Zα-ωΑ-Ω]"),
     "分式/下标上下标在 OCR 里常串行"),
    ("grade", re.compile(r"IT\d{1,2}|h\d{1,2}|H\d{1,2}|g\d{1,2}|f\d{1,2}|js\d{1,2}|Ra\s*\d|Rz\s*\d"),
     "公差等级与粗糙度代号，数字错了整条失效"),
    ("residue", re.compile(r"(.)\1{2,}|[，。；：]{2,}|^[，。、）】]|[（(][^）)]{0,2}$"),
     "重复字符/孤立标点/括号未闭合 = OCR 吞字或串行"),
]

# 常见 OCR 形近字（在测量语境里几乎一定错）
SUSPECT_CHARS = [
    ("游标卡尺", "游际卡尺"),
    ("千分尺", "千分尽"),
    ("粗糙度", "粗糟度"),
    ("公差", "公羞"),
    ("偏差", "偏羞"),
    ("读数值", "谈数值"),
    ("刻度", "刻渡"),
    ("测量", "测最"),
]


def spread(pack: dict):
    for ch in pack["chapters"]:
        for t in ch["tasks"]:
            for kn in t["knowledge"]:
                for i, e in enumerate(kn["entries"]):
                    if isinstance(e, dict):
                        e = e.get("content", "")
                    yield ch["code"], t["code"], kn["code"], kn["name"], i, e


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cat", default="", help="只看某一类特征")
    ap.add_argument("--json-out", default="", help="把命中明细写成 JSON")
    args = ap.parse_args()

    pack = json.loads(PACK.read_text(encoding="utf-8"))
    total = 0
    hits: dict[str, list[dict]] = defaultdict(list)

    for ch, t, kc, kn, i, e in spread(pack):
        total += 1
        for cat, pat, _why in FEATURES:
            m = pat.search(e)
            if m:
                hits[cat].append({"chapter": ch, "task": t, "node": kc,
                                  "node_name": kn, "idx": i, "match": m.group(0),
                                  "text": e})
        for right, wrong in SUSPECT_CHARS:
            if wrong in e:
                hits["typo"].append({"chapter": ch, "task": t, "node": kc,
                                     "node_name": kn, "idx": i, "match": wrong,
                                     "text": e})

    print(f"条目总数 {total}")
    print("\n=== 特征命中（同一条可命中多类）===")
    for cat, _p, why in FEATURES:
        print(f"  {cat:8s} {len(hits[cat]):>4d}   {why}")
    print(f"  {'typo':8s} {len(hits['typo']):>4d}   已知形近错字")

    seen: set[tuple[str, int]] = set()
    for cat in hits:
        for h in hits[cat]:
            seen.add((h["node"], h["idx"]))
    print(f"\n去重后进入人工核对的条目：{len(seen)} / {total} "
          f"({len(seen) / total * 100:.0f}%)")

    if args.cat:
        rows = hits.get(args.cat, [])
        print(f"\n=== [{args.cat}] {len(rows)} 条 ===")
        for h in rows:
            print(f"{h['node']}#{h['idx']} [{h['match']}] {h['text']}")
    else:
        for cat in list(hits):
            print(f"\n=== [{cat}] {len(hits[cat])} 条 ===")
            for h in hits[cat]:
                print(f"{h['node']}#{h['idx']} [{h['match']}] {h['text']}")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({k: v for k, v in hits.items()}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        print(f"\n清单 → {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
