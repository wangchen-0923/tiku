"""批改（客观题、填空、主观题录分） · 业务写操作。

★ 分层职责（见 01 文档）：事务边界在这里；禁止解析 request、禁止返回 Response。

★★ 与 `judge.py` / `normalize.py` 的分工：

    normalize.py —— **归一**（纯函数）
    judge.py     —— **判**（纯函数，给定作答与标准答案算出比例）
    services.py  —— **编排与落库**（取数、调判分、写 `score_result`、触发重算）

  这样判分逻辑可以穷举测试，而落库与事务不会混进算法。

★★ 本模块的两条硬规则：

  1. **不能自动判的题绝不静默判 0 分**。`judge.grade_objective()` 返回
     `None` 表示主观题——必须走人工录分，而不是当 0 分。
     静默判 0 会让「学生答了但没批」与「学生没答」混为一谈。

  2. **自动判分宁可疑，不可错**。置信度低于阈值时 `state=NEEDS_REVIEW`，
     不直接生效——由 `ScoreResult.mark_auto_graded()` 落地这条规则。
"""

from __future__ import annotations

import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Iterable

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.audit.services import audit_log
from apps.common.constants import GradingMethod
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.grading import error_tags
from apps.grading.judge import (
    M_EXACT,
    BlankConfig,
    GradingOutcome,
    MultiChoiceConfig,
    grade_objective,
)
from apps.grading.models import ScoreResult

logger = logging.getLogger(__name__)

#: 审计动作
A_SCORE_MODIFY = "score_result.modify"
A_SCORE_CONFIRM = "score_result.confirm"
A_SCORE_VOID = "score_result.void"
#: ★ P1：AI 建议分的产生与采纳。
#:
#:   两者必须分开记：「AI 提了建议」和「教师采纳了建议」是两件事，
#:   合并记的话 P2 的置信度校准（QWK / MAE）就无从算起——
#:   校准需要的是「建议值 vs 教师最终值」这一对。
A_SCORE_AI_SUGGEST = "score_result.ai_suggest"
A_SCORE_AI_ADOPT = "score_result.ai_adopt"
#: ★ 2026-11-21：主观题 **AI 自动落分**。
#:
#:   为什么不能并进 `A_SCORE_AI_ADOPT`：那是「教师采纳了建议」，
#:   有操作人；这里是「机器自己写的分」，操作人是空的。
#:   两者混记之后，P2 的校准只能拿到两列（建议值 / 最终值），
#:   而它需要三列：**建议值 → AI 落分值 → 教师最终值**。
A_SCORE_AI_AUTO = "score_result.ai_auto"

#: ★ 2026-11-21：**阅卷时就地更正标准答案**。
#:
#:   与 `score_result.modify` 分开记：那条是「改了某个学生的分」，
#:   这条改的是「判分的尺子」。已经定稿的卷子被改尺子属重大操作，
#:   合规上必须能单独筛出来（谁在什么时候把答案从 A 改成 B、为什么）。
A_ANSWER_CORRECT = "question.answer_correct"

#: 可自动判分的题型（线上）
AUTO_GRADABLE_TYPES: frozenset[str] = frozenset({
    "SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE", "FILL_BLANK",
})

#: 扫描来源可自动判的题型。
#: ★ 扫描卡只有涂点，没有填空文字答案；填空题必须人工录分。
SCAN_AUTO_GRADABLE_TYPES: frozenset[str] = frozenset({
    "SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE",
})


