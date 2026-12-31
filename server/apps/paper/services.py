"""组卷（题目选取、定稿、AB 卷） · 业务写操作。

★ 分层职责（见 01 文档）：事务边界在这里；禁止解析 request、禁止返回 Response。

★★ 本模块承载「三个不可绕过的保证」中的第三条：

    **未确认图形阻断定稿** —— `finalize_paper()` 会调 `check_finalize()`，
    后者逐题检查
      · 题目状态必须是 APPROVED（草稿不可上正式卷）
      · 配图必须全部 CONFIRMED
      · 题干提到「如图」但实际无图，视为缺失（`FIGURE.MISSING_REFERENCED`）
    任一项不过就拒绝定稿。

★★ 另一条铁律：`PaperItem.snapshot_json` 必须是**完整快照**。
    它是「题库改了但已考过的卷子不能变」的唯一保证。
    快照缺字段 = 历史试卷会随题库一起变，这是不可接受的。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

from django.db import transaction
from django.db.models import F, Max, Q
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import audit_log
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.paper.models import Paper, PaperEquivalence, PaperItem
from apps.paper.selectors import (
    FinalizeCheck,
    FinalizeIssue,
    PaperItemSelector,
    PaperSelector,
)
from apps.questionbank.models import Question, QuestionImage, QuestionOption

#: 审计动作
A_PAPER_CREATE = "paper.create"
A_PAPER_FINALIZE = "paper.finalize"
A_PAPER_UPDATE = "paper.update"
A_PAPER_COMPOSE = "paper.compose"
#: 配分/期望总分的改动（`P1-58b`）—— 「谁在什么时候把总分从 92 改成 100」
#: 是成绩争议时能还原的凭据。
A_PAPER_TOTAL = "paper.total_score_change"

def _node_spread(plan: Any, config: Any) -> dict[str, Any]:
    """这份卷子的知识点分布（组卷结果回显用）。

    ★ 只给三个数，多了老师不会看：
      `nodes`       覆盖了几个知识点
      `max_count`   最集中的那个知识点出了几道
      `over_limit`  超过软上限（默认 4 道）的知识点有几个 —— 这是**提示**不是错误：
                    真的没别的题了，多出几道同知识点也比组不成卷好
    """
    from collections import Counter

    from apps.paper import composer as C

    cnt: Counter = Counter()
    for sec in plan.sections:
        for cand in sec.picked:
            for n in set(cand.node_ids):
                cnt[n] += 1

    spread, limit = C.parse_kp_limit(config)
    if not cnt:
        return {"spread": spread, "nodes": 0, "max_count": 0,
                "over_limit": 0, "limit": limit}
    return {
        "spread": spread,
        "nodes": len(cnt),
        "max_count": max(cnt.values()),
        "over_limit": sum(1 for k in cnt.values() if k > limit) if limit else 0,
        "limit": limit,
    }


#: 题干里表示「有图」的词 —— **不在这里定义**。
#: 唯一事实源是 `apps.questionbank.models.FIGURE_MENTION_KEYWORDS` +
#: `mentions_figure()`：`Question.referenced_figure_missing` 与
#: `QuestionQuerySet.usable_for_paper()` 都读那一份。
#: ★ 这里原来有一份 `FIGURE_WORDS`（内容还不一样），且**没有任何使用点** ——
#:   第二份判据迟早分叉，已删除。


def _figure_scale_of(im: QuestionImage) -> float:
    """一张 `QuestionImage` 的显示比例（相对原尺寸，1.0 = 100%）。

    ★ 唯一的来源是 `source_ref.display_scale`（入库时从校对页带过来的）。
      读不到 / 值非法 → 1.0：这里**不许**抛异常，否则存量题目一读快照就炸。
    """
    ref = im.source_ref if isinstance(im.source_ref, dict) else {}
    try:
        scale = float(ref.get("display_scale") or 1.0)
    except (TypeError, ValueError):
        return 1.0
    if not (scale == scale) or scale <= 0:      # NaN / 0 / 负数
        return 1.0
    return scale


def _figure_scales(snap: dict[str, Any]) -> dict[str, float]:
    """快照里的图 → `PaperItem.figure_display_scale`（键 = `image_id` 字符串）。

    ★★ 键是 **`image_id`**，与 `export._figure_payload` 的查表顺序一致
      （它先按 `image_id` 查、再退回 `asset_id`）。写成 asset_id 也不会报错，
      只会在「同一张图被两道题共用」时互相串比例。

    ★ 只收**非 1.0** 的项：`figure_display_scale` 为空字典 = 全按原尺寸，
      这是存量行为，塞一堆 `1.0` 进去只会让「老师调过哪张」看不出来。
    """
    out: dict[str, float] = {}
    for im in (snap.get("images") or []):
        if not isinstance(im, dict):
            continue
        image_id = im.get("image_id")
        try:
            scale = float(im.get("display_scale") or 1.0)
        except (TypeError, ValueError):
            continue
        if image_id is None or abs(scale - 1.0) < 1e-6 or scale <= 0:
            continue
        out[str(image_id)] = round(scale, 2)
    return out


class PaperService:
    """组卷写操作。"""

    # ══════════════════════════════════════════════════════════
    #  创建
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def create_paper(
        *,
        org_id: int,
        course_id: int,
        title: str,
        purpose: str = "QUIZ",
        compose_mode: str = "MANUAL",
        compose_config: dict | None = None,
        difficulty_expect: float | None = None,
        random_seed: int | None = None,
        layout_config: dict | None = None,
        created_by_id: int | None = None,
    ) -> Paper:
        """新建试卷（空卷，状态 DRAFT）。

        契约：
          - 标题非空
          - `compose_mode=RULE` 时必须给 `compose_config`
            （否则「按规则」组卷无从执行）
          - `random_seed` 不传时由数据库侧生成，保证
            **同一种子可复现同一份卷**
        """
        from apps.knowledge.models import Course

        if not (title or "").strip():
            raise ValidationFailed(detail="试卷标题不能为空")

        course = Course.objects.for_org(org_id).filter(pk=course_id).first()
        if course is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")

        if compose_mode == "RULE" and not compose_config:
            raise ValidationFailed(
                detail="按规则组卷必须提供 compose_config（题量/配分/知识点范围）"
            )

        import random

        return Paper.objects.create(
            org_id=org_id,
            course=course,
            subject=course.code,
            grade_band=course.grade_band,
            title=title.strip(),
            purpose=purpose,
            compose_mode=compose_mode,
            compose_config=compose_config or {},
            difficulty_expect=(
                Decimal(str(difficulty_expect))
                if difficulty_expect is not None else Decimal("3.00")
            ),
            random_seed=random_seed if random_seed is not None
            else random.randint(1, 2**31 - 1),
            layout_config=layout_config or {},
            status="DRAFT",
            created_by_id=created_by_id,
        )

    # ══════════════════════════════════════════════════════════
    #  ★ 规则组卷（compose_mode=RULE）
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def compose_by_rule(
        *,
        org_id: int,
        paper_id: int,
        candidate_limit: int = 20000,
        operator_id: int | None = None,
        allow_partial: bool = False,
    ) -> dict[str, Any]:
        """按 `compose_config` 自动组卷，结果写入卷面。

        流程：
          1. 取候选池（**唯一入口** `PaperSelector.usable_questions`）
          2. 投影成轻量 `Candidate`（只带求解需要的字段）
          3. 纯函数求解（见 `apps/paper/composer.py`）
          4. 写入 `paper_item`（带完整快照）

        ★★ 为什么候选池要设上限（`candidate_limit`）：
          12 文档 TC-SYS-105 要求 2 万题池组卷 < 5s。无上限时一个
          机构的题库若有几十万题，投影这一步就会吃掉几百 MB 内存。
          ★ 但**截断是危险的**：直接 `[:limit]` 会让截断顺序影响
          选中的题（`ORDER BY` 不稳定时可复现性就破了）。
          所以这里按 `id` 排序后截断——**确定的截断**，
          且把「是否发生截断」如实回传给调用方。

        ★★ 为什么不「先建空卷再组卷」两步：这个方法是**幂等可重入**的
          ——它会先清掉本卷已有的题（仅 DRAFT 允许）。否则重复调用
          会把题越加越多，而老师看到的是「题量翻倍」。
        """
        from apps.paper import composer as C

        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(
                detail=f"试卷已定稿（{paper.status}），不能再自动组卷。"
                       f"如需修改请先复制为新卷"
            )

        from apps.common.config import get_config
        from apps.common.constants import ComposeMode

        config = paper.compose_config or {}
        # ★ 学情组卷（DIAGNOSIS）分支：薄弱知识点配额是本模式的特有参数。
        #   这里读 config 的 weak_quota（唯一事实源），求解后写进
        #   compose_rationale 供教师审阅「为什么出这些题」。
        #   ★ 用字符串字面量 "DIAGNOSIS" 比对，避免与枚举赋值混淆。
        is_diagnosis = str(paper.compose_mode) == str(ComposeMode.DIAGNOSIS)
        weak_quota = float(get_config("paper.diagnosis.weak_quota")) if is_diagnosis else 0.0

        # ★ 先校验配置，**失败即退出**（在查候选池之前）。
        #   否则「配置写错了」和「候选不够」会混在一起报，
        #   而这两种原因的处置完全不同：改配置 vs 补题。
        parsed_sections = C.parse_config(config)
        required_nodes = C.parse_required_nodes(config)
        needed_types = sorted({s["type"] for s in parsed_sections})

        # ── 1/2. 候选池 → 轻量投影 ──
        #
        # ★★ 注意这里**不传** `exclude_ids=本卷已有的题`。
        #
        #   本方法是可重入的：下面会先清空卷面再重新组。若把
        #   「本卷已有的题」排除掉，结果就**依赖上一次组卷的结果**——
        #   同一份配置、同一个 seed，第一次和第二次会选出不同的题。
        #   那直接违反 12 文档 TC-PAP-107（同 seed 可复现），
        #   而且老师会觉得「同样的规则怎么每次都不一样」。
        #
        #   ★ 实测踩到过：`verify_paper_composer.py` 的端到端用例
        #     连续组两次比对卷面，两次结果完全不同。
        #
        #   ★ 组件内部仍会用 `taken` 做**跨大题去重**（一题不能
        #     在两个大题里各出现一次）——那是同一份卷内的约束，
        #     与历史无关。
        candidates, truncated = PaperService._load_candidates(
            org_id=org_id,
            course_id=paper.course_id,
            required_nodes=required_nodes,
            question_types=needed_types,
            limit=candidate_limit,
        )

        # ── 3. 求解 ──
        seed = C.derive_seed(
            org_id=org_id,
            course_id=paper.course_id or 0,
            title=paper.title,
            # ★★ 必须传 `paper_id`：否则**两张标题相同的卷会抽到
            #   完全相同的题**（实测确认过）。那不是可复现，
            #   是「不同的卷撞成同一套题」，会导致学生反复练同一批题，
            #   掌握度证据被去重，个性化练习永远触发不了。
            #   详见 `composer.derive_seed` 的 docstring。
            paper_id=paper.id,
            explicit=paper.random_seed,
        )
        _spread_cfg = C.parse_kp_limit(config)
        exclude_recent_days = C.parse_exclude_recent_days(config)
        recent_ids: set[int] = set()
        if exclude_recent_days > 0 and paper.course_id:
            from datetime import timedelta

            cutoff = timezone.now() - timedelta(days=exclude_recent_days)
            recent_ids = set(
                PaperItem.objects.for_org(org_id)
                .filter(
                    paper__course_id=paper.course_id,
                    paper__deleted_at__isnull=True,
                    paper__created_at__gte=cutoff,
                )
                .exclude(paper_id=paper_id)
                .values_list("question_id", flat=True)
            )

        node_weights: dict[int, float] = {}
        auto_target_nodes: list[dict[str, Any]] = []
        classroom_id = config.get("classroom_id")
        if is_diagnosis and classroom_id and paper.course_id:
            from django.db.models import Avg
            from apps.analytics.models import KnowledgeMastery
            from apps.org.models import ClassroomStudent

            stu_ids = list(
                ClassroomStudent.objects.filter(classroom_id=int(classroom_id))
                .values_list("student_id", flat=True)
            )
            if stu_ids:
                km_rows = (
                    KnowledgeMastery.objects.for_org(org_id)
                    .reliable()
                    .filter(
                        student_id__in=stu_ids,
                        knowledge_node__course_id=paper.course_id,
                    )
                    .values("knowledge_node_id", "knowledge_node__name")
                    .annotate(avg_m=Avg("mastery"))
                )
                for r in km_rows:
                    avg_m = float(r["avg_m"] or 0.5)
                    weakness = max(0.0, 1.0 - avg_m)
                    nid = int(r["knowledge_node_id"])
                    node_weights[nid] = weakness
                    auto_target_nodes.append({
                        "node_id": nid,
                        "node_name": r["knowledge_node__name"] or "",
                        "avg_mastery": round(avg_m, 3),
                    })
                auto_target_nodes.sort(key=lambda x: x["avg_mastery"])
                auto_target_nodes = auto_target_nodes[:5]

        plan = C.compose(
            config=config,
            candidates=candidates,
            seed=seed,
            required_nodes=required_nodes,
            allow_partial=allow_partial,
            # ★ 知识点分散：一个数（同一知识点最多几道）拆成两个内部参数，
            #   0 = 保持改之前的行为（见 `parse_kp_limit`）
            spread=_spread_cfg[0],
            max_per_node=_spread_cfg[1],
            recent_ids=recent_ids,
            node_weights=node_weights or None,
        )

        # ── 4. 落库 ──
        # ★ 清空旧卷面：本方法可重入。不清的话重复调用会翻倍。
        PaperItem.objects.for_org(org_id).filter(paper_id=paper_id).delete()

        items: list[dict[str, Any]] = []
        for sec in plan.sections:
            for cand in sec.picked:
                items.append({
                    "question_id": cand.id,
                    "score": C.item_score_for(sec.type, sec.score_each, cand.blank_count),
                    "section_title": sec.title,
                })
        if items:
            PaperService.add_questions(
                org_id=org_id, paper_id=paper_id, items=items,
                operator_id=operator_id,
            )

        # 期望难度：用实际组出的卷面难度回写，而不是留着配置里的空值
        paper_update: dict[str, Any] = {}
        if items:
            paper_update["difficulty_expect"] = Decimal(f"{plan.difficulty_mean:.2f}")
        # ★ 学情组卷说明：把「针对哪些薄弱点、占分比、配置快照」写进
        #   compose_rationale，教师审阅时可读；非 DIAGNOSIS 模式不写。
        if is_diagnosis:
            rational = config.get("compose_rationale") or {}
            paper_update["compose_rationale"] = {
                "mode": "DIAGNOSIS",
                "weak_node_ids": list(required_nodes),
                "weak_quota": weak_quota,
                "weak_score_target": str(
                    (Decimal(str(plan.total_score)) * Decimal(str(weak_quota)))
                    .quantize(Decimal("0.01"))),
                "notes": str(rational.get("notes") or ""),
                "target_nodes": list(rational.get("target_nodes") or auto_target_nodes),
            }
        if paper_update:
            paper_update["updated_at"] = timezone.now()
            Paper.objects.for_org(org_id).filter(pk=paper_id).update(**paper_update)

        # ★ 审计接口是 `audit_log.record(action, target, operator_id, ...)`
        #   —— `audit_log` 是 `AuditService` 的**实例**，不是函数。
        #   写成 `audit_log(...)` 会得到
        #   `TypeError: 'AuditService' object is not callable`。
        audit_log.record(
            A_PAPER_COMPOSE, paper, operator_id,
            org_id=org_id,
            before={
                "compose_config": config,
                "random_seed": paper.random_seed,
                "compose_mode": paper.compose_mode,
            },
            after={
                "seed": plan.seed,
                "item_count": plan.item_count,
                "total_score": str(plan.total_score),
                "degrade_levels": {
                    s.type: s.degrade_level for s in plan.sections
                },
                "truncated_candidates": truncated,
                "allow_partial": allow_partial,
            },
            reason=(f"规则组卷：{plan.item_count} 题 / "
                    f"{plan.total_score:g} 分 / seed={plan.seed}"),
        )

        out: dict[str, Any] = {
            "paper_id": paper_id,
            "seed": plan.seed,
            "item_count": plan.item_count,
            "total_score": plan.total_score,
            "difficulty_mean": round(plan.difficulty_mean, 4),
            "sections": [
                {
                    "type": s.type,
                    "title": s.title,
                    "need": s.need,
                    "got": s.got,
                    "total_blanks": s.total_blanks,
                    "target_score": s.target_score,
                    "target_blanks": s.target_blanks,
                    "score_each": s.score_each,
                    "degrade_level": s.degrade_level,
                    "effective_difficulty_range": list(s.effective_range),
                }
                for s in plan.sections
            ],
            "warnings": plan.warnings(),
            "gaps": plan.gaps(),
            "candidate_truncated": truncated,
            # ★ 知识点分布回显：老师能直接看到「这份卷子覆盖了几个知识点、
            #   最集中的是哪个出了几道」，不用自己去数
            "node_spread": _node_spread(plan, config),
        }
        return out

    @staticmethod
    def _load_candidates(
        *,
        org_id: int,
        course_id: int | None,
        required_nodes: tuple[int, ...],
        limit: int,
        question_types: list[str] | None = None,
    ) -> tuple[list[Any], bool]:
        """查候选池并投影成 `composer.Candidate`。

        返回 `(candidates, truncated)`。

        ★ 一次查完再在内存里投影，而不是逐题访问关联字段——
          后者是 N+1，2 万题池会打出几万条 SQL。

        ★★ 用 `values_list(...).iterator()` 而不是把 `Question`
          实例全部载入：`Question` 有 37 个字段，2 万行实例化
          比只取值慢一个量级、内存多一个量级。
        """
        from apps.paper import composer as C
        from apps.questionbank.models import QuestionKnowledge

        qs = PaperSelector.usable_questions(
            org_id,
            course_id=course_id,
            node_ids=list(required_nodes) or None,
            question_types=question_types,
        ).order_by("id")   # ★ 确定的顺序：截断才可复现

        rows = list(
            qs.values_list("id", "type", "difficulty_effective", "answer", "stem_text")
            .order_by("id")[: limit + 1]
        )
        truncated = len(rows) > limit
        rows = rows[:limit]
        if not rows:
            return [], truncated

        ids = [r[0] for r in rows]
        # 分批取全部题的知识点关联（避免 N+1 且防止超长 IN 列表）
        links: dict[int, list[int]] = {}
        chunk_size = 2000
        for start in range(0, len(ids), chunk_size):
            chunk = ids[start: start + chunk_size]
            for qid, node_id in (
                QuestionKnowledge.objects.for_org(org_id)
                .filter(question_id__in=chunk, knowledge_node_id__isnull=False)
                .values_list("question_id", "knowledge_node_id")
            ):
                links.setdefault(qid, []).append(node_id)

        out = []
        for qid, qtype, diff, ans, stem in rows:
            out.append(C.Candidate(
                id=qid,
                type=qtype,
                difficulty=float(diff if diff is not None else 3),
                node_ids=tuple(links.get(qid, ())),
                blank_count=C.blank_count_of(ans, stem, qtype),
            ))
        return out, truncated

    # ══════════════════════════════════════════════════════════
    #  添加题目
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def add_questions(
        *,
        org_id: int,
        paper_id: int,
        items: list[dict[str, Any]],
        section_title: str = "",
        operator_id: int | None = None,
        allow_unapproved: bool = False,
    ) -> list[PaperItem]:
        """往卷面添加题目。

        `items` 每项形如 `{question_id, score, section_title?}`。

        契约：
          - 试卷必须处于 **DRAFT**（已定稿的卷子不可改题）
          - 题目必须**可取用**（APPROVED 且配图已确认）——
            除非显式传 `allow_unapproved=True`（仅供草稿阶段试排）
          - 同一题不可在一份卷里出现两次
          - 卷面题号 `seq` 自动接续

        ★ 每道卷面题都会写入**完整快照**（见 `_build_snapshot`）。
        """
        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(
                detail=f"试卷已定稿（{paper.status}），不能再改题。"
                       f"如需修改请先复制为新卷"
            )
        if not items:
            return []

        # 校验题目可取用
        qids = [int(i["question_id"]) for i in items]
        if len(qids) != len(set(qids)):
            raise ValidationFailed(detail="同一份试卷里不能重复加入同一道题")

        usable = set(
            PaperSelector.usable_questions(
                org_id, exclude_question_ids=PaperService._used_ids(org_id, paper_id)
            )
            .filter(id__in=qids)
            .values_list("id", flat=True)
        )
        missing = [q for q in qids if q not in usable]
        if missing and not allow_unapproved:
            blocked = Question.objects.for_org(org_id).filter(id__in=missing)
            detail = []
            for q in blocked:
                if q.status != "APPROVED":
                    detail.append(f"题{q.id} 状态为 {q.status}")
                elif q.has_unconfirmed_figure:
                    detail.append(f"题{q.id} 有未确认配图")
                else:
                    detail.append(f"题{q.id} 不可用")
            raise ZfError(
                ErrorCode.FIGURE_PENDING_CONFIRM
                if any(q.has_unconfirmed_figure for q in blocked)
                else ErrorCode.QUESTION_NOT_APPROVED,
                detail="以下题目不可入卷：" + "；".join(detail[:10]),
                extra={"question_ids": missing},
            )

        next_seq = (
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .aggregate(m=Max("seq"))["m"] or 0
        )

        q_map = PaperService._build_snapshots_bulk(org_id, qids)
        to_create: list[PaperItem] = []
        for it in items:
            qid = int(it["question_id"])
            entry = q_map.get(qid)
            if entry is None:
                raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                              detail=f"题目 {qid} 不存在")
            q, snap, opt_order = entry
            next_seq += 1
            sec = (it.get("section_title") or section_title or "")
            to_create.append(
                PaperItem(
                    org_id=org_id,
                    paper=paper,
                    question=q,
                    section_title=sec,
                    seq=next_seq,
                    score=Decimal(str(it.get("score", 0))),
                    snapshot_json=snap,
                    layout_flags=[],
                    figure_display_scale=_figure_scales(snap),
                    option_order=opt_order,
                )
            )

        created = PaperItem.objects.bulk_create(to_create)
        paper.recalc_totals(save=True)
        return created

    @staticmethod
    @transaction.atomic
    def add_group(
        *,
        org_id: int,
        paper_id: int,
        group_id: int,
        section_title: str = "",
        scores: dict[int, float] | None = None,
        operator_id: int | None = None,
        allow_unapproved: bool = False,
    ) -> list[PaperItem]:
        """把**一个题组**（材料/分析题）整组加入卷面。

        契约：
          - 试卷必须 DRAFT
          - 题组下至少一道小题
          - 同一题组在同一份卷里只能出现一次（`group_key="g<id>"`）
          - 每道小题各自一条 `PaperItem`（配分、作答、批改都按小题走），
            但**共用** `group_id` / `group_seq` / 材料题干快照；
            材料只在**第一道小题**的渲染里印一次（`group_is_first`）

        ★ 为什么不是「一条 PaperItem 装整组」：
          订正/批改/学情都需要**按小题**记分与定位；一条 item 装整组会让
          `Response`（一题一行）没有落点。用 `group_key` 分组、快照记材料，
          既保住小题粒度，又能在卷面上印成一个整体。
        """
        from apps.questionbank.models import QuestionGroup

        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(
                detail=f"试卷已定稿（{paper.status}），不能再改题")

        group = (QuestionGroup.objects.for_org(org_id)
                 .filter(pk=group_id).first())
        if group is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题组不存在")

        gkey = f"g{group.id}"
        if (PaperItem.objects.for_org(org_id)
                .filter(paper_id=paper_id, group_key=gkey).exists()):
            raise ValidationFailed(detail="这个题组已经在这份试卷里了")

        children = list(
            group.questions.filter(deleted_at__isnull=True)
            .order_by("group_seq", "id")
        )
        if not children:
            raise ValidationFailed(detail="题组里没有小题，不能加进试卷")

        qids = [c.id for c in children]
        used = set(PaperService._used_ids(org_id, paper_id))
        dup = [q for q in qids if q in used]
        if dup:
            raise ValidationFailed(
                detail=f"题组里的小题 {dup[:3]} 已在试卷中，不能重复加入")

        if not allow_unapproved:
            bad = [c for c in children if c.status != "APPROVED"]
            if bad:
                raise ZfError(
                    ErrorCode.QUESTION_NOT_APPROVED,
                    detail=f"题组里有 {len(bad)} 道小题未通过审核，"
                           f"不能入卷（先审核或勾选允许未审核）",
                    extra={"question_ids": [c.id for c in bad]},
                )

        next_seq = (
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .aggregate(m=Max("seq"))["m"] or 0
        )
        scores = scores or {}
        created: list[PaperItem] = []
        for idx, ch in enumerate(children):
            next_seq += 1
            snap = PaperService._build_snapshot(ch)
            snap.update({
                "group_id": group.id,
                "group_seq": ch.group_seq or (idx + 1),
                "group_stem_text": group.stem_text,
                "group_stem_html": group.stem_html,
                "group_is_first": idx == 0,
            })
            score = scores.get(ch.group_seq or (idx + 1), 0)
            created.append(PaperItem.objects.create(
                org_id=org_id,
                paper=paper,
                question=ch,
                section_title=section_title,
                seq=next_seq,
                score=Decimal(str(score)),
                snapshot_json=snap,
                layout_flags=[],
                # ★ 需求 1：题组小题同样按图片自身调过的大小印
                figure_display_scale=_figure_scales(snap),
                option_order=[o.label for o in ch.options.order_by("sort_order")],
                group_key=gkey,
            ))

        paper.recalc_totals(save=True)
        return created

    @staticmethod
    @transaction.atomic
    def remove_item(
        *, org_id: int, paper_id: int, item_id: int
    ) -> None:
        """从卷面移除一道题，并重排后续题号。"""
        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(detail="已定稿的试卷不能删题")

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=item_id, paper_id=paper_id)
            .first()
        )
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="卷面题不存在")

        removed_seq = item.seq
        item.delete()
        # 题号重排：两步偏移避免触碰 uq_paper_item_seq 唯一约束且恒满足 >=1 校验
        later_qs = PaperItem.objects.for_org(org_id).filter(
            paper_id=paper_id, seq__gt=removed_seq
        )
        if later_qs.exists():
            offset = 100000
            later_qs.update(seq=F("seq") + offset, updated_at=timezone.now())
            PaperItem.objects.for_org(org_id).filter(
                paper_id=paper_id, seq__gt=removed_seq + offset
            ).update(seq=F("seq") - (offset + 1))

        paper.recalc_totals(save=True)

    @staticmethod
    @transaction.atomic
    def reorder_items(
        *,
        org_id: int,
        paper_id: int,
        updates: list[dict[str, Any]],
        operator_id: int | None = None,
    ) -> Paper:
        """批量重排卷面题号、分值与大题标题（仅 DRAFT）。"""
        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(detail="已定稿的试卷不能调整顺序或分值")

        existing = {
            it.id: it
            for it in PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .order_by("seq")
        }
        if not existing:
            return paper

        if len(updates) != len(existing):
            raise ValidationFailed(
                detail=f"重排条目数（{len(updates)}）与当前卷面题数（{len(existing)}）不一致"
            )

        seen_ids: set[int] = set()
        now = timezone.now()
        offset = 100000
        to_update: list[PaperItem] = []

        # 先临时抬高 seq 避免唯一索引碰撞
        PaperItem.objects.for_org(org_id).filter(paper_id=paper_id).update(
            seq=F("seq") + offset
        )

        for new_seq, u in enumerate(updates, 1):
            iid = int(u["item_id"])
            if iid in seen_ids:
                raise ValidationFailed(detail=f"重复的卷面题 id: {iid}")
            it = existing.get(iid)
            if it is None:
                raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"卷面题 {iid} 不存在")
            seen_ids.add(iid)
            it.seq = new_seq
            if "score" in u and u["score"] is not None:
                val = Decimal(str(u["score"])).quantize(Decimal("0.01"))
                if val <= 0:
                    raise ValidationFailed(detail=f"第 {new_seq} 题分值必须大于 0")
                it.score = val
            if "section_title" in u and u["section_title"] is not None:
                it.section_title = str(u["section_title"])
            it.updated_at = now
            to_update.append(it)

        PaperItem.objects.bulk_update(
            to_update, ["seq", "score", "section_title", "updated_at"]
        )
        paper.recalc_totals(save=True)
        audit_log.record(
            A_PAPER_UPDATE, paper, operator_id, org_id=org_id,
            before={"item_count": len(existing)},
            after={"reordered": len(to_update), "total_score": str(paper.total_score)},
            reason="调整卷面题目顺序与分值",
        )
        return paper

    @staticmethod
    @transaction.atomic
    def replace_item(
        *,
        org_id: int,
        paper_id: int,
        item_id: int,
        operator_id: int | None = None,
        target_question_id: int | None = None,
        match_reason_override: str = "",
    ) -> dict[str, Any]:
        """单题换题（支持指定目标题或纯算法匹配：变式 > 同知识点相近难度 > 同题型相近难度）。"""
        from apps.paper import composer as C
        from apps.questionbank.models import (
            QuestionKnowledge,
            QuestionRelation,
            QuestionRelationType,
        )

        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(detail="已定稿的试卷不能换题")

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=item_id, paper_id=paper_id)
            .select_related("question")
            .first()
        )
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="卷面题不存在")

        old_q = item.question
        qtype = (item.snapshot_json or {}).get("type") or old_q.type
        orig_diff = float(old_q.difficulty_effective or 3.0)

        pool_qs = PaperSelector.usable_questions(
            org_id,
            paper_id=paper_id,
            course_id=paper.course_id,
            question_types=[qtype],
        )

        # 1) 优先变式题
        variant_ids = list(
            QuestionRelation.objects.for_org(org_id)
            .filter(
                Q(from_question_id=old_q.id) | Q(to_question_id=old_q.id),
                relation=QuestionRelationType.VARIANT,
            )
            .values_list("from_question_id", "to_question_id")
        )
        cand_variant_ids = {
            qid
            for pair in variant_ids
            for qid in pair
            if qid and qid != old_q.id
        }

        chosen_id: int | None = None
        match_reason = ""

        if target_question_id is not None:
            if not pool_qs.filter(pk=target_question_id).exists():
                raise ValidationFailed(detail=f"指定题目 {target_question_id} 不在可用候选池中或已在本卷")
            chosen_id = int(target_question_id)
            match_reason = match_reason_override or "指定换题"

        if chosen_id is None and cand_variant_ids:
            chosen_id = (
                pool_qs.filter(id__in=cand_variant_ids)
                .order_by("id")
                .values_list("id", flat=True)
                .first()
            )
            if chosen_id is not None:
                match_reason = "同题变式"

        # 2) 同知识点 + 同题型（按难度差升序）
        node_ids = list(
            QuestionKnowledge.objects.for_org(org_id)
            .filter(question_id=old_q.id, knowledge_node_id__isnull=False)
            .values_list("knowledge_node_id", flat=True)
        )
        if chosen_id is None and node_ids:
            kp_rows = list(
                pool_qs.filter(knowledge_links__knowledge_node_id__in=node_ids)
                .distinct()
                .values_list("id", "difficulty_effective")[:200]
            )
            if kp_rows:
                kp_rows.sort(
                    key=lambda r: (abs(float(r[1] or 3.0) - orig_diff), r[0])
                )
                chosen_id = kp_rows[0][0]
                match_reason = "同知识点相近难度"

        # 3) 同课程同题型（按难度差升序）
        if chosen_id is None:
            same_rows = list(
                pool_qs.values_list("id", "difficulty_effective")[:200]
            )
            if same_rows:
                same_rows.sort(
                    key=lambda r: (abs(float(r[1] or 3.0) - orig_diff), r[0])
                )
                chosen_id = same_rows[0][0]
                match_reason = "同题型相近难度"

        if chosen_id is None:
            raise C.CandidateInsufficientError([{
                "type": qtype,
                "section_title": item.section_title,
                "need": 1,
                "got": 0,
                "short": 1,
                "degrade_level": 0,
                "question_id": old_q.id,
                "node_ids": node_ids,
            }])

        q_map = PaperService._build_snapshots_bulk(org_id, [chosen_id])
        new_q, snap, opt_order = q_map[chosen_id]
        item.question = new_q
        item.snapshot_json = snap
        item.layout_flags = []
        item.figure_display_scale = _figure_scales(snap)
        item.option_order = opt_order
        item.save(update_fields=[
            "question", "snapshot_json", "layout_flags",
            "figure_display_scale", "option_order", "updated_at",
        ])

        audit_log.record(
            A_PAPER_UPDATE, paper, operator_id, org_id=org_id,
            before={"seq": item.seq, "question_id": old_q.id},
            after={"seq": item.seq, "question_id": new_q.id, "reason": match_reason},
            reason=f"第 {item.seq} 题换题（{match_reason}）",
        )
        return {
            "replaced_item_id": item.id,
            "seq": item.seq,
            "old_question_id": old_q.id,
            "new_question_id": new_q.id,
            "match_reason": match_reason,
        }

    # ══════════════════════════════════════════════════════════
    #  ★ 快照
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def _build_snapshot(q: Question) -> dict[str, Any]:
        """构造题目快照（内存排序/过滤以复用 prefetch_related 缓存）。"""
        raw_opts = sorted(q.options.all(), key=lambda o: (o.sort_order, o.id))
        options = [
            {
                "label": o.label,
                "content_text": o.content_text,
                "content_html": o.content_html,
                "is_correct": o.is_correct,
                "sort_order": o.sort_order,
            }
            for o in raw_opts
        ]
        # ★★ 判断题的选项兜底（2026-10-17）：题库里有 618 道判断题
        #   **没有 `question_option` 行**（答案只存布尔值），
        #   于是快照 `options` 是空数组 → 学生端线上作答没有可点的选项。
        #   这里按规范内容补 `A` = 正确 / `B` = 错误，`is_correct` 从答案反推。
        if not options and (q.type or "").upper() == "TRUE_FALSE":
            from apps.common.constants import TRUE_FALSE_CONTENTS

            is_true = (q.answer or {}).get("value") is True
            options = [
                {
                    "label": label,
                    "content_text": text,
                    "content_html": text,
                    "is_correct": (label == "A") == is_true,
                    "sort_order": i,
                }
                for i, (label, text) in enumerate(TRUE_FALSE_CONTENTS, 1)
            ]
        raw_imgs = sorted(
            (im for im in q.images.all() if im.deleted_at is None),
            key=lambda im: (im.seq_in_question, im.id),
        )
        images = [
            {
                "image_id": im.id,
                "asset_id": im.asset_id,
                "attach_point": im.attach_point,
                "seq_in_question": im.seq_in_question,
                "caption": im.caption,
                "review_status": im.review_status,
                "figure_category": getattr(im, "figure_category", ""),
                "display_scale": _figure_scale_of(im),
            }
            for im in raw_imgs
        ]
        nodes = [
            {
                "node_id": link.knowledge_node_id,
                "code": link.knowledge_node.code,
                "name": link.knowledge_node.name,
                "is_primary": link.is_primary,
            }
            for link in q.knowledge_links.all()
        ]
        subs = PaperService._snapshot_subs(q)

        return {
            "question_uuid": str(q.uuid),
            "question_id": q.id,
            "type": q.type,
            "stem_text": q.stem_text,
            "stem_html": q.stem_html,
            "options": options,
            "answer": q.answer,
            "answer_text": q.answer_text,
            "explanation_text": q.explanation_text,
            "explanation_html": q.explanation_html,
            "images": images,
            "knowledge_nodes": nodes,
            "sub_questions": subs,
            "sub_count": len(subs),
            "sub_scores": {str(r["no"]): r["score"] for r in subs},
            "difficulty_effective": str(q.difficulty_effective),
            "difficulty_band": q.difficulty_band,
            "source_type": q.source_type,
            "option_layout": q.option_layout or "",
            "figure_layout": q.figure_layout or "",
            "snapshot_at": timezone.now().isoformat(),
        }

    @staticmethod
    def _build_snapshots_bulk(
        org_id: int, qids: Iterable[int],
    ) -> dict[int, tuple[Question, dict[str, Any], list[str]]]:
        """批量预取并构建快照，避免逐题 N+1。"""
        unique_ids = list(dict.fromkeys(int(x) for x in qids))
        if not unique_ids:
            return {}
        qs = (
            Question.objects.for_org(org_id)
            .filter(id__in=unique_ids)
            .prefetch_related("options", "images", "knowledge_links__knowledge_node")
        )
        out: dict[int, tuple[Question, dict[str, Any], list[str]]] = {}
        for q in qs:
            snap = PaperService._build_snapshot(q)
            opt_order = [
                o.label for o in sorted(q.options.all(), key=lambda x: (x.sort_order, x.id))
            ]
            out[q.id] = (q, snap, opt_order)
        return out

    @staticmethod
    def _snapshot_subs(q: Question) -> list[dict[str, Any]]:
        """整题的小问 → 快照里的结构（按 `no` 升序）。

        ★ 排序必须在这里做一次：`sub_questions` 是老师编过的 JSON，
          顺序**通常**是对的，但「删一问再补一问」会留下 1/3/2 这种残留。
          卷面按数组顺序印刷，判分按 `no` 对位 —— 两者不一致时，
          学生会看到「第 (2) 问」而机器去对第 (3) 问的标准答案，
          错得不留痕迹。
        """
        rows: list[dict[str, Any]] = []
        for s in (q.sub_questions or []):
            if not isinstance(s, dict):
                continue
            ans = s.get("answer")
            rows.append({
                "no": int(s.get("no") or 0),
                "stem_text": s.get("stem_text") or "",
                "stem_html": s.get("stem_html") or "",
                "qtype": str(s.get("qtype") or ""),
                "options": list(s.get("options") or []),
                "answer": dict(ans) if isinstance(ans, dict) else {},
                "answer_text": s.get("answer_text") or "",
                # ★ 分值存成字符串：`Decimal` 进 JSONField 会在
                #   `json.dumps` 上炸，而 `float` 会引入 0.1+0.2 那种误差。
                "score": str(s.get("score") or 0),
                "warnings": list(s.get("warnings") or []),
            })
        rows.sort(key=lambda r: r["no"])
        return rows

    # ══════════════════════════════════════════════════════════
    #  ★ 定稿门禁
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def check_finalize(
        org_id: int,
        paper_id: int,
        *,
        paper: Paper | None = None,
        items: list[PaperItem] | None = None,
    ) -> FinalizeCheck:
        """定稿前检查（**只读**，不修改任何数据）。"""
        from apps.questionbank.models import mentions_figure

        if paper is None:
            paper = PaperService._must_get(org_id, paper_id)
        if items is None:
            items = list(
                PaperItem.objects.for_org(org_id)
                .filter(paper_id=paper_id)
                .select_related("question")
                .order_by("seq")
            )

        total = sum(float(i.score) for i in items)
        chk = FinalizeCheck(
            paper_id=paper_id, title=paper.title,
            item_count=len(items), total_score=total,
        )

        # B-01
        if not items:
            chk.issues.append(FinalizeIssue(
                code="B-01", detail="卷面没有任何题目，无法定稿"
            ))
            return chk

        qids = [it.question_id for it in items]
        has_img_qids: set[int] = set()
        pending_img_by_q: dict[int, list[int]] = {}
        for qid, img_id, rstatus in (
            QuestionImage.objects.for_org(org_id)
            .filter(question_id__in=qids, deleted_at__isnull=True)
            .values_list("question_id", "id", "review_status")
        ):
            has_img_qids.add(qid)
            if rstatus == "PENDING":
                pending_img_by_q.setdefault(qid, []).append(img_id)

        seen: dict[int, int] = {}
        for it in items:
            q = it.question

            # B-05 题目已删（软删除后 deleted_at 非空，快照仍在）
            if q.deleted_at is not None:
                chk.issues.append(FinalizeIssue(
                    code="B-05", question_id=q.id,
                    detail=f"第 {it.seq} 题在题库中已被删除",
                ))
                continue

            # B-02 状态
            if q.status != "APPROVED":
                chk.issues.append(FinalizeIssue(
                    code="B-02", question_id=q.id,
                    detail=f"第 {it.seq} 题状态为 {q.status}，未通过审核",
                ))

            # B-03 配图未确认
            pending = pending_img_by_q.get(q.id)
            if pending:
                chk.issues.append(FinalizeIssue(
                    code="B-03", question_id=q.id,
                    detail=f"第 {it.seq} 题有 {len(pending)} 张配图未确认"
                           f"（image_id={pending}）",
                ))

            # B-04 提到图但无图
            if q.id not in has_img_qids and mentions_figure(q.stem_text):
                chk.issues.append(FinalizeIssue(
                    code="B-04", question_id=q.id,
                    detail=f"第 {it.seq} 题题干提到图但没有任何配图",
                ))

            # B-06 重复
            if q.id in seen:
                chk.issues.append(FinalizeIssue(
                    code="B-06", question_id=q.id,
                    detail=f"第 {it.seq} 题与第 {seen[q.id]} 题重复",
                ))
            else:
                seen[q.id] = it.seq

            # W-01 配分为 0
            if float(it.score) <= 0:
                chk.issues.append(FinalizeIssue(
                    code="W-01", question_id=q.id, blocking=False,
                    detail=f"第 {it.seq} 题配分为 0",
                ))

            # W-02 排版标记
            if it.layout_flags:
                chk.issues.append(FinalizeIssue(
                    code="W-02", question_id=q.id, blocking=False,
                    detail=f"第 {it.seq} 题有排版问题标记 {it.layout_flags}",
                ))

        # W-03 知识点覆盖
        cov = PaperSelector.coverage(org_id, paper_id)
        if cov.total_nodes and cov.coverage < 0.30:
            chk.issues.append(FinalizeIssue(
                code="W-03", blocking=False,
                detail=f"知识点覆盖仅 {cov.coverage:.1%}"
                       f"（{cov.covered_nodes}/{cov.total_nodes}），低于 30%",
            ))

        # ★★ W-04 卷面实算总分 ≠ 期望总分（`P1-58b`）
        #
        #   ★ 为什么是**非阻断**（`blocking=False`）：
        #     分值不符是**内容/设计**问题，老师可能有意为之
        #     （比如故意留 8 分附加题）。拦住定稿会让他无路可走 ——
        #     正确做法是**明确提示 + 给差额**，让他决定。
        #
        #   ★ 差额必须**带符号**：只说「不一致」老师不知道该加还是该减。
        from apps.paper.scoring import check_total

        tc = check_total(target_total=paper.target_total_score, actual_total=total)
        if tc.checked and not tc.consistent:
            chk.issues.append(FinalizeIssue(
                code="W-04", blocking=False,
                detail=f"{tc.detail}。可改期望总分，或调整各题配分",
            ))

        return chk

    @staticmethod
    @transaction.atomic
    def finalize_paper(
        *,
        org_id: int,
        paper_id: int,
        operator_id: int | None = None,
        force: bool = False,
        reason: str = "",
    ) -> Paper:
        """定稿。

        契约：
          - **默认严格**：任一阻断项存在就拒绝定稿
          - `force=True` 可跳过阻断项强制定稿，但**必须填 `reason`**，
            且会以 `strict` 模式写审计（强制定稿是合规关注点）
          - 定稿后试卷不可再改题（`add_questions` 会拒绝）

        ★ 这是第三条硬约束的落地入口。
        """
        paper = PaperService._must_get(org_id, paper_id)
        items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .select_related("question")
            .order_by("seq")
        )
        chk = PaperService.check_finalize(org_id, paper_id, paper=paper, items=items)
        if not chk.can_finalize:
            if not force:
                raise ZfError(
                    ErrorCode.FIGURE_MISSING_REFERENCED
                    if any(i.code in ("B-03", "B-04") for i in chk.blocking)
                    else ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=chk.summary() + "：" + "；".join(
                        i.detail for i in chk.blocking[:8]
                    ),
                    extra={
                        "blocking": [
                            {"code": i.code, "detail": i.detail,
                             "question_id": i.question_id}
                            for i in chk.blocking[:20]
                        ],
                    },
                )
            if not (reason or "").strip():
                raise ValidationFailed(
                    detail="强制定稿必须填写理由（会记入审计）"
                )

        from apps.paper.coverage import check_paper_coverage

        cov = check_paper_coverage(org_id, paper_id, paper=paper, items=items)
        if not cov["can_publish"]:
            if not force:
                detail = "；".join(
                    b["message"] for b in cov["blocking"][:6])
                raise ZfError(
                    ErrorCode.PAPER_COVERAGE_BLOCKED,
                    detail=f"试卷体检未通过：{detail}",
                    extra={"coverage": cov},
                )
            if not (reason or "").strip():
                raise ValidationFailed(
                    detail="体检有阻断项，强制发布必须填写理由（会记入审计）"
                )

        before = {"status": paper.status}

        # 定稿瞬间批量刷新快照：把教师审核后的最终版写进卷面
        q_map = PaperService._build_snapshots_bulk(
            org_id, [it.question_id for it in items]
        )
        now = timezone.now()
        to_update: list[PaperItem] = []
        for it in items:
            entry = q_map.get(it.question_id)
            if entry is not None:
                it.snapshot_json = entry[1]
                it.updated_at = now
                to_update.append(it)
        if to_update:
            PaperItem.objects.bulk_update(to_update, ["snapshot_json", "updated_at"])

        paper.status = "FINALIZED"
        paper.finalized_at = now
        paper.total_score = sum((i.score for i in items), Decimal("0")).quantize(Decimal("0.01"))
        paper.item_count = len(items)
        paper.save(update_fields=["status", "finalized_at", "total_score",
                                  "item_count", "updated_at"])

        audit_log.record_strict(
            A_PAPER_FINALIZE, paper, operator_id,
            before=before,
            after={"status": paper.status, "item_count": paper.item_count,
                   "total_score": str(paper.total_score), "forced": force,
                   # ★ 强制发布时把阻断项写进审计：
                   #   「他明知道有阻断还是发了」必须能查出来是哪几条。
                   "coverage_blocking": [
                       b["code"] for b in cov["blocking"]] if force else []},
            reason=reason or ("强制定稿" if force else ""),
        )
        return paper

    @staticmethod
    @transaction.atomic
    def refresh_snapshots(*, org_id: int, paper_id: int) -> int:
        """刷新卷面快照（**仅限 DRAFT**）。

        ★ 已定稿的卷子**不允许**刷新快照——否则「题库改了卷子不变」
          这条保证就破了。要更新内容必须改成新卷。
        """
        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(
                detail="已定稿的试卷不允许刷新快照。"
                       "如题目有更新请复制为新卷重新定稿"
            )
        items = list(PaperItem.objects.for_org(org_id).filter(paper_id=paper_id))
        if not items:
            return 0
        q_map = PaperService._build_snapshots_bulk(
            org_id, [it.question_id for it in items]
        )
        now = timezone.now()
        to_update: list[PaperItem] = []
        for it in items:
            entry = q_map.get(it.question_id)
            if entry is not None:
                it.snapshot_json = entry[1]
                it.updated_at = now
                to_update.append(it)
        if to_update:
            PaperItem.objects.bulk_update(to_update, ["snapshot_json", "updated_at"])
        return len(to_update)

    # ══════════════════════════════════════════════════════════
    #  配分建议与总分校验（`P1-58b`）
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def score_allocation(
        *, org_id: int, paper_id: int,
        target_total: Decimal | float | int | None = None,
    ) -> dict[str, Any]:
        """给出**配分建议**（按目标总分反推每空分值）。

        ★ 只读：不修改卷面配分。老师确认后再调 `apply_allocation()`。
          「先给建议、让老师决定」比「直接改了他的卷子」安全得多 ——
          改配分会连带影响已发布的作业与已录的成绩。

        `target_total` 不传时用 `paper.target_total_score`；
        两者都没有则返回 `needs_target=True`（前端提示先填目标分）。
        """
        from apps.paper import composer as C
        from apps.paper.scoring import suggest_allocation

        paper = PaperService._must_get(org_id, paper_id)
        target = target_total if target_total is not None \
            else paper.target_total_score

        items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .select_related("question")
            .order_by("seq")
        )
        # 按 (大题标题, 题型) 聚合：同一大题内题型一致，用它分组最贴近老师的认知
        groups: dict[tuple[str, str], list[PaperItem]] = {}
        seq_units: dict[int, int] = {}
        for it in items:
            q = it.question
            snap = it.snapshot_json or {}
            qtype = snap.get("type") or q.type
            key = (it.section_title or "未分节", qtype)
            groups.setdefault(key, []).append(it)
            seq_units[it.seq] = C.blank_count_of(
                snap.get("answer") if snap.get("answer") is not None else q.answer,
                snap.get("stem_text") or q.stem_text,
                qtype,
            )

        sections = []
        for k, v in groups.items():
            qtype = k[1]
            unit_total = sum(seq_units.get(x.seq, 1) for x in v)
            cur_sub = float(sum(x.score for x in v))
            sections.append({
                "section_title": k[0],
                "type": qtype,
                "count": len(v),
                "unit_count": unit_total,
                # ★ 现有单位分值：填空题取每空均分，其余取首题分值
                "current_score": (
                    round(cur_sub / unit_total, 2)
                    if qtype == "FILL_BLANK" and unit_total > 0
                    else (float(v[0].score) if v else None)
                ),
                "current_subtotal": cur_sub,
                "seqs": [x.seq for x in v],
            })

        actual = Decimal(str(sum(float(i.score) for i in items))
                         ).quantize(Decimal("0.01"))
        if target is None:
            return {
                "paper_id": paper_id,
                "needs_target": True,
                "target_total": None,
                "actual_total": str(actual),
                "sections": sections,
                "message": "请先填「期望总分」，系统才能反推配分建议",
            }

        plan = suggest_allocation(
            sections=[{
                "type": s["type"],
                "count": s["unit_count"] if s["type"] == "FILL_BLANK" else s["count"],
                "current_score": s["current_score"],
            } for s in sections],
            target_total=target,
        )

        # ★★ 把「按题型的建议」展开成逐题分值（`{题号: 分值}`）：
        #    填空题每题分值 = 建议每空分值 × 该题空数。
        by_type: dict[str, list[int]] = {}
        for s in sections:
            by_type.setdefault(s["type"], []).extend(s["seqs"])
        expanded: dict[str, str] = {}
        for a in plan.allocations:
            for seq in by_type.get(a.type, []):
                u = seq_units.get(seq, 1) if a.type == "FILL_BLANK" else 1
                expanded[str(seq)] = str((a.suggested_score * u).quantize(Decimal("0.01")))

        return {
            "paper_id": paper_id,
            "needs_target": False,
            "target_total": str(plan.target_total),
            "actual_total": str(actual),
            "suggested_total": str(plan.suggested_total),
            "shortfall": str(plan.shortfall),
            "granularity": str(plan.granularity),
            "ok": plan.ok,
            "messages": plan.messages,
            "sections": sections,
            # ★ 逐题建议：前端可直接拿去调 `apply/`
            "expanded": expanded,
            "suggested_total_from_expanded": str(
                sum((Decimal(v) for v in expanded.values()), Decimal("0"))
            ),
            "allocations": [
                {
                    "type": a.type,
                    "count": a.count,
                    "unit": "空" if a.type == "FILL_BLANK" else "题",
                    "weight": a.weight,
                    "suggested_score": str(a.suggested_score),
                    "subtotal": str(a.subtotal),
                    "current_score": (str(a.current_score)
                                      if a.current_score is not None else None),
                }
                for a in plan.allocations
            ],
        }

    @staticmethod
    def set_target_total(
        *, org_id: int, paper_id: int,
        target_total: Decimal | float | int | None,
        operator_id: int | None = None,
    ) -> Paper:
        """设/清「期望总分」。

        ★ 已定稿的卷子**不允许改**：总分配分是已发布作业与成绩的依据，
          改它会让历史分数对不上。要改请复制为新卷。
        """
        paper = PaperService._must_get(org_id, paper_id)
        if paper.status == "FINALIZED" and target_total is not None:
            raise ValidationFailed(
                detail="已定稿的试卷不允许改期望总分。"
                       "如需要请复制为新卷"
            )
        before = {"target_total_score": str(paper.target_total_score)}
        paper.target_total_score = (
            None if target_total is None
            else Decimal(str(target_total)).quantize(Decimal("0.01"))
        )
        paper.save(update_fields=["target_total_score", "updated_at"])
        audit_log.record(
            A_PAPER_TOTAL, paper, operator_id, org_id=org_id,
            before=before,
            after={"target_total_score": str(paper.target_total_score)},
            reason="设置期望总分",
        )
        return paper

    @staticmethod
    @transaction.atomic
    def apply_allocation(
        *, org_id: int, paper_id: int,
        scores: dict[int, Decimal | float | str],
        operator_id: int | None = None,
    ) -> dict[str, Any]:
        """按建议**写入**卷面配分。`scores` 是 `{卷面题号: 分值}`。

        ★★ 为什么按 `seq` 而不是 `paper_item_id`：
          老师看到的是「第 3 题给 5 分」，而不是内部 id。
          前端从建议里拿到的也是题型 → 再展开成题号 → 逐个赋值。

        ★ 只允许 DRAFT：已定稿的配分是历史成绩的依据。
        ★ 单题分值必须 > 0：0 分题会让「得分率」计算除零。
        """
        paper = PaperService._must_get(org_id, paper_id)
        if paper.status != "DRAFT":
            raise ValidationFailed(
                detail="只有草稿状态才能调整配分。"
                       "已定稿的试卷配分是历史成绩的依据"
            )

        items = {it.seq: it
                 for it in PaperItem.objects.for_org(org_id)
                 .filter(paper_id=paper_id)}
        dirty_items: list[PaperItem] = []
        now = timezone.now()
        for seq, sc in scores.items():
            it = items.get(int(seq))
            if it is None:
                raise ValidationFailed(detail=f"卷面没有第 {seq} 题")
            val = Decimal(str(sc)).quantize(Decimal("0.01"))
            if val <= 0:
                raise ValidationFailed(
                    detail=f"第 {seq} 题的分值必须大于 0（收到 {val}）"
                )
            if it.score != val:
                it.score = val
                it.updated_at = now
                dirty_items.append(it)
        if dirty_items:
            PaperItem.objects.bulk_update(dirty_items, ["score", "updated_at"])
        changed = len(dirty_items)

        paper.recalc_totals(save=True)
        audit_log.record(
            A_PAPER_TOTAL, paper, operator_id, org_id=org_id,
            before={"changed": 0},
            after={"changed": changed, "total": str(paper.total_score)},
            reason="按建议调整配分",
        )
        return {
            "changed": changed,
            "total_score": str(paper.total_score),
            "target_total_score": (str(paper.target_total_score)
                                   if paper.target_total_score is not None
                                   else None),
        }

    # ══════════════════════════════════════════════════════════
    #  AB 卷 / 复制
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def duplicate_paper(
        *,
        org_id: int,
        paper_id: int,
        variant_label: str = "",
        title: str = "",
        share_group: bool = True,
        created_by_id: int | None = None,
    ) -> Paper:
        """复制试卷（用于出 AB 卷）。

        契约：
          - 新卷状态为 **DRAFT**（复制出来的卷子必须重新审核定稿）
          - `share_group=True` 时两卷共享 `paper_group_id`，
            这样 AB 卷等值校验能把它们配成一组
          - 卷面题的题号、配分、大题归属、快照全部照搬
        """
        src = PaperService._must_get(org_id, paper_id)

        group_id = src.paper_group_id
        if share_group and not group_id:
            # 首卷还没有组号：用它的主键当组号（简单且稳定）
            group_id = src.id
            src.paper_group_id = group_id
            src.save(update_fields=["paper_group_id", "updated_at"])

        dst = Paper.objects.create(
            org_id=org_id,
            course_id=src.course_id,
            subject=src.subject,
            grade_band=src.grade_band,
            title=title or f"{src.title}（{variant_label or '副本'}）",
            purpose=src.purpose,
            compose_mode=src.compose_mode,
            compose_config=src.compose_config,
            difficulty_expect=src.difficulty_expect,
            random_seed=src.random_seed,
            layout_config=src.layout_config,
            paper_group_id=group_id if share_group else None,
            variant_label=variant_label,
            source_paper=src,
            status="DRAFT",
            created_by_id=created_by_id,
        )

        src_items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .order_by("seq")
        )
        if src_items:
            PaperItem.objects.bulk_create([
                PaperItem(
                    org_id=org_id,
                    paper=dst,
                    question_id=it.question_id,
                    section_title=it.section_title,
                    seq=it.seq,
                    score=it.score,
                    snapshot_json=it.snapshot_json,
                    layout_flags=it.layout_flags,
                    figure_display_scale=it.figure_display_scale,
                    option_order=it.option_order,
                    group_key=it.group_key,
                )
                for it in src_items
            ])

        dst.recalc_totals(save=True)
        return dst

    @staticmethod
    @transaction.atomic
    def generate_variant_paper(
        *,
        org_id: int,
        paper_id: int,
        variant_label: str = "B",
        title: str = "",
        created_by_id: int | None = None,
    ) -> dict[str, Any]:
        """基于既有试卷一键生成等值 B 卷（同题型、同知识点、相近难度，优先题库变式）。"""
        from apps.questionbank.models import (
            QuestionKnowledge,
            QuestionRelation,
            QuestionRelationType,
        )

        dst = PaperService.duplicate_paper(
            org_id=org_id,
            paper_id=paper_id,
            variant_label=variant_label or "B",
            title=title,
            share_group=True,
            created_by_id=created_by_id,
        )
        dst_items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=dst.id)
            .select_related("question")
            .order_by("seq")
        )
        if not dst_items:
            return {
                "paper_id": dst.id,
                "variant_label": dst.variant_label,
                "total_items": 0,
                "replaced_count": 0,
                "variant_matched_count": 0,
                "kp_matched_count": 0,
                "kept_count": 0,
            }

        orig_qids = [it.question_id for it in dst_items if it.question_id]
        used_ids: set[int] = set(orig_qids)
        needed_types = sorted({
            (it.snapshot_json or {}).get("type") or it.question.type
            for it in dst_items
        })

        pool_rows = list(
            PaperSelector.usable_questions(
                org_id,
                course_id=dst.course_id,
                exclude_question_ids=used_ids,
                question_types=needed_types,
            )
            .values_list("id", "type", "difficulty_effective")[:5000]
        )
        pool_ids = [r[0] for r in pool_rows]
        pool_kp: dict[int, set[int]] = {}
        if pool_ids:
            for qid, nid in QuestionKnowledge.objects.for_org(org_id).filter(
                question_id__in=pool_ids, knowledge_node_id__isnull=False
            ).values_list("question_id", "knowledge_node_id"):
                pool_kp.setdefault(qid, set()).add(nid)

        orig_kp: dict[int, set[int]] = {}
        for qid, nid in QuestionKnowledge.objects.for_org(org_id).filter(
            question_id__in=orig_qids, knowledge_node_id__isnull=False
        ).values_list("question_id", "knowledge_node_id"):
            orig_kp.setdefault(qid, set()).add(nid)

        variant_map: dict[int, list[int]] = {}
        for fq, tq in QuestionRelation.objects.for_org(org_id).filter(
            Q(from_question_id__in=orig_qids) | Q(to_question_id__in=orig_qids),
            relation=QuestionRelationType.VARIANT,
        ).values_list("from_question_id", "to_question_id"):
            if fq in orig_qids and tq not in used_ids:
                variant_map.setdefault(fq, []).append(tq)
            if tq in orig_qids and fq not in used_ids:
                variant_map.setdefault(tq, []).append(fq)

        by_type_pool: dict[str, list[tuple[int, float]]] = {}
        for qid, qt, diff in pool_rows:
            by_type_pool.setdefault(qt, []).append((qid, float(diff or 3.0)))

        replacements: dict[int, int] = {}
        variant_cnt = 0
        kp_cnt = 0
        kept_cnt = 0

        for it in dst_items:
            old_qid = it.question_id
            qtype = (it.snapshot_json or {}).get("type") or it.question.type
            orig_diff = float(it.question.difficulty_effective or 3.0)
            chosen: int | None = None

            for vid in variant_map.get(old_qid, ()):
                if vid not in used_ids and any(qid == vid for qid, _ in by_type_pool.get(qtype, ())):
                    chosen = vid
                    variant_cnt += 1
                    break

            if chosen is None:
                okp = orig_kp.get(old_qid, set())
                cands = [
                    (abs(d - orig_diff), qid)
                    for qid, d in by_type_pool.get(qtype, ())
                    if qid not in used_ids and (not okp or (pool_kp.get(qid, set()) & okp))
                ]
                if cands:
                    cands.sort()
                    chosen = cands[0][1]
                    kp_cnt += 1

            if chosen is None:
                cands = [
                    (abs(d - orig_diff), qid)
                    for qid, d in by_type_pool.get(qtype, ())
                    if qid not in used_ids
                ]
                if cands:
                    cands.sort()
                    chosen = cands[0][1]

            if chosen is not None:
                used_ids.add(chosen)
                replacements[it.id] = chosen
            else:
                kept_cnt += 1

        if replacements:
            q_map = PaperService._build_snapshots_bulk(org_id, list(replacements.values()))
            for it in dst_items:
                new_qid = replacements.get(it.id)
                if new_qid is None:
                    continue
                new_q, snap, opt_order = q_map[new_qid]
                it.question = new_q
                it.snapshot_json = snap
                it.layout_flags = []
                it.figure_display_scale = _figure_scales(snap)
                it.option_order = opt_order
            PaperItem.objects.bulk_update(
                [it for it in dst_items if it.id in replacements],
                ["question", "snapshot_json", "layout_flags", "figure_display_scale", "option_order", "updated_at"],
            )
            dst.recalc_totals(save=True)

        audit_log.record(
            A_PAPER_CREATE, dst, created_by_id, org_id=org_id,
            after={
                "source_paper_id": paper_id,
                "variant_label": dst.variant_label,
                "replaced_count": len(replacements),
            },
            reason=f"基于试卷 #{paper_id} 生成等值 {dst.variant_label} 卷",
        )
        return {
            "paper_id": dst.id,
            "variant_label": dst.variant_label,
            "total_items": len(dst_items),
            "replaced_count": len(replacements),
            "variant_matched_count": variant_cnt,
            "kp_matched_count": kp_cnt,
            "kept_count": kept_cnt,
        }

    # ══════════════════════════════════════════════════════════
    #  内部
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def _used_ids(org_id: int, paper_id: int) -> list[int]:
        return list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .values_list("question_id", flat=True)
        )

    @staticmethod
    def _must_get(org_id: int, paper_id: int) -> Paper:
        p = Paper.objects.for_org(org_id).filter(pk=paper_id).first()
        if p is None:
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail=f"试卷 {paper_id} 不存在或不属于本机构",
            )
        return p


    # ══════════════════════════════════════════════════════════
    #  删除
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def delete_paper(
        *,
        org_id: int,
        paper_id: int,
        operator_id: int | None = None,
    ) -> Paper:
        """删除**草稿**试卷（软删）。

        ★★ 为什么必须走服务层而不是在视图里写 ORM：

          删除要同时处理两件容易漏的事：
            1. `paper_item` 是**普通模型**（不软删），必须**物理删**；
               漏了会留下指向已删试卷的孤儿行，而孤儿行会让
               「题库使用率」「组卷次数」这类统计虚高。
            2. `Paper` 是**软删模型**，保留 `deleted_at` 便于追溯。

          两者删法不同，散在视图里迟早有人只写一半。

        ★ 定稿后的卷**不允许删**：它可能已被任务发布、学生已作答。
          那是历史档案，要作废应走状态流转，而不是删掉——
          删了会让已交的答题记录找不到卷子。
        """
        p = PaperService._must_get(org_id, paper_id)
        if p.status != "DRAFT":
            raise ValidationFailed(
                detail=f"试卷已定稿（{p.status}），不能删除。"
                       f"已发布的卷子是历史档案，如需作废请走状态流转"
            )
        before = {"title": p.title, "status": p.status,
                  "item_count": p.item_count}
        # ★ 顺序：先物理删卷面题，再软删试卷。
        PaperItem.objects.for_org(org_id).filter(paper_id=paper_id).delete()
        p.delete()
        audit_log.record(
            AuditAction.PAPER_DELETE, p, operator_id, org_id=org_id,
            before=before, after={"deleted": True},
            reason="删除草稿试卷",
        )
        return p

    @staticmethod
    @transaction.atomic
    def archive_paper(
        *, org_id: int, paper_id: int, operator_id: int | None = None,
    ) -> Paper:
        """归档已定稿试卷；历史作答、快照与成绩全部保留。"""
        from apps.common.constants import PaperStatus

        p = PaperService._must_get(org_id, paper_id)
        if p.status == PaperStatus.ARCHIVED:
            return p
        if p.status != PaperStatus.FINALIZED:
            raise ValidationFailed(
                detail="只有已定稿试卷可以归档；草稿请直接删除")
        before = {"status": p.status}
        p.status = PaperStatus.ARCHIVED
        p.save(update_fields=["status", "updated_at"])
        audit_log.record(
            A_PAPER_UPDATE, p, operator_id, org_id=org_id,
            before=before, after={"status": p.status}, reason="归档试卷",
        )
        return p

    # ══════════════════════════════════════════════════════════
    #  元信息更新
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def update_paper(
        *,
        org_id: int,
        paper_id: int,
        operator_id: int | None = None,
        title: str | None = None,
        purpose: str | None = None,
        difficulty_expect: float | None = None,
        layout_config: dict | None = None,
        compose_config: dict | None = None,
    ) -> Paper:
        """改试卷元信息（**不改卷面题**）。

        ★ 改 `purpose` 在定稿后会**留审计**：
          用途决定「哪些任务能用它」（如 `EXAM` 能发布考试、
          `HOMEWORK` 能发作业）。定稿后把 `EXAM` 改成 `HOMEWORK`
          会让已发布的任务与试卷用途不一致，
          而老师看不出哪里不对——所以这条改动可追溯。

        ★ 卷面题的增删**不走这里**：要用 `add_questions` /
          `remove_item`，它们各自有状态与可用性校验。
          合并成一个「大更新」接口会让那些校验被绕过。
        """
        p = PaperService._must_get(org_id, paper_id)
        before: dict[str, Any] = {}
        changed: list[str] = []

        if title is not None:
            t = title.strip()
            if not t:
                raise ValidationFailed(detail="试卷标题不能为空")
            before["title"] = p.title
            p.title = t
            changed.append("title")

        if purpose is not None and purpose != p.purpose:
            before["purpose"] = p.purpose
            p.purpose = purpose
            changed.append("purpose")

        if difficulty_expect is not None:
            before["difficulty_expect"] = str(p.difficulty_expect)
            p.difficulty_expect = Decimal(str(difficulty_expect))
            changed.append("difficulty_expect")

        if layout_config is not None:
            before["layout_config"] = p.layout_config
            p.layout_config = layout_config
            changed.append("layout_config")

        # ★★ `compose_config` 必须能改，且**只有 DRAFT 能改**。
        #
        #   原来这里没有这一项，而 `PaperUpdateSerializer` 也没有这个字段
        #   ——于是 `PATCH {"compose_config": ...}` 返回 **200 且静默忽略**。
        #
        #   ★ 这个缺陷的表现最坏：老师改了「10 道选择题」的配置、点组卷、
        #     拿到的是**旧配置**组出的卷子，而界面显示「已保存」。
        #     没有任何错误、没有任何提示，只有题量不对。
        #
        #   ★ 为什么定稿后不能改：`compose_config` 是「这份卷子怎么来的」
        #     的记录（02 文档称之为「抽题规则快照」）。定稿后改它，
        #     审计就对不上了——快照与实际卷面不再一致。
        if compose_config is not None:
            if p.status != "DRAFT":
                raise ValidationFailed(
                    detail=f"试卷已定稿（{p.status}），不能改抽题规则。"
                           f"配置是「这份卷子怎么来的」的记录，"
                           f"定稿后改会让审计与实际卷面对不上"
                )
            before["compose_config"] = p.compose_config
            p.compose_config = compose_config
            changed.append("compose_config")

        if changed:
            changed.append("updated_at")
            p.save(update_fields=list(dict.fromkeys(changed)))
            audit_log.record(
                A_PAPER_UPDATE, p, operator_id,
                before=before, after={"changed": changed},
            )
        return p


class EquivalenceService:
    """AB 卷等值校验。

    ★ 等值的含义：两份卷子的**预期得分率、难度分布、知识点重合度**
      接近到可以认为是「同一难度的两套题」。这是 AB 卷可比性的前提。

    ★ 三个指标各管一件事：
      - `expect_rate_a/b`：预期得分率。用「卷面加权难度 → 预期得分率」
        估算，是**学生视角**的难度（比平均难度更有意义）
      - `diff`：两份卷的预期得分率之差（核心判据）
      - `knowledge_jaccard`：知识点集合的 Jaccard 相似度。
        AB 卷**知识点应高度重合**（考同一批知识点，只是换题），
        重合度过低说明两份卷在考不同的东西，不具可比性

    ★ 等值结论只作**建议**，是否采用由教研决定——所以记录在案但不阻断流程。
    """

    #: 预期得分率允许的最大差
    RATE_TOLERANCE = 0.08
    #: 知识点 Jaccard 相似度的最低要求
    MIN_JACCARD = 0.60

    @staticmethod
    def _expected_rate(org_id: int, paper_id: int) -> float:
        """估算预期得分率。

        映射规则：难度 1→0.90、3→0.70、5→0.45（线性插值）。
        ★ 这只是**估算**，用于 AB 卷横向比较，不用于对外发布的预测值；
          真实的预期得分率要用历史作答数据校准（二期）。
        """
        from django.db.models import Avg

        avg = (
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .aggregate(v=Avg("question__difficulty_effective"))["v"]
        )
        d = float(avg or 3.0)
        # 1→0.90, 3→0.70, 5→0.45；用两段线性 + 端点夹紧
        if d <= 3:
            rate = 0.90 - (d - 1) * 0.10          # 1→0.90, 3→0.70
        else:
            rate = 0.70 - (d - 3) * 0.125         # 3→0.70, 5→0.45
        return max(0.05, min(0.95, rate))

    @staticmethod
    def _knowledge_set(org_id: int, paper_id: int) -> set[int]:
        return {
            n for n in PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id)
            .values_list("question__knowledge_links__knowledge_node_id",
                         flat=True)
            if n
        }

    @staticmethod
    @transaction.atomic
    def check_and_record(
        *,
        org_id: int,
        paper_a_id: int,
        paper_b_id: int,
        operator_id: int | None = None,
    ) -> PaperEquivalence:
        """比对两份卷并记录结果。"""
        a = PaperService._must_get(org_id, paper_a_id)
        b = PaperService._must_get(org_id, paper_b_id)

        if a.id == b.id:
            raise ValidationFailed(detail="不能与自己比对")
        if not a.paper_group_id or a.paper_group_id != b.paper_group_id:
            raise ValidationFailed(
                detail="两份试卷不属于同一题组，无法作为 AB 卷比对"
            )

        ra = EquivalenceService._expected_rate(org_id, a.id)
        rb = EquivalenceService._expected_rate(org_id, b.id)
        diff = abs(ra - rb)

        na, nb = EquivalenceService._knowledge_set(org_id, a.id), \
            EquivalenceService._knowledge_set(org_id, b.id)
        union = na | nb
        jaccard = (len(na & nb) / len(union)) if union else 0.0

        failures: list[str] = []
        if diff > EquivalenceService.RATE_TOLERANCE:
            failures.append(
                f"预期得分率差 {diff:.1%} 超过 "
                f"{EquivalenceService.RATE_TOLERANCE:.0%}"
            )
        if union and jaccard < EquivalenceService.MIN_JACCARD:
            failures.append(
                f"知识点重合度 {jaccard:.1%} 低于 "
                f"{EquivalenceService.MIN_JACCARD:.0%}"
            )

        detail: dict[str, Any] = {
            "expect_rate_a": round(ra, 4),
            "expect_rate_b": round(rb, 4),
            "knowledge_nodes_a": sorted(na),
            "knowledge_nodes_b": sorted(nb),
            "jaccard": round(jaccard, 4),
            "failures": failures,
            "tolerances": {
                "rate": EquivalenceService.RATE_TOLERANCE,
                "min_jaccard": EquivalenceService.MIN_JACCARD,
            },
        }

        return PaperEquivalence.objects.create(
            org_id=org_id,
            paper_group_id=a.paper_group_id,
            paper_a=a,
            paper_b=b,
            expect_rate_a=Decimal(str(round(ra, 4))),
            expect_rate_b=Decimal(str(round(rb, 4))),
            diff=Decimal(str(round(diff, 4))),
            knowledge_jaccard=Decimal(str(round(jaccard, 4))),
            passed=not failures,
            detail=detail,
        )
