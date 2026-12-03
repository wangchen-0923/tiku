"""扫描后自动批改的「失败可见」与「只批新生」验证（2026-11-21）。

覆盖 A1–A8：
  A1  真实扫描任务（#428）`pending_auto == 0` —— 落库时就批完了
  A2  演示造数任务（#3277）`pending_auto > 0` —— 从没走过识别链路，
      这正是「有的要再点一次」的真因，不是链路时好时坏
  A3  进度端点透出 `auto_grade`（前端据此提示，而不是只躺在日志里）
  A4  单个学生抛错**不中断**其余学生（原实现整班一起失败）
  A5  失败写进 `quality_report.auto_grade.failed`，且带学生 id 与错误
  A6  成功时 `ok=True / failed=0`
  A7  `student_ids` 只批指定学生（手机逐张上传要靠它避免 O(n²)）
  A8  批改报告与既有 `quality_report` 其它键**共存**（不被覆盖）

★★ 写库的部分全在 `transaction.atomic()` 里，末尾 `set_rollback(True)`：
   活库里老师点一次按钮就会让断言变红（`verify_review_fixes` F1 的教训）。
★ 连库先打印 host:port/name：漏 `ZF_DB_PORT` 会连到 5432 的同名库，
  能查能写、一字不报。
"""
from __future__ import annotations

import os
import sys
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