class GradingService:
    """批改编排与落库。"""

    # ══════════════════════════════════════════════════════════
    #  ★★ 成绩变化后的级联重算（唯一的编排入口）
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def after_score_change(
        *,
        org_id: int,
        student_id: int,
        paper_item_ids: Iterable[int],
        assignment_id: int | None = None,
        trigger: str | None = None,
    ) -> dict[str, Any]:
        """成绩写入/修改后触发学情级联重算。

        ★★ 为什么需要这个方法（原本是个**断掉的链路**）：

          10 文档 3.1 的流程图写得很清楚——

              score_result 写入/修改 → entry
                ├─ 批改确认 confirm → recompute_after_score_change
                └─ 教师改分         → recompute_after_score_change

          但**没有任何代码走过这条边**：`analytics/tasks.py` 是空壳
          （Celery 尚未接线），而服务层也没人调用
          `recompute_after_score_change`。

          后果不是「有个小功能没做」，而是**整条分析链路不出数**：
          `knowledge_mastery` 永远不物化 → 热力图 / 薄弱点 /
          个性化练习全部返回空。实测确认过：批改产生 8 条评分，
          而 `GET /analytics/heatmap/` 返回 `students/nodes/cells` 全空。

        ★★ 顺序很重要：**先重算总分，再重算掌握度**。

          · `StudentTotalScore`（成绩汇总物化表）是**分数分布图**
            （`analytics/selectors.score_distribution`）的唯一数据源。
            `recompute_after_score_change` 只算掌握度，**不碰总分**——
            所以只调它，分布图仍然是空的（实测踩到过：
            掌握度出了 5 条，而 `distribution` 仍 `count=0`）。
          · 掌握度依赖逐题得分，而总分是逐题得分的聚合，
            两者先后无所谓，但都必须在成绩写入**之后**。

        ★ 现在**同步跑**（不走队列）：一期还没有 worker，
          同步跑保证「批改完立刻能看到学情」。
          数据量与耗时都是单生单任务的量级（只算受影响的几个知识点）。
          ★ 将来 `p2_recompute` 队列接线后，这里应改成投递任务，
            并保留同步兜底（`settings.CELERY_TASK_ALWAYS_EAGER`）。

        ★★ **失败不能让批改失败**：重算是**派生数据**，
          重算挂了不该把已经判好的分回滚。所以这里吞掉异常并
          如实返回 `ok: False`，由调用方决定要不要提示。
        """
        from apps.analytics.services import (
            # ★ `T_ASSIGNMENT_GRADED` 给调用方（自动批改）用作 trigger；
            #   这里只做默认值引用，保证两处常量同源。
            T_ASSIGNMENT_GRADED,          # noqa: F401
            T_SCORE_CORRECTION,
            recalc_error_tag_stats,
            recalc_question_error_stats,
        )
        # ★★ `dispatch_*` 在 **tasks** 模块，不在 services。
        #   ★ 我第一版把它加进了上面那个 `from ...services import` 列表，
        #     于是整条批改链路 `ImportError`（5 套回归同时挂）——
        #     这正是「跑全量回归」的价值：单看新套件全绿，
        #     但**调用方**根本导不进来。
        from apps.analytics.tasks import (
            dispatch_recompute_after_score_change,
        )

        ids = [int(x) for x in paper_item_ids]
        out: dict[str, Any] = {"ok": True}

        # ── 1. 成绩汇总（分数分布图的数据源）──
        if assignment_id is not None:
            try:
                from apps.response.services import ResponseService

                ResponseService.recalc_total(
                    org_id=org_id, assignment_id=assignment_id,
                    student_id=student_id,
                )
                out["total_recalculated"] = True
            except Exception as exc:      # noqa: BLE001
                logger.warning(
                    "重算成绩汇总失败 org=%s assignment=%s student=%s: %s",
                    org_id, assignment_id, student_id, exc,
                )
                out["total_recalculated"] = False
                out["total_error"] = str(exc)[:200]

        # ── 2. 掌握度 / 诊断快照 / 练习失效 ──
        if not ids:
            out["skipped"] = "没有受影响的卷面题"
            return out
        try:
            # ★★ 走 `dispatch_*`（`P1-03`）：它按 `ZF_TASK_MODE` 决定
            #    **同步算**还是**投到 `p2_recompute`**。
            #    ★ 默认 `inline` = 与原来完全一样的行为（测试/开发不受影响）；
            #      生产设 `ZF_TASK_MODE=queued` 才真正异步。
            #    见 `apps/analytics/tasks.py` 里对两种模式取舍的说明。
            res = dispatch_recompute_after_score_change(
                org_id=org_id, student_id=student_id,
                paper_item_ids=ids,
                trigger=trigger or T_SCORE_CORRECTION,
            )
            out.update(res)
        except Exception as exc:          # noqa: BLE001
            logger.warning(
                "成绩变化后的重算失败（不影响批改结果）"
                " org=%s student=%s items=%s: %s",
                org_id, student_id, ids[:10], exc,
            )
            out["ok"] = False
            out["error"] = str(exc)[:300]

        # ── 3. 题目错误统计 + 错因分布（**整任务级**汇总）──
        #
        #   ★★ 这两个是**另一个断链的写入方**：
        #      `QuestionErrorStat` / `ErrorTagStat` 有模型、有读取方
        #      （「高频错题」「错因分布」两个端点），
        #      但**全项目没有任何地方往里写** → 两个端点永远返回空。
        #
        #   ★ 它们是「整任务」的汇总，不是「单生」的：每批改一个学生
        #     就要重算一次全班统计。这在一期是可接受的
        #     （45 人 × 每题一条聚合），但**将来必须移到
        #     `p2_recompute` 队列并用去抖合并**——否则一次全班批改
        #     会触发 45 次全表重算。
        if assignment_id is not None:
            try:
                out["question_error_stats"] = recalc_question_error_stats(
                    org_id=org_id, assignment_id=assignment_id)
                out["error_tag_stats"] = recalc_error_tag_stats(
                    org_id=org_id, assignment_id=assignment_id)
            except Exception as exc:      # noqa: BLE001
                logger.warning(
                    "错误统计重算失败 org=%s assignment=%s: %s",
                    org_id, assignment_id, exc,
                )
                out["error_stats_error"] = str(exc)[:200]

        # ── 4. 个性化练习效果回流（闭环第 5 步 → 下一轮输入）──
        #
        #   ★ 练习卷也是 Assignment，评分完成后要把成绩回流到
        #     `PracticeSet.effect_delta` / `COMPLETED`，否则闭环在
        #     「学生做完 → 掌握度变化 → 下轮目标随之更新」这一步断开。
        #   ★ 与前面几步同样：回流是**派生数据**，失败不回滚已判的分。
        if assignment_id is not None:
            try:
                from apps.practice.services import PracticeService

                eff = PracticeService.record_effect(
                    org_id=org_id, student_id=student_id,
                    assignment_id=assignment_id,
                )
                out["practice_effect"] = eff
            except Exception as exc:      # noqa: BLE001
                logger.warning(
                    "练习效果回流失败 org=%s assignment=%s: %s",
                    org_id, assignment_id, exc,
                )
                out["practice_effect_error"] = str(exc)[:200]

        return out

    # ══════════════════════════════════════════════════════════
    #  ★ 自动批改
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def auto_grade_item(
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        paper_item_id: int,
        multi_cfg: MultiChoiceConfig | None = None,
        blank_cfg: BlankConfig | None = None,
        subject: str | None = None,
    ) -> ScoreResult | None:
        """自动批改一道客观题。

        数据来源：
          · 作答 → `response` 中 `superseded_by IS NULL` 的**生效**记录
            （被覆盖的历史作答不参与判分）
          · 标准答案 → `paper_item.snapshot_json["answer"]` **优先**，
            回落题库 `question.answer`

        ★★ 为什么优先用快照：试卷定稿时已把答案固化。
          题库后来改了答案（纠正错误），**不应该**改变已考过的卷子的判分。
          用题库答案会让历史成绩悄悄变化——这是不可接受的。

        ★★ **识别存疑（多涂 / 浅涂）不在这里判，这是刻意的分工。**

          那个判断要读 `ScanCard.uncertain_items`，而它是「一张卡的某题」
          的事实，不是「一道题」的事实。由 `auto_grade_assignment`
          在进入本题循环**之前**统一前置，好处是：
            · 一个学生的所有卡只查一次，不必每题查一遍
            · 「存疑题根本不判分」这条能写成 `continue`，
              而不是「先判分再覆盖」（那样会多两次非法状态跳变）

          ★ 代价：**直接调用本方法的调用方拿不到存疑标记**。
            目前只有整班批改在用它，而它自己在前面挡住了存疑题；
            若将来有人新开一个「单题重批」入口，**必须**自己先调
            `omr_uncertain_by_item()` —— 否则多涂题会被判成 0 分
            自动通过，学生丢分且没人会去看（`verify_grading_analytics_api`
            的 G5/G6 就是因为按旧口径造数才红的，见该脚本顶部说明）。

        返回 `None` 表示该题不能自动判（主观题），调用方走人工录分。
        """
        from apps.paper.models import PaperItem
        from apps.response.models import Response

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=paper_item_id)
            .select_related("question")
            .first()
        )
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="卷面题不存在")

        qtype = item.question.type
        # ★ 整题（一道题 N 个小问，2026-11-07）：父题的题型是 ANALYSIS/
        #   CALCULATION 这类「不可自动判」的题型，但它的小问可能全是判断/选择。
        #   所以「有没有小问」必须在题型闸门**之前**判 —— 否则整题永远进不了
        #   自动判分，白放着能判的小问不用。
        subs = GradingService._item_subs(item)
        if not subs and qtype not in AUTO_GRADABLE_TYPES:
            return None

        resp = (
            Response.objects.for_org(org_id)
            .filter(
                assignment_id=assignment_id,
                student_id=student_id,
                paper_item_id=paper_item_id,
                superseded_by__isnull=True,
            )
            .first()
        )
        if resp is None:
            # ★ 无作答 → 不建评分记录，返回 None 让上层区分
            #   「没批」与「批了 0 分」。缺考由教师显式标记。
            return None

        answer = GradingService._std_answer(item)
        if subs:
            # ★ 整题：逐小问判、按小问累加（明细进 `score_points.subs`）。
            #   返回 None = 「这题交人工」，与「判了 0 分」是两件事，
            #   上层据此走人工录分，不能当成 0。
            graded = GradingService._auto_grade_multi(
                item=item,
                resp=resp,
                multi_cfg=multi_cfg,
                blank_cfg=blank_cfg,
                subject=subject or item.question.subject or None,
            )
            if graded is None:
                return None
            multi_outcome, points = graded
            return GradingService._write_score(
                org_id=org_id,
                assignment_id=assignment_id,
                student_id=student_id,
                paper_item_id=paper_item_id,
                response_id=resp.id,
                outcome=multi_outcome,
                max_score=item.score,
                extra_points=points,
            )
        if not answer:
            raise ValidationFailed(
                detail=f"卷面题 {paper_item_id} 缺少标准答案，无法自动判分"
            )

        student_raw = GradingService._student_answer(resp, qtype)
        outcome = grade_objective(
            question_type=qtype,
            student_raw=student_raw,
            answer=answer,
            multi_cfg=multi_cfg,
            blank_cfg=blank_cfg,
            subject=subject or item.question.subject or None,
        )
        if outcome is None:
            return None

        return GradingService._write_score(
            org_id=org_id,
            assignment_id=assignment_id,
            student_id=student_id,
            paper_item_id=paper_item_id,
            response_id=resp.id,
            outcome=outcome,
            max_score=item.score,
        )

    @staticmethod
    @transaction.atomic
    def auto_grade_assignment(
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        multi_cfg: MultiChoiceConfig | None = None,
        blank_cfg: BlankConfig | None = None,
        subject: str | None = None,
    ) -> dict[str, Any]:
        """批改某学生某任务的全部客观题。

        ★ **逐题独立**：某题数据异常不应让整卷批改失败。
          失败的题进 `failed` 清单，教师能看到具体哪几题要手处理。

        ★ 主观题**不计入 failed**——它们本来就要人工录分，
          算作失败会让 `failed` 清单失去意义。
        """
        from apps.assignment.models import Assignment
        from apps.paper.models import PaperItem

        a = Assignment.objects.for_org(org_id).filter(
            pk=assignment_id
        ).only("paper_id").first()
        if a is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="任务不存在")
        # ★ 两步查（任务 → 试卷 → 卷面题），不做反向 join。
        #   `Paper` 没有指向 `Assignment` 的 related_name，
        #   写 `paper_id__assignment_set__id` 会在构造 QuerySet 时就抛
        #   `FieldError`——那时兜底分支根本没机会执行。
        items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=a.paper_id)
            .select_related("question")
            .order_by("seq")
        )

        graded = skipped_subjective = no_response = 0
        skipped_locked = 0
        failed: list[dict[str, Any]] = []
        results: list[ScoreResult] = []

        # ★ 扫描来源：填空/主观一律人工；线上：填空可自动判。
        from apps.response.models import Response

        is_scan = Response.objects.for_org(org_id).filter(
            assignment_id=assignment_id, student_id=student_id,
            source="SCAN_UPLOAD",
        ).exists()
        auto_types = SCAN_AUTO_GRADABLE_TYPES if is_scan \
            else AUTO_GRADABLE_TYPES

        # ★ 扫描来源才有识别存疑：一次查好，循环里不再打库。
        #   线上作答没有「涂点识别」这回事，强行查只会白跑。
        uncertain = (
            GradingService.omr_uncertain_by_item(
                org_id=org_id, assignment_id=assignment_id,
                student_id=student_id)
            if is_scan else {}
        )
        uncertain_zero = 0

        # ★★ 人工已定稿的题**不参与重批**。
        #   重跑批改是常见操作（补扫、重识别），若把 TEACHER_CONFIRMED /
        #   TEACHER_MODIFIED 覆盖回机器分，老师的工作就白做了；
        #   而存疑置 0 的路径更危险——它会把老师改对的分直接改成 0。
        #   `auto_grade_item` 里的 `_write_score` 是无条件 update_or_create，
        #   所以在进入循环之前先挡掉。
        from apps.common.constants import SCORE_FINAL_STATES, ScoreState

        locked_items = set(
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id,
                    state__in=list(SCORE_FINAL_STATES - {ScoreState.AUTO_GRADED}))
            .values_list("paper_item_id", flat=True)
        )

        for it in items:
            if it.question.type not in auto_types:
                skipped_subjective += 1
                continue
            if it.id in locked_items:
                skipped_locked += 1
                continue
            try:
                # ★★ 存疑题**根本不判分**，直接置 0 分 + 待确认。
                #
                #   早先的写法是「先 auto_grade_item 再覆盖」，那样会先把
                #   上一轮的 NEEDS_REVIEW 记录改成 AUTO_GRADED（非法流转），
                #   再改回 NEEDS_REVIEW——一个来回两次状态跳变，审计里全是噪声。
                #   多涂题需要保留作答记录，所以单独查一次 Response。
                reason = uncertain.get(it.id)
                if reason:
                    resp_id = (
                        Response.objects.for_org(org_id)
                        .filter(assignment_id=assignment_id,
                                student_id=student_id,
                                paper_item_id=it.id,
                                superseded_by__isnull=True)
                        .values_list("id", flat=True)
                        .first()
                    )
                    z = GradingService.write_uncertain_zero(
                        org_id=org_id, assignment_id=assignment_id,
                        student_id=student_id, paper_item_id=it.id,
                        max_score=it.score, reason=reason,
                        response_id=resp_id,
                    )
                    if z is not None:
                        results.append(z)
                        uncertain_zero += 1
                        continue

                r = GradingService.auto_grade_item(
                    org_id=org_id, assignment_id=assignment_id,
                    student_id=student_id, paper_item_id=it.id,
                    multi_cfg=multi_cfg, blank_cfg=blank_cfg, subject=subject,
                )
                if r is None:
                    no_response += 1
                else:
                    results.append(r)
                    graded += 1
            except Exception as exc:      # noqa: BLE001
                failed.append({
                    "paper_item_id": it.id,
                    "seq": it.seq,
                    "error": str(exc),
                })

        needs_review = sum(1 for r in results if r.state == "NEEDS_REVIEW")

        # ★★ 成绩写入后**必须**触发学情重算，否则整条分析链路不出数。
        #   （原先没人调用 → `knowledge_mastery` 永不物化 →
        #     热力图/薄弱点/个性化练习全空。见 `after_score_change` 注释。）
        recompute = GradingService.after_score_change(
            org_id=org_id, student_id=student_id,
            assignment_id=assignment_id,
            paper_item_ids=[r.paper_item_id for r in results],
            trigger="ASSIGNMENT_GRADED",
        )

        return {
            "graded": graded,
            "skipped_subjective": skipped_subjective,
            #: 人工已定稿、本次重批跳过的题数（保护老师结论）
            "skipped_locked": skipped_locked,
            "no_response": no_response,
            #: 识别存疑、已按 0 分暂记并进待确认的题数
            "uncertain_zero": uncertain_zero,
            "needs_review": needs_review,
            "failed": failed,
            "recompute": recompute,
        }

    # ══════════════════════════════════════════════════════════
    #  ★ 人工录分
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def enter_manual_score(
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        paper_item_id: int,
        score: Decimal | float | str | None = None,
        operator_id: int | None = None,
        operator=None,
        reason: str = "",
        sub_scores: dict[int, Decimal | float | str] | None = None,
        ai_adopted: bool = False,
        source: str = "manual",
        ai_auto: dict[str, Any] | None = None,
    ) -> ScoreResult:
        """录入一道题的分数（主要给主观题用；也承载 **AI 自动落分**）。

        `source`：
          · `"manual"`（默认）：教师录入 → `MANUAL_ENTERED` / `TEACHER_MODIFIED`，
            `method=MANUAL`，记 `graded_by`；
          · `"ai"`：AI 自动批改落分 → `AUTO_GRADED`，`method=AI_SUBJECTIVE`，
            **`graded_by` 为空**（`models.py` 该字段本已注明「自动评分时为空」），
            审计记 `A_SCORE_AI_AUTO` 而不是 `A_SCORE_MODIFY`。
            ★ 复用同一条写入路径是刻意的：配分校验、小问校验、幂等覆盖、
            建议保留（`ai_suggest`）只有一套实现；另写一条 AI 专用 SQL
            必然在某次校验加严后分叉，而分叉不报错。

        契约：
          - 分数不得超过该题配分（`GRADING.SCORE_EXCEED_MAX`）
          - 分数不得为负
          - **幂等**：同一 (任务, 学生, 卷面题) 覆盖写，旧值记入审计
          - 人工录入后状态为 `MANUAL_ENTERED`；AI 落分为 `AUTO_GRADED`

        ★ 整题（有小问）可以两种录法（2026-11-07）：
          · 只给总分（`score`）—— 与独立题完全一样，明细留空；
          · 逐小问给（`sub_scores`）—— 总分 = 各问之和，明细落
            `score_points.subs`，学情才能按小问聚合。
          两种混传（既给 `score` 又给 `sub_scores` 且两者不等）**报错**：
          否则「界面显示 8 分、库里 7 分」这种分叉不会有任何提示。

        ★ 改已有分数时**必须记审计**（`before`/`after`）——
          成绩修改是合规关注点，要能追溯「谁在什么时候把 3 分改成了 5 分」。
        """
        from apps.paper.models import PaperItem

        item = PaperItem.objects.for_org(org_id).filter(
            pk=paper_item_id
        ).first()
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="卷面题不存在")
        if item.paper_id != GradingService._paper_of(org_id, assignment_id):
            raise ValidationFailed(detail="卷面题不属于该任务的试卷")

        max_score = Decimal(str(item.score))
        sub_detail: list[dict[str, Any]] = []
        sub_missing: list[int] = []
        if sub_scores is not None:
            subs = GradingService._item_subs(item)
            if not subs:
                raise ValidationFailed(
                    detail="这道题没有小问，不能按小问录分（直接给整题分）")
            limits = {
                int(s.get("no") or 0): Decimal(str(s.get("score") or 0))
                for s in subs
            }
            total = Decimal("0")
            for raw_no, v in sub_scores.items():
                no = int(raw_no)
                if no not in limits:
                    raise ValidationFailed(
                        detail=f"第 {no} 问不存在（这道整题只有 "
                               f"{sorted(limits)} 问）")
                part = Decimal(str(v)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
                if part < 0:
                    raise ValidationFailed(detail=f"第 {no} 问分数不能为负")
                if part > limits[no]:
                    raise ZfError(
                        ErrorCode.GRADING_SCORE_EXCEED_MAX,
                        detail=f"第 {no} 问录入 {part} 分超过该问配分 "
                               f"{limits[no]} 分",
                        extra={"sub_no": no, "max_score": str(limits[no]),
                               "got": str(part)},
                    )
                total += part
                sub_detail.append({
                    "no": no, "score": str(part), "max": str(limits[no]),
                })
            sub_detail.sort(key=lambda d: d["no"])
            # ★ 没提交的小问按 0 分计，但**点名记下来** ——
            #   静默按 0 计会让「老师漏填第 (3) 问」变成学生丢分，
            #   而界面上一分不差（因为总分就是这么算出来的）。
            sub_missing = [
                no for no in sorted(limits)
                if no not in {int(k) for k in sub_scores}
            ]
            got = total
            if score is not None and str(score).strip() != "":
                given_total = Decimal(str(score))
                if given_total != got:
                    raise ValidationFailed(
                        detail=f"整题分 {given_total} 与各小问之和 {got} 不一致；"
                               f"按小问录分时不要另外给整题分")
        else:
            if score is None or str(score).strip() == "":
                raise ValidationFailed(detail="请给出分数（整题也可按小问逐问给）")
            got = Decimal(str(score))
        if got < 0:
            raise ValidationFailed(detail=f"分数不能为负，收到 {got}")
        if got > max_score:
            raise ZfError(
                ErrorCode.GRADING_SCORE_EXCEED_MAX,
                detail=f"录入 {got} 分超过该题配分 {max_score} 分",
                extra={"max_score": str(max_score), "got": str(got)},
            )

        existing = ScoreResult.objects.for_org(org_id).filter(
            assignment_id=assignment_id, student_id=student_id,
            paper_item_id=paper_item_id,
        ).first()
        before = None
        if existing is not None:
            before = {
                "score": str(existing.score),
                "state": existing.state,
                "method": existing.method,
            }

        # ★ 21 文档 2.6：首次录分 `MANUAL_ENTERED`，**修改已存在评分**
        #   转 `TEACHER_MODIFIED`。两者统计口径不同：前者是「刚批完」，
        #   后者是「改过分」——教研看差错率时只认后者。
        from apps.common.state import assert_transition

        # ★★ `PENDING` 的记录算「首次录分」，不是「改分」。
        #
        #   行存在 ≠ 已经给过分：自动判分建行时状态就是 `PENDING`，
        #   主观题的评分建议（P1）也会先建一条 `PENDING` 行。
        #   若只看「行是否存在」，教师第一次给这类题打分就会走
        #   `TEACHER_MODIFIED` —— 而状态机里 `PENDING` 根本没有这条出边，
        #   直接 409。更糟的是：即便放行，也会把「第一次给分」统计成
        #   「改过分」，污染差错率。
        target_state = (
            "AUTO_GRADED"
            if source == "ai"
            else (
                "MANUAL_ENTERED"
                if existing is None or str(existing.state) == "PENDING"
                else "TEACHER_MODIFIED"
            )
        )
        if existing is not None:
            # ★ 已作废（VOID）的评分不能靠再次录分“复活”：
            #   作废是终态，要恢复必须先撤销作废动作（留痕）。
            assert_transition(existing, target_state)

        defaults: dict[str, Any] = {
            "org_id": org_id,
            "score": got,
            "max_score": max_score,
            "is_correct": got >= max_score,
            "method": (
                GradingMethod.AI_SUBJECTIVE if source == "ai"
                else GradingMethod.MANUAL
            ),
            "state": target_state,
            # ★ AI 落分没有「谁批的」：写 `operator_id` 会让差错率、
            #   「教师批改量」这类报表把机器算成一个人。
            "graded_by_id": None if source == "ai" else operator_id,
            "graded_at": timezone.now(),
            "deduction_reasons": (
                [{"reason": reason}] if reason else []
            ),
        }
        # ★ 一律写成**字典**（没有小问时是 `{}`）：`score_points` 的模型默认值
        #   是 `list`，若这次不写，新行落库会变成 `[]` —— 之后任何
        #   `.get("subs")` 都会 AttributeError，而且只在「只给总分的那次」出现。
        defaults["score_points"] = (
            {"subs": sub_detail, "subs_missing": sub_missing}
            if sub_detail else {}
        )

        # ★★ P1：**保留 AI 建议**，不要随覆盖丢掉。
        #
        #   这条 `score_points` 是整体覆盖写。若不做这一步，教师一点「保存」，
        #   刚生成的建议就被抹掉了 —— 而「建议值 vs 教师最终值」这一对
        #   正是 P2 置信度校准（QWK / MAE）唯一的数据来源。丢掉它等于
        #   每次采纳都自毁证据，而且**不会有任何报错**。
        prev_pts = existing.score_points if existing is not None else None
        prev_sug = (
            prev_pts.get("ai_suggest")
            if isinstance(prev_pts, dict) else None
        )
        if isinstance(prev_sug, dict) and prev_sug:
            defaults["score_points"]["ai_suggest"] = prev_sug
        # ★★ AI 自动落分的**证据面**：模型、双评两次分差、阈值、调用日志、
        #   规则码、逐点理由。没有它，事后无法回答「这个分是凭什么给的」。
        if source == "ai" and isinstance(ai_auto, dict) and ai_auto:
            defaults["score_points"]["ai_auto"] = ai_auto
        if ai_adopted:
            defaults["score_points"]["ai_adopted"] = {
                "at": timezone.now().isoformat(),
                "operator_id": operator_id,
                "suggest_total": (prev_sug or {}).get("total"),
                "suggest_confidence": (prev_sug or {}).get("confidence"),
                "call_log_id": (prev_sug or {}).get("call_log_id"),
                "final": str(got),
                "final_subs": [dict(d) for d in sub_detail],
            }

        obj, created = ScoreResult.objects.update_or_create(
            assignment_id=assignment_id,
            student_id=student_id,
            paper_item_id=paper_item_id,
            defaults=defaults,
        )

        if not created and source != "ai":
            # ★ 严格模式：改成績的审计缺失是合规问题，不能静默
            #   （AI 落分走下面的 `A_SCORE_AI_AUTO`，不重复记一条「改分」）
            audit_log.record_strict(
                A_SCORE_MODIFY, obj, operator_id,
                before=before,
                after={"score": str(got), "state": obj.state},
                reason=reason,
            )

        # ★ 2026-11-21：AI 自动落分单独留痕。
        #   `operator_id` 传 None（机器动作）；改分数时同样要留 before，
        #   因为「AI 把 3 分改成 8 分」也是成绩变更，必须可追溯。
        if source == "ai":
            audit_log.record_strict(
                A_SCORE_AI_AUTO, obj, None,
                before=before,
                after={
                    "score": str(got),
                    "state": obj.state,
                    "method": obj.method,
                    "subs": [dict(d) for d in sub_detail],
                    "rule": (ai_auto or {}).get("rule"),
                    "confidence": (ai_auto or {}).get("confidence"),
                    "call_log_id": (ai_auto or {}).get("call_log_id"),
                },
                reason=reason or "AI 自动批改落分（异常项已转人工）",
            )

        # ★ P1：采纳 AI 建议单独留痕（与「改分」分开记）。
        #   合并记的话，P2 没法把「教师主动改」与「教师接受 AI 建议」分开，
        #   而后者才是校准曲线要用的样本。
        if ai_adopted:
            audit_log.record(
                A_SCORE_AI_ADOPT, obj, operator_id,
                before={
                    "ai_suggest_total": (prev_sug or {}).get("total"),
                    "ai_suggest_confidence": (prev_sug or {}).get("confidence"),
                    "ai_call_log_id": (prev_sug or {}).get("call_log_id"),
                },
                after={
                    "score": str(got),
                    "subs": [dict(d) for d in sub_detail],
                },
                reason=reason or "教师采纳 AI 评分建议",
            )
        return obj

    @staticmethod
    @transaction.atomic
    def batch_enter_manual_score(
        *, org_id: int, assignment_id: int,
        rows: list[dict], operator_id: int | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """整列粘贴批量录分（A39）：逐行复用单题录分，单行失败不影响其余。

        ★ 每行 =(student_id, paper_item_id, score|sub_scores)。
          所有行在**同一个事务**内：任一行抛非预期异常时整批回滚，
          避免「贴了 45 个分，只进去 40 个」这种静默部分成功。
          业务级校验失败（超配分等）逐行记录到 `errors`，不回滚已成功行。
        """
        from decimal import Decimal

        saved: list[dict] = []
        errors: list[dict] = []
        for i, row in enumerate(rows):
            try:
                sub_scores = row.get("sub_scores")
                if sub_scores:
                    sub_scores = {int(k): Decimal(str(v))
                                  for k, v in sub_scores.items()}
                obj = GradingService.enter_manual_score(
                    org_id=org_id, assignment_id=assignment_id,
                    student_id=int(row["student_id"]),
                    paper_item_id=int(row["paper_item_id"]),
                    score=(Decimal(str(row["score"]))
                           if row.get("score") is not None else None),
                    operator_id=operator_id,
                    reason=str(row.get("reason") or reason),
                    sub_scores=sub_scores,
                )
                saved.append({
                    "student_id": obj.student_id,
                    "paper_item_id": obj.paper_item_id,
                    "score": str(obj.score),
                    "state": obj.state,
                })
            except (ValidationFailed, ZfError) as exc:
                errors.append({"row": i + 1, "error": str(exc)[:200]})
        return {"saved": saved, "count": len(saved), "failed": len(errors),
                "errors": errors}

    @staticmethod
    @transaction.atomic
    def confirm_score(
        *,
        org_id: int,
        score_result_id: int,
        operator_id: int | None = None,
        operator=None,
        modified: bool = False,
        reason: str = "",
    ) -> ScoreResult:
        """教师确认一条评分（或修改后确认）。

        ★ 已确认的分数再改，状态转为 `TEACHER_MODIFIED` 而不是
          `TEACHER_CONFIRMED`——两者在统计口径上不同。
        """
        obj = ScoreResult.objects.for_org(org_id).filter(
            pk=score_result_id
        ).first()
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")

        before = {"state": obj.state, "score": str(obj.score)}
        obj.confirm(operator, modified=modified)
        audit_log.record_strict(
            A_SCORE_CONFIRM, obj, operator_id,
            before=before,
            after={"state": obj.state, "score": str(obj.score)},
            reason=reason,
        )

        # ★★ 只有**分数真的变了**才重算。
        #
        #   `confirm_score(modified=...)` 的语义是「教师改分后确认」，
        #   此时分数变了 → 掌握度必须跟着变。
        #   单纯确认（`modified=False`）不改变任何分数 → 重算纯属浪费。
        #
        #   ★ 这不算微优化：一次重算要跑 受影知识点收集 + 掌握度增量
        #     + 诊断快照 + 练习 stale 标记，而「批量确认 45 人 × 10 题」
        #     这种操作会把不该算的也算 450 次。
        if modified:
            GradingService.after_score_change(
                org_id=org_id, student_id=obj.student_id,
                assignment_id=obj.assignment_id,
                paper_item_ids=[obj.paper_item_id],
                trigger="SCORE_CORRECTION",
            )
        return obj

    @staticmethod
    @transaction.atomic
    def confirm_class(
        *,
        org_id: int,
        assignment_id: int,
        operator_id: int | None = None,
        operator=None,
        reason: str = "",
    ) -> dict[str, int]:
        """批量确认某任务下所有待确认的评分。

        ★ 只处理 `AUTO_GRADED` 状态——`NEEDS_REVIEW` 的必须逐条看，
          批量确认会把「机器不确定的」当成「已确认的」，
          等于把仲裁环节跳过。
        """
        from django.db.models import Count

        qs = ScoreResult.objects.for_org(org_id).filter(
            assignment_id=assignment_id, state="AUTO_GRADED"
        )
        rows = list(qs)
        for obj in rows:
            obj.confirm(operator, modified=False)

        if rows:
            # 批量操作用一条汇总审计（逐条记会淹没审计表）
            audit_log.record_strict(
                A_SCORE_CONFIRM,
                ("assignment.Assignment", assignment_id), operator_id,
                org_id=org_id,
                after={"confirmed_count": len(rows)},
                reason=reason or "批量确认",
            )
        remaining = ScoreResult.objects.for_org(org_id).filter(
            assignment_id=assignment_id, state="NEEDS_REVIEW"
        ).count()
        return {"confirmed": len(rows), "needs_review_remaining": remaining}

    # ══════════════════════════════════════════════════════════
    #  内部
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def _paper_of(org_id: int, assignment_id: int) -> int:
        from apps.assignment.models import Assignment

        a = Assignment.objects.for_org(org_id).filter(
            pk=assignment_id
        ).only("paper_id").first()
        if a is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="任务不存在")
        return a.paper_id

    @staticmethod
    def _std_answer(item) -> dict:
        """取标准答案：**快照优先**，回落题库。

        ★★ 快照优先是刻意的：试卷定稿时已固化答案，
          题库后来纠正答案**不应**改变已考过的卷子。
        """
        snap = item.snapshot_json or {}
        ans = snap.get("answer")
        if ans:
            return ans
        return item.question.answer or {}

    # ══════════════════════════════════════════════════════════
    #  ★★ 阅卷时就地更正标准答案（2026-11-21）
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def correct_answer(
        *,
        org_id: int,
        assignment_id: int,
        paper_item_id: int,
        answer: dict,
        reason: str = "",
        sync_to_question: bool = False,
        operator_id: int | None = None,
    ) -> dict[str, Any]:
        """更正**这一份卷**某道题的标准答案（阅卷现场用）。

        ★★★ 为什么需要它，又为什么不能直接改题库：

          定稿瞬间答案已固化进 `PaperItem.snapshot_json`，判分也**
          快照优先**。于是老师在批改时发现「参考答案漏了同义写法」，
          改题库对这份卷**完全无效** —— 只能复制新卷重新定稿，
          等于这一班白批。

          所以这条链路改的是**卷面快照**（只影响这一份卷），
          题库要不要跟着改由 `sync_to_question` 显式决定。

        ★★★ 刻意**不**改已落库的成绩：

          `ScoreResult` 一条都不动。改答案只影响「此后批改」，
          历史分数要变必须由老师自己重批或改分（有审计可查）。
          否则一次改答案会让全班已公布的成绩静默变化 ——
          这是本项目最不能接受的一类事故。

        返回 `{paper_item_id, answer, answer_text, synced_to_question,
        affected_scores, corrected_at}`；`affected_scores` 是已落过结论的
        份数，供界面提示「已有 N 份按旧答案判过，可按需重批」。
        """
        from apps.assignment.models import Assignment
        from apps.paper.models import PaperItem
        from apps.questionbank.answer_text import answer_text_of
        from apps.questionbank.services import QuestionService

        if not isinstance(answer, dict) or not answer:
            raise ValidationFailed(detail="答案不能为空")

        a = (
            Assignment.objects.for_org(org_id)
            .filter(pk=assignment_id)
            .only("id", "paper_id")
            .first()
        )
        if a is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="任务不存在")

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=paper_item_id, paper_id=a.paper_id)
            .select_related("question")
            .first()
        )
        # ★ 必须校验「这道题属于这次作业的试卷」：
        #   只按 org 取会让一个合法的 paper_item_id 被用到别的作业上，
        #   改的是另一份卷的答案，且两边都不报错。
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail="该题不在这份作业的试卷里")

        snap = dict(item.snapshot_json or {})
        qtype = str(snap.get("type") or
                    (item.question.type if item.question else "") or "")
        if not qtype:
            raise ValidationFailed(detail="这道题没有题型，无法校验答案结构")

        labels = [str(o.get("label") or "") for o in (snap.get("options") or [])]
        # ★ 结构校验复用题库那一套：选择题的字母必须在选项范围内、
        #   判断题必须是布尔值、填空题每个空要有 accepted 数组。
        #   另写一套的后果是「阅卷页能存进去、题库编辑器打不开」。
        QuestionService._validate_answer(qtype, answer, labels)

        if qtype == "FILL_BLANK":
            for i, b in enumerate(answer.get("blanks") or [], 1):
                acc = b.get("accepted") if isinstance(b, dict) else None
                if not isinstance(acc, list) or not acc:
                    raise ValidationFailed(
                        detail=f"第 {i} 空至少要有一个可接受答案")
                if any(not str(x).strip() for x in acc):
                    raise ValidationFailed(detail=f"第 {i} 空含空白答案")

        text = answer_text_of(qtype, answer).strip()
        if not text:
            raise ValidationFailed(
                detail="按这个答案派生出的是空文本，请检查答案内容")

        before = {
            "answer": snap.get("answer"),
            "answer_text": snap.get("answer_text"),
        }
        now = timezone.now()
        snap["answer"] = answer
        # ★ 必须同时改 `answer_text`：阅卷页展示走
        #   `_reference_answer_text()`，它的第一优先级就是这个字段。
        #   只改 `answer` 的话，判分按新答案、界面还显示旧答案 ——
        #   老师会以为没保存成功，再点一次。
        snap["answer_text"] = text
        snap["answer_corrected_at"] = now.isoformat()
        snap["answer_corrected_by"] = operator_id
        item.snapshot_json = snap
        item.save(update_fields=["snapshot_json", "updated_at"])

        synced = False
        if sync_to_question and item.question_id:
            q = item.question
            q.answer = answer
            q.answer_text = text
            q.save(update_fields=["answer", "answer_text"])
            synced = True

        # ★ 已落过结论的份数（含 NEEDS_REVIEW / 教师改分）。
        #   界面据此提示「已有 N 份按旧答案判过」，不自动重批。
        from apps.common.constants import ScoreState

        affected = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, paper_item_id=paper_item_id)
            .exclude(state=ScoreState.VOID)
            .count()
        )

        # ★ 按合规要求留痕：已定稿的卷子改标准答案是重大操作，
        #   必须能回答「谁在什么时候把哪个答案改成了什么、为什么」。
        audit_log.record_strict(
            A_ANSWER_CORRECT, item, operator_id,
            before=before,
            after={
                "answer": answer,
                "answer_text": text,
                "sync_to_question": synced,
            },
            reason=reason or "阅卷时更正标准答案",
        )

        return {
            "paper_item_id": paper_item_id,
            "answer": answer,
            "answer_text": text,
            "synced_to_question": synced,
            "affected_scores": affected,
            "corrected_at": now.isoformat(),
        }

    @staticmethod
    def _student_answer(resp, qtype: str) -> Any:
        """取学生作答（按题型整形）。

        · 选择题：`answer_normalized`（已是标准字母，去掉了乱序干扰）
        · 判断题：`answer_normalized`
        · 填空题：`answer_json["blanks"]`（按空顺序的列表）
        """
        if qtype == "FILL_BLANK":
            aj = resp.answer_json or {}
            if isinstance(aj.get("blanks"), list):
                return aj["blanks"]
            if isinstance(aj.get("original_labels"), list):
                return aj["original_labels"]
            return resp.answer_normalized or resp.answer_raw
        return resp.answer_normalized or resp.answer_raw

    # ──────────────────────────────────────────────────────────
    #  整题（一道题 N 个小问）的取数与判分 · 2026-11-07
    # ──────────────────────────────────────────────────────────
    @staticmethod
    def _item_subs(item) -> list[dict]:
        """整题的小问：**快照优先**，回落题库；按 `no` 升序返回。

        ★ 快照优先与 `_std_answer()` 同一条理由：卷子定稿时小问已固化，
          题库后来改了某一问的答案，**不该**改变考过的卷子的判分。
        ★ 必须排序：卷面按数组顺序印刷，判分按 `no` 对位。两处顺序不一致时
          「学生看到的第 (2) 问」与「机器去对的第 (2) 问」不是同一问，
          错得一点痕迹都不留。
        """
        snap = item.snapshot_json or {}
        raw = snap.get("sub_questions")
        if not raw:
            raw = getattr(item.question, "sub_questions", None)
        rows = [s for s in (raw or []) if isinstance(s, dict)]
        return sorted(rows, key=lambda s: int(s.get("no") or 0))

    @staticmethod
    def _sub_student_answer(given: Any, qtype: str) -> Any:
        """学生「按小问」的作答 → `grade_objective()` 要的形态。

        落库形态是 `answer_json["subs"]["2"] = {"value": "A"}` /
        `{"blanks": ["…"]}` / `{"text": "…"}`；同时容忍裸值
        （`"A"` / `true` / `["甲","乙"]`），因为迁移与手工造的数据不一定带壳。

        ★ 填空要交**列表**：`grade_objective()` 收到裸字符串会按「；」切分，
          而学生端填空的多个空在 JSON 里本来就是列表 —— 让它猜分隔符，
          遇到答案里本身带分号的空就会多切出一空。
        ★ 选择/多选必须交**字母串**（`"AC"`），不能交列表：
          `grade_objective()` 对客观题是 `str(student_raw)` 之后再抽字母，
          传 `['A','C']` 会被字符串化成 `"['A', 'C']"` —— 抽不出字母，
          判定结果是「未作答 0 分」而且**不报错**（实测就是这么翻车的）。
        """
        raw: Any = given
        if isinstance(given, dict):
            raw = given.get("blanks") if qtype == "FILL_BLANK" else given.get("value")
            if raw is None:
                raw = given.get("value", given.get("text"))
        if qtype == "FILL_BLANK":
            if isinstance(raw, dict):
                raw = raw.get("blanks") or []
            if raw is None:
                return []
            if not isinstance(raw, (list, tuple)):
                raw = [raw]
            return [("" if x is None else str(x)) for x in raw]
        if qtype in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
            if isinstance(raw, (list, tuple, set)):
                return "".join(str(x) for x in raw)
            return raw
        return raw

    @classmethod
    def _auto_grade_multi(
        cls,
        *,
        item,
        resp,
        multi_cfg: MultiChoiceConfig | None = None,
        blank_cfg: BlankConfig | None = None,
        subject: str | None = None,
    ) -> tuple[GradingOutcome, dict[str, Any]] | None:
        """整题自动判分：逐小问判 → 累加 → 明细一并返回。

        返回 `(outcome, 明细)`；返回 `None` 表示**这道整题必须交人工**。

        ★★ 只有「每个小问都能自动判」才返回结果。部分小问判不了时**整题**
          交人工，不做「先给机器分、主观小问留 0」——那种半成品分数会被
          当成最终成绩，学生白丢分而且没人会再去核。
        ★★ 学生没有按小问作答（`answer_json.subs` 缺）也交人工。
          答题卡只有涂点，整题的作答本来就不在卡上；这里若按「全空」判
          0 分，会让整批整题被静默判零。
        """
        subs = cls._item_subs(item)
        if not subs:
            return None
        given = (resp.answer_json or {}).get("subs")
        if not isinstance(given, dict) or not given:
            return None

        got = Decimal("0")
        total = Decimal("0")
        needs_review = False
        worst = 1.0
        details: list[dict[str, Any]] = []
        for s in subs:
            no = int(s.get("no") or 0)
            sq = str(s.get("qtype") or "")
            max_s = Decimal(str(s.get("score") or 0))
            if sq not in AUTO_GRADABLE_TYPES or max_s <= 0:
                # 主观小问 / 配分为 0 的小问 → 整题交人工（见 docstring）
                return None
            out = grade_objective(
                question_type=sq,
                student_raw=cls._sub_student_answer(given.get(str(no)), sq),
                answer=s.get("answer") or {},
                multi_cfg=multi_cfg,
                blank_cfg=blank_cfg,
                subject=subject,
            )
            if out is None:
                return None
            part = out.score_of(max_s)
            got += part
            total += max_s
            needs_review = needs_review or out.needs_review
            worst = min(worst, out.confidence)
            details.append({
                "no": no,
                "qtype": sq,
                "score": str(part),
                "max": str(max_s),
                "ratio": str(out.ratio),
                "is_correct": None if out.needs_review else out.is_full,
                "detail": out.detail,
            })
        if total <= 0:
            return None

        outcome = GradingOutcome(
            # ★ 比例按「已判小问总配分」算，最终分再由 `score_of(item.score)`
            #   缩放到卷面配分 —— 卷面题分值与各小问之和不等时（老师手工
            #   改过总分），缩放是唯一说得通的解释，两个数都留在明细里。
            ratio=(got / total).quantize(Decimal("0.0001"),
                                         rounding=ROUND_HALF_UP),
            method=M_EXACT,
            confidence=worst,
            needs_review=needs_review,
            detail="；".join(
                f"第{d['no']}问 {d['score']}/{d['max']}" for d in details),
        )
        return outcome, {
            "subs": details,
            "sub_got": str(got),
            "sub_total": str(total),
        }

    @staticmethod
    def _write_score(
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        paper_item_id: int,
        response_id: int,
        outcome: GradingOutcome,
        max_score: Decimal,
        extra_points: dict[str, Any] | None = None,
    ) -> ScoreResult:
        """把判分结果写进 `score_result`。

        ★ 用 `mark_auto_graded()` 而不是直接置 `AUTO_GRADED`——
          它内含「置信度低于阈值转 NEEDS_REVIEW」这条规则，
          绕过它等于废掉了「宁可疑」这条设计。
        """
        score = outcome.score_of(max_score)

        obj, created = ScoreResult.objects.update_or_create(
            assignment_id=assignment_id,
            student_id=student_id,
            paper_item_id=paper_item_id,
            defaults={
                "org_id": org_id,
                "response_id": response_id,
                "score": score,
                "max_score": max_score,
                # ★ 三态：True 对 / False 错 / None 未判定（存疑时不给结论）
                "is_correct": (
                    None if outcome.needs_review
                    else (True if outcome.is_full else False)
                ),
                "method": outcome.method,
                # ★ 整题的小问明细（`subs`）落在 `score_points` 里：
                #   `Response.answer_json` 是**学生作答**的原文，把判分写进去
                #   会让「重判一次」需要同时改两处，而其中一处是作答证据。
                #   学情按小问聚合时读这里即可。
                "score_points": {
                    "ratio": str(outcome.ratio),
                    **(extra_points or {}),
                },
                "deduction_reasons": (
                    [{"detail": outcome.detail}] if outcome.detail else []
                ),
            },
        )
        obj.mark_auto_graded(outcome.method, outcome.confidence)
        return obj

    # ══════════════════════════════════════════════════════════
    #  ★★ 识别存疑题：置 0 分 + 明确可见（需求 1 的落点）
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def omr_uncertain_by_item(
        *, org_id: int, assignment_id: int, student_id: int
    ) -> dict[int, str]:
        """识别存疑的题 → `{paper_item_id: reason}`。

        只收**需要老师确认**的成因（β 浅涂 / 多涂），见
        `omr.validators.CARD_BLOCKING_REASONS`。α 噪声的答案已由
        `resolved_answers` 唯一确定，把它也标成待确认会让 25 题卡
        凭空多出十几条待办——那正是上一版「整卡否决」的老毛病换了个壳。

        ★ 旧卡的 `reason` 是统一的 `"UNCERTAIN"`（分类是本轮才加的），
          无法区分 99 个噪声与 19 个真浅涂。这里**故意不认**旧值：
          把 `"UNCERTAIN"` 当浅涂处理会让 99 道本来有明确答案的题变 0 分。
          要让旧卡用上新口径，必须重跑识别。
        """
        from apps.omr.models import ScanCard
        from apps.omr.validators import CARD_BLOCKING_REASONS
        from apps.response.services import ResponseService

        cards = (
            ScanCard.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id)
            .exclude(uncertain_items=[])
            .only("id", "page_no", "uncertain_items")
            .order_by("page_no", "id")
        )
        raw: list[tuple[int, str]] = []
        for card in cards:
            for it in card.uncertain_items or []:
                if not isinstance(it, dict):
                    continue          # 更早版本的纯 int 结构，无从判断
                reason = str(it.get("reason") or "")
                seq = int(it.get("seq") or 0)
                if seq and reason in CARD_BLOCKING_REASONS:
                    raw.append((seq, reason))
        if not raw:
            return {}

        ordering = None
        try:
            ordering = ResponseService.ordering_for(
                org_id=org_id, assignment_id=assignment_id,
                student_id=student_id)
        except Exception as exc:      # noqa: BLE001
            # 名单行缺失 → 连题号都映射不了。**不猜**，直接放弃本轮的
            # 存疑标记（不会误伤成绩，只是少了几条待确认）。
            logger.warning(
                "取不到卷面顺序 assignment=%s student=%s: %s",
                assignment_id, student_id, exc)
            return {}
        out: dict[int, str] = {}
        for seq, reason in raw:
            try:
                pid = ordering.paper_item_at(seq)
            except Exception as exc:      # noqa: BLE001
                # 题号映射不上（改卷/缺题）→ 跳过。**不能猜**：
                # 猜错就是把 0 分记到别的题上。
                logger.warning(
                    "存疑题号无法映射 assignment=%s seq=%s: %s",
                    assignment_id, seq, exc)
                continue
            out.setdefault(pid, reason)
        return out

    @staticmethod
    def write_uncertain_zero(
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        paper_item_id: int,
        max_score: Decimal,
        reason: str,
        response_id: int | None = None,
    ) -> ScoreResult | None:
        """把识别存疑题记成 **0 分 + NEEDS_REVIEW**。

        为什么必须写这条记录，而不是让它「没有成绩」：

        · 没有记录 → 成绩单上显示「未录」，与「学生真的没答」
          长得一模一样，老师根本不知道有题需要看（需求 1 的原始痛点）；
        · 有记录且 `score=0` → 总分里它按 0 计（符合「存疑题算 0 分」的决议），
          `state=NEEDS_REVIEW` 又让它单独出现在待确认队列里。

        `is_correct` 保持 `None`：**机器不知道对错**，不能说它错。

        `response_id`：多涂题的作答记录已落库（取最高者），要**保留**——
        老师需要看到「他实际涂了 A 和 D」，而不是一个空白的作答。
        浅涂/漏填没有作答记录，传 `None`。
        """
        from apps.common.constants import (
            SCORE_FINAL_STATES,
            GradingMethod,
            ScoreState,
        )
        from apps.common.state import transition
        from apps.omr.validators import REASON_LABELS

        #: ★ 只保护**人给的结论**。`AUTO_GRADED` 虽然也在
        #:   `SCORE_FINAL_STATES` 里，但它是机器结论——多涂题刚被判过一次，
        #:   正需要被这条 0 分覆盖。若一并保护，多涂题永远改不过来。
        human_final = SCORE_FINAL_STATES - {ScoreState.AUTO_GRADED}

        existing = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id,
                    paper_item_id=paper_item_id)
            .first()
        )
        if existing is not None and existing.state in human_final:
            return existing

        detail = REASON_LABELS.get(reason, "识别存疑")
        obj, _created = ScoreResult.objects.update_or_create(
            assignment_id=assignment_id,
            student_id=student_id,
            paper_item_id=paper_item_id,
            defaults={
                "org_id": org_id,
                "response_id": response_id,
                "score": Decimal("0"),
                "max_score": max_score,
                "is_correct": None,
                "method": GradingMethod.OMR_UNCERTAIN,
                "confidence": None,
                "graded_at": timezone.now(),
                # ★★ 必须标 `tag_kind=CAPTURE`：这里的 `tag` 是
                #   `omr.validators.REASON_*`（「同一题涂了多个选项」
                #   「涂点过浅」），属于**采集质量**问题，不是学习错因。
                #
                #   不标的话（本行原先只写 `tag`），它会被错因统计当成
                #   学习错因读走 —— 于是「错因分布」里出现
                #   「涂点过浅 37 次」，而真正该看的教学信息被挤掉。
                "deduction_reasons": [
                    error_tags.make_capture_tag(tag=reason, detail=detail)
                ],
            },
        )
        transition(obj, ScoreState.NEEDS_REVIEW,
                   reason="识别存疑待确认", save=False, audit=False)
        obj.save(update_fields=["state", "updated_at"])
        return obj

    # ══════════════════════════════════════════════════════════
    #  查询
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def needs_review_queue(
        *, org_id: int, assignment_id: int
    ) -> list[dict[str, Any]]:
        """待人工确认队列。★ 教师批改工作台的待办。

        按题号排序，让教师可以顺着卷面看下去，而不是跳来跳去。
        """
        rows = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, state="NEEDS_REVIEW")
            .select_related("paper_item", "student")
            .order_by("paper_item__seq", "student_id")
        )
        return [
            {
                "score_result_id": r.id,
                "paper_item_id": r.paper_item_id,
                "seq": r.paper_item.seq,
                "student_id": r.student_id,
                "score": str(r.score),
                "max_score": str(r.max_score),
                "method": r.method,
                "confidence": (
                    float(r.confidence) if r.confidence is not None else None
                ),
                "reasons": r.deduction_reasons,
            }
            for r in rows
        ]

    @staticmethod
    def grading_progress(*, org_id: int, assignment_id: int) -> dict[str, Any]:
        """批改进度。★ 教师看板用。"""
        from django.db.models import Count

        rows = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .values("state")
            .annotate(n=Count("id"))
        )
        by_state = {r["state"]: r["n"] for r in rows}
        total = sum(by_state.values())
        done = sum(
            by_state.get(s, 0)
            for s in ("AUTO_GRADED", "MANUAL_ENTERED",
                      "TEACHER_CONFIRMED", "TEACHER_MODIFIED")
        )
        return {
            "total": total,
            "by_state": by_state,
            "done": done,
            "needs_review": by_state.get("NEEDS_REVIEW", 0),
            "progress": round(done / total, 4) if total else 0.0,
        }


    # ══════════════════════════════════════════════════════════
    #  ★ 主观题阅卷（21 文档任务一 · 2.4）
    # ══════════════════════════════════════════════════════════
    @staticmethod
    @transaction.atomic
    def review_score(
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        paper_item_id: int,
        score: Decimal | float | str | None = None,
        operator_id: int | None = None,
        reason: str = "",
        sub_scores: dict[int, Decimal | float | str] | None = None,
        ai_adopted: bool = False,
    ) -> dict[str, Any]:
        """阅卷页「保存并下一位」。

        ★★ 复用 `enter_manual_score`，**不另写判定**：
          分数范围、审计、幂等（重复给分视为修改）、学情级联重算
          都在那里。阅卷页只是换了一种**进入方式**（按题而非按人），
          判分规则一个字都不该变——否则同一道题在「工作台录分」
          与「主观题阅卷」两个入口会出现不同结果。

        ★ 整题的小问分（`sub_scores`）同样只**透传**：累加、越界、
          「漏填的小问记 0 但点名」这些口径都在 `enter_manual_score`，
          这里再算一遍就会出现两套分。

        返回：
          `{score_id, state, score, updated_at, item_progress, next_student}`
        """
        from apps.grading.selectors import (
            review_item_progress,
            reviewable_students,
        )

        obj = GradingService.enter_manual_score(
            org_id=org_id, assignment_id=assignment_id,
            student_id=student_id, paper_item_id=paper_item_id,
            score=score, operator_id=operator_id, reason=reason,
            sub_scores=sub_scores, ai_adopted=ai_adopted,
        )

        # ★ 成绩写入后必须重算（与 `enter_manual_score` 同一个调用方责任）。
        #   这里显式再调一次的原因：录分本身已经触发过一次，
        #   但阅卷页需要 `item_progress` 反映**最新**状态，
        #   而进度读的是 `score_result`，与重算无关——所以不必再算一遍。
        items, _overall = review_item_progress(org_id, assignment_id)
        current = next(
            (i for i in items if i["paper_item_id"] == paper_item_id), None)
        # ★ 四个数一起给（2026-11-21）：前端以前拿不到 `needs_review`，
        #   只能用 `total - graded` 自己相减当「未批」，把待复核的份
        #   算成了未批，左栏标签一直对不上。现在直接透传后端口径。
        progress = {
            "graded": current["graded"] if current else 0,
            "needs_review": current["needs_review"] if current else 0,
            "pending": current["pending"] if current else 0,
            "total": current["total_students"] if current else 0,
        }

        return {
            "score_id": obj.id,
            "state": obj.state,
            "score": str(obj.score),
            "updated_at": obj.updated_at,
            "item_progress": progress,
            "next_student": GradingService._next_review_student(
                org_id=org_id, assignment_id=assignment_id,
                paper_item_id=paper_item_id, after_student_id=student_id,
            ),
        }

    @staticmethod
    def _next_review_student(
        *, org_id: int, assignment_id: int, paper_item_id: int,
        after_student_id: int,
    ) -> dict[str, Any] | None:
        """下一份要老师看的（同题）。返回 `{student_id, student_no,
        student_name, kind}`，`kind` 是 `review` 或 `pending`。

        ★★ 顺序是「**待复核优先**，其次未批」——这是 2026-11-21 改的：

          旧实现把「有没有评分行」当成「批没批」（`state != "VOID"`）。
          而 `NEEDS_REVIEW` 和 `PENDING` **都有行**，于是双双被判成
          「已批」而跳过；本题人人有行时直接返回 `None`，
          前端就按「本题批完」跳到了下一题 —— 老师复核完一份，
          界面把他带到了另一道题上。

          现在的判据只看**是否已有定论**：

            NEEDS_REVIEW      → 待复核（第一优先，老师唯一要动脑的）
            无行 / PENDING    → 未批（第二优先）
            VOID              → 未批（作废等于没批，要重批）
            AUTO_GRADED       → 跳过（机器已定，不占老师的 Enter）
            MANUAL_* / TEACHER_* → 跳过（人已定稿）

        ★ 顺序按**名单位置**（`reviewable_students` 的 `student_no` 排序）
          而不是 `student_id` 大小：学号顺序与主键顺序不保证一致，
          按 id 比较会在学号不连续时跳到名单中段。
        """
        from apps.common.constants import ScoreState
        from apps.grading.selectors import (
            final_score_map,
            reviewable_students,
        )

        rows = list(reviewable_students(org_id, assignment_id))
        if not rows:
            return None
        scores = final_score_map(org_id, assignment_id, paper_item_id)

        need_review: list[Any] = []
        untouched: list[Any] = []
        for r in rows:
            sr = scores.get(int(r.student_id))
            state = str(sr.state) if sr is not None else ""
            if state == str(ScoreState.NEEDS_REVIEW):
                need_review.append(r)
            elif sr is None or state in (
                    str(ScoreState.PENDING), str(ScoreState.VOID)):
                untouched.append(r)

        pos = {int(r.student_id): i for i, r in enumerate(rows)}
        after = pos.get(int(after_student_id), -1)

        def _pick(cands: list[Any]):
            """名单顺序上紧接 `after` 的第一个；到末尾则绕回开头。"""
            for r in cands:
                if pos[int(r.student_id)] > after:
                    return r
            return cands[0] if cands else None

        r, kind = _pick(need_review), "review"
        if r is None:
            r, kind = _pick(untouched), "pending"
        if r is None:
            return None
        return {
            "student_id": r.student_id,
            "student_no": r.student_no,
            "student_name": r.student_name,
            "kind": kind,
        }

    @staticmethod
    @transaction.atomic
    def void_score(
        *,
        org_id: int,
        score_result_id: int,
        operator_id: int | None = None,
        reason: str = "",
    ) -> ScoreResult:
        """作废一条评分。

        契约：
          - **理由必填**（作废是合规动作，没有理由事后无法解释）
          - 状态置 `VOID`；作废的记录**不参与**总分与学情统计
            （见 `ResponseService.recalc_total`：取数按
            `state__in=SCORE_FINAL_STATES`，VOID 自然不在其中）
          - 写审计（`record_strict`）

        ★ 不物理删除：作废与删除是两件事。
          删除会让「这道题曾经被打过分」这件事消失，
          而老师需要看到「这里原本有个分，后来作废了」。
        """
        if not (reason or "").strip():
            raise ValidationFailed(
                detail="作废评分必须填写理由（便于事后追溯）")

        obj = ScoreResult.objects.for_org(org_id).filter(
            pk=score_result_id
        ).first()
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")
        if obj.state == "VOID":
            return obj

        before = {"state": obj.state, "score": str(obj.score)}
        # ★ 21 文档任务二：作废是终态，走唯一入口（严格模式）。
        from apps.common.state import transition

        transition(obj, "VOID", actor_id=operator_id, reason=reason,
                   strict=True, save=False, audit=False)
        obj.save(update_fields=["state", "updated_at"])
        audit_log.record_strict(
            A_SCORE_VOID, obj, operator_id,
            before=before, after={"state": obj.state}, reason=reason,
        )
        return obj

