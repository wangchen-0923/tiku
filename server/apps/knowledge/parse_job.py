"""资料 **AI 拆解** 的后台任务（P4.5 · 2026-11-30）。

## 为什么需要它（不是「优化」，是成本口径）

一份 44 块的教材资料 = 44 次模型调用。同步请求里跑，必然超过网关 60s：

  · 老师看到超时，会以为「没跑」，于是再点一次 —— 同一批调用付**两遍钱**
    （与 `EXAM_PROOFREAD` / `INGEST_AI` / `SCAN_FILL_BLANK` 完全同构的理由）；
  · 关掉抽屉/刷新页面，浏览器把连接断掉，服务端却还在跑，
    老师回来什么都看不到，只能重跑。

所以：**受理与执行分离**。端点只建 `TaskRun` 并投递线程，立即返回 `run_id`；
前端轮询 `GET documents/{id}/parse-job/` 看进度，跑完再拿候选。

## 候选放哪里（为什么不是 `TaskRun.result`）

`TaskRun.result` 是 JSON 字段，一次 93 条候选 + 每块 ai.calls 明细约几百 KB。
写进去会让任务列表/详情接口（`GET /tasks/`）拖着几百 KB 一起返回；
而且 `task_runs.bump()` 对 JSON 是「后写覆盖先写」，并发下会丢。

→ 候选整包进缓存 `kb_parse:{org_id}:{run_id}`（TTL 1h），
  `TaskRun.result` 只放摘要（`batch_ref` / 块数 / 候选数）。
  缓存过期不影响正确性：候选本来就是「预览」，过期后重跑一次即可，
  不像知识卡那样是不可再生的数据。

## 与同步端点的关系

`POST documents/{id}/parse/`（同步）**保留**：脚本、验收、单块资料仍然用它。
两条路走**同一个** `KnowledgeLibraryService.parse_document_candidates()`，
差别只在「谁来等结果」。判据（状态机、node_hints、分批）只写一份。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from django.core.cache import cache
from django.utils import timezone

from apps.common import task_runs
from apps.common.models import TaskKind, TaskRun, TaskRunStatus

logger = logging.getLogger(__name__)

#: 业务类型（`TaskRun.biz_type`）。★ 弱引用：资料被删了任务记录仍在，
#: 那是「这次到底跑过没有」的唯一凭据。
BIZ_TYPE = "knowledge_document"

#: 候选整包缓存的存活时长。1 小时足够老师看完 93 条再提交；
#: 过期后重跑一次（再花一次模型钱）比把几百 KB 灌进 `TaskRun.result` 划算。
CACHE_TTL = 3600

#: 队列名（进 `params.queue`，前端可展示）。
QUEUE = "kb_parse"

#: 解析是 IO 密集（等模型返回），2 个并发足够两个人同时用；
#: ★ 与 `ingest` 的切题线程池分开：切题卡住时资料拆解还能跑。
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kb-parse")

#: 多久没动静判定进程已中断。
#: ★ 每解析完一块都会 tick 一次，所以「10 分钟没有任何一块完成」
#:   只可能是进程没了（单块模型调用上限远小于 10 分钟）。
#:   比 `PARSE_STALE_MINUTES`（15 分钟，同步路径用的资料状态闸门）短，
#:   因为这里能精确到块，不需要留那么宽的余量。
STALE_SECONDS = 600

STAGE_AI_PARSE = "AI_PARSE"
STAGE_LABELS = {
    STAGE_AI_PARSE: "AI 拆解",
}

_PENDING: list[Future] = []
_PENDING_LOCK = threading.Lock()


def _cache_key(org_id: int, run_id: int) -> str:
    return f"kb_parse:{org_id}:{run_id}"


def _is_stale(run: TaskRun, now=None) -> bool:
    """`PENDING` / `RUNNING` 且超过 `STALE_SECONDS` 没动静 —— 只可能是进程没了。

    ★ `PENDING` 也算：投递成功但线程一直没轮到（执行器满 + 进程随后退出），
      这种行不判死会永久挡住这份资料的下一次解析。
    ★ 与 `progress()` 共用同一判据：两处各写一份，迟早出现
      「进度页判死、重新发起却仍被挡住」。
    """
    if run.status not in (TaskRunStatus.PENDING, TaskRunStatus.RUNNING):
        return False
    now = now or timezone.now()
    age = (now - (run.updated_at or run.created_at)).total_seconds()
    return age > STALE_SECONDS


def submit(
    *,
    org_id: int,
    document_id: int,
    teacher_id: int | None = None,
    node_hints: list[int] | None = None,
    batch_ref: str = "",
    segment_ids: list[int] | None = None,
) -> dict[str, Any]:
    """建凭据 + 投递线程，返回 `{run_id, submitted, blocks_total, error}`。

    ★ **先校验再建凭据**：状态不允许（正在解析 / 未抽取 / 已取消）时直接抛
      `ZfError`，不留下一条「刚建就失败」的 `TaskRun` —— 那会污染任务列表，
      而老师看到的是「我什么都没做，任务列表多了三条失败」。
    `node_hints` 为空是合法入口（服务层按课程内标题匹配兜底），不再在这里
    提前拒绝。`segment_ids` 与同步端点共用 `select_parse_segments` 的校验；
    坏范围在投递前就 400，不建一条注定失败的 TaskRun。
    """
    from apps.knowledge.models import (
        KnowledgeDocument,
        KnowledgeDocumentNode,
        KnowledgeNode,
    )
    from apps.knowledge.library_service import assert_parseable
    from apps.knowledge.segments import (
        ensure_segments,
        select_parse_segments,
        segments_of,
    )
    from apps.common.exceptions import ValidationFailed

    doc = (
        KnowledgeDocument.objects
        .filter(pk=document_id, org_id=org_id, deleted_at__isnull=True)
        .first()
    )
    if doc is None:
        from apps.common.exceptions import ErrorCode, ZfError

        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
    if not (doc.full_text or "").strip():
        raise ValidationFailed(
            detail="资料还没有抽取文本：请先抽取切块，再做 AI 拆解"
        )
    assert_parseable(doc)

    if node_hints is None:
        node_hints = list(
            KnowledgeDocumentNode.objects.filter(document_id=document_id)
            .values_list("node_id", flat=True)
        )
    valid = set(
        KnowledgeNode.objects.filter(
            pk__in=node_hints, org_id=org_id, deleted_at__isnull=True,
        ).values_list("id", flat=True)
    )
    node_hints = [nid for nid in node_hints if nid in valid]
    ensure_segments(doc)
    selected = select_parse_segments(doc, segments_of(doc), segment_ids)
    blocks_total = len(selected)

    # ★★ 同一份资料只允许一条在跑的任务。
    #   没有这道闸门时：连续点两次（或两个标签页各点一次）会建两条 run，
    #   第二条进线程池排队、等第一条把资料置成 PARSING 后才失败。
    #   虽然不会重复调模型（状态检查在 AI 之前），但任务列表里会多一条
    #   「失败」，老师看到的是「我刚才成功了一次，怎么还有一条失败」。
    #   僵死任务（进程重启留下的 RUNNING）按 `STALE_SECONDS` 放行，
    #   否则一次崩溃会让这份资料永久不能重试。
    active = (
        TaskRun.all_objects
        .filter(
            org_id=org_id, kind=TaskKind.KNOWLEDGE_PARSE, biz_type=BIZ_TYPE,
            biz_id=document_id,
            status__in=(TaskRunStatus.PENDING, TaskRunStatus.RUNNING),
        )
        .order_by("-id").first()
    )
    if active is not None:
        if _is_stale(active):
            task_runs.fail(
                active.id,
                error="上一次解析进程中断（服务重启），已允许重新发起",
                result={"interrupted": True},
            )
            _mark_doc_failed(org_id, document_id, "解析进程中断（服务重启）")
        else:
            from apps.common.exceptions import ErrorCode, ZfError

            raise ZfError(
                ErrorCode.COMMON_INVALID_STATE_TRANSITION,
                detail="这份资料已有拆解任务在进行，请等它结束（或刷新看进度）",
            )

    run = task_runs.create_run(
        org_id=org_id,
        kind=TaskKind.KNOWLEDGE_PARSE,
        created_by_id=teacher_id,
        biz_type=BIZ_TYPE,
        biz_id=document_id,
        total=blocks_total,
        params={
            "stage": STAGE_AI_PARSE,
            "done": 0,
            "total": blocks_total,
            "queue": QUEUE,
            "batch_ref": batch_ref or "",
            "node_hints": list(node_hints),
            "segment_ids": list(segment_ids) if segment_ids is not None else None,
        },
    )
    try:
        fut = _EXECUTOR.submit(
            _run, run.id, org_id, document_id, teacher_id,
            list(node_hints), batch_ref or "",
            list(segment_ids) if segment_ids is not None else None,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("投递资料拆解任务失败 document=%s", document_id)
        task_runs.fail(run.id, error=f"投递失败：{exc}"[:400])
        return {
            "run_id": run.id, "submitted": False,
            "blocks_total": blocks_total, "error": str(exc)[:200],
        }
    with _PENDING_LOCK:
        _PENDING.append(fut)
    return {
        "run_id": run.id, "submitted": True,
        "blocks_total": blocks_total, "error": "",
    }


def drain(timeout: float = 900.0) -> bool:
    """等已投递的拆解任务收尾。**只给验收脚本用**（同 `ingest.parse_job`）。"""
    with _PENDING_LOCK:
        pending = list(_PENDING)
        _PENDING.clear()
    ok = True
    for fut in pending:
        try:
            fut.result(timeout=timeout)
        except Exception:  # noqa: BLE001
            logger.exception("后台资料拆解任务未正常收尾")
            ok = False
    return ok


def _tick(run_id: int, done: int, total: int) -> None:
    """写一次进度。

    ★ 用 `update` 而不是 `run.save()`：这里只改四个字段，
      `save()` 会把 `started_at` 等在别处更新过的值覆盖回去。
    ★ 单一写者（一份资料同时只有一个解析线程），所以整值写安全；
      不改用 `bump()` 是因为 `progress_cb` 给的是**绝对块号**，
      而 `bump()` 是增量语义，跨批累加容易算重。
    """
    TaskRun.all_objects.filter(pk=run_id).update(
        total=max(0, int(total or 0)),
        done=max(0, int(done or 0)),
        params={
            "stage": STAGE_AI_PARSE,
            "done": int(done or 0),
            "total": int(total or 0),
            "queue": QUEUE,
        },
        updated_at=timezone.now(),
    )


def _run(
    run_id: int, org_id: int, document_id: int, teacher_id: int | None,
    node_hints: list[int], batch_ref: str, segment_ids: list[int] | None = None,
) -> None:
    from django.db import close_old_connections

    close_old_connections()
    try:
        task_runs.start(run_id)
        result = _execute(
            run_id=run_id, org_id=org_id, document_id=document_id,
            teacher_id=teacher_id, node_hints=node_hints, batch_ref=batch_ref,
            segment_ids=segment_ids,
        )
        task_runs.finish(
            run_id,
            status=(
                TaskRunStatus.PARTIAL if result.get("error_count")
                else TaskRunStatus.SUCCESS
            ),
            result=result,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("资料拆解任务失败 document=%s", document_id)
        from apps.common.exceptions import ZfError

        # ★ `ZfError.detail` 本身就是写给老师看的中文（「请先挂知识点」这类
        #   可执行建议），不要前缀类名把它挤到后面；非 ZfError 的意外异常
        #   保留类名——那是写给排查的人看的。
        msg = (
            str(exc) if isinstance(exc, ZfError)
            else f"{type(exc).__name__}: {exc}"
        )
        task_runs.fail(run_id, error=msg[:400])
        _mark_doc_failed(org_id, document_id, msg[:400])
    finally:
        close_old_connections()


def _execute(
    *, run_id: int, org_id: int, document_id: int, teacher_id: int | None,
    node_hints: list[int], batch_ref: str, segment_ids: list[int] | None = None,
) -> dict[str, Any]:
    """线程体里的业务部分：**纯函数体**，管理命令可直接调。

    ★ 不复制任何解析逻辑：整条链复用
      `KnowledgeLibraryService.parse_document_candidates()` ——
      同步端点和异步任务跑出来的候选必须逐字节一致，
      否则「脚本验过的」和「老师点出来的」就是两套东西。
    """
    from apps.knowledge.library_service import KnowledgeLibraryService

    def _cb(done: int, total: int) -> None:
        _tick(run_id, done, total)

    data = KnowledgeLibraryService.parse_document_candidates(
        org_id=org_id,
        document_id=document_id,
        operator_id=teacher_id,
        node_hints=node_hints,
        batch_ref=batch_ref,
        progress_cb=_cb,
        segment_ids=segment_ids,
    )
    candidates = data.get("candidates") or []
    errors = data.get("errors") or []

    # ★ 整包进缓存，摘要进 TaskRun.result。
    cache.set(_cache_key(org_id, run_id), data, CACHE_TTL)

    summary = {
        "document_id": document_id,
        "batch_ref": data.get("batch_ref") or "",
        "parse_status": data.get("parse_status") or "",
        "blocks_total": int(data.get("blocks_total") or 0),
        "blocks_called": int(data.get("blocks_called") or 0),
        "batch_count": int(data.get("batch_count") or 1),
        "candidate_count": len(candidates),
        "error_count": len(errors),
        "cost_yuan_total": float((data.get("ai") or {}).get("cost_yuan_total") or 0),
        "cache_ttl": CACHE_TTL,
    }
    # 收尾前把 total 落到真实块数（提交时按块数估过，这里以实测为准）
    TaskRun.all_objects.filter(pk=run_id).update(
        total=int(data.get("blocks_total") or 0),
        done=int(data.get("blocks_total") or 0),
        updated_at=timezone.now(),
    )
    return summary


def _mark_doc_failed(org_id: int, document_id: int, error: str) -> None:
    """解析失败 → 资料置 `PARSE_FAILED`。

    ★ `parse_document_candidates` 在 AI 阶段失败时**已经**落过
      `PARSE_FAILED`；这里兜的是它更早抛出的情形（状态闸门、node_hints 为空、
      没有原文块）。不兜的后果：资料停在 `PARSING`，15 分钟内不能重试，
      而老师看到的错误只在任务里，界面上是「解析中」。
    """
    from apps.knowledge.models import DocumentParseStatus, KnowledgeDocument

    KnowledgeDocument.objects.filter(
        pk=document_id, org_id=org_id,
        parse_status=DocumentParseStatus.PARSING.value,
    ).update(
        parse_status=DocumentParseStatus.PARSE_FAILED.value,
        updated_at=timezone.now(),
    )


def _percent(done: int, total: int) -> float | None:
    """百分比。`total <= 0` **必须**返回 `None`，不许拿 0 做除数。"""
    if total <= 0:
        return None
    return round(done * 100 / total, 1)


def latest_run(*, org_id: int, document_id: int) -> TaskRun | None:
    return (
        TaskRun.all_objects
        .filter(org_id=org_id, kind=TaskKind.KNOWLEDGE_PARSE,
                biz_type=BIZ_TYPE, biz_id=document_id)
        .order_by("-id").first()
    )


def progress(*, org_id: int, document_id: int) -> dict[str, Any]:
    """拆解进度快照（供 `GET /documents/{id}/parse-job/`）。

    ★ 返回 `stage` / `done` / `total` / `percent`：
      `total > 0` 时 `percent` 才是真百分比，否则 `None` ——
      前端拿到 `None` 只许显示「已拆解 N 块」，**不许**自己补一个 50%。
    ★ `candidates` 只在终态成功时返回（且缓存命中），
      轮询中的每一次响应都保持小体积。
    """
    run = latest_run(org_id=org_id, document_id=document_id)
    if run is None:
        return {
            "run_id": None, "status": "", "stage": "", "stage_label": "",
            "done": 0, "total": 0, "percent": None, "stale": False,
            "error": "", "result": {}, "candidates": None,
            "started_at": None, "finished_at": None,
        }

    stale = False
    if _is_stale(run):
        stale = True
        task_runs.fail(
            run.id,
            error="解析进程中断（服务重启），请重新发起 AI 拆解",
            result={"interrupted": True},
        )
        _mark_doc_failed(org_id, document_id, "解析进程中断（服务重启）")
        run.refresh_from_db()

    params = dict(run.params or {})
    stage = str(params.get("stage") or "")
    done = int(run.done or 0)
    total = int(run.total or 0)

    payload: dict[str, Any] = {
        "run_id": run.id,
        "status": str(run.status),
        "stage": stage,
        "stage_label": STAGE_LABELS.get(stage, stage),
        "done": done,
        "total": total,
        "percent": _percent(done, total),
        "stale": stale,
        "error": run.error or "",
        "result": dict(run.result or {}),
        "candidates": None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }

    if run.status in (TaskRunStatus.SUCCESS, TaskRunStatus.PARTIAL):
        cached = cache.get(_cache_key(org_id, run.id))
        if cached is not None:
            payload["candidates"] = cached
        else:
            # ★ 缓存过期是**明确状态**，不是空结果：告诉前端「重跑」，
            #   而不是给一个 `candidates: []` 让老师以为「AI 一条都没拆出」。
            payload["expired"] = True
    return payload
