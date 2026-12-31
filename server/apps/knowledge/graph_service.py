"""课程知识图谱服务（复用 KnowledgeEdge + KnowledgeMastery）。

职责：
1. `course_graph()`：返回课程的节点（含知识卡数、题量、可选班级/学生掌握度）、
   关系边（PREREQUISITE / RELATED）与统计；
2. `create_edge()` / `delete_edge()` / `bulk_create_edges()`：关系边维护，
   其中 PREREQUISITE 复用 `KnowledgeTreeService.add_prerequisite()` 做 DAG 无环校验；
3. `trace_weak_prerequisites()`：沿 PREREQUISITE 边向上广度优先追溯薄弱前置节点；
4. `auto_build_graph()`：调用通用大模型为课程知识点自动推断前置/关联边（默认预览，
   不写库；自动过滤成环边）。
"""

from __future__ import annotations

import json
import re
from collections import deque
from typing import Any

from django.db import transaction
from django.db.models import Count, Q

from apps.analytics.models import KnowledgeMastery
from apps.common.constants import KnowledgeEntryStatus, QuestionStatus
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.knowledge.models import (
    Course,
    CourseStatus,
    KnowledgeEdge,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
    KnowledgeRelation,
    KnowledgeReviewStatus,
    KnowledgeScope,
)
from apps.knowledge.services import KnowledgeTreeService
from apps.org.models import ClassroomStudent
from apps.questionbank.models import QuestionKnowledge


def _mastery_level(mastery: float | None, confidence: float | None) -> str:
    if mastery is None or confidence is None or confidence < 0.5:
        return "UNTESTED"
    if mastery >= 0.8:
        return "MASTERED"
    if mastery >= 0.6:
        return "LEARNING"
    return "WEAK"


def _node_mastery_map(
    *,
    org_id: int,
    node_ids: list[int],
    classroom_id: int | None = None,
    student_id: int | None = None,
) -> dict[int, tuple[float | None, float | None]]:
    """按严格 `evidence_weight` 加权口径聚合知识点掌握度。"""
    if not node_ids:
        return {}
    qs = KnowledgeMastery.objects.for_org(org_id).filter(knowledge_node_id__in=node_ids)
    if student_id is not None:
        qs = qs.filter(student_id=student_id)
    elif classroom_id is not None:
        student_ids = list(
            ClassroomStudent.objects.filter(
                classroom_id=classroom_id,
                classroom__org_id=org_id,
                deleted_at__isnull=True,
                student_id__isnull=False,
            ).values_list("student_id", flat=True)
        )
        if not student_ids:
            return {}
        qs = qs.filter(student_id__in=student_ids)

    rows = qs.values("knowledge_node_id", "mastery", "confidence", "evidence_weight")
    agg: dict[int, dict[str, float]] = {}
    for r in rows:
        nid = int(r["knowledge_node_id"])
        m = float(r["mastery"])
        c = float(r["confidence"])
        w = float(r["evidence_weight"] or 0.0)
        weight = w if w > 0 else max(c, 0.01)
        bucket = agg.setdefault(nid, {"num": 0.0, "den": 0.0, "conf_sum": 0.0, "cnt": 0.0})
        bucket["num"] += m * weight
        bucket["den"] += weight
        bucket["conf_sum"] += c
        bucket["cnt"] += 1.0

    out: dict[int, tuple[float | None, float | None]] = {}
    for nid, b in agg.items():
        if b["den"] > 0 and b["cnt"] > 0:
            out[nid] = (round(b["num"] / b["den"], 3), round(b["conf_sum"] / b["cnt"], 3))
    return out


