"""真题 · Celery 任务（整卷校对，P1-3）。

★★ 与 `apps.ai.tasks` 的差异：**一个任务里跑几百次模型调用**，
   而不是一次。

   生题任务跑 1~10 次调用就结束；整卷校对按「题 × 字段」展开，
   一套 40 题的卷子在 100~200 次之间。这带来两个后果：

   1. **必须有上限**（`MAX_FIELDS_PER_RUN`）。校对不扣积分，
      没有任何计费闸门会提醒老师「这次是 150 次调用」。
   2. **单字段失败不能中断整卷**。一道题的某个选项被删了，
      不该让其余 39 道题一条建议都拿不到。

★★ 不用 `acks_late`，理由与生题相同但更硬：
   本任务**不幂等**且**很贵**。重投等于把上百次调用再付一遍钱。
   worker 挂掉时消息丢失、`TaskRun` 停在 RUNNING，老师看到「超时未完成」
   再点一次 —— 丢一次任务比重复计费好得多。

★ 队列：`apps.exam.tasks.*` → `p1_generate`（见 `CELERY_TASK_ROUTES`）。
  与 AI 生题同族：都是「点了会盯着结果看」的 AI 调用。
  ★ 任务名必须以 `apps.exam.tasks.` 开头，否则路由的 fnmatch 匹配不到，
    会**静默**落到默认队列（V-33，`omr` 踩过）。
"""

from __future__ import annotations

import logging
from typing import Any

from celery import current_task, shared_task

from apps.common import task_runs
from apps.common.exceptions import ZfError
from apps.common.models import TaskKind, TaskRunStatus

logger = logging.getLogger(__name__)


@shared_task(
    name="apps.exam.tasks.proofread_paper_task",
    # ★★ 显式关掉，不能靠「不写就默认关闭」：
    #   `settings.base.CELERY_TASK_ACKS_LATE = True` 是全局默认，
    #   装饰器不写就等于继承 True。只看这个装饰器会以为没开，实际开了。
    acks_late=False,
    reject_on_worker_lost=False,
    ignore_result=True,
)
def proofread_paper_task(
    *,
    run_id: int,
    org_id: int,
    paper_id: int,
    operator_id: int | None = None,
) -> dict[str, Any] | None:
    """异步整卷校对。

    ★ 参数全部可 JSON 序列化（会经 broker 传输）。
    """
    from django.db import close_old_connections

    from apps.exam.services import ExamProofreadService

    close_old_connections()
    try:
        req = getattr(current_task, "request", None)
        task_runs.start(
            run_id,
            celery_task_id=(getattr(req, "id", "") or "") if req else "",
        )
        summary = ExamProofreadService.run(
            org_id=org_id, paper_id=paper_id,
            operator_id=operator_id, run_id=run_id,
        )
        status = _status_of(summary)
        task_runs.finish(
            run_id, status=status, result=summary,
            error=_error_of(summary),
        )
        return summary
    except ZfError as exc:
        # ★ 业务拒绝（超上限、没内容）：**不重试**。
        #   重试解决不了「这套卷 260 个字段」这件事。
        logger.warning(
            "整卷校对被业务拒绝 run=%s paper=%s: %s", run_id, paper_id, exc,
        )
        task_runs.fail(run_id, error=str(exc)[:300])
        return None
    except Exception as exc:  # noqa: BLE001
        # ★ 必须把 FAILED 写进凭据然后**不再 raise**：
        #   不写 → 前端永远「排队中」；raise → 处理器重试，
        #   而重试会把已经跑过的几十次调用再付一遍。
        logger.exception(
            "整卷校对任务失败 run=%s org=%s paper=%s", run_id, org_id, paper_id,
        )
        task_runs.fail(run_id, error=f"{type(exc).__name__}: {exc}")
        return None
    finally:
        close_old_connections()