# ══════════════════════════════════════════════════════════════
#  ★★ 错因标签（U32）：AI 先判 + 老师一键审
# ══════════════════════════════════════════════════════════════
#
#  口径表在 `apps/grading/error_tags.py`，本类只负责**写**。
#
#  两条不可让步的约束：
#
#   ① **AI 写的一律是线索**（`tag_source=AI`），`counted_tags()` 不收它。
#      所以本类里调 AI 之后**不触发学情重算** —— 重算的结果不会变，
#      触发它只会让老师看到「统计刷新了」却数字没动，反而怀疑没生效。
#
#   ② **老师确认过之后，AI 不许再改**（`SKIPPED_TEACHER_CONFIRMED`）。
#      重判一次就把老师的结论盖掉，等于老师白点了一遍；
#      而老师并不知道自己点过的东西被覆盖了。


A_ERROR_TAG_AI = "error_tag.ai_judge"
A_ERROR_TAG_CONFIRM = "error_tag.confirm"

#: 一批判定最多跑多少题。
#:
#: ★ 45 人 × 25 题 = 1125 次模型调用，一次几分钱也是几十块，
#:   而其中大半是「全班都错在同一处」——判 30 题已经足够看出模式。
MAX_JUDGE_ITEMS = 60

#: 单次判定的成本上限（元）。
#: ★ 给上限是防「题面特别长 + 降级失败」时单个调用失控；
#:   给得比预估高一档，否则有限制会变成「全部跳过候选」而判不出来。
MAX_JUDGE_COST_YUAN = 0.05