def course_graph(
    *,
    org_id: int,
    course: Course,
    classroom_id: int | None = None,
    student_id: int | None = None,
) -> dict[str, Any]:
    nodes = list(
        KnowledgeNode.objects.for_org(org_id)
        .filter(course=course, deprecated_at__isnull=True, status="ACTIVE")
        .select_related("task", "task__chapter")
        .order_by("task__chapter__seq", "task__seq", "sort_order", "id")
    )
    node_ids = [n.id for n in nodes]

    entry_counts = dict(
        KnowledgeEntryNode.objects.filter(
            node_id__in=node_ids,
            entry__status=KnowledgeEntryStatus.ACTIVE,
            entry__deleted_at__isnull=True,
        )
        .values("node_id")
        .annotate(c=Count("entry_id", distinct=True))
        .values_list("node_id", "c")
    )

    question_counts = dict(
        QuestionKnowledge.objects.filter(
            knowledge_node_id__in=node_ids,
            question__deleted_at__isnull=True,
            question__status=QuestionStatus.APPROVED,
        )
        .values("knowledge_node_id")
        .annotate(c=Count("question_id", distinct=True))
        .values_list("knowledge_node_id", "c")
    )

    mastery_map = _node_mastery_map(
        org_id=org_id,
        node_ids=node_ids,
        classroom_id=classroom_id,
        student_id=student_id,
    )

    chapters_seen: dict[int, dict[str, Any]] = {}
    nodes_out: list[dict[str, Any]] = []
    lacking_kb_count = 0
    lacking_question_count = 0
    weak_count = 0

    for n in nodes:
        ch = n.task.chapter if n.task_id and n.task.chapter_id else None
        if ch is not None and ch.id not in chapters_seen:
            chapters_seen[ch.id] = {"id": ch.id, "seq": ch.seq, "name": ch.name}
        ec = int(entry_counts.get(n.id, 0))
        qc = int(question_counts.get(n.id, 0))
        if ec == 0:
            lacking_kb_count += 1
        if qc == 0:
            lacking_question_count += 1
        m, conf = mastery_map.get(n.id, (None, None))
        ml = _mastery_level(m, conf)
        if ml == "WEAK":
            weak_count += 1
        nodes_out.append({
            "id": n.id,
            "code": n.code,
            "name": n.name,
            "chapter_id": ch.id if ch else None,
            "chapter_name": ch.name if ch else "",
            "task_id": n.task_id,
            "task_name": n.task.name if n.task_id else "",
            "exam_weight": float(n.exam_weight),
            "entry_count": ec,
            "question_count": qc,
            "mastery": m,
            "confidence": conf,
            "mastery_level": ml,
        })

    edges = (
        list(
            KnowledgeEdge.objects.for_org(org_id)
            .filter(
                from_node_id__in=node_ids,
                to_node_id__in=node_ids,
                relation__in=[KnowledgeRelation.PREREQUISITE, KnowledgeRelation.RELATED],
            )
            .order_by("id")
            .values("id", "from_node_id", "to_node_id", "relation", "weight")
        )
        if node_ids
        else []
    )
    edges_out = [
        {
            "id": e["id"],
            "from_node_id": e["from_node_id"],
            "to_node_id": e["to_node_id"],
            "relation": e["relation"],
            "weight": float(e["weight"]),
        }
        for e in edges
    ]

    return {
        "course": {"id": course.id, "code": course.code, "name": course.name},
        "chapters": sorted(chapters_seen.values(), key=lambda x: x["seq"]),
        "nodes": nodes_out,
        "edges": edges_out,
        "stats": {
            "node_count": len(nodes_out),
            "edge_count": len(edges_out),
            "lacking_kb_count": lacking_kb_count,
            "lacking_question_count": lacking_question_count,
            "weak_count": weak_count,
        },
    }


def create_edge(
    *,
    org_id: int,
    from_node_id: int,
    to_node_id: int,
    relation: str = KnowledgeRelation.PREREQUISITE,
    weight: float = 1.0,
) -> KnowledgeEdge:
    if from_node_id == to_node_id:
        raise ValidationFailed(detail="知识点不能与自身建立关系")
    if relation not in (KnowledgeRelation.PREREQUISITE, KnowledgeRelation.RELATED):
        raise ValidationFailed(detail="关系类型仅支持 PREREQUISITE 或 RELATED")

    nodes = {
        n.id: n
        for n in KnowledgeNode.objects.for_org(org_id).filter(
            id__in=[from_node_id, to_node_id],
            deprecated_at__isnull=True,
        )
    }
    src = nodes.get(from_node_id)
    dst = nodes.get(to_node_id)
    if src is None or dst is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="指定的知识点不存在或不属于本机构")
    if src.course_id != dst.course_id:
        raise ValidationFailed(detail="两个知识点必须属于同一门课程")

    if relation == KnowledgeRelation.PREREQUISITE:
        return KnowledgeTreeService.add_prerequisite(
            org_id=org_id,
            node_id=to_node_id,
            prerequisite_id=from_node_id,
            weight=weight,
        )

    # RELATED 视作无向关联，检查双向是否已存在
    existing = KnowledgeEdge.objects.for_org(org_id).filter(
        relation=KnowledgeRelation.RELATED
    ).filter(
        Q(from_node_id=from_node_id, to_node_id=to_node_id)
        | Q(from_node_id=to_node_id, to_node_id=from_node_id)
    ).first()
    if existing is not None:
        return existing

    return KnowledgeEdge.objects.create(
        org_id=org_id,
        from_node_id=from_node_id,
        to_node_id=to_node_id,
        relation=KnowledgeRelation.RELATED,
        weight=weight,
    )


