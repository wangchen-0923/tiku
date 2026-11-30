# -*- coding: utf-8 -*-
"""JXJC 题目标签收尾清理（D2 最后一步）。

清三类**结构性脏数据**，每一类都有明确判据，不按名字批量删：

  1. 指向已软删 / 已停用知识点的标签
     —— 学情分析会「标签挂着、点不见了」
  2. 挂在已软删题目上的标签
     —— 题没了，标签还在，覆盖率的分母与分子对不上
  3. `weight <= 0` 的关联
     —— 实测 1 条：模型给了 [0.00, 1.00]，和恰好 1.00 混过了校验。
        零权重关联会让「该考点考了多少次」多算一次

★ 不动的东西（刻意）：
  · 47 道 `no_fit` 题上的旧 `IMPORT` 标签 —— 它们是新知识点体系之外
    唯一的兜底，删了这 47 道题就彻底无标签。等补完知识点后重标再清
  · 47 条 `TEACHER` 标签里仍然有效的那 2 条

用法：
    python scripts/migrate/clean_jxjc_tags.py            # 只看
    python scripts/migrate/clean_jxjc_tags.py --apply    # 执行
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402

from apps.questionbank.models import QuestionKnowledge  # noqa: E402

COURSE_CODE = "JXJC"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    db = settings.DATABASES["default"]
    print(f"[DB] {db['HOST']}:{db['PORT']}/{db['NAME']}")
    assert str(db["PORT"]) == "15433", f"端口不对：{db['PORT']}"

    base = QuestionKnowledge.objects.filter(question__course__code=COURSE_CODE)
    dangling = base.filter(knowledge_node__deleted_at__isnull=False)
    deprecated = base.filter(knowledge_node__deprecated_at__isnull=False)
    dead_q = base.filter(question__deleted_at__isnull=False)
    zero_w = base.filter(weight__lte=0)

    groups = [
        ("指向已软删知识点", dangling),
        ("指向已停用知识点", deprecated),
        ("挂在已软删题目上", dead_q),
        ("weight <= 0", zero_w),
    ]
    total = 0
    for label, qs in groups:
        n = qs.count()
        total += n
        print(f"  {label:<18} {n} 条")
        for l in qs.select_related("question", "knowledge_node")[:10]:
            kn = l.knowledge_node
            print(f"      link={l.id} q={l.question_id} "
                  f"node={(kn.code if kn else '-')} w={l.weight} src={l.source}")

    print(f"\n待清 {total} 条（有重叠，实际删除按主键去重）")

    if not args.apply:
        print("（dry-run：加 --apply 执行）")
        return 0

    ids = set()
    for _label, qs in groups:
        ids |= set(qs.values_list("id", flat=True))
    if not ids:
        print("无需清理")
        return 0
    with transaction.atomic():
        deleted, _ = QuestionKnowledge.objects.filter(id__in=ids).delete()
    print(f"★ 已删除 {deleted} 行（含级联计数）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
