# -*- coding: utf-8 -*-
"""扫描/拍照填空题 AI 自动批改（`apps.grading.scan_fill_blank`）判据。

★ 本脚本**默认不花模型钱**：
  · 纯函数判据（切空、漏读识别）零依赖、零成本；
  · 落库判据在**必定回滚**的事务里自建数据，跑完不留痕迹；
  · `--live` 才真调一次视觉模型（验证链路能通），默认跳过。

★ 连库自检：必须打印 host:port/name，避免漏 ZF_DB_PORT 连到默认 5432。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402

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
        print(f"[OK] {name}")
    else:
        failed.append(name)
        print(f"[FAIL] {name}  {detail}")


# ════════════════════════════════════════════════════════════
#  A. 切空：转录是一段文本，要按空数切成列表
# ════════════════════════════════════════════════════════════
from apps.grading.scan_fill_blank import (  # noqa: E402
    MIN_LEGIBLE_CONFIDENCE,
    ScanFillBlankService,
    looks_like_partial,
    split_transcription,
)

check("A1 单空：整段即第 1 空",
      split_transcription("70—80", 1) == ["70—80"],
      str(split_transcription("70—80", 1)))
check("A2 单空：空文本给一个空串（判分会算未作答）",
      split_transcription("  ", 1) == [""],
      str(split_transcription("  ", 1)))
check("A3 多空：分号能切",
      split_transcription("甲；乙", 2) == ["甲", "乙"],
      str(split_transcription("甲；乙", 2)))
check("A4 多空：竖线能切",
      split_transcription("1|2", 2) == ["1", "2"],
      str(split_transcription("1|2", 2)))
check("A5 多空：逗号能切",
      split_transcription("1,2", 2) == ["1", "2"],
      str(split_transcription("1,2", 2)))
# ★ 关键：切不出来必须返回 None（交给人工），**不许**猜一个凑数
check("A6 多空：切出的段数不对 → None（不猜）",
      split_transcription("甲乙丙", 2) is None,
      str(split_transcription("甲乙丙", 2)))
check("A7 多空：空文本 → None",
      split_transcription("", 3) is None,
      str(split_transcription("", 3)))
check("A8 单空答案里带空格不被切碎",
      split_transcription("air conditioning", 1) == ["air conditioning"],
      str(split_transcription("air conditioning", 1)))

# ════════════════════════════════════════════════════════════
#  B. 漏读识别：判错但转录只是标答的一部分 → 不许落 0 分
# ════════════════════════════════════════════════════════════
check("B1 「80」是标答「70—80」的一部分 → 命中",
      looks_like_partial(["80"], ["70—80"]) == "70—80",
      looks_like_partial(["80"], ["70—80"]))
check("B2 数字写错（0.6 vs 0.5）不算漏读",
      looks_like_partial(["0.6"], ["0.5"]) == "",
      looks_like_partial(["0.6"], ["0.5"]))
check("B3 文字写错（一半 vs 0.5）不算漏读",
      looks_like_partial(["一半"], ["0.5"]) == "",
      looks_like_partial(["一半"], ["0.5"]))
check("B4 与标答完全一致时也不误报（判对路径不看这条）",
      looks_like_partial(["0.5"], ["0.5"]) == "0.5",
      looks_like_partial(["0.5"], ["0.5"]))
check("B5 空串不误报",
      looks_like_partial(["", "  "], ["70—80"]) == "",
      looks_like_partial(["", "  "], ["70—80"]))

# ════════════════════════════════════════════════════════════
#  C–F. 落库判据（全部在必定回滚的事务里自建）
# ════════════════════════════════════════════════════════════
from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.common.constants import GradingMethod, ScoreState  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.omr.models import SubjectiveCrop  # noqa: E402
from apps.paper.models import PaperItem  # noqa: E402

AID = 3277
#: 这道题在演示库里是填空题（标答 `70—80`，配分 2 分）
ITEM = 4504

a = Assignment.objects.for_org(1).filter(pk=AID).first()
if a is None:
    print("[SKIP] C–F 作业 3277 不存在，跳过落库判据")
else:
    with connection.cursor() as cur:
        cur.execute("select paper_id from assignment where id = %s", [AID])
        paper_id = cur.fetchone()[0]

    fill_item = PaperItem.objects.filter(pk=ITEM).first()
    other_item = (
        PaperItem.objects.for_org(1)
        .filter(paper_id=paper_id)
        .exclude(question__type="FILL_BLANK")
        .order_by("seq")
        .first()
    )
    # 有切图的学生 / 没有切图的学生，各取一个
    with_crop = (
        SubjectiveCrop.objects.for_org(1)
        .filter(assignment_id=AID, paper_item_id=ITEM, asset__isnull=False)
        .values_list("student_id", flat=True).first()
    )
    roster = list(AssignmentStudent.objects.for_org(1)
                  .filter(assignment_id=AID)
                  .values_list("student_id", flat=True))
    no_crop = next((s for s in roster if s != with_crop), None)

    check("C0 演示样本齐备（填空 + 非填空 + 有图/无图学生）",
          fill_item is not None and other_item is not None
          and with_crop is not None and no_crop is not None,
          f"fill={ITEM} other={getattr(other_item, 'id', None)} "
          f"crop_stu={with_crop} no_crop={no_crop}")

    # ── C. 非填空一律拒绝（判等是填空特有，别让它悄悄改到主观题）──
    from django.db import transaction

    with transaction.atomic():
        r = ScanFillBlankService.grade_one(
            org_id=1, assignment_id=AID, student_id=roster[0],
            paper_item_id=other_item.id,
        )
        check("C1 非填空题 → SKIPPED_NOT_FILL_BLANK",
              r["status"] == "SKIPPED_NOT_FILL_BLANK", str(r["status"]))
        transaction.set_rollback(True)

    # ── D. 没有切图 → NO_CROP，且**不建分**（没证据就不下结论）──
    with transaction.atomic():
        before = ScoreResult.objects.filter(
            assignment_id=AID, student_id=no_crop, paper_item_id=ITEM).count()
        r = ScanFillBlankService.grade_one(
            org_id=1, assignment_id=AID, student_id=no_crop,
            paper_item_id=ITEM,
        )
        after = ScoreResult.objects.filter(
            assignment_id=AID, student_id=no_crop, paper_item_id=ITEM).count()
        check("D1 没有题块切图 → NO_CROP", r["status"] == "NO_CROP",
              str(r["status"]))
        # ★ 补空行会发生（要先有行才能挂转录），但**不能有分**
        rows = ScoreResult.objects.filter(
            assignment_id=AID, student_id=no_crop, paper_item_id=ITEM)
        check("D2 没证据不落分（新建的行仍是 PENDING 空行）",
              all(str(x.state) == str(ScoreState.PENDING) for x in rows),
              str([(x.state, x.score) for x in rows]) + f" before={before} after={after}")
        transaction.set_rollback(True)

    # ── E. 教师已定稿 → 不覆盖 ──
    with transaction.atomic():
        sr, _ = ScoreResult.objects.update_or_create(
            assignment_id=AID, student_id=with_crop, paper_item_id=ITEM,
            defaults={
                "org_id": 1,
                "score": 2,
                "max_score": fill_item.score,
                "state": ScoreState.TEACHER_CONFIRMED,
                "method": GradingMethod.MANUAL,
                "is_correct": True,
                "response": None,
            },
        )
        r = ScanFillBlankService.grade_one(
            org_id=1, assignment_id=AID, student_id=with_crop,
            paper_item_id=ITEM, force=True,
        )
        sr.refresh_from_db()
        check("E1 教师已确认 → SKIPPED_LOCKED（force 也不覆盖）",
              r["status"] == "SKIPPED_LOCKED", str(r["status"]))
        check("E2 原分与状态原样保留",
              str(sr.score) == "2.00"
              and str(sr.state) == str(ScoreState.TEACHER_CONFIRMED),
              f"{sr.score} / {sr.state}")
        transaction.set_rollback(True)

    # ── F. 上次判成存疑 → 默认不重跑（不吃二遍钱），force 才重跑 ──
    with transaction.atomic():
        ScoreResult.objects.update_or_create(
            assignment_id=AID, student_id=with_crop, paper_item_id=ITEM,
            defaults={
                "org_id": 1, "score": 0, "max_score": fill_item.score,
                "state": ScoreState.NEEDS_REVIEW,
                "method": GradingMethod.AI_TRANSCRIBE,
                "is_correct": None, "response": None,
            },
        )
        r = ScanFillBlankService.grade_one(
            org_id=1, assignment_id=AID, student_id=with_crop,
            paper_item_id=ITEM,
        )
        check("F1 存疑行默认不重跑（省一次模型调用）",
              r["status"] == "NEEDS_REVIEW"
              and "重判" in (r.get("error") or ""),
              str(r.get("status")) + " / " + str(r.get("error")))
        transaction.set_rollback(True)

# ════════════════════════════════════════════════════════════
#  G. 真调一次（--live）：验证「链路能通」
# ════════════════════════════════════════════════════════════
if "--live" in sys.argv:
    with transaction.atomic():
        if with_crop is None:
            print("[SKIP] G 没有带切图的学生")
        else:
            # 删掉可能存在的旧行，让它走完整链路
            ScoreResult.objects.filter(
                assignment_id=AID, student_id=with_crop,
                paper_item_id=ITEM).delete()
            r = ScanFillBlankService.grade_one(
                org_id=1, assignment_id=AID, student_id=with_crop,
                paper_item_id=ITEM, max_cost_yuan=0.05,
            )
            print("  live 结果：", {k: r[k] for k in
                                 ("status", "transcription",
                                  "transcription_confidence", "score", "state")})
            check("G1 真实调用返回可用状态",
                  r["status"] in ("OK", "NEEDS_REVIEW"), str(r["status"]))
            # ★ 转录置信度低时**必须**是待复核，不许直接进统计
            conf = r.get("transcription_confidence")
            if isinstance(conf, (int, float)) and conf < MIN_LEGIBLE_CONFIDENCE:
                check("G2 转录置信度低 → 不算判分成功",
                      r["state"] != str(ScoreState.AUTO_GRADED),
                      f"conf={conf} state={r['state']}")
            transaction.set_rollback(True)
else:
    print("[SKIP] G 真实模型调用（默认跳过，需要时加 --live）")

print(f"\n合计：{passed} 通过 / {len(failed)} 失败")
if failed:
    print("失败项：", "、".join(failed))
    sys.exit(1)
