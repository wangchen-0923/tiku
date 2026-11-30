"""批次 C 的演示数据（幂等）：个性标签 + 挂在标签节点上的可用题。

★ 为什么需要造数：

  「按标签出题」这件事，光有标签看不出来 —— 还需要**标签节点上有题**。
  本地那位演示教师（`e2e-teacher-735121`）挂载了 262 个知识点，
  但名下**一道题都没有**，于是按标签筛出来的候选池是空的，
  截图只能看到一个空表格，看不出功能是否成立。

★ 幂等：
  · 标签按「人 + 名字」找，有就复用；
  · 演示题按 `stem_text` 前缀 `【标签演示】` 找，有就复用；
  · 重复跑不会产生第二份。

★ 清理：`python scripts/prepare_batch_c_demo.py --clean`

运行：

    python scripts/prepare_batch_c_demo.py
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

from apps.accounts.models import Role, User  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeNode, KnowledgeNodeTag, KnowledgeTag,
)
from apps.knowledge.tags import KnowledgeTagService  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question, QuestionBank, QuestionKnowledge, QuestionStatus,
)

TEACHER_USERNAME = "e2e-teacher-735121"
ORG_ID = 1
MARK = "【标签演示】"

#: 标签名 → (颜色, 要挂的前几个节点)
TAGS = [
    ("重点", "#C0392B", 6),
    ("易错", "#D68910", 3),
    ("实训必考", "#1E8449", 2),
]


def teacher() -> User:
    t = User._base_manager.filter(
        role=Role.TEACHER, org_id=ORG_ID, deleted_at__isnull=True,
        username=TEACHER_USERNAME,
    ).first()
    if t is None:
        raise SystemExit(f"找不到演示教师 {TEACHER_USERNAME}")
    return t


def clean(t: User) -> None:
    qs = Question.objects.for_org(ORG_ID).filter(
        created_by=t, stem_text__startswith=MARK)
    ids = list(qs.values_list("id", flat=True))
    QuestionKnowledge.objects.for_org(ORG_ID).filter(
        question_id__in=ids).delete()
    n = Question.objects.for_org(ORG_ID).filter(id__in=ids).delete()
    KnowledgeNodeTag.objects.for_org(ORG_ID).filter(
        tag__created_by=t, tag__name__in=[x[0] for x in TAGS]).delete()
    m = KnowledgeTag.objects.for_org(ORG_ID).filter(
        created_by=t, name__in=[x[0] for x in TAGS]).delete()
    print(f"已清理：题 {ids} / 标签 {m} / 关联 {n}")


def main() -> int:
    t = teacher()
    course = (
        Course.objects.filter(created_by=t, kind="PERSONAL")
        .order_by("id").first()
    )
    if course is None:
        raise SystemExit("演示教师没有自己的课程")
    print(f"教师 {t.username}（id={t.pk}）/ 课程 {course.name}（id={course.pk}）")

    if "--clean" in sys.argv:
        clean(t)
        return 0

    nodes = list(
        KnowledgeNode.objects.filter(
            course=course, created_by=t, deleted_at__isnull=True)
        .order_by("task_id", "sort_order", "id")[:12]
    )
    if len(nodes) < 6:
        raise SystemExit(f"课程 {course.pk} 的知识点太少（{len(nodes)}）")
    print(f"候选知识点 {len(nodes)} 个")

    # ── 标签 ──
    tag_ids: dict[str, int] = {}
    for name, color, _n in TAGS:
        row = KnowledgeTag.objects.for_org(ORG_ID).filter(
            created_by=t, name=name).first()
        if row is None:
            row = KnowledgeTag.objects.create(
                org_id=ORG_ID, created_by=t, name=name, color=color)
            print(f"  新建标签 {name}（id={row.pk}）")
        else:
            print(f"  复用标签 {name}（id={row.pk}）")
        tag_ids[name] = row.pk

    # ── 打标（覆盖式：每个节点的标签集合按这里定）──
    for name, _color, n in TAGS:
        for node in nodes[:n]:
            cur = set(
                KnowledgeNodeTag.objects.for_org(ORG_ID)
                .filter(node=node).values_list("tag_id", flat=True)
            )
            cur.add(tag_ids[name])
            KnowledgeTagService.set_node_tags(ORG_ID, t, node.pk, sorted(cur))
    print("  打标完成：" + "，".join(
        f"{name} {n} 个" for name, _c, n in TAGS))

    # ── 题：给「重点」下的 6 个节点各造 1 道可用题 ──
    bank = QuestionBank.objects.filter(
        org_id=ORG_ID, kind="PRIVATE").order_by("id").first()
    if bank is None:
        raise SystemExit("没有本机构私有题库")

    made = 0
    for i, node in enumerate(nodes[:6], start=1):
        stem = f"{MARK}第 {i} 题：{node.name}"
        exists = Question.objects.for_org(ORG_ID).filter(
            created_by=t, stem_text=stem).first()
        if exists is not None:
            continue
        q = Question.objects.create(
            org_id=ORG_ID, bank=bank, course=course, task_id=node.task_id,
            subject=course.code, type="SINGLE_CHOICE",
            stem_html=f"<p>{stem}</p>", stem_text=stem,
            stem_hash=hashlib.md5(stem.encode()).hexdigest(),
            created_by=t, status=QuestionStatus.APPROVED,
            difficulty_band="MEDIUM",
        )
        QuestionKnowledge.objects.create(
            org_id=ORG_ID, question=q, knowledge_node=node,
            is_primary=True, source="TEACHER", weight=1.0,
        )
        made += 1
    print(f"  演示题：新建 {made} 道")

    # ── 演示卷：组卷页需要一张属于这位教师的卷子 ──
    from apps.paper.models import Paper

    paper = Paper.objects.for_org(ORG_ID).filter(
        created_by=t, title="标签演示卷").first()
    if paper is None:
        paper = Paper.objects.create(
            org_id=ORG_ID, title="标签演示卷", subject=course.code,
            course_id=course.pk, created_by=t, purpose="LESSON",
        )
        print(f"  演示卷：新建 id={paper.pk}")
    else:
        print(f"  演示卷：复用 id={paper.pk}")

    # ── 汇总 ──
    from apps.questionbank.selectors import QuestionSelector

    for name, _c, _n in TAGS:
        cnt = QuestionSelector.usable_for_paper(
            ORG_ID, tag_ids=[tag_ids[name]], tag_owner=t).count()
        print(f"  按「{name}」可组卷 {cnt} 道")
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
