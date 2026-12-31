"""验收：P4.5 资料 AI 拆解**异步化**（真库 · 自建自清）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem <py3.12> scripts/verify_p4_async_parse.py

覆盖：
  A1  上传资料 → 抽取切块（3 块）
  A2  POST /parse-async/ 立即返回 run_id（不等 AI）
  A3  GET /parse-job/ 轮询到终态 SUCCESS，进度 100%
  A4  终态才返回 candidates 整包；候选 seq 1..N
  A5  资料状态 PARSED、analysis_batch_ref 与任务摘要一致
  A6  parse 阶段**不写知识卡**（按 batch_ref 计数为 0）
  A7  缓存过期 → `expired: true`（明确状态，不是空结果）
  A8  无知识点 → parse-async 400（受理阶段就拒绝，不留失败任务）
  A9  正在解析 → 再发起 409（不重复花钱）
  A10 越权：他人读进度 403
  A11 没有任务的资料 → run_id=None（不是报错）

★★ 为什么本脚本**不像 P4 那样整体回滚**：
   后台线程用的是另一条数据库连接，看不见外层事务里未提交的行。
   所以这里改成「自建 + 记 id + atexit 精确清理」，
   断言全部基于本脚本建的实体，不读活库计数（活库数据不能进断言）。
"""

from __future__ import annotations

import atexit
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.core.cache import cache  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import connection  # noqa: E402
from django.utils import timezone  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.common.models import TaskKind, TaskRun  # noqa: E402
from apps.knowledge import parse_job  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeEntry,
    KnowledgeNode,
    KnowledgeSourceBlock,
)

PASS = 0
FAIL = 0
ORG_ID = 1
TAG = "P4A"
TERMINAL = {"SUCCESS", "PARTIAL", "FAILED", "CANCELLED"}


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def data_of(resp):
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001 —— 非 JSON 响应（404/500 的 HTML）不炸脚本
        return {}
    return (body.get("data") or {}) if isinstance(body, dict) else {}


def _mock_parse():
    """假的 `parse_document`：按传入的 `sections` 逐块给一条候选。

    ★ 只替换**这一个函数**，状态机 / 分批 / 候选序号 / 缓存全部走生产代码，
      断的是「调度与进度对不对」，不是「mock 写得对不对」。
    """

    def _inner(**kwargs):
        sections = kwargs.get("sections") or []
        cb = kwargs.get("progress_cb")
        cands = []
        for i, sec in enumerate(sections, 1):
            cands.append({
                "index": i - 1,
                "candidate_seq": i,
                "section_no": sec.index,
                "heading_path": sec.heading_path,
                "title": f"知识点{i}",
                "content": f"第 {sec.index} 块的正文要点（{TAG}）。",
                "entry_type": "CONCEPT",
                "source_ref": f"{TAG}#S{sec.index}",
                "suggested_node_ids": [],
                "confidence": 0.9,
                "warnings": [],
            })
            if cb is not None:
                cb(1, len(sections))
        return {
            "task": "knowledge_entry_extract",
            "batch_ref": kwargs.get("batch_ref") or "",
            "filename": kwargs.get("filename") or "",
            "prompt_template_key": "knowledge.entry.extract",
            "prompt_source": "BUILTIN",
            "text_chars": len(kwargs.get("text") or ""),
            "blocks_total": len(sections),
            "blocks_called": len(sections),
            "blocks": [],
            "node_hints": {
                "used": [], "dropped": [], "requested": 1, "over_cap": False,
            },
            "candidates": cands,
            "dropped": [],
            "errors": [],
            "ai": {
                "calls": [], "status_counts": {"OK": len(sections)},
                "cost_yuan_total": 0.0, "all_ok": bool(sections),
            },
            "warnings": [],
            "persisted": False,
        }

    return _inner


