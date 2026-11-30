"""学情摘要 · 把已算好的统计压成「3 条结论 + 3 条建议」。

★★ 三条硬约束：

  1. **不参与判分**。本模块只读统计，不回写分数、不改正掌握度，
     也不影响组卷。返回值里带 `disclaimer` 明说这一点。
  2. **每条结论都带依据**（`basis` 给出具体数字与来源），
     避免出现「整体表现一般」这类无法核对的话。
  3. **不假装是 AI**。`source` 取 `STATS`（规则汇总）或 `AI`；
     未启用 AI 时显式返回 `ai_status=DISABLED`，不静默伪装。

规则版的意义在于：没有 AI 额度时，教师仍然拿得到可核对的结论；
有 AI 时，同样的统计会成为模型输入，结论可续写但不会改口径。
"""

from __future__ import annotations

from typing import Any

from django.db.models import Avg, Sum

#: 规则汇总（可核对）
SOURCE_STATS = "STATS"
#: 模型生成（需显式启用）
SOURCE_AI = "AI"

AI_STATUS_DISABLED = "DISABLED"
AI_STATUS_READY = "READY"


def build_summary(*, org_id: int, assignment_id: int) -> dict[str, Any]:
    """生成学情摘要。无数据时返回 `conclusions=[]`，不编内容。"""
    from apps.assignment.models import Assignment, AssignmentStudent
    from apps.analytics.models import ItemStat, QuestionErrorStat
    from apps.analytics.option_reasons import collect_option_reasons
    from apps.common.config import get_config
    from apps.response.models import StudentTotalScore

    a = (
        Assignment.objects.for_org(org_id)
        .filter(pk=assignment_id)
        .select_related("paper")
        .only("id", "title", "paper__total_score")
        .first()
    )
    if a is None:
        raise ValueError(f"任务 {assignment_id} 不存在或不属于本机构")

    full_score = float(getattr(a.paper, "total_score", 0) or 0)
    totals = StudentTotalScore.objects.for_org(org_id).filter(
        assignment_id=assignment_id)
    agg = totals.aggregate(s=Sum("total_score"), n=Avg("total_score"))
    graded = totals.count()
    roster = AssignmentStudent.objects.filter(assignment_id=assignment_id).count()
    avg = float(agg["s"] or 0) / graded if graded else 0.0
    rate = (avg / full_score) if full_score else 0.0

    items = list(
        ItemStat.objects.for_org(org_id)
        .filter(assignment_id=assignment_id)
        .select_related("paper_item")
        .order_by("paper_item__seq")
    )
    elapsed = [
        int(r.avg_elapsed_ms or 0) for r in items if int(r.avg_elapsed_ms or 0) > 0
    ]
    avg_elapsed_s = round(sum(elapsed) / len(elapsed) / 1000, 1) if elapsed else 0.0

    blanks = list(
        QuestionErrorStat.objects.for_org(org_id)
        .filter(assignment_id=assignment_id)
        .select_related("question")
        .order_by("-blank_rate")[:3]
    )
    reasons = collect_option_reasons(org_id=org_id, assignment_id=assignment_id)

    conclusions: list[dict[str, str]] = []
    suggestions: list[dict[str, str]] = []

    if graded:
        conclusions.append({
            "text": (
                f"本次已批改 {graded} 人，平均 {avg:.1f} 分"
                f"（满分 {full_score:.0f}，得分率 {rate:.0%}）"
            ),
            "basis": "StudentTotalScore 汇总",
        })
        if rate < 0.6:
            suggestions.append({
                "text": "整体得分率低于 60%，建议先做一次共性讲评再推进新内容",
                "basis": f"得分率 {rate:.0%} < 60%",
            })
        elif rate >= 0.85:
            suggestions.append({
                "text": "整体得分率高于 85%，可提高下一轮练习的难度档",
                "basis": f"得分率 {rate:.0%} ≥ 85%",
            })
        if roster and graded < roster:
            conclusions.append({
                "text": f"名册 {roster} 人，已批改 {graded} 人，尚有 {roster - graded} 人未完成",
                "basis": "AssignmentStudent 名册与 StudentTotalScore 之差",
            })
            # ★ 这里原来写成 `append({...} % (roster - graded))` ——
            #   `%` 作用在 **dict** 上而不是字符串上，于是只要
            #   「名册有人没批完」（下发后的常态）这句一执行就
            #   `TypeError: unsupported operand type(s) for %: 'dict' and 'int'`，
            #   整张学情摘要 500。改成 f-string，不再有格式化运算符参与。
            suggestions.append({
                "text": (
                    f"对未完成的 {roster - graded} 人下发针对性练习，"
                    f"避免缺口累积"
                ),
                "basis": f"未完成 {roster - graded} 人",
            })

    hard = [r for r in items if r.p is not None and float(r.p) < 0.4]
    if hard:
        seqs = "、".join(str(r.paper_item.seq) for r in hard[:5])
        conclusions.append({
            "text": f"有 {len(hard)} 道题难度值低于 0.4（卷面题号：{seqs}）",
            "basis": "ItemStat.p（得分率）",
        })
        suggestions.append({
            "text": f"优先讲评第 {seqs} 题，或把它们纳入下一轮个性化练习的目标题",
            "basis": "ItemStat.p < 0.4",
        })

    if blanks and float(blanks[0].blank_rate or 0) > 0.2:
        b = blanks[0]
        suggestions.append({
            "text": (
                f"第 {getattr(b, 'seq', '')} 题空白率 "
                f"{float(b.blank_rate):.0%}，建议检查是否时间不足或题干歧义"
            ),
            "basis": "QuestionErrorStat.blank_rate > 20%",
        })

    if reasons["status"] == "OK" and reasons["totals"]:
        top = reasons["totals"][0]
        conclusions.append({
            "text": (
                f"错因依据最集中的是「{top['reason']}」，"
                f"涉及 {top['count']} 次错选"
            ),
            "basis": (
                f"干扰项标注（已标注 {reasons['annotated_labels']}/"
                f"{reasons['wrong_labels']} 个错选项）"
            ),
        })
    elif reasons["status"] == "NO_ANNOTATION":
        conclusions.append({
            "text": "错因暂无法推断：有错选但干扰项未标注典型错因",
            "basis": reasons["message"],
        })

    if avg_elapsed_s:
        conclusions.append({
            "text": f"逐题平均用时约 {avg_elapsed_s} 秒",
            "basis": "ItemStat.avg_elapsed_ms",
        })

    ai_enabled = bool(get_config("analytics.summary.ai_enabled", org=org_id))
    return {
        "assignment_id": assignment_id,
        "title": a.title,
        "source": SOURCE_AI if ai_enabled else SOURCE_STATS,
        "ai_status": AI_STATUS_READY if ai_enabled else AI_STATUS_DISABLED,
        "conclusions": conclusions[:3],
        "suggestions": suggestions[:3],
        "unused_findings": {
            "conclusions": conclusions[3:],
            "suggestions": suggestions[3:],
        },
        "metrics": {
            "graded": graded,
            "roster": roster,
            "avg_score": round(avg, 2),
            "full_score": full_score,
            "score_rate": round(rate, 4),
            "avg_elapsed_s": avg_elapsed_s,
            "item_count": len(items),
        },
        "error_reasons": reasons,
        "disclaimer": "摘要仅供教学参考，不参与判分，也不改写掌握度",
    }
