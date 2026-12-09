"""为存量资料重建「知识点段」（方案 51 §S4）。

用法：
    python scripts/kb_build_segments.py            # 全部资料
    python scripts/kb_build_segments.py --doc 322  # 指定资料
    python scripts/kb_build_segments.py --dry-run  # 只打印不写库

★ 幂等：`(document, revision, ordinal)` 唯一，重复跑只更新正文与区间。
★ 只处理有正文的资料（normalized_text 或 full_text）；两条都没有的跳过并报数。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, "D:/tiku/.devdeps")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

from apps.knowledge.models import KnowledgeDocument  # noqa: E402
from apps.knowledge.services import QUOTE_FOUND, verify_quote  # noqa: E402
from apps.knowledge.segments import (  # noqa: E402
    ensure_segments,
    excerpt_of,
    plan_segments,
    segment_source_text,
    segments_of,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    qs = KnowledgeDocument.objects.filter(deleted_at__isnull=True).order_by("id")
    if args.doc:
        qs = qs.filter(pk=args.doc)

    total_docs = total_segs = exact = 0
    skipped: list[str] = []
    for doc in qs:
        text, source = segment_source_text(doc)
        if not text.strip():
            skipped.append(f"doc{doc.pk} {doc.title[:24]}（无正文）")
            continue
        if args.dry_run:
            plan = plan_segments(doc)
            print(f"doc{doc.pk} {doc.title[:24]} 源={source} 段={len(plan)}")
            total_docs += 1
            total_segs += len(plan)
            continue
        stats = ensure_segments(doc, refresh=True)
        segs = segments_of(doc)
        # ★ 判据与运行期一致：卡出处的校验看「段首摘录能否在区间内命中」，
        #   不要求区间与正文逐字相等——合并块的区间会连标题行一起框进去，
        #   那是原文的真实范围，不是错位。
        ok = sum(
            1 for s in segs
            if verify_quote(excerpt_of(s.text), text[s.char_start:s.char_end])
            == "QUOTE_FOUND"
        )
        exact += ok
        total_docs += 1
        total_segs += stats["total"]
        bad = stats["total"] - ok
        flag = "" if bad == 0 else f"  ⚠ 区间与正文不逐字一致 {bad} 段"
        print(
            f"doc{doc.pk} {doc.title[:24]} 源={source} 段={stats['total']} "
            f"新增={stats['created']} 更新={stats['updated']} "
            f"清理={stats.get('removed', 0)} 摘录命中={ok}{flag}"
        )

    print(f"\n合计：资料 {total_docs} 份 / 段 {total_segs}；摘录命中 {exact}")
    if skipped:
        print("跳过：")
        for line in skipped:
            print("  ", line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