def delete_edge(*, org_id: int, edge_id: int) -> KnowledgeEdge:
    edge = KnowledgeEdge.objects.for_org(org_id).filter(pk=edge_id).select_related("from_node__course").first()
    if edge is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图谱关系边不存在")
    edge.delete()
    return edge


def bulk_create_edges(
    *,
    org_id: int,
    course: Course,
    edges: list[dict[str, Any]],
) -> dict[str, Any]:
    created_ids: list[int] = []
    skipped: list[dict[str, Any]] = []
    with transaction.atomic():
        for item in edges:
            fn = int(item["from_node_id"])
            tn = int(item["to_node_id"])
            rel = str(item.get("relation") or KnowledgeRelation.PREREQUISITE)
            w = float(item.get("weight") or 1.0)
            nodes = set(
                KnowledgeNode.objects.for_org(org_id)
                .filter(course=course, id__in=[fn, tn])
                .values_list("id", flat=True)
            )
            if fn not in nodes or tn not in nodes:
                skipped.append({"from_node_id": fn, "to_node_id": tn, "reason": "节点不属于该课程"})
                continue
            try:
                edge = create_edge(
                    org_id=org_id,
                    from_node_id=fn,
                    to_node_id=tn,
                    relation=rel,
                    weight=w,
                )
                created_ids.append(edge.id)
            except Exception as exc:
                skipped.append({"from_node_id": fn, "to_node_id": tn, "reason": str(exc)})
    return {"created": len(created_ids), "created_ids": created_ids, "skipped": skipped}


def trace_weak_prerequisites(
    *,
    org_id: int,
    node: KnowledgeNode,
    classroom_id: int | None = None,
    student_id: int | None = None,
    max_depth: int = 3,
) -> dict[str, Any]:
    """沿 PREREQUISITE 边向上广度优先追溯前置节点，返回子图节点 id、边 id 及掌握度。"""
    depth_limit = max(1, min(int(max_depth or 3), 5))
    visited_nodes: set[int] = {node.id}
    edge_ids: set[int] = set()
    frontier = deque([(node.id, 0)])

    while frontier:
        cur_id, depth = frontier.popleft()
        if depth >= depth_limit:
            continue
        pre_edges = list(
            KnowledgeEdge.objects.for_org(org_id)
            .filter(to_node_id=cur_id, relation=KnowledgeRelation.PREREQUISITE)
            .values("id", "from_node_id")
        )
        for pe in pre_edges:
            edge_ids.add(int(pe["id"]))
            pid = int(pe["from_node_id"])
            if pid not in visited_nodes:
                visited_nodes.add(pid)
                frontier.append((pid, depth + 1))

    m_map = _node_mastery_map(
        org_id=org_id,
        node_ids=list(visited_nodes),
        classroom_id=classroom_id,
        student_id=student_id,
    )
    nodes_qs = KnowledgeNode.objects.for_org(org_id).filter(id__in=visited_nodes)
    chain_nodes = []
    for n in nodes_qs:
        m, conf = m_map.get(n.id, (None, None))
        ml = _mastery_level(m, conf)
        chain_nodes.append({
            "id": n.id,
            "name": n.name,
            "is_target": n.id == node.id,
            "mastery": m,
            "confidence": conf,
            "mastery_level": ml,
        })

    return {
        "target_node_id": node.id,
        "node_ids": sorted(visited_nodes),
        "edge_ids": sorted(edge_ids),
        "nodes": chain_nodes,
    }


