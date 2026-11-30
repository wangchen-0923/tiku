"""清理指向软删块的孤儿 KnowledgeEntryBlockRef（第3轮检查修复）。

★★ 背景：reextract/软删资料会软删旧 revision 块，`KnowledgeEntryBlockRef`
   不随块软删而删除。这些孤儿绑定会污染 `recompute_entry_visibility()`
   （跨 FK join 不应用软删 manager，把已软删块的 PERSONAL 算进来），
   让本应 ORG 的知识卡卡在 PERSONAL，进而 `collect()` 的 ORG 过滤把
   整张卡的证据全部丢弃 —— "块删了、卡反而取不到任何证据"。

★★ 安全约束（用户铁律）：
   - 默认 dry-run；只有显式 `--apply` 才写库；
   - 只删「block.deleted_at 非空 AND entry 无任何题目引用」的绑定；
     仍被题目引用的历史证据按审计要求保留（trace 能读软删块）；
   - 逐个打印 id + 归属，事务内删除，幂等可重复跑；
   - 连库先打印 host:port/dbname，ZF_DB_PORT 显式 15433。

用法：
    python scripts/cleanup_orphan_blockrefs.py            # 预览
    python scripts/cleanup_orphan_blockrefs.py --apply    # 执行
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    KnowledgeEntryBlockRef,
    KnowledgeSourceBlock,
    QuestionEntryRef,
)


def main() -> None:
    apply = "--apply" in sys.argv
    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"), params.get("dbname"))

    # 仍被题目引用的条目：其孤儿绑定要保留（历史证据链可追溯）。
    cited_entry_ids = set(
        QuestionEntryRef.objects.values_list("entry_id", flat=True).distinct()
    )
    orphan_blocks = set(
        KnowledgeSourceBlock._base_manager.filter(
            deleted_at__isnull=False,
        ).values_list("id", flat=True)
    )
    orphans = list(
        KnowledgeEntryBlockRef.objects.filter(
            block_id__in=orphan_blocks,
        ).exclude(entry_id__in=cited_entry_ids).order_by("id")
    )
    print(f"待清理孤儿绑定 {len(orphans)} 条（被题目引用的条目已排除）")
    for ref in orphans:
        blk = KnowledgeSourceBlock._base_manager.filter(pk=ref.block_id).first()
        print(
            f"  ref={ref.pk} entry={ref.entry_id} block={ref.block_id} "
            f"doc={blk.document_id if blk else '?'} rev={blk.revision if blk else '?'} "
            f"deleted_at={blk.deleted_at if blk else '?'}"
        )
    if not apply:
        print("DRY-RUN：未写库；要执行请加 --apply")
        return

    ids = [r.pk for r in orphans]
    with transaction.atomic():
        deleted, _ = KnowledgeEntryBlockRef.objects.filter(pk__in=ids).delete()
    print(f"APPLIED：删除 {deleted} 条孤儿绑定（幂等，可重复跑）")


if __name__ == "__main__":
    main()
