"""题目 ↔ 知识卡 的作用域解析（方案 51 §2.2 的唯一入口）。

规则（改之前先读，别在各调用方自己 join）：

1. **绑卡**：`QuestionEntryRef(is_current=True)` → 精确到卡版本；
2. **绑点**：`QuestionKnowledge` → 覆盖该知识点**子树**全部 ACTIVE 卡；
3. 两者并存取并集，点覆盖不吞掉显式卡；
4. 反向：题目的有效知识点 = 绑点 ∪ 显式卡的挂载点（组卷按点抽题不能漏题）。

★ 子树用 `KnowledgeNode.path` 前缀匹配。当前节点是叶子（`parent_id` 废弃），
  子树恒等于自身；规则先写在这里，将来加层不用改调用方。
"""

from __future__ import annotations

from typing import Iterable

from apps.knowledge.models import (
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
    QuestionEntryRef,
)


def node_subtree_ids(node_ids: Iterable[int], org_id: int | None = None) -> set[int]:
    """把一组节点扩成「自身 + 子树」。path 为空的节点只返回自身。"""
    ids = [int(x) for x in node_ids]
    if not ids:
        return set()
    qs = KnowledgeNode.objects.filter(pk__in=ids)
    if org_id is not None:
        qs = qs.filter(org_id=org_id)
    nodes = list(qs.only("id", "path", "course_id"))
    out: set[int] = {n.pk for n in nodes}
    for n in nodes:
        if not n.path:
            continue
        sub = KnowledgeNode.objects.filter(
            course_id=n.course_id, path__startswith=n.path,
        )
        if org_id is not None:
            sub = sub.filter(org_id=org_id)
        out.update(sub.values_list("id", flat=True))
    return out


def cards_for_nodes(
    node_ids: Iterable[int], *, org_id: int | None = None,
    include_descendants: bool = True,
) -> list[KnowledgeEntry]:
    """节点（含子树）下的 ACTIVE 知识卡。按 `entry_id` 去重、稳定排序。"""
    ids = node_subtree_ids(node_ids, org_id) if include_descendants else set(node_ids)
    if not ids:
        return []
    entry_ids = (
        KnowledgeEntryNode.objects.filter(node_id__in=ids)
        .values_list("entry_id", flat=True)
        .distinct()
    )
    qs = KnowledgeEntry.objects.filter(
        pk__in=list(entry_ids), status="ACTIVE", deleted_at__isnull=True,
    )
    if org_id is not None:
        qs = qs.filter(org_id=org_id)
    return list(qs.order_by("id"))


def _explicit_card_ids(question) -> list[int]:
    return list(
        QuestionEntryRef.objects.filter(
            question_id=question.pk, is_current=True, entry__isnull=False,
        ).values_list("entry_id", flat=True)
    )


def _bound_node_ids(question) -> list[int]:
    from apps.questionbank.models import QuestionKnowledge

    return list(
        QuestionKnowledge.objects.filter(question_id=question.pk)
        .values_list("knowledge_node_id", flat=True)
    )


def question_card_scope(question, *, org_id: int | None = None) -> dict:
    """返回 `{explicit, from_nodes, all, node_ids}`（全部为 int 列表）。

    `explicit` 保序（按 ref id），`from_nodes` 按卡 id 升序，`all` 去重后合并。
    调用方只准读这个结构，不要再去查 `QuestionKnowledge` / `QuestionEntryRef`。
    """
    explicit = _explicit_card_ids(question)
    nodes = _bound_node_ids(question)
    from_nodes = [e.pk for e in cards_for_nodes(nodes, org_id=org_id)]
    merged: list[int] = []
    for eid in list(explicit) + from_nodes:
        if eid not in merged:
            merged.append(eid)
    return {
        "explicit": explicit,
        "from_nodes": from_nodes,
        "all": merged,
        "node_ids": nodes,
    }


def question_effective_node_ids(question, *, org_id: int | None = None) -> list[int]:
    """题目的有效知识点：绑点 ∪ 显式卡的挂载点（组卷按点抽题用）。"""
    nodes = set(_bound_node_ids(question))
    explicit = _explicit_card_ids(question)
    if explicit:
        nodes.update(
            KnowledgeEntryNode.objects.filter(entry_id__in=explicit)
            .values_list("node_id", flat=True)
        )
    return sorted(nodes)