def auto_build_graph(
    *,
    org_id: int,
    course: Course,
    operator_id: int | None = None,
    chapter_id: int | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """调用大模型基于课程知识点树推断前置依赖（PREREQUISITE）与易混关联（RELATED）。"""
    from apps.ai.base import AIRequest
    from apps.ai.masking import sanitize
    from apps.ai.orchestrator import AIOrchestrator, CallContext

    qs = (
        KnowledgeNode.objects.for_org(org_id)
        .filter(course=course, deprecated_at__isnull=True, status="ACTIVE")
        .select_related("task", "task__chapter")
        .order_by("task__chapter__seq", "task__seq", "sort_order", "id")
    )
    if chapter_id is not None:
        qs = qs.filter(task__chapter_id=chapter_id)
    nodes = list(qs[:120])
    if len(nodes) < 2:
        return {"suggestions": [], "dropped_cycles": [], "applied": 0}

    # 用短序号 N001.. 避免 sanitize() 把 4 位以上数字当学号脱敏
    alias_to_node: dict[str, KnowledgeNode] = {}
    lines: list[str] = []
    for idx, n in enumerate(nodes, 1):
        alias = f"N{idx:03d}"
        alias_to_node[alias] = n
        ch_name = n.task.chapter.name if n.task_id and n.task.chapter_id else ""
        t_name = n.task.name if n.task_id else ""
        lines.append(f"{alias} | {ch_name} / {t_name} | {n.name}")

    system_prompt = (
        "你是职业教育课程教研专家。请根据给定课程的知识点目录，识别知识点之间的教学关系：\n"
        "1. PREREQUISITE（前置依赖）：学习 to 之前必须先掌握 from，必须是有向无环；\n"
        "2. RELATED（横向关联/易混淆对比）：如对比概念、同类设备。\n"
        "只输出纯 JSON 对象，格式：{\"edges\": [{\"from\": \"N001\", \"to\": \"N002\", "
        "\"relation\": \"PREREQUISITE\", \"reason\": \"简短原因\"}]}。最多输出 40 条高置信度关系。"
    )
    payload_raw = {
        "course_name": course.name,
        "nodes_catalog": "\n".join(lines),
    }
    payload, mapping, fnames = sanitize(
        payload_raw, org_id=org_id, persist_mapping=False,
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type="knowledge_graph_build",
        business_id=course.id,
        system_prompt=system_prompt,
        mapping=mapping,
        field_names=fnames,
    )
    res = AIOrchestrator.invoke(
        AIRequest(
            task="parse_kb_document",
            payload=payload,
            org_id=org_id,
            teacher_id=operator_id,
            timeout_override=120,
            options={"temperature": 0.2},
        ),
        ctx=ctx,
    )
    if not res.ok:
        raise ZfError(
            ErrorCode.AI_PROVIDER_ERROR,
            detail=res.error_message or "AI 生成图谱关系失败",
        )

    parsed: Any = res.data if isinstance(res.data, dict) else None
    if parsed is None:
        raw_text = (res.raw_text or "").strip()
        fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw_text, flags=re.IGNORECASE)
        if fence:
            raw_text = fence.group(1).strip()
        try:
            parsed = json.loads(raw_text)
        except Exception:
            parsed = {}

    raw_edges = parsed.get("edges") if isinstance(parsed, dict) else []
    if not isinstance(raw_edges, list):
        raw_edges = []

    suggestions: list[dict[str, Any]] = []
    dropped_cycles: list[dict[str, Any]] = []
    # 本地内存模拟有向可达性，过滤掉建议本身互踩成环的边
    sim_graph: dict[int, set[int]] = {}
    for fn, tn in KnowledgeEdge.objects.for_org(org_id).filter(
        from_node__course=course, to_node__course=course, relation=KnowledgeRelation.PREREQUISITE
    ).values_list("from_node_id", "to_node_id"):
        sim_graph.setdefault(int(fn), set()).add(int(tn))

    def can_reach(start: int, target: int) -> bool:
        seen = set()
        stk = [start]
        while stk:
            cur = stk.pop()
            if cur == target:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stk.extend(sim_graph.get(cur, set()))
        return False

    seen_pairs: set[tuple[int, int, str]] = set()
    for item in raw_edges:
        if not isinstance(item, dict):
            continue
        src = alias_to_node.get(str(item.get("from") or "").strip())
        dst = alias_to_node.get(str(item.get("to") or "").strip())
        rel = str(item.get("relation") or "PREREQUISITE").strip().upper()
        if src is None or dst is None or src.id == dst.id:
            continue
        if rel not in (KnowledgeRelation.PREREQUISITE, KnowledgeRelation.RELATED):
            continue
        if (src.id, dst.id, rel) in seen_pairs:
            continue
        seen_pairs.add((src.id, dst.id, rel))

        if rel == KnowledgeRelation.PREREQUISITE:
            if can_reach(dst.id, src.id):
                dropped_cycles.append({
                    "from_node_id": src.id, "from_name": src.name,
                    "to_node_id": dst.id, "to_name": dst.name,
                })
                continue
            sim_graph.setdefault(src.id, set()).add(dst.id)

        suggestions.append({
            "from_node_id": src.id,
            "from_name": src.name,
            "to_node_id": dst.id,
            "to_name": dst.name,
            "relation": rel,
            "reason": str(item.get("reason") or "")[:100],
        })

    applied = 0
    if apply and suggestions:
        r = bulk_create_edges(org_id=org_id, course=course, edges=suggestions)
        applied = r["created"]

    return {
        "suggestions": suggestions,
        "dropped_cycles": dropped_cycles,
        "applied": applied,
    }


