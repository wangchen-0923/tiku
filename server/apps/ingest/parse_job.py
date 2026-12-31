"""导入**切题**的后台任务（F2 · 2026-11-03）。

## 与 `ai_job` 的关系

`ai_job` 管的是「切完之后 AI 补答案/解析」，`parse_job` 管的是
「从上传的字节到切出题目」这一段。两者**分段而不是合并**：

  · 合并成一个任务，进度条就只能显示一个总百分比。而这两段的
    **可确定性完全不同** —— 切题有确定页数、没有确定题数；
    AI 有确定题数。压成一个数，必然有一段要编。
  · 切题失败（文件坏了 / 一份 Word 里没有题号）与 AI 失败（余额不足）
    的处置完全不同：前者要老师换文件，后者要老师充积分。
    合进一条 `TaskRun.error` 里，老师只能看到一句「失败」。

## 为什么进度落 `TaskRun` 而不是 `IngestBatch`

★ 批次行会被**删**（F1 的「删除任务」）。进度若挂在批次上，
  删了批次就查不到「这次跑过没有」；反过来 `TaskRun.biz_id` 是
  **弱引用**（无外键），批次删了任务记录还在 —— 那是排查问题的唯一凭据。
★ 与 `ai_job` 同形状（`kind` 不同），前端一套轮询逻辑两个端点。

## 假进度的边界（本次的硬要求）

`STAGE_*` 每一格要么给「阶段名 + 已处理数」，要么给「有确定总数的百分比」。
★ 拿不到总数时 `total=0`，前端**不许**用 `done/0` 算百分比 ——
  0 做除数会得到 100% 或 NaN，那正是「30%→60%→100% 匀速动画」的亲兄弟。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from django.utils import timezone

from apps.common import task_runs
from apps.common.models import TaskKind, TaskRun, TaskRunStatus

logger = logging.getLogger(__name__)

#: 与 `ai_job.BIZ_TYPE` 同值（都是「一次导入批次」），靠 `kind` 区分。
BIZ_TYPE = "ingest_batch"

#: 切题是 CPU/IO 密集（PDF 渲染 + OCR），单线程串行。
#: ★ 与 AI 用**不同**的线程池：切题卡住时 AI 还能接着跑，反之亦然。
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ingest-parse")

#: 多久没动静判定进程已中断。★ 比 `ai_job.STALE_SECONDS` 短：
#:   切题中间没有模型调用，一旦跑起来是连续 bump 的，
#:   5 分钟不动只可能是进程没了。
STALE_SECONDS = 300

_PENDING: list[Future] = []
_PENDING_LOCK = threading.Lock()


def submit(
    *,
    org_id: int,
    teacher_id: int | None,
    batch_id: int,
    filename: str,
    data: bytes,
    ai_scope: list[str],
    purpose: str,
    source_asset_id: int | None = None,
    answer_filename: str = "",
    answer_data: bytes | None = None,
    answer_asset_id: int | None = None,
    page_roles: dict[int, str] | None = None,
) -> dict[str, Any]:
    """建凭据 + 投递线程。返回 `{run_id, submitted, error}`。

    `answer_*` 三件是参考答案册（可选）：字节随线程带下去，匹配在
    `pipeline.start_batch()` 里做完 —— 与切题同一段事务边界，
    不在本模块重复一遍匹配逻辑。
    """
    run = task_runs.create_run(
        org_id=org_id, kind=TaskKind.INGEST_PARSE,
        created_by_id=teacher_id,
        biz_type=BIZ_TYPE, biz_id=batch_id,
        total=0, params={"stage": "UPLOAD", "filename": filename},
    )
    try:
        fut = _EXECUTOR.submit(
            _run, run.id, org_id, teacher_id, batch_id, filename, data,
            ai_scope, purpose, source_asset_id,
            answer_filename, answer_data, answer_asset_id,
            dict(page_roles or {}))
    except Exception as exc:  # noqa: BLE001
        logger.exception("投递切题任务失败 batch=%s", batch_id)
        task_runs.fail(run.id, error=f"投递失败：{exc}"[:400])
        _mark_batch_failed(org_id, batch_id, f"投递失败：{exc}"[:400])
        return {"run_id": run.id, "submitted": False, "error": str(exc)[:200]}
    with _PENDING_LOCK:
        _PENDING.append(fut)
    return {"run_id": run.id, "submitted": True, "error": ""}


def drain(timeout: float = 300.0) -> bool:
    """等已投递的切题任务收尾。**只给验收脚本用**（同 `ai_job.drain`）。"""
    with _PENDING_LOCK:
        pending = list(_PENDING)
        _PENDING.clear()
    ok = True
    for fut in pending:
        try:
            fut.result(timeout=timeout)
        except Exception:  # noqa: BLE001
            logger.exception("后台切题任务未正常收尾")
            ok = False
    return ok


def _mark_batch_failed(org_id: int, batch_id: int, error: str) -> None:
    """切题失败 → 批次置 `FAILED` 并写原因。

    ★★ 不置 `FAILED` 的后果：那条 `UPLOADED` 行会一直显示「解析中」，
       15 分钟后被 `_reason_of` 判成 `STALLED`。老师看到「卡住」，
       而真因（比如「Word 里没有 1. 2. 这种题号」）只写在日志里。
    """
    from apps.ingest.models import IngestBatch, IngestBatchStatus

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        return
    log = dict(batch.parse_log or {})
    log["parse_error"] = error
    batch.parse_log = log
    batch.status = IngestBatchStatus.FAILED
    batch.warnings = list(batch.warnings or []) + [f"PARSE_FAILED: {error}"[:300]]
    batch.save(update_fields=["status", "parse_log", "warnings"])
    # ★ 这里原来还传了 `"updated_at"`，而 `IngestBatch` **没有**这个字段
    #   （只有 `created_at` / `completed_at`）。Django 会对未知字段名抛
    #   `ValueError`，于是这条本该死掉的批次置 `FAILED` 反而自己崩了 ——
    #   净效果是批次永远停在 `UPLOADED`，15 分钟后被 `progress()` 判成
    #   `STALLED`，老师看到「卡住」，而真因（比如文件格式不对）只在日志里。
    #   这条路径很少被走到，所以一直没被发现；改动它要配一个能红的用例。


def _tick(run_id: int, stage: str, done: int, total: int) -> None:
    """写一次阶段进度。

    ★ 用 `update` 而不是 `run.save()`：这里只改两个字段，
      `save()` 会把 `started_at` 等在别处更新过的值覆盖回去。
    """
    TaskRun.all_objects.filter(pk=run_id).update(
        total=max(0, int(total or 0)),
        done=max(0, int(done or 0)),
        params={"stage": stage, "done": int(done or 0),
                "total": int(total or 0)},
        updated_at=timezone.now(),
    )


def _run(
    run_id: int, org_id: int, teacher_id: int | None, batch_id: int,
    filename: str, data: bytes, ai_scope: list[str], purpose: str,
    source_asset_id: int | None,
    answer_filename: str = "", answer_data: bytes | None = None,
    answer_asset_id: int | None = None,
    page_roles: dict[int, str] | None = None,
) -> None:
    from django.db import close_old_connections

    close_old_connections()
    try:
        task_runs.start(run_id)
        result = run_parse(
            run_id=run_id, org_id=org_id, teacher_id=teacher_id,
            batch_id=batch_id, filename=filename, data=data,
            ai_scope=ai_scope, purpose=purpose,
            source_asset_id=source_asset_id,
            answer_filename=answer_filename,
            answer_data=answer_data,
            answer_asset_id=answer_asset_id,
            page_roles=page_roles)
        task_runs.finish(run_id, status=TaskRunStatus.SUCCESS, result=result)
    except Exception as exc:  # noqa: BLE001
        logger.exception("切题任务失败 batch=%s", batch_id)
        # ★ `ZfError` 的 `detail` 就是**写给老师看的中文**（"请把试卷另存为 PDF
        #   后上传"这类可执行建议）。原来一律写成 `ZfError: <detail>`，
        #   于是界面上先冒出一个类名，把真正有用的那句话往后挤；
        #   而非 `ZfError` 的意外异常仍然保留类名 —— 那是写给排查的人看的。
        from apps.common.exceptions import ZfError

        _msg = (str(exc) if isinstance(exc, ZfError)
                else f"{type(exc).__name__}: {exc}")
        task_runs.fail(run_id, error=_msg[:400])
        _mark_batch_failed(org_id, batch_id, _msg[:400])
    finally:
        close_old_connections()


def run_parse(
    *,
    run_id: int | None,
    org_id: int,
    teacher_id: int | None,
    batch_id: int,
    filename: str,
    data: bytes,
    ai_scope: list[str],
    purpose: str,
    source_asset_id: int | None,
    answer_filename: str = "",
    answer_data: bytes | None = None,
    answer_asset_id: int | None = None,
    page_roles: dict[int, str] | None = None,
) -> dict[str, Any]:
    """线程体里的业务部分：**纯函数体**，管理命令可直接调。

    ★ 不复制 `start_batch` 的任何逻辑：`start_batch` 多了三个可选参数
      （`batch` / `source_asset_id` / `progress_cb`）就是为这里准备的。
      另写一份切题实现必然与同步路径分叉，而分叉的表现是
      「脚本里跑出来的题和页面上跑出来的不一样」。
    """
    from apps.ingest import pipeline
    from apps.ingest.models import IngestBatch
    from django.contrib.auth import get_user_model

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ValueError(f"批次 {batch_id} 不存在")

    user = None
    if teacher_id:
        user = (get_user_model().objects.filter(pk=teacher_id).first())
    if user is None:
        user = batch.created_by
    if user is None:
        raise ValueError(f"批次 {batch_id} 没有创建人，无法切题")

    def _cb(stage: str, done: int, total: int) -> None:
        if run_id:
            _tick(run_id, stage, done, total)

    _cb("UPLOAD", 0, 0)
    res = pipeline.start_batch(
        org_id=org_id, user=user, filename=filename, data=data,
        ai_scope=list(ai_scope or []), purpose=purpose,
        batch=batch, source_asset_id=source_asset_id, progress_cb=_cb,
        answer_filename=answer_filename, answer_data=answer_data,
        answer_asset_id=answer_asset_id,
        page_roles=page_roles,
    )
    _cb(pipeline.STAGE_DONE, int(res.get("detected") or 0),
        int(res.get("detected") or 0))
    return {
        "batch_id": batch.id,
        "detected": int(res.get("detected") or 0),
        "pages": int(res.get("pages") or 0),
        "strategy": res.get("strategy") or "",
        "ai_actions": list((res.get("ai_job") or {}).get("actions") or []),
        # ★ 匹配结果随任务结果留一份：批次行会被删（F1），
        #   而 `TaskRun.result` 是「那次到底匹配了几题」的唯一凭据。
        "answer_matched": int((res.get("answer_match") or {}).get("matched") or 0),
        "answer_file": bool(res.get("answer_match")),
    }


def _percent(done: int, total: int) -> float | None:
    """阶段百分比。`total <= 0` **必须**返回 `None`，不许拿 0 做除数。

    ★★ 抽成函数只为这一条能被单独验：`done * 100 / 0` 在 Python 里抛
      `ZeroDivisionError`，于是「顺手写个 `or 1`」就成了最常见的修法 ——
      而那样 `0%` 会算成 `0*100/1 = 0`，看起来"没崩"，但 `LAYOUT`
      （整卷一次模型调用，本来就不知道总量）会一直显示 0%，
      与「卡死」不可区分。这条口径在 `progress()` 与前端都写死了。
    """
    if total <= 0:
        return None
    return round(done * 100 / total, 1)


def progress(*, org_id: int, batch_id: int) -> dict[str, Any]:
    """切题进度快照（供 `GET /batches/{id}/parse-progress/`）。

    ★ 返回 `stage` / `stage_label` / `done` / `total` / `percent`：
      `total > 0` 时 `percent` 才是真百分比，否则 `None` ——
      前端拿到 `None` 就必须显示「阶段名 + 已处理数」，
      **不许**自己补一个 50% 上去。
    """
    run = (
        TaskRun.all_objects
        .filter(org_id=org_id, kind=TaskKind.INGEST_PARSE,
                biz_type=BIZ_TYPE, biz_id=batch_id)
        .order_by("-id").first()
    )
    if run is None:
        return {"run_id": None, "status": "", "stage": "", "stage_label": "",
                "done": 0, "total": 0, "percent": None, "stale": False,
                "error": "", "result": {}}

    stale = False
    if run.status == TaskRunStatus.RUNNING:
        age = (timezone.now() - (run.updated_at or run.created_at)).total_seconds()
        if age > STALE_SECONDS:
            stale = True
            task_runs.fail(
                run.id,
                error="切题进程中断（服务重启），请重新上传该文件",
                result={"interrupted": True},
            )
            _mark_batch_failed(org_id, batch_id, "切题进程中断（服务重启）")
            run.refresh_from_db()

    params = dict(run.params or {})
    stage = str(params.get("stage") or "")
    done = int(run.done or 0)
    total = int(run.total or 0)
    from apps.ingest.pipeline import STAGE_LABELS

    return {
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
        "started_at": (run.started_at.isoformat() if run.started_at else None),
        "finished_at": (run.finished_at.isoformat() if run.finished_at else None),
    }
