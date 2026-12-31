"""验收：P4 资料 → AI 拆解 → 确认入库 → 原文块依据（真库回滚）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem <py3.12> scripts/verify_p4_document_flow.py

覆盖（全部在一个会回滚的事务里，零污染活库）：
  P4-1  上传资料 → 抽取切块（EXTRACTED、原文块、sha256）
  P4-2  parse 前置校验：空全文 400；PARSING 并发 409
  P4-3  parse 成功 → PARSED、batch_ref 落库、候选 seq 1..N、不写知识卡
  P4-4  commit → BlockRef 绑定、commit_entry_count/batch_count、UPLOADED_DOC
  P4-5  collect 能按知识点取到刚绑的原文块（证据链不再是 0）
  P4-6  重复 commit 幂等：条目数/绑定数不增
  P4-7  越权：他人 parse/commit 403
  P4-8  全部块失败 → PARSE_FAILED（不是 200 假成功）

★★ 用 transaction.atomic() + set_rollback(True)：跑完库里一条不留。
   断言全部基于本脚本自建的实体，不依赖活库计数（活库数据不能进断言）。
"""

from __future__ import annotations

import os
import time
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeEntry,
    KnowledgeEntryBlockRef,
    KnowledgeNode,
    KnowledgeSourceBlock,
)
from apps.knowledge.services import EvidenceService  # noqa: E402

PASS = 0
FAIL = 0
ORG_ID = 1
TAG = "P4DOC"


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def data_of(resp):
    body = resp.json() if hasattr(resp, "json") else {}
    return (body.get("data") or {}) if isinstance(body, dict) else {}


def _candidate(*, seq: int, block, node_id: int, content: str) -> dict:
    return {
        "index": seq - 1,
        "candidate_seq": seq,
        "section_no": block.seq,
        "heading_path": block.heading_path,
        "title": content[:20],
        "content": content,
        "entry_type": "CONCEPT",
        "source_ref": f"{TAG}#{seq}",
        "suggested_node_ids": [node_id],
        "confidence": 0.9,
        "warnings": [],
    }


def _mock_parse(candidates: list[dict], *, errors: list[dict] | None = None):
    def _inner(**kwargs):
        return {
            "task": "knowledge_entry_extract",
            "batch_ref": kwargs.get("batch_ref") or "",
            "filename": kwargs.get("filename") or "",
            "prompt_template_key": "knowledge.entry.extract",
            "prompt_source": "BUILTIN",
            "text_chars": len(kwargs.get("text") or ""),
            "blocks_total": 2,
            "blocks_called": 2,
            "blocks": [],
            "node_hints": {
                "used": [], "dropped": [], "requested": 1, "over_cap": False,
            },
            "candidates": candidates,
            "dropped": [],
            "errors": errors or [],
            "ai": {
                "calls": [], "status_counts": {"OK": 2},
                "cost_yuan_total": 0.0, "all_ok": not errors,
            },
            "warnings": [],
            "persisted": False,
        }

    return _inner