def _student_answer_text(resp: Any, qtype: str) -> str:
    """从作答记录里取出「学生实际写了什么」。

    ★ 必须抽成函数而不是在两处各写一遍：判定层（`_brief`）与核对清单
      （`pending_list`）看到的答案**必须是同一份**。分叉的后果是
      「AI 按填空题拼好的答案判了错因，老师在界面上看到的是另一串」——
      老师会认为 AI 判错了，而其实只是显示路径不同。

    ★ 填空题的答案在 `answer_json["blanks"]` 里，`answer_normalized`
      对填空题往往是空的；非填空题反过来只认 `answer_normalized`。
    """
    answer_json = (getattr(resp, "answer_json", None) or {}) if resp else {}
    if qtype == "FILL_BLANK":
        joined = "；".join(str(x) for x in (answer_json.get("blanks") or []))
        return joined or (getattr(resp, "answer_normalized", "") or "")
    if not resp:
        return ""
    return str(resp.answer_normalized or resp.answer_raw or "")


#: 题型 → 错因推荐顺序（第一位最可能）。**只影响排序与折叠，不隐藏**：
#: 主观题也会算错，删掉选项会让这类错因永远统计不到。
TYPE_TAG_ORDER: dict[str, list[str]] = {
    "CALCULATION": ["计算错误", "规则遗忘", "概念混淆", "审题偏差"],
    "SHORT_ANSWER": ["概念混淆", "审题偏差", "规则遗忘", "计算错误"],
    "ANALYSIS": ["概念混淆", "审题偏差", "计算错误", "规则遗忘"],
    "FILL_BLANK": ["概念混淆", "规则遗忘", "审题偏差", "计算错误"],
    "ESSAY": ["审题偏差", "概念混淆", "规则遗忘", "计算错误"],
    "DRAWING": ["规则遗忘", "审题偏差", "概念混淆", "计算错误"],
}
#: 未知题型（含空）时的默认顺序
DEFAULT_TAG_ORDER: list[str] = [
    "概念混淆", "计算错误", "规则遗忘", "审题偏差",
]


