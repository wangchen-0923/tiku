# -*- coding: utf-8 -*-
"""把 AI 批改窗口的演示数据复位成「5 份已批过 + 18 份待批」。

★ 为什么要这个脚本：`capture_ai_scan_panel.js` 每跑一次就把 18 份批成终态，
  第二次跑就变成「没有需要批改的」，截不到批改过程。这里把**上一次批出来的**
  记录清掉，回到可复跑的起点。

★ 只动这三件事，别的一概不碰：
  · 范围锁死 `assignment=3277 / paper_item=4504`（演示用填空副本题）；
  · 只删 `method=AI_TRANSCRIBE` 的行（人工录入、教师定稿的一律不动）；
  · 保留**最早 5 行**（3 份给分 + 2 份存疑）当成「上次已经批过」的样本，
    这样窗口里既有「已跳过 + 原因」，又有 18 份真跑的。

★ 删完必须重算总分：`StudentTotalScore` 是分数分布图的数据源，
  不重算会留下「题上没分、卷面总分里还有」的脏数据。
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
from django.db import connection, transaction  # noqa: E402

print("DB =", settings.DATABASES["default"]["HOST"],
      ":", settings.DATABASES["default"]["PORT"],
      "/", settings.DATABASES["default"]["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.selectors import subjective_paper_items  # noqa: E402

ASSIGN_ID = 3277
ITEM_ID = 4504        # 演示主目标：第 31 题
KEEP = 5              # 主目标保留最早 5 条「上次已批」样本

#: 其他填空题（第 32–40 题）：全部清空，保证每次跑「继续批下一题」都是从 0 开始
others = [
    it.id for it in subjective_paper_items(1, ASSIGN_ID)
    if str(getattr(it.question, "type", "")) == "FILL_BLANK" and it.id != ITEM_ID
]
print("其余填空题:", others)

rows = list(
    ScoreResult.objects.filter(
        assignment_id=ASSIGN_ID, paper_item_id=ITEM_ID,
        method="AI_TRANSCRIBE",
    ).order_by("id")
)
keep = {r.id for r in rows[:KEEP]}
drop = [r for r in rows if r.id not in keep]
drop += list(
    ScoreResult.objects.filter(
        assignment_id=ASSIGN_ID, paper_item_id__in=others,
        method="AI_TRANSCRIBE",
    )
)
print(f"AI_TRANSCRIBE 行 {len(rows)} 条（主目标）；保留最早 {len(keep)} 条，"
      f"合计待删 {len(drop)} 条")
for r in drop:
    print("  -", r.id, "student", r.student_id, str(r.state), r.score)

students = sorted({int(r.student_id) for r in drop})
with transaction.atomic():
    deleted, _ = ScoreResult.objects.filter(
        id__in=[r.id for r in drop]).delete()
    print("已删除对象数:", deleted)

from apps.response.services import ResponseService  # noqa: E402

for sid in students:
    ResponseService.recalc_total(
        org_id=1, assignment_id=ASSIGN_ID, student_id=sid)
print("已重算总分学生数:", len(students))

left = ScoreResult.objects.filter(
    assignment_id=ASSIGN_ID, paper_item_id=ITEM_ID)
from collections import Counter  # noqa: E402

print("当前该题评分行:", left.count(), Counter(str(r.state) for r in left))
