"""按干扰项标注推断错因 · 依据来自 `QuestionOption.error_reason`。

★★ 为什么错因要绑定「具体选项」而不是整道题：

  同一道题错的人，原因往往不同 —— 选 B 的是「概念混淆」，选 C 的是
  「单位漏了」。只按题给一个错因，等于把两种不同的教学问题压成一条，
  讲评时只能讲「这题大家错了」，讲不出「错在哪」。

★ 依据来源与边界（不越界、不编数据）：

  1. 只用**已标注**的干扰项：`QuestionOption.error_reason` 非空。
     该字段本来就存在（`questionbank/models.py:884`），此前全库没有消费方。
  2. 未标注 → 显式返回 `NO_ANNOTATION`，**不猜**。空着大家都知道「还没标」，
     猜错会让人以为「问题就在这里」。
  3. 只统计**错选项**（`is_correct=False`）且被真实选中的次数，
     数据来自已落库的 `ItemStat.option_counts`，不重新扫作答。
  4. 结果只进「学情展示」，不写回 `deduction_reasons` —— 那条链要求
     `tag_source=TEACHER` 才算学校正式统计（见 `grading/error_tags.py`）。
"""

from __future__ import annotations

from typing import Any

#: 有标注、可给出依据
STATUS_OK = "OK"
#: 该任务没有任何错选（全员全对或无人作答）
STATUS_NO_WRONG = "NO_WRONG_CHOICE"
#: 有错选，但没有任何错选项标注了错因
STATUS_NO_ANNOTATION = "NO_ANNOTATION"

_MESSAGES = {
    STATUS_OK: "错因依据来自已标注的干扰项",
    STATUS_NO_WRONG: "本次没有错选记录，无需推断错因",
    STATUS_NO_ANNOTATION: (
        "有错选但干扰项未标注错因，暂不推断"
        "（在题库编辑页为干扰项填写「典型错因」后即可生效）"
    ),
}


def collect_option_reasons(
    *, org_id: int, assignment_id: int,
) -> dict[str, Any]:
    """聚合「错选标签 → 标注错因」。

    返回::

        {
          "status": "OK" / "NO_WRONG_CHOICE" / "NO_ANNOTATION",
          "message": "...",
          "annotated_labels": 3,      # 有标注并被选中的错选项数
          "wrong_labels": 5,          # 被选中的错选项总数
          "totals": [{"reason": "概念混淆", "count": 12}],
          "items": [{"paper_item_id", "seq", "reasons": [{label,count,reason}]}],
        }
    """
    from apps.analytics.models import ItemStat
    from apps.questionbank.models import QuestionOption

    rows = list(
        ItemStat.objects.for_org(org_id)
        .filter(assignment_id=assignment_id)
        .select_related("paper_item")
        .order_by("paper_item__seq")
    )
    if not rows:
        return _result(STATUS_NO_WRONG, annotated=0, wrong=0, totals=[], items=[])

    question_ids = {r.paper_item.question_id for r in rows}
    opts = (
        QuestionOption.objects.for_org(org_id)
        .filter(question_id__in=question_ids, is_correct=False)
        .values("question_id", "label", "error_reason")
    )
    # {(question_id, label): reason}
    reason_of: dict[tuple[int, str], str] = {}
    for o in opts:
        reason = str(o["error_reason"] or "").strip()
        if reason:
            reason_of[(int(o["question_id"]), str(o["label"]).upper())] = reason

    totals: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    annotated = 0
    wrong = 0
    for r in rows:
        counts = r.option_counts or {}
        if not counts:
            continue
        qid = int(r.paper_item.question_id)
        per_item: list[dict[str, Any]] = []
        for label, cnt in counts.items():
            try:
                n = int(cnt)
            except (TypeError, ValueError):
                continue
            if n <= 0:
                continue
            lab = str(label).upper()
            wrong += 1
            reason = reason_of.get((qid, lab))
            if not reason:
                continue
            annotated += 1
            totals[reason] = totals.get(reason, 0) + n
            per_item.append({"label": lab, "count": n, "reason": reason})
        if per_item:
            items.append({
                "paper_item_id": r.paper_item_id,
                "seq": r.paper_item.seq,
                "reasons": per_item,
            })

    total_rows = [
        {"reason": k, "count": v}
        for k, v in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    if wrong == 0:
        status = STATUS_NO_WRONG
    elif annotated == 0:
        status = STATUS_NO_ANNOTATION
    else:
        status = STATUS_OK
    return _result(status, annotated=annotated, wrong=wrong,
                   totals=total_rows, items=items)


def _result(status: str, *, annotated: int, wrong: int,
            totals: list[dict], items: list[dict]) -> dict[str, Any]:
    return {
        "status": status,
        "message": _MESSAGES[status],
        "annotated_labels": annotated,
        "wrong_labels": wrong,
        "annotation_rate": round(annotated / wrong, 4) if wrong else 0.0,
        "totals": totals,
        "items": items,
    }
