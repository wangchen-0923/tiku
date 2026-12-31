"""个性化练习生成：抽题降级链路与落库。

★ 分层（与 `generator.py` 的分工）：

    `generator.py` —— **规划**（纯函数）：选目标点、分题位、定难度档
    `services.py`  —— **抽题与落库**：四级优先级 → 两级降级 → 写库

★★ 抽题的四级优先级（10 文档 5.5），**顺序不可颠倒**：

    P1  该生做错过的题的**变式题**（`question_relation.VARIANT`）
        ——最有效的练习形式：同一个知识点的同一个坑，换个数再考一次
    P2  该生近 `practice.exclude_recent_days` 天未做过的题
    P3  其余可用题
    ── 候选为空 → 降级①：放宽难度区间（每次 ±0.5，最多 2 轮）
    ── 仍为空   → 降级②：放宽到同章节其他知识点
    ── 仍为空   → **记缺口并失败，绝不静默用一道不相干的题顶上**

  ★ 最后那条是刻意的：静默顶替会产出一份「看起来完整、实则部分题与
    目标知识点无关」的卷子，而老师不会逐题核对。

★ 降级顺序与组卷一致（09 文档 §4.1）：**先放宽难度，后放宽知识点**。
  教学上「考不到该考的内容」比「难度不准」严重。
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import audit_log
from apps.common.config import get_config
from apps.common.constants import ComposeMode
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.practice.generator import (
    BAND_CN,
    InsufficientBankError,
    MasteryInfo,
    SlotPlan,
    SourceItem,
    StructureConstraintError,
    build_reason,
    build_seed,
    check_quota_sums,
    check_structure,
    plan_slots,
    select_target_nodes,
    summarize_reasons,
)

logger = logging.getLogger(__name__)

A_PRACTICE_GENERATE = "practice.generate"
A_PRACTICE_APPROVE = "practice.approve"
A_PRACTICE_PUBLISH = "practice.publish"

#: 变式题的来源窗口：只看近半年的错题（更早的错题多半已不是当前弱点）
WRONG_LOOKBACK_DAYS = 180

TAG_VARIANT = "VARIANT"
TAG_FRESH = "FRESH"
TAG_REPEAT = "REPEAT"
TAG_RELAXED_DIFF = "RELAXED_DIFFICULTY"
TAG_RELAXED_NODE = "RELAXED_KNOWLEDGE"
TAG_ANY_DIFFICULTY = "ANY_DIFFICULTY"
TAG_CROSS_CHAPTER = "CROSS_CHAPTER"

#: `gen_config.constraint` 的取值。
#:
#: ★★★ 2026-10-17 修：这里原来定义了一个**平行的字面量** `STRUCTURE_IDENTICAL`，
#:   而模型侧的权威常量是 `practice.models.STRUCTURE_CONSTRAINT`
#:   （= `"SAME_STRUCTURE_AS_SOURCE"`，10 文档与模型 docstring 写的都是它）。
#:
#:   后果（实测）：写库写的是 `STRUCTURE_IDENTICAL`，而
#:   `PracticeSet.is_structure_constrained` 拿 `SAME_STRUCTURE_AS_SOURCE` 比
#:   → **恒为 `False`**。所有以该属性判断「这份练习承诺了结构一致」的路径
#:   永远走「不承诺」分支，而且**不报错**。
#:
#:   ★ 教训与「同一个阈值不得有两份定义」是同一条：**同一个语义只能有一个常量**。
#:     这里改成从模型常量派生，并把旧字面量保留为**只读别名**（历史行可能存过它）。
from apps.practice.models import STRUCTURE_CONSTRAINT as STRUCTURE_CONSTRAINT

#: 历史别名（曾写入库的旧值）。**不要**再用它写新数据。
STRUCTURE_IDENTICAL = "STRUCTURE_IDENTICAL"


# ══════════════════════════════════════════════════════════════
#  学生的抽题上下文（一次取数，避免 N+1）
# ══════════════════════════════════════════════════════════════


@dataclass
class StudentContext:
    """抽题需要的学生侧数据。

    ★ 一次查完再逐题位用，**不要**在每个题位里各查一遍——
      25 个题位 × 2 次查询 = 50 次往返。
    """

    student_id: int
    #: 近 180 天做错过的题 id
    wrong_question_ids: set[int] = field(default_factory=set)
    #: 近 N 天做过的题 id（抽题时尽量避开）
    recent_question_ids: set[int] = field(default_factory=set)
    #: 错题的变式题 id（含双向）
    variant_question_ids: set[int] = field(default_factory=set)
    #: 同章节知识点：`{node_id: [sibling_node_id, ...]}`
    siblings: dict[int, list[int]] = field(default_factory=dict)
    #: 同课程知识点（跨章节兜底用）：`{node_id: [course_node_id, ...]}`
    course_nodes: dict[int, list[int]] = field(default_factory=dict)


def _same_parent_or_chapter(parents: set[int], chapters: set[int]):
    """（保留占位）领域层级里没有 parent/chapter，见 `_sibling_nodes`。"""
    raise NotImplementedError("KnowledgeNode 上没有 parent/chapter 字段")


def _sibling_nodes(org_id: int, node_ids: list[int]) -> dict[int, list[int]]:
    """同章节的知识点。

    ★ 领域层级是 **课程 → 章 → 任务 → 知识点**，`KnowledgeNode` 上没有
      `parent_id` / `chapter_id` 字段，只有 `task_id`。
      所以「同章节」的可靠落点是**同一任务下的兄弟知识点**。

      用 `task_id` 而不是 `code` 前缀（`JXJC-C01-T01-K01`）：
      前缀解析要处理编码格式变化，而外键是结构化的、不会漂移。
    """
    from apps.knowledge.models import KnowledgeNode

    if not node_ids:
        return {}
    rows = list(
        KnowledgeNode.objects.for_org(org_id)
        .filter(pk__in=node_ids)
        .values_list("id", "task_id")
    )
    if not rows:
        return {}

    task_ids = {t for _, t in rows if t}
    pool: dict[int, list[int]] = {}
    if task_ids:
        for nid, tid in (
            KnowledgeNode.objects.for_org(org_id)
            .filter(task_id__in=task_ids, status="ACTIVE")
            .values_list("id", "task_id")
        ):
            pool.setdefault(tid, []).append(nid)

    out: dict[int, list[int]] = {}
    for nid, tid in rows:
        sibs = [i for i in pool.get(tid, []) if i != nid]
        out[nid] = sibs[:200]
    return out


def _course_nodes(org_id: int, node_ids: list[int]) -> dict[int, list[int]]:
    """同**课程**下的知识点（跨章节兜底用）。

    ★ 什么时候才用得到：实测（2026-10-21）节点 6「铸铁的分类与特点」与
      节点 9「整体热处理」**一道填空题都没有**，同章节兄弟节点也没有。
      此时若不跨章节，该题位永远抽不到题 → 整卷不生成（`InsufficientBankError`
      是"全或无"的）→ 老师什么都拿不到。

    ★ 为什么按 task→chapter→course 走外键，而不是解析 `code` 前缀：
      理由同 `_sibling_nodes`——编码会漂移，外键不会。

    ★ 返回的是**排除自身**的列表：自身由上一级（全难度）已经尝试过，
      这里再包含自己只是浪费一次查询。
    """
    from apps.knowledge.models import KnowledgeNode, Task

    if not node_ids:
        return {}
    rows = list(
        KnowledgeNode.objects.for_org(org_id)
        .filter(pk__in=node_ids)
        .values_list("id", "task_id")
    )
    if not rows:
        return {}

    task_ids = {t for _, t in rows if t}
    course_of_task: dict[int, int | None] = {}
    if task_ids:
        course_of_task = dict(
            Task.objects.for_org(org_id)
            .filter(pk__in=task_ids)
            .values_list("id", "chapter__course_id")
        )
    course_of_node = {
        nid: course_of_task.get(tid) for nid, tid in rows
    }
    course_ids = {c for c in course_of_node.values() if c}
    if not course_ids:
        return {}

    pool: dict[int, list[int]] = {}
    for nid, cid in (
        KnowledgeNode.objects.for_org(org_id)
        .filter(task__chapter__course_id__in=course_ids, status="ACTIVE")
        .values_list("id", "task__chapter__course_id")
    ):
        pool.setdefault(cid, []).append(nid)

    return {
        nid: [i for i in pool.get(cid, []) if i != nid][:400]
        for nid, cid in course_of_node.items()
        if cid
    }


def build_student_context(
    *, org_id: int, student_id: int, node_ids: list[int],
    recent_days: int | None = None,
) -> StudentContext:
    """组装抽题上下文。★ 固定 7 次查询，与题位数无关。

    （错题 / 近期做过 / 变式 ×2 / 同章节 / 同课程 / 节点本身）
    """
    from apps.common.constants import SCORE_FINAL_STATES
    from apps.grading.models import ScoreResult
    from apps.questionbank.models import QuestionRelation
    from apps.response.models import Response

    recent_days = recent_days or int(
        get_config("practice.exclude_recent_days")
    )
    since = timezone.now() - timedelta(days=WRONG_LOOKBACK_DAYS)
    recent_since = timezone.now() - timedelta(days=recent_days)

    wrong = set(
        ScoreResult.objects.for_org(org_id)
        .filter(student_id=student_id, is_correct=False,
                graded_at__gte=since,
                # ★ 只取终态：`NEEDS_REVIEW` 的暂记 0 分不是「答错」，
                #   进错题本会让个性化练习去练一道他可能答对的题。
                state__in=list(SCORE_FINAL_STATES))
        .values_list("paper_item__question_id", flat=True)
    )

    recent = set(
        Response.objects.for_org(org_id)
        .filter(student_id=student_id, superseded_by__isnull=True,
                created_at__gte=recent_since)
        .values_list("paper_item__question_id", flat=True)
    )

    variants: set[int] = set()
    if wrong:
        variants |= set(
            QuestionRelation.objects.for_org(org_id)
            .filter(relation="VARIANT", from_question_id__in=wrong)
            .values_list("to_question_id", flat=True)
        )
        variants |= set(
            QuestionRelation.objects.for_org(org_id)
            .filter(relation="VARIANT", to_question_id__in=wrong)
            .values_list("from_question_id", flat=True)
        )

    return StudentContext(
        student_id=student_id,
        wrong_question_ids=wrong,
        recent_question_ids=recent,
        variant_question_ids=variants,
        siblings=_sibling_nodes(org_id, node_ids),
        course_nodes=_course_nodes(org_id, node_ids),
    )


# ══════════════════════════════════════════════════════════════
#  ★ 抽题
# ══════════════════════════════════════════════════════════════


@dataclass
class PickResult:
    """一个题位的抽题结果。"""

    question_id: int | None
    tag: str = ""
    reason: str = ""
    gap: dict[str, Any] | None = None


def pick_for_slot(
    *,
    org_id: int,
    slot: SlotPlan,
    ctx: StudentContext,
    used_question_ids: set[int],
    rng: random.Random,
    node_name: str = "",
) -> PickResult:
    """为一个题位抽题（10 文档 5.5 的完整四级 + 两级降级）。"""
    from apps.questionbank.selectors import QuestionSelector

    if not slot.target_node_id:
        raise ValidationFailed(detail="题位缺少目标知识点")

    # 候选基座：只走唯一合法出口（保证不含 DRAFT 与未确认配图）
    base = QuestionSelector.usable_for_paper(
        org_id, node_ids=[slot.target_node_id],
        question_types=[slot.qtype],
    ).exclude(id__in=used_question_ids)

    lo, hi = slot.difficulty_range
    in_range = list(
        base.filter(
            difficulty_effective__gte=Decimal(str(lo)),
            difficulty_effective__lte=Decimal(str(hi)),
        )
    )

    # ── P1 变式题 ──
    if get_config("practice.prefer_variant"):
        variants = [q for q in in_range
                    if q.id in ctx.variant_question_ids]
        if variants:
            return _done(_choose(variants, rng), TAG_VARIANT, slot)

    # ── P2 近期未做过 ──
    fresh = [q for q in in_range if q.id not in ctx.recent_question_ids]
    if fresh:
        return _done(_choose(fresh, rng), TAG_FRESH, slot)

    # ── P3 其余 ──
    if in_range:
        return _done(_choose(in_range, rng), TAG_REPEAT, slot)

    # ── 降级① 放宽难度（先放宽难度，后放宽知识点）──
    step = float(get_config("paper.difficulty_relax_step"))
    max_rounds = int(get_config("paper.difficulty_relax_max_rounds"))
    for rnd in range(1, max_rounds + 1):
        lo2 = max(1.0, lo - step * rnd)
        hi2 = min(5.0, hi + step * rnd)
        relaxed = list(
            base.filter(
                difficulty_effective__gte=Decimal(str(lo2)),
                difficulty_effective__lte=Decimal(str(hi2)),
            )
        )
        if relaxed:
            fresh2 = [q for q in relaxed
                      if q.id not in ctx.recent_question_ids]
            pool = fresh2 or relaxed
            return _done(_choose(pool, rng),
                         f"{TAG_RELAXED_DIFF}_{rnd}", slot)

    # ── 降级③ 同知识点 + 全难度区间 ──
    #
    # ★ 为什么需要这一级（2026-10-21 实测）：
    #   题库的难度分布与题位期望可能**完全不重叠**。
    #   节点 1「金属材料性能分类」有 50 道填空题，但难度只有 2.0–3.0，
    #   而题位期望是 [5.0, 5.0]；放宽 2 轮（±1.0）到 [4.0, 5.0] 仍然为空。
    #   此时"同知识点但难度偏低/偏高"远好过"整卷不生成"——
    #   后者老师什么都拿不到，前者至少还能练到该知识点。
    any_diff = list(base)
    if any_diff:
        fresh3 = [q for q in any_diff if q.id not in ctx.recent_question_ids]
        pool3 = fresh3 or any_diff
        return _done(_choose(pool3, rng), TAG_ANY_DIFFICULTY, slot)

    # ── 降级② 放宽知识点（同章节）──
    sibs = ctx.siblings.get(slot.target_node_id) or []
    if sibs:
        sib_pool = list(
            QuestionSelector.usable_for_paper(
                org_id, node_ids=sibs, question_types=[slot.qtype],
            ).exclude(id__in=used_question_ids)[:300]
        )
        if sib_pool:
            return _done(_choose(sib_pool, rng), TAG_RELAXED_NODE, slot)

    # ── 降级④ 跨章节（同课程）+ 同题型 ──
    #
    # ★ 最后一级。触发条件实测存在：节点 6「铸铁的分类与特点」与
    #   节点 9「整体热处理」**一道填空题都没有**，同章节兄弟也没有，
    #   只能跨章节借题。
    #
    # ★ 为什么仍然保留"同题型"约束：题位与源卷结构是一一对应的
    #   （`check_structure` 会校验 seq/qtype/score），换题型会直接破坏结构，
    #   那不是降级而是另一个功能。
    #
    # ★ `reason` 会写明「关联知识点」，老师在练习详情里能看见——
    #   不能让它看起来像"系统认为这就是该知识点的题"。
    if get_config("practice.allow_cross_chapter_fallback"):
        cnodes = ctx.course_nodes.get(slot.target_node_id) or []
        if cnodes:
            wide_pool = list(
                QuestionSelector.usable_for_paper(
                    org_id, node_ids=cnodes, question_types=[slot.qtype],
                ).exclude(id__in=used_question_ids)[:300]
            )
            if wide_pool:
                return _done(_choose(wide_pool, rng), TAG_CROSS_CHAPTER, slot)

    # ── 记缺口（★ 不静默失败）──
    return PickResult(
        question_id=None,
        gap={
            "student_id": ctx.student_id,
            "target_node_id": slot.target_node_id,
            "target_node_name": node_name or str(slot.target_node_id),
            "section_type": slot.qtype,
            "seq": slot.seq,
            "difficulty_range": [lo, hi],
            "reason": "NO_CANDIDATE",
            "message": (
                f"知识点「{node_name or slot.target_node_id}」下题型 "
                f"{slot.qtype}、难度 {lo}–{hi} 无可用题目"
            ),
            "suggestion": "补充该知识点该难度题目，或允许放宽难度/知识点",
        },
    )


def _choose(items: list, rng: random.Random):
    """随机取一道。★ 用调用方的 rng（可复现），不用全局 random。"""
    return items[rng.randrange(len(items))]


def _done(question, tag: str, slot: SlotPlan) -> PickResult:
    return PickResult(
        question_id=question.id,
        tag=tag,
        reason=build_reason(tag, slot.difficulty_band),
    )


# ══════════════════════════════════════════════════════════════
#  掌握度读取
# ══════════════════════════════════════════════════════════════


def load_mastery(*, org_id: int, student_id: int) -> dict[int, MasteryInfo]:
    """读该生的掌握度（只取当前 `calc_version`）。

    ★ 必须按 `calc_version` 过滤：换算法后新旧值不可直接比较，
      混用会让「同一份数据算出两套薄弱点」。
    """
    from apps.analytics.models import KnowledgeMastery

    calc_version = get_config("mastery.calc_version")
    rows = (
        KnowledgeMastery.objects.for_org(org_id)
        .filter(student_id=student_id, calc_version=calc_version)
        .select_related("knowledge_node")
    )
    out: dict[int, MasteryInfo] = {}
    for m in rows:
        node = m.knowledge_node
        out[m.knowledge_node_id] = MasteryInfo(
            node_id=m.knowledge_node_id,
            mastery=float(m.mastery),
            confidence=float(m.confidence),
            exam_weight=float(getattr(node, "exam_weight", 1.0) or 0.0),
            name=getattr(node, "name", "") or "",
        )
    return out


def prereq_of_weak(org_id: int, weak_ids: set[int]) -> set[int]:
    """哪些知识点是「其他薄弱点的前置」。

    命中者排序加权 1.30——补它能连带修好下游。
    """
    from apps.knowledge.models import KnowledgeEdge

    if not weak_ids:
        return set()
    return set(
        KnowledgeEdge.objects.for_org(org_id)
        .filter(relation="PREREQUISITE", to_node_id__in=weak_ids)
        .values_list("from_node_id", flat=True)
    )


# ══════════════════════════════════════════════════════════════
#  服务
# ══════════════════════════════════════════════════════════════


class PracticeService:
    """个性化练习的生成与落库。"""

    @staticmethod
    def _new_serial_no(student_id: int) -> str:
        """生成练习序号 `P{yyyyMMdd}-{student}-{短随机}`。

        · 含日期便于按批次归档纸质卷
        · 含学生 id 便于错发时一眼看出
        · 短随机避免同一天同一学生的并发冲突
          （`uq_practice_set_serial` 唯一约束兜底）

        ★★ 长度约束（2026-10-21 修）：本串固定部分 = 1 + 8 + 1 + 1 + 6 = 17 字符，
          再加学生 id 的位数。原字段是 `max_length=20`，意味着 **id 超过 999
          就写不进去**（id=1593 时 21 字符 → PostgreSQL
          `DataError: value too long for type character varying(20)`）。

          这个缺陷的特征极易误判：小 id 学生（三位数）一切正常，
          一旦超过 999 就 500，且报错是"服务内部错误"。
          字段已放宽到 32（可容 15 位 id），这里不再改格式——
          编号要印在 PDF 页脚供纸质回收对号，可读性优先于省字符。
        """
        day = timezone.localdate().strftime("%Y%m%d")
        return f"P{day}-{student_id}-{uuid.uuid4().hex[:6]}"

    # ── ★ 单生生成 ──
    @staticmethod
    @transaction.atomic
    def generate_for_student(
        *,
        org_id: int,
        student_id: int,
        source_assignment_id: int,
        created_by_id: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """为一个学生生成一份个性化练习。

        ★ `dry_run=True` 只算不写——教师预览用。
          预览必须能在**不产生任何数据**的前提下看到结果，
          否则「预览」就成了「先生成再删」。

        ★ 任一题位抽不到题 → 抛 `InsufficientBankError`，
          **整份作废**（不能生成一份少题的卷子，违反 C11）。
        """
        from apps.assignment.models import Assignment
        from apps.paper.models import Paper, PaperItem
        from apps.paper.services import PaperService
        from apps.practice.models import PracticeSet, PracticeSetItem

        a = (
            Assignment.objects.for_org(org_id)
            .filter(pk=source_assignment_id)
            .select_related("paper")
            .first()
        )
        if a is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="源任务不存在")
        src_paper = a.paper
        if src_paper is None:
            raise ValidationFailed(detail="源任务没有关联试卷")

        src_items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper=src_paper)
            .select_related("question")
            .order_by("seq")
        )
        if not src_items:            raise ValidationFailed(detail="源试卷没有题目，无法生成练习")

        # ── 2. 掌握度 → 目标知识点 ──
        mastery = load_mastery(org_id=org_id, student_id=student_id)
        weak_ids = {
            n for n, m in mastery.items()
            if m.mastery < float(get_config("mastery.weak_threshold"))
            and m.confidence >= float(
                get_config("mastery.min_confidence_for_recommend")
            )
        }
        target = select_target_nodes(
            list(mastery.values()),
            prereq_of_weak=prereq_of_weak(org_id, weak_ids),
        )
        if target.cold_start_blocked or not target.node_ids:
            raise ValidationFailed(
                detail="该生学情数据不足（所有知识点置信度都不够），"
                       "暂不生成个性化练习",
                extra={"cold_start_blocked": True, "notes": target.notes},
            )

        # ── 3. 题位规划 ──
        source_items = [
            SourceItem(
                seq=it.seq,
                qtype=it.question.type,
                score=Decimal(str(it.score)),
                section_title=it.section_title or "",
                difficulty=(
                    float(it.question.difficulty_effective)
                    if it.question.difficulty_effective is not None else None
                ),
            )
            for it in src_items
        ]
        slots = plan_slots(
            source_items, target, mastery,
            student_id=student_id, paper_id=src_paper.id,
        )
        check_structure(source_items, slots)

        # ── 4. 逐题位抽题 ──
        ctx = build_student_context(
            org_id=org_id, student_id=student_id, node_ids=target.node_ids,
        )
        rng = random.Random(build_seed(student_id, src_paper.id, "pick"))
        picked: list[tuple[SlotPlan, PickResult]] = []
        used: set[int] = set()
        gaps: list[dict[str, Any]] = []
        for slot in slots:
            node = mastery.get(slot.target_node_id)
            r = pick_for_slot(
                org_id=org_id, slot=slot, ctx=ctx,
                used_question_ids=used, rng=rng,
                node_name=(node.name if node else ""),
            )
            if r.question_id is None:
                gaps.append(r.gap or {})
                continue
            used.add(r.question_id)
            picked.append((slot, r))

        if gaps:
            raise InsufficientBankError(
                f"题库不足：{len(gaps)} 个题位无可用题目，本次不生成"
                f"（不生成缺题的卷子）",
                gaps=gaps,
            )

        warns = check_quota_sums(slots, target, len(src_items))
        if warns:
            logger.warning("练习配额告警 student=%s: %s", student_id, warns)

        summary = summarize_reasons([r.reason for _, r in picked])

        # ── 4.5 补测配额与冷却期（超限/间隔不足 → 拒绝并给可读原因）──
        retake_info = PracticeService._retake_status(
            org_id=org_id, student_id=student_id,
            source_assignment_id=source_assignment_id,
        )
        if dry_run:
            from apps.questionbank.models import Question

            qids = [r.question_id for _, r in picked if r.question_id]
            stems = (
                dict(
                    Question.objects.filter(id__in=qids).values_list("id", "stem_text")
                )
                if qids
                else {}
            )
            return {
                "dry_run": True,
                "student_id": student_id,
                "strategy": target.strategy,
                "target_nodes": target.node_ids,
                "slots": [
                    {
                        "seq": s.seq, "qtype": s.qtype, "score": str(s.score),
                        "target_node_id": s.target_node_id,
                        "difficulty_band": s.difficulty_band,
                        "difficulty_range": list(s.difficulty_range),
                        "question_id": r.question_id,
                        "stem_preview": (stems.get(r.question_id) or "")[:80],
                        "reason": r.reason,
                    }
                    for s, r in picked
                ],
                "summary": summary,
                "notes": target.notes,
                "retake": retake_info,
            }

        # ★ 真正落库前才拦：预览必须能看到「为什么会被拒」，
        #   而不是等老师点了生成才发现超限。
        if retake_info["blocked_reason"]:
            raise ValidationFailed(detail=retake_info["blocked_reason"])

        # ★ 未下发的旧稿直接作废：同一学生同一源任务只保留最新一份草稿，
        #   否则列表里会堆出多份「未发布」的练习，教师分不清该发哪一份。
        PracticeSet.objects.for_org(org_id).filter(
            student_id=student_id,
            source_assignment_id=source_assignment_id,
            status__in=("GENERATED", "TEACHER_APPROVED"),
        ).update(status="CANCELLED", updated_at=timezone.now())

        # ── 5. 落库：新试卷（结构与源卷一致）+ 卷面题 + 练习集 ──
        # ★ 走 `PaperService.create_paper` 而不是 `Paper.objects.create`：
        #   `subject` 是由课程派生的（`_subject_of`），直接建对象要么漏字段
        #   要么自己重算一遍派生逻辑——两处派生逻辑必然分叉。
        # ★★ `compose_mode` 不能抄源卷的。
        #
        #   源卷多半是 `RULE`（组卷工作台产出的都是 RULE），而
        #   `PaperService.create_paper` 对 `RULE` 要求同时给 `compose_config`：
        #   个性化卷的题是**下面 `add_questions` 一篇篇显式放进去的**，
        #   不是按规则现算的，所以它就该是 `MANUAL`。
        #
        #   这个缺陷被 `PRACTICE.BANK_INSUFFICIENT` 遮了一整个周期：
        #   以前题池选不出题，第 4 步就返回了，永远走不到这一行；
        #   难度补齐后才暴露成 400 VALIDATION_ERROR。
        new_paper = PaperService.create_paper(
            org_id=org_id,
            course_id=src_paper.course_id,
            title=f"个性化练习-{student_id}-{timezone.localdate():%m%d}",
            purpose=src_paper.purpose,
            compose_mode=ComposeMode.MANUAL,
            created_by_id=created_by_id,
        )
        # ★ 一人一卷的标记：`is_personalized` + `owner_student` +
        #   `source_paper`。这三样让「这份卷子是谁的、从哪来的」可查，
        #   也是打印分发时防错配的依据（10 文档 6.4）。
        new_paper.is_personalized = True
        new_paper.owner_student_id = student_id
        new_paper.source_paper_id = src_paper.id
        new_paper.save(update_fields=["is_personalized", "owner_student",
                                      "source_paper", "updated_at"])

        PaperService.add_questions(
            org_id=org_id, paper_id=new_paper.id,
            items=[
                {"question_id": r.question_id, "score": float(s.score),
                 "section_title": s.section_title}
                for s, r in picked
            ],
            section_title=src_items[0].section_title or "",
        )
        PaperService.finalize_paper(org_id=org_id, paper_id=new_paper.id)

        new_items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper=new_paper).order_by("seq")
        )
        if len(new_items) != len(src_items):
            raise StructureConstraintError(
                f"新卷题位数 {len(new_items)} != 源卷 {len(src_items)}"
            )
        by_seq = {it.seq: it for it in new_items}

        ps = PracticeSet.objects.create(
            org_id=org_id,
            student_id=student_id,
            source_assignment=a,
            source_paper=src_paper,
            paper=new_paper,
            target_nodes=target.node_ids,
            strategy=target.strategy,
            gen_config={
                # ★ 用模型侧的权威常量（见本文件顶部对常量分叉的说明）。
                "constraint": STRUCTURE_CONSTRAINT,
                "source_item_count": len(src_items),
                "target_notes": target.notes,
                "recent_days": int(
                    get_config("practice.exclude_recent_days")
                ),
                # ★ 生成时掌握度快照：回流效果追踪的「练习前」基线。
                #   只存目标知识点；值用 str 保证 JSON 可序列化。
                "mastery_snapshot": {
                    str(nid): str(mastery[nid].mastery)
                    for nid in target.node_ids
                    if nid in mastery
                },
                # ★ 补测参数快照：生成当时的规则写进卷子，
                #   以后改配置不影响「这份卷当时按什么规则出的」。
                "retake": retake_info,
            },
            serial_no=PracticeService._new_serial_no(student_id),
            status="GENERATED",
            created_by_id=created_by_id,
        )

        # ★ 按 `seq` 对齐源题位——`by_seq` 查不到时回落到序号索引，
        #   保证 `practice_set_item` 与源卷题位**一一对应**（C11）。
        rows = []
        for idx, (slot, r) in enumerate(picked):
            item = by_seq.get(slot.seq) or new_items[idx]
            rows.append(PracticeSetItem(
                org_id=org_id, practice_set=ps, paper_item=item,
                target_node_id=slot.target_node_id,
                reason=r.reason[:100],
                difficulty_band=slot.difficulty_band,
            ))
        PracticeSetItem.objects.bulk_create(rows)

        count = PracticeSetItem.objects.for_org(org_id).filter(
            practice_set=ps
        ).count()
        if count != len(src_items):
            raise StructureConstraintError(
                f"落库题位数 {count} != 源卷题数 {len(src_items)}"
            )

        audit_log.record(
            A_PRACTICE_GENERATE, ps, created_by_id,
            after={
                "student_id": student_id,
                "strategy": target.strategy,
                "target_nodes": target.node_ids,
                "item_count": count,
                "summary": summary,
            },
        )
        return {
            "practice_set_id": ps.id,
            "serial_no": ps.serial_no,
            "paper_id": new_paper.id,
            "item_count": count,
            "strategy": target.strategy,
            "target_nodes": target.node_ids,
            "summary": summary,
        }

    # ── ★ 批量生成（部分成功）──
    @staticmethod
    def generate_batch(
        *,
        org_id: int,
        source_assignment_id: int,
        student_ids: list[int],
        created_by_id: int | None = None,
    ) -> dict[str, Any]:
        """批量生成。**逐生独立事务**，一个失败不影响其他。

        ★ 三种结果截然不同：
          · `created`  —— 成功
          · `skipped`  —— 题库缺口或冷启动（**业务现实**，提示老师补题）
          · 抛错       —— `StructureConstraintError`（**内部 bug**）
                          「少一题」的卷子绝不能悄悄流出去

        ★ 全部失败时抛 `InsufficientBankError`，携完整 gaps 清单。
        """
        created: list[dict] = []
        skipped: list[dict] = []
        all_gaps: list[dict] = []

        for sid in student_ids:
            try:
                r = PracticeService.generate_for_student(
                    org_id=org_id, student_id=sid,
                    source_assignment_id=source_assignment_id,
                    created_by_id=created_by_id,
                )
                created.append(r)
            except InsufficientBankError as e:
                skipped.append({
                    "student_id": sid, "reason": e.code, "detail": str(e),
                })
                all_gaps.extend(e.gaps)
            except ZfError as e:
                # 冷启动等业务原因 → 跳过，不算失败
                skipped.append({
                    "student_id": sid,
                    "reason": str(getattr(e, "zf_code", "")),
                    "detail": str(e),
                })

        if not created:
            raise InsufficientBankError(
                f"全部 {len(student_ids)} 名学生均无法生成练习",
                gaps=all_gaps,
            )
        return {
            "created": created,
            "skipped": skipped,
            "gaps": all_gaps,
            "created_count": len(created),
            "skipped_count": len(skipped),
        }

    # ── 教师确认 ──
    @staticmethod
    @transaction.atomic
    def approve(
        *,
        org_id: int,
        practice_set_id: int,
        operator_id: int | None = None,
        approve: bool = True,
    ):
        """教师预览后确认（或退回）。

        ★ 只允许从 `GENERATED` 转出：已发布/已完成的练习
          不能被确认操作改状态。
        """
        from apps.practice.models import PracticeSet

        ps = PracticeSet.objects.for_org(org_id).filter(
            pk=practice_set_id
        ).first()
        if ps is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="练习不存在")
        if ps.status != "GENERATED":
            raise ValidationFailed(
                detail=f"只有待确认（GENERATED）的练习能确认，"
                       f"当前状态 {ps.status}"
            )

        before = ps.status
        ps.status = "TEACHER_APPROVED" if approve else "CANCELLED"
        ps.save(update_fields=["status", "updated_at"])
        audit_log.record(
            A_PRACTICE_APPROVE, ps, operator_id,
            before={"status": before}, after={"status": ps.status},
        )
        return ps

    # ── 教师下发：把练习变成学生可见的专属任务 ──
    @staticmethod
    @transaction.atomic
    def publish(
        *,
        org_id: int,
        practice_set_id: int,
        operator_id: int | None = None,
        valid_days: int = 14,
        title: str | None = None,
    ) -> dict[str, Any]:
        """教师确认后把练习下发为**单人专属任务**（闭环的第 3 步）。

        ★★ 这是「生成 ≠ 发布」链条里此前**缺失的写入方**：
           `approve()` 只把状态推到 `TEACHER_APPROVED`，`PUBLISHED` 与
           `PracticeSet.assignment` 全库没有写入方，闭环因此断在半路。

        设计（与方案 D1/D3/D4 一致）：
          · 复用 `Assignment` 单人任务，继承扫码、批改、学情四套既有链路；
          · 显式 `shuffle_questions=True` 命中 `publish()` 的「纯线上作业」
            放行分支（`assignment/services.py:580-583`），**不绑答题卡**；
          · `publish(student_ids=[sid])` 只建 1 行 `AssignmentStudent`，
            并以行数断言校验名单没有扩散到全班；
          · 幂等：已发布/已完成直接返回既有任务，不重复建。

        ★ 前置态必须是 `TEACHER_APPROVED` 且未失效；非法流转抛错。
        """
        from apps.assignment.models import Assignment, AssignmentStudent
        from apps.assignment.services import AssignmentService
        from apps.paper.models import Paper
        from apps.paper.services import PaperService
        from apps.practice.models import PracticeSet

        ps = (
            PracticeSet.objects.for_org(org_id)
            .filter(pk=practice_set_id)
            .select_related("paper", "source_assignment", "student")
            .first()
        )
        if ps is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="练习不存在")

        # ── 幂等：已下发过直接返回既有任务 ──
        if ps.assignment_id and ps.status in (
            "PUBLISHED", "COMPLETED", "EXPIRED",
        ):
            a_exist = Assignment.objects.for_org(org_id).filter(
                pk=ps.assignment_id).first()
            if a_exist is not None:
                return {
                    "practice_set_id": ps.id,
                    "assignment_id": a_exist.id,
                    "publish_token": a_exist.publish_token,
                    "status": ps.status,
                    "student_count": AssignmentStudent.objects.for_org(
                        org_id).filter(assignment_id=a_exist.id).count(),
                    "idempotent": True,
                }

        if ps.status != "TEACHER_APPROVED":
            raise ValidationFailed(
                detail=f"只有教师已确认（TEACHER_APPROVED）的练习能下发，"
                       f"当前状态 {ps.status}"
            )
        if ps.is_stale:
            raise ValidationFailed(detail="练习已失效（成绩更正后标记），不能下发")

        src = ps.source_assignment
        if src is None:
            raise ValidationFailed(detail="练习缺少来源任务，无法确定班级")

        # ── 1. 定稿（练习卷在生成时已定稿，这里保证幂等）──
        paper = Paper.objects.for_org(org_id).filter(pk=ps.paper_id).first()
        if paper is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="练习试卷不存在")
        if not paper.is_finalized:
            PaperService.finalize_paper(org_id=org_id, paper_id=paper.id)

        # ── 2. 建单人任务（纯线上：开乱序、不绑卡）──
        now = timezone.now()
        end_at = now + timedelta(days=int(valid_days))
        a = AssignmentService.create_assignment(
            org_id=org_id,
            paper_id=paper.id,
            classroom_id=src.classroom_id,
            title=title or f"专属练习-{ps.serial_no}",
            start_at=now,
            end_at=end_at,
            shuffle_questions=True,
            shuffle_options=False,
            auto_grade_on_submit=True,
            auto_practice=True,
            created_by_id=operator_id,
        )

        # ── 3. 只发给该生一人，并断言名单行数 == 1 ──
        res = AssignmentService.publish(
            org_id=org_id,
            assignment_id=a.id,
            operator_id=operator_id,
            student_ids=[ps.student_id],
        )
        n = AssignmentStudent.objects.for_org(org_id).filter(
            assignment_id=a.id).count()
        if n != 1:
            # ★ 结构性断言：名单扩散到多人是严重错误，宁可抛错回滚，
            #   绝不能让一个学生的专属练习出现在别人名下。
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"下发名单异常：期望 1 人，实际 {n} 人，已回滚",
            )

        # ── 4. 回写练习集状态与溯源 ──
        before = ps.status
        ps.assignment = a
        ps.status = "PUBLISHED"
        ps.save(update_fields=["assignment", "status", "updated_at"])
        audit_log.record(
            A_PRACTICE_PUBLISH, ps, operator_id,
            before={"status": before, "assignment_id": None},
            after={"status": ps.status, "assignment_id": a.id,
                   "student_count": n},
        )
        return {
            "practice_set_id": ps.id,
            "assignment_id": a.id,
            "publish_token": a.publish_token,
            "status": ps.status,
            "student_count": n,
            "publish_result": res,
            "idempotent": False,
        }

    # ── 到期扫描：PUBLISHED 超过有效期未完成 → EXPIRED ──
    @staticmethod
    @transaction.atomic
    def expire_due(*, org_id: int | None = None) -> int:
        """把有效期已过、仍未完成的练习置 `EXPIRED`。

        ★ 到期扫描**不产生提交动作**，只改状态：学生没做完就是没做完，
          不能替他交卷、也不能产生零分成绩。
        ★ 按 `assignment.end_at` 判断有效期；无关联任务的不处理。
        """
        from apps.practice.models import PracticeSet

        qs = PracticeSet.objects.filter(
            status="PUBLISHED",
            assignment__isnull=False,
            assignment__end_at__lt=timezone.now(),
        )
        if org_id is not None:
            qs = qs.filter(org_id=org_id)
        n = 0
        for ps in qs.select_related("assignment"):
            before = ps.status
            ps.status = "EXPIRED"
            ps.save(update_fields=["status", "updated_at"])
            audit_log.record(
                A_PRACTICE_PUBLISH, ps, None,
                before={"status": before},
                after={"status": "EXPIRED", "reason": "有效期到期未完成"},
            )
            n += 1
        return n

    # ── 成绩回流：练习完成后写 effect_delta / COMPLETED ──
    @staticmethod
    @transaction.atomic
    def record_effect(
        *, org_id: int, student_id: int, assignment_id: int
    ) -> dict[str, Any]:
        """练习成绩回流（闭环第 5 步）。

        ★ 由 `GradingService.after_score_change()` 在每次成绩变化后调用。
          只有「该任务确为某份已下发练习」时才做事，其它任务直接返回
          `not_practice`，零副作用。

        完成判据：该生在该任务下的**终态评分条数 == 卷面题数**。
          未作答的题也会由批改链路生成 0 分终态评分，所以这等价于
          「整份练习已批完」。有主观题待复核时不置 COMPLETED，
          但 `effect_delta` 仍按当前掌握度更新（不让反馈缺席）。

        `effect_delta` 只作下一轮生成输入与教师端展示，不产任何报表。
        """
        from apps.analytics.models import KnowledgeMastery
        from apps.grading.models import ScoreResult
        from apps.paper.models import PaperItem
        from apps.practice.models import PracticeSet
        from apps.common.constants import SCORE_FINAL_STATES

        ps = (
            PracticeSet.objects.filter(
                org_id=org_id, student_id=student_id,
                assignment_id=assignment_id,
            )
            .exclude(status__in=("CANCELLED",))
            .select_related("assignment", "paper")
            .first()
        )
        if ps is None:
            return {"not_practice": True}

        snapshot = dict((ps.gen_config or {}).get("mastery_snapshot") or {})
        deltas: dict[str, Any] = {}
        for nid_str, before in snapshot.items():
            cur = (
                KnowledgeMastery.objects.filter(
                    org_id=org_id, student_id=student_id,
                    knowledge_node_id=int(nid_str),
                )
                .values_list("mastery", flat=True)
                .first()
            )
            if cur is None:
                continue
            try:
                diff = float(cur) - float(before)
            except (TypeError, ValueError):
                continue
            deltas[nid_str] = {
                "before": float(before),
                "after": float(cur),
                "delta": round(diff, 4),
            }

        # 完成判据：终态评分条数 == 卷面题数
        total_items = PaperItem.objects.filter(paper_id=ps.paper_id).count()
        final_scores = ScoreResult.objects.filter(
            org_id=org_id, assignment_id=assignment_id,
            student_id=student_id, state__in=SCORE_FINAL_STATES,
        ).count()
        completed = total_items > 0 and final_scores >= total_items

        ps.effect_delta = {
            "nodes": deltas,
            "completed": completed,
            "final_scores": final_scores,
            "total_items": total_items,
        }
        ps.effect_measured_at = timezone.now()
        update_fields = ["effect_delta", "effect_measured_at", "updated_at"]
        if completed and ps.status == "PUBLISHED":
            before_status = ps.status
            ps.status = "COMPLETED"
            update_fields.append("status")
            audit_log.record(
                A_PRACTICE_PUBLISH, ps, None,
                before={"status": before_status},
                after={"status": "COMPLETED", "effect_delta": ps.effect_delta},
            )
        ps.save(update_fields=update_fields)
        return {
            "not_practice": False,
            "practice_set_id": ps.id,
            "completed": completed,
            "status": ps.status,
            "nodes": len(deltas),
        }

    # ── 失效标记 ──
    @staticmethod
    @transaction.atomic
    def mark_stale_for_nodes(
        *, org_id: int, student_id: int, node_ids: list[int]
    ) -> int:
        """掌握度变化后把相关练习标为失效。

        ★ **不删除也不自动重生成**——重生成是学生的作业，
          悄悄换掉他已拿到的卷子会造成混乱。只标记，由老师决定。
        """
        from apps.practice.models import PracticeSet

        if not node_ids:
            return 0
        qs = PracticeSet.objects.for_org(org_id).filter(
            student_id=student_id, is_stale=False,
        ).exclude(status__in=["COMPLETED", "CANCELLED"])
        n = 0
        for ps in qs:
            if set(ps.target_nodes or []) & set(node_ids):
                ps.mark_stale()
                n += 1
        return n

    # ── 练习包导出（A41/A42）──
    @staticmethod
    def _retake_status(
        *, org_id: int, student_id: int, source_assignment_id: int,
    ) -> dict[str, Any]:
        """补测配额与冷却期状态（只读，不写库）。

        ★ 口径（只算「已下发」）：
          同一「学生 × 源任务」下，**已下发或已结束**的练习才算用过配额
          （`PUBLISHED` / `COMPLETED` / `EXPIRED`）。未下发的
          `GENERATED` / `TEACHER_APPROVED` 是「还没发出去的稿子」，
          教师调整参数后重出属于正常迭代，不该占补测次数。
          作废（`CANCELLED`）同样不占配额。
        ★ 冷却期只在「已下发过」时生效：首次生成不受间隔限制。
        """
        from apps.common.constants import PracticeSetStatus
        from apps.practice.models import PracticeSet

        max_count = int(get_config("practice.retake.max_count", org=org_id))
        interval_days = int(
            get_config("practice.retake.interval_days", org=org_id))

        issued_states = (
            PracticeSetStatus.PUBLISHED,
            PracticeSetStatus.COMPLETED,
            PracticeSetStatus.EXPIRED,
        )
        qs = PracticeSet.objects.for_org(org_id).filter(
            student_id=student_id,
            source_assignment_id=source_assignment_id,
            status__in=issued_states,
        )
        used = qs.count()
        last_at = qs.order_by("-created_at").values_list(
            "created_at", flat=True).first()

        blocked = ""
        if used >= max_count:
            blocked = (
                f"该生在本任务已生成 {used} 份练习（上限 {max_count} 份）。"
                f"如需继续，请先作废其中一份再生成。"
            )
        elif used and last_at is not None:
            elapsed_days = (timezone.now() - last_at).days
            if elapsed_days < interval_days:
                blocked = (
                    f"距上次生成仅 {elapsed_days} 天，补测需间隔 "
                    f"{interval_days} 天（{last_at:%Y-%m-%d} 生成）。"
                )
        return {
            "used": used,
            "max_count": max_count,
            "interval_days": interval_days,
            "seq": used + 1,
            "remaining": max(0, max_count - used),
            "last_generated_at": last_at.isoformat() if last_at else None,
            "blocked_reason": blocked,
        }

    @staticmethod
    @transaction.atomic
    def export_practice_pack(
        *, org_id: int, practice_set_ids: list[int], operator_id: int,
        include_sheet: bool | None = None,
    ) -> dict[str, Any]:
        """把若干练习集导出为一个 ZIP：每人一份卷 PDF + 通用答题卡 + 对号清单。

        ★ 纸质练习包走「分片 PDF + 1 份通用答题卡 + serial_no 对号」，
          避开已下线的「由卷出卡」链路；线上作答本不需要专属卡。
        ★ 产物存 `media.Asset`（kind=EXPORT_ZIP，24h 清理），
          并写 `DataExportLog` 留痕，回写 PracticeSet 的四个导出字段。
        """
        import csv
        import io
        import zipfile

        from apps.audit.models import ExportType
        from apps.audit.services import DataExportService
        from apps.common.config import get_config
        from apps.media.services import MediaService
        from apps.paper.export import export_pdf
        from apps.practice.models import PracticeSet

        if not practice_set_ids:
            raise ValidationFailed(detail="没有要导出的练习集")
        if include_sheet is None:
            include_sheet = bool(
                get_config("practice.export.include_generic_sheet"))
        precheck = bool(get_config("practice.export.precheck_layout"))

        sets = list(
            PracticeSet.objects.for_org(org_id)
            .filter(pk__in=practice_set_ids)
            .select_related("paper", "student")
        )
        if not sets:
            raise ValidationFailed(detail="练习集不存在或不属于本机构")

        # ★ 同参数二次导出复用缓存：同一批练习 + 同一开关，且产物未过期时
        #   直接返回上一次的 ZIP。避免老师连点两下就多存一份 45 份 PDF 的包。
        cached = _reuse_export_cache(
            org_id=org_id,
            ids=sorted(ps.id for ps in sets),
            include_sheet=bool(include_sheet),
        )
        if cached is not None:
            return cached

        buf = io.BytesIO()
        manifest_rows: list[list[str]] = []
        issues: list[dict[str, Any]] = []
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for ps in sets:
                # 卷 PDF（复用试卷导出引擎；排版问题只记录、不阻断）
                try:
                    pdf_bytes, pdf_issues = export_pdf(ps.paper)
                except Exception as exc:  # noqa: BLE001
                    issues.append({"serial_no": ps.serial_no,
                                   "error": f"PDF 导出失败：{exc}"[:200]})
                    continue
                for issue in pdf_issues or []:
                    issues.append({"serial_no": ps.serial_no,
                                   "issue": str(issue)[:200]})
                zf.writestr(f"练习卷_{ps.serial_no}.pdf", pdf_bytes)
                manifest_rows.append([
                    ps.serial_no,
                    str(ps.student_id or ""),
                    getattr(ps.student, "username", "") if ps.student_id else "",
                    f"练习卷_{ps.serial_no}.pdf",
                ])
            # 通用答题卡（一次导出只放一份，按最大题量渲染）
            if include_sheet and sets:
                max_items = max(
                    (ps.items.count() for ps in sets), default=0)
                try:
                    from apps.sheet.render import render_sheet_pdf
                    generic_layout = _generic_sheet_layout(max_items)
                    zf.writestr("通用答题卡.pdf", render_sheet_pdf(generic_layout))
                except Exception as exc:  # noqa: BLE001
                    issues.append({"error": f"通用答题卡生成失败：{exc}"[:200]})
            # 对号清单 CSV（UTF-8 BOM，Excel 可直接打开）
            csv_buf = io.StringIO()
            writer = csv.writer(csv_buf)
            writer.writerow(["练习编号", "学生ID", "学生", "卷文件"])
            writer.writerows(manifest_rows)
            zf.writestr("对号清单.csv",
                        "\ufeff" + csv_buf.getvalue())

        retain_hours = int(get_config("practice.export.zip_retain_hours"))
        asset = MediaService.upload_directly(
            org_id=org_id, kind="EXPORT_ZIP",
            filename=f"练习包_{timezone.now():%Y%m%d%H%M%S}.zip",
            data=buf.getvalue(), mime="application/zip",
            created_by_id=operator_id,
        )
        DataExportService.record_export(
            org_id=org_id, export_type=ExportType.PRACTICE_PACK,
            operator_id=operator_id,
            scope={"practice_set_ids": list(practice_set_ids),
                   "include_sheet": include_sheet, "precheck": precheck},
            row_count=len(sets), file_asset_id=asset.id,
            reason="练习包批量导出",
        )
        PracticeSet.objects.for_org(org_id).filter(
            pk__in=[ps.id for ps in sets]
        ).update(
            export_zip_asset=asset,
            export_generated_at=timezone.now(),
            export_config={"include_sheet": include_sheet,
                           "count": len(sets)},
            layout_check_result={"issues": issues, "precheck": precheck},
        )
        return {
            "asset_id": asset.id,
            "file_name": asset.oss_key.rsplit("/", 1)[-1],
            "count": len(sets),
            "retain_hours": retain_hours,
            "issues": issues,
        }

    # ── 查询 ──
    @staticmethod
    def detail(*, org_id: int, practice_set_id: int) -> dict[str, Any]:
        """练习详情（教师预览用）。

        ★ 学生端**不显示** `reason`（学生看到「上次做错」会受挫）；
          这个字段是教师侧信息，所以本接口只给教师端用。
        """
        from apps.practice.models import PracticeSet, PracticeSetItem

        ps = (
            PracticeSet.objects.for_org(org_id)
            .filter(pk=practice_set_id)
            .select_related("student", "source_paper", "paper")
            .first()
        )
        if ps is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="练习不存在")

        items = list(
            PracticeSetItem.objects.for_org(org_id)
            .filter(practice_set=ps)
            .select_related("paper_item__question", "target_node")
            .order_by("paper_item__seq")
        )
        return {
            "id": ps.id,
            "serial_no": ps.serial_no,
            "student_id": ps.student_id,
            "strategy": ps.strategy,
            "target_nodes": ps.target_nodes or [],
            "status": ps.status,
            "is_stale": ps.is_stale,
            "summary": summarize_reasons([i.reason for i in items]),
            "items": [
                {
                    "seq": i.paper_item.seq,
                    "question_id": i.paper_item.question_id,
                    "qtype": i.paper_item.question.type,
                    "score": str(i.paper_item.score),
                    "target_node_id": i.target_node_id,
                    "target_node_name": getattr(i.target_node, "name", ""),
                    "difficulty_band": i.difficulty_band,
                    "band_cn": BAND_CN.get(i.difficulty_band, ""),
                    "reason": i.reason,
                }
                for i in items
            ],
        }


def _generic_sheet_layout(item_count: int) -> dict:
    """通用答题卡 layout：把 1..N 题画成单选题填涂行，按题号对号。

    ★ 必须走 `apps.sheet.layout.build_layout_json()` ——
      渲染器吃的是**已展开坐标**的 layout（section_boxes / 题目坐标），
      手写 `{"pages": [{"cells": ...}]}` 会渲染成一张空白页且不报错。
    ★ 故意不生成「由卷出卡」的逐题绑定：那条链路已下线，
      纸质练习包靠题号对号即可。
    """
    from apps.sheet.layout import build_layout_json
    from apps.sheet.sections import normalize_sections

    count = max(1, min(int(item_count or 1), 60))
    sections = normalize_sections([{
        "order": 1,
        "title": "选择题（通用卡）",
        "type": "SINGLE_CHOICE",
        "start_seq": 1,
        "count": count,
        "score": 0,
        "options": 4,
        "per_row": 4,
    }])
    return build_layout_json(
        style={},
        sections=sections,
        template_name="通用答题卡",
    )


def _reuse_export_cache(*, org_id: int, ids: list[int],
                        include_sheet: bool) -> dict | None:
    """同参数导出复用：返回上一次未过期的产物；没有则 None。

    ★ 命中条件必须**完全一致**：同一批练习 id、同一 `include_sheet`。
      只要有一个不同就必须重出——「差不多」的包发给学生就是错卷。
    """
    from apps.audit.models import DataExportLog, ExportType
    from apps.common.config import get_config

    if not bool(get_config("practice.export.cache_reuse", org=org_id)):
        return None
    retain_hours = int(get_config("practice.export.zip_retain_hours", org=org_id))
    since = timezone.now() - timedelta(hours=retain_hours)
    logs = (
        DataExportLog.objects.filter(
            org_id=org_id,
            export_type=ExportType.PRACTICE_PACK,
            created_at__gte=since,
            file_asset__isnull=False,
        )
        .select_related("file_asset")
        .order_by("-created_at")[:20]
    )
    for log in logs:
        scope = log.scope or {}
        if sorted(scope.get("practice_set_ids") or []) != ids:
            continue
        if bool(scope.get("include_sheet")) != include_sheet:
            continue
        asset = log.file_asset
        if asset is None or asset.retain_until is None:
            continue
        if asset.retain_until <= timezone.now():
            continue
        return {
            "asset_id": asset.id,
            "file_name": asset.oss_key.rsplit("/", 1)[-1],
            "count": log.row_count or len(ids),
            "retain_hours": retain_hours,
            "issues": [],
            "cached": True,
        }
    return None
