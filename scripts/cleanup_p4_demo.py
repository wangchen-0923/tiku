# -*- coding: utf-8 -*-
"""P4 截图演示数据清理（默认 dry-run，--apply 才写库）。

演示口径：doc 8「机械基础·第三章 齿轮传动（演示）」由脚本改成可解析状态、
挂到节点 38，界面走完 parse → commit，产生 4 条 UPLOADED_DOC 知识卡与 4 条
BlockRef。本脚本按 `doc.analysis_batch_ref` 精确回收，并恢复：
  - doc：parse_status=EXTRACTED、commit_*_count=0、analysis_batch_ref=""
  - 资料↔知识点：恢复为原来的节点 1
  - 本次 6 次 parse_kb_document AI 调用日志与 4 条导入审计

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem <py3.12> scripts/cleanup_p4_demo.py [--apply]
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.ai.models import AICallLog  # noqa: E402
from apps.audit.models import AuditLog  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeEntry,
    KnowledgeEntryBlockRef,
)

DOC_ID = 8
RESTORE_NODE_ID = 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只看）")
    args = ap.parse_args()

    doc = KnowledgeDocument.objects.filter(pk=DOC_ID).first()
    if doc is None:
        print(f"doc {DOC_ID} 不存在，无需清理")
        return 0

    batch = doc.analysis_batch_ref or ""
    entries = list(
        KnowledgeEntry._base_manager.filter(origin_batch_ref=batch)
        .values_list("id", flat=True)
    ) if batch else []
    refs = (
        KnowledgeEntryBlockRef.objects.filter(entry_id__in=entries).count()
        if entries else 0
    )
    audits = (
        AuditLog.objects.filter(
            action="knowledge_entry.import", reason__contains=batch,
        ).count() if batch else 0
    )
    ai_logs = list(
        AICallLog.objects.filter(
            task="parse_kb_document", created_at__date=date.today(),
        ).values_list("id", flat=True)
    )

    print(f"DB   {os.environ.get('ZF_DB_PORT')} / doc {DOC_ID}")
    print(f"batch {batch!r}")
    print(f"entries {entries}（{len(entries)} 条）")
    print(f"BlockRef {refs} / 导入审计 {audits} / 今日 parse AI 日志 {len(ai_logs)}")
    print(f"doc 现状 status={doc.parse_status} commit={doc.commit_batch_count}/{doc.commit_entry_count}")
    print(f"资料↔知识点 现状 {list(doc.document_nodes.values_list('node_id', flat=True))}")

    if not args.apply:
        print("\n[dry-run] 未写库；确认后加 --apply")
        return 0

    if entries:
        KnowledgeEntry._base_manager.filter(id__in=entries).delete()
    if batch:
        AuditLog.objects.filter(
            action="knowledge_entry.import", reason__contains=batch,
        ).delete()
    if ai_logs:
        AICallLog.objects.filter(id__in=ai_logs).delete()

    KnowledgeDocument.objects.filter(pk=DOC_ID).update(
        parse_status="EXTRACTED",
        analysis_batch_ref="",
        commit_batch_count=0,
        commit_entry_count=0,
    )
    KnowledgeDocumentNode.objects.filter(document_id=DOC_ID).delete()
    KnowledgeDocumentNode.objects.update_or_create(
        document_id=DOC_ID, node_id=RESTORE_NODE_ID,
        defaults={"org_id": doc.org_id, "source": "TEACHER"},
    )

    left_entries = KnowledgeEntry.objects.filter(origin_batch_ref=batch).count() if batch else 0
    left_refs = KnowledgeEntryBlockRef.objects.filter(entry_id__in=entries).count() if entries else 0
    doc.refresh_from_db()
    print("\n[applied]")
    print(f"剩余 batch 条目 {left_entries} / 剩余 BlockRef {left_refs}")
    print(f"doc 恢复 status={doc.parse_status} commit={doc.commit_batch_count}/{doc.commit_entry_count} batch={doc.analysis_batch_ref!r}")
    print(f"资料↔知识点 恢复 {list(doc.document_nodes.values_list('node_id', flat=True))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
