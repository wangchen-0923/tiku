"""知识体系 · 只读查询。

★ 分层职责（见 01 文档）：本层**只读**，返回 QuerySet 或 dataclass。
  禁止任何写操作。

★ 树结构与编码的关系：
    course.code = JXJC
      chapter.code = JXJC-C01       ← 章号两位补零
        task.code  = JXJC-C01-T01   ← 章内任务号两位补零
          node.code = JXJC-C01-T01-K01
  编码生成在 `services.KnowledgeCodeService`，本层只读。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.db.models import Count, Q, QuerySet, Sum

from apps.common.constants import KB_MIN_ENTRIES, KnowledgeEntryStatus
from apps.knowledge.models import (
    Chapter,
    ChapterKnowledge,
    Course,
    KnowledgeEdge,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
    Task,
    TaskKnowledge,
)


# ══════════════════════════════════════════════════════════════
#  返回结构
# ══════════════════════════════════════════════════════════════


@dataclass
class NodeBrief:
    """知识点的轻量视图（用于树渲染与下拉选择）。"""

    id: int
    code: str
    name: str
    task_id: int | None
    task_name: str
    chapter_seq: int | None
    chapter_name: str
    seq_in_task: int | None
    exam_weight: float
    question_count: int = 0
    entry_count: int = 0

    @property
    def kb_sufficient(self) -> bool:
        """知识库依据是否充足（AI 生题门禁）。"""
        return self.entry_count >= KB_MIN_ENTRIES


@dataclass
class CourseTree:
    """课程完整树的聚合结果。"""

    course: Course
    chapters: list[dict[str, Any]] = field(default_factory=list)

    @property
    def chapter_count(self) -> int:
        return len(self.chapters)

    @property
    def task_count(self) -> int:
        return sum(len(c["tasks"]) for c in self.chapters)

    @property
    def node_count(self) -> int:
        return sum(len(t["nodes"]) for c in self.chapters for t in c["tasks"])


@dataclass
class KbHealth:
    """知识库健康度（覆盖率 / 利用率 / 引用率 / 采纳效率）。

    ★ 四个比例各自回答一个不同的问题，**不要合成一个分数**：
      · `coverage`          知识点里有多少条内容 → 「够不够出题」
      · `utilisation`       条目里有多少被采纳过 → 「有多少内容真产出过题」
      · `citation_rate`     条目里有多少被引用过 → 「有多少内容真被用上」
      · `adoption_efficiency` 被引用的量里有多大比例过审 → 「依据写得好不好」

    ★ 引用高、采纳低 = 依据含糊或模型在乱引。这是最好的诊断信号，
      合成一个「健康分」就看不到它了。
    """

    total_nodes: int
    covered_nodes: int
    total_entries: int
    adopted_entries: int
    #: 被引用过的条目数（`cited_count > 0`）
    cited_entries: int = 0
    #: 全部 ACTIVE 条目的 `cited_count` 之和（采纳效率的分母）
    cited_total: int = 0
    #: 全部 ACTIVE 条目的 `adopted_count` 之和（采纳效率的分子）
    adopted_total: int = 0

    @property
    def coverage(self) -> float:
        """覆盖率 = 有 ACTIVE 条目的知识点 / 全部知识点。"""
        if not self.total_nodes:
            return 0.0
        return self.covered_nodes / self.total_nodes

    @property
    def utilisation(self) -> float:
        """利用率 = 被 AI 采纳过的条目 / 全部条目。"""
        if not self.total_entries:
            return 0.0
        return self.adopted_entries / self.total_entries

    @property
    def citation_rate(self) -> float:
        """引用率 = 被引用过的条目 / 全部条目。

        ★ 这是「引证契约到底生效没有」的唯一直接证据。
          契约上线前它是 0（没有任何写入点），上线后必须 > 0；
          否则说明模型在申报、代码没在记，或者压根没落库成功。
        """
        if not self.total_entries:
            return 0.0
        return self.cited_entries / self.total_entries

    @property
    def adoption_efficiency(self) -> float:
        """采纳效率 = 过审题数 / 引用次数。

        ★ 分母为 0 返回 0.0 而不是 1.0：从没被引用过时，
          「效率」是没有意义的，给 1 会让人以为依据质量满分。
        """
        if not self.cited_total:
            return 0.0
        return self.adopted_total / self.cited_total

    @property
    def is_sufficient_for_generation(self) -> bool:
        """整体是否够支撑 AI 生题（覆盖率阈值可配，此处按 0.6）。"""
        return self.coverage >= 0.60


# ══════════════════════════════════════════════════════════════
#  课程
# ══════════════════════════════════════════════════════════════


class CourseSelector:
    """课程只读查询。"""

    @staticmethod
    def get(org_id: int, course_id: int) -> Course | None:
        return Course.objects.for_org(org_id).filter(pk=course_id).first()

    @staticmethod
    def by_code(org_id: int, code: str) -> Course | None:
        """按课程编码查。★ 编码是内部稳定标识，跨机构对齐也用它。"""
        return Course.objects.for_org(org_id).filter(code=code).first()

    @staticmethod
    def list_active(org_id: int, major_id: int | None = None) -> QuerySet[Course]:
        qs = Course.objects.for_org(org_id).filter(status="ACTIVE")
        if major_id:
            qs = qs.filter(major_id=major_id)
        return qs.order_by("sort_order", "id")

    @staticmethod
    def templates() -> QuerySet[Course]:
        """平台模板课程（可直接深拷贝到机构）。"""
        return Course._base_manager.filter(
            org__isnull=True, is_template=True, deleted_at__isnull=True
        )


# ══════════════════════════════════════════════════════════════
#  章 / 任务
# ══════════════════════════════════════════════════════════════


class ChapterSelector:
    """章只读查询。"""

    @staticmethod
    def by_course(org_id: int, course_id: int) -> QuerySet[Chapter]:
        return (
            Chapter.objects.for_org(org_id)
            .filter(course_id=course_id)
            .order_by("part_seq", "seq")
        )

    @staticmethod
    def by_seq(org_id: int, course_id: int, seq: int) -> Chapter | None:
        """按章号查。★ 题库章节号 `X.Y` 的 X 就是它。"""
        return (
            Chapter.objects.for_org(org_id)
            .filter(course_id=course_id, seq=seq)
            .first()
        )

    @staticmethod
    def group_by_part(org_id: int, course_id: int) -> dict[str, list[Chapter]]:
        """按「篇」分组。

        ★ 篇不是独立实体，是 `chapter` 的属性（`part_seq` + `part_name`）。
          树形展示时按此分组渲染。
        """
        out: dict[str, list[Chapter]] = {}
        for ch in ChapterSelector.by_course(org_id, course_id):
            key = ch.part_name or "未分篇"
            out.setdefault(key, []).append(ch)
        return out


class TaskSelector:
    """任务只读查询。"""

    @staticmethod
    def by_chapter(org_id: int, chapter_id: int) -> QuerySet[Task]:
        return (
            Task.objects.for_org(org_id)
            .filter(chapter_id=chapter_id)
            .order_by("seq")
        )

    @staticmethod
    def by_course(org_id: int, course_id: int) -> QuerySet[Task]:
        return (
            Task.objects.for_org(org_id)
            .filter(course_id=course_id)
            .select_related("chapter")
            .order_by("chapter__part_seq", "chapter__seq", "seq")
        )

    @staticmethod
    def resolve_by_chapter_raw(
        org_id: int,
        course_id: int,
        chapter_raw: str,
        *,
        overrides: dict[str, str] | None = None,
    ) -> Task | None:
        """把题库章节号 `X.Y` 解析成任务。

        ★ **Y 是任务号，不是节号**（见 02 文档 4.3 的关键约定）。
          这是导入与组卷都依赖的映射，实现只此一处，避免各处自行解析。

        ★ `overrides` 是**章节号 → 任务编码**的特例映射，用于处理
          题库编号与知识体系不一致的历史遗留。例如机械基础的题库里
          `4.3` 是 69 道「润滑与密封」题——编题时该内容还是**附录**，
          不在章号体系内，所以被编成了 `4.3`；现在它是第六章（`C06`）。
          调用方应显式传入 override 表，而不是让本方法内置某门课的特例。

        返回 None 表示映射不存在——调用方**不得静默跳过**，
        必须进异常清单（历史上 `4.3` 就因此被误判为「无法归类」）。
        """
        key = (chapter_raw or "").strip()
        if overrides and key in overrides:
            return Task.objects.for_org(org_id).filter(
                code=overrides[key], course_id=course_id
            ).first()

        import re

        m = re.fullmatch(r"(\d+)\.(\d+)", key)
        if not m:
            return None
        ch_seq, task_seq = int(m.group(1)), int(m.group(2))
        return (
            Task.objects.for_org(org_id)
            .filter(course_id=course_id, chapter__seq=ch_seq, seq=task_seq)
            .first()
        )

    @staticmethod
    def unmapped_chapter_raws(
        org_id: int,
        course_id: int,
        raws: list[str],
        *,
        overrides: dict[str, str] | None = None,
    ) -> list[str]:
        """批量查出无法映射的章节号。★ 导入前的预检。"""
        return [
            r for r in raws
            if TaskSelector.resolve_by_chapter_raw(
                org_id, course_id, r, overrides=overrides
            ) is None
        ]


# ══════════════════════════════════════════════════════════════
#  知识点
# ══════════════════════════════════════════════════════════════


class KnowledgeNodeSelector:
    """知识点只读查询。"""

    @staticmethod
    def get(org_id: int, node_id: int) -> KnowledgeNode | None:
        return (
            KnowledgeNode.objects.for_org(org_id)
            .filter(pk=node_id)
            .select_related("course", "task", "task__chapter")
            .first()
        )

    @staticmethod
    def by_code(org_id: int, code: str) -> KnowledgeNode | None:
        return KnowledgeNode.objects.for_org(org_id).filter(code=code).first()

    @staticmethod
    def by_task(org_id: int, task_id: int) -> QuerySet[KnowledgeNode]:
        return (
            KnowledgeNode.objects.for_org(org_id)
            .filter(task_id=task_id)
            .order_by("sort_order", "seq_in_task")
        )

    @staticmethod
    def by_chapter(org_id: int, chapter_id: int) -> QuerySet[KnowledgeNode]:
        return (
            KnowledgeNode.objects.for_org(org_id)
            .filter(task__chapter_id=chapter_id)
            .order_by("task__seq", "sort_order")
        )

    @staticmethod
    def by_course(org_id: int, course_id: int) -> QuerySet[KnowledgeNode]:
        return (
            KnowledgeNode.objects.for_org(org_id)
            .filter(course_id=course_id)
            .select_related("task", "task__chapter")
            .order_by("task__chapter__seq", "task__seq", "sort_order")
        )

    @staticmethod
    def by_ids(org_id: int, node_ids: list[int]) -> QuerySet[KnowledgeNode]:
        return KnowledgeNode.objects.for_org(org_id).filter(id__in=node_ids)

    @staticmethod
    def multi_task_nodes(org_id: int, course_id: int) -> QuerySet[KnowledgeNode]:
        """被**多个任务**关联的知识点。

        ★ 知识点按名称去重后，同名知识点会被多个任务复用（实测 64 处）。
          这些题在按任务抽题时会被重复计入，做学情聚合时要靠
          `task_knowledge` 去重，不能只看 `knowledge_node.task`。
        """
        multi_ids = (
            TaskKnowledge.objects.for_org(org_id)
            .values("knowledge_node_id")
            .annotate(n=Count("task_id"))
            .filter(n__gt=1)
            .values_list("knowledge_node_id", flat=True)
        )
        return KnowledgeNode.objects.for_org(org_id).filter(
            course_id=course_id, id__in=[i for i in multi_ids if i]
        )

    # ── 树 ──
    @staticmethod
    def tree(org_id: int, course_id: int) -> CourseTree:
        """构建整棵课程树。

        ★ 层级：课程 → 章（含篇属性）→ 任务 → 知识点。
          一次查全量再在内存里组装，避免 N+1。
        """
        course = CourseSelector.get(org_id, course_id)
        if course is None:
            raise ValueError(f"课程 {course_id} 不存在或不属于机构 {org_id}")

        chapters = list(ChapterSelector.by_course(org_id, course_id))
        tasks = list(
            Task.objects.for_org(org_id)
            .filter(course_id=course_id)
            .order_by("seq")
        )
        nodes = list(
            KnowledgeNode.objects.for_org(org_id)
            .filter(course_id=course_id)
            .order_by("sort_order", "seq_in_task")
        )

        nodes_by_task: dict[int, list[KnowledgeNode]] = {}
        for n in nodes:
            if n.task_id:
                nodes_by_task.setdefault(n.task_id, []).append(n)
        tasks_by_chapter: dict[int, list[Task]] = {}
        for t in tasks:
            tasks_by_chapter.setdefault(t.chapter_id, []).append(t)

        tree = CourseTree(course=course)
        for ch in chapters:
            ch_d = {
                "id": ch.id, "seq": ch.seq, "code": ch.code, "name": ch.name,
                "part_seq": ch.part_seq, "part_name": ch.part_name,
                "tasks": [],
            }
            for t in tasks_by_chapter.get(ch.id, []):
                t_d = {
                    "id": t.id, "seq": t.seq, "code": t.code, "name": t.name,
                    "is_practical": t.is_practical,
                    "nodes": [
                        {
                            "id": n.id, "code": n.code, "name": n.name,
                            "seq_in_task": n.seq_in_task,
                            "exam_weight": float(n.exam_weight),
                        }
                        for n in nodes_by_task.get(t.id, [])
                    ],
                }
                ch_d["tasks"].append(t_d)
            tree.chapters.append(ch_d)
        return tree

    @staticmethod
    def question_counts(
        org_id: int, node_ids: list[int], *, scope_user=None,
    ) -> dict[int, int]:
        """每个知识点下**可见的**题目数。

        ★★ 为什么 `scope_user` 必须传（V-167 第三处，2026-11-22）：

          这个数字出现在「知识点批量补标」页左栏（「金属材料性能 13 题」）
          与知识体系页。不按人收窄时，教师看到的是**全校**的题数 ——
          实测教师账号看到 13/8/29 题，点进右栏「暂无数据」，
          因为他自己的题是 0。数字与列表再一次分叉，而且不报错。

        ★ 顺手修的一处：原来没排除**软删题**。
          `QuestionKnowledge` 的关联行在题目软删后仍然存在，
          从关联表 join 过去不会自动套用 `Question.objects` 的默认管理器
          —— 不显式写 `question__deleted_at__isnull=True`，
          删掉的题会一直算在「这个知识点有几题」里。

        ★★ 只数**本机构题库里**的题（`bank.org = 本机构`，2026-11-23，V-183）：
          这里原来连公共库题一起数，而「覆盖缺口」`kp_gap()` 只数本校私有题。
          于是同一个节点在左栏写「1 题」、在顶部缺口里又被算成「0 题的知识点」
          —— 首页卡片的 463 与逐课程汇总的 462 就是这么差出来的 1（同一屏两个口径）。
          公共题的 `bank.org` 是**平台机构**（提交到公共库后归属就变了），
          把它算进本机构节点的题量，既与组卷池（公共题走另一条通道）不一致，
          也让缺口虚低。判据写 `bank.org = 本机构` 而不是 `kind=PRIVATE`，
          是为了让**平台机构自己**看公共课程树时题量不为 0（那是同一个口径的必然结果）。
        """
        from apps.questionbank.models import QuestionKnowledge

        if not node_ids:
            return {}

        qs = (
            QuestionKnowledge.objects.for_org(org_id)
            .filter(
                knowledge_node_id__in=node_ids,
                question__deleted_at__isnull=True,
                # ★ 与 `QuestionSelector.kp_gap()` 同一句过滤：只数
                #   **题库属于本机构**的题（见方法 docstring）
                question__bank__org_id=org_id,
            )
        )
        if scope_user is not None:
            qs = qs.filter(question__created_by=scope_user)
        return {
            row["knowledge_node_id"]: row["n"]
            for row in qs.values("knowledge_node_id").annotate(n=Count("id"))
        }

    @staticmethod
    def briefs(org_id: int, course_id: int, *, scope_user=None) -> list[NodeBrief]:
        """带题量与条目数的知识点清单。★ 教师选知识点时用。

        ★ `scope_user`：题量按**当前用户可见的题**算，见 `question_counts()`。
        """
        nodes = list(KnowledgeNodeSelector.by_course(org_id, course_id))
        node_ids = [n.id for n in nodes]

        # ★ 聚合必须 `values(...).annotate(...)`，不能 `values_list(...).annotate(...)`
        #   ——后者在 Django 里语义不对（values_list 会改变后续 annotate 的分组依据）。
        q_counts = KnowledgeNodeSelector.question_counts(
            org_id, node_ids, scope_user=scope_user)
        # ★ `entry__deleted_at__isnull=True` 必须带上：关联表没有
        #   `deleted_at`，默认管理器不会排除「条目已软删、关联行还在」的行。
        #   漏了它的直接后果是「卡片说 4 条、明细只列 3 条」。
        e_counts = {
            row["node_id"]: row["n"]
            for row in KnowledgeEntryNode.objects.for_org(org_id)
            .filter(
                node_id__in=node_ids,
                entry__status=KnowledgeEntryStatus.ACTIVE,
                entry__deleted_at__isnull=True,
            )
            .values("node_id")
            .annotate(n=Count("id"))
        }

        out: list[NodeBrief] = []
        for n in nodes:
            out.append(
                NodeBrief(
                    id=n.id, code=n.code, name=n.name,
                    task_id=n.task_id,
                    task_name=n.task.name if n.task else "",
                    chapter_seq=n.task.chapter.seq if n.task and n.task.chapter else None,
                    chapter_name=n.task.chapter.name if n.task and n.task.chapter else "",
                    seq_in_task=n.seq_in_task,
                    exam_weight=float(n.exam_weight),
                    question_count=q_counts.get(n.id, 0),
                    entry_count=e_counts.get(n.id, 0),
                )
            )
        return out

    @staticmethod
    def nodes_lacking_kb(org_id: int, course_id: int, *,
                         scope_user=None) -> list[NodeBrief]:
        """知识库依据不足的知识点。★ AI 生题门禁的前置检查。"""
        return [b for b in KnowledgeNodeSelector.briefs(
                    org_id, course_id, scope_user=scope_user)
                if not b.kb_sufficient]

    # ── 前置关系（学情「前置追溯只一层」依赖它）──
    @staticmethod
    def prerequisites(org_id: int, node_id: int) -> QuerySet[KnowledgeNode]:
        """直接前置知识点（一层）。"""
        ids = (
            KnowledgeEdge.objects.for_org(org_id)
            .filter(to_node_id=node_id, relation="PREREQUISITE")
            .values_list("from_node_id", flat=True)
        )
        return KnowledgeNode.objects.for_org(org_id).filter(id__in=[i for i in ids if i])

    @staticmethod
    def prerequisite_chain(
        org_id: int, node_id: int, max_depth: int = 1
    ) -> list[KnowledgeNode]:
        """前置追溯。

        ★ 默认**只追一层**——设计文档明确要求「前置追溯只一层」。
          追多层会让薄弱点清单迅速膨胀，教师无法处理。
          真要深追必须显式传 `max_depth`，并自行承担结果规模。
        """
        out: list[KnowledgeNode] = []
        seen: set[int] = {node_id}
        frontier = [node_id]
        for _ in range(max_depth):
            nxt: list[int] = []
            for nid in frontier:
                for pre in KnowledgeNodeSelector.prerequisites(org_id, nid):
                    if pre.id not in seen:
                        seen.add(pre.id)
                        out.append(pre)
                        nxt.append(pre.id)
            frontier = nxt
            if not frontier:
                break
        return out


# ══════════════════════════════════════════════════════════════
#  知识库
# ══════════════════════════════════════════════════════════════


class KnowledgeEntrySelector:
    """知识库条目只读查询。"""

    @staticmethod
    def get(org_id: int, entry_id: int) -> KnowledgeEntry | None:
        return KnowledgeEntry.objects.for_org(org_id).filter(pk=entry_id).first()

    @staticmethod
    def by_node(
        org_id: int,
        node_id: int,
        *,
        status: str = KnowledgeEntryStatus.ACTIVE,
        entry_types: list[str] | None = None,
    ) -> QuerySet[KnowledgeEntry]:
        """按知识点取条目。★ AI 生题的检索入口。"""
        qs = KnowledgeEntry.objects.for_org(org_id).filter(
            entry_links__node_id=node_id
        )
        if status:
            qs = qs.filter(status=status)
        if entry_types:
            qs = qs.filter(entry_type__in=entry_types)
        return qs.distinct()

    @staticmethod
    def search_active_cards(org_id: int, user, q: str, limit: int = 20):
        """P2 绑卡搜索：同机构 ACTIVE、ORG 或本人 PERSONAL，标题/正文包含 q。"""
        from django.db.models import Q

        term = (q or "").strip()
        if not term:
            return KnowledgeEntry.objects.none()
        qs = KnowledgeEntry.objects.filter(
            org_id=org_id, status=KnowledgeEntryStatus.ACTIVE,
            deleted_at__isnull=True,
        ).filter(Q(visibility="ORG") | Q(created_by_id=getattr(user, "pk", None)))
        return qs.filter(Q(title__icontains=term) | Q(content__icontains=term))

    @staticmethod
    def by_chapter(org_id: int, chapter_id: int) -> QuerySet[KnowledgeEntry]:
        return KnowledgeEntry.objects.for_org(org_id).filter(chapter_id=chapter_id)

    @staticmethod
    def unmatched(
        org_id: int, *, course_id: int | None = None,
        status: str = KnowledgeEntryStatus.ACTIVE,
    ) -> QuerySet[KnowledgeEntry]:
        """**待匹配**（没有任何知识点关联）的条目。

        ★ 2026-12-01：知识卡允许先入库再挂点。这里的判据是「关联表里一行都没有」——
          不给条目加 `is_unmatched` 字段：那会与 `entry_links` 形成两份真相，
          删关系时忘了改标记就会互相打架。
        ★ 待匹配条目不会被 `by_node()` 取到，因此不会进入 AI 生题检索。
        """
        qs = KnowledgeEntry.objects.for_org(org_id).filter(
            entry_links__isnull=True,
        )
        if course_id:
            qs = qs.filter(course_id=course_id)
        if status:
            qs = qs.filter(status=status)
        return qs

    @staticmethod
    def count_active_for_node(org_id: int, node_id: int) -> int:
        """某知识点的 ACTIVE 条目数。★ KB 门禁判据。"""
        return KnowledgeEntrySelector.by_node(org_id, node_id).count()

    @staticmethod
    def blocking_by_node(
        org_id: int, node_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        """**一批**知识点的「有题」情况，供列表一次性回传可编辑性。

        ★★ 为什么不复用 `KnowledgeEntryService.question_dependency()`：
          那个函数按「一次一个写入动作」设计，每次一条 `COUNT` 查询。
          而在**列表**里对每一行都调一次就是 N+1 —— 一页 100 条、每条
          2 个知识点，就是 200 次查询。这里一次 `GROUP BY` 全算完。

        ★ 口径必须与写入闸门**逐字一致**（否则会出现「列表说能改、
          点下去 409」）：只看本机构、题目未软删、**草稿题也算有题**。
          改这里必须同步改 `question_dependency`，反过来也是。

        返回 `{node_id: {node_id, code, name, question_count}}`；
        没有题的知识点不出现在字典里。
        """
        from django.db.models import Count

        from apps.questionbank.models import QuestionKnowledge

        ids = [int(i) for i in (node_ids or []) if i]
        if not ids:
            return {}

        rows = (
            QuestionKnowledge.objects.for_org(org_id)
            .filter(
                knowledge_node_id__in=ids,
                question__deleted_at__isnull=True,
            )
            .values("knowledge_node_id", "knowledge_node__code",
                    "knowledge_node__name")
            .annotate(n=Count("id", distinct=True))
        )
        return {
            r["knowledge_node_id"]: {
                "node_id": r["knowledge_node_id"],
                "code": r["knowledge_node__code"],
                "name": r["knowledge_node__name"],
                "question_count": r["n"],
            }
            for r in rows
        }

    @staticmethod
    def adopted(org_id: int) -> QuerySet[KnowledgeEntry]:
        """被 AI 采纳过的条目（利用率分子）。"""
        return KnowledgeEntry.objects.for_org(org_id).filter(adopted_count__gt=0)

    # ── 健康度 ──
    @staticmethod
    def health(org_id: int, course_id: int | None = None, *,
               scope_user=None) -> KbHealth:
        """知识库健康度。

        ★ 覆盖率是 AI 生题可用性的**前置条件**——
          覆盖率低的课程，AI 生题会频繁触发 `AI.KB_INSUFFICIENT` 拒绝。

        ★★ `scope_user`（V-173，2026-11-23）：不传 `course_id` 时，
          原来的实现统计**全校所有树**的节点与条目 —— 一人一棵树之后，
          教师打开「知识库健康度」看到的是 465 个知识点 / 1998 条条目，
          而他自己的树是空的。传了 `course_id` 时视图层已断言课程可读，
          这里再按人收窄也不会把公共课程（只读预览）算成自己的资产。
        """
        node_qs = KnowledgeNode.objects.for_org(org_id)
        entry_qs = KnowledgeEntry.objects.for_org(org_id)
        if course_id:
            node_qs = node_qs.filter(course_id=course_id)
            entry_qs = entry_qs.filter(course_id=course_id)
        if scope_user is not None:
            node_qs = node_qs.filter(created_by=scope_user)
            entry_qs = entry_qs.filter(created_by=scope_user)

        total_nodes = node_qs.count()
        covered = (
            KnowledgeEntryNode.objects.for_org(org_id)
            .filter(
                node__in=node_qs,
                entry__status=KnowledgeEntryStatus.ACTIVE,
                # ★ 同 `briefs`：软删的条目不算「覆盖了该知识点」
                entry__deleted_at__isnull=True,
            )
            .values("node_id").distinct().count()
        )
        total_entries = entry_qs.filter(
            status=KnowledgeEntryStatus.ACTIVE
        ).count()
        adopted = entry_qs.filter(
            status=KnowledgeEntryStatus.ACTIVE, adopted_count__gt=0
        ).count()
        cited = entry_qs.filter(
            status=KnowledgeEntryStatus.ACTIVE, cited_count__gt=0
        ).count()
        # ★ 两个总和用一次 aggregate 取，不写两条 SUM 查询：
        #   健康度端点会在每次打开页面时被调，多一条全表聚合没有意义。
        sums = entry_qs.filter(status=KnowledgeEntryStatus.ACTIVE).aggregate(
            c=Sum("cited_count"), a=Sum("adopted_count"),
        )

        return KbHealth(
            total_nodes=total_nodes,
            covered_nodes=covered,
            total_entries=total_entries,
            adopted_entries=adopted,
            cited_entries=cited,
            cited_total=int(sums["c"] or 0),
            adopted_total=int(sums["a"] or 0),
        )

    @staticmethod
    def uncovered_nodes(org_id: int, course_id: int) -> QuerySet[KnowledgeNode]:
        """完全没有条目的知识点。★ 教研补内容的清单。"""
        covered_ids = (
            KnowledgeEntryNode.objects.for_org(org_id)
            .filter(
                entry__status=KnowledgeEntryStatus.ACTIVE,
                entry__deleted_at__isnull=True,
            )
            .values_list("node_id", flat=True)
        )
        return (
            KnowledgeNode.objects.for_org(org_id)
            .filter(course_id=course_id)
            .exclude(id__in=[i for i in covered_ids if i])
            .order_by("task__chapter__seq", "task__seq", "sort_order")
        )
