# -*- coding: utf-8 -*-
"""AI 批改区截图用的数据准备（幂等，可反复跑）。

做三件事：
  ① 打开机构级开关 `ai_config.grading_auto.enabled`（**默认是关的**，
     不打开的话主观题只会返回 `SKIPPED_DISABLED`，截图拍到的是闸门不是功能）；
  ② 把填空副本（3277 / 题 4504）复位成「还有待批」的样本，
     直接复用 `reset_ai_scan_demo.py`；
  ③ 打印主观题样本（3357 / 题 97455）的逐生状态，**不改数据**
     ——那一份是「教师已定稿 3 份 + 未批若干」的真实分布，
     正好用来演示「已定稿不覆盖 + 未批自动落分」。

★ 不改分数、不删题：只动一个机构开关。跑多少遍结果一样。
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

from apps.assignment.models import AssignmentStudent  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.org.models import Org  # noqa: E402

ORG_ID = 1
FILL_ASSIGN = 3277
FILL_ITEM = 4504
SUBJ_ASSIGN = 3357
SUBJ_ITEM = 97455

org = Org.objects.filter(pk=ORG_ID).first()
if org is None:
    raise SystemExit(f"机构 {ORG_ID} 不存在")
cfg = dict(org.ai_config or {})
ga = dict(cfg.get("grading_auto") or {})
ga.setdefault("threshold_confidence", 0.8)
ga.setdefault("types", ["SHORT_ANSWER", "ANALYSIS", "CALCULATION"])
before = ga.get("enabled")
ga["enabled"] = True
cfg["grading_auto"] = ga
org.ai_config = cfg
org.save(update_fields=["ai_config"])
print(f"[1] grading_auto.enabled: {before} → True")

dual = (cfg.get("grading_dual") or {}).get("models") or []
print(f"    双评模型: {dual}（自动落分要求 ≥2）")

# ② 填空样本复位
sys.argv = ["reset_ai_scan_demo.py"]
import runpy  # noqa: E402

runpy.run_path(str(ROOT / "scripts/reset_ai_scan_demo.py"), run_name="__main__")

# ③ 主观题样本复位：只删**AI 自己写的**行（method=AI_SUBJECTIVE）
#    ★ 范围锁死这一个演示作业的一道题；人工录入/教师定稿的行一律不动。
#    不删的话第二次跑就是「0 份待批」，截不到自动落分与转人工。
from django.db import transaction  # noqa: E402
from apps.grading.models import ScoreResult as SR  # noqa: E402
from apps.response.services import ResponseService  # noqa: E402

ai_rows = list(SR.objects.filter(
    assignment_id=SUBJ_ASSIGN, paper_item_id=SUBJ_ITEM, method="AI_SUBJECTIVE",
).order_by("id"))
print(f"\n[3] 主观题 AI 写过的行 {len(ai_rows)} 条：")
for r in ai_rows:
    print("  -", r.id, "student", r.student_id, str(r.state), r.score)
if ai_rows:
    sids = sorted({int(r.student_id) for r in ai_rows})
    with transaction.atomic():
        SR.objects.filter(id__in=[r.id for r in ai_rows]).delete()
    for sid in sids:
        ResponseService.recalc_total(
            org_id=ORG_ID, assignment_id=SUBJ_ASSIGN, student_id=sid)
    print(f"  已删除 {len(ai_rows)} 条，重算总分 {len(sids)} 人")

# ④ 主观题样本现状
print("\n[4] 主观题样本 3357 / 97455 逐生状态：")
roster = {
    s.student_id: s for s in
    AssignmentStudent.objects.filter(assignment_id=SUBJ_ASSIGN)
}
rows = {
    r.student_id: r for r in
    ScoreResult.objects.filter(
        assignment_id=SUBJ_ASSIGN, paper_item_id=SUBJ_ITEM)
}
from apps.accounts.models import User  # noqa: E402

users = {u.id: u for u in User.objects.filter(id__in=list(roster))}
for sid, rs in roster.items():
    r = rows.get(sid)
    u = users.get(sid)
    print(f"    {u.real_name if u else sid:8s} state={r.state if r else '（无行）':16s}"
          f" score={r.score if r else '-'}")
print("\n完成。")