class ErrorTagService:
    """错因标签的写入。★ 本项目里只有它写 `tag_kind=LEARNING` 的项。"""

    # ── 内部：取题面 / 学生答案 ──
    @staticmethod
    def _brief(org_id: int, sr: ScoreResult) -> dict[str, Any]:
        """取判定所需的题面信息。

        ★ 优先用 `PaperItem.snapshot_json`：那是**学生考试当时看到的题**。
          题目后来被编辑过（改数据、换选项）时，用 `Question` 的现值
          去判一份旧答卷的错因，会判出一个学生根本没见过的问题。
        """
        from apps.paper.models import PaperItem
        from apps.response.models import Response

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=sr.paper_item_id)
            .select_related("question", "question__course")
            .first()
        )
        q = getattr(item, "question", None)
        snap = (getattr(item, "snapshot_json", None) or {}) if item else {}

        resp = (
            Response.objects.for_org(org_id)
            .filter(assignment_id=sr.assignment_id,
                    student_id=sr.student_id,
                    paper_item_id=sr.paper_item_id,
                    superseded_by__isnull=True)
            .first()
        )
        qtype = str(getattr(q, "type", "") or snap.get("type") or "")
        # ★ 与核对清单共用同一个取答案函数，见 `_student_answer_text`
        student_answer = _student_answer_text(resp, qtype)

        return {
            "question_type": qtype,
            "stem": str(
                snap.get("stem_text")
                or getattr(q, "stem_text", "")
                or ""
            ),
            "answer": str(
                snap.get("answer_text")
                or getattr(q, "answer_text", "")
                or ""
            ),
            "analysis": str(getattr(q, "explanation_text", "") or ""),
            "student_answer": str(student_answer or ""),
            "course_code": str(
                getattr(getattr(q, "course", None), "code", "") or ""
            ),
            "grade_band": str(getattr(q, "grade_band", "") or ""),
        }

    # ── 判定（单条）──
    @staticmethod
    def judge_one(
        *,
        org_id: int,
        score_result_id: int,
        operator_id: int | None = None,
        max_cost_yuan: float | None = None,
    ) -> dict[str, Any]:
        """让模型判一条错因，写 `tag_source=AI` 的线索。

        返回 `{"status": ..., "tag": ..., "written": bool, "score": 小结}`。
        ★ `status` 直通 `apps.ai.error_tag` 的状态码，**不在这里重新发明**
          —— 多一套状态码就多一处要同步的地方。
        """
        from apps.ai import error_tag as ai_error_tag

        sr = ScoreResult.objects.for_org(org_id).filter(
            pk=score_result_id).first()
        if sr is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")

        # ★ 老师已经确认过 → 不改。见类注释 ②。
        if error_tags.has_teacher_tag(sr.deduction_reasons):
            return {
                "status": "SKIPPED_TEACHER_CONFIRMED",
                "tag": None,
                "written": False,
                "error": "",
                "score": error_tags.summarize(sr.deduction_reasons),
            }

        brief = ErrorTagService._brief(org_id, sr)
        out = ai_error_tag.judge(
            org_id=org_id,
            question_type=brief["question_type"],
            stem=brief["stem"],
            answer=brief["answer"],
            student_answer=brief["student_answer"],
            analysis=brief["analysis"],
            course_code=brief["course_code"],
            grade_band=brief["grade_band"],
            score_result_id=sr.id,
            operator_id=operator_id,
            max_cost_yuan=(
                max_cost_yuan if max_cost_yuan is not None
                else MAX_JUDGE_COST_YUAN
            ),
        )

        written = False
        if out["status"] == ai_error_tag.STATUS_OK and out.get("tag"):
            item = error_tags.make_learning_tag(
                tag=out["tag"],
                source=error_tags.SOURCE_AI,
                confidence=out.get("confidence"),
                note=out.get("reason") or "",
            )
            # ★ 只换掉旧的 **AI** 项：老师的结论、评语、采集原因都留着。
            sr.deduction_reasons = error_tags.replace_learning_tags(
                sr.deduction_reasons,
                sources=(error_tags.SOURCE_AI,),
                items=[item],
            )
            sr.save(update_fields=["deduction_reasons", "updated_at"])
            written = True
            audit_log.record(
                A_ERROR_TAG_AI, sr, operator_id,
                after={
                    "tag": out["tag"],
                    "confidence": out.get("confidence"),
                    "call_log_id": out.get("call_log_id"),
                },
                reason="AI 错因判定（待核实线索，不计入统计）",
            )

        return {
            "status": out["status"],
            "tag": out.get("tag"),
            "written": written,
            "error": out.get("error") or "",
            "confidence": out.get("confidence"),
            "reason": out.get("reason") or "",
            "call_log_id": out.get("call_log_id"),
            "cost_yuan": out.get("cost_yuan") or 0.0,
            # ★ 幂等命中要报出来：否则成本报表里「判了 30 条只花了 3 条的钱」
            #   会看起来像计费漏了，而实际是同一份作答被复用了结论。
            "from_cache": bool(out.get("from_cache")),
            "score": error_tags.summarize(sr.deduction_reasons),
        }

    # ── 判定（批量，逐条独立）──
    @staticmethod
    def judge_batch(
        *,
        org_id: int,
        score_result_ids: list[int],
        operator_id: int | None = None,
        on_item=None,
    ) -> dict[str, Any]:
        """逐条判定，**一条失败不影响其他条**。

        `on_item(ok, payload)` 用于推进 `TaskRun` 进度（与
        `run_auto_grade_batch` 的 `task_runs.bump` 同一约定）。
        """
        agg = {
            "judged": 0,   # 判出了标签
            "skipped": 0,  # 没作答 / 老师已确认
            "no_tag": 0,   # 模型自述判不出来
            "failed": 0,
            "cost_yuan": 0.0,
        }
        items: list[dict[str, Any]] = []

        for sid in score_result_ids:
            ok = True
            try:
                r = ErrorTagService.judge_one(
                    org_id=org_id, score_result_id=int(sid),
                    operator_id=operator_id,
                )
                agg["cost_yuan"] += float(r.get("cost_yuan") or 0.0)
                if r["written"]:
                    agg["judged"] += 1
                elif r["status"] in ("SKIPPED_TEACHER_CONFIRMED",
                                    "SKIPPED_BLANK"):
                    agg["skipped"] += 1
                elif r["status"] == "NO_TAG":
                    agg["no_tag"] += 1
                else:
                    agg["failed"] += 1
                items.append({
                    "score_result_id": int(sid),
                    "status": r["status"],
                    "tag": r.get("tag"),
                })
            except Exception as exc:  # noqa: BLE001
                ok = False
                agg["failed"] += 1
                items.append({
                    "score_result_id": int(sid),
                    "status": "ERROR",
                    "error": f"{type(exc).__name__}: {exc}"[:200],
                })
                logger.exception(
                    "错因判定失败 org=%s score_result=%s", org_id, sid)
            if on_item is not None:
                on_item(ok, items[-1])

        agg["cost_yuan"] = round(agg["cost_yuan"], 6)
        agg["items"] = items[:80]
        agg["total"] = len(score_result_ids)
        return agg

    # ── 教师确认 ──
    @staticmethod
    @transaction.atomic
    def confirm(
        *,
        org_id: int,
        score_result_id: int,
        tags: list[str],
        operator_id: int,
        note: str = "",
    ) -> dict[str, Any]:
        """老师确认/修改错因。写 `tag_source=TEACHER`，**这一刻起才进统计**。

        `tags` 为**空数组**是合法且重要的输入：它的意思是
        「我看过了，这道题不属于这六类」——例如答题卡涂错、笔误。
        ★ 必须与「还没人看」区分：前者 `pending_ai` 归零（老师看过），
          后者原样留着等确认。所以本方法无论 `tags` 是否为空
          **都会清掉 AI 线索**。
        """
        sr = ScoreResult.objects.for_org(org_id).select_for_update().filter(
            pk=score_result_id).first()
        if sr is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")

        clean: list[str] = []
        invalid: list[str] = []
        for t in tags:
            s = str(t or "").strip()
            if not s:
                continue
            if not error_tags.valid_learning_tag(s):
                invalid.append(s)
                continue
            if s not in clean:
                clean.append(s)
        if invalid:
            # ★ 这里必须**报错**而不是静默丢弃：老师传上来的标签不在
            #   `ErrorTag` 里，说明前端那份选项与后端不同步 ——
            #   静默丢弃会让老师以为存上了，而统计里什么都没有。
            raise ValidationFailed(
                detail=f"不是有效的错因标签：{', '.join(invalid)}",
                extra={"invalid": invalid},
            )

        ai_original = error_tags.ai_tag_of(sr.deduction_reasons)
        before = error_tags.summarize(sr.deduction_reasons)

        items = [
            error_tags.make_learning_tag(
                tag=t,
                source=error_tags.SOURCE_TEACHER,
                # ★ 只在**老师的选择与 AI 不同**时记 `ai_original`：
                #   这是唯一能算「AI 错因判定准确率」的数据。
                ai_original=ai_original if len(clean) == 1 else None,
            )
            for t in clean
        ]
        sr.deduction_reasons = error_tags.replace_learning_tags(
            sr.deduction_reasons,
            sources=(error_tags.SOURCE_AI, error_tags.SOURCE_TEACHER),
            items=items,
        )
        sr.save(update_fields=["deduction_reasons", "updated_at"])

        audit_log.record_strict(
            A_ERROR_TAG_CONFIRM, sr, operator_id,
            before=before,
            after={
                "confirmed_tags": clean,
                "ai_original": ai_original,
                "note": (note or "")[:200],
            },
            reason=note or "教师确认错因",
        )

        # ★★ 到这里**才**触发学情重算：确认过的才进统计（方案 B）。
        #    AI 写入那一步刻意不重算，见类注释 ①。
        recompute: dict[str, Any] = {"ok": False, "error": "not_run"}
        try:
            recompute = {
                "ok": True,
                **GradingService.after_score_change(
                    org_id=org_id,
                    student_id=sr.student_id,
                    paper_item_ids=[sr.paper_item_id],
                    assignment_id=sr.assignment_id,
                    trigger="error_tag_confirm",
                ),
            }
        except Exception as exc:  # noqa: BLE001
            # ★ 统计重算失败不回滚确认动作：错因已经写下了，
            #   统计是派生数据，下次重算会补上。吞掉异常但**必须报出来**。
            recompute = {"ok": False, "error": str(exc)[:200]}
            logger.exception(
                "错因确认后学情重算失败 org=%s score_result=%s",
                org_id, score_result_id)

        return {
            "score_result_id": sr.id,
            "confirmed_tags": clean,
            "ai_original": ai_original,
            "score": error_tags.summarize(sr.deduction_reasons),
            "recompute": recompute,
        }

    # ── 待核实线索（报告侧） ──
    @staticmethod
    def pending_count(*, org_id: int, assignment_id: int) -> int:
        """某次任务还有多少条**待核实线索**。

        ★ 单独一个计数函数，因为报告页要的是「N 条没核对」这个数字，
          不需要把 N 条明细都查出来（`pending_list` 要 join 学生与题目）。
        """
        n = 0
        for (reasons,) in (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .values_list("deduction_reasons")
        ):
            n += len(error_tags.pending_ai_tags(reasons))
        return n

    @staticmethod
    def pending_list(
        *, org_id: int, assignment_id: int, limit: int = 100,
        question_type: str = "",
    ) -> dict[str, Any]:
        """某次任务的**待核实线索**（AI 判了、没人确认）。

        ★ 与 `analytics` 的「错因分布」是两回事：
          那边是正式统计（只含教师确认的 + 空白未答），
          这边是待办清单。混在一张表里呈现，就是让老师
          把未经核对的猜测当成结论。

        ★★ 必须返回**题干 + 学生答案**（`stem` / `student_answer`）：
          核对界面上如果只有「3 号题、张三、概念混淆」，老师无从判断
          AI 对不对 —— 那这个「一键审」就退化成「一键抄」。这正是
          方案 B 要避免的：审的人不掌握判断依据，确认只是个仪式。
        """
        from apps.paper.models import PaperItem
        from apps.response.models import Response

        # ── ① 先挑出「有 AI 线索」的评分记录 ──
        # ★ 扫描上限 2000：一次任务 45 人 × 25 题 = 1125 条，
        #   按 seq 排序是为了让老师按卷面顺序核对（跳着看会漏题）。
        picked: list[tuple[Any, list[dict[str, Any]]]] = []
        for sr in (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .select_related("student", "paper_item")
            .order_by("paper_item__seq", "student_id")[:2000]
        ):
            pend = error_tags.pending_ai_tags(sr.deduction_reasons)
            if pend:
                picked.append((sr, pend))

        if not picked:
            return {
                "assignment_id": assignment_id,
                "count": 0,
                "truncated": False,
                "items": [],
                # ★ 空清单也要给选项：没有待核实线索时老师仍可能想
                #   手工给某道题标错因，下拉空着就没法用。
                "options": ErrorTagService.tag_options(question_type),
                "note": (
                    "这些是系统判断的线索，**没有计入任何正式统计**。"
                    "老师确认后才会进入错因分布"
                ),
            }

        # ── ② 批量取题面与学生答案（避免逐条 2 次查询的 N+1） ──
        item_ids = {sr.paper_item_id for sr, _ in picked}
        student_ids = {sr.student_id for sr, _ in picked}
        items = {
            pi.id: pi
            for pi in PaperItem.objects.for_org(org_id)
            .filter(pk__in=item_ids)
            .select_related("question")
        }
        resp_map: dict[tuple[int, int], Any] = {}
        for r in (
            Response.objects.for_org(org_id)
            .filter(
                assignment_id=assignment_id,
                student_id__in=student_ids,
                paper_item_id__in=item_ids,
                superseded_by__isnull=True,
            )
        ):
            resp_map[(r.student_id, r.paper_item_id)] = r

        rows: list[dict[str, Any]] = []
        for sr, pend in picked:
            item = items.get(sr.paper_item_id)
            q = getattr(item, "question", None)
            snap = (getattr(item, "snapshot_json", None) or {}) if item else {}
            # ★ 题面优先取快照（学生当时看到的题），理由同 `_brief`
            stem = str(
                snap.get("stem_text") or getattr(q, "stem_text", "") or ""
            )
            qtype = str(
                getattr(q, "type", "") or snap.get("type") or ""
            )
            resp = resp_map.get((sr.student_id, sr.paper_item_id))
            answer = _student_answer_text(resp, qtype)

            for p in pend:
                rows.append({
                    "score_result_id": sr.id,
                    "student_id": sr.student_id,
                    "student_name": getattr(
                        sr.student, "real_name", "") or "",
                    "paper_item_id": sr.paper_item_id,
                    "seq": getattr(sr.paper_item, "seq", None),
                    "question_type": qtype,
                    # ★ 截断只为省流量：核对要的是「看得出题意」，
                    #   不是全文。题目全文在别处能看，这里够判断即可。
                    "stem": stem[:200],
                    "student_answer": answer[:120],
                    "tag": str(p.get("tag")),
                    "confidence": p.get("tag_confidence"),
                    "note": p.get("tag_note") or "",
                    "score": str(sr.score),
                    "max_score": str(sr.max_score),
                })
                if len(rows) >= limit:
                    break
            if len(rows) >= limit:
                break

        return {
            "assignment_id": assignment_id,
            "count": len(rows),
            "truncated": len(rows) >= limit,
            "items": rows,
            # ★★ 六类错因由**后端**给，前端不要自己抄一份。
            #   抄一份的后果不是立刻报错，而是「后端加了新标签，
            #   老师在下拉里看不到、永远选不到」，或者更糟：
            #   改了某个中文名，前端提交旧名 → 400，而老师以为是自己点错。
            "options": ErrorTagService.tag_options(question_type),
            "note": (
                "这些是系统判断的线索，**没有计入任何正式统计**。"
                "老师确认后才会进入错因分布"
            ),
        }

    @staticmethod
    def tag_options(question_type: str = "") -> list[dict[str, Any]]:
        """四类错因的 `{value, label, recommended}` 选项（**按题型排序**）。

        ★★ 为什么按题型而不是固定顺序（2026-11-21 用户要求）：
          六类时代「计算错误」永远排在前面，于是填空题老师也要先扫过
          一个跟自己无关的选项。现在计算题把「计算错误」推第一，
          简答题把「概念混淆」推第一 —— **只调整顺序与折叠，不隐藏**：
          主观题也会算错，删掉选项会让这类错因永远统计不到。

        ★ 单一事实源：可选四类由 `ErrorTag.learning_choices()` 给，
          本函数只负责排序，不另抄一份清单。
        """
        from apps.analytics.models import ErrorTag

        labels = dict(ErrorTag.learning_choices())
        order = TYPE_TAG_ORDER.get(
            str(question_type or ""), DEFAULT_TAG_ORDER)
        out: list[dict[str, Any]] = []
        for i, tag in enumerate(order):
            if tag not in labels:
                continue
            out.append({
                "value": tag,
                "label": labels[tag],
                #: 前三个直接显示，其余收进「更多错因」
                "recommended": i < 3,
            })
        # ★ 兜底：`order` 没覆盖到的取值也必须出现，否则将来加一类错因
        #   会「静默消失」——写库能通过、界面上却选不到。
        for tag, label in labels.items():
            if tag not in order:
                out.append({"value": tag, "label": label,
                            "recommended": False})
        return out

    # ── 批量判定：选哪几条（业务口径，不是纯查询） ──
    @staticmethod
    def judge_candidates(
        *,
        org_id: int,
        assignment_id: int,
        limit: int = 30,
        paper_item_ids: list[int] | None = None,
        score_result_ids: list[int] | None = None,
    ) -> list[int]:
        """挑出「值得让模型判」的评分记录 id。

        四条筛选，每条都有代价可讲：

          ① **只判错了的**（`score < max_score`）。答对的题没有错因可言，
             送给模型它也会硬凑一个 —— 那是纯粹浪费钱且制造噪声。
          ② **跳过已作废/未批的**。`PENDING` 还没有分，无所谓对错；
             `VOID` 是无效记录，判了也没人看。
          ③ **跳过老师已确认的**。老师的话比模型的话优先，
             重复判只会覆盖风险（见 `judge_one` 的第二个约束）。
          ④ **按题号排序**。老师核对时是顺着卷面看的，
             乱序会让他来回翻。
        """
        from apps.common.constants import ScoreState

        qs = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .exclude(state__in=[ScoreState.PENDING, ScoreState.VOID])
        )
        if score_result_ids:
            qs = qs.filter(pk__in=score_result_ids)
        if paper_item_ids:
            qs = qs.filter(paper_item_id__in=paper_item_ids)

        out: list[int] = []
        for row in (
            qs.exclude(score=F("max_score"))
            .order_by("paper_item__seq", "student_id")
            .values_list("id", "deduction_reasons")[: max(1, limit) * 4]
        ):
            sid, reasons = row
            if error_tags.has_teacher_tag(reasons):
                continue
            out.append(sid)
            if len(out) >= limit:
                break
        return out


