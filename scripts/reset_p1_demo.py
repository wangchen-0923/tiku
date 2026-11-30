# -*- coding: utf-8 -*-
"""把 P1 演示作业恢复到「只批过 3 个人」的干净起点。

★ 为什么需要它：截图脚本会真的点「采纳建议 / 只保存 / 取建议」，
  每一次都会落下评分行、`ai_suggest`、`ai_adopted`。多跑几轮之后，
  「8 份里 3 份已批」就变成「8 份里 7 份已批」，第 01 张截图的
  左栏计数和「未批」叙事全都对不上，验收基线就废了。

★ 只动本脚本能确定属于演示产物的行：作业按固定标题定位、名册按
  `prepare_p1_demo.py` 同一套排序取前 8 人、只删这 8 人 × 这 2 道题
  的评分记录。**不按学生姓名/学号模糊匹配，不连坐其它作业。**

★ 幂等：重复跑结果一样（删完再删还是 0 行）。
"""
from __future__ import annotations

import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1",
    "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou",
    "ZF_DB_USER": "zhifou",
    "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

_db = settings.DATABASES["default"]
print(f"连库自检 {_db['HOST']}:{_db['PORT']}/{_db['NAME']}")
assert str(_db["PORT"]) == "15433", "端口不是 15433，拒绝继续（会连到别的库）"

from apps.assignment.models import Assignment  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.org.models import ClassroomStudent  # noqa: E402

ORG_ID = 1
CLASSROOM_ID = 257
STUDENT_LIMIT = 8
ASSIGNMENT_TITLE = "演示作业·P1·主观题建议与聚类"

#: 与 `prepare_p1_demo.py` 的 `Q1_SCORES` 保持一致 —— 这些人是「本来就批过」的
KEEP_SCORED_IDX = {1, 2, 5}


def main() -> None:
    assignment = Assignment.objects.filter(
        org_id=ORG_ID, title=ASSIGNMENT_TITLE).first()
    if assignment is None:
        print("演示作业不存在，无需清理（先跑 prepare_p1_demo.py）")
        return

    roster = list(
        ClassroomStudent.objects.filter(
            org_id=ORG_ID, classroom_id=CLASSROOM_ID, status="ACTIVE"
        ).order_by("student_no")[:STUDENT_LIMIT]
    )
    keep_ids = {roster[i].student_id for i in KEEP_SCORED_IDX}
    all_ids = [r.student_id for r in roster]

    qs = ScoreResult.objects.for_org(ORG_ID).filter(
        assignment_id=assignment.id, student_id__in=all_ids)
    total = qs.count()
    drop = qs.exclude(student_id__in=keep_ids)
    drop_rows = list(drop.values_list("student_id", "paper_item_id", "state"))
    deleted, _ = drop.delete()

    print(f"作业 {assignment.id} · 评分行共计 {total} 行")
    print(f"保留（已人工录分）学生 {sorted(keep_ids)}")
    print(f"删除 {len(drop_rows)} 行：{drop_rows}")
    print(f"delete() 影响对象数 {deleted}")
    print(f"清理后剩余 {ScoreResult.objects.for_org(ORG_ID).filter(assignment_id=assignment.id).count()} 行")


if __name__ == "__main__":
    main()
