"""待匹配知识卡 → 知识点的自动/手动挂接（2026-12-01）。

## 为什么需要

知识卡允许「先入库、后挂点」：老师上传资料时课程树里可能还没有合适的
知识点，硬拦着不让入库，结果是老师先把资料存到别处，知识库永远缺这块。
现在这些卡以待匹配状态存着，等知识点建好后由本模块把它们接上。

## 三条边界

1. **只自动挂「有把握」的**（`is_confident_match`：分数达自动线且明显高于
   第二名）。没把握就留在待匹配，给老师看候选——自动挂错比不挂更贵：
   老师要先把错的摘掉才能重新挂。
2. **必须同课程**：待匹配卡有归属课程，候选点只从该课程里找。
   跨课程挂点会让组卷覆盖与 AI 候选池对不上。
3. **挂点不产版本**：版本记录的是「内容」，挂点只改关联。已有题目的
   引用锁的是版本，因此挂点不会影响老题依据。
"""

from __future__ import annotations

from typing import Any

from django.db import transaction

from apps.knowledge.models import KnowledgeEntry, KnowledgeNode
from apps.knowledge.node_match import (
    DEFAULT_LIMIT,
    is_confident_match,
    match_entry_nodes,
)


def _course_nodes(course_id: int | None, org_id: int):
    if not course_id:
        return KnowledgeNode.objects.none()
    return (
        KnowledgeNode.objects.for_org(org_id)
        .filter(course_id=course_id, deleted_at__isnull=True, status="ACTIVE")
        .select_related("task")
    )


def suggest_for_entry(
    entry: KnowledgeEntry, *, org_id: int | None = None, limit: int = DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    """给一张待匹配卡算候选知识点（确定性、可复现）。

    ★ 不传 `org_id` 时用条目自己的机构：调用方常常只有 entry。
    """
    nodes = _course_nodes(entry.course_id, org_id or entry.org_id)
    return match_entry_nodes(
        title=entry.title, content=entry.content, nodes=nodes, limit=limit,
    )


def suggest_for_entries(
    entries: list[KnowledgeEntry], *, org_id: int, limit: int = 3,
) -> dict[int, list[dict[str, Any]]]:
    """批量算候选：同一课程只查一次节点表。

    ★ 列表页一屏 20 条卡，逐条查节点会打 20 次 SQL；
      这里按 `course_id` 缓存节点列表。
    """
    by_course: dict[int, list[Any]] = {}
    out: dict[int, list[dict[str, Any]]] = {}
    for entry in entries:
        cid = entry.course_id
        if cid not in by_course:
            by_course[cid] = list(_course_nodes(cid, org_id))
        out[entry.pk] = match_entry_nodes(
            title=entry.title, content=entry.content,
            nodes=by_course[cid], limit=limit,
        )
    return out


def _bind(entry: KnowledgeEntry, node_ids: list[int], *, org_id: int) -> None:
    from apps.knowledge.services import KnowledgeEntryService

    KnowledgeEntryService.bind_nodes(
        org_id=org_id, entry=entry, node_ids=node_ids, source="AUTO_MATCH",
    )


def auto_match_entries(
    *, org_id: int, course_id: int | None = None,
    entry_ids: list[int] | None = None, dry_run: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    """批量自动匹配待匹配卡。

    返回 `{checked, matched, skipped, dry_run}`：
      · `matched` 里每条带 `entry_id / title / node_id / node_name / score`
      · `skipped` 里每条带原因与候选，前端可直接展示「差多少」
    """
    qs = (
        KnowledgeEntry.objects.for_org(org_id)
        .filter(
            entry_links__isnull=True, deleted_at__isnull=True, status="ACTIVE",
        )
        .order_by("id")
    )
    if course_id:
        qs = qs.filter(course_id=course_id)
    if entry_ids:
        qs = qs.filter(pk__in=entry_ids)
    entries = list(qs[:limit])

    matched: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for entry in entries:
        cands = suggest_for_entry(entry, org_id=org_id)
        if not is_confident_match(cands):
            skipped.append({
                "entry_id": entry.pk,
                "title": entry.title,
                "reason": "NO_CONFIDENT_MATCH" if cands else "NO_CANDIDATE",
                "candidates": cands[:3],
            })
            continue
        top = cands[0]
        if not dry_run:
            with transaction.atomic():
                _bind(entry, [top["node_id"]], org_id=org_id)
        matched.append({
            "entry_id": entry.pk,
            "title": entry.title,
            "node_id": top["node_id"],
            "node_name": top["name"],
            "score": top["score"],
        })

    return {
        "checked": len(entries),
        "matched": matched,
        "matched_count": len(matched),
        "skipped": skipped,
        "skipped_count": len(skipped),
        "dry_run": dry_run,
    }


def auto_match_for_node(node: KnowledgeNode, *, limit: int = 300) -> int:
    """新建知识点后：把同课程里能被它认领的待匹配卡接上。

    ★ 只处理「这张卡与这个点」这一对：不重新做整门课的匹配，
      避免新建一个点顺手改动几十条无关卡片。
    """
    if not node.course_id:
        return 0
    entries = list(
        KnowledgeEntry.objects.for_org(node.org_id)
        .filter(
            course_id=node.course_id,
            entry_links__isnull=True,
            deleted_at__isnull=True,
            status="ACTIVE",
        )
        .order_by("id")[:limit]
    )
    matched = 0
    for entry in entries:
        cands = match_entry_nodes(
            title=entry.title, content=entry.content, nodes=[node], limit=2,
        )
        if not is_confident_match(cands):
            continue
        with transaction.atomic():
            _bind(entry, [node.pk], org_id=node.org_id)
        matched += 1
    return matched
