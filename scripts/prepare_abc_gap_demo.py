"""批次 A/B/C 复核截图用的演示数据（幂等）。

造一道**公共题**（已审核、挂了知识点），让「公共题库 → 下载」这条路
在界面上可点、可截。否则本地公共库是空的，下载弹窗根本没有入口。

用法：

    python scripts/prepare_abc_gap_demo.py
    python scripts/prepare_abc_gap_demo.py --clean

★ 幂等：按 `stem_hash` 查，已有就复用；`--clean` 只删它自己造的那一条。
"""
from __future__ import annotations

import hashlib
import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from apps.knowledge.models import Course, KnowledgeNode, KnowledgeScope  # noqa: E402
from apps.questionbank.models import (Question, QuestionBank,  # noqa: E402
                                      QuestionKnowledge, QuestionStatus)

ORG_ID = 1
STEM = "【复核演示】一对标准直齿圆柱齿轮，模数 m=3mm，z1=20，z2=60，求中心距 a。"


def main() -> int:
    sha = hashlib.md5(STEM.encode()).hexdigest()

    if "--clean" in sys.argv:
        n, _ = Question.objects.all_orgs().filter(stem_hash=sha).delete()
        print(f"已清理演示公共题（{n} 行）")
        return 0

    pub_bank = QuestionBank.objects.all_orgs().filter(
        kind="PUBLIC").order_by("id").first()
    if pub_bank is None:
        print("✗ 库里没有公共题库（kind=PUBLIC）")
        return 1

    pub_course = Course.objects.filter(
        kind=KnowledgeScope.PUBLIC, deleted_at__isnull=True).order_by("id").first()
    if pub_course is None:
        print("✗ 库里没有公共课程")
        return 1
    node = KnowledgeNode.objects.filter(course_id=pub_course.pk).order_by("id").first()
    if node is None:
        print("✗ 公共课程没有知识点")
        return 1

    q = Question.objects.all_orgs().filter(stem_hash=sha).first()
    if q is None:
        q = Question.objects.create(
            org_id=ORG_ID, bank=pub_bank, course=pub_course,
            task_id=node.task_id, subject=pub_course.code,
            type="SHORT_ANSWER",
            stem_text=STEM, stem_html=f"<p>{STEM}</p>", stem_hash=sha,
            status=QuestionStatus.APPROVED,
            created_by_id=1, difficulty_band="MEDIUM",
        )
        QuestionKnowledge.objects.create(
            org_id=ORG_ID, question=q, knowledge_node=node,
            is_primary=True, source="TEACHER", weight=1.0,
        )
        print(f"演示公共题：新建 #{q.pk}（挂知识点 {node.code}）")
    else:
        print(f"演示公共题：复用 #{q.pk}")
    print(f"公共库：#{pub_bank.pk} {pub_bank.name} / 公共课程：#{pub_course.pk} {pub_course.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