# ══════════════════════════════════════════════════════════════
#  填空等价判定（P0-1，2026-11-20 接通）
# ══════════════════════════════════════════════════════════════
#
#  ★★ 它接通的是一个此前完全断开的链路：
#    `AITask.FILL_BLANK_EQUIV` / `GradingMethod.AI_EQUIV` 两个枚举早有定义，
#    但 `judge.py` 的 AI 分支无人消费、task 未注册进路由、AI 侧无判等封装。
#    现在三处补齐全，且沿用错因判定同构的「AI 产判定 + 置信度闸门 +
#    教师可复核」范式，不把秒级 AI 调用塞进批改主链的 atomic 事务。
#
#  三条不可妥协的口径：
#    ① **只处理填空**（FILL_BLANK），其他题型一律拒绝——判等是填空特有。
#    ② **只判「存疑」的记录**：已明确判对/判错且教师确认过的不动；
#       AI 的价值只在规则拿不准的窄区间，拿确定的题去判是浪费+噪声。
#    ③ **低置信转 NEEDS_REVIEW，不进最终统计**；即便高置信改分，也写
#       `method=AI_EQUIV` 审计留痕，教师随时能在复核队列里推翻。
class FillBlankEquivService:
    """填空题 AI 等价判定的编排层（取数 → 调 AI → 闸门 → 落分/转人工）。"""

    #: 允许触发判等的 record 状态：规则自动判完、尚未被教师定稿。
    _ELIGIBLE_STATES = frozenset({
        "AUTO_GRADED", "NEEDS_REVIEW",
    })

    # ── 内部：取判等所需的题面信息 ──
    @staticmethod
    def _brief(org_id: int, sr: ScoreResult) -> dict[str, Any]:
        """取标准答案、学生答案、题干。快照优先，与 `_std_answer` 同源。"""
        from apps.paper.models import PaperItem
        from apps.response.models import Response

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=sr.paper_item_id)
            .select_related("question", "question__course")
            .first()
        )
        q = getattr(item, "question", None)
        snap = (getattr(item, "snapshot_json", None) or {}) if item else {}
        answer = GradingService._std_answer(item) if item else {}
        qtype = str(getattr(q, "type", "") or snap.get("type") or "")

        resp = (
            Response.objects.for_org(org_id)
            .filter(
                assignment_id=sr.assignment_id,
                student_id=sr.student_id,
                paper_item_id=sr.paper_item_id,
                superseded_by__isnull=True,
            )
            .first()
        )
        # 标准答案：每个空的 accepted 列表，摊平成 model 可判的写法集合
        stds: list[str] = []
        for b in (answer.get("blanks") or []):
            for a in (b.get("accepted") or []):
                if str(a or "").strip():
                    stds.append(str(a).strip())

        return {
            "question_type": qtype,
            "stem": str(snap.get("stem_text") or getattr(q, "stem_text", "") or ""),
            "standard_answers": stds,
            "student_answer": _student_answer_text(resp, qtype),
            "course_code": str(
                getattr(getattr(q, "course", None), "code", "") or ""),
            "grade_band": str(getattr(q, "grade_band", "") or ""),
        }

    @staticmethod
    def judge_one(
        *,
        org_id: int,
        score_result_id: int,
        operator_id: int | None = None,
        force: bool = False,
        max_cost_yuan: float | None = None,
    ) -> dict[str, Any]:
        """判一条填空的等价性。

        返回 `{"status", "equivalent", "confidence", "changed", "state", ...}`。
        `status` 直通 `apps.ai.fill_blank_equiv` 的状态码，不重新发明。

        ★ `force=True` 允许对已定稿的记录重判（教师主动要求）；默认只判
          尚在自动/待复核状态的记录，避免悄悄覆盖教师的确认。

        ★ 不抛普通业务异常（`ZfError` 余额不足等原样上抛，视图转 402）。
        """
        from apps.ai import fill_blank_equiv as ai_equiv
        from apps.common.constants import ScoreState
        from apps.grading.judge import M_AI_EQUIV

        sr = ScoreResult.objects.for_org(org_id).filter(
            pk=score_result_id).first()
        if sr is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")

        # ── ① 只处理填空 ──
        brief = FillBlankEquivService._brief(org_id, sr)
        if brief["question_type"] != "FILL_BLANK":
            return {
                "status": "SKIPPED_NOT_FILL_BLANK",
                "equivalent": None, "confidence": None, "changed": False,
                "state": str(sr.state), "error": "这不是填空题，不能做等价判定",
            }

        # ── ② 只判存疑/未定稿的记录 ──
        if not force and str(sr.state) not in FillBlankEquivService._ELIGIBLE_STATES:
            return {
                "status": "SKIPPED_FINAL",
                "equivalent": None, "confidence": None, "changed": False,
                "state": str(sr.state),
                "error": "该记录已定稿，如需重判请显式指定 force",
            }
        # 明确判对且教师无异议的，不送模型（省成本、避免制造噪声）
        if not force and sr.is_correct is True and str(sr.state) == "AUTO_GRADED":
            return {
                "status": "SKIPPED_ALREADY_CORRECT",
                "equivalent": None, "confidence": None, "changed": False,
                "state": str(sr.state), "error": "",
            }

        if not brief["standard_answers"] or not brief["student_answer"]:
            return {
                "status": ai_equiv.STATUS_UNSURE,
                "equivalent": None, "confidence": None, "changed": False,
                "state": str(sr.state), "error": "标准答案或学生作答为空",
            }

        # ── ③ 调 AI 判等 ──
        out = ai_equiv.judge(
            org_id=org_id,
            question_type=brief["question_type"],
            stem=brief["stem"],
            standard_answers=brief["standard_answers"],
            student_answer=brief["student_answer"],
            course_code=brief["course_code"],
            grade_band=brief["grade_band"],
            score_result_id=sr.id,
            operator_id=operator_id,
            max_cost_yuan=max_cost_yuan,
        )

        base = {
            "status": out["status"],
            "equivalent": out.get("equivalent"),
            "confidence": out.get("confidence"),
            "reason": out.get("reason") or "",
            "error": out.get("error") or "",
            "call_log_id": out.get("call_log_id"),
            "provider": out.get("provider", ""),
            "model": out.get("model", ""),
            "prompt_template": out.get("prompt_template", ""),
            "prompt_version": out.get("prompt_version"),
            "cost_yuan": out.get("cost_yuan") or 0.0,
            "degraded_from": out.get("degraded_from") or [],
            "from_cache": bool(out.get("from_cache")),
        }

        # ── ④ 失败/判不出：不动分，低置信转 NEEDS_REVIEW ──
        if out["status"] in (ai_equiv.STATUS_FAILED, ai_equiv.STATUS_UNKNOWN):
            base.update(changed=False, state=str(sr.state))
            return base

        conf = out.get("confidence")
        cfg = BlankConfig.from_config(org_id=org_id)
        min_conf = cfg.ai_min_confidence

        # 置信度不达标 or 模型自述拿不准 → 转 NEEDS_REVIEW（不进最终统计）
        if (
            out["status"] == ai_equiv.STATUS_UNSURE
            or conf is None
            or float(conf) < min_conf
        ):
            from apps.common.state import transition

            if str(sr.state) != "NEEDS_REVIEW" and can_transition_grade(sr, "NEEDS_REVIEW"):
                transition(
                    sr, "NEEDS_REVIEW", actor_id=operator_id,
                    reason="填空判等置信度不足，转人工确认", audit=False,
                )
            # 写一条「待核实的 AI 判定」线索，教师能看见 AI 倾向
            sr.deduction_reasons = _upsert_equiv_reason(
                sr.deduction_reasons,
                item={
                    "kind": "EQUIV", "source": "AI_EQUIV",
                    "equivalent": None, "confidence": conf,
                    "note": (out.get("reason") or "模型未给出明确等价结论")[:200],
                },
            )
            sr.save(update_fields=["deduction_reasons", "updated_at"])
            base.update(
                changed=False, state=str(sr.state),
                note="AI 判定置信度不足或拿不准，已转人工确认",
            )
            return base

        # ── ⑤ 高置信 + 明确结论 → 改分（method=AI_EQUIV，审计留痕）──
        equivalent = bool(out.get("equivalent"))
        new_score = (
            (sr.max_score or Decimal("0")) if equivalent
            else Decimal("0")
        )
        # ★ 快照旧值算 changed：必须在写值之前，否则永远是 False。
        old_score, old_correct, old_method = sr.score, sr.is_correct, sr.method
        changed = (
            new_score != old_score
            or equivalent != old_correct
            or old_method != M_AI_EQUIV
        )

        audit_log.record(
            A_SCORE_MODIFY, sr, operator_id,
            before={"score": str(old_score), "method": str(old_method),
                    "is_correct": old_correct},
            after={"score": str(new_score), "method": M_AI_EQUIV,
                   "equivalent": equivalent, "confidence": conf,
                   "call_log_id": out.get("call_log_id")},
            reason="AI 填空等价判定（高置信改分，教师可推翻）",
        )

        sr.score = new_score
        sr.is_correct = equivalent
        sr.method = M_AI_EQUIV
        sr.confidence = conf
        sr.deduction_reasons = _upsert_equiv_reason(
            sr.deduction_reasons,
            item={
                "kind": "EQUIV", "source": "AI_EQUIV",
                "equivalent": equivalent, "confidence": conf,
                "note": (out.get("reason") or "")[:200],
            },
        )
        # ★ 维持 AUTO_GRADED（客观题可自动生效）；若原为 NEEDS_REVIEW，
        #   高置信改分后不擅自置为教师终态，仍留 NEEDS_REVIEW 让教师一键确认。
        sr.save(update_fields=[
            "score", "is_correct", "method", "confidence",
            "deduction_reasons", "updated_at",
        ])

        GradingService.after_score_change(
            org_id=org_id, student_id=sr.student_id,
            assignment_id=sr.assignment_id,
            paper_item_ids=[sr.paper_item_id],
            trigger="AI_FILL_BLANK_EQUIV",
        )

        base.update(changed=changed, state=str(sr.state))
        return base

    @staticmethod
    def judge_batch(
        *,
        org_id: int,
        assignment_id: int,
        score_result_ids: list[int] | None = None,
        paper_item_ids: list[int] | None = None,
        operator_id: int | None = None,
        limit: int = MAX_JUDGE_ITEMS,
    ) -> dict[str, Any]:
        """逐条判定，**一条失败不影响其他条**。返回逐条小结 + 汇总。"""
        sids = FillBlankEquivService.equiv_candidates(
            org_id=org_id, assignment_id=assignment_id,
            score_result_ids=score_result_ids, paper_item_ids=paper_item_ids,
            limit=limit,
        )
        items: list[dict[str, Any]] = []
        for sid in sids:
            try:
                r = FillBlankEquivService.judge_one(
                    org_id=org_id, score_result_id=sid,
                    operator_id=operator_id,
                )
                items.append({"score_result_id": sid, **r})
            except Exception as exc:  # noqa: BLE001
                items.append({
                    "score_result_id": sid, "status": "FAILED",
                    "error": f"{type(exc).__name__}: {exc}"[:200],
                })
        changed = sum(1 for x in items if x.get("changed"))
        return {
            "judged": len(items),
            "changed": changed,
            "review": sum(1 for x in items if x.get("state") == "NEEDS_REVIEW"),
            "failed": sum(1 for x in items if x.get("status") == "FAILED"),
            "cost_yuan": round(sum(float(x.get("cost_yuan") or 0) for x in items), 6),
            "items": items,
        }

    @staticmethod
    def equiv_candidates(
        *,
        org_id: int,
        assignment_id: int,
        score_result_ids: list[int] | None = None,
        paper_item_ids: list[int] | None = None,
        limit: int = MAX_JUDGE_ITEMS,
    ) -> list[int]:
        """挑出「值得判等」的填空记录：存疑（is_correct 为空）且未定稿。

        ★ 与错因候选不同，这里挑的是**存疑**（没结论）而非「答错」：
          判等的价值在规则拿不准的窄区间，答错的题规则已给确定结论。
        """
        from apps.assignment.models import Assignment
        from apps.paper.models import PaperItem

        paper_id = (
            Assignment.objects.for_org(org_id)
            .filter(pk=assignment_id)
            .values_list("paper_id", flat=True)
            .first()
        )
        fill_ids = set(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id, question__type="FILL_BLANK")
            .values_list("id", flat=True)
        ) if paper_id else set()
        if paper_item_ids:
            fill_ids &= set(int(x) for x in paper_item_ids)

        qs = (
            ScoreResult.objects.for_org(org_id)
            .filter(
                assignment_id=assignment_id,
                paper_item_id__in=fill_ids,
                state__in=list(FillBlankEquivService._ELIGIBLE_STATES),
                is_correct__isnull=True,   # 存疑：机器没给确定结论
            )
            .order_by("paper_item__seq", "student_id")
        )
        if score_result_ids:
            qs = qs.filter(pk__in=[int(x) for x in score_result_ids])
        return list(qs.values_list("id", flat=True)[: max(1, limit)])


