"""存量资料补课程归属（知识库按课程隔离，2026-12-01）。

★ 背景：上传链路此前**从不写课程**，全库资料 `course_id` 全为 null。
  课程隔离上线后，这些资料在任何按课程过滤的列表里都会消失，因此必须回填。
★ 回填只认**资料自己已有的证据**，按优先级两选一：
    ① 资料挂的知识点（`KnowledgeDocumentNode → node.course`）
    ② 由这份资料入库的知识卡（`KnowledgeEntry.document → course`）
  两边各自**唯一**才写；有多个候选 → 记 `AMBIGUOUS` 不猜；
  两边都没有 → 记 `NO_SOURCE`，留给老师在界面里手工归位（「未归类」桶）。

用法：
    <py3.12> scripts/backfill_document_course.py            # dry-run（默认）
    <py3.12> scripts/backfill_document_course.py --apply    # 真写
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"
os.environ.pop("ZF_DB_ENGINE", None)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    Course,
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeEntry,
    KnowledgeNode,
)


def infer(doc: KnowledgeDocument) -> tuple[int | None, str]:
    """返回 (course_id, 依据)。依据用于报告，不写库。"""
    node_ids = list(
        KnowledgeDocumentNode.objects.filter(document=doc).values_list(
            "node_id", flat=True)
    )
    node_courses = {
        cid for cid in KnowledgeNode.objects.filter(
            id__in=node_ids,
        ).values_list("course_id", flat=True) if cid
    }
    if len(node_courses) == 1:
        return next(iter(node_courses)), "node"
    if len(node_courses) > 1:
        return None, "AMBIGUOUS"

    entry_courses = {
        cid for cid in KnowledgeEntry.objects.filter(
            document=doc,
        ).values_list("course_id", flat=True) if cid
    }
    if len(entry_courses) == 1:
        return next(iter(entry_courses)), "entry"
    if len(entry_courses) > 1:
        return None, "AMBIGUOUS"
    return None, "NO_SOURCE"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run）")
    args = ap.parse_args()

    docs = list(
        KnowledgeDocument.objects.filter(
            course__isnull=True, deleted_at__isnull=True,
        ).order_by("id")
    )
    print(f"未归类资料 {len(docs)} 份（apply={args.apply}）")
    if not docs:
        return 0

    stats = {"node": 0, "entry": 0, "AMBIGUOUS": 0, "NO_SOURCE": 0}
    plan: list[tuple[KnowledgeDocument, int, str]] = []
    for doc in docs:
        cid, why = infer(doc)
        stats[why] = stats.get(why, 0) + 1
        if cid is None:
            print(f"  · {doc.pk:>4} {doc.title[:30]:<32} → {why}")
            continue
        course = Course.objects.filter(
            pk=cid, org_id=doc.org_id, deleted_at__isnull=True,
        ).first()
        if course is None:
            # 推断出的课程跨机构/已删：不写，按无来源处理（不静默造错归属）
            print(f"  · {doc.pk:>4} {doc.title[:30]:<32} → 课程 {cid} 不可用")
            stats[why] -= 1
            stats["NO_SOURCE"] += 1
            continue
        plan.append((doc, course.pk, why))
        print(f"  · {doc.pk:>4} {doc.title[:30]:<32} → {course.name}（依据：{why}）")

    print(
        f"\n可回填 {len(plan)} 份｜按挂点 {stats['node']}｜按入库条目 {stats['entry']}"
        f"｜多义 {stats['AMBIGUOUS']}｜无来源 {stats['NO_SOURCE']}"
    )
    if not args.apply:
        print("dry-run：未写库。确认后加 --apply 执行。")
        return 0

    with transaction.atomic():
        for doc, cid, _why in plan:
            doc.course_id = cid
            doc.save(update_fields=["course", "updated_at"])
    print(f"已写入 {len(plan)} 份资料的课程归属。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
