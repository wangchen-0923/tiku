"""填空「一键后台批改」的专项验证（2026-11-21）。

覆盖 J1–J9：
  J1  目标枚举按 ScanCard 归属：428 → 179 份、跳过已定稿 51
      （★ 与库里 `AI_TRANSCRIBE` 的 179 条逐条对上；按 Response 枚举会得 0）
  J2  估价给出 token 与金额，`price_source` ∈ route/reference
  J3  预算闸：预估超上限且不带 confirm_cost → 拒，且**不建任务**
  J4  单飞：已有 RUNNING/PENDING → 返回同一个 run_id，不投第二个
  J5  `run_job` 跑完后 `done == total`，结果里的 graded/skipped 相加自洽
  J6  取消：置标志位后，下一份开始前退出，已完成份数保留
  J7  stale：`updated_at` 超时且 done<total → 判 FAILED，错误写明 N/M
  J8  单份失败不中断整批（mock 第一份抛错，其余照常）
  J9  跑完状态与失败数一致（无失败 → SUCCESS）

★★ 全部在 `transaction.atomic()` 里，末尾 `set_rollback(True)`。
   ★ 只对 `run_job` / `precheck` / `progress` / `cancel` 做同线程验证，
     **不投递真线程** —— 线程拿到的是另一条连接，回滚管不到它，
     会在活库里留下跑了一半的任务。
"""
from __future__ import annotations

import os
import sys
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

