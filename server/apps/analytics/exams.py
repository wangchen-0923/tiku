"""班级历次作业的成绩视图（学情页的考试条 + 「需要关注」）。

★★ 为什么**不读** `StudentTotalScore`：

  它是派生表（`ResponseService.recalc_total` 写），本地实测 **0 行**
  —— 演示数据是脚本直接写 `ScoreResult` 的，没走批改链路。
  读它的话整条考试条全空，而且**不报任何错**：老师看到「这个班没有成绩」，
  实际上有 696 条评分记录躺在库里。

  所以这里从 `ScoreResult`（真相）**现算**，一次聚合覆盖整个班：
  45 人 × 12 份 = 540 行，一次 `values(assignment, student).annotate(Sum)`
  就够，实测 12 份串行 174ms —— 合并后更快。

★★ 两个口径写死在这里（不在前端算）：

  涨跌基准  = **上一次有成绩的考试**，不是上一场。
              中间某场只录了一半或没录，按「上一场」算会让所有涨跌变灰。
  得分率    = 均分 / 卷面总分。
              不同卷子满分不同（100 / 18 / 30），比原始分没有意义。
"""

from __future__ import annotations

from typing import Any

#: 「需要关注」三条规则的阈值。集中在这里，前端只负责展示。
WATCH_DROP_STREAK = 5      # 连续两次退步，累计 ≥5 名
WATCH_FAIL_TIMES = 2       # 最近三次里 ≥2 次不及格
WATCH_RISE = 5             # 上一次进步 ≥5 名


def classroom_exams(
    org_id: int,
    classroom_id: int,
    *,
    current_assignment_id: int | None = None,
    watch_limit: int = 6,
) -> dict[str, Any]:
    """班级历次作业：每份的均分/得分率/涨跌，以及「需要关注」的名单。

    返回：
      ```
      {
        "classroom_id": 257,
        "exams": [ {...}, ... ],       # 按时间正序
        "watch": [ {...}, ... ],       # 最多 watch_limit 条
        "basis": "ScoreResult 现算",
      }
      ```
    """
    from django.db.models import Sum

    from apps.assignment.models import Assignment
    from apps.common.constants import SCORE_FINAL_STATES
    from apps.grading.models import ScoreResult

    exams = list(
        Assignment.objects.for_org(org_id)
        .filter(classroom_id=classroom_id, status="PUBLISHED")
        .select_related("paper")
        .order_by("published_at", "id")
    )
    if not exams:
        return {"classroom_id": classroom_id, "exams": [], "watch": [],
                "basis": "ScoreResult 现算"}

    ids = [a.id for a in exams]
    by_aid = {a.id: a for a in exams}

    rows = list(
        ScoreResult.objects.for_org(org_id)
        .filter(assignment_id__in=ids,
                state__in=list(SCORE_FINAL_STATES))
        .values("assignment_id", "student_id")
        .annotate(tot=Sum("score"))
    )

    # assignment → {student_id: 得分}
    per_exam: dict[int, dict[int, float]] = {aid: {} for aid in ids}
    for r in rows:
        per_exam[int(r["assignment_id"])][int(r["student_id"])] = float(
            r["tot"] or 0)

    out: list[dict[str, Any]] = []
    prev_rate: float | None = None
    for a in exams:
        full = float(a.paper.total_score or 0) if a.paper_id else 0.0
        scores = per_exam.get(a.id) or {}
        answered = len(scores)
        mean = (sum(scores.values()) / answered) if answered else None
        rate = (mean / full) if (mean is not None and full > 0) else None
        delta = (
            round(rate - prev_rate, 4)
            if (rate is not None and prev_rate is not None) else None
        )
        out.append({
            "assignment_id": a.id,
            "title": a.title or "",
            "date": (a.published_at.date().isoformat()
                     if a.published_at else ""),
            "total_score": round(full, 2),
            "mean": round(mean, 2) if mean is not None else None,
            "mean_rate": round(rate, 4) if rate is not None else None,
            # 「与上一次**有成绩**的考试比」——没成绩的那场不参与基准
            "delta_rate": delta,
            "answered": answered,
            "is_current": a.id == current_assignment_id,
        })
        if rate is not None:
            prev_rate = rate

    watch = _watch(
        org_id=org_id,
        exams=out,
        per_exam=per_exam,
        by_aid=by_aid,
        limit=watch_limit,
    )
    return {
        "classroom_id": classroom_id,
        "exams": out,
        "watch": watch,
        "basis": "ScoreResult 现算",
    }