def _student_visible_courses_qs(org_id: int):
    """学生可见的活跃课程（本机构个人/校本课程 + 已审公共课程）。"""
    return (
        Course.objects.filter(
            status=CourseStatus.ACTIVE,
            deleted_at__isnull=True,
        )
        .filter(
            Q(org_id=org_id)
            | Q(
                kind=KnowledgeScope.PUBLIC,
                review_status=KnowledgeReviewStatus.APPROVED,
                org__isnull=True,
            )
        )
        .order_by("sort_order", "id")
    )


def student_graph_courses(*, org_id: int, student_id: int) -> list[dict[str, Any]]:
    """学生端可读课程列表（含本人掌握度统计）。"""
    courses = list(_student_visible_courses_qs(org_id))
    if not courses:
        return []

    course_ids = [c.id for c in courses]
    nodes = list(
        KnowledgeNode.objects.filter(
            course_id__in=course_ids,
            deprecated_at__isnull=True,
            status="ACTIVE",
        ).values("id", "course_id")
    )
    nodes_by_course: dict[int, list[int]] = {}
    all_node_ids: list[int] = []
    for n in nodes:
        cid = int(n["course_id"])
        nid = int(n["id"])
        nodes_by_course.setdefault(cid, []).append(nid)
        all_node_ids.append(nid)

    edge_counts = dict(
        KnowledgeEdge.objects.for_org(org_id)
        .filter(
            from_node__course_id__in=course_ids,
            to_node__course_id__in=course_ids,
            relation__in=[KnowledgeRelation.PREREQUISITE, KnowledgeRelation.RELATED],
        )
        .values("from_node__course_id")
        .annotate(c=Count("id"))
        .values_list("from_node__course_id", "c")
    )

    m_map = _node_mastery_map(org_id=org_id, node_ids=all_node_ids, student_id=student_id)

    items: list[dict[str, Any]] = []
    for c in courses:
        nids = nodes_by_course.get(c.id, [])
        if not nids:
            continue
        mastered = learning = weak = untested = 0
        for nid in nids:
            m, conf = m_map.get(nid, (None, None))
            lvl = _mastery_level(m, conf)
            if lvl == "MASTERED":
                mastered += 1
            elif lvl == "LEARNING":
                learning += 1
            elif lvl == "WEAK":
                weak += 1
            else:
                untested += 1
        sampled = mastered + learning + weak
        items.append({
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "node_count": len(nids),
            "edge_count": int(edge_counts.get(c.id, 0)),
            "sampled_count": sampled,
            "mastered_count": mastered,
            "learning_count": learning,
            "weak_count": weak,
            "untested_count": untested,
        })

    items.sort(key=lambda x: (-x["sampled_count"], -x["edge_count"], x["id"]))
    return items