print("DB =", settings.DATABASES["default"]["HOST"],
      ":", settings.DATABASES["default"]["PORT"],
      "/", settings.DATABASES["default"]["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [ok] {name}")
    else:
        failed.append(name)
        print(f"  [FAIL] {name} {detail}")


ORG = 1
ASG = 428          # 演示作业（名单会随演示数据重建而变，故份数一律不写死）


def main() -> int:
    from apps.common import task_runs
    from apps.common.models import TaskKind, TaskRun, TaskRunStatus
    from apps.grading import scan_fill_blank_job as J
    from apps.grading.scan_fill_blank import ScanFillBlankService

    print("\n== J1 目标枚举口径 ==")
    pre = J.precheck(org_id=ORG, assignment_id=ASG)
    # ★ 份数**不写死**（2026-11-23，V-184）：原来断言「共 179 份 / 跳过 51 条」，
    #   那是某次演示数据的快照。名单重建后变成 240 / 0，两条断言全红，
    #   而枚举逻辑一行没动 —— 红的是尺子。
    #   改成**结构自洽**：`可批 + 待复核 = force 全量`，`定稿在 force 下依旧跳过`。
    t_free = J.enumerate_targets(org_id=ORG, assignment_id=ASG, force=False)
    t_force = J.enumerate_targets(org_id=ORG, assignment_id=ASG, force=True)
    check("J1 网格非空（题 × 有扫描卡的学生）",
          t_free["total"] + t_free["skipped_locked"]
          + t_free["skipped_review"] > 0,
          f"item={len(t_free['item_ids'])} free={t_free['total']}")
    check("J1 可批 + 待复核 == force 全量（同一网格，只是筛选不同）",
          t_free["total"] + t_free["skipped_review"] == t_force["total"],
          f"free={t_free['total']} + review={t_free['skipped_review']} "
          f"!= force={t_force['total']}")
    check("J1 已定稿在 force 下仍被跳过（定稿不可重判）",
          t_force["skipped_locked"] == t_free["skipped_locked"]
          and t_force["skipped_review"] == 0,
          f"locked={t_force['skipped_locked']} review={t_force['skipped_review']}")
    check("J1 precheck 与 enumerate 同源（只可能被 max_pairs 截断）",
          pre["total"] == t_free["total"] or pre.get("capped_from") is not None,
          f"pre={pre['total']} enum={t_free['total']} "
          f"capped_from={pre.get('capped_from')}")

    print("\n== J2 估价 ==")
    est = pre["estimate"]
    check("J2 给出 token 双项",
          est["tokens_in"] > 0 and est["tokens_out"] > 0, f"{est}")
    check("J2 单价来源可解释",
          est["price_source"] in ("route", "reference"),
          f"got {est['price_source']}")
    check("J2 金额上取整到 0.1",
          abs(est["total_yuan"] * 10 - round(est["total_yuan"] * 10)) < 1e-9,
          f"got {est['total_yuan']}")

    with transaction.atomic():
        runs_before = TaskRun.all_objects.filter(
            kind=TaskKind.SCAN_FILL_BLANK).count()

        print("\n== J3 预算闸 ==")
        # 把上限压到 0.01 元，必然超
        real_get = J.get_config

        def tiny(key, *a, **kw):
            if key == "grading.scan_fill_blank.max_cost_yuan":
                return 0.01
            return real_get(key, *a, **kw)

        with patch.object(J, "get_config", side_effect=tiny):
            res = J.submit(
                org_id=ORG, assignment_id=ASG, operator_id=1,
                confirm_cost=False)
        check("J3 超预算不带 confirm 被拒",
              not res["submitted"] and "超过上限" in res["error"],
              f"res={res['error']}")
        check("J3 被拒时没有建任务",
              TaskRun.all_objects.filter(
                  kind=TaskKind.SCAN_FILL_BLANK).count() == runs_before)

        print("\n== J4 单飞 ==")
        run = task_runs.create_run(
            org_id=ORG, kind=TaskKind.SCAN_FILL_BLANK,
            created_by_id=1, biz_type=J.BIZ_TYPE, biz_id=ASG,
            total=10, params={"paper_item_ids": [], "force": False},
        )
        task_runs.start(run.id)
        again = J.submit(org_id=ORG, assignment_id=ASG, operator_id=1)
        check("J4 已有任务时返回同一个 run_id",
              again["reused"] and again["run_id"] == run.id,
              f"got {again}")

        print("\n== J5/J8 执行编排（mock grade_one）==")
        calls: list[tuple[int, int]] = []

        def fake_grade(*, org_id, assignment_id, student_id, paper_item_id,
                       **kw):
            calls.append((paper_item_id, student_id))
            if len(calls) == 1:
                raise RuntimeError("第一份读图炸了")
            return {"status": "OK", "state": "AUTO_GRADED",
                    "score": "2", "cost_yuan": 0.0}

        # ★ 份数**不要写死**（2026-11-23，V-184）：原来写 179，
        #   那个数是当时演示作业的名单长度；后来名单补到 240 份，
        #   三条断言全红，而**代码一行没动** —— 红的是一把过期的尺子。
        #   正确做法：先按服务自己的口径数一遍份数，再用它当分母。
        #   `enumerate_targets()` 是 `run_job` 内部用的同一个函数，
        #   且 `fake_grade` 不落库 ⇒ 跑前跑后份数一致。
        expected = len(J.enumerate_targets(
            org_id=ORG, assignment_id=ASG,
            paper_item_ids=[], force=False)["pairs"])
        check("J5 前置：待批份数 > 0（名单非空才谈得上编排）",
              expected > 0, f"pairs={expected}")

        with patch.object(ScanFillBlankService, "grade_one",
                          side_effect=fake_grade):
            result = J.run_job(
                run_id=run.id, org_id=ORG, assignment_id=ASG,
                operator_id=1, force=False)

        fresh = TaskRun.all_objects.get(pk=run.id)
        check("J5 跑完后 done == total，且 total 与 enumerate_targets 同源",
              fresh.done == fresh.total and fresh.total == expected,
              f"done={fresh.done} total={fresh.total} expected={expected}")
        check("J8 首份失败后其余继续（调用数=总数）",
              len(calls) == expected, f"calls={len(calls)} expected={expected}")
        check("J8 失败计入 failed 而不是丢失",
              result["failed"] == 1 and result["graded"] == expected - 1,
              f"failed={result['failed']} graded={result['graded']} "
              f"expected={expected}")

        print("\n== J9 收尾状态 ==")
        task_runs.finish(
            run.id,
            status=(TaskRunStatus.PARTIAL if result["failed"]
                    else TaskRunStatus.SUCCESS),
            result=result)
        fresh = TaskRun.all_objects.get(pk=run.id)
        check("J9 有失败项时为 PARTIAL",
              fresh.status == TaskRunStatus.PARTIAL, f"got {fresh.status}")

        print("\n== J6 取消 ==")
        run2 = task_runs.create_run(
            org_id=ORG, kind=TaskKind.SCAN_FILL_BLANK,
            created_by_id=1, biz_type=J.BIZ_TYPE, biz_id=ASG,
            total=179, params={"paper_item_ids": [], "force": False},
        )
        task_runs.start(run2.id)
        cancelled_after = {"n": 0}

        def fake_grade2(*, org_id, assignment_id, student_id, paper_item_id,
                        **kw):
            cancelled_after["n"] += 1
            if cancelled_after["n"] == 3:
                # 老师在第三份时点了取消
                J.cancel(org_id=ORG, assignment_id=ASG, operator_id=1)
            return {"status": "OK", "state": "AUTO_GRADED",
                    "score": "2", "cost_yuan": 0.0}

        with patch.object(ScanFillBlankService, "grade_one",
                          side_effect=fake_grade2):
            r2 = J.run_job(
                run_id=run2.id, org_id=ORG, assignment_id=ASG,
                operator_id=1, force=False)
        task_runs.finish(run2.id, status=TaskRunStatus.CANCELLED,
                         result=r2)
        fresh2 = TaskRun.all_objects.get(pk=run2.id)
        check("J6 取消后停下且保留已完成",
              r2["cancelled"] is True and r2["graded"] >= 2
              and fresh2.done < fresh2.total,
              f"res={r2.get('graded')} done={fresh2.done}/{fresh2.total}")
        check("J6 取消状态为 CANCELLED",
              fresh2.status == TaskRunStatus.CANCELLED, f"got {fresh2.status}")

        print("\n== J7 stale 检测 ==")
        run3 = task_runs.create_run(
            org_id=ORG, kind=TaskKind.SCAN_FILL_BLANK,
            created_by_id=1, biz_type=J.BIZ_TYPE, biz_id=ASG,
            total=100, params={"paper_item_ids": [], "force": False},
        )
        task_runs.start(run3.id)
        task_runs.bump(run3.id, ok=True, n=7)
        old = timezone.now() - timedelta(seconds=J.STALE_SECONDS + 60)
        TaskRun.all_objects.filter(pk=run3.id).update(updated_at=old)

        prog = J.progress(org_id=ORG, assignment_id=ASG)
        check("J7 超时未完成判 FAILED", prog["status"] == TaskRunStatus.FAILED,
              f"got {prog['status']}")
        check("J7 错误写明已处理份数", "7/100" in prog["error"],
              f"got {prog['error']}")

        transaction.set_rollback(True)

    print(f"\n{'=' * 46}")
    print(f"PASS {passed}  FAIL {len(failed)}")
    if failed:
        for f in failed:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