def _status_of(summary: dict[str, Any]) -> str:
    """由字段级计数推出整卷状态。

    ★★ 判据是「**有没有字段没处理成**」，不是「有没有建议」：
      整卷扫下来一条建议都没有（卷子质量很好）是 `SUCCESS`，
      不是「空结果」。反过来，有 3 个字段模型调用失败，
      即便另外 100 个字段一条问题都没发现，也只能算 `PARTIAL` ——
      老师据此才知道「这套卷还有 3 个字段没校过」。

    ★ `fields_skipped`（中止后根本没跑）同样算 PARTIAL：
      它是「余额不足，扫到一半停了」，比「跑了但失败」更需要被看见。
    """
    if (summary.get("fields_failed")
            or summary.get("fields_unavailable")
            or summary.get("fields_skipped")):
        return TaskRunStatus.PARTIAL
    return TaskRunStatus.SUCCESS


def _error_of(summary: dict[str, Any]) -> str:
    """给凭据写一句人话的失败原因（只在有失败/中止时）。"""
    failed = summary.get("fields_failed") or 0
    unavailable = summary.get("fields_unavailable") or 0
    skipped = summary.get("fields_skipped") or 0
    if not failed and not unavailable and not skipped:
        return ""

    if summary.get("aborted"):
        # ★ 中止时**只报中止原因**，不报「N 个字段出错」：
        #   后者会让人以为是模型坏了，而真实原因是没钱了 ——
        #   两种情况的处置完全不同（充值 vs 报障）。
        return (
            f"已中止：{summary.get('aborted_reason') or '积分余额不足'}"
            f"（扫完 {summary.get('fields_done') or 0} / "
            f"{summary.get('fields_total') or 0} 个字段）"
        )[:300]

    first = (summary.get("failed") or [{}])[0]
    detail = str(first.get("error") or "")
    parts = []
    if failed:
        parts.append(f"{failed} 个字段出错")
    if unavailable:
        parts.append(f"{unavailable} 个字段校对不可用")
    return ("；".join(parts) + (f"：{detail}" if detail else ""))[:300]


# ══════════════════════════════════════════════════════════════
#  投递入口（视图唯一调用点）
# ══════════════════════════════════════════════════════════════