def can_transition_grade(sr: ScoreResult, to_state: str) -> bool:
    """`state.can_transition` 的薄封装，避免 service 顶部再引 common.state。"""
    from apps.common.state import can_transition

    return can_transition(sr, to_state)


def _upsert_equiv_reason(reasons, *, item: dict[str, Any]) -> list[dict[str, Any]]:
    """写一条 AI 判等线索到 `deduction_reasons`，替换掉自己上次的项。

    ★ 只清 `source=AI_EQUIV` 的项——评语、采集原因、老师错因一概保留。
      判等线索没有 `tag_kind=LEARNING`，因此**不会**进错因统计
      （`recalc_error_tag_stats` 只数学习错因），这是刻意的：判等是事实
      判定，不是「学生为什么错」的六类归因。
    """
    kept = [
        r for r in (reasons or [])
        if not (isinstance(r, dict) and r.get("source") == "AI_EQUIV")
    ]
    return kept + [item]


class SubjectiveScoreService:
    """主观题逐评分点**建议分**（P1）。

    ★★ 这个服务**一个分数都不落**：

      · 只写 `ScoreResult.score_points["ai_suggest"]` 这一个独立键；
      · `score` / `state` / `method` / `is_correct` 一律不动；
      · `score_points["subs"]`（已确认的小问得分）一律不动。

      为什么这条边界必须硬：`analytics/item_analysis` 与
      `selectors._sub_scores_of` 都无条件把 `subs` 当真分读。建议分一旦
      混进 `subs`，学生就凭空得到得分率，而接口全部 200、没有任何报错。

    ★ 采纳走**现有**的人工录分入口（`review/score` → `enter_manual_score`），
      不另开一条写入路径：教师改分的校验、审计、状态流转只应有一套。
      采纳时带 `ai_adopted=True`，落一条 `A_SCORE_AI_ADOPT` 审计，
      让 P2 能算出「建议 vs 最终」的偏差。
    """

    #: `score_points` 里承载建议的键名
    SUGGEST_KEY = "ai_suggest"

    #: 主观题型（AI 只建议，不判分）
    SUBJECTIVE_TYPES: frozenset[str] = frozenset({
        "SHORT_ANSWER", "ANALYSIS", "CALCULATION", "DRAWING", "ESSAY",
    })

    #: 可以给建议的状态：未批 / 自动批完待复核 / 已人工录入但未确认
    _ELIGIBLE_STATES: frozenset[str] = frozenset({
        "PENDING", "AUTO_GRADED", "NEEDS_REVIEW", "MANUAL_ENTERED",
    })

    #: 单次建议的成本上限（元）。双评/仲裁是另一个场景，不在这里放大。
    MAX_COST_YUAN = 0.03

    #: 批量上限。比判等的 60 条小得多：建议分要逐评分点推理，
    #: 单份耗时与成本都高一个量级，60 条会跑成一次「点了没反应」。
    MAX_BATCH_ITEMS = 20

    @staticmethod
    def _answer_text(resp: Any) -> str:
        """把学生**按小问**的作答拼成一段可读文本。

        ★ 与 `_student_answer_text()` 分开：那个函数是给填空/错因用的
          「一串答案」，主观题要保留小问编号，否则模型无法把答案
          对应到评分点上（「(2) 的答案」被拼进「(1)」是致命的）。
        """
        if resp is None:
            return ""
        aj = getattr(resp, "answer_json", None) or {}
        if not isinstance(aj, dict):
            return ""
        parts: list[str] = []
        subs = aj.get("subs")
        if isinstance(subs, dict):
            def _no_key(x: Any) -> int:
                try:
                    return int(x)
                except (TypeError, ValueError):
                    return 0
            for no in sorted(subs, key=_no_key):
                v = subs[no]
                if not isinstance(v, dict):
                    continue
                text = str(v.get("text") or "").strip()
                if text:
                    parts.append(f"({no}) {text}")
                for i, b in enumerate(v.get("blanks") or [], 1):
                    if str(b or "").strip():
                        parts.append(f"({no}) 第{i}空：{b}")
        if not parts:
            for key in ("text", "answer_text", "content"):
                v = aj.get(key)
                if isinstance(v, str) and v.strip():
                    parts.append(v.strip())
                    break
        return "\n".join(parts)[:3000]

    @staticmethod
    def _brief(org_id: int, sr: ScoreResult) -> dict[str, Any]:
        """取一次建议所需的全部输入。"""
        from apps.questionbank.answer_text import answer_text_of
        from apps.response.models import Response

        item = sr.paper_item
        q = getattr(item, "question", None)
        snap = item.snapshot_json or {}
        qtype = str(
            snap.get("qtype")
            or getattr(q, "type", "")
            or ""
        )

        resp = sr.response
        if resp is None:
            resp = (
                Response.objects.for_org(org_id)
                .filter(
                    assignment_id=sr.assignment_id,
                    student_id=sr.student_id,
                    paper_item_id=sr.paper_item_id,
                    superseded_by__isnull=True,
                )
                .first()
            )

        subs = GradingService._item_subs(item)
        points: list[dict[str, Any]] = []
        for s in subs:
            stype = str(s.get("qtype") or "")
            text = str(s.get("answer_text") or "").strip()
            if not text:
                ans = s.get("answer")
                text = answer_text_of(
                    stype, ans if isinstance(ans, dict) else None)
            points.append({
                "no": int(s.get("no") or 0),
                "qtype": stype,
                "max": str(s.get("score") or 0),
                "answer_text": text,
                "stem_text": str(s.get("stem_text") or ""),
            })

        # 独立主观题（没有小问）：把整题当成唯一一个评分点。
        # ★ 编号用 1 而不是 0：`_review_subs` 与录分都按 `no>=1` 处理，
        #   用 0 会在「逐点采纳」时找不到对应的小问。
        if not points:
            points = [{
                "no": 1,
                "qtype": qtype,
                "max": str(item.score),
                "answer_text": str(
                    snap.get("answer_text")
                    or getattr(q, "answer_text", "")
                    or ""
                ),
                "stem_text": str(snap.get("stem_text") or ""),
            }]

        return {
            "question_type": qtype,
            "stem": str(snap.get("stem_text")
                       or getattr(q, "stem_text", "") or ""),
            "max_score": str(item.score),
            "score_points": points,
            "student_answer": SubjectiveScoreService._answer_text(resp),
            "course_code": str(
                getattr(getattr(q, "course", None), "code", "") or ""),
            "grade_band": str(getattr(q, "grade_band", "") or ""),
        }

    @staticmethod
    def ensure_score_row(
        *, org_id: int, assignment_id: int,
        paper_item_id: int, student_id: int,
    ) -> Any:
        """取（没有就建）该生该题的评分记录，**只建空行、不给分**。

        ★★ 为什么必须要有这一步：主观题在教师动手之前**没有任何评分
          记录**——自动批改按设计跳过主观题（`grade_objective` 返回
          `None`），刻意不建行。而「AI 建议」要挂在
          `ScoreResult.score_points` 上，没有行就无处可写。
          结果就是「45 份全都没批过」这个**最常见**的场景下，
          建议功能恰好不可用。

        ★ 建的是 `state=PENDING` 的空行（`score=0`）：
          `PENDING` 已明确表示「还没批」，因此这个 0 不会被任何统计
          当成「给了 0 分」——统计只读 `SCORE_FINAL_STATES`，
          名单与聚类也只认终态。这一点必须写清楚，否则下一个人看到
          `score=0` 会以为这是一份 0 分卷。
        """
        from apps.common.constants import GradingMethod, ScoreState
        from apps.paper.models import PaperItem
        from apps.response.models import Response

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=paper_item_id)
            .first()
        )
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="卷面题不存在")
        if item.paper_id != GradingService._paper_of(org_id, assignment_id):
            raise ValidationFailed(detail="卷面题不属于该任务的试卷")

        resp = (
            Response.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id,
                    paper_item_id=paper_item_id,
                    superseded_by__isnull=True)
            .first()
        )
        obj, _created = ScoreResult.objects.get_or_create(
            assignment_id=assignment_id,
            student_id=student_id,
            paper_item_id=paper_item_id,
            defaults={
                "org_id": org_id,
                "response": resp,
                "score": Decimal("0"),
                "max_score": item.score,
                "method": GradingMethod.PENDING,
                "state": ScoreState.PENDING,
                # ★ 字典而不是默认的 list：业务代码一律按字典写，
                #   列表会让 `pts["ai_suggest"]` 直接 TypeError。
                "score_points": {},
            },
        )
        return obj

    @staticmethod
    def _dual_config(org_id: int) -> dict[str, Any]:
        """读机构双评配置（`org.ai_config["grading_dual"]`）。

        缺省值刻意保守：**不给低分之外的合并策略**——两个模型分差在
        阈值内时取低分，宁可少给分也不多给分。多给的分教师要逐个发现，
        少给的分教师一眼就能看出来并改掉。
        """
        from apps.org.models import Org

        org = Org.objects.filter(pk=org_id).first()
        raw: Any = {}
        if org is not None and isinstance(org.ai_config, dict):
            raw = org.ai_config.get("grading_dual") or {}
        if not isinstance(raw, dict):
            raw = {}
        models = [
            str(m).strip() for m in (raw.get("models") or [])
            if str(m).strip()
        ]
        return {
            "models": models,
            "provider": str(raw.get("provider") or "openai_compat"),
            "threshold_ratio": float(raw.get("threshold_ratio") or 0.2),
            "threshold_abs": raw.get("threshold_abs"),
            "merge": str(raw.get("merge") or "lower"),
            "third_arbitration": bool(raw.get("third_arbitration", True)),
        }

    @staticmethod
    def _judge_dual(
        *, org_id: int, operator_id: int | None, brief: dict[str, Any],
        images: list[str], max_cost_yuan: float | None, cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """双评 + 仲裁，返回与 `ai_subj.judge()` **同结构**的结果。

        流程（与国内大考平台一致）：

          ① 两个模型独立评分；
          ② 总分差 ≤ 阈值 → 按 `merge` 合并（默认取低分）；
          ③ 超阈值 → 第三个模型仲裁，取与中位数接近的那几次；
          ④ 三次仍不一致 → 标记 `disagreement`，建议照给但**不预填**。

        ★★ 第 ④ 步是关键：分歧时若照样给一个「合并分」，教师看到的是
          一个煞有介事的具体数字，而它其实是两个模型互相矛盾后的折中。
          `disagreement=True` 让前端退化为「只展示不建议」，
          把判断权还给教师。
        """
        from apps.ai import subjective_score as ai_subj

        models = list(cfg["models"])[:3]
        provider = str(cfg["provider"])
        merge = str(cfg["merge"])
        max_score = Decimal(str(brief.get("max_score") or 0))
        thr_abs = cfg.get("threshold_abs")
        threshold = (
            Decimal(str(thr_abs))
            if thr_abs is not None
            else max_score * Decimal(str(cfg.get("threshold_ratio") or 0.2))
        )

        def _one(model: str, cap: float | None = None) -> dict[str, Any]:
            """跑一个模型的独立评分。

            `cap` 是**本次调用的**成本上限（并发时由调用方分配），
            为 None 时退回整份的 `max_cost_yuan`。
            """
            return ai_subj.judge(
                org_id=org_id,
                question_type=brief["question_type"],
                stem=brief["stem"],
                max_score=brief["max_score"],
                score_points=brief["score_points"],
                student_answer=brief["student_answer"],
                images=images,
                course_code=brief["course_code"],
                grade_band=brief["grade_band"],
                score_result_id=None,   # ★ 双评的每次调用各自独立幂等
                operator_id=operator_id,
                max_cost_yuan=(max_cost_yuan if cap is None else cap),
                routes=[(provider, model)],
            )

        rounds: list[dict[str, Any]] = []
        # ★★ 双评的两趟**并发**（2026-11-21）：
        #   两次调用互不依赖，串行等于把单份耗时做成 2×T。
        #   并发后接近 1×T（主观题实测 15–25s → 8–12s），成本不变。
        #
        # ★ 成本闸门随之改为「预扣」：两次各拿总额度的一半，
        #   加起来不会超上限。额度是上限不是消耗，所以一次失败
        #   另一次的余量不会被浪费（花多少仍按实际结算）。
        # ★ 前提已验证：`_judge_dual` 与其调用链上没有 `transaction.atomic`，
        #   两趟各自开连接写 `call_log` 不会撞锁。
        per_cap = (None if max_cost_yuan is None
                   else float(max_cost_yuan) / 2.0)
        dual_models = models[:2]
        if len(dual_models) >= 2:
            from concurrent.futures import ThreadPoolExecutor

            def _one_capped(model: str) -> dict[str, Any]:
                return _one(model, cap=per_cap)

            with ThreadPoolExecutor(max_workers=2) as pool:
                rounds = list(pool.map(_one_capped, dual_models))
        else:
            rounds = [_one(m) for m in dual_models]

        usable = [r for r in rounds if r["status"] == ai_subj.STATUS_OK]
        if not usable:
            first = rounds[0] if rounds else {}
            return {
                **{k: first.get(k) for k in (
                    "call_log_id", "provider", "model", "prompt_template",
                    "prompt_version", "degraded_from", "latency_ms",
                    "from_cache", "reason", "error",
                )},
                "status": ai_subj.STATUS_FAILED,
                "subs": [],
                "dropped": [],
                "confidence": None,
                "error": first.get("error") or "双评两次调用均未成功",
                "cost_yuan": sum(
                    float(r.get("cost_yuan") or 0) for r in rounds),
                "review": {
                    "mode": "dual",
                    "models": models[:2],
                    "rounds": [
                        {"model": r.get("model"), "status": r.get("status")}
                        for r in rounds
                    ],
                    "disagreement": True,
                },
            }

        def _total(r: dict[str, Any]) -> Decimal:
            return sum(
                (Decimal(str(s["suggest"])) for s in r["subs"]
                 if s.get("suggest") is not None),
                Decimal("0"),
            )

        totals = [_total(r) for r in usable]
        spread = (max(totals) - min(totals)) if totals else Decimal("0")

        arbitrated = False
        disagree = False
        if spread > threshold:
            if cfg["third_arbitration"] and len(models) >= 3:
                # ★ 仲裁这一趟也用预扣额度：前两次可能已经把总额度花掉一部分，
                #   第三趟再拿全额就有超预算的口子。
                arb = _one(models[2], cap=per_cap)
                rounds.append(arb)
                if arb["status"] == ai_subj.STATUS_OK:
                    arbitrated = True
                    usable.append(arb)
                    totals.append(_total(arb))
            if arbitrated:
                ordered = sorted(totals)
                median = ordered[len(ordered) // 2]
                # 取与中位数差距不超过阈值的那些；太少就退化为
                # 「最接近中位数的两次」，仍比直接取极值稳。
                close = [
                    i for i, t in enumerate(totals)
                    if abs(t - median) <= threshold
                ]
                if len(close) < 2:
                    close = sorted(
                        range(len(totals)),
                        key=lambda i: abs(totals[i] - median),
                    )[:2]
                chosen = [usable[i] for i in close]
                totals = [totals[i] for i in close]
                # ★ 仲裁完仍超阈值 → 如实标分歧。
                #   三次都谈不拢，说明这道题的评分标准本身有歧义，
                #   这时候给一个「合并分」是在替教师做决定。
                if len(totals) >= 2 and (max(totals) - min(totals)) > threshold:
                    disagree = True
            else:
                # 没有第三模型可用 → 分歧如实上报，不硬合并
                disagree = True
                chosen = usable
        else:
            chosen = usable

        # ── 逐评分点合并 ──
        by_no: dict[int, list[dict[str, Any]]] = {}
        for r in chosen:
            for s in r["subs"]:
                by_no.setdefault(int(s["no"]), []).append(s)

        merged: list[dict[str, Any]] = []
        for no in sorted(by_no):
            items = by_no[no]
            vals = [
                Decimal(str(x["suggest"])) for x in items
                if x.get("suggest") is not None
            ]
            confs = [
                float(x["confidence"]) for x in items
                if x.get("confidence") is not None
            ]
            # ★ 置信度取**最低**：两个模型里有一个不确定，就不该按确定的推荐
            conf = min(confs) if confs else None
            if not vals:
                merged.append({
                    "no": no, "suggest": None, "confidence": conf,
                    "reason": (items[0].get("reason") or "")[:300],
                    "error_point": (items[0].get("error_point") or "")[:200],
                })
                continue
            if merge == "average":
                val = (sum(vals) / Decimal(len(vals))).quantize(Decimal("0.01"))
            elif merge == "higher":
                val = max(vals)
            else:
                val = min(vals)
            merged.append({
                "no": no,
                "suggest": str(val),
                "confidence": conf,
                "reason": (items[0].get("reason") or "")[:300],
                "error_point": (items[0].get("error_point") or "")[:200],
            })

        costs = [float(r.get("cost_yuan") or 0) for r in rounds]
        conf_all = [
            float(r["confidence"]) for r in chosen
            if r.get("confidence") is not None
        ]
        return {
            "status": ai_subj.STATUS_OK,
            "subs": merged,
            "dropped": [],
            "confidence": min(conf_all) if conf_all else None,
            "reason": f"双评合并（{merge}）" + ("，已仲裁" if arbitrated else ""),
            "error": "",
            "call_log_id": rounds[0].get("call_log_id") if rounds else None,
            "provider": provider,
            "model": "+".join(
                str(r.get("model") or "") for r in rounds if r.get("model")),
            "prompt_template": (
                rounds[0].get("prompt_template") if rounds else ""),
            "prompt_version": (
                rounds[0].get("prompt_version") if rounds else None),
            "cost_yuan": sum(costs),
            "degraded_from": [],
            "latency_ms": sum(
                int(r.get("latency_ms") or 0) for r in rounds),
            "from_cache": all(bool(r.get("from_cache")) for r in rounds),
            "review": {
                "mode": "dual",
                "models": [str(r.get("model") or "") for r in rounds],
                "merge": merge,
                "threshold": str(threshold),
                "spread": str(spread),
                "totals": [str(t) for t in totals],
                "arbitrated": arbitrated,
                "disagreement": disagree,
                "rounds": [
                    {
                        "model": r.get("model"),
                        "total": str(_total(r)),
                        "call_log_id": r.get("call_log_id"),
                    }
                    for r in rounds
                ],
            },
        }

    @staticmethod
    def suggest_one(
        *,
        org_id: int,
        score_result_id: int,
        operator_id: int | None = None,
        force: bool = False,
        max_cost_yuan: float | None = None,
        dual: bool = False,
    ) -> dict[str, Any]:
        """给一条主观题作答出建议（不落分）。

        `dual=True` 时走「两模型独立评分 + 分歧仲裁」。未配置够两个模型时
        **显式退化为单评**并在返回里写明（`review.degraded_reason`），
        不静默当双评跑了——否则「双评一直只有一个模型」这件事
        永远不会有人发现。
        """
        from apps.ai import subjective_score as ai_subj
        from apps.audit.services import audit_log

        sr = ScoreResult.objects.for_org(org_id).filter(
            pk=score_result_id).first()
        if sr is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")

        brief = SubjectiveScoreService._brief(org_id, sr)
        if brief["question_type"] not in SubjectiveScoreService.SUBJECTIVE_TYPES:
            return {
                "status": "SKIPPED_NOT_SUBJECTIVE",
                "score_id": sr.id, "ai_suggest": None, "changed": False,
                "state": str(sr.state),
                "error": f"题型 {brief['question_type']} 不是主观题，"
                         f"不需要评分建议",
            }

        if not force and str(sr.state) not in SubjectiveScoreService._ELIGIBLE_STATES:
            return {
                "status": "SKIPPED_FINAL",
                "score_id": sr.id, "ai_suggest": None, "changed": False,
                "state": str(sr.state),
                "error": "该记录已定稿，如需重新建议请显式指定 force",
            }

        # ★ 卷面切图：看不清字的时候，图比文本更可靠（P0.5 已接通精确题块图）
        images: list[str] = []
        try:
            from apps.grading.crop_vision import score_crop_images
            images = score_crop_images(org_id=org_id, score_result=sr)
        except Exception:      # noqa: BLE001
            # 取不到图不是错误：文本仍在，降级为纯文本建议，
            # 由返回里的 `images_used` 让调用方知道这次没看图。
            logger.warning(
                "主观题建议分取切图失败，本次纯文本建议 score_result=%s",
                sr.id, exc_info=True)

        cap = (
            SubjectiveScoreService.MAX_COST_YUAN
            if max_cost_yuan is None else max_cost_yuan
        )
        dual_cfg = (
            SubjectiveScoreService._dual_config(org_id) if dual else None)
        degraded_reason = ""
        if dual and dual_cfg and len(dual_cfg["models"]) >= 2:
            out = SubjectiveScoreService._judge_dual(
                org_id=org_id, operator_id=operator_id, brief=brief,
                images=images, max_cost_yuan=cap, cfg=dual_cfg,
            )
        else:
            out = ai_subj.judge(
                org_id=org_id,
                question_type=brief["question_type"],
                stem=brief["stem"],
                max_score=brief["max_score"],
                score_points=brief["score_points"],
                student_answer=brief["student_answer"],
                images=images,
                course_code=brief["course_code"],
                grade_band=brief["grade_band"],
                score_result_id=sr.id,
                operator_id=operator_id,
                max_cost_yuan=cap,
            )
            if dual:
                # ★ 请求了双评但机构没配够两个模型：如实说明退化，
                #   不假装跑过双评（成本报表会显示只调了一次，两处对不上）。
                degraded_reason = (
                    "未配置双评模型（org.ai_config.grading_dual.models "
                    "需至少 2 个），已退化为单评"
                )

        base = {
            "score_id": sr.id,
            "status": out["status"],
            "ai_suggest": None,
            "changed": False,
            "state": str(sr.state),
            "reason": out.get("reason") or "",
            "error": out.get("error") or "",
            "call_log_id": out.get("call_log_id"),
            "provider": out.get("provider", ""),
            "model": out.get("model", ""),
            "prompt_template": out.get("prompt_template", ""),
            "prompt_version": out.get("prompt_version"),
            "cost_yuan": out.get("cost_yuan") or 0.0,
            "degraded_from": out.get("degraded_from") or [],
            "from_cache": bool(out.get("from_cache")),
            "images_used": len(images),
            "review_mode": "dual" if (dual and not degraded_reason) else "single",
            "review": out.get("review") or (
                {"mode": "single", "degraded_reason": degraded_reason}
                if degraded_reason else {"mode": "single"}
            ),
        }

        if out["status"] in (
            ai_subj.STATUS_FAILED,
            ai_subj.STATUS_UNKNOWN,
            ai_subj.STATUS_UNSURE,
        ):
            # ★ `UNSURE` 必须一起早退：它是**有效结论**（白卷、看不清），
            #   `subs` 自然是空的。以前只拦 FAILED/UNKNOWN，于是 UNSURE
            #   会掉进下面的「全部越界」分支，被重贴成 `UNKNOWN` +
            #   「建议全部不可用（越界或编号不存在）」——白卷被说成
            #   「模型输出越界」，老师根本看不懂。
            return base

        max_of = {
            int(p["no"]): Decimal(str(p["max"] or 0))
            for p in brief["score_points"]
        }
        accepted: list[dict[str, Any]] = []
        invalid: list[dict[str, Any]] = list(out.get("dropped") or [])
        for s in out.get("subs") or []:
            no = int(s["no"])
            raw = s.get("suggest")
            if raw is None:
                # 模型明确说「这一点判不了」——保留成 null，教师看得见
                accepted.append({**s, "max": str(max_of.get(no, 0))})
                continue
            val = Decimal(str(raw))
            if no not in max_of:
                invalid.append({"no": no, "why": "评分点不存在"})
                continue
            if val > max_of[no]:
                # ★ 不截断：超满分是模型错误。悄悄截成满分会让教师
                #   以为「AI 认为这题满分」，而实际模型给的更多。
                invalid.append({
                    "no": no,
                    "why": f"建议 {val} 超过该点满分 {max_of[no]}",
                })
                continue
            accepted.append({**s, "max": str(max_of[no])})

        if not accepted:
            # ★ 走到这里只可能是「模型给了点、但每个都不能用」。
            #   白卷那种「一个点都没给」已被上面的 UNSURE 早退挡掉，
            #   所以这句提示是准确的（不再拿它兜底所有空建议）。
            return {
                **base,
                "status": ai_subj.STATUS_UNKNOWN,
                "error": "模型给出的建议全部不可用（越界或编号不存在）",
            }

        total = sum(
            Decimal(str(s["suggest"])) for s in accepted
            if s.get("suggest") is not None
        )
        payload = {
            "status": (
                ai_subj.STATUS_OK if not invalid else ai_subj.STATUS_PARTIAL
            ),
            "at": timezone.now().isoformat(),
            "provider": out.get("provider", ""),
            "model": out.get("model", ""),
            "call_log_id": out.get("call_log_id"),
            "prompt_version": out.get("prompt_version"),
            "confidence": out.get("confidence"),
            "summary": (out.get("reason") or "")[:200],
            # ★ 总分由各点之和派生，不用模型给的总分
            "total": str(total),
            "max": str(sr.max_score),
            "images_used": len(images),
            "subs": accepted,
            "invalid": invalid,
            #: ★ 单评还是双评、两次总分、分差与阈值、是否仲裁过
            "review": base["review"],
        }

        pts = sr.score_points
        if not isinstance(pts, dict):
            # ★ 模型默认值是 `list`（历史遗留），业务代码一律写字典。
            #   这里必须转成字典，否则 `pts["ai_suggest"]` 会 TypeError。
            pts = {}
        before_brief = _suggest_brief(pts.get(SubjectiveScoreService.SUGGEST_KEY))
        pts[SubjectiveScoreService.SUGGEST_KEY] = payload
        sr.score_points = pts
        sr.save(update_fields=["score_points", "updated_at"])

        audit_log.record(
            A_SCORE_AI_SUGGEST, sr, operator_id,
            before={"ai_suggest": before_brief},
            after={
                "ai_suggest": {
                    "total": payload["total"], "max": payload["max"],
                    "confidence": payload["confidence"],
                    "call_log_id": payload["call_log_id"],
                    "invalid": invalid,
                },
            },
            reason="AI 主观题评分建议（只写建议，不改分）",
        )

        return {**base, "status": payload["status"], "ai_suggest": payload}

    @staticmethod
    def suggest_batch(
        *,
        org_id: int,
        assignment_id: int,
        paper_item_id: int | None = None,
        score_result_ids: list[int] | None = None,
        operator_id: int | None = None,
        limit: int = 20,
        max_cost_yuan: float | None = None,
        dual: bool = False,
    ) -> dict[str, Any]:
        """批量建议（逐条循环，单条失败不影响其他）。"""
        from apps.assignment.models import Assignment
        from apps.paper.models import PaperItem

        paper_id = (
            Assignment.objects.for_org(org_id)
            .filter(pk=assignment_id)
            .values_list("paper_id", flat=True)
            .first()
        )
        if not paper_id:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="作业不存在")

        subj_ids = set(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=paper_id,
                    question__type__in=list(
                        SubjectiveScoreService.SUBJECTIVE_TYPES))
            .values_list("id", flat=True)
        )
        if paper_item_id:
            subj_ids &= {int(paper_item_id)}
        if not subj_ids:
            return {"total": 0, "ok": 0, "failed": 0,
                    "skipped": 0, "items": []}

        qs = (
            ScoreResult.objects.for_org(org_id)
            .filter(
                assignment_id=assignment_id,
                paper_item_id__in=subj_ids,
                state__in=list(SubjectiveScoreService._ELIGIBLE_STATES),
            )
            .order_by("paper_item__seq", "student_id")
        )
        if score_result_ids:
            qs = qs.filter(pk__in=[int(x) for x in score_result_ids])
        ids = list(qs.values_list("id", flat=True)[: max(1, limit)])

        items: list[dict[str, Any]] = []
        ok = failed = skipped = 0
        for sid in ids:
            try:
                r = SubjectiveScoreService.suggest_one(
                    org_id=org_id, score_result_id=sid,
                    operator_id=operator_id, max_cost_yuan=max_cost_yuan,
                    dual=dual,
                )
            except Exception as exc:  # noqa: BLE001
                from apps.common.exceptions import ZfError as _Zf

                if isinstance(exc, _Zf):
                    raise
                logger.exception("批量建议分单条失败 id=%s", sid)
                failed += 1
                items.append({"score_id": sid, "status": "FAILED",
                              "error": f"{type(exc).__name__}: {exc}"[:200]})
                continue
            st = r.get("status")
            if st in ("OK", "PARTIAL"):
                ok += 1
            elif st in ("SKIPPED_FINAL", "SKIPPED_NOT_SUBJECTIVE"):
                skipped += 1
            else:
                failed += 1
            items.append({
                "score_id": sid, "status": st,
                "total": (r.get("ai_suggest") or {}).get("total"),
                "error": r.get("error") or "",
            })

        return {
            "total": len(ids), "ok": ok, "failed": failed,
            "skipped": skipped, "items": items,
        }


def _suggest_brief(sug: Any) -> dict[str, Any] | None:
    """审计里只留建议的摘要，不把整份逐点明细写进审计表。"""
    if not isinstance(sug, dict):
        return None
    return {
        "total": sug.get("total"), "max": sug.get("max"),
        "confidence": sug.get("confidence"),
        "call_log_id": sug.get("call_log_id"),
    }