def main() -> int:
    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"), params.get("dbname"))
    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("  [FAIL] 必须在 PostgreSQL 上跑")
        return 2

    teacher = User._base_manager.filter(username=f"{TAG.lower()}_t").first()
    if teacher is None:
        teacher = User.objects.create_user(
            username=f"{TAG.lower()}_t", password="Tmp@12345678",
            real_name="P4 文档流验收教师", role=Role.TEACHER, org_id=ORG_ID,
        )
    other = User._base_manager.filter(username=f"{TAG.lower()}_other").first()
    if other is None:
        other = User.objects.create_user(
            username=f"{TAG.lower()}_other", password="Tmp@12345678",
            real_name="P4 另一教师", role=Role.TEACHER, org_id=ORG_ID,
        )

    tc = APIClient()
    tc.force_authenticate(user=teacher)
    oc = APIClient()
    oc.force_authenticate(user=other)

    node = (
        KnowledgeNode.objects.for_org(ORG_ID)
        .filter(deleted_at__isnull=True)
        .order_by("id")
        .first()
    )
    if node is None:
        print("  [FAIL] 机构下没有可用知识点，无法验收")
        return 2

    with transaction.atomic():
        print("\n【P4-1 · 上传资料 → 抽取切块】")
        text = (
            "# 第一章 金属材料\n"
            "金属材料的性能分为使用性能和工艺性能两大类。\n"
            "\n"
            "## 1.1 强度\n"
            "强度是指材料抵抗永久变形和断裂的能力，常用指标有屈服强度和抗拉强度。\n"
        )
        upload = SimpleUploadedFile(
            f"{TAG}_demo.txt", text.encode("utf-8"), content_type="text/plain",
        )
        r = tc.post("/api/v1/knowledge/documents/", {
            "file": upload, "title": f"{TAG}演示资料", "visibility": "ORG",
            # ★ 2026-12-01 上传必填课程（知识库按课程隔离）
            "course_id": node.course_id,
        }, format="multipart")
        d = data_of(r)
        doc_id = d.get("id")
        check("P4-1 上传 201", r.status_code == 201, f"status={r.status_code}")
        check("P4-1 资料 id", bool(doc_id), f"id={doc_id}")
        # ★★ 2026-12-06：本脚本用 `transaction.atomic()` + `set_rollback(True)`
        #   保证「跑完库里一条不留」，而上传已改为「后台线程做 AI 整理 → 再切块」。
        #   后台线程是**另一个连接**，看不到未提交的资料，必然报「资料不存在」，
        #   资料就永远停在 PENDING（等多久都没用，不是慢，是看不见）。
        #   → 在本脚本里用同一个 service **同步完成切块**（与 `verify_p1_http.py`
        #     同一处置）。本脚本验的是「文档流程」，异步调度由
        #     `verify_p4_async_parse.py` 单独验，两边不重叠。
        from apps.knowledge.library_service import KnowledgeLibraryService
        KnowledgeLibraryService.extract_and_chunk(
            org_id=teacher.org_id, document_id=doc_id,
            full_text=text, raw_full_text=text, normalized=True,
        )
        blocks = list(
            KnowledgeSourceBlock.objects.filter(document_id=doc_id)
            .order_by("seq")
        )
        check("P4-1 原文块 >=2", len(blocks) >= 2, f"blocks={len(blocks)}")
        # ★ 上传响应里的 parse_status 是接口那一刻的快照（PENDING）；
        #   切块在之后才发生 → 断言必须读库，不能读旧响应。
        _st = (KnowledgeDocument.objects.filter(pk=doc_id)
               .values_list("parse_status", flat=True).first())
        check("P4-1 状态 EXTRACTED", _st == "EXTRACTED", _st)
        tc.put(f"/api/v1/knowledge/documents/{doc_id}/nodes/",
               {"node_ids": [node.pk]}, format="json")
        doc = KnowledgeDocument.objects.get(pk=doc_id)
        check("P4-1 资料已挂知识点",
              doc.document_nodes.filter(node_id=node.pk).exists())

        print("\n【P4-2 · parse 前置校验】")
        KnowledgeDocument.objects.filter(pk=doc_id).update(full_text="")
        r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/parse/", {},
                    format="json")
        check("P4-2 空全文 400", r.status_code == 400, f"status={r.status_code}")
        KnowledgeDocument.objects.filter(pk=doc_id).update(
            full_text=text, parse_status="PARSING", updated_at=timezone.now(),
        )
        r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/parse/", {},
                    format="json")
        check("P4-2 并发解析 409", r.status_code == 409, f"status={r.status_code}")
        KnowledgeDocument.objects.filter(pk=doc_id).update(
            parse_status="EXTRACTED", updated_at=timezone.now(),
        )

        print("\n【P4-3 · parse 成功 → 候选，不落卡】")
        cands = [
            _candidate(seq=1, block=blocks[0], node_id=node.pk,
                       content="金属材料性能分使用性能与工艺性能。"),
            _candidate(seq=2, block=blocks[1], node_id=node.pk,
                       content="强度是材料抵抗永久变形和断裂的能力。"),
        ]
        before_entries = KnowledgeEntry._base_manager.count()
        captured = {}

        def _capture(**kwargs):
            captured["batch_ref"] = kwargs.get("batch_ref")
            return _mock_parse(cands)(**kwargs)

        with patch("apps.knowledge.import_service.parse_document",
                   side_effect=_capture):
            r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/parse/", {},
                        format="json")
        d = data_of(r)
        check("P4-3 parse 200", r.status_code == 200, f"status={r.status_code}")
        check("P4-3 状态 PARSED", d.get("parse_status") == "PARSED",
              d.get("parse_status", ""))
        check("P4-3 候选 2 条", len(d.get("candidates") or []) == 2,
              f"n={len(d.get('candidates') or [])}")
        seqs = [c.get("candidate_seq") for c in d.get("candidates") or []]
        check("P4-3 candidate_seq 1..N", seqs == [1, 2], str(seqs))
        check("P4-3 候选带 section_no/heading_path",
              all(c.get("section_no") and c.get("heading_path")
                  for c in d.get("candidates") or []))
        check("P4-3 blocks_total 等于已落库块数（parse 用块不重切）",
              d.get("blocks_total") == len(blocks),
              f"total={d.get('blocks_total')} blocks={len(blocks)}")
        check("P4-3 parse 不写知识卡",
              KnowledgeEntry._base_manager.count() == before_entries,
              f"before={before_entries} after={KnowledgeEntry._base_manager.count()}")
        doc.refresh_from_db()
        check("P4-3 batch_ref 落库", doc.analysis_batch_ref == d.get("batch_ref"),
              f"doc={doc.analysis_batch_ref!r} resp={d.get('batch_ref')!r}")
        check("P4-3 返回 batch_ref 与调用一致",
              d.get("batch_ref") == captured.get("batch_ref"))

        print("\n【P4-4 · commit → 入库 + 绑块 + 计数】")
        r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/commit/", {
            "candidates": d.get("candidates") or [],
            "batch_ref": d.get("batch_ref") or "",
        }, format="json")
        c = data_of(r)
        check("P4-4 commit 200", r.status_code == 200, f"status={r.status_code}")
        check("P4-4 created=2", c.get("created") == 2, f"created={c.get('created')}")
        check("P4-4 failed=0", c.get("failed") == 0, f"failed={c.get('failed')}")
        created_ids = c.get("created_entry_ids") or []
        check("P4-4 返回精确 entry_ids", len(created_ids) == 2, str(created_ids))
        refs = KnowledgeEntryBlockRef.objects.filter(entry_id__in=created_ids)
        check("P4-4 BlockRef=2（每条绑 1 块）", refs.count() == 2,
              f"refs={refs.count()}")
        bound_block_ids = set(refs.values_list("block_id", flat=True))
        check("P4-4 绑定到本文档块",
              bound_block_ids.issubset({b.pk for b in blocks}),
              str(bound_block_ids))
        check("P4-4 条目来源 UPLOADED_DOC",
              set(KnowledgeEntry.objects.filter(pk__in=created_ids)
                  .values_list("source_type", flat=True)) == {"UPLOADED_DOC"})
        check("P4-4 幂等三元组落库",
              set(KnowledgeEntry.objects.filter(pk__in=created_ids)
                  .values_list("origin_candidate_seq", flat=True)) == {1, 2})
        doc.refresh_from_db()
        check("P4-4 commit_entry_count=2", doc.commit_entry_count == 2,
              f"count={doc.commit_entry_count}")
        check("P4-4 commit_batch_count=1", doc.commit_batch_count == 1,
              f"count={doc.commit_batch_count}")
        check("P4-4 状态 PARSED", doc.parse_status == "PARSED", doc.parse_status)

        print("\n【P4-5 · collect 取到刚绑的原文块】")
        ctx = type("Ctx", (), {
            "user": teacher, "can_read": True, "org_id": ORG_ID,
        })()
        items = EvidenceService.collect(ctx, [node.pk])
        got = {x["block_id"] for x in items}
        check("P4-5 collect 命中绑定块",
              bool(bound_block_ids & got),
              f"bound={bound_block_ids} got={got}")

        print("\n【P4-6 · 重复 commit 幂等】")
        before_entries = KnowledgeEntry._base_manager.count()
        before_refs = KnowledgeEntryBlockRef.objects.count()
        r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/commit/", {
            "candidates": d.get("candidates") or [],
            "batch_ref": d.get("batch_ref") or "",
        }, format="json")
        c2 = data_of(r)
        check("P4-6 重复 commit 200", r.status_code == 200, f"status={r.status_code}")
        check("P4-6 条目数不增",
              KnowledgeEntry._base_manager.count() == before_entries,
              f"before={before_entries} after={KnowledgeEntry._base_manager.count()}")
        check("P4-6 绑定数不增",
              KnowledgeEntryBlockRef.objects.count() == before_refs,
              f"before={before_refs} after={KnowledgeEntryBlockRef.objects.count()}")
        check("P4-6 created 仍为 2（upsert）", c2.get("created") == 2,
              f"created={c2.get('created')}")

        print("\n【P4-7 · 越权】")
        r = oc.post(f"/api/v1/knowledge/documents/{doc_id}/parse/", {},
                    format="json")
        check("P4-7 他人 parse 403", r.status_code == 403, f"status={r.status_code}")
        r = oc.post(f"/api/v1/knowledge/documents/{doc_id}/commit/", {
            "candidates": cands, "batch_ref": "x",
        }, format="json")
        check("P4-7 他人 commit 403", r.status_code == 403,
              f"status={r.status_code}")

        print("\n【P4-8 · 全部块失败 → PARSE_FAILED】")
        KnowledgeDocument.objects.filter(pk=doc_id).update(
            parse_status="EXTRACTED", updated_at=timezone.now(),
        )
        errs = [{"section_no": 1, "code": "TIMEOUT", "detail": "mock", "call_log_id": 0}]
        with patch("apps.knowledge.import_service.parse_document",
                   return_value=_mock_parse([], errors=errs)(
                       text=text, filename="", node_hints=[node.pk],
                       operator_id=teacher.pk, batch_ref="fail-batch")):
            r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/parse/", {},
                        format="json")
        d2 = data_of(r)
        check("P4-8 全失败 200（业务分支）", r.status_code == 200,
              f"status={r.status_code}")
        check("P4-8 状态 PARSE_FAILED", d2.get("parse_status") == "PARSE_FAILED",
              d2.get("parse_status", ""))

        print("\n【P4-9 · >40 块自动分批（44/45 块的资料不再被整份拒绝）】")
        many = "\n".join(
            f"# 第{i}节 标题\n第{i}节正文，用于验证自动分批。" for i in range(1, 46)
        )
        upload2 = SimpleUploadedFile(
            f"{TAG}_many.txt", many.encode("utf-8"), content_type="text/plain",
        )
        r = tc.post("/api/v1/knowledge/documents/", {
            "file": upload2, "title": f"{TAG}多块资料", "visibility": "ORG",
            "course_id": node.course_id,
        }, format="multipart")
        d2 = data_of(r)
        doc2_id = d2.get("id")
        # 同上：本脚本在事务里跑，后台线程看不见未提交资料 → 同步切块
        KnowledgeLibraryService.extract_and_chunk(
            org_id=teacher.org_id, document_id=doc2_id,
            full_text=many, raw_full_text=many, normalized=True,
        )
        blocks2 = list(
            KnowledgeSourceBlock.objects.filter(document_id=doc2_id).order_by("seq")
        )
        check("P4-9 上传得到 45 块", len(blocks2) == 45, f"blocks={len(blocks2)}")
        tc.put(f"/api/v1/knowledge/documents/{doc2_id}/nodes/",
               {"node_ids": [node.pk]}, format="json")

        batch_sizes: list[int] = []

        def _batch_mock(**kwargs):
            secs = kwargs["sections"]
            batch_sizes.append(len(secs))
            cands = []
            for i, sec in enumerate(secs):
                cands.append({
                    "index": i,
                    "candidate_seq": i + 1,
                    "section_no": sec.index,
                    "heading_path": sec.heading_path,
                    "title": f"候选{sec.index}",
                    "content": f"第{sec.index}节知识点",
                    "entry_type": "CONCEPT",
                    "source_ref": f"{TAG}#{sec.index}",
                    "suggested_node_ids": [node.pk],
                    "confidence": 0.9,
                    "warnings": [],
                })
            return {
                "task": "knowledge_entry_extract",
                "batch_ref": kwargs.get("batch_ref") or "",
                "filename": kwargs.get("filename") or "",
                "prompt_template_key": "knowledge.entry.extract",
                "prompt_source": "BUILTIN",
                "text_chars": len(kwargs.get("text") or ""),
                "blocks_total": len(secs),
                "blocks_called": len(secs),
                "blocks": [s.as_dict() for s in secs],
                "node_hints": {
                    "used": [], "dropped": [], "requested": 1, "over_cap": False,
                },
                "candidates": cands,
                "dropped": [],
                "errors": [],
                "ai": {
                    "calls": [], "status_counts": {"SUCCESS": len(secs)},
                    "cost_yuan_total": 0.0, "all_ok": True,
                },
                "warnings": [],
                "persisted": False,
            }

        before_entries = KnowledgeEntry._base_manager.count()
        with patch("apps.knowledge.import_service.parse_document",
                   side_effect=_batch_mock):
            r = tc.post(f"/api/v1/knowledge/documents/{doc2_id}/parse/", {},
                        format="json")
        d3 = data_of(r)
        seqs3 = [c.get("candidate_seq") for c in d3.get("candidates") or []]
        check("P4-9 自动分 2 批（40+5）", batch_sizes == [40, 5], str(batch_sizes))
        check("P4-9 候选合并 45 条", len(d3.get("candidates") or []) == 45,
              f"n={len(d3.get('candidates') or [])}")
        check("P4-9 候选序号全局唯一 1..45",
              seqs3 == list(range(1, 46)), f"seqs={seqs3[:5]}...{seqs3[-3:]}")
        check("P4-9 blocks_total=45", d3.get("blocks_total") == 45,
              f"total={d3.get('blocks_total')}")
        check("P4-9 batch_count=2", d3.get("batch_count") == 2,
              f"batches={d3.get('batch_count')}")
        check("P4-9 状态 PARSED", d3.get("parse_status") == "PARSED",
              d3.get("parse_status", ""))
        check("P4-9 分批 parse 也不写知识卡",
              KnowledgeEntry._base_manager.count() == before_entries,
              f"before={before_entries} after={KnowledgeEntry._base_manager.count()}")

        print("\n[rollback] P4 造数已回滚，活库未污染")
        transaction.set_rollback(True)

    print("\n" + "=" * 60)
    print(f"P4: PASS {PASS} / FAIL {FAIL}")
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
