#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""阅卷页反馈的**只读**诊断（2026-11-22）。

只查不改：把「按钮上的数字为什么是 0」「AI 批改框里为什么没有后台批改的记录」
「待复核率为什么这么高」这三件事的**数据事实**打出来。

用法：
    python scripts/diagnose_grading_ui.py                # 取最近一个有 AI 填空批改的任务
    python scripts/diagnose_grading_ui.py --assignment 1234
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
# ★ 漏了 ZF_DB_PORT 会连到 5432 上另一个同名库，能查能写、一字不报
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from apps.grading.models import ScoreResult  # noqa: E402


def bucket_reason(sp) -> str:
    """把 score_points 里的复核原因归成 4 类（与 scan_fill_blank 的四道闸门对应）。"""
    sp = sp if isinstance(sp, dict) else {}
    reason = str(sp.get("ai_review_reason") or "")
    code = str(sp.get("result_code") or "")
    if "看不清" in reason or code == "AI_UNREADABLE":
        return "① 转录不可读/置信度低"
    if "切不出对应的空数" in reason or "空的个数对不上" in reason:
        return "② 空数与标答对不上"
    if "疑似漏读" in reason or "部分" in reason:
        return "③ 判错且疑似漏读"
    if "语义" in reason or code == "AI_EQUIV":
        return "④ 规则拿不准（AI 判等价）"
    return f"⑤ 其它：{reason[:40] or code or '(无)'}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--assignment", type=int, default=0)
    args = ap.parse_args()

    from apps.assignment.models import Assignment

    aid = args.assignment
    if not aid:
        row = (
            ScoreResult.objects.filter(method="AI_TRANSCRIBE")
            .order_by("-id").values_list("assignment_id", flat=True).first()
        )
        if not row:
            print("库里还没有 AI_TRANSCRIBE 的评分记录")
            return 0
        aid = int(row)
    a = Assignment.objects.filter(pk=aid).only("id", "title", "paper_id").first()
    print(f"\n任务 {aid}  {getattr(a, 'title', '?')}")

    qs = ScoreResult.objects.filter(assignment_id=aid)
    print(f"评分记录总数 {qs.count()}")

    print("\n── 按 (method, state) ──")
    cnt = Counter(qs.values_list("method", "state"))
    for (m, st), n in sorted(cnt.items(), key=lambda x: -x[1]):
        print(f"  {m:<16} {st:<18} {n}")

    print("\n── AI 填空批改的复核率 ──")
    ai = qs.filter(method="AI_TRANSCRIBE")
    ai_total = ai.count()
    ai_review = ai.filter(state="NEEDS_REVIEW").count()
    if ai_total:
        print(f"  AI_TRANSCRIBE 共 {ai_total} 份，NEEDS_REVIEW {ai_review} 份，"
              f"复核率 {ai_review / ai_total:.0%}")
        print("  复核原因分布：")
        reasons = Counter(bucket_reason(sp) for sp in
                          ai.filter(state="NEEDS_REVIEW").values_list("score_points", flat=True))
        for r, n in reasons.most_common():
            print(f"    {r:<28} {n}")
        # 抽样看原始字段，避免「归错类」把结论带偏
        print("  抽样 3 条（转录文本 / 置信度 / 原因）：")
        for r in ai.filter(state="NEEDS_REVIEW").order_by("-id")[:3]:
            sp = r.score_points if isinstance(r.score_points, dict) else {}
            print(f"    id={r.id} item={r.paper_item_id} conf={r.confidence} "
                  f"text={str(sp.get('transcription'))[:30]!r} "
                  f"note={str(sp.get('note'))[:40]!r}")

    print("\n── 客观题自动批改（AUTO_GRADED / NEEDS_REVIEW）──")
    obj = qs.exclude(method__in=["AI_TRANSCRIBE", "AI_SUBJECTIVE"])
    obj_auto = obj.filter(state="AUTO_GRADED").count()
    obj_review = obj.filter(state="NEEDS_REVIEW").count()
    print(f"  规则判分共 {obj.count()} 份：AUTO_GRADED {obj_auto}，"
          f"NEEDS_REVIEW {obj_review}")

    print("\n── 前端两个数字的来源（getProgress / roster）──")
    try:
        from apps.grading.selectors import GradingSelector

        p = GradingSelector.progress(1, aid)
        print(f"  progress.by_state = {p.get('by_state')}")
        print(f"  progress.done={p.get('done')} needs_review={p.get('needs_review')} "
              f"pending_auto={p.get('pending_auto')} pending_manual={p.get('pending_manual')}")
        print(f"  ★ 前端「已自动批改 N 题」= by_state.AUTO_GRADED = "
              f"{(p.get('by_state') or {}).get('AUTO_GRADED', 0)}")
        ro = GradingSelector.roster(1, aid)
        print(f"  roster.counts = {ro.get('counts')}")
        states = Counter(r["grading_state"] for r in ro.get("items") or [])
        print(f"  roster 各状态人数 = {dict(states)}")
    except Exception as e:  # noqa: BLE001
        print(f"  读 selector 失败：{type(e).__name__}: {e}")

    print("\n── 后台批改任务（TaskRun）──")
    try:
        from apps.common.models import TaskRun

        runs = (TaskRun.objects.filter(kind__icontains="FILL")
                .order_by("-id")[:5])
        if not runs:
            runs = TaskRun.objects.order_by("-id")[:5]
        for t in runs:
            print(f"  id={t.id} kind={getattr(t, 'kind', '?')} status={t.status} "
                  f"{getattr(t, 'done', '?')}/{getattr(t, 'total', '?')} result={t.result}")
    except Exception as e:  # noqa: BLE001
        print(f"  读 TaskRun 失败：{type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
