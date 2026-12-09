# -*- coding: utf-8 -*-
"""把「块体检判据」应用到**全部活块**（幂等，可反复跑）。

    python scripts/kb_backfill_block_quality.py --dry-run
    python scripts/kb_backfill_block_quality.py

★ 为什么要有这个脚本：体检判据是代码（`apps.knowledge.block_scan`），
  而三列是数据。判据一改（本轮的 TAIL 校准 / 小数误判 / 版权页），
  存量数据不会自己变 —— 表现是「界面显示 A，下游却按 B 对待」，
  两边都不报错。`verify_knowledge_block_scan.py` 的 S1 就是守这条的。

★ 与旧做法（按重建 JSON 回填）的差别：**从库内 text 重算**。
  按 JSON 回填只能覆盖当时重建过的那两份资料，其余资料（实测 doc 153）
  永远拿默认 A 级、零缺陷 —— 那等于「这些块永远可信」，闸门形同虚设。
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from apps.knowledge.block_scan import scan_block  # noqa: E402
from apps.knowledge.models import KnowledgeSourceBlock  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    qs = KnowledgeSourceBlock.objects.filter(deleted_at__isnull=True).order_by("id")
    total = qs.count()
    before = Counter(qs.values_list("quality_grade", flat=True))
    changed = 0
    touched_docs: Counter = Counter()

    batch: list[KnowledgeSourceBlock] = []
    for blk in qs.only("id", "document_id", "text", "quality_grade",
                       "quality_defects", "quality_anchors"):
        grade, defects, anchors = scan_block(blk.text)
        if (grade != (blk.quality_grade or "A")
                or defects != (blk.quality_defects or [])
                or anchors != (blk.quality_anchors or [])):
            blk.quality_grade = grade
            blk.quality_defects = defects
            blk.quality_anchors = anchors
            batch.append(blk)
            changed += 1
            touched_docs[blk.document_id] += 1
            if len(batch) >= 200:
                if not args.dry_run:
                    KnowledgeSourceBlock.objects.bulk_update(
                        batch, ["quality_grade", "quality_defects", "quality_anchors"])
                batch = []
    if batch and not args.dry_run:
        KnowledgeSourceBlock.objects.bulk_update(
            batch, ["quality_grade", "quality_defects", "quality_anchors"])

    after = Counter(
        KnowledgeSourceBlock.objects.filter(deleted_at__isnull=True)
        .values_list("quality_grade", flat=True)
    )
    print(f"{'[dry-run] ' if args.dry_run else ''}活块 {total} · 需更新 {changed}")
    print(f"  前：{dict(before)}")
    print(f"  后：{dict(after) if not args.dry_run else '（未写库）'}")
    if touched_docs:
        print(f"  涉及资料：{dict(touched_docs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
