# -*- coding: utf-8 -*-
"""填空判等（P0-1）演示造数：在作业3277造一条存疑填空评分记录。

幂等：按固定 (assignment, paper_item, student) 先清旧再建，可重复跑。
落库不回滚（截图需持久），但只动这一条演示记录，不碰其他数据。
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1", "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou", "ZF_DB_USER": "zhifou", "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

_db = settings.DATABASES["default"]
print(f"连库自检 {_db['HOST']}:{_db['PORT']}/{_db['NAME']}")
assert str(_db["PORT"]) == "15433", "端口不是 15433，拒绝继续"

from apps.grading.models import ScoreResult  # noqa: E402
from apps.response.models import Response  # noqa: E402

ASSIGNMENT_ID = 3277
PAPER_ITEM_ID = 4504   # 第31题「碳素结构钢约占钢总产量___%」，答案 70~80
STUDENT_ID = 608       # 陈佑磊（阅卷页默认第一个学生，无需翻页）
STUDENT_ANSWER = "70—80"  # 破折号变体：语义等价于 70~80，规则拿不准 → 适合演示判等

# ★ 幂等：先清掉这条演示记录（按精确三元组，绝不按名字批量删）
#   同时清掉上一版给 603/4505 造的记录，避免残留。
for pid, sid in ((PAPER_ITEM_ID, STUDENT_ID), (4505, 603)):
    old = ScoreResult.objects.filter(
        assignment_id=ASSIGNMENT_ID, paper_item_id=pid, student_id=sid)
    print(f"清理旧演示评分 item={pid} stu={sid}: {old.count()} 条")
    old._raw_delete(old.db)
    old_resp = Response.objects.filter(
        assignment_id=ASSIGNMENT_ID, paper_item_id=pid,
        student_id=sid, superseded_by__isnull=True)
    print(f"清理旧演示作答 item={pid} stu={sid}: {old_resp.count()} 条")
    old_resp.delete()

resp = Response.objects.create(
    org_id=1, assignment_id=ASSIGNMENT_ID, student_id=STUDENT_ID,
    paper_item_id=PAPER_ITEM_ID, source="SCAN_UPLOAD",
    answer_raw=STUDENT_ANSWER, answer_normalized="",
    answer_json={"blanks": [STUDENT_ANSWER]},
)
sr = ScoreResult.objects.create(
    org_id=1, assignment_id=ASSIGNMENT_ID, student_id=STUDENT_ID,
    paper_item_id=PAPER_ITEM_ID, response=resp,
    score=Decimal("0"), max_score=Decimal("2"),  # 与卷面题配分 2.00 一致
    is_correct=None,            # ★ 存疑：机器没给确定结论
    method="AUTO_FUZZY",
    state="AUTO_GRADED",
    confidence=0.8,
    score_points={"ratio": "0.5"},
)
print(f"演示记录 score_result={sr.id} response={resp.id} "
      f"is_correct={sr.is_correct} state={sr.state}")
print("完成：打开作业3277 阅卷 → 默认第31题填空题 → 首位学生陈佑磊，应看到「AI 判等」按钮")
