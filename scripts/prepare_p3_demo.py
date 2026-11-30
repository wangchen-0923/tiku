"""P3 真机截图演示数据（幂等、可复跑、记 id）。

造一条「资料块 → 知识卡 → 题目 → 逐条证据」的可连续演示链，
供题目依据区 / 知识库块操作截图使用。只复用既有 ORG 资料与题库，
演示实体按固定标题/题干定位，**重复跑不会新增重复行**。

输出：`artifacts/p3_demo.json`（question_id / entry_id / block_id / document_id）。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "D:/tiku/.devdeps")
sys.path.insert(0, "D:/tiku/server")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

ENTRY_TITLE = "P3演示-齿轮传动依据卡"
QUESTION_STEM = "P3演示题：齿轮传动的特点是什么？"


def main() -> None:
    import django

    django.setup()
    from django.db import connection, transaction

    from apps.knowledge.entry_versions import EntryVersionService
    from apps.knowledge.models import (
        KnowledgeDocument,
        KnowledgeEntry,
        KnowledgeEntryBlockRef,
        KnowledgeSourceBlock,
    )
    from apps.knowledge.services import KnowledgeEntryService
    from apps.questionbank.models import Question, QuestionBank

    p = connection.get_connection_params()
    print("DB", p.get("host"), p.get("port"), p.get("dbname"))

    doc = (
        KnowledgeDocument.objects.filter(
            visibility="ORG", deleted_at__isnull=True,
        ).order_by("id").first()
    )
    if doc is None:
        raise SystemExit("没有 ORG 资料，无法造 P3 演示数据")
    block = (
        KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True,
        ).order_by("seq").first()
    )
    if block is None:
        raise SystemExit("资料没有当前 revision 原文块")
    link = doc.document_nodes.first()
    if link is None:
        # ★ 演示用资料未挂节点：按默认拍板挂一个本机构知识点（幂等，
        #   只是资料↔知识点导航索引，不产生出题依据——见 P3 界面文案）。
        from apps.knowledge.models import KnowledgeNode

        node_obj = KnowledgeNode.objects.for_org(doc.org_id).filter(
            task__isnull=False,
        ).order_by("id").first()
        if node_obj is None:
            raise SystemExit("机构下没有可用知识点，无法演示挂节点")
        from apps.knowledge.library_service import KnowledgeLibraryService

        KnowledgeLibraryService.set_nodes(
            org_id=doc.org_id, document_id=doc.pk, node_ids=[node_obj.pk],
        )
        node_id = node_obj.pk
        print("LINKED doc", doc.pk, "to node", node_id)
    else:
        node_id = link.node_id
    bank = QuestionBank.objects.for_org(doc.org_id).first()
    if bank is None:
        raise SystemExit("没有题库")

    with transaction.atomic():
        entry = KnowledgeEntry.objects.filter(
            org_id=doc.org_id, title=ENTRY_TITLE, deleted_at__isnull=True,
        ).first()
        if entry is None:
            entry = KnowledgeEntryService.create_entry(
                org_id=doc.org_id, content=(
                    "齿轮传动依靠轮齿啮合传递运动和动力，传动比稳定、效率高，"
                    "适用于两轴距离较近的场合。"),
                node_ids=[node_id], title=ENTRY_TITLE,
                created_by_id=1, block_ids=[block.pk],
            )
            print("CREATED entry", entry.pk)
        else:
            KnowledgeEntryService.set_entry_blocks(
                org_id=doc.org_id, entry=entry, block_ids=[block.pk],
            )
            print("REUSE entry", entry.pk)

        version = KnowledgeEntryService.snapshot_version(
            entry, change_note="P3 演示快照", operator_id=1,
        )
        question = Question.objects.filter(
            org_id=doc.org_id, stem_text=QUESTION_STEM,
            deleted_at__isnull=True,
        ).first()
        if question is None:
            question = Question.objects.create(
                org_id=doc.org_id, bank=bank, stem_text=QUESTION_STEM,
                type="SINGLE_CHOICE", status="DRAFT",
                source_type="AI_GENERATED", created_by_id=1,
            )
            print("CREATED question", question.pk)
        else:
            print("REUSE question", question.pk)

        quote = block.text[:16]
        ref = EntryVersionService.add_reference(
            org_id=doc.org_id, question_id=question.pk,
            entry_version_id=version.pk,
            evidences=[{
                "block_id": block.pk,
                "evidence_quote": quote,
                "verify_state": "QUOTE_FOUND",
                "verify_method": "p3_demo_quote_in_source_block",
            }],
        )
        print("EVIDENCE ref", ref["id"], "block", block.pk)

    out = Path("D:/tiku/artifacts")
    out.mkdir(parents=True, exist_ok=True)
    payload = {
        "document_id": doc.pk,
        "block_id": block.pk,
        "entry_id": entry.pk,
        "question_id": question.pk,
        "entry_version": version.version_no,
    }
    (out / "p3_demo.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("WROTE", out / "p3_demo.json", json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
