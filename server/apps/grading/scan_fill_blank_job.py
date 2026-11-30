"""扫描填空「一键后台批改」（2026-11-21）。

★★ 为什么必须后台跑：

  一次视觉调用 5–15s，45 人 × 2 题 = 90 次串行要 8–20 分钟。
  原来的前端串行队列（`AiScanDock`）**关页面就停**，老师得盯着看
  15 分钟；同步跑又必然超过网关 60s，超时后老师再点一次，同一批
  调用付两遍钱（与 `JUDGE_ERROR_TAG` / `EXAM_PROOFREAD` 同构的理由）。

★★ 为什么费用按 token 估而不是「份数 × 常数」：

  旧口径 `份数 × 0.05 元` 没有依据，90 次报 ¥4.5，而实测（427 条
  `grading_crop_transcribe`：1140 in / 484 out）折算约 ¥0.9，高估 5 倍。
  见 `apps.ai.estimate` 的模块注释。

★ 单飞（同一任务只跑一个批次）：老师多点两次，90 次调用会变 180 次。
★ 预算闸在**本层**判：`scan_fill_blank.MAX_COST_YUAN`（0.05）是单份闸，
  单份实测仅 ¥0.0078，它从来不触发。
★ 取消语义「手上这一份做完就停」：请求已发出，中途掐断拿不到结果、
  钱照扣（与 `AiScanDock` 的暂停口径一致）。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from django.db.models import Q
from django.utils import timezone

from apps.ai import estimate as ai_estimate
from apps.common import task_runs
from apps.common.config import get_config
from apps.common.models import TaskKind, TaskRun, TaskRunStatus

logger = logging.getLogger(__name__)

#: `TaskRun.biz_type` 的取值
BIZ_TYPE = "assignment"

#: 多久没动静就认为进程已经没了（单份 5–15s，5 分钟足够宽松）
STALE_SECONDS = 300

#: 单线程：并发调同一机构模型会互相限流，而这里本来就不是「越快越好」。
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scan-fill-blank")

#: 已投递未收尾的 Future，**只给 `drain()` 用**（验收脚本等它跑完）
_PENDING: list[Future] = []
_PENDING_LOCK = threading.Lock()


# ══════════════════════════════════════════════════════════════
#  目标枚举
# ══════════════════════════════════════════════════════════════


def enumerate_targets(
    *,
    org_id: int,
    assignment_id: int,
    paper_item_ids: list[int] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """枚举「题 × 有扫描作答的学生」。

    ★★ 学生来源是 **`ScanCard` 归属**，不是 `Response`：

      填空题在扫描链路里**不写 `Response`**（`_write_auto_responses`
      只写客观题），它靠「切图 + 评分行」独立成链。第一版按 `Response`
      枚举，实测 428 / 3277 的填空作答都是 **0 条** → 目标集合恒空，
      按钮永远提示「没有需要批改的份数」。

      换成「该作业已归属学生的扫描卡」后，428 = 23 人 × 10 题 = 230，
      减去已定稿 51 条 = **179**，与库里 `AI_TRANSCRIBE` 的 179 条
      逐条对上 —— 这才是正确口径。

    返回 `{pairs, total, skipped_locked, skipped_review, item_ids}`，
    `pairs` 是 `[{paper_item_id, student_id}]`。
    """
    from apps.assignment.models import Assignment
    from apps.grading.models import ScoreResult
    from apps.grading.scan_fill_blank import _LOCKED_STATES
    from apps.omr.models import ScanCard
    from apps.paper.models import PaperItem

    a = Assignment.objects.for_org(org_id).filter(pk=assignment_id).first()
    if a is None:
        raise ValueError(f"作业 {assignment_id} 不存在")

    item_qs = PaperItem.objects.for_org(org_id).filter(
        paper_id=a.paper_id, question__type="FILL_BLANK")
    if paper_item_ids:
        item_qs = item_qs.filter(pk__in=list(paper_item_ids))
    item_ids = sorted(int(x) for x in item_qs.values_list("id", flat=True))

    if not item_ids:
        return {"pairs": [], "total": 0, "skipped_locked": 0,
                "skipped_review": 0, "item_ids": []}

    student_ids = sorted({
        int(sid) for sid in (
            ScanCard.objects.for_org(org_id)
            .filter(assignment_id=assignment_id,
                    student__isnull=False,
                    responses_written_at__isnull=False)
            .values_list("student_id", flat=True)
        ) if sid is not None
    })

    # 一次拿全状态，避免逐对查库
    state_of: dict[tuple[int, int], str] = {}
    for pid, sid, st in (
        ScoreResult.objects.for_org(org_id)
        .filter(assignment_id=assignment_id, paper_item_id__in=item_ids)
        .values_list("paper_item_id", "student_id", "state")
    ):
        if sid is not None:
            state_of[(int(pid), int(sid))] = str(st)

    pairs: list[dict[str, int]] = []
    skipped_locked = skipped_review = 0
    for pid in item_ids:
        for sid in student_ids:
            st = state_of.get((pid, sid), "")
            if st in _LOCKED_STATES:
                skipped_locked += 1
                continue
            if st == "NEEDS_REVIEW" and not force:
                # 已经判过一次且结论是「拿不准」。重跑要人明确要求，
                # 否则每点一次批量就把同一份重判一遍，钱花了结论没变。
                skipped_review += 1
                continue
            pairs.append({"paper_item_id": pid, "student_id": sid})

    return {
        "pairs": pairs,
        "total": len(pairs),
        "skipped_locked": skipped_locked,
        "skipped_review": skipped_review,
        "item_ids": item_ids,
    }


# ══════════════════════════════════════════════════════════════
#  预检
# ══════════════════════════════════════════════════════════════


def precheck(
    *,
    org_id: int,
    assignment_id: int,
    paper_item_ids: list[int] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """枚举 + 估价 + 单飞检测。**不写库、不投递**。"""
    t = enumerate_targets(
        org_id=org_id, assignment_id=assignment_id,
        paper_item_ids=paper_item_ids, force=force)

    limit = float(get_config(
        "grading.scan_fill_blank.max_cost_yuan", org_id=org_id))
    max_pairs = int(get_config(
        "grading.scan_fill_blank.max_pairs", org_id=org_id))
    capped = min(t["total"], max(1, max_pairs))

    est = ai_estimate.estimate_scan_fill_blank(
        org_id=org_id, calls=capped, limit_yuan=limit)

    running = _active_run(org_id=org_id, assignment_id=assignment_id)
    return {
        **t,
        "total": capped,
        "capped_from": t["total"] if capped < t["total"] else None,
        "estimate": est,
        "needs_confirm": bool(est["needs_confirm"]),
        "running_run_id": int(running.id) if running else None,
    }


# ══════════════════════════════════════════════════════════════
#  投递
# ══════════════════════════════════════════════════════════════


def submit(
    *,
    org_id: int,
    assignment_id: int,
    operator_id: int | None,
    paper_item_ids: list[int] | None = None,
    force: bool = False,
    confirm_cost: bool = False,
) -> dict[str, Any]:
    """预检 → 单飞 → 预算闸 → 建凭据 → 投递。

    返回 `{run_id, submitted, reused, precheck}`。
    """
    pre = precheck(
        org_id=org_id, assignment_id=assignment_id,
        paper_item_ids=paper_item_ids, force=force)

    # ── 单飞：已有任务在跑就把那个还回去，不再投第二个 ──
    if pre["running_run_id"]:
        return {"run_id": pre["running_run_id"], "submitted": False,
                "reused": True, "error": "", "precheck": pre}

    if pre["total"] <= 0:
        return {"run_id": None, "submitted": False, "reused": False,
                "error": "没有需要批改的填空题份数", "precheck": pre}

    # ── 预算闸：钱一旦扣掉退不回来，必须在投递**之前**拦 ──
    if pre["needs_confirm"] and not confirm_cost:
        return {"run_id": None, "submitted": False, "reused": False,
                "error": (
                    f"预估费用 ¥{pre['estimate']['total_yuan']} 超过上限 "
                    f"¥{pre['estimate']['limit_yuan']}，"
                    f"请确认后再提交（confirm_cost=true）"),
                "precheck": pre}

    run = task_runs.create_run(
        org_id=org_id, kind=TaskKind.SCAN_FILL_BLANK,
        created_by_id=operator_id,
        biz_type=BIZ_TYPE, biz_id=assignment_id,
        total=pre["total"],
        params={
            "paper_item_ids": list(paper_item_ids or []),
            "force": bool(force),
            "estimate": pre["estimate"],
            "cancel_requested": False,
        },
    )
    try:
        fut = _EXECUTOR.submit(
            _run, run.id, org_id, assignment_id, operator_id,
            list(paper_item_ids or []), bool(force))
    except Exception as exc:      # noqa: BLE001
        logger.exception("投递填空批改任务失败 assignment=%s", assignment_id)
        task_runs.fail(run.id, error=f"投递失败：{exc}"[:400])
        return {"run_id": run.id, "submitted": False, "reused": False,
                "error": str(exc)[:200], "precheck": pre}

    with _PENDING_LOCK:
        _PENDING.append(fut)
    return {"run_id": run.id, "submitted": True, "reused": False,
            "error": "", "precheck": pre}


def drain(timeout: float = 600.0) -> bool:
    """等已投递的任务收尾。**只给验收脚本 / 管理命令用**。"""
    with _PENDING_LOCK:
        pending = list(_PENDING)
        _PENDING.clear()
    ok = True
    for fut in pending:
        try:
            fut.result(timeout=timeout)
        except Exception:      # noqa: BLE001
            logger.exception("填空批改后台任务未正常收尾")
            ok = False
    return ok


# ══════════════════════════════════════════════════════════════
#  执行
# ══════════════════════════════════════════════════════════════


def _run(
    run_id: int, org_id: int, assignment_id: int,
    operator_id: int | None, paper_item_ids: list[int], force: bool,
) -> None:
    """线程体：只管事务边界与收尾。业务在 `run_job`。"""
    from django.db import close_old_connections

    # ★ 线程里拿到的连接是主线程留下的，可能已不可用。不关会报
    #   `connection already closed`，而错误若发生在最后一个 bump 上，
    #   进度条会永远停在 N-1。
    close_old_connections()
    try:
        task_runs.start(run_id)
        result = run_job(
            run_id=run_id, org_id=org_id, assignment_id=assignment_id,
            operator_id=operator_id, paper_item_ids=paper_item_ids,
            force=force)
        status = (TaskRunStatus.CANCELLED if result.get("cancelled")
                  else TaskRunStatus.PARTIAL if int(result.get("failed") or 0)
                  else TaskRunStatus.SUCCESS)
        task_runs.finish(run_id, status=status, result=result)
    except Exception as exc:      # noqa: BLE001
        logger.exception("填空批改任务失败 assignment=%s", assignment_id)
        task_runs.fail(run_id, error=f"{type(exc).__name__}: {exc}"[:400])
    finally:
        close_old_connections()


def run_job(
    *,
    run_id: int | None,
    org_id: int,
    assignment_id: int,
    operator_id: int | None,
    paper_item_ids: list[int] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """逐份 `grade_one`。**纯函数体**，可被管理命令直接调。

    ★ 单份失败不中断整批：一张图读不出来不该让剩下 89 份都不判。
    ★ 不复制任何判分逻辑：全部走 `ScanFillBlankService.grade_one`，
      它内部已按份补切图（`ensure_crops_for_student_item`）。
      「为了后台化再写一遍」必然与同步路径分叉，而分叉的表现是
      「手动点的有分、后台跑的没分」，界面上看不出区别。
    """
    from apps.grading.scan_fill_blank import (
        STATUS_OK,
        ScanFillBlankService,
    )

    t = enumerate_targets(
        org_id=org_id, assignment_id=assignment_id,
        paper_item_ids=paper_item_ids, force=force)
    pairs = t["pairs"]
    if run_id:
        # ★ 实际份数可能与提交时不同（期间老师手工批了几份）。
        #   不回填的话 done 会一直小于 total，进度条永远差一截。
        TaskRun.all_objects.filter(pk=run_id).update(
            total=len(pairs), updated_at=timezone.now())

    graded = needs_review = skipped = failed = 0
    failed_items: list[dict[str, Any]] = []

    for pair in pairs:
        if run_id and _cancel_requested(run_id):
            return {
                "cancelled": True, "total": len(pairs), "graded": graded,
                "needs_review": needs_review, "skipped": skipped,
                "failed": failed, "failed_items": failed_items[:20],
            }
        try:
            r = ScanFillBlankService.grade_one(
                org_id=org_id, assignment_id=assignment_id,
                student_id=pair["student_id"],
                paper_item_id=pair["paper_item_id"],
                operator_id=operator_id, force=force,
            )
            st = r.get("status")
            if st == STATUS_OK:
                graded += 1
                if r.get("state") == "NEEDS_REVIEW":
                    needs_review += 1
            elif st == "NEEDS_REVIEW":
                needs_review += 1
            else:
                skipped += 1
            ok = True
        except Exception as exc:      # noqa: BLE001
            logger.warning(
                "填空批改单份失败 assignment=%s item=%s student=%s",
                assignment_id, pair["paper_item_id"], pair["student_id"],
                exc_info=True)
            failed += 1
            failed_items.append({
                "paper_item_id": pair["paper_item_id"],
                "student_id": pair["student_id"],
                "error": f"{type(exc).__name__}: {exc}"[:200],
            })
            ok = False

        if run_id:
            task_runs.bump(
                run_id, ok=ok,
                result_patch={
                    "graded": graded, "needs_review": needs_review,
                    "skipped": skipped, "failed": failed,
                })

    return {
        "cancelled": False, "total": len(pairs), "graded": graded,
        "needs_review": needs_review, "skipped": skipped,
        "failed": failed, "failed_items": failed_items[:20],
        "skipped_locked": t["skipped_locked"],
        "skipped_review": t["skipped_review"],
    }


# ══════════════════════════════════════════════════════════════
#  查询 / 取消
# ══════════════════════════════════════════════════════════════


def _active_run(*, org_id: int, assignment_id: int) -> TaskRun | None:
    """该作业最近一条未收尾的任务（单飞判定用）。"""
    return (
        TaskRun.all_objects
        .filter(org_id=org_id, kind=TaskKind.SCAN_FILL_BLANK,
                biz_type=BIZ_TYPE, biz_id=assignment_id,
                status__in=[TaskRunStatus.PENDING, TaskRunStatus.RUNNING])
        .order_by("-id")
        .first()
    )


def _cancel_requested(run_id: int) -> bool:
    row = (TaskRun.all_objects.filter(pk=run_id)
           .values_list("params", flat=True).first())
    return bool((row or {}).get("cancel_requested"))


def latest_run(*, org_id: int, assignment_id: int) -> TaskRun | None:
    return (
        TaskRun.all_objects
        .filter(org_id=org_id, kind=TaskKind.SCAN_FILL_BLANK,
                biz_type=BIZ_TYPE, biz_id=assignment_id)
        .order_by("-id")
        .first()
    )


def progress(*, org_id: int, assignment_id: int) -> dict[str, Any]:
    """最近一次任务的进度。**含 stale 检测**。

    ★ 进程被杀后任务停在 RUNNING，前端会永远转圈。检测到
      `updated_at` 超过 `STALE_SECONDS` 且 `done < total` 就判 `FAILED`
      并写明「已处理 N/M」——**不自动续跑**：那会在老师不知情时再扣一遍钱。
    """
    run = latest_run(org_id=org_id, assignment_id=assignment_id)
    if run is None:
        return {"run_id": None, "status": None, "done": 0, "total": 0,
                "failed": 0, "result": {}, "error": "",
                "estimate": None, "stale": False}

    stale = False
    if run.status in (TaskRunStatus.PENDING, TaskRunStatus.RUNNING):
        idle = (timezone.now() - run.updated_at).total_seconds()
        if idle > STALE_SECONDS and (run.done or 0) < (run.total or 0):
            stale = True
            task_runs.fail(
                run.id,
                error=f"进程中断，已处理 {run.done}/{run.total}",
                result=dict(run.result or {}))
            run.refresh_from_db()

    params = dict(run.params or {})
    return {
        "run_id": run.id,
        "status": run.status,
        "status_label": task_runs.status_label(run.status),
        "done": run.done or 0,
        "total": run.total or 0,
        "failed": run.failed or 0,
        "result": dict(run.result or {}),
        "error": run.error or "",
        "estimate": params.get("estimate"),
        "cancel_requested": bool(params.get("cancel_requested")),
        "stale": stale,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


def cancel(*, org_id: int, assignment_id: int,
           operator_id: int | None = None) -> dict[str, Any]:
    """请求取消。**只置标志位**，线程在下一份开始前退出。

    ★ 不硬砍：请求已经发出，中途掐断拿不到结果、钱照扣。
    """
    run = _active_run(org_id=org_id, assignment_id=assignment_id)
    if run is None:
        return {"cancelled": False, "run_id": None,
                "error": "没有正在运行的任务"}
    params = {**(run.params or {}), "cancel_requested": True}
    TaskRun.all_objects.filter(pk=run.id).update(
        params=params, updated_at=timezone.now())
    logger.info("填空批改任务申请取消 run=%s by=%s", run.id, operator_id)
    return {"cancelled": True, "run_id": run.id, "error": ""}


# ══════════════════════════════════════════════════════════════
#  与自动批改的互斥（供 `AiScanDock` 使用）
# ══════════════════════════════════════════════════════════════


def blocked_pairs(*, org_id: int, assignment_id: int) -> set[tuple[int, int]]:
    """正在被后台任务处理的 (paper_item_id, student_id)。

    前端逐份队列据此置灰：两边同时跑会把同一份判两遍、钱花两遍。
    `grade_one` 的 `_LOCKED_STATES` 只挡「教师已定稿」，
    挡不住「机器刚批完、还没定稿」的重复调用。
    """
    run = _active_run(org_id=org_id, assignment_id=assignment_id)
    if run is None:
        return set()
    # 只回题号粒度，不逐份建集合（600 对也只是 600 个元组，可接受）
    t = enumerate_targets(org_id=org_id, assignment_id=assignment_id)
    return {(p["paper_item_id"], p["student_id"]) for p in t["pairs"]}