def dispatch_proofread_paper(
    *, org_id: int, paper_id: int, operator_id: int | None = None,
) -> dict[str, Any]:
    """按 `ZF_TASK_MODE` 决定**同步执行**还是**投递**。

    返回::

        {"run_id": 12, "queued": False, "task_id": "", "summary": {...}}
        {"run_id": 13, "queued": True,  "task_id": "abc-123", "summary": None}

    ★★ `summary` 在两种模式下形状不同，调用方**必须按 `queued` 分叉**。
      `queued` 下给 `{"suggestion_count": 0}` 这种假汇总是有害的：
      界面会显示「校对完成，发现 0 处」，而其实还没开始跑。
    """
    from apps.common.exceptions import ErrorCode
    from apps.exam.services import (
        MAX_FIELDS_PER_RUN,
        ExamPaperService,
        ExamProofreadService,
    )

    paper = ExamPaperService.must_get(org_id, paper_id)
    total = ExamProofreadService.count_fields(paper)

    # ★ 上限与「没内容」在**建凭据之前**判：
    #   先建凭据再抛异常会留一条永远 FAILED 的幽灵任务，
    #   老师每次打开任务列表都会看到「整卷校对·失败」。
    if total == 0:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail="这套卷还没有可校对的内容（题干、选项、答案、解析都是空的）",
        )
    if total > MAX_FIELDS_PER_RUN:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=(
                f"这套卷有 {total} 个字段要扫，超过单次上限 "
                f"{MAX_FIELDS_PER_RUN}。请分卷录入或先只录重点题"
            ),
        )

    # ★★ 余额预检：整卷校对是**逐字段扣积分**的，余额为 0 时一个字段都跑不成。
    #
    #   不做预检的后果（真机第一次跑就撞上了）：建一条任务凭据、
    #   `total` 个字段挨个失败，最后凭据上写着「5 个字段出错」——
    #   老师看不出这是「没钱」还是「模型坏了」，而两者的处置完全不同。
    #   ★ 更糟的是余额只够一半时：前半套卷花了钱、后半套没校，
    #     他拿到半套建议却以为整卷都扫过了。
    balance = _balance_of(org_id, operator_id)
    if balance <= 0:
        raise ZfError(
            ErrorCode.AI_CREDIT_INSUFFICIENT,
            detail=(
                f"积分余额为 {balance}，整卷校对要按字段逐个调用模型"
                f"（这套卷 {total} 个字段），请先充值或等学校发放"
            ),
            extra={"balance": str(balance), "fields_total": total},
        )

    run = task_runs.create_run(
        org_id=org_id,
        kind=TaskKind.EXAM_PROOFREAD,
        created_by_id=operator_id,
        biz_type="exam_paper",
        biz_id=paper_id,
        total=total,
        params={
            "paper_id": paper_id,
            "title": paper.title,
            "fields_total": total,
        },
    )

    if not task_runs.is_queued():
        try:
            summary = _run_inline(
                run_id=run.id, org_id=org_id, paper_id=paper_id,
                operator_id=operator_id,
            )
        except Exception as exc:
            # ★ 与生题同一处置：先把凭据落成 FAILED，**再原样抛出**。
            task_runs.fail(run.id, error=f"{type(exc).__name__}: {exc}"[:300])
            raise
        return {
            "run_id": run.id, "queued": False, "task_id": "",
            "summary": summary,
        }

    try:
        async_res = proofread_paper_task.apply_async(
            kwargs={
                "run_id": run.id, "org_id": org_id,
                "paper_id": paper_id, "operator_id": operator_id,
            },
            retry=False,
        )
    except Exception as exc:  # noqa: BLE001
        # ★ 投递失败 → 回退同步执行，不留永远 PENDING 的凭据。
        logger.warning(
            "整卷校对投递失败，回退同步执行 org=%s paper=%s: %s",
            org_id, paper_id, exc,
        )
        summary = _run_inline(
            run_id=run.id, org_id=org_id, paper_id=paper_id,
            operator_id=operator_id,
        )
        return {
            "run_id": run.id, "queued": False, "task_id": "",
            "summary": summary, "dispatch_fallback": str(exc)[:200],
        }

    return {
        "run_id": run.id,
        "queued": True,
        "task_id": getattr(async_res, "id", ""),
        "summary": None,
    }


def _balance_of(org_id: int, user_id: int | None):
    """当前账号的积分余额。查不到时返回 1（**不拦**），让真正的扣费去判。

    ★ 返回 1 而不是 0：预检的目的只是「余额为 0 时给一句明白话」，
      不是「代替计费模块做判断」。计费模块查不到余额是它自己的异常，
      不该被这里翻译成「你没钱」。
    """
    from decimal import Decimal

    from apps.billing.services import account_snapshot

    try:
        snap = account_snapshot(org_id, user_id)
        return Decimal(str(snap.get("balance") or "0"))
    except Exception:  # noqa: BLE001
        logger.warning(
            "整卷校对预检余额失败，跳过预检 org=%s user=%s", org_id, user_id,
            exc_info=True,
        )
        return Decimal("1")


def _run_inline(
    *, run_id: int, org_id: int, paper_id: int,
    operator_id: int | None,
) -> dict[str, Any]:
    """同步执行的共用段（正常路径与投递失败回退各调一次）。"""
    from apps.exam.services import ExamProofreadService

    task_runs.start(run_id)
    summary = ExamProofreadService.run(
        org_id=org_id, paper_id=paper_id,
        operator_id=operator_id, run_id=run_id,
    )
    task_runs.finish(
        run_id, status=_status_of(summary), result=summary,
        error=_error_of(summary),
    )
    return summary
