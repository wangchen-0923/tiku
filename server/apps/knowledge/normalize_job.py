"""资料原文 AI 整理的后台任务（2026-12-05）。

★ 为什么必须异步：一份 10 万字的教材要分 9-10 片调用模型，同步上传
  必然超过网关 60 秒；老师看到超时再点一次，就会重复花钱（与 parse_job
  同构的理由）。

★ 与 `parse_job` 分开：整理失败 = 这份资料还没有可切块的干净文本，
  不是「少了几条候选」。状态落在 `KnowledgeDocument.normalize_status`，
  切块成功后才回到 `parse_status=EXTRACTED`。
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from django.db import transaction
from django.utils import timezone

from apps.common import task_runs
from apps.common.models import TaskKind
from apps.knowledge.models import KnowledgeDocument
from apps.knowledge.source_normalizer import normalize_text, split_for_normalize

logger = logging.getLogger(__name__)

BIZ_TYPE = "knowledge_document"
QUEUE = "kb_normalize"
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kb-normalize")
_PENDING: list[Future] = []
_LOCK = threading.Lock()


def submit(
    *,
    org_id: int,
    document_id: int,
    raw_text: str,
    page_char_counts: list[int] | None,
    operator_id: int | None,
) -> int:
    """受理整理任务，返回 `TaskRun.id`。"""
    parts = max(1, len(split_for_normalize(raw_text)))
    run = task_runs.create_run(
        org_id=org_id,
        kind=TaskKind.KNOWLEDGE_NORMALIZE,
        created_by_id=operator_id,
        biz_type=BIZ_TYPE,
        biz_id=document_id,
        total=parts,
        params={"queue": QUEUE, "document_id": document_id},
    )
    def _start() -> None:
        # ★ 必须等事务提交后再起线程：上传视图在事务里建资料，
        #   线程若先跑会查不到未提交的 doc（报「资料不存在」）。
        KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id,
        ).update(
            normalize_status="RUNNING",
            parse_status="EXTRACTING",
            updated_at=timezone.now(),
        )
        future = _EXECUTOR.submit(
            _run, run.id, org_id, document_id, raw_text,
            list(page_char_counts or []), operator_id,
        )
        with _LOCK:
            _PENDING.append(future)
            _PENDING[:] = [f for f in _PENDING if not f.done()]

    transaction.on_commit(_start)
    return run.id


def _run(
    run_id: int,
    org_id: int,
    document_id: int,
    raw_text: str,
    page_char_counts: list[int],
    operator_id: int | None,
) -> None:
    from apps.knowledge.library_service import KnowledgeLibraryService

    task_runs.start(run_id)
    doc = KnowledgeDocument.objects.filter(
        pk=document_id, org_id=org_id,
    ).first()
    try:
        normalized = normalize_text(
            org_id=org_id,
            text=raw_text,
            title=(doc.title if doc else ""),
            operator_id=operator_id,
            business_id=document_id,
            progress_cb=lambda done, total: task_runs.bump(run_id, n=1),
        )
        result = KnowledgeLibraryService.extract_and_chunk(
            org_id=org_id,
            document_id=document_id,
            full_text=normalized["text"],
            page_char_counts=page_char_counts or None,
            raw_full_text=raw_text,
            normalized=True,
        )
        task_runs.finish(
            run_id,
            result={
                "document_id": document_id,
                "block_count": result.get("block_count"),
                "parts": normalized.get("parts"),
                "warnings": normalized.get("warnings") or [],
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "资料原文整理失败 document=%s org=%s", document_id, org_id,
        )
        KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id,
        ).update(
            normalize_status="FAILED",
            parse_status="EXTRACT_FAILED",
            updated_at=timezone.now(),
        )
        task_runs.fail(run_id, error=str(exc)[:1000])
