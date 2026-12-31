"""导入批次的 AI 增强后台任务（G4）。

## 为什么是线程池，不是 celery

★ 本机 `start.py` **没有 worker、没有 beat**，`apps/ai/tasks.py` 里的
  `@shared_task` 从来没有消费者。此时写 `.delay()` / `.apply_async()` 造出来的
  不是异步，是「永远 PENDING」的幽灵行 —— 比同步更糟（同步至少还有超时报错）。

三条路线的取舍（2026-11-02 拍板）：

| 路线 | 新增进程 | 重启后 | 结论 |
|---|---|---|---|
| **a. ThreadPoolExecutor + TaskRun** | 0 | 丢在跑的任务 | ✅ 采用 |
| b. celery worker 进 `start.py` | +1（+beat） | 不丢 | 要改启动脚本，且必须验证 worker 真在跑 |
| c. `manage.py run_ingest_worker` | +1 | 不丢 | 想长跑又不想引 celery 时才值得 |

选 a 的**硬理由不是省事**，是本仓库已经有同构实现：`apps/omr.runner` 就是这个
形状（`ThreadPoolExecutor(max_workers=1)`、线程内 `close_old_connections()`、
异常时把业务对象置 FAILED 并写原因）。照抄它，同事不需要再学一套模型。

## 「重启丢任务」怎么兜

`GET /batches/{id}/ai-progress/` 会做 **stale 检测**：`RUNNING` 且
`updated_at` 距今超过 `STALE_SECONDS` 且 `done < total` → 就地判 `FAILED`，
错误写「进程中断（服务重启），已处理 N/M」。

★ 前端在这个状态显示「AI 处理中断 · 重跑」，点它调**已有的**批量接口
  （`POST batches/{id}/items/ai/bulk/`），不新写重跑逻辑。
★ **不做启动时自动续跑**：那会在老师不知情的情况下再扣一遍积分，
  而这件事没有撤销路径。

## 进度为什么不另开表

`TaskRun` 已经有 `total / done / failed / status / result / error`，
`task_runs.bump()` 的 `F()` 原子自增正好是并发安全的进度更新。
再开一张「导入 AI 进度表」等于同一件事两套事实源。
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

#: `TaskRun.biz_type`。与 `apps/omr.runner` 的 `scan_batch` 同一层级。
BIZ_TYPE = "ingest_batch"

#: 可后台化的 AI 动作（与 `bulk.ACTIONS` 的差集：`stem_style` 是校对时单题的，
#: 不属于「上传后自动补全」）。
JOB_ACTIONS = ("answer", "node", "difficulty", "explain")

#: 多久没动静就认为进程已经没了。
#:
#: ★ 取 300s：单题 4 个动作里最慢的是解析（含知识库检索），一次 30–60s；
#:   5 分钟没 bump 过，正常跑批不会出现。
STALE_SECONDS = 300

#: 单线程。★ 为什么不是 4：并发调用同一个机构的模型会互相限流，
#: 而导入本来就不是「越快越好」的场景（老师要逐题校对）。1 个线程
#: 还能保证「先切出来的题先补完」，进度条看起来是连续前进的。
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ingest-ai")

#: 已投递但未收尾的 Future。**只给 `drain()` 用**，不参与业务判断。
#:
#: ★ 为什么要留一份：验收脚本必须在「投递之后、断言之前」等后台真的跑完，
#:   否则断的是「投递那一刻的快照」。用 `time.sleep(3)` 猜时间既慢又不稳
#:   （模型 0.4s 回来和 40s 回来差两个数量级）。
_PENDING: list[Future] = []
_PENDING_LOCK = threading.Lock()


def _set_total(run_id: int, total: int) -> None:
    """回填总题数。

    ★ 必须在**开始逐题处理之前**写：前端拿 `done/total` 显示进度，
      `total=0` 时任何除法都会变成 100% 或 NaN，老师看到的是
      「处理中 0/0」，和「卡死」长得一样。
    """
    TaskRun.all_objects.filter(pk=run_id).update(
        total=max(0, int(total or 0)), updated_at=timezone.now())


def submit(
    *,
    org_id: int,
    batch_id: int,
    teacher_id: int | None,
    actions: list[str],
) -> dict[str, Any]:
    """建凭据 + 投递线程。返回 `{run_id, submitted, error}`。

    ★ 先建凭据再投递：投递失败还能回写 `FAILED`。反过来会留下
      「任务跑了但没人知道它是谁」的孤儿。
    """
    wanted = [a for a in actions if a in JOB_ACTIONS]
    if not wanted:
        return {"run_id": None, "submitted": False, "error": ""}

    run = task_runs.create_run(
        org_id=org_id, kind=TaskKind.INGEST_AI,
        created_by_id=teacher_id,
        biz_type=BIZ_TYPE, biz_id=batch_id,
        total=0, params={"actions": wanted},
    )
    try:
        fut = _EXECUTOR.submit(
            _run, run.id, org_id, batch_id, teacher_id, wanted)
    except Exception as exc:  # noqa: BLE001
        logger.exception("投递导入 AI 任务失败 batch=%s", batch_id)
        task_runs.fail(run.id, error=f"投递失败：{exc}"[:400])
        return {"run_id": run.id, "submitted": False, "error": str(exc)[:200]}
    with _PENDING_LOCK:
        _PENDING.append(fut)
    return {"run_id": run.id, "submitted": True, "error": ""}


def drain(timeout: float = 180.0) -> bool:
    """等已投递的后台任务全部收尾。**只给验收脚本 / 管理命令用**。

    ★ 绝不放进 HTTP 请求路径：那等于把异步又改回同步，
      而「同步/异步」的差别正是 G4 要的东西。

    返回 `True` 表示全部收尾；`False` 表示有任务超过 `timeout` 还没完
    —— 调用方应当把它当**失败**断言，而不是「大概还在跑」。
    """
    with _PENDING_LOCK:
        pending = list(_PENDING)
        _PENDING.clear()
    ok = True
    for fut in pending:
        try:
            fut.result(timeout=timeout)
        except Exception:  # noqa: BLE001
            # 线程体自己已经把异常写进 TaskRun.error，这里只负责判红
            logger.exception("后台导入 AI 任务未正常收尾")
            ok = False
    return ok


def _run(
    run_id: int, org_id: int, batch_id: int,
    teacher_id: int | None, actions: list[str],
) -> None:
    """线程体：只负责「开事务边界 → 跑 → 收尾」。业务逻辑在 `run_job`。"""
    from django.db import close_old_connections

    # ★ 线程里拿到的连接是主线程留下的，可能已经不可用。
    #   不关会报 `connection already closed`，而错误发生在任务的**最后**
    #   一个 bump 上时，进度条会永远停在 N-1。
    close_old_connections()
    try:
        task_runs.start(run_id)
        result = run_job(
            org_id=org_id, batch_id=batch_id, teacher_id=teacher_id,
            actions=actions, run_id=run_id)
        status = (TaskRunStatus.PARTIAL
                  if int(result.get("failed") or 0) > 0
                  else TaskRunStatus.SUCCESS)
        err_summary = task_runs.summarize_codes(result.get("codes") or {})
        task_runs.finish(run_id, status=status, result=result, error=err_summary)
    except Exception as exc:  # noqa: BLE001
        logger.exception("导入 AI 任务失败 batch=%s", batch_id)
        task_runs.fail(run_id, error=f"{type(exc).__name__}: {exc}"[:400])
    finally:
        close_old_connections()


def run_job(
    *,
    org_id: int,
    batch_id: int,
    teacher_id: int | None,
    actions: list[str],
    run_id: int | None = None,
) -> dict[str, Any]:
    """逐个 IngestItem 跑 AI 动作。**纯函数体**，可被管理命令直接调。

    ★ 不复制任何单题逻辑：`answer/node/difficulty` 走 `ai_assist.enrich_items`
      （它接受 `raw_items` 列表，传一条就是单题），`explain` 走
      `ai_rewrite.explain_items`（传一条就是单题）。
      ——「为了后台化再写一遍」必然与同步路径分叉，而分叉的表现是
      「同步跑出来的有知识点、后台跑出来的没有」，界面上看不出区别。
    ★ 解析走 `explain_items` 而不是 `generate_explanation_for_item`：
      前者带「失败码 → 题上告警」的映射，绕过它后台跑出来的题会**少一句告警**。

    ★ 单题失败不中断整批：一道题模型超时不该让剩下 39 道都不做。
    """
    from apps.ingest import ai_assist, ai_rewrite
    from apps.ingest.models import IngestBatch, IngestItem

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ValueError(f"批次 {batch_id} 不存在")

    items = [
        it for it in IngestItem.objects.for_org(org_id)
        .filter(batch=batch).order_by("seq")
        # 题组材料头不是题：给它补答案/难度毫无意义，还会让进度条多一格
        if (it.raw_segment or {}).get("kind") != "group"
    ]
    if run_id:
        _set_total(run_id, len(items))

    enrich_scope = [a for a in actions if a in ("answer", "node", "difficulty")]
    do_explain = "explain" in actions

    done = 0
    failed = 0
    codes: dict[str, int] = {}
    answer_filled = 0
    explained = 0
    explain_skipped = 0

    #: ★★ 与**旧同步路径同形状**的 `parse_log.ai`。
    #:
    #:   为什么必须保持这个形状：界面上的「AI 写入 3 项答案 / 2 项知识点」
    #:   是读 `parse_log.ai.answer.written` 的，验收脚本也照着它断言。
    #:   后台化只换了**执行者**，不该顺手把数据形状也换掉 —— 那会让前端
    #:   少显示一行、让报告少一段，而且**不报错**。
    ai_meta: dict[str, Any] = {
        "scope": list(enrich_scope),
        "items": 0,
        "answer": {"attempted": 0, "written": 0, "skipped": 0},
        "node": {"attempted": 0, "written": 0, "skipped": 0},
        "difficulty": {"attempted": 0, "written": 0, "skipped": 0,
                       "defaulted": 0},
        "codes": {},
        "errors": [],
    }
    #: 解析侧的汇总（`explain_items` 的形状）
    exp_meta: dict[str, Any] = {"checked": True, "total": 0, "done": 0,
                                "skipped": 0, "answer_filled": 0, "codes": {}}

    def _merge_enrich(summary: dict[str, Any]) -> None:
        """把单题的 `enrich_items` 汇总并进批次级汇总。"""
        ai_meta["items"] += int(summary.get("items") or 0)
        for key in ("answer", "node", "difficulty"):
            src = summary.get(key) or {}
            dst = ai_meta[key]
            for f in dst:
                dst[f] += int(src.get(f) or 0)
        # ★ `errors` 截断：40 题各 3 条错误就是 120 行，全存进 JSON 字段
        #   会把 parse_log 撑大，而老师真正会看的只有前几条。
        for e in (summary.get("errors") or []):
            if len(ai_meta["errors"]) < 40:
                ai_meta["errors"].append(e)

    for it in items:
        ok = True
        try:
            if enrich_scope:
                raw = dict(it.raw_segment or {})
                # ★ 比对**整份** raw：`enrich_items` 除了三个字段，
                #   还会写 `warnings` / `ai_suggestions`。只比三个字段时
                #   「AI 没给出建议但记了告警」这一类会被判成「没变」而不落库，
                #   老师看到的是一道「什么都没发生」的题。
                before_raw = dict(raw)
                _summary = ai_assist.enrich_items(
                    org_id=org_id, teacher_id=teacher_id,
                    raw_items=[raw], scope=enrich_scope,
                    # ★ 第七轮：课程决定知识点候选范围。后台任务里拿不到
                    #   请求体，只能从批次上取 —— 这也是它必须落库的原因。
                    # ★ 2026-11-15：改读 `scope_course_ids`（多选）。直接读
                    #   `batch.course_id` 的话，选了多门的批次这里恒为 None，
                    #   候选退回全校 —— 老师会看到「选了两门，AI 却推荐了
                    #   两门都不是的知识点」。
                    course_ids=batch.scope_course_ids,
                )
                if raw != before_raw:
                    it.raw_segment = raw
                    it.save(update_fields=["raw_segment"])
                _merge_enrich(_summary)
                for code, n in (_summary.get("codes") or {}).items():
                    codes[code] = codes.get(code, 0) + n
                    if n:
                        ok = False
                if _summary.get("answer", {}).get("written"):
                    answer_filled += 1

            if do_explain:
                # ★ 必须走 `explain_items`（哪怕只传一条），**不能**直接调
                #   `generate_explanation_for_item`：失败码 → 题上告警
                #   （`AI_EXPLAIN_NO_KB` / `AI_EXPLAIN_LOW_CONFIDENCE` /
                #   `AI_EXPLAIN_CONTRADICTS_ANSWER`）的映射写在
                #   `explain_items` 里。绕过它的话，后台跑出来的题
                #   **没有那句告警**，而同步跑出来的有 —— 同一份代码
                #   两条路径出两种结果，界面上还看不出区别。
                _exp = ai_rewrite.explain_items(
                    org_id=org_id, teacher_id=teacher_id, items=[it])
                exp_meta["total"] += int(_exp.get("total") or 0)
                exp_meta["done"] += int(_exp.get("done") or 0)
                exp_meta["skipped"] += int(_exp.get("skipped") or 0)
                exp_meta["answer_filled"] += int(_exp.get("answer_filled") or 0)
                explained += int(_exp.get("done") or 0)
                explain_skipped += int(_exp.get("skipped") or 0)
                for code, n in (_exp.get("codes") or {}).items():
                    codes[code] = codes.get(code, 0) + n
                    exp_meta["codes"][code] = exp_meta["codes"].get(code, 0) + n
                    if n:
                        ok = False
        except Exception as exc:  # noqa: BLE001
            logger.warning("导入 AI 单题失败 item=%s：%s", it.id, exc)
            codes["AI_UNAVAILABLE"] = codes.get("AI_UNAVAILABLE", 0) + 1
            ok = False

        done += 1
        if not ok:
            failed += 1
        if run_id:
            task_runs.bump(run_id, ok=ok)

    summary = {
        "total": len(items),
        "done": done,
        "failed": failed,
        "answer_filled": answer_filled,
        "explained": explained,
        "codes": codes,
        "actions": list(actions),
    }
    # ★ 批次上留一份摘要：老师关掉页面再回来，`parse_log.ai_job` 能直接读。
    #   `parse_log.ai` 保持旧形状（含 `explain` 子项），前端与报告不用改。
    log = dict(batch.parse_log or {})
    if enrich_scope or do_explain:
        # ★ 与已有 `parse_log.ai` **合并**而不是覆盖：`start_batch` 在那里
        #   留了 `assist`（视觉切题跑没跑）。覆盖掉的话，页面上
        #   「按版面识别切题」那条信息会在 AI 跑完后**自己消失**。
        _merged = {**dict(log.get("ai") or {}), **ai_meta}
        _merged["codes"] = dict(codes)
        if do_explain:
            exp_meta["done"] = explained
            exp_meta["skipped"] = explain_skipped
            _merged["explain"] = exp_meta
        log["ai"] = _merged
    log["ai_job"] = summary
    batch.parse_log = log
    batch.save(update_fields=["parse_log"])
    return summary


def progress(*, org_id: int, batch_id: int) -> dict[str, Any]:
    """当前批次的 AI 进度快照（供 `GET /batches/{id}/ai-progress/`）。

    没有任何任务记录时返回 `status=""`，前端据此显示「未跑过 AI」，
    **不回填**历史数据（老批次本来就没跑过）。
    """
    run = (
        TaskRun.all_objects
        .filter(org_id=org_id, kind=TaskKind.INGEST_AI,
                biz_type=BIZ_TYPE, biz_id=batch_id)
        .order_by("-id").first()
    )
    if run is None:
        return {"run_id": None, "status": "", "total": 0, "done": 0,
                "failed": 0, "actions": [], "stale": False, "error": ""}

    # ★★ stale 检测：进程重启后 `RUNNING` 会永远不动。
    #   判据用 `updated_at` 而不是 `started_at`：长任务里 done 一直在涨，
    #   只有「完全没动静」才是进程没了。
    stale = False
    if run.status == TaskRunStatus.RUNNING:
        age = (timezone.now() - (run.updated_at or run.created_at)).total_seconds()
        if age > STALE_SECONDS and int(run.done or 0) < int(run.total or 0):
            stale = True
            task_runs.fail(
                run.id,
                error=(f"进程中断（服务重启），已处理 {run.done}/{run.total}；"
                       "请点「重跑」继续"),
                result={"interrupted": True,
                        "done": int(run.done or 0),
                        "total": int(run.total or 0)},
            )
            run.refresh_from_db()

    return {
        "run_id": run.id,
        "status": str(run.status),
        "total": int(run.total or 0),
        "done": int(run.done or 0),
        "failed": int(run.failed or 0),
        "actions": list((run.params or {}).get("actions") or []),
        "stale": stale,
        "error": run.error or "",
        "started_at": (run.started_at.isoformat() if run.started_at else None),
        "finished_at": (run.finished_at.isoformat() if run.finished_at else None),
    }


def submit_solve(
    *,
    org_id: int,
    batch_id: int,
    user,
    mode: str = "fill_missing",
) -> dict[str, Any]:
    """异步投递整批『AI 答案与解析（含多 AI 交叉复核）』后台任务。"""
    if mode not in ("fill_missing", "review_existing", "all"):
        mode = "fill_missing"
    run = task_runs.create_run(
        org_id=org_id,
        kind=TaskKind.INGEST_AI,
        created_by_id=getattr(user, "id", None),
        biz_type=BIZ_TYPE,
        biz_id=batch_id,
        total=0,
        params={"actions": [f"solve:{mode}"], "mode": mode},
    )
    try:
        fut = _EXECUTOR.submit(_run_solve_thread, run.id, org_id, batch_id, user, mode)
    except Exception as exc:  # noqa: BLE001
        logger.exception("投递批量求解任务失败 batch=%s", batch_id)
        task_runs.fail(run.id, error=f"投递失败：{exc}"[:400])
        return {"run_id": run.id, "submitted": False, "error": str(exc)[:200]}
    with _PENDING_LOCK:
        _PENDING.append(fut)
    return {"run_id": run.id, "submitted": True, "error": ""}


def _run_solve_thread(run_id: int, org_id: int, batch_id: int, user, mode: str) -> None:
    from django.db import close_old_connections

    close_old_connections()
    try:
        task_runs.start(run_id)
        result = run_solve_job(
            org_id=org_id, batch_id=batch_id, user=user, mode=mode, run_id=run_id
        )
        status = (
            TaskRunStatus.PARTIAL
            if int(result.get("failed") or 0) > 0
            else TaskRunStatus.SUCCESS
        )
        err_summary = str(result.get("last_error") or "")
        task_runs.finish(run_id, status=status, result=result, error=err_summary)
    except Exception as exc:  # noqa: BLE001
        logger.exception("批量求解任务失败 batch=%s", batch_id)
        task_runs.fail(run_id, error=f"{type(exc).__name__}: {exc}"[:400])
    finally:
        close_old_connections()


def run_solve_job(
    *,
    org_id: int,
    batch_id: int,
    user,
    mode: str = "fill_missing",
    run_id: int | None = None,
) -> dict[str, Any]:
    """逐题执行 ai_solver.solve_item() 并更新 TaskRun 进度。"""
    from apps.ingest import ai_solver
    from apps.ingest.models import IngestBatch, IngestItem, IngestItemStatus

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ValueError(f"批次 {batch_id} 不存在")

    items = [
        it for it in IngestItem.objects.for_org(org_id)
        .filter(batch=batch)
        .exclude(status=IngestItemStatus.DISCARDED)
        .order_by("seq")
        if (it.raw_segment or {}).get("kind") != "group"
    ]
    if run_id:
        _set_total(run_id, len(items))

    done = 0
    skipped = 0
    failed = 0
    conflicts = 0
    last_error = ""
    for it in items:
        try:
            res = ai_solver.solve_item(org_id=org_id, user=user, item_id=it.id, mode=mode)
            if res.get("skipped"):
                skipped += 1
            else:
                done += 1
                if (res.get("review") or {}).get("status") in ("CONFLICT", "EXISTING_CONFLICT"):
                    conflicts += 1
            if run_id:
                task_runs.bump(run_id, ok=True)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            last_error = str(exc)[:200]
            logger.warning("批量求解单题失败 item=%s：%s", it.id, exc)
            if run_id:
                task_runs.bump(run_id, ok=False, result_patch={"last_error": last_error})

    return {
        "total": len(items),
        "done": done,
        "skipped": skipped,
        "failed": failed,
        "conflicts": conflicts,
        "mode": mode,
        "last_error": last_error,
    }