def _watch(
    *,
    org_id: int,
    exams: list[dict[str, Any]],
    per_exam: dict[int, dict[int, float]],
    by_aid: dict[int, Any],
    limit: int,
) -> list[dict[str, Any]]:
    """「需要关注」——三条克制规则的实现。

    ★★ 三条规则都要求**连续**，单次波动一律不报：
      · 连续两次退步且累计 ≥5 名 —— 一次考砸可能是题难
      · 最近三次里 ≥2 次不及格 —— 「这次不及格」不构成结论
      · 上一次进步 ≥5 名 —— 也要报，否则这份名单会变成「差生名单」

    ★ 名次**在这里现算**，不读 `StudentTotalScore.rank_in_class`
      （那张表是空的，而且注释写明「只存不默认展示」）。
    """
    from apps.accounts.models import User

    # 只保留有成绩的场次，按时间正序
    valid = [e for e in exams if e["answered"] > 0]
    if len(valid) < 2:
        return []

    # 每场算名次（同分同名次）
    ranks: dict[int, dict[int, int]] = {}
    for e in valid:
        scores = per_exam[e["assignment_id"]]
        ordered = sorted(scores.items(), key=lambda kv: -kv[1])
        rk: dict[int, int] = {}
        last_score: float | None = None
        last_rank = 0
        for i, (sid, sc) in enumerate(ordered, 1):
            if last_score is not None and sc == last_score:
                rk[sid] = last_rank
            else:
                rk[sid] = i
                last_rank = i
                last_score = sc
        ranks[e["assignment_id"]] = rk

    # 每个学生在**有成绩**的场次上的序列
    series: dict[int, list[tuple[int, float, int]]] = {}
    for e in valid:
        aid = e["assignment_id"]
        full = e["total_score"] or 0
        for sid, sc in per_exam[aid].items():
            rate = (sc / full) if full > 0 else 0.0
            series.setdefault(sid, []).append((aid, rate, ranks[aid][sid]))

    hits: list[dict[str, Any]] = []
    for sid, seq in series.items():
        if len(seq) < 2:
            continue
        aid_last, rate_last, rank_last = seq[-1]
        pass_ratio = float(by_aid[aid_last].pass_ratio or 0.6)

        # ① 连续两次退步，累计 ≥5 名（名次数值越大越靠后）
        if len(seq) >= 3:
            r1, r2, r3 = seq[-3][2], seq[-2][2], seq[-1][2]
            # ★ 名次数值**变大**才是退步（第 1 名 → 第 9 名 = 1 → 9）。
            #   第一版写成 `r3 < r2 < r1`，方向反了 —— 进步的人被报成退步，
            #   退步的人一个都不报。验收脚本的「三连退」用例当场抓到。
            if r3 > r2 > r1 and (r3 - r1) >= WATCH_DROP_STREAK:
                hits.append({
                    "student_id": sid, "reason": "DROP_STREAK",
                    "reason_label": f"连续两次退步，累计 {r3 - r1} 名",
                    "detail": f"第 {r1} → {r2} → {r3} 名",
                    "value": r3 - r1,
                })
                continue

        # ② 最近三次里 ≥2 次不及格
        tail = seq[-3:]
        fails = [t for t in tail if t[1] < pass_ratio]
        if len(tail) >= 2 and len(fails) >= WATCH_FAIL_TIMES:
            hits.append({
                "student_id": sid, "reason": "FAIL_TWICE",
                "reason_label": f"最近 {len(tail)} 次里 {len(fails)} 次不及格",
                "detail": " · ".join(f"{t[1] * 100:.0f}%" for t in fails),
                "value": -len(fails),
            })
            continue

        # ③ 上一次进步 ≥5 名
        prev_rank = seq[-2][2]
        if (prev_rank - rank_last) >= WATCH_RISE:
            hits.append({
                "student_id": sid, "reason": "RISE",
                "reason_label": f"进步 {prev_rank - rank_last} 名",
                "detail": f"第 {prev_rank} → {rank_last} 名",
                "value": prev_rank - rank_last,
            })

    if not hits:
        return []

    names = dict(
        User.objects.filter(id__in=[h["student_id"] for h in hits])
        .values_list("id", "real_name")
    )
    for h in hits:
        h["student_name"] = names.get(h["student_id"], f"#{h['student_id']}")
    # 退步优先、幅度大的优先
    order = {"DROP_STREAK": 0, "FAIL_TWICE": 1, "RISE": 2}
    hits.sort(key=lambda h: (order.get(h["reason"], 9), h["value"]))
    return hits[:limit]
