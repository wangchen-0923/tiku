"""汇总「按知识卡规则优化」已回写的卡片，生成前后对照报告。"""
from __future__ import annotations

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

NOTE = "按知识卡规则优化：标题/归类/正文"
OUT = Path("D:/tiku/artifacts/kb_optimize_pilot_20261205.md")

v2s = list(
    KnowledgeEntryVersion.objects
    .filter(version_no=2, change_note=NOTE)
    .select_related("entry")
    .order_by("entry_id")
)
lines = [
    "# 知识卡优化试点（文档 43）",
    "",
    "- 时间：2026-12-05",
    "- 模式：已回写（dry-run 审阅后 apply）",
    f"- 卡片数：{len(v2s)}",
    "- 范围：短标题 / `#N` 编号标题的存量卡；`node_ids` 与 `block_ids` 原样保留",
    "",
    "| id | 类型 | 标题（v1 → v2） | 正文字数（v1 → v2） |",
    "|---|---|---|---|",
]
for v2 in v2s:
    v1 = (
        KnowledgeEntryVersion.objects
        .filter(entry_id=v2.entry_id, version_no=1)
        .first()
    )
    old_title = v1.title if v1 else "（无 v1）"
    old_len = len(v1.content_snapshot or "") if v1 else 0
    lines.append(
        f"| {v2.entry_id} | {v2.entry.entry_type} "
        f"| {old_title} → {v2.title} "
        f"| {old_len} → {len(v2.content_snapshot or '')} |"
    )
lines += [
    "",
    "## 说明",
    "",
    "- 全部卡片保留 v1 快照，可逐张回看/回滚。",
    "- 首批 10 张（5979/5980/8349/8350/8351/8354-8358）另见同目录 `kb_optimize_pilot_20261205.json`；",
    "  后续 28 张的逐条 warnings/calibration_notes 已随 JSON 保留（覆盖为最新一批）。",
    "- 仍有 3053 张标题以 `#N` 结尾，属存量大头；需按节点分批、先 dry-run 再回写。",
]
OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("WROTE", OUT, "cards", len(v2s))