def student_course_graph(
    *,
    org_id: int,
    course: Course,
    student_id: int,
) -> dict[str, Any]:
    """学生个人知识图谱（锁死单生掌握度，剥离教师备课题目数）。"""
    raw = course_graph(org_id=org_id, course=course, student_id=student_id)
    mastered = learning = weak = untested = 0
    nodes_out: list[dict[str, Any]] = []
    for n in raw["nodes"]:
        lvl = n["mastery_level"]
        if lvl == "MASTERED":
            mastered += 1
        elif lvl == "LEARNING":
            learning += 1
        elif lvl == "WEAK":
            weak += 1
        else:
            untested += 1
        nodes_out.append({
            "id": n["id"],
            "code": n["code"],
            "name": n["name"],
            "chapter_id": n["chapter_id"],
            "chapter_name": n["chapter_name"],
            "task_id": n["task_id"],
            "task_name": n["task_name"],
            "exam_weight": n["exam_weight"],
            "entry_count": n["entry_count"],
            "mastery": n["mastery"],
            "confidence": n["confidence"],
            "mastery_level": lvl,
        })

    return {
        "course": raw["course"],
        "chapters": raw["chapters"],
        "nodes": nodes_out,
        "edges": raw["edges"],
        "stats": {
            "node_count": len(nodes_out),
            "edge_count": len(raw["edges"]),
            "mastered_count": mastered,
            "learning_count": learning,
            "weak_count": weak,
            "untested_count": untested,
        },
    }


def student_node_trace_weak(
    *,
    org_id: int,
    node: KnowledgeNode,
    student_id: int,
    max_depth: int = 3,
) -> dict[str, Any]:
    """学生端薄弱前置溯源 + 该点已发布(ACTIVE)知识卡正文。"""
    depth_limit = max(1, min(int(max_depth or 3), 5))
    dist: dict[int, int] = {node.id: 0}
    edge_ids: set[int] = set()
    frontier = deque([(node.id, 0)])

    while frontier:
        cur_id, depth = frontier.popleft()
        if depth >= depth_limit:
            continue
        pre_edges = list(
            KnowledgeEdge.objects.for_org(org_id)
            .filter(to_node_id=cur_id, relation=KnowledgeRelation.PREREQUISITE)
            .values("id", "from_node_id")
        )
        for pe in pre_edges:
            edge_ids.add(int(pe["id"]))
            pid = int(pe["from_node_id"])
            if pid not in dist:
                dist[pid] = depth + 1
                frontier.append((pid, depth + 1))

    m_map = _node_mastery_map(org_id=org_id, node_ids=list(dist.keys()), student_id=student_id)
    nodes_qs = KnowledgeNode.objects.for_org(org_id).filter(id__in=dist.keys())
    chain_nodes: list[dict[str, Any]] = []
    for n in nodes_qs:
        m, conf = m_map.get(n.id, (None, None))
        ml = _mastery_level(m, conf)
        chain_nodes.append({
            "id": n.id,
            "name": n.name,
            "is_target": n.id == node.id,
            "depth": dist[n.id],
            "mastery": m,
            "confidence": conf,
            "mastery_level": ml,
        })

    # 按从远端基础前置到当前目标点排序（同层优先展示薄弱点）
    level_rank = {"WEAK": 0, "LEARNING": 1, "UNTESTED": 2, "MASTERED": 3}
    ordered_chain = sorted(
        chain_nodes,
        key=lambda x: (1 if x["is_target"] else 0, -x["depth"], level_rank.get(x["mastery_level"], 9), x["id"]),
    )

    cards_qs = (
        KnowledgeEntry.objects.filter(
            entry_links__node=node,
            status=KnowledgeEntryStatus.ACTIVE,
            deleted_at__isnull=True,
        )
        .distinct()
        .order_by("-updated_at", "-id")[:3]
    )
    cards = [
        {
            "id": c.id,
            "title": c.title,
            "entry_type": c.entry_type,
            "content": c.content,
            "source_ref": c.source_ref,
        }
        for c in cards_qs
    ]

    return {
        "target_node_id": node.id,
        "node_ids": sorted(dist.keys()),
        "edge_ids": sorted(edge_ids),
        "ordered_chain": ordered_chain,
        "cards": cards,
    }
