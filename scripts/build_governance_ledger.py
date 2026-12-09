"""汇总自动治理各批 JSONL，输出总台账（含剩余孤儿卡）。"""
from __future__ import annotations

import glob
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")
os.environ.setdefault("ZF_DB_HOST", "127.0.0.1")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_DB_NAME", "zhifou")
os.environ.setdefault("ZF_DB_USER", "zhifou")
os.environ.setdefault("ZF_DB_PASSWORD", "zhifou")
os.environ.setdefault("ZF_DB_ENGINE", "postgres")

import django

django.setup()

from apps.knowledge.models import KnowledgeEntry, KnowledgeEntryVersion  # noqa: E402

OUT = Path("D:/tiku/artifacts/kb_title_governance_ledger_20261205.md")
FILES = sorted(glob.glob("D:/tiku/artifacts/kb_title_governance*_20261205.jsonl"))

rows = []
for fp in FILES:
    name = Path(fp).name
    for line in Path(fp).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            rec["_file"] = name
            rows.append(rec)

by_status: dict[str, int] = {}
for r in rows:
    by_status[r.get("status", "?")] = by_status.get(r.get("status", "?"), 0) + 1
cards = sum(int(r.get("count") or 0) for r in rows)
applied_cards = sum(
    int(r.get("count") or 0) for r in rows if r.get("status") == "applied"
)
optimized = KnowledgeEntryVersion.objects.filter(
    version_no=2, change_note="按知识卡规则优化：标题/归类/正文",
).count()
remaining = list(
    KnowledgeEntry.objects.for_org(1)
    .filter(title__regex=r"#\d+$")
    .values("id", "title", "entry_type")
)

lines = [
    "# 存量知识卡标题治理 · 总台账",
    "",
    "- 时间：2026-12-05",
    f"- 自动批文件：{len(FILES)} 个",
    f"- 节点记录：{len(rows)}（{by_status}）",
    f"- 覆盖卡片：{cards}（回写 {applied_cards}）",
    f"- 全库累计 v2：{optimized}",
    f"- 剩余 `#N`：{len(remaining)}",
    "",
    "## 剩余卡片",
    "",
]
for r in remaining:
    lines.append(
        f"- id={r['id']} · {r['entry_type']} · {r['title']} · **未挂知识点**"
    )
lines += [
    "",
    "## 说明",
    "",
    "剩余 3 张是同一主题的 `#1/#2/#3`，没有任何 `entry_links`，属孤儿卡。",
    "`update_entry` 要求至少一个知识点，批量脚本不能替它们猜归属；需人工确认节点后合并/改写。",
]
OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("WROTE", OUT, "files", len(FILES), "records", len(rows),
      "cards", cards, "optimized", optimized, "remaining", len(remaining))
