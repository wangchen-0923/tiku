"""P4 · 卡正文 ↔ 原文块 事实性核对（只出清单，不改正文）。

    python scripts/kb_audit_entries.py --out docs/教材/两本教材-卡正文核对清单.md

判据（只抓**可判定的错**，不做语义改写）：

  1. 数值缺失：卡里出现的数字（含小数、百分号）在**绑定的块**里一个都找不到
     → 要么卡写错了数，要么绑错了块。两类都要人看一眼。
  2. 旧版已知错字：`COURSES.md` / 两本国标校核记录登记过的形近误字
     （如 `38CrMoA1`、`氮气`渗氮、`水確`、`情轮`、`牙型角` 掉字），
     在新教材里是否还在。
  3. 符号缺失：卡里的 `Φ` `±` `Ra` `HRC` `HBW` 等符号块里没有对应形态。

输出按课程分组，每条给：卡 id / 节点 / 卡正文 / 块页码 / 缺失项。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

from apps.knowledge.models import (  # noqa: E402
    KnowledgeEntry, KnowledgeEntryBlockRef, KnowledgeEntryNode, KnowledgeSourceBlock,
)

NUM_RE = re.compile(r"\d+(?:\.\d+)?")
SYM_RE = re.compile(r"(Φ|φ|±|Ra|HRC|HBW|HBS|HV|°|×|mm)")
LEGACY_ERRATA = {
    "38CrMoA1": "末位是字母 l（铝），标准牌号 38CrMoAl",
    "氮气": "渗氮介质是氨气 NH3，不是氮气",
    "水確": "应为「水碓」",
    "情轮": "应为「惰轮」",
    "牙型角": "若指牙侧角，应为牙型斜角",
    "RuT420": "教材牌号与强度自相矛盾（RuT400/RuT420）",
    "螺纹上相邻": "国标表述是「同一条螺旋线上」",
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/教材/两本教材-卡正文核对清单.md")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    rows: list[dict] = []
    stat: Counter = Counter()
    refs = KnowledgeEntryBlockRef.objects.select_related("entry", "block").order_by("entry_id")
    node_of: dict[int, str] = {}
    for link in KnowledgeEntryNode.objects.select_related("node").values(
            "entry_id", "node__name", "node__code"):
        node_of.setdefault(link["entry_id"], f"{link['node__code']} {link['node__name']}")

    for i, ref in enumerate(refs.iterator(chunk_size=200)):
        if args.limit and i >= args.limit:
            break
        e, b = ref.entry, ref.block
        if e.deleted_at or b.deleted_at:
            continue
        block_text = b.text or ""
        card = e.content or ""
        missing_nums = [n for n in NUM_RE.findall(card)
                        if n not in block_text and n.replace(".0", "") not in block_text]
        missing_syms = [s for s in set(SYM_RE.findall(card)) if s not in block_text]
        hit_errata = [k for k in LEGACY_ERRATA if k in card and k not in block_text]
        stat["cards"] += 1
        if missing_nums:
            stat["num_missing"] += 1
        if missing_syms:
            stat["sym_missing"] += 1
        if hit_errata:
            stat["errata"] += 1
        if missing_nums or hit_errata:
            rows.append({
                "entry_id": e.id, "course": e.course_id,
                "node": node_of.get(e.id, ""), "card": card,
                "page": b.page_no, "path": b.heading_path or "",
                "nums": missing_nums, "syms": missing_syms, "errata": hit_errata,
            })

    print("核对卡片", stat["cards"], "数值缺口", stat["num_missing"],
          "符号缺口", stat["sym_missing"], "旧错字命中", stat["errata"])

    lines = ["# 两本教材 · 卡正文核对清单（P4）", "",
             "> 自动核对：卡正文里的数字/符号是否出现在**它绑定的原文块**里。",
             "> 只列可判定项，不做同义改写判断；每条都要人看一次再决定改卡还是改绑。", "",
             f"- 核对卡片 {stat['cards']} 张；数值缺口 {stat['num_missing']}；"
             f"符号缺口 {stat['sym_missing']}；旧版错字仍命中 {stat['errata']}", ""]
    by_course: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_course[r["course"]].append(r)
    for cid, items in sorted(by_course.items()):
        lines += [f"## 课程 {cid}（{len(items)} 条）", "",
                  "| 卡 id | 知识点 | 卡正文 | 页码 | 缺失数字 | 旧错字 |",
                  "|---|---|---|---:|---|---|"]
        for r in items:
            card = r["card"].replace("|", "／")[:70]
            lines.append(
                f"| {r['entry_id']} | {r['node'][:26]} | {card} | {r['page']} | "
                f"{'、'.join(r['nums'][:6]) or '-'} | {'、'.join(r['errata']) or '-'} |")
        lines.append("")
    Path(args.out).write_text("\n".join(lines), encoding="utf-8")
    print("写入", args.out)


if __name__ == "__main__":
    main()
