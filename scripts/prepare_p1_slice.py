"""准备 P-1 垂直切片的演示数据（幂等，可重复跑）。

切片口径（v6.1a 冻结基线）：1 机构 / 1 知识点 / 1 份 docx / 2 个原文块 / 1 道题。
所有实体用固定标识定位，重复跑不产生重复行；输出 id 写到 tmp/p1_slice_ids.json
供 p1_commit 各子命令与验证脚本读取。

★ 只造数据与 fixture，不改业务代码；验证完可用 --clean 清理（按记录的 id 删）。
★ 连库口径：显式 ZF_DB_PORT=15433，先打印 host:port/dbname。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, "D:/tiku/.devdeps")
sys.path.insert(0, "D:/tiku/server")

ROOT = Path("D:/tiku")
TMP = ROOT / "tmp"
IDS_FILE = TMP / "p1_slice_ids.json"

ORG_ID = 1
NODE_ID = 1
QUESTION_ID = 22018
ENTRY_VERSION_ID = 1
DOC_TITLE = "P1切片-金属材料性能（可重复跑）"
OSS_KEY = "zf/1/knowledge_attach/p1_slice_demo.docx"
BATCH_REF = "p1-slice-batch"

BLOCK_1_TEXT = "金属材料的性能分为使用性能和工艺性能两大类，使用性能包括物理性能、化学性能和力学性能。"
BLOCK_2_TEXT = "强度是指金属材料在外力作用下抵抗永久变形和断裂的能力，常用指标有屈服强度和抗拉强度。"


def sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def main(clean: bool = False) -> None:
    import django

    django.setup()
    from django.db import connection

    from apps.common.constants import AssetKind
    from apps.knowledge.models import (
        KnowledgeDocument,
        KnowledgeDocumentNode,
        KnowledgeNode,
        KnowledgeSourceBlock,
    )
    from apps.media.models import Asset

    params = connection.get_connection_params()
    print(
        "DB",
        params.get("host"),
        params.get("port"),
        params.get("dbname") or connection.settings_dict.get("NAME"),
    )

    if clean and IDS_FILE.exists():
        ids = json.loads(IDS_FILE.read_text(encoding="utf-8"))
        KnowledgeSourceBlock.objects.filter(id__in=ids.get("block_ids", [])).delete()
        KnowledgeDocumentNode.objects.filter(id__in=ids.get("doc_node_ids", [])).delete()
        KnowledgeDocument.objects.filter(id=ids.get("document_id")).delete()
        Asset.objects.filter(id=ids.get("asset_id")).delete()
        IDS_FILE.unlink()
        print("[clean] 切片数据已清理")
        return

    TMP.mkdir(exist_ok=True)
    node = KnowledgeNode.objects.get(pk=NODE_ID)

    asset, _ = Asset.objects.get_or_create(
        oss_key=OSS_KEY,
        defaults={
            "org_id": ORG_ID,
            "kind": AssetKind.KNOWLEDGE_ATTACH.value,
            "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "byte_size": 4096,
            "sha256": sha(DOC_TITLE + BLOCK_1_TEXT + BLOCK_2_TEXT),
        },
    )
    doc, _ = KnowledgeDocument.objects.get_or_create(
        title=DOC_TITLE,
        org_id=ORG_ID,
        defaults={
            "asset": asset,
            "source_filename": "p1_slice_demo.docx",
            "page_count": 2,
            "char_count": len(BLOCK_1_TEXT) + len(BLOCK_2_TEXT),
            "full_text": BLOCK_1_TEXT + "\n" + BLOCK_2_TEXT,
            "full_text_sha256": sha(BLOCK_1_TEXT + BLOCK_2_TEXT),
            "parse_status": "PARSED",
            "visibility": "ORG",
        },
    )
    KnowledgeDocumentNode.objects.get_or_create(
        document=doc, node=node, defaults={"org_id": ORG_ID, "source": "TEACHER"},
    )

    blocks = []
    for seq, (text, page) in enumerate(
        [(BLOCK_1_TEXT, 1), (BLOCK_2_TEXT, 2)], start=1
    ):
        block, _ = KnowledgeSourceBlock.objects.get_or_create(
            document=doc, seq=seq, revision=doc.current_revision,
            defaults={
                "org_id": ORG_ID,
                "text": text,
                "char_count": len(text),
                "sha256": sha(text),
                "stable_key": f"{doc.id}:{page}:{sha(text)}:0",
                "page_no": page,
                "heading_path": f"第{page}节",
                "start_offset": (BLOCK_1_TEXT + "\n").__len__() if seq == 2 else 0,
                "end_offset": len(text) if seq == 1 else len(BLOCK_1_TEXT) + 1 + len(text),
                "lifecycle": "ACTIVE",
            },
        )
        blocks.append(block)

    candidates = [
        {
            "candidate_seq": 1,
            "title": "金属材料性能分类",
            "content": BLOCK_1_TEXT,
            "entry_type": "CONCEPT",
            "suggested_node_ids": [NODE_ID],
            "source_ref": f"{DOC_TITLE} 第1节",
        },
        {
            "candidate_seq": 2,
            "title": "强度的定义",
            "content": BLOCK_2_TEXT,
            "entry_type": "CONCEPT",
            "suggested_node_ids": [NODE_ID],
            "source_ref": f"{DOC_TITLE} 第2节",
        },
    ]
    fixture = {
        "question_id": QUESTION_ID,
        "entry_version_id": ENTRY_VERSION_ID,
        "block_quotes": [
            {"block_id": blocks[0].id, "evidence_quote": "使用性能包括物理性能"},
            {"block_id": blocks[1].id, "evidence_quote": "屈服强度和抗拉强度"},
        ],
    }
    (TMP / "p1_candidates.json").write_text(
        json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (TMP / "p1_mock_question.json").write_text(
        json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    ids = {
        "org_id": ORG_ID,
        "node_id": NODE_ID,
        "question_id": QUESTION_ID,
        "entry_version_id": ENTRY_VERSION_ID,
        "asset_id": asset.id,
        "document_id": doc.id,
        "block_ids": [b.id for b in blocks],
        "batch_ref": BATCH_REF,
    }
    IDS_FILE.write_text(json.dumps(ids, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[prepare] 切片数据就绪:", json.dumps(ids, ensure_ascii=False))


if __name__ == "__main__":
    main(clean="--clean" in sys.argv)