def _wait_terminal(doc_id: int, timeout: float = 90.0) -> dict:
    """轮询到终态（最多 `timeout` 秒）。"""
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        last = parse_job.progress(org_id=ORG_ID, document_id=doc_id)
        if last.get("status") in TERMINAL:
            return last
        time.sleep(0.4)
    return last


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
            real_name="P4.5 异步验收教师", role=Role.TEACHER, org_id=ORG_ID,
        )
    other = User._base_manager.filter(username=f"{TAG.lower()}_other").first()
    if other is None:
        other = User.objects.create_user(
            username=f"{TAG.lower()}_other", password="Tmp@12345678",
            real_name="P4.5 另一教师", role=Role.TEACHER, org_id=ORG_ID,
        )

    node = (
        KnowledgeNode.objects.for_org(ORG_ID)
        .filter(deleted_at__isnull=True).order_by("id").first()
    )
    if node is None:
        print("  [FAIL] 机构下没有可用知识点")
        return 2

    tc = APIClient()
    tc.force_authenticate(user=teacher)
    oc = APIClient()
    oc.force_authenticate(user=other)

    docs: list[int] = []
    run_ids: list[int] = []

    def _cleanup() -> None:
        # ★ 幂等：`finally` 与 `atexit` 会各调一次，第二次是空操作。
        if not docs and not run_ids:
            return
        if docs:
            KnowledgeDocumentNode.objects.filter(document_id__in=docs).delete()
            KnowledgeSourceBlock._base_manager.filter(
                document_id__in=docs).delete()
            asset_ids = list(
                KnowledgeDocument._base_manager
                .filter(pk__in=docs).values_list("asset_id", flat=True))
            for doc in KnowledgeDocument._base_manager.filter(pk__in=docs):
                doc.hard_delete()
            if asset_ids:
                from apps.media.models import Asset

                Asset._base_manager.filter(pk__in=asset_ids).delete()
        if run_ids:
            TaskRun.all_objects.filter(id__in=run_ids).delete()
            for rid in run_ids:
                cache.delete(parse_job._cache_key(ORG_ID, rid))

    atexit.register(_cleanup)

    text = (
        "# 第一章 极限与配合\n"
        "尺寸公差是指允许尺寸的变动量，等于最大极限尺寸与最小极限尺寸之差。\n"
        "\n"
        "## 1.1 配合\n"
        "配合分为间隙配合、过盈配合和过渡配合三类，取决于孔与轴的公差带位置。\n"
        "\n"
        "## 1.2 基准制\n"
        "基准制分为基孔制和基轴制，优先采用基孔制以减少刀具和量具规格。\n"
    )

    try:
      with patch("apps.knowledge.import_service.parse_document",
                 side_effect=_mock_parse()):
        print("\n【A1 · 上传资料 → 切块】")
        upload = SimpleUploadedFile(
            f"{TAG}_demo.txt", text.encode("utf-8"), content_type="text/plain")
        r = tc.post("/api/v1/knowledge/documents/", {
            "file": upload, "title": f"{TAG} 异步验收资料",
            "visibility": "ORG", "course_id": node.course_id,
        }, format="multipart")
        d = data_of(r)
        doc_id = d.get("id")
        if doc_id:
            docs.append(doc_id)
        check("A1 上传 201", r.status_code == 201, f"status={r.status_code}")
        # ★ 2026-12-06：产品在 12-05 改成「上传 → **后台 AI 整理** → 整理成功才切块」，
        #   上传接口立即返回时块还不存在（`parse_status=EXTRACTING`）。
        #   这里必须等整理落终态，否则断言的是"上一版同步切块"的时序。
        #   ★ 这不是放宽判据：等的仍然是「块真的落库」，只是允许后台任务先跑完。
        deadline = time.time() + 180
        while time.time() < deadline:
            cur = (KnowledgeDocument.objects.filter(pk=doc_id)
                   .values_list("parse_status", flat=True).first())
            if cur and cur != "EXTRACTING":
                break
            time.sleep(1.5)
        blocks = list(
            KnowledgeSourceBlock.objects.filter(document_id=doc_id).order_by("seq"))
        # ★ 块数**不写死**：切块算法会随合并规则变化（本节 3 段同父级，
        #   现行规则合并成 2 块）。断言「块数 = 实际落库块数」，
        #   否则每次调切块都要来改这个脚本。
        n_blocks = len(blocks)
        check("A1 至少 2 块", n_blocks >= 2, f"blocks={n_blocks}")
        final_status = (KnowledgeDocument.objects.filter(pk=doc_id)
                        .values_list("parse_status", flat=True).first())
        check("A1 状态 EXTRACTED", final_status == "EXTRACTED", str(final_status))

        print("\n【A2 · 受理异步拆解】")
        tc.put(f"/api/v1/knowledge/documents/{doc_id}/nodes/",
               {"node_ids": [node.pk]}, format="json")
        t0 = time.time()
        r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/parse-async/", {},
                    format="json")
        elapsed = time.time() - t0
        ad = data_of(r)
        run_id = ad.get("run_id")
        if run_id:
            run_ids.append(run_id)
        check("A2 parse-async 200", r.status_code == 200, f"status={r.status_code}")
        check("A2 返回 run_id", bool(run_id), f"run_id={run_id}")
        check("A2 blocks_total=实际块数", ad.get("blocks_total") == n_blocks,
              f"total={ad.get('blocks_total')} vs {n_blocks}")
        check("A2 立即返回（<3s，不等 AI）", elapsed < 3.0, f"{elapsed:.2f}s")

        print("\n【A3 · 轮询到终态】")
        job = _wait_terminal(doc_id)
        check("A3 终态 SUCCESS", job.get("status") == "SUCCESS",
              str(job.get("status")))
        check("A3 进度 100%", job.get("percent") == 100.0,
              f"percent={job.get('percent')}")
        check("A3 done=total=实际块数",
              job.get("done") == n_blocks and job.get("total") == n_blocks,
              f"{job.get('done')}/{job.get('total')} vs {n_blocks}")
        check("A3 摘要 candidate_count=实际块数",
              (job.get("result") or {}).get("candidate_count") == n_blocks,
              str((job.get("result") or {}).get("candidate_count")))

        print("\n【A4 · 终态返回候选整包】")
        payload = job.get("candidates") or {}
        cands = payload.get("candidates") or []
        seqs = [c.get("candidate_seq") for c in cands]
        check("A4 candidates 整包存在", bool(payload), f"keys={list(payload)[:5]}")
        check("A4 候选条数=实际块数", len(cands) == n_blocks, f"n={len(cands)}")
        check("A4 候选 seq 连续 1..N", seqs == list(range(1, n_blocks + 1)),
              f"seqs={seqs}")
        check("A4 batch_count=1", payload.get("batch_count") == 1,
              f"batches={payload.get('batch_count')}")

        print("\n【A5 · 资料状态与批次】")
        doc = KnowledgeDocument.objects.get(pk=doc_id)
        check("A5 资料 PARSED", doc.parse_status == "PARSED", doc.parse_status)
        check("A5 batch_ref 与任务摘要一致",
              bool(doc.analysis_batch_ref)
              and doc.analysis_batch_ref == (job.get("result") or {}).get("batch_ref"),
              f"{doc.analysis_batch_ref} vs {(job.get('result') or {}).get('batch_ref')}")

        print("\n【A6 · parse 不写知识卡】")
        n_entries = KnowledgeEntry._base_manager.filter(
            origin_batch_ref=doc.analysis_batch_ref).count()
        check("A6 该批次零知识卡", n_entries == 0, f"entries={n_entries}")
        check("A6 资料未计入入库条目", doc.commit_entry_count == 0,
              f"commit_entry_count={doc.commit_entry_count}")

        print("\n【A7 · 缓存过期是明确状态】")
        cache.delete(parse_job._cache_key(ORG_ID, run_id))
        job2 = parse_job.progress(org_id=ORG_ID, document_id=doc_id)
        check("A7 expired=true", job2.get("expired") is True,
              f"expired={job2.get('expired')}")
        check("A7 过期不给空候选", job2.get("candidates") is None,
              str(type(job2.get("candidates"))))

        print("\n【A8 · 无知识点 → 受理即 400】")
        KnowledgeDocumentNode.objects.filter(document_id=doc_id).delete()
        before_runs = TaskRun.all_objects.filter(
            kind=TaskKind.KNOWLEDGE_PARSE, biz_id=doc_id).count()
        r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/parse-async/", {},
                    format="json")
        after_runs = TaskRun.all_objects.filter(
            kind=TaskKind.KNOWLEDGE_PARSE, biz_id=doc_id).count()
        check("A8 400", r.status_code == 400, f"status={r.status_code}")
        check("A8 不留下失败任务", after_runs == before_runs,
              f"{before_runs} → {after_runs}")
        check("A8 文案指向挂知识点",
              "知识点" in str((r.json() or {}).get("message")
                            or (r.json() or {}).get("detail") or ""),
              str((r.json() or {}).get("message"))[:60])

        print("\n【A9 · 正在解析时再发起 → 409】")
        tc.put(f"/api/v1/knowledge/documents/{doc_id}/nodes/",
               {"node_ids": [node.pk]}, format="json")
        KnowledgeDocument.objects.filter(pk=doc_id).update(
            parse_status="PARSING", updated_at=timezone.now())
        r = tc.post(f"/api/v1/knowledge/documents/{doc_id}/parse-async/", {},
                    format="json")
        check("A9 409", r.status_code == 409, f"status={r.status_code}")

        print("\n【A10 · 越权读进度 403】")
        r = oc.get(f"/api/v1/knowledge/documents/{doc_id}/parse-job/")
        check("A10 他人 403", r.status_code == 403, f"status={r.status_code}")

        print("\n【A11 · 没有任务的资料 → run_id=None】")
        upload2 = SimpleUploadedFile(
            f"{TAG}_demo2.txt", text.encode("utf-8"), content_type="text/plain")
        r = tc.post("/api/v1/knowledge/documents/", {
            "file": upload2, "title": f"{TAG} 无任务资料",
            "visibility": "ORG", "course_id": node.course_id,
        }, format="multipart")
        doc2_id = data_of(r).get("id")
        if doc2_id:
            docs.append(doc2_id)
        r = tc.get(f"/api/v1/knowledge/documents/{doc2_id}/parse-job/")
        jd = data_of(r)
        check("A11 200", r.status_code == 200, f"status={r.status_code}")
        check("A11 run_id=None", jd.get("run_id") is None, str(jd.get("run_id")))
        check("A11 percent=None（不许 0 做除数）", jd.get("percent") is None,
              str(jd.get("percent")))

        print("\n【A12 · 已有在跑任务 → 409（不建第二条）】")
        tc.put(f"/api/v1/knowledge/documents/{doc2_id}/nodes/",
               {"node_ids": [node.pk]}, format="json")
        queued = TaskRun.objects.create(
            org_id=ORG_ID, kind=TaskKind.KNOWLEDGE_PARSE,
            biz_type=parse_job.BIZ_TYPE, biz_id=doc2_id,
            status="PENDING", total=1,
        )
        run_ids.append(queued.id)
        r = tc.post(f"/api/v1/knowledge/documents/{doc2_id}/parse-async/", {},
                    format="json")
        n_runs = TaskRun.all_objects.filter(
            kind=TaskKind.KNOWLEDGE_PARSE, biz_id=doc2_id).count()
        check("A12 409", r.status_code == 409, f"status={r.status_code}")
        check("A12 没有建第二条任务", n_runs == 1, f"runs={n_runs}")

    finally:
        # ★ 显式 finally（`verify_api_contracts` 的清理判据）+ atexit 双保险。
        #   断言失败/中途抛错也不会在活库留下资料、原文块、任务与缓存。
        _cleanup()
        docs.clear()
        run_ids.clear()

    print("\n=== PASS", PASS, "/ FAIL", FAIL, "===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
