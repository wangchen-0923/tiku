# -*- coding: utf-8 -*-
"""按置信度批量确认 AI 标签（PENDING → CONFIRMED）。

★ 为什么必须逐条走 `KnowledgeReviewService.review()`
  ------------------------------------------------
  `review()` 里才有：① 机构过滤（不能跨机构确认）② `reviewed_by/reviewed_at`
  ③ **一条一条写 `audit_log`**。直接 `update(review_state='CONFIRMED')` 会快得多，
  但那样「这 1890 条是谁确认的、凭什么确认」就无从追溯 —— 标签是学情统计的
  口径来源，批量改状态不留痕是合规问题，不是性能问题。

★ 阈值是怎么定的
  -------------
  先 `sample_jxjc_tags.py` 抽检 50 条 `confidence ≥ 0.90` 的标签逐条核对，
  零缺陷；50 条零缺陷对应缺陷率的 95% 置信上界约 5.8%（三倍法则 ≈ 3/50）。
  即「最坏情况约 5% 的标签挂错」，而错挂的标签教师可以单条驳回，
  代价远小于「3000 条全压在 PENDING、学情报表等于空」。

  `0.80–0.90` 那 977 条**不自动确认**：抽检没有覆盖它们，没有依据。

用法：
    python scripts/migrate/confirm_jxjc_tags.py                        # 预览
    python scripts/migrate/confirm_jxjc_tags.py --apply                # 写库
    python scripts/migrate/confirm_jxjc_tags.py --min-confidence 0.9   # 指定阈值
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402
django.setup()

from apps.knowledge.models import Course  # noqa: E402
from apps.knowledge.tagging import KnowledgeReviewService  # noqa: E402
from apps.questionbank.models import QuestionKnowledge  # noqa: E402

ORG_ID = 1
COURSE_CODE = "JXJC"
OPERATOR_ID = 1          # admin（org=1 的机构管理员）
REASON = "AI 标注批量确认：conf≥0.90，抽检 50 条零缺陷"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--min-confidence", type=float, default=0.9)
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 条（试跑用）")
    ap.add_argument("--reason", default=REASON, help="写进 audit_log 的确认理由")
    args = ap.parse_args()

    course = Course.objects.filter(org_id=ORG_ID, code=COURSE_CODE).first()
    assert course is not None

    qs = (QuestionKnowledge.objects
          .filter(org_id=ORG_ID, source="AI", review_state="PENDING",
                  confidence__gte=args.min_confidence,
                  question__course=course, question__deleted_at__isnull=True)
          .select_related("knowledge_node", "question")
          .order_by("id"))
    total = qs.count()
    print(f"待确认标签：{total} 条（confidence ≥ {args.min_confidence}）")
    if args.limit:
        qs = qs[: args.limit]
        print(f"★ 仅处理前 {args.limit} 条")

    stats: Counter = Counter()
    n = 0
    for link in qs.iterator():
        stats[link.knowledge_node.task.code] += 1
        n += 1
        if not args.apply:
            continue
        KnowledgeReviewService.review(
            org_id=ORG_ID, link_id=link.id, state="CONFIRMED",
            operator_id=OPERATOR_ID, reason=args.reason,
        )

    print(f"\n按任务分布（前 8）：{stats.most_common(8)}")
    if args.apply:
        left = QuestionKnowledge.objects.filter(
            org_id=ORG_ID, source="AI", review_state="PENDING",
            question__course=course).count()
        conf = QuestionKnowledge.objects.filter(
            org_id=ORG_ID, source="AI", review_state="CONFIRMED",
            question__course=course).count()
        print(f"已确认 {n} 条；AI 标签现状：CONFIRMED {conf} / PENDING {left}")
    else:
        print(f"\n（预览，未写库；加 --apply 生效。确认后 PENDING 会从 {total} 条归零）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