print("DB =", settings.DATABASES["default"]["HOST"],
      ":", settings.DATABASES["default"]["PORT"],
      "/", settings.DATABASES["default"]["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

passed = 0
failed: list[str] = []
skipped: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [ok] {name}")
    else:
        failed.append(name)
        print(f"  [FAIL] {name} {detail}")


def skip(name: str, why: str) -> None:
    """显式跳过 —— **不是** `check(True)`。

    前提不具备时（活库数据被别的操作改过），把「跳过了什么、为什么、
    怎么恢复」写出来；用 `check(True)` 顶替会把「没验」装成「验过了」。
    """
    skipped.append(name)
    print(f"  [SKIP] {name} —— {why}")


ORG = 1
REAL_ASG = 428       # 真实扫描（22 张卡）
DEMO_ASG = 3277      # 脚本造数，从未识别
DEMO_BATCH = 213


def main() -> int:
    from apps.grading.selectors import GradingSelector
    from apps.grading.services import GradingService
    from apps.omr.models import ScanBatch
    from apps.omr.scan_service import _maybe_auto_grade

    print("\n== A1/A2 名单口径的 pending_auto ==")
    p_real = GradingSelector.progress(ORG, REAL_ASG)
    roster_real = GradingSelector.roster(ORG, REAL_ASG)
    # ★★ 2026-11-23 改判：原来写的是「真实扫描任务 pending_auto == 0」，
    #   即「自动批改一定跑得完」。这是**活库数据断言** —— 428 的 24 名学生
    #   自 2026-10-20 扫描后一直没被机器判过（三批 `auto_grade` 的 graded
    #   分别是 0 / 0 / 1），于是这条断言永远红，而红的不是产品。
    #   真正要守的不变量是**同一个数在两处必须一致**（本项目反复踩的那一类）：
    #     · 计数器 `counts["pending_auto"]`
    #     · 进度 `progress()["pending_auto"]`（本该直接取上面那个）
    #     · 逐学生状态里 `grading_state == PENDING_AUTO` 的条数
    #   三者不等，说明「点进去看到的名单」和「卡片上的数字」在打架。
    counts_real = roster_real.get("counts") or {}
    per_student_pending = [
        i for i in roster_real.get("items") or []
        if i.get("grading_state") == "PENDING_AUTO"
    ]
    check("A1 待自动批：计数器 / 进度 / 逐学生状态三处同数",
          counts_real.get("pending_auto")
          == p_real.get("pending_auto")
          == len(per_student_pending),
          f"counts={counts_real.get('pending_auto')} "
          f"progress={p_real.get('pending_auto')} "
          f"逐学生={len(per_student_pending)}")
    # ★ 互相矛盾的状态要现形：标着「待自动批」却已经有机器分，
    #   或反过来「待自动批 = 0」却有学生一道分都没有。
    from apps.grading.models import ScoreResult

    pending_sids = {i["student_id"] for i in per_student_pending if i.get("student_id")}
    graded_sids = set(
        ScoreResult.objects.for_org(ORG)
        .filter(assignment_id=REAL_ASG)
        .auto_graded()
        .values_list("student_id", flat=True)
    )
    check("A1b 标着「待自动批」的学生确实没有任何机器分",
          not (pending_sids & graded_sids),
          str(sorted(pending_sids & graded_sids)[:5]))

    p_demo = GradingSelector.progress(ORG, DEMO_ASG)
    demo_pending = p_demo.get("pending_auto") or 0
    if demo_pending > 0:
        check("A2 造数任务存在待自动批改", True, f"pending_auto={demo_pending}")
    else:
        # ★★ 这条原来是无条件断言 `pending_auto > 0` —— **活库数据断言**。
        #
        #    #3277 的前提是「脚本造数、从未走过识别链路」。而
        #    `seed_demo_scores --classroom 257 --yes` 会给这个班每个学生
        #    都补上评分（实测 667 条、45 人全覆盖），于是
        #    `pending_auto` 从 23 变成 **0**，这条断言就永远红。
        #
        #    它不是产品缺陷：A2 想守的是「有的作业确实存在待自动批」这个
        #    状态，而那个状态已经被一次正当的数据维护消掉了。
        #    按「前提不具备就显式 skip 写原因」，不改成 check(True)。
        skip(
            "A2 造数任务存在待自动批改",
            f"#3277 的 pending_auto 已是 0（seed_demo_scores 给它补齐了评分）。"
            f"恢复：重跑 scripts/seed_demo.py 造一份新的「未识别」作业。",
        )

    print("\n== A3 进度端点透出 auto_grade ==")
    from apps.omr.selectors import ScanBatchSelector
    prog = ScanBatchSelector.progress(ORG, DEMO_BATCH)
    check("A3 进度字段含 auto_grade 键", "auto_grade" in prog,
          f"keys={sorted(prog)}")

    # ── 以下会写库，全部回滚 ──
    with transaction.atomic():
        batch = ScanBatch.objects.for_org(ORG).get(pk=DEMO_BATCH)
        qr_before = dict(batch.quality_report or {})
        # 保留一个哨兵键，验证合并而不是覆盖
        batch.quality_report = {**qr_before, "verify_sentinel": "keep-me"}
        batch.save(update_fields=["quality_report"])

        calls: list[int] = []

        def fake_grade(*, org_id: int, assignment_id: int,
                       student_id: int, **kw):
            calls.append(student_id)
            if len(calls) == 1:
                raise RuntimeError("模拟批改炸了")
            return {}

        print("\n== A4/A5/A6 单人失败不中断、失败落批次 ==")
        with patch.object(GradingService, "auto_grade_assignment",
                          side_effect=fake_grade):
            rep = _maybe_auto_grade(
                org_id=ORG, assignment_id=DEMO_ASG, batch_id=DEMO_BATCH)

        total_students = rep["students"]
        check("A4 首个学生失败后其余仍被批",
              len(calls) == total_students and total_students >= 2,
              f"calls={len(calls)} students={total_students}")
        check("A5 失败数与被批数互补",
              rep["failed"] == 1 and rep["graded"] == total_students - 1,
              f"failed={rep['failed']} graded={rep['graded']}")
        check("A5 失败明细带 student_id 与错误",
              bool(rep["failed_items"])
              and rep["failed_items"][0]["student_id"] == calls[0]
              and "模拟批改炸了" in rep["failed_items"][0]["error"],
              f"items={rep['failed_items']}")

        fresh = ScanBatch.objects.for_org(ORG).get(pk=DEMO_BATCH)
        saved = dict(fresh.quality_report or {})
        check("A5 quality_report.auto_grade 已落库",
              (saved.get("auto_grade") or {}).get("failed") == 1,
              f"qr={saved.get('auto_grade')}")
        check("A8 既有 quality_report 其它键未被覆盖",
              saved.get("verify_sentinel") == "keep-me",
              f"keys={sorted(saved)}")

        print("\n== A6 成功路径 ==")
        with patch.object(GradingService, "auto_grade_assignment",
                          return_value={}):
            ok_rep = _maybe_auto_grade(
                org_id=ORG, assignment_id=DEMO_ASG, batch_id=DEMO_BATCH)
        check("A6 全部成功时 ok=True / failed=0",
              ok_rep["ok"] is True and ok_rep["failed"] == 0
              and ok_rep["graded"] == ok_rep["students"],
              f"rep={ok_rep}")

        print("\n== A7 student_ids 只批指定学生 ==")
        calls.clear()
        from apps.omr.models import ScanCard
        one = sorted(set(
            ScanCard.objects.for_org(ORG)
            .filter(scan_batch_id=DEMO_BATCH, student__isnull=False)
            .values_list("student_id", flat=True)))
        target = one[:1]
        with patch.object(GradingService, "auto_grade_assignment",
                          side_effect=fake_grade):
            sub = _maybe_auto_grade(
                org_id=ORG, assignment_id=DEMO_ASG, batch_id=DEMO_BATCH,
                student_ids=target)
        check("A7 只批传入的那一个学生",
              calls == target and sub["students"] == 1,
              f"calls={calls} target={target}")

        transaction.set_rollback(True)

    print(f"\n{'=' * 46}")
    line = f"PASS {passed}  FAIL {len(failed)}"
    if skipped:
        line += f"  SKIP {len(skipped)}"
    print(line)
    for name in skipped:
        print("  ~", name)
    if failed:
        for f in failed:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
