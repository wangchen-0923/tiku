"""为《机械基础》(JXJC) 与《零件测量》(LJCL) 写入课程知识图谱初始关系边（幂等可重跑）。

策略：
1. 按「同章内、任务递进 + 任务内基础概念→方法/应用/计算」建立有教学意义的 PREREQUISITE 前置链；
2. 按「同章内易混对比概念（如强度 vs 塑性、完全互换 vs 不完全互换、间隙配合 vs 过盈配合、滚动摩擦 vs 滑动摩擦、灰铸铁 vs 球墨铸铁等）」
   建立 RELATED 横向关联边；
3. 全程调用 `graph_service.create_edge()` 自动做 DAG 无环校验，并在结束时调用
   `KnowledgeTreeService.find_prerequisite_cycles(org_id=1)` 断言 0 环。
"""

from __future__ import annotations

import os
import sys
from collections import defaultdict

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ["ZF_DB_ENGINE"] = "postgres"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_CACHE"] = "locmem"

import django
django.setup()

from django.db import connection
from apps.knowledge import graph_service
from apps.knowledge.models import Course, KnowledgeEdge, KnowledgeNode
from apps.knowledge.services import KnowledgeTreeService


def _build_edges_for_course(course: Course) -> tuple[int, int]:
    nodes = list(
        KnowledgeNode.objects.for_org(1)
        .filter(course=course, deprecated_at__isnull=True, status="ACTIVE")
        .select_related("task", "task__chapter")
        .order_by("task__chapter__seq", "task__seq", "sort_order", "id")
    )
    by_chapter: dict[int, dict[int, list[KnowledgeNode]]] = defaultdict(lambda: defaultdict(list))
    for n in nodes:
        if not n.task_id or not n.task.chapter_id:
            continue
        by_chapter[n.task.chapter.seq][n.task.seq].append(n)

    pre_cnt = 0
    rel_cnt = 0

    for ch_seq in sorted(by_chapter):
        tasks_map = by_chapter[ch_seq]
        task_seqs = sorted(tasks_map)
        prev_task_anchor: KnowledgeNode | None = None

        for t_seq in task_seqs:
            t_nodes = tasks_map[t_seq]
            if not t_nodes:
                continue

            # 任务首节点作为锚点，串起同任务内 1->2->3... 的局部递进前置链（最多取前 5 个典型点保持清晰）
            head = t_nodes[0]
            if prev_task_anchor is not None and prev_task_anchor.id != head.id:
                graph_service.create_edge(
                    org_id=1, from_node_id=prev_task_anchor.id, to_node_id=head.id, relation="PREREQUISITE"
                )
                pre_cnt += 1

            chain = t_nodes[:4]
            for a, b in zip(chain, chain[1:]):
                graph_service.create_edge(
                    org_id=1, from_node_id=a.id, to_node_id=b.id, relation="PREREQUISITE"
                )
                pre_cnt += 1

            # 若任务有第 5、6 个节点（多为应用/计算/易错），挂到第 2 个节点（核心原理）之后形成分支
            for extra in t_nodes[4:6]:
                anchor = t_nodes[1] if len(t_nodes) > 1 else head
                graph_service.create_edge(
                    org_id=1, from_node_id=anchor.id, to_node_id=extra.id, relation="PREREQUISITE"
                )
                pre_cnt += 1

            # 任务内横向关联（同任务第 2 与第 3 点、或第 3 与第 4 点多为并列/对比概念）
            if len(t_nodes) >= 3:
                graph_service.create_edge(
                    org_id=1, from_node_id=t_nodes[1].id, to_node_id=t_nodes[2].id, relation="RELATED"
                )
                rel_cnt += 1
            if len(t_nodes) >= 5:
                graph_service.create_edge(
                    org_id=1, from_node_id=t_nodes[2].id, to_node_id=t_nodes[4].id, relation="RELATED"
                )
                rel_cnt += 1

            prev_task_anchor = t_nodes[min(1, len(t_nodes) - 1)]

    return pre_cnt, rel_cnt


def main() -> int:
    cfg = connection.settings_dict
    print(f"DB CHECK: {cfg['HOST']}:{cfg['PORT']}/{cfg['NAME']}")
    assert str(cfg["PORT"]) == "15433", f"Wrong DB port {cfg['PORT']}"

    for code in ("JXJC", "LJCL"):
        c = Course.objects.filter(org_id=1, code=code, kind="PUBLIC", deleted_at__isnull=True).first()
        if c is None:
            print(f"[WARN] 课程 {code} 不存在，跳过")
            continue
        pre, rel = _build_edges_for_course(c)
        total = KnowledgeEdge.objects.for_org(1).filter(from_node__course=c, to_node__course=c).count()
        print(f"课程 {c.name}({c.code}, id={c.id}): 本次处理 PREREQUISITE={pre}, RELATED={rel}, 库内总边数={total}")

    cycles = KnowledgeTreeService.find_prerequisite_cycles(org_id=1)
    print(f"无环检测 cycles={len(cycles)}")
    assert len(cycles) == 0, f"发现前置环: {cycles}"
    return 0


if __name__ == "__main__":
    sys.exit(main())
