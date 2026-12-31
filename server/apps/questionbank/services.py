"""题目、选项、配图、题目关系 · 业务写操作。

★ 分层职责（见 01 文档）：事务边界在这里；禁止解析 request、禁止返回 Response。

★★ 本模块承载「三个不可绕过的保证」中的两条：

    1. **DRAFT 题不可组卷** —— 状态流转只经 `approve()` / `reject()`，
       且 `approve()` 在模型层就拒绝有未确认配图的题。
    2. **配图未确认不可用** —— 配图确认走 `confirm_figure()`，
       三闸门（自动 / 教师 / 抽检）任一通过才置 CONFIRMED。

  ★ 因此本模块**不提供**任何直接改 `status` 或 `review_status` 的接口。
    要改状态，只能走这里的方法，方法内部再调模型层入口。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

from django.db import transaction
from django.utils import timezone

from apps.audit.services import audit_log
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.sanitize import sanitize_html
from apps.questionbank.dedup import (
    classify,
    hamming,
    simhash,
)
from apps.questionbank.models import (
    FIGURE_GATE_PASSED_STATUSES,
    DifficultySource,
    FigureConfirmMethod,
    FigureReviewStatus,
    FigureSrcPath,
    KnowledgeLinkSource,
    Question,
    QuestionBank,
    QuestionBankKind,
    QuestionBankStatus,
    QuestionGroup,
    QuestionGroupKind,
    QuestionImage,
    QuestionKnowledge,
    QuestionOption,
    QuestionRelation,
    QuestionStatus,
    QuestionType,
)
from apps.questionbank.figures import option_attach_point

#: 选项标签顺序（选择题固定 A–D；判断题 A/B）
CHOICE_LABELS = ("A", "B", "C", "D")
BOOL_LABELS = ("A", "B")

#: 题型 → 允许的选项数
#:
#: ★★ `0` 表示**无选项题型**。这类题必须显式登记，否则
#:   `create_question` 会把它们判为「不支持的题型」——
#:   而题库里已经有 226 道填空题，外加简答/计算/作图/论述题，
#:   教师根本无法新建或修改这些题型。
#:
#:   这也是「题型缺失 → 降级 + 提示」与「异常选项数」两条业务规则的落点：
#:   只有先登记允许集合，才谈得上校验。
OPTION_COUNT_BY_TYPE: dict[str, tuple[int, ...]] = {
    QuestionType.SINGLE_CHOICE: (4,),
    QuestionType.MULTIPLE_CHOICE: (4, 5, 6),
    QuestionType.TRUE_FALSE: (2,),
    # ── 无选项题型 ──
    QuestionType.FILL_BLANK: (0,),
    QuestionType.SHORT_ANSWER: (0,),
    QuestionType.ANALYSIS: (0,),
    QuestionType.CALCULATION: (0,),
    QuestionType.DRAWING: (0,),
    QuestionType.ESSAY: (0,),
}

#: 有选项的题型（其余为无选项题型）
OPTION_TYPES: frozenset[str] = frozenset({
    QuestionType.SINGLE_CHOICE,
    QuestionType.MULTIPLE_CHOICE,
    QuestionType.TRUE_FALSE,
})

#: 需写审计的动作（与 `AuditAction` 对齐）
A_QUESTION_APPROVE = "question.approve"
A_QUESTION_DELETE = "question.delete"
A_QUESTION_STATUS = "question.status_change"
A_QUESTION_UPDATE = "question.update"
#: 人工难度打标（`P1-100b`）。
#:
#: ★ 单独一个动作（不复用 `question.update`）：难度**直接影响组卷**
#:   （`usable_for_paper` 按难度档筛选）。教研要能回答
#:   「这个难度是谁、什么时候定的」—— 混在「改了题干」里就看不出来。
A_QUESTION_DIFFICULTY = "question.difficulty_mark"
#: 知识点补标（15 文档 §六）。
#:
#: ★ 单独一个动作：知识点**直接决定学情粒度与个人化练习的精度**，
#:   教研要能追溯「这个标签是谁定的、从哪个改成哪个」。
#:   混进 `question.update` 就看不出来了。
A_QUESTION_KNOWLEDGE = "question.knowledge_mark"
A_FIGURE_CONFIRM = "question_figure.confirm"
A_FIGURE_RECROP = "question_figure.recrop"
A_FIGURE_DETACH = "question_figure.detach"
#: ★ 批量确认单独一个动作：一次操作改了 N 张图的状态，
#:   混进 `question_figure.confirm` 会让「这张图是谁确认的」查出一批
#:   与它无关的记录（批量那次的 target 是批量本身，不是这张图）。
A_FIGURE_BATCH_CONFIRM = "question_figure.batch_confirm"


#: 题库双轨的审计动作码（v2.0）。
#:
#: ★ 四个动作各自独立、不复用 `question.update`：
#:   公共库是**跨机构可见**的资产，谁提交、谁审过、谁下架必须逐条可查，
#:   否则「这道题怎么进公共库的」在争议时无法还原。
A_BANK_SUBMIT = "question_bank.submit"
A_BANK_REVIEW = "question_bank.review"
A_BANK_DOWNLOAD = "question_bank.download"
A_BANK_ARCHIVE = "question_bank.archive"


def _assert_review_scope(operator, question) -> None:
    """审核归属断言（决策 D3：机构管理员只审本校提交的题）。

    ★ 为什么放在 service 而不只在视图：三个入口（单道审核 / 批量审核 /
      下架）都要这一条。写在视图层就是三份，迟早有一份漏掉 ——
      而漏掉的那份会**静默放行**，且用同一个测试账号永远测不出来
      （那个账号只有本校数据，跨校那条分支一次都走不到）。
    """
    from apps.common.scoping import in_review_scope

    if not in_review_scope(operator, question):
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN,
            detail="只能审核本校提交的公共题；跨校审核需系统管理员",
            extra={"question_id": getattr(question, "pk", None)},
        )


class QuestionBankService:
    """题库（私有库 / 公共库）的读写。

    ★★ 三条不变量，全部在这里兜住：

      1. **`question.bank.org_id` 必须等于 `question.org_id`**
         ——否则「本机构私有题挂到别人机构的库」会让 `for_org` 的
         收口判据失效（库归属与题目归属分叉时，取数按哪个都对不上）。
      2. **公共库的 `org_id` 必须是平台机构行**（`OrgType.PLATFORM`）
         ——否则公共题会落进某所学校的库，变成那所学校独占。
      3. **每机构恰有一个私有默认库**（`is_default=True`），DB 层部分唯一索引兜底。
    """

    #: 默认私有库名称。★ 不用课程名：一期的存量题跨多门课，
    #:   按课程拆库会导致「同一道题属于哪个库」在迁移时无解。
    DEFAULT_PRIVATE_NAME = "默认题库"
    PUBLIC_BANK_NAME = "知否公共题库"
    PUBLIC_BANK_DESC = (
        "平台审核通过后对外开放的题目。各机构按需下载到本校私有库后使用，"
        "下载得到的是副本，公共库的后续修订不会自动同步。"
    )

    # ── 读 ──
    @staticmethod
    def private_banks(org_id: int):
        """本机构全部私有库（含非默认库）。"""
        return QuestionBank.objects.for_org(org_id).filter(
            kind=QuestionBankKind.PRIVATE
        )

    @staticmethod
    def default_private_bank(org_id: int) -> QuestionBank | None:
        """本机构的默认私有库，不存在返回 None（**只读，不创建**）。"""
        return (
            QuestionBank.objects.for_org(org_id)
            .filter(kind=QuestionBankKind.PRIVATE, is_default=True)
            .first()
        )

    @staticmethod
    def public_bank() -> QuestionBank | None:
        """平台公共库，不存在返回 None（只读）。"""
        return (
            QuestionBank.objects.filter(
                kind=QuestionBankKind.PUBLIC, status=QuestionBankStatus.ACTIVE
            )
            .order_by("id")
            .first()
        )

    # ── 建（幂等）──
    @staticmethod
    @transaction.atomic
    def ensure_default_private(
        org_id: int, *, created_by_id: int | None = None
    ) -> QuestionBank:
        """确保本机构有默认私有库并返回它（幂等，可并发）。

        ★ 幂等键是 `(org, kind=PRIVATE, is_default=True)` 而不是名称：
          名称将来允许机构自己改（「机械组题库」），拿名称当键会一次改名多个库。

        ★★ 并发下的正确性：两个请求同时发现「没有默认库」会同时 INSERT，
          其中一个撞部分唯一索引 `uq_question_bank_default_private`。
          这里捕获 IntegrityError 后**重查一次**返回，而不是抛给用户——
          这个竞态对调用方应当是不可见的。
        """
        from django.db import IntegrityError

        bank = QuestionBankService.default_private_bank(org_id)
        if bank is not None:
            return bank

        # 有私有库但没标默认（历史/手工建的行）→ 就地提升，不再建新库，
        # 否则题库里同样的题会被拆到两个库里。
        legacy = (
            QuestionBank.objects.for_org(org_id)
            .filter(kind=QuestionBankKind.PRIVATE)
            .order_by("id")
            .first()
        )
        if legacy is not None:
            legacy.is_default = True
            legacy.save(update_fields=["is_default", "updated_at"])
            return legacy

        try:
            return QuestionBank.objects.create(
                org_id=org_id,
                kind=QuestionBankKind.PRIVATE,
                name=QuestionBankService.DEFAULT_PRIVATE_NAME,
                description="存量题目与新建题目的默认归属库",
                is_default=True,
                created_by_id=created_by_id,
            )
        except IntegrityError:
            bank = QuestionBankService.default_private_bank(org_id)
            if bank is None:
                raise
            return bank

    @staticmethod
    @transaction.atomic
    def ensure_public_bank(*, created_by_id: int | None = None) -> QuestionBank:
        """确保平台公共库存在并返回它（幂等）。"""
        from apps.org.services import OrgService

        bank = QuestionBankService.public_bank()
        if bank is not None:
            platform_org = OrgService.get_platform_org()
            if platform_org is not None and bank.org_id != platform_org.id:
                # 不自动搬库：搬库要连带搬 1946 道题的 org_id，属于数据决策。
                raise ZfError(
                    ErrorCode.QUESTION_BANK_INVALID,
                    detail=(
                        f"公共库 #{bank.id} 挂在机构 {bank.org_id}，"
                        f"但平台机构行是 {platform_org.id}；请先修数据"
                    ),
                )
            return bank

        platform_org = OrgService.ensure_platform_org()
        return QuestionBank.objects.create(
            org_id=platform_org.id,
            kind=QuestionBankKind.PUBLIC,
            name=QuestionBankService.PUBLIC_BANK_NAME,
            description=QuestionBankService.PUBLIC_BANK_DESC,
            created_by_id=created_by_id,
        )

    # ── 校验 ──
    @staticmethod
    def require_private_bank(org_id: int, bank_id: int | None = None) -> QuestionBank:
        """取本机构的一个私有库用于落库。

        `bank_id=None` → 默认私有库（不存在则创建）。
        `bank_id` 指定时**必须**属于本机构且是私有库——这是防止
        「传别人的 bank_id 把题挂到别人库」的唯一一道闸。
        """
        if not bank_id:
            return QuestionBankService.ensure_default_private(org_id)
        bank = QuestionBank.objects.for_org(org_id).filter(pk=bank_id).first()
        if bank is None:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID,
                detail=f"题库 #{bank_id} 不存在或不属于本机构",
            )
        if bank.kind != QuestionBankKind.PRIVATE:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID,
                detail="公共库不能作为新建题目的落库目标，请先下载到私有库",
            )
        if bank.status != QuestionBankStatus.ACTIVE:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID,
                detail=f"题库「{bank.name}」已归档，不能新增题目",
            )
        return bank


    # ── 提交到公共库（U13）──
    @staticmethod
    @transaction.atomic
    def submit_to_public(
        *,
        org_id: int,
        question_id: int,
        operator,
        note: str = "",
        drop_figures: bool = False,
    ) -> dict[str, Any]:
        """把本机构的一道私有题**复制**到平台公共库，置 `PENDING_REVIEW`。

        ═══════════════════════════════════════════════════════════
         为什么是「复制」而不是「移动」
        ═══════════════════════════════════════════════════════════

        移动会让这道题从本校题库消失。而它可能已经进了本校的试卷
        （`PaperItem` 只存快照，但题库列表里没了、学情统计也跟着少一道），
        老师第二天会以为题丢了。

        复制之后，本校的题不受任何影响；公共库里多一份待审副本。
        两份从此**各走各的**：平台改公共那份不影响本校原件，
        本校改原件也不影响公共那份。这正是 §3.3 的「不自动同步」。

        ═══════════════════════════════════════════════════════════
         复制什么 / 不复制什么（每一条都有代价，必须写清楚）
        ═══════════════════════════════════════════════════════════

        复制：题干 / 选项 / 答案 / 解析 / 难度 / 题型 / 来源类型
        不复制，但**记下来源**（`source_ref`）：

          · **知识点** —— `question_knowledge.knowledge_node_id` 指向
            来源机构的知识树。公共题上挂别人机构的知识点，对下载方
            毫无意义（他的知识点 id 完全不同），挂了还会让
            `kp_gap` / 知识体系页的计数把公共题算进本校覆盖度。
            → 记 `source_node_codes`（只作前端「原题对应哪些知识点」的提示）。
              ★ 2026-11-22 批次 B 起**不再按 code 自动映射**：课程按人归属后
                同一个 code 在每位教师树里各有一份，按 code 查会静默挂到
                别人树上（不报错）。现在由下载方显式传 `node_ids` 手动绑定。

          · **配图** —— `question_image.asset` 指向 `media.Asset`，
            而 Asset 是按机构授权的（签名 URL 按 org 签发）。
            跨机构引用别人的 Asset 等于绕过媒体授权。
            → **默认连同图片一起复制**（B4·方案三）：字节复制成平台机构
              自己的一份 asset，公共题上挂 `question_image`，
              `ref_count` 从 0 起算。源机构的图怎么处置都影响不到公共库。
              只收**已确认**的图（未确认的带过去，下载方会被配图门禁拦住
              且查不出原因）；`drop_figures=True` 时仍可丢弃并记
              `dropped_figures` —— 那是「这题的图我不方便共享」的逃生门。

          · **题组** —— 材料题的题干在 `QuestionGroup` 上（也是机构资产）。
            小题单独进公共库会变成「没有材料的小题」。
            → 题组内的小题一律拒绝提交。

          · **作答统计** —— `answer_count` / `correct_rate` 是本校的实测数据，
            带进公共库会污染「这道题在全平台有多难」的统计。

        ★★ 状态口径：`DRAFT` / `APPROVED` / `PENDING_REVIEW` 都可以提交
          （计划 U13 原文是 `DRAFT → PENDING_REVIEW`）。因为公共库的可见性
          要求 `APPROVED`，提交后进的是**平台审核队列**，未审不可见——
          不存在「把本校草稿泄漏出去」的路径。

        ★ 幂等：同一道私有题已有 `PENDING_REVIEW` / `APPROVED` 的公共副本时
          直接 409（附已有副本 id）。否则老师连点两次会在审核队列里
          出现两道一模一样的题，而那正是 R7（审核靠人）最怕的负担。
        """
        from apps.common.permissions import is_school_admin, is_system_admin
        from apps.org.services import OrgService

        src = QuestionService._must_get(org_id, question_id)

        # ── 权限：本人的题，或本机构管理员（平台管理员不限 ──
        if not (
            is_system_admin(operator)
            or is_school_admin(operator)
            or src.created_by_id == getattr(operator, "pk", None)
        ):
            raise ZfError(
                ErrorCode.AUTH_FORBIDDEN,
                detail="只能提交自己创建的题目；提交别人的题请让机构管理员操作",
            )

        if src.status in (QuestionStatus.REJECTED, QuestionStatus.ARCHIVED):
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail=(
                    f"该题当前是「{src.get_status_display() if hasattr(src, 'get_status_display') else src.status}」，"
                    f"不能提交到公共库；请先修改后重新提交审核"
                ),
            )
        if src.group_id:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail="材料题的小题不能单独提交，请提交整组（暂不支持）",
            )

        figures = list(
            src.images.filter(deleted_at__isnull=True)
            .order_by("seq_in_question", "id")
        )
        n_fig = len(figures)
        #: 带图进公共库（B4·方案三）。`drop_figures=True` 时走老的「丢弃」路径。
        share_figures = n_fig > 0 and not drop_figures
        if share_figures:
            # ★ 只带**已确认**的图。
            #
            #   未确认（PENDING）/ 判为非配图（DELETED）的图带过去，等于把一道
            #   「配图待定」的题塞进公共库。下载方那边 `usable_for_paper()` 的
            #   配图门禁会把它拦在组卷池外 —— 而那时没人知道原因是
            #   「上游那所学校没确认」，而不是「我们学校的问题」。
            #
            #   ★ 也不能替它确认：`attach_figure()` 的契约是「新挂的图必须人工确认」，
            #     机器替人确认一遍等于把门禁的意义取消掉。
            bad = [
                f for f in figures
                if f.review_status not in FIGURE_GATE_PASSED_STATUSES
            ]
            if bad:
                raise ZfError(
                    ErrorCode.QUESTION_BANK_INVALID_STATE,
                    detail=(
                        f"该题有 {n_fig} 张配图，其中 {len(bad)} 张还没确认。"
                        f"公共库只收已确认的配图——请先确认这些图"
                        f"（或传 drop_figures=true 不带配图提交）"
                    ),
                    extra={
                        "figure_count": n_fig,
                        "unconfirmed_count": len(bad),
                        "unconfirmed_image_ids": [f.id for f in bad][:20],
                    },
                )

        bank = QuestionBankService.ensure_public_bank(created_by_id=operator.pk)
        platform_org = OrgService.require_platform_org()

        # ── 幂等：已经有在审或已入库的公共副本 ──
        existing = (
            Question.objects.all_orgs()
            .filter(
                bank__kind=QuestionBankKind.PUBLIC,
                source_ref__submitted_from_question_id=src.id,
                status__in=[QuestionStatus.PENDING_REVIEW, QuestionStatus.APPROVED],
            )
            .order_by("id")
            .first()
        )
        if existing is not None:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail=(
                    f"这道题已经提交过（公共题 #{existing.id}，"
                    f"状态 {existing.status}），请勿重复提交"
                ),
                extra={"public_question_id": existing.id, "status": existing.status},
            )

        node_codes = list(
            QuestionKnowledge.objects.for_org(org_id)
            .filter(question_id=src.id)
            .select_related("knowledge_node")
            .values_list("knowledge_node__code", flat=True)
        )

        now = timezone.now()
        source_ref = {
            "submitted_from_question_id": src.id,
            "submitted_from_org_id": org_id,
            "submitted_from_uuid": str(src.uuid),
            "submitted_at": now.isoformat(),
            "submitted_by": getattr(operator, "pk", None),
            "submit_note": (note or "").strip(),
            # ★ 下载方靠这两项重建知识点与「这题本来有图」的提示
            "source_node_codes": [c for c in node_codes if c],
            # `shared_figures` = 真的带过去的图数；`dropped_figures` = 明确丢弃的。
            # 两个字段同时存在而不是一个：`0` 分不清「本来没图」与「有图但丢了」。
            "shared_figures": n_fig if share_figures else 0,
            "dropped_figures": n_fig if (n_fig and drop_figures) else 0,
        }

        pub = Question.objects.create(
            org_id=platform_org.id,
            bank_id=bank.id,
            # ★ 保留来源课程/任务：它是**出处**，用于在公共库里显示
            #   「来源：机械基础 / 任务三」。下载时按 code 映射到本机构。
            course_id=src.course_id,
            subject=src.subject,
            grade_band=src.grade_band,
            task_id=src.task_id,
            chapter_raw=src.chapter_raw,
            group_id=None,
            group_seq=0,
            type=src.type,
            stem_html=src.stem_html,
            stem_text=src.stem_text,
            stem_hash=src.stem_hash,
            simhash=src.simhash,
            # ★ 先置空，图复制完再 `sync_figure_counters()` 对齐：
            #   这两个字段是反规范化缓存，手写数字迟早与配图表漂移，
            #   而漂移的表现是「列表说有图、点开没图」这种查不出原因的错。
            has_figure=False,
            figure_count=0,
            answer=src.answer,
            answer_text=src.answer_text,
            explanation_html=src.explanation_html,
            explanation_text=src.explanation_text,
            difficulty_manual=src.difficulty_manual,
            difficulty_ai=src.difficulty_ai,
            difficulty_effective=src.difficulty_effective,
            difficulty_source=src.difficulty_source,
            difficulty_band=src.difficulty_band,
            cognitive_level=src.cognitive_level,
            # ★ 统计不带：见 docstring
            answer_count=0,
            correct_rate=None,
            source_type=src.source_type,
            source_ref=source_ref,
            status=QuestionStatus.PENDING_REVIEW,
            created_by_id=getattr(operator, "pk", None),
        )

        for opt in src.options.all().order_by("sort_order", "label"):
            QuestionOption.objects.create(
                org_id=platform_org.id,
                question=pub,
                label=opt.label,
                content_html=opt.content_html,
                content_text=opt.content_text,
                sort_order=opt.sort_order,
                is_correct=opt.is_correct,
                error_reason=opt.error_reason,
                # ★ `QuestionOption.image_asset` 是 B2 那个死字段，一律不带。
                #   ★★ F3 的「选项就是图」走的是 `QuestionImage.attach_point`
                #   （`OPTION_A`~`OPTION_D`），在下面连图一起复制 —— 两条路
                #   不是一回事：`image_asset` 是本机构资产指针，`QuestionImage`
                #   才是配图与门禁的唯一真源。
                image_asset=None,
            )

        # ── 带图：逐张复制到平台机构（B4·方案三）──
        #
        # ★ 物理复制，不是共享 asset 行：公共库的图必须归平台机构所有，
        #   否则源学校清理一次媒体库，公共库里所有下载过这道题的学校全裂。
        copied = 0
        if share_figures:
            for f in figures:
                QuestionService._copy_figure_across_orgs(
                    src_img=f,
                    target_org_id=platform_org.id,
                    target_question=pub,
                    created_by_id=getattr(operator, "pk", None),
                    # ★ 源图已确认（上面的门禁保证），公共副本直接 CONFIRMED：
                    #   平台审核员审的是「这道题该不该进公共库」，
                    #   让他再逐张点 4 次「这张图对不对」是把同一件事做两遍。
                    review_status=FigureReviewStatus.CONFIRMED,
                    confirm_method=FigureConfirmMethod.IMPORT,
                )
                copied += 1
            pub.sync_figure_counters(save=True)

        audit_log.record(
            A_BANK_SUBMIT,
            pub,
            getattr(operator, "pk", None),
            org_id=org_id,
            before={"source_question_id": src.id, "source_status": src.status},
            after={
                "public_question_id": pub.id,
                "public_status": pub.status,
                "shared_figures": copied,
                "dropped_figures": source_ref["dropped_figures"],
                "node_codes": source_ref["source_node_codes"][:20],
            },
            reason=(note or "").strip() or "提交到公共库",
        )

        return {
            "public_question_id": pub.id,
            "status": pub.status,
            "submitted_at": now.isoformat(),
            "shared_figures": copied,
            "dropped_figures": source_ref["dropped_figures"],
            "node_codes": source_ref["source_node_codes"],
        }


    # ── 平台审核队列（U14）──
    @staticmethod
    def public_questions():
        """公共库题目（**仅平台管理员**可走这条路读全量）。

        ★ 不用 `for_org()`：那会按 `status=APPROVED` 过滤掉待审的，
          而审核队列要的正是待审的那些。
          ★ 权限由视图层 `IsSystemAdmin` 兜住，这里不重复判。
        """
        return Question.objects.all_orgs().filter(
            bank__kind=QuestionBankKind.PUBLIC
        )

    @staticmethod
    def my_shares_qs(*, user):
        """「我的共享」：我（或本机构）提交到公共库的题，含已审完的。

        ★★ 为什么教师只看到**自己提交的**、管理员看到本机构全部：

          教师关心的是「我那道题审到哪一步了」；管理员要回答家长/同事的
          「我们学校交上去的题有没有被用上」。把小圈子放大到全校会让
          教师看到同事被驳回的理由 —— 那是同事之间的对话，不该由系统广播。

        ★ 返回的是**公共库那份副本**（`org_id` 是平台机构），不是本校原件：
          状态、驳回理由都挂在副本上。前端要显示题干时，只需 `stem_text`
          预览；点进详情走公共详情端点（已审核的教师可读）。
        """
        from apps.common.permissions import is_school_admin, is_system_admin

        qs = QuestionBankService.public_questions()
        if is_system_admin(user) and not getattr(user, "org_id", None):
            # 系统管理员没有机构，这里对他就是「平台全部提交」
            return qs
        org_id = getattr(user, "org_id", None)
        if not org_id:
            return qs.none()
        qs = qs.filter(source_ref__submitted_from_org_id=org_id)
        if not is_school_admin(user):
            qs = qs.filter(source_ref__submitted_by=getattr(user, "pk", None))
        return qs

    @staticmethod
    def my_shares(
        *, user, statuses: list[str] | None = None, limit: int = 200,
    ) -> list[dict[str, Any]]:
        """「我的共享」列表行。按提交时间**倒序**（最新在上的个人流水）。

        ★ 默认最多 200 条：这是「我交过的题」不是「全库检索」，
          一个教师一学期提交上百道已经很多。真要翻更多，走公共库 Tab。
        """
        qs = QuestionBankService.my_shares_qs(user=user)
        if statuses:
            qs = qs.filter(status__in=statuses)
        qs = (
            qs.select_related("course", "task")
            .order_by("-created_at", "-id")[:max(1, min(limit, 500))]
        )

        now = timezone.now()
        rows: list[dict[str, Any]] = []
        for q in qs:
            ref = q.source_ref or {}
            submitted_at = ref.get("submitted_at")
            waited = None
            if q.created_at:
                waited = round((now - q.created_at).total_seconds() / 3600, 1)
            rows.append({
                "id": q.id,
                "stem_preview": (q.stem_text or "")[:120],
                "type": q.type,
                "status": q.status,
                "status_label": q.get_status_display(),
                "course_name": q.course.name if q.course_id else "",
                "task_name": q.task.name if q.task_id else "",
                "submitted_at": submitted_at or (
                    q.created_at.isoformat() if q.created_at else None),
                "reviewed_at": (
                    q.reviewed_at.isoformat() if q.reviewed_at else None),
                # ★ 驳回理由是教师收到的**唯一**反馈，必须原样返回。
                #   它存在 `source_ref` 里（`Question.reject()` 写的），
                #   不是独立列 —— 这里读不到就等于「不告诉你为什么」。
                "reject_reason": ref.get("reject_reason", ""),
                "waiting_hours": waited,
                "submit_note": ref.get("submit_note", ""),
                "node_codes": ref.get("source_node_codes") or [],
                "shared_figures": ref.get("shared_figures") or 0,
                "dropped_figures": ref.get("dropped_figures") or 0,
                "source_question_id": ref.get("submitted_from_question_id"),
            })
        return rows

    @staticmethod
    def review_queue(
        *,
        statuses: list[str] | None = None,
        keyword: str = "",
        submitting_org_id: int | None = None,
        after_id: int | None = None,
    ):
        """审核队列。

        ★ 默认只看 **PENDING_REVIEW**，按 `created_at` **升序**（FIFO）。
          倒序会让最早提交的题永远排在最后 —— R7 说的「提交堆积」
          就是这样形成的：新提交的总在最上面，旧的一直没人看。
        """
        qs = QuestionBankService.public_questions()
        qs = qs.filter(status__in=statuses or [QuestionStatus.PENDING_REVIEW])
        if keyword:
            qs = qs.filter(stem_text__icontains=keyword.strip())
        if submitting_org_id:
            qs = qs.filter(
                source_ref__submitted_from_org_id=submitting_org_id
            )
        if after_id is not None:
            qs = qs.filter(id__gt=after_id)
        return qs.select_related("course", "task", "created_by").order_by("created_at")

    @staticmethod
    def review_queue_stats(submitting_org_id: int | None = None) -> dict[str, int]:
        """队列状态分布（审核工作台首页数字）。

        ★ 一个 `aggregate` 出全部，与 `mark_progress` 同思路：
          分成多次查会在「刚审完一道」的瞬间出现「待审 5 + 已过 8 ≠ 总数 12」。

        ★ `submitting_org_id` 必须与列表**同一个参数**（V-173 同族）：
          列表按本机构收窄、数字按全局算，界面就会出现
          「待审 3」而列表里一道都没有 —— 这正是「统计与列表不同源」的经典形态。
        """
        from django.db.models import Count, Q as _Q

        qs = QuestionBankService.public_questions()
        if submitting_org_id is not None:
            qs = qs.filter(source_ref__submitted_from_org_id=submitting_org_id)
        agg = qs.aggregate(
            pending=Count("id", filter=_Q(status=QuestionStatus.PENDING_REVIEW)),
            approved=Count("id", filter=_Q(status=QuestionStatus.APPROVED)),
            rejected=Count("id", filter=_Q(status=QuestionStatus.REJECTED)),
            archived=Count("id", filter=_Q(status=QuestionStatus.ARCHIVED)),
            total=Count("id"),
        )
        return {k: int(v or 0) for k, v in agg.items()}

    @staticmethod
    @transaction.atomic
    def review_public(
        *,
        question_id: int,
        action: str,
        operator,
        reason: str = "",
    ) -> dict[str, Any]:
        """审核单道公共题：`APPROVE` / `REJECT`。

        约束：
          - 只有 `PENDING_REVIEW` 能审（重复审会撞状态机，必须显式拒绝）
          - **驳回必须填理由**（`QUESTION_BANK.REASON_REQUIRED`）：
            老师收到的唯一反馈就是这条理由，空理由等于「不告诉你为什么」
          - 通过走模型层 `approve()`（它会再查一次配图门禁）
        """
        act = (action or "").upper()
        if act not in ("APPROVE", "REJECT"):
            raise ValidationFailed(detail="action 只支持 APPROVE / REJECT")
        if act == "REJECT" and not (reason or "").strip():
            raise ZfError(
                ErrorCode.QUESTION_BANK_REASON_REQUIRED,
                detail="驳回必须填写理由，老师靠它知道要改什么",
            )

        q = QuestionService._must_get_public(question_id)
        _assert_review_scope(operator, q)
        if q.status != QuestionStatus.PENDING_REVIEW:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail=(
                    f"公共题 #{q.id} 当前状态是 {q.status}，只有 PENDING_REVIEW 可以审核；"
                    f"如需重新审核请先撤回为待审"
                ),
                extra={"status": q.status},
            )

        before = {"status": q.status}
        if act == "APPROVE":
            q.approve(user=operator)
        else:
            q.reject(user=operator, reason=reason.strip())

        audit_log.record(
            A_BANK_REVIEW,
            q,
            getattr(operator, "pk", None),
            org_id=q.org_id,
            before=before,
            after={"status": q.status, "reason": (reason or "").strip()},
            reason=(reason or "").strip() or ("通过公共题审核" if act == "APPROVE" else "驳回公共题"),
        )
        return {"id": q.id, "status": q.status}

    @staticmethod
    @transaction.atomic
    def batch_review_public(
        *,
        question_ids: list[int],
        action: str,
        operator,
        reason: str = "",
    ) -> dict[str, Any]:
        """批量审核。

        ★ 逐条审、**不整体失败**：中间有一道状态已经变了（别人刚审过），
          不该让整批回滚 —— 那样审核员会以为「点了没反应」。
          返回 `done` / `skipped` 两份清单，让界面如实显示。

        ★ 上限 50：一次审几百道等于「批量通过」，
          而审核的价值就在于逐条看。上限是个减速带，不是技术限制。
        """
        ids = [int(i) for i in (question_ids or [])]
        if not ids:
            raise ValidationFailed(detail="question_ids 不能为空")
        if len(ids) > 50:
            raise ValidationFailed(detail="一次最多审核 50 道，请分批处理")
        act = (action or "").upper()
        if act not in ("APPROVE", "REJECT"):
            raise ValidationFailed(detail="action 只支持 APPROVE / REJECT")
        if act == "REJECT" and not (reason or "").strip():
            raise ZfError(
                ErrorCode.QUESTION_BANK_REASON_REQUIRED,
                detail="批量驳回必须填写理由",
            )

        done: list[int] = []
        skipped: list[dict[str, Any]] = []
        for qid in ids:
            q = (
                Question.objects.all_orgs()
                .filter(pk=qid, bank__kind=QuestionBankKind.PUBLIC)
                .first()
            )
            if q is None:
                skipped.append({"id": qid, "why": "NOT_PUBLIC"})
                continue
            # ★ 别校的题在批量里**跳过**而不是整体 403：
            #   整批失败会让审核员以为「点了没反应」，而他真正该知道的是
            #   「这几道不归你审，其余已经处理完了」。
            from apps.common.scoping import in_review_scope

            if not in_review_scope(operator, q):
                skipped.append({"id": qid, "why": "OTHER_ORG"})
                continue
            if q.status != QuestionStatus.PENDING_REVIEW:
                skipped.append({"id": qid, "why": q.status})
                continue
            before = {"status": q.status}
            if act == "APPROVE":
                q.approve(user=operator)
            else:
                q.reject(user=operator, reason=reason.strip())
            audit_log.record(
                A_BANK_REVIEW, q, getattr(operator, "pk", None),
                org_id=q.org_id, before=before, after={"status": q.status},
                reason=(reason or "").strip() or "批量审核",
            )
            done.append(qid)

        return {"done": done, "skipped": skipped, "action": act}

    @staticmethod
    @transaction.atomic
    def archive_public(*, question_id: int, operator, reason: str = "") -> dict[str, Any]:
        """下架公共题（`APPROVED → ARCHIVED`）。

        ★★ 下架是**立即生效**的可见性变化：`for_org()` 只放行 `APPROVED`，
          所以一置 `ARCHIVED`，其它机构立刻看不见它。
        ★ 已经下载出去的副本**不受影响**（决策 3 的复制语义）——
          这正是「不自动同步」的代价，也是它必须被写进产品说明的原因：
          下架的意思是「不再对外提供」，不是「召回所有人手里的副本」。
        """
        q = QuestionService._must_get_public(question_id)
        _assert_review_scope(operator, q)
        if q.status != QuestionStatus.APPROVED:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail=(
                    f"只有已通过（APPROVED）的公共题可以下架，"
                    f"当前是 {q.status}"
                ),
                extra={"status": q.status},
            )
        before = {"status": q.status}
        q.status = QuestionStatus.ARCHIVED
        q.save(update_fields=["status", "updated_at"])
        audit_log.record(
            A_BANK_ARCHIVE, q, getattr(operator, "pk", None),
            org_id=q.org_id, before=before, after={"status": q.status},
            reason=(reason or "").strip() or "下架公共题",
        )
        return {"id": q.id, "status": q.status}


    # ── 下载到私有库（U15）──
    @staticmethod
    @transaction.atomic
    def download_public(
        *,
        org_id: int,
        question_id: int,
        operator,
        course_id: int,
        task_id: int | None = None,
        bank_id: int | None = None,
        node_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """把一道公共题**复制**成本机构的私有草稿。

        ═══════════════════════════════════════════════════════════
         这里是整个双轨里最容易做错的一处
        ═══════════════════════════════════════════════════════════

        公共题的 `course` / `task` 指向的是**来源机构**的知识树。
        直接照抄 `course_id` 会让新副本挂在一个别的机构的课程上：
          · 本机构的组卷按课程/任务取题，永远抽不到它（看起来像"下载失败了"）
          · `course` 外键跨机构 = 一个真实的越权引用
        → 所以**目标课程必须由下载方指定**，并且校验它属于本机构。

        知识点同理：`question_knowledge` 存的是节点 id，跨机构无意义。
        公开题在提交时把来源节点的 **code** 记进了
        `source_ref["source_node_codes"]`，但那只是**给老师看的对照提示**。
        绑定关系由调用方传 `node_ids` 显式指定（2026-11-22 批次 B 改口径）：
          · 传了 → 校验「都属于本机构 + 都属于所选课程」，任一不符整笔拒绝
            （绑一半会让老师以为都绑好了），然后建关联 `source=IMPORT`
          · 不传 → 允许下载，返回 `needs_knowledge_binding=True`；
            这类题**不进组卷池**，首页出「待绑定知识点」卡片
          · `source_ref` 里未传的 code 不会自动猜 —— 一个人一棵树之后，
            同一个 code 命中谁家的节点都是「合法的错」，且不报错

        ★ 为什么不静默丢弃未映射的知识点：知识点决定学情与个性化练习，
          静默丢会让「这道题怎么不参与学情」变成一个查不出来的问题。

        ★★ 覆盖面：**配图连同图片字节一起复制**（B4·方案三）。
          公共题的每张 `question_image` 都在这里复制一份本机构自己的
          asset（物理拷贝，不共享公共库的对象），并挂到新题上。
          复制过来的图直接是 `CONFIRMED` / `confirm_method=IMPORT`：
          它在上游已被确认、这道题也过了平台审，让本校老师再逐张点 4 次
          「这张图对不对」是把同一件事做两遍。
          ★ `confirmed_by` 置空 —— 平台上没有人替本校做过这个确认动作，
            填一个名字会让「图不对该找谁」指向一个无关的人。

          `source_ref["dropped_figures"] > 0` 表示来源题提交时就没带图，
          返回里带 `lost_figures`；单张图拷贝失败时返回里带
          `missing_figures`（含 image_id 与原因），题目照常落库 ——
          老师至少拿到题干，补一张图只要几十秒，整笔失败则什么都没有。

        ★ 幂等：同一机构同一个人对同一道公共题只保留一份副本
          （重复下载返回 409 + 已有副本 id）。理由：副本是「引用」，
          重复下载只会让题库里出现一堆一模一样的题，
          而 §3.3 的漂移提示也会变成「三条一样的角标」。
          ★ 为什么按 `created_by` 而不只按 org：教师的可见范围是
            「自己创建的 + 学校公共的」，别人下载的副本他看不见 ——
            按 org 唯一会让他「明明下载过却找不到」。
        """
        from apps.knowledge.models import Course, KnowledgeNode, Task

        src = QuestionService._must_get_public(question_id)
        if src.status != QuestionStatus.APPROVED:
            raise ZfError(
                ErrorCode.QUESTION_BANK_SOURCE_UNAVAILABLE,
                detail=(
                    f"公共题 #{src.id} 当前状态是 {src.status}，"
                    f"只有已通过（APPROVED）的题可以下载"
                ),
                extra={"status": src.status},
            )
        if src.bank_id is None or src.bank is None:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID,
                detail="该题的题库归属异常（bank 为空），无法下载",
            )

        # ── 目标课程必须属于本机构 ──
        course = Course.objects.for_org(org_id).filter(pk=course_id).first()
        if course is None:
            raise ValidationFailed(
                detail=f"目标课程 #{course_id} 不存在或不属于本机构"
            )
        task = None
        if task_id:
            task = Task.objects.for_org(org_id).filter(
                pk=task_id, course_id=course.id).first()
            if task is None:
                raise ValidationFailed(
                    detail=f"任务 #{task_id} 不存在、不属于本机构，或不属于所选课程"
                )

        operator_id = getattr(operator, "pk", None)
        bank = QuestionBankService.require_private_bank(org_id, bank_id)

        # ── 幂等：同一人同一来源只留一份 ──
        dup = (
            Question.objects.for_org(org_id)
            .private_only()
            .filter(source_question_id=src.id, created_by_id=operator_id)
            .order_by("id")
            .first()
        )
        if dup is not None:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail=(
                    f"你已经下载过这道题（本地副本 #{dup.id}），"
                    f"如需重新下载请先删除原副本"
                ),
                extra={"existing_question_id": dup.id},
            )

        source_version = (
            src.updated_at.isoformat() if src.updated_at else ""
        )
        new_q = Question.objects.create(
            org_id=org_id,
            bank_id=bank.id,
            course_id=course.id,
            subject=course.code,
            grade_band=course.grade_band,
            task_id=task.id if task else None,
            chapter_raw=src.chapter_raw,
            group_id=None,
            group_seq=0,
            type=src.type,
            stem_html=src.stem_html,
            stem_text=src.stem_text,
            stem_hash=src.stem_hash,
            simhash=src.simhash,
            has_figure=False,
            figure_count=0,
            answer=src.answer,
            answer_text=src.answer_text,
            explanation_html=src.explanation_html,
            explanation_text=src.explanation_text,
            difficulty_manual=src.difficulty_manual,
            difficulty_ai=src.difficulty_ai,
            difficulty_effective=src.difficulty_effective,
            difficulty_source=src.difficulty_source,
            difficulty_band=src.difficulty_band,
            # ★ 认知层级跟着题目走（它描述的是这道题在考什么，
            #   不是机构资产，复制/下载都不该丢）
            cognitive_level=src.cognitive_level,
            answer_count=0,
            correct_rate=None,
            source_type=src.source_type,
            source_ref={
                "downloaded_from_public": src.id,
                "downloaded_from_public_uuid": str(src.uuid),
                "downloaded_at": timezone.now().isoformat(),
                "downloaded_by": operator_id,
            },
            # ★★ 下载后必须是 DRAFT：公共题过了平台的审，不等于过了
            #    本校的审。本校老师要看过、确认适用本课程才能组卷——
            #    否则「下载」就等于「绕过本校审核直接进试卷」。
            status=QuestionStatus.DRAFT,
            created_by_id=operator_id,
            # ★ 追溯字段（§3.3）：来源题 + 下载时的版本
            source_question_id=src.id,
            source_version=source_version,
        )

        for opt in src.options.all().order_by("sort_order", "label"):
            QuestionOption.objects.create(
                org_id=org_id,
                question=new_q,
                label=opt.label,
                content_html=opt.content_html,
                content_text=opt.content_text,
                sort_order=opt.sort_order,
                is_correct=opt.is_correct,
                error_reason=opt.error_reason,
                # ★ `image_asset` 是 B2 那个死字段，一律不带；
                #   F3 的选项图走 `QuestionImage.attach_point`，在下面连图复制。
                image_asset=None,
            )

        # ── 带图：逐张复制成本机构自己的 asset（B4·方案三）──
        from apps.media.storage import StorageError

        src_figures = list(
            src.images.filter(deleted_at__isnull=True)
            .order_by("seq_in_question", "id")
        )
        copied = 0
        missing: list[dict[str, Any]] = []
        for f in src_figures:
            try:
                QuestionService._copy_figure_across_orgs(
                    src_img=f,
                    target_org_id=org_id,
                    target_question=new_q,
                    created_by_id=operator_id,
                    review_status=FigureReviewStatus.CONFIRMED,
                    confirm_method=FigureConfirmMethod.IMPORT,
                )
                copied += 1
            except StorageError as exc:
                # ★ 单张拷不过来**不废掉整道题**：老师至少拿到题干，
                #   自己补一张图几十秒；整笔失败则连题都没有，还得重下一遍。
                #   ★ 但必须留痕 —— 静默跳过的话，老师看到的是
                #   「一道题干写着『如图』但没有图的题」，而原因查不到。
                missing.append({
                    "image_id": f.id,
                    "attach_point": f.attach_point,
                    "reason": str(exc)[:120],
                })
        if copied:
            new_q.sync_figure_counters(save=True)

        # ── 知识点：**手动绑定**（2026-11-22 批次 B 改口径）──
        #
        # ★★ 旧做法是按 `code` 在本机构树上自动匹配。它成立的前提是
        #   「一个机构一棵树」—— 而这个前提已经不存在了：
        #   课程按人归属后，`JXJC-C01-T01-K01` 在每位教师的树里各有一份，
        #   按 code 查会命中**别人树上的节点**（或一个都查不到），
        #   而两种结果都**不报错**：题目照常入库，知识点的学情统计悄悄挂错人。
        #
        #   现在由前端在下载弹窗里让教师逐个选「我这棵树上的对应节点」，
        #   这里只做三件事：校验归属 + 建关联 + 记下没绑的部分。
        #
        # ★ 允许一个都不绑（`node_ids` 为空）直接下载：
        #   题先落到题库里，教师慢慢绑。但这类题**不进组卷池**
        #   （`Question.objects.usable_for_paper()` 条件 4），
        #   并且首页会出「待绑定知识点」卡片，不会默默消失。
        source_codes = [
            c for c in (src.source_ref or {}).get("source_node_codes") or [] if c
        ]
        mapped: list[dict[str, Any]] = []
        first = True
        if node_ids:
            wanted = [int(x) for x in node_ids]
            nodes = {
                n.id: n for n in KnowledgeNode.objects.for_org(org_id).filter(
                    id__in=wanted, course_id=course.id)
            }
            missing = [nid for nid in wanted if nid not in nodes]
            if missing:
                # ★ 整笔拒绝而不是部分建：绑一半的题会让教师以为「都绑好了」
                raise ValidationFailed(
                    detail=(
                        "这些知识点不属于所选课程：" + "、".join(
                            str(x) for x in missing)
                    )
                )
            for nid in wanted:
                n = nodes[nid]
                QuestionKnowledge.objects.create(
                    org_id=org_id,
                    question=new_q,
                    knowledge_node=n,
                    is_primary=first,
                    source=KnowledgeLinkSource.IMPORT,
                )
                mapped.append({"node_id": n.id, "code": n.code})
                first = False

        audit_log.record(
            A_BANK_DOWNLOAD, new_q, operator_id, org_id=org_id,
            after={
                "source_question_id": src.id,
                "source_version": source_version,
                "mapped_nodes": len(mapped),
                "needs_knowledge_binding": not mapped,
                "source_node_codes": source_codes[:20],
                "copied_figures": copied,
                "missing_figure_ids": [m["image_id"] for m in missing][:20],
                "course_id": course.id,
            },
            reason=f"从公共库下载题目 #{src.id}",
        )

        return {
            "question_id": new_q.id,
            "source_question_id": src.id,
            "source_version": source_version,
            "status": new_q.status,
            "course_id": course.id,
            "task_id": new_q.task_id,
            "mapped_nodes": mapped,
            # ★ 来源题原来挂的知识点编码（只用于前端「原题对应哪些知识点」的提示，
            #   不再参与任何自动匹配）
            "source_node_codes": source_codes,
            # ★ True = 这道题还没绑知识点，**不进组卷池**，需要教师去绑定
            "needs_knowledge_binding": not mapped,
            # ★ 跟着题一起过来的图数（B4·方案三）
            "copied_figures": copied,
            # ★ 拷失败的图（storage 里源对象不在了）。空数组 = 全都过来了。
            "missing_figures": missing,
            # ★ 来源题当初提交时就没带图的数量（U13 记录）。
            #   与 `missing_figures` 是两回事：前者「上游本来没有」，
            #   后者「上游有，但拷贝时文件不在了」。
            "lost_figures": int((src.source_ref or {}).get("dropped_figures") or 0),
        }

    @staticmethod
    def source_status(*, org_id: int, question_id: int) -> dict[str, Any]:
        """副本的来源题状态（漂移提示，§3.3）。

        返回：
          `is_copy`           是不是下载来的副本
          `source_question_id` / `source_version`（下载时）
          `source_status`     来源题当前状态（APPROVED / ARCHIVED / 已删）
          `source_updated_at` 来源题当前 `updated_at`
          `drifted`           来源题是否已更新
          `source_available`  来源题是否仍可下载（APPROVED 才算）
        """
        q = QuestionService._must_get(org_id, question_id)
        if not q.source_question_id:
            return {
                "is_copy": False, "source_question_id": None,
                "source_version": "", "source_status": "", "source_updated_at": None,
                "drifted": False, "source_available": False,
            }

        src = Question.objects.all_orgs().filter(pk=q.source_question_id).first()
        if src is None:
            return {
                "is_copy": True, "source_question_id": q.source_question_id,
                "source_version": q.source_version, "source_status": "DELETED",
                "source_updated_at": None, "drifted": False,
                "source_available": False,
            }

        from datetime import datetime

        try:
            stamp = datetime.fromisoformat(q.source_version or "")
        except (TypeError, ValueError):
            stamp = None
        drifted = bool(stamp and src.updated_at and src.updated_at != stamp)
        return {
            "is_copy": True,
            "source_question_id": src.id,
            "source_version": q.source_version,
            "source_status": src.status,
            "source_updated_at": src.updated_at.isoformat() if src.updated_at else None,
            "drifted": drifted,
            "source_available": src.status == QuestionStatus.APPROVED,
        }


class QuestionService:
    """题目写操作。"""

    # ── 创建 ──
    @staticmethod
    @transaction.atomic
    def create_question(
        *,
        org_id: int,
        course_id: int,
        question_type: str,
        stem_text: str,
        answer: dict,
        task_id: int | None = None,
        options: list[dict] | None = None,
        node_ids: list[int] | None = None,
        #: ★ 2026-12-01 一题多知识点：显式主知识点；不传取 `node_ids[0]`。
        primary_node_id: int | None = None,
        explanation: str = "",
        difficulty: float | None = None,
        difficulty_source: str | None = None,
        cognitive_level: str | None = None,
        source_type: str = "TEACHER_INPUT",
        source_ref: dict | None = None,
        created_by_id: int | None = None,
        status: str = QuestionStatus.DRAFT,
        check_duplicate: bool = True,
        group_id: int | None = None,
        group_seq: int = 0,
        bank_id: int | None = None,
        sub_questions: list[dict] | None = None,
        tags: list[str] | None = None,
        is_starred: bool = False,
        option_layout: str = "",
        figure_layout: str = "",
        auto_approve: bool = False,
    ) -> Question:
        """创建题目（含选项与知识点关联）。

        契约：
          - 题干非空且长度 ≥ 5
          - 题型与选项数匹配（选择题 4 个、判断题 2 个）
          - 答案必须落在选项范围内
          - `check_duplicate=True` 时做精确查重（题干哈希）；
            **近似查重只告警不阻断**，由 `find_similar` 单独查
          - 默认建为 `DRAFT`；要直接通过审核须显式传 `status=APPROVED`，
            且此时会走配图门禁检查
          - `bank_id=None` 时落到本机构**默认私有库**（不存在则建）；
            指定时必须属于本机构且是私有库

        返回新建的题目。
        """
        from apps.common.constants import QuestionStatus as QS

        # ★★ 创建人必填（2026-11-23，V-189）。
        #
        #   原来这里是 `created_by_id: int | None = None`，**可以不传**。
        #   而 `Question.save()` 不跑 `full_clean()`，`null=False` 只是
        #   Python 层声明，真正的守门人是数据库约束——约束当时也不在
        #   （见迁移 `0015`），于是「忘了传」会**静默写出一批没有主人的题**。
        #
        #   后果已经发生过：本校 1992 条题 `created_by IS NULL`，
        #   批次 E·D1 把题库列表收窄成「只看自己」之后，这批题**谁都看不见**
        #   —— 界面上是「题目不见了」，接口一路 200。
        #
        #   ★ 为什么在 service 里拒、而不是直接把签名改成必填：
        #     全项目有 80+ 处调用（多为测试夹具），改必填会一次性连锁崩，
        #     而崩的位置和原因看不出来。这里显式拒，错误消息直接说清
        #     「谁建的题」为什么不能空，修起来一眼就懂。
        if created_by_id is None:
            raise ValidationFailed(
                detail="建题必须指定创建人（created_by_id）：题目按创建人归属，"
                       "无主的题在题库列表里对谁都不显示"
            )

        stem = (stem_text or "").strip()
        if len(stem) < 5:
            raise ValidationFailed(detail="题干不能为空且长度不少于 5 个字符")

        if question_type not in OPTION_COUNT_BY_TYPE:
            raise ValidationFailed(detail=f"不支持的题型：{question_type}")

        # ★ 非法认知层级**直接拒**，不静默存成一个不在枚举里的脏值：
        #   `CharField(choices=)` 在数据库层零约束，写进去也不报错，
        #   结果就是统计报表里出现一个谁也没定义的档位。
        if cognitive_level:
            from apps.common.constants import CognitiveLevel

            # ★ 与 `update_question` 同一规则（trim + 大写），
            #   两处口径分叉的话，同一个前端传 `remember`，
            #   建题报错、编辑却能存进去。
            cognitive_level = str(cognitive_level).strip().upper()
            if cognitive_level not in CognitiveLevel.values:
                raise ValidationFailed(
                    detail=f"认知层级取值不合法：{cognitive_level}"
                )

        opts = options or []
        # ★★ 判断题**没有选项行**是历史数据缺陷（618/619 道）——
        #   答案只存布尔值 `{"value": true}`，于是学生端线上作答
        #   没有可点的选项、卷面也没有基准标签（见 `constants.TRUE_FALSE_CONTENTS`）。
        #   → 这里统一补规范选项 `A` = 正确 / `B` = 错误，让调用方可以省略选项。
        if question_type == QuestionType.TRUE_FALSE and not opts:
            from apps.common.constants import canonical_true_false_options

            opts = canonical_true_false_options()
        allowed = OPTION_COUNT_BY_TYPE[question_type]
        if len(opts) not in allowed:
            raise ValidationFailed(
                detail=f"{question_type} 需要 {allowed} 个选项，收到 {len(opts)} 个"
            )

        labels = [str(o.get("label", "")).strip().upper() for o in opts]
        expected = (
            BOOL_LABELS if question_type == QuestionType.TRUE_FALSE else CHOICE_LABELS
        )
        if tuple(labels[: len(expected)]) != expected[: len(labels)]:
            raise ValidationFailed(
                detail=f"选项标签必须依次为 {list(expected)}，收到 {labels}"
            )

        QuestionService._validate_answer(question_type, answer, labels)

        # ── 整题化（分析/计算/识图题）：小问 + 派生的父题答案 ──
        # ★★ 传了小问还传 answer 必须报错，不许「以小问为准」静默覆盖：
        #   覆盖会让调用方以为自己的答案生效了，而它被丢掉了。
        subs = QuestionService._validate_sub_questions(question_type, sub_questions)
        if subs:
            if answer:
                raise ValidationFailed(
                    detail="这道题带了小问，答案由小问派生；不要再传 answer"
                           "（两处答案必然分叉，且分叉后无法判断哪份是对的）"
                )
            answer = QuestionService._sub_answer_of(subs)

        stem_hash = QuestionService.stem_hash_of(stem)
        if check_duplicate:
            # ★ 只在**本校私有库**内查重（双轨）：公共库有同一道题时，
            #   正确做法是「下载到私有库」，而不是让老师新建不了。
            dup = QuestionService._find_duplicate(org_id, stem_hash, subs)
            if dup is not None:
                raise ZfError(
                    ErrorCode.QUESTION_DUPLICATE,
                    detail=f"题干与已有题目重复（id={dup.id}）",
                    extra={"duplicate_id": dup.id},
                )

        from apps.questionbank.collections import normalize_tags

        target_status = status
        reviewed_by_id = None
        reviewed_at = None
        if auto_approve and status == QuestionStatus.DRAFT:
            target_status = QuestionStatus.APPROVED
            reviewed_by_id = created_by_id
            reviewed_at = timezone.now()

        if option_layout not in ("", "1x4", "2x2", "1x1"):
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"不支持的 option_layout：{option_layout!r}",
            )
        from apps.common.constants import VALID_FIGURE_LAYOUTS
        if figure_layout not in VALID_FIGURE_LAYOUTS:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"不支持的 figure_layout：{figure_layout!r}",
            )

        q = Question.objects.create(
            org_id=org_id,
            # ★ 双轨落库：默认私有库。`bank` 与 `org` 必须同属一机构，
            #   校验放在 `require_private_bank` 里（它同时兜住「传了别人的 bank_id」）。
            bank_id=QuestionBankService.require_private_bank(org_id, bank_id).id,
            course_id=course_id,
            subject=QuestionService._subject_of(org_id, course_id),
            grade_band=QuestionService._grade_band_of(org_id, course_id),
            task_id=task_id,
            type=question_type,
            # ★ 富文本字段**入库即清洗**（A29-5）。纯文本原样返回，
            #   只有真 HTML 才会被 nh3 按白名单处理 —— 见 `apps/common/sanitize.py`。
            stem_html=sanitize_html(stem),
            stem_text=stem,
            stem_hash=stem_hash,
            simhash=simhash(stem),
            answer=answer,
            answer_text=QuestionService._answer_text(question_type, answer),
            explanation_html=sanitize_html(explanation),
            explanation_text=explanation,
            difficulty_manual=difficulty,
            difficulty_effective=difficulty if difficulty is not None else 3.00,
            option_layout=option_layout,
            figure_layout=figure_layout,
            # ★ `difficulty_source` 显式传入时以调用方为准：导入链路里
            #   「AI 没判断出来 → 兜底 3」必须记成 DEFAULT，不能冒充 MANUAL。
            #   不传时才按「有值=人工、无值=兜底」推断（既有行为）。
            difficulty_source=(
                difficulty_source
                or (
                    DifficultySource.MANUAL
                    if difficulty is not None
                    else DifficultySource.DEFAULT
                )
            ),
            # ★ 不传就是 NULL（未标注），**不填默认档**：
            #   填了「理解」，教研组看到的分布就有一半是系统编的。
            cognitive_level=cognitive_level or None,
            source_type=source_type,
            source_ref=source_ref or {},
            tags=normalize_tags(tags),
            is_starred=bool(is_starred),
            status=target_status,
            reviewed_by_id=reviewed_by_id,
            reviewed_at=reviewed_at,
            created_by_id=created_by_id,
            answer_count=len(QuestionService._correct_labels(question_type, answer)),
            # ★ 题组（材料/分析题）：小题挂到组上，`group_seq` 是 (1)(2) 的序号
            group_id=group_id,
            group_seq=group_seq if group_id else 0,
            # ★ 整题化：小问与 `sub_count` **同时**写，且 `sub_count` 由
            #   `len(subs)` 算 —— 不接受调用方传值，两处口径必然漂移。
            sub_questions=subs,
            sub_count=len(subs),
        )

        # 选项
        #
        # ★★ 选项图（F3：四个选项各是一张图）走 `QuestionImage.attach_point`
        #   = `OPTION_A~D`，**不写** `QuestionOption.image_asset`。
        #   原因有两条，都不可绕：
        #     1. 组卷门禁 `usable_for_paper()` 只认 `QuestionImage`
        #        （`FIGURE_BLOCKING_STATUSES`），走 option 外键等于**绕过逐图确认**；
        #     2. `update_question()` 会 `delete()` 后重建选项、`option.id` 全变，
        #        外键绑定必然全丢；字符串挂载点不受影响。
        #   ★ 2026-10-27 之前这里**根本不读** `image_asset_id`：
        #     序列化器 ✅ 收、前端 ✅ 传、服务层静默丢弃、接口返 200 ——
        #     这就是 `question_image` 长期 0 行、「配图从未跑通一次」的成因。
        correct = set(QuestionService._correct_labels(question_type, answer))
        option_figures: list[tuple[str, int]] = []
        for i, o in enumerate(opts, 1):
            label = str(o["label"]).strip().upper()
            content = str(o.get("content_text") or o.get("text") or "").strip()
            QuestionOption.objects.create(
                org_id=org_id,
                question=q,
                label=label,
                content_html=sanitize_html(content),
                content_text=content,
                sort_order=i,
                is_correct=label in correct,
            )
            raw_asset = o.get("image_asset_id")
            if raw_asset not in (None, ""):
                try:
                    asset_id = int(raw_asset)
                except (TypeError, ValueError):
                    # ★ 不静默丢弃：传了图却存不进去，接口还返 200 是最坏形态
                    raise ValidationFailed(
                        detail=f"选项 {label} 的 image_asset_id 不是整数：{raw_asset!r}"
                    )
                option_figures.append((option_attach_point(label), asset_id))

        # ★ 复用 `attach_figure()`，不在这里裸建 `QuestionImage`：
        #   它同时做「资源存在性校验 + 引用计数 + has_figure/figure_count 同步 +
        #   review_status 恒 PENDING」，四处少做一处就会出现「图存了但计数为 0」
        #   或「题看起来有图却进不了组卷池」。
        for seq, (attach_point, asset_id) in enumerate(option_figures, 1):
            QuestionService.attach_figure(
                org_id=org_id,
                question_id=q.id,
                asset_id=asset_id,
                attach_point=attach_point,
                seq_in_question=seq,
                src_path=FigureSrcPath.MANUAL,
            )

        # 知识点关联（一题可挂多个：主 1 个 + 次 N 个）
        if node_ids:
            QuestionService.link_knowledge(
                org_id=org_id, question_id=q.id, node_ids=node_ids,
                source=KnowledgeLinkSource.TEACHER,
                primary_node_id=primary_node_id,
            )

        q.sync_difficulty_band(save=True)
        return q

    # ── 校验工具 ──
    @staticmethod
    def stem_hash_of(stem: str) -> str:
        """题干哈希。

        ★ 规则只在 `apps.questionbank.stem` 一处实现，
          迁移脚本也从那里导入——避免两处规则分叉导致
          「导入的题查不到新建的题」这种极难排查的问题。
        """
        from apps.questionbank.stem import stem_hash

        return stem_hash(stem)

    @staticmethod
    def _find_duplicate(
        org_id: int, stem_hash: str, subs: list[dict],
    ) -> Question | None:
        """精确查重（题干哈希），但**整题要看小问**。

        ★★ 为什么整题不能只比材料题干：
          机械制图的「识读零件图」经常是**同一张零件图**下挂不同的小问
          （同一零件，一问标尺寸、一问说工艺）。只比材料题干的话，
          第二道题会被判成「重复」而建不进去，老师只能改题干来绕过 ——
          那就把材料改坏了。

        ★ 所以：`stem_hash` 仍是 `stem_hash_of(stem_text)`（不掺小问，
          这样 `dedup.py` / 去重脚本的口径不变），但命中后再比一层
          「小问题干序列」。序列不同 = 不同题。
        ★ 竞态下同题被建两次仍可能漏过（哈希列没有唯一约束），
          这一点与改动前一致，不在本次扩大范围。
        """
        cands = (
            Question.objects.for_org(org_id)
            .private_only()
            .filter(stem_hash=stem_hash)
        )
        if not subs:
            return cands.filter(sub_count=0).first()
        want = [str(s.get("stem_text") or "") for s in subs]
        for cand in cands.filter(sub_count=len(subs)):
            got = [str(s.get("stem_text") or "") for s in (cand.sub_questions or [])]
            if got == want:
                return cand
        return None

    @staticmethod
    def _validate_sub_questions(
        host_type: str, subs: list[dict] | None,
    ) -> list[dict]:
        """校验并归一「整题」的小问列表。

        ★★ 为什么小问的答案要在这里归一成 `answer_text`
          父题的 `answer` / `answer_text` 是**派生**的（`{"sub": {no: 文本}}`），
          而 `answer_text_of()` 只认文本。若把小问的 `{"value": true}` 原样塞进
          `sub`，展示会变成 `(2) True` —— 英文布尔值直接印在答案页上，
          而且不报错。所以归一发生在这一个地方。

        契约（每条都能反证）：
          · 宿主题型只能是 ANALYSIS / CALCULATION / DRAWING —— 论述题在卷面上
            没有「一题多问」的形态，允许它只会让切题层乱切。
          · `no` 必须 1..N 连续且不重；数量不超过 `SUB_QUESTION_MAX`
            （挂点物理上限，超限报 `SUB_OVERFLOW`）。
          · 每个小问必须有题干与合法题型；小问题型**各自独立**，不继承父题。
          · 客观小问（选择/判断/填空）必须有答案；文字主观小问要有参考答案；
            作图小问允许空（答案是图，不是文字）。
          · 小问的选项**只存这里**，不写 `question_option` 表 —— 父题是
            ANALYSIS 时 `OPTION_COUNT_BY_TYPE` 要求 0 个选项，写进去直接 400；
            且 `uq_question_option(question,label)` 会让两个小问的 A 撞车。
        """
        if not subs:
            return []

        from apps.common.constants import (
            SUB_QUESTION_MAX,
            SUB_QUESTION_TYPES,
            SUB_QUESTION_HOST_TYPES,
        )

        if host_type not in SUB_QUESTION_HOST_TYPES:
            raise ValidationFailed(
                detail=f"{host_type} 不能承载小问：整题只允许 "
                       f"{sorted(str(v) for v in SUB_QUESTION_HOST_TYPES)}"
            )
        if not isinstance(subs, list):
            raise ValidationFailed(detail="sub_questions 必须是数组")
        if len(subs) > SUB_QUESTION_MAX:
            raise ValidationFailed(
                detail=f"小问数 {len(subs)} 超过上限 {SUB_QUESTION_MAX}"
                       f"（SUB_OVERFLOW：第 {SUB_QUESTION_MAX + 1} 问没有配图挂点）"
            )

        out: list[dict] = []
        seen: set[int] = set()
        for idx, raw in enumerate(subs, 1):
            if not isinstance(raw, dict):
                raise ValidationFailed(detail=f"第 {idx} 个小问不是对象")
            try:
                no = int(raw.get("no"))
            except (TypeError, ValueError):
                raise ValidationFailed(
                    detail=f"第 {idx} 个小问缺少整数序号 no") from None
            if no != idx:
                raise ValidationFailed(
                    detail=f"小问序号必须从 1 连续到 N：第 {idx} 项写的是 {no}")
            if no in seen:
                raise ValidationFailed(detail=f"小问序号 {no} 重复")
            seen.add(no)

            stem = str(raw.get("stem_text") or "").strip()
            if not stem:
                raise ValidationFailed(detail=f"第 {no} 个小问题干为空")

            qtype = str(raw.get("qtype") or "").strip().upper()
            if qtype not in SUB_QUESTION_TYPES:
                raise ValidationFailed(
                    detail=f"第 {no} 个小问题型 {qtype!r} 不在允许集合 "
                           f"{sorted(str(t) for t in SUB_QUESTION_TYPES)}"
                )

            options = QuestionService._normalize_sub_options(no, qtype, raw)
            answer = raw.get("answer")
            if not isinstance(answer, dict):
                answer = {}
            answer = QuestionService._validate_sub_answer(no, qtype, answer, options)

            try:
                score = float(raw.get("score") or 0)
            except (TypeError, ValueError):
                raise ValidationFailed(
                    detail=f"第 {no} 个小问的分值不是数字") from None
            if score < 0:
                raise ValidationFailed(detail=f"第 {no} 个小问的分值为负")

            text = str(raw.get("answer_text") or "").strip()
            if not text:
                from apps.questionbank.answer_text import answer_text_of

                text = answer_text_of(qtype, answer).strip()

            out.append({
                "no": no,
                "stem_text": stem,
                "stem_html": str(raw.get("stem_html") or ""),
                "qtype": qtype,
                "options": options,
                "answer": answer,
                "answer_text": text,
                "score": score,
                # ★★ 小问解析（2026-11-07）：这里是**严格白名单**，
                #   漏了它，导入页老师填的逐问解析会在入库时静默消失 ——
                #   保存返回 201、下次打开解析框是空的，全程不报错。
                #   兼容 `explanation`：校对页早期形状用过这个键名，
                #   入库统一收敛成 `explanation_text`（与 stem_text /
                #   answer_text 成套，也与 Question 模型对齐）。
                "explanation_text": str(
                    raw.get("explanation_text") or raw.get("explanation") or ""
                ).strip(),
            })
        return out

    @staticmethod
    def _normalize_sub_options(
        no: int, qtype: str, raw: dict,
    ) -> list[dict]:
        """小问的选项归一（只校验形状，不落 `question_option` 表）。"""
        from apps.common.constants import QuestionType

        options = raw.get("options") or []
        if not isinstance(options, list):
            raise ValidationFailed(detail=f"第 {no} 个小问的 options 必须是数组")
        if qtype in (QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE):
            allowed = OPTION_COUNT_BY_TYPE[qtype]
            if len(options) not in allowed:
                raise ValidationFailed(
                    detail=f"第 {no} 个小问是 {qtype}，需要 {allowed} 个选项，"
                           f"收到 {len(options)} 个")
            labels = [str(o.get("label") or "").strip().upper() for o in options]
            if tuple(labels) != CHOICE_LABELS[: len(labels)]:
                raise ValidationFailed(
                    detail=f"第 {no} 个小问的选项标签必须依次为 "
                           f"{list(CHOICE_LABELS)}，收到 {labels}")
        elif qtype == QuestionType.TRUE_FALSE:
            if len(options) not in (0, 2):
                raise ValidationFailed(
                    detail=f"第 {no} 个小问是判断题，选项只能是 0 或 2 个")
        elif options:
            raise ValidationFailed(
                detail=f"第 {no} 个小问是 {qtype}，不该带选项")
        return [
            {
                "label": str(o.get("label") or "").strip().upper(),
                "content_text": str(o.get("content_text") or ""),
                "content_html": str(o.get("content_html") or ""),
                "is_correct": bool(o.get("is_correct")),
            }
            for o in options
        ]

    @staticmethod
    def _validate_sub_answer(
        no: int, qtype: str, answer: dict, options: list[dict],
    ) -> dict:
        """小问答案的形状校验（与父题 `_validate_answer` 同口径，但独立报错位）。"""
        from apps.common.constants import QuestionType

        if qtype in (QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE):
            labels = [o["label"] for o in options]
            QuestionService._validate_answer(qtype, answer, labels)
            return answer
        if qtype == QuestionType.TRUE_FALSE:
            if not isinstance(answer.get("value"), bool):
                raise ValidationFailed(
                    detail=f"第 {no} 个小问是判断题，答案必须是布尔值")
            return answer
        if qtype == QuestionType.FILL_BLANK:
            blanks = answer.get("blanks")
            if not isinstance(blanks, list) or not blanks:
                raise ValidationFailed(
                    detail=f"第 {no} 个小问是填空题，答案需要 blanks 数组")
            for b in blanks:
                if not isinstance(b, dict) or not b.get("accepted"):
                    raise ValidationFailed(
                        detail=f"第 {no} 个小问的每个空需要 accepted 数组")
            return answer
        if qtype == QuestionType.DRAWING:
            # 作图题的答案是图，文字可以为空（图挂 `SUB_n`）
            return answer
        if not str(answer.get("text") or "").strip():
            raise ValidationFailed(
                detail=f"第 {no} 个小问（{qtype}）缺少参考答案 text")
        return answer

    @staticmethod
    def _sub_answer_of(subs: list[dict]) -> dict:
        """由小问派生父题的 `answer`：`{"sub": {"1": 文本, …}}`。

        ★ 形状是 `answer_text_of()` 既有约定（B3 · 2026-11-04），
          导出与答案页**零改动**就能印出 `(1) … / (2) …`。
        """
        return {"sub": {str(s["no"]): s.get("answer_text") or "" for s in subs}}

    @staticmethod
    def _validate_answer(question_type: str, answer: dict, labels: list[str]) -> None:
        """校验答案结构。"""
        if not isinstance(answer, dict):
            raise ValidationFailed(detail="answer 必须是对象")

        if question_type in (QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE):
            v = answer.get("value")
            values = [v] if isinstance(v, str) else list(v or [])
            if not values:
                raise ValidationFailed(detail="选择题答案不能为空")
            for x in values:
                if x not in labels:
                    raise ValidationFailed(
                        detail=f"答案 {x!r} 不在选项 {labels} 范围内"
                    )
            if question_type == QuestionType.SINGLE_CHOICE and len(values) != 1:
                raise ValidationFailed(detail="单选题答案只能有一个")
            return

        if question_type == QuestionType.TRUE_FALSE:
            v = answer.get("value")
            if not isinstance(v, bool):
                raise ValidationFailed(
                    detail=f"判断题答案是布尔值 true/false，收到 {v!r}"
                )
            return

        if question_type == QuestionType.FILL_BLANK:
            blanks = answer.get("blanks")
            if not isinstance(blanks, list) or not blanks:
                raise ValidationFailed(detail="填空题答案需要 blanks 数组")
            for b in blanks:
                if not isinstance(b, dict) or not b.get("accepted"):
                    raise ValidationFailed(
                        detail="每个空需要 accepted 数组（可接受答案）"
                    )
            return

    @staticmethod
    def _correct_labels(question_type: str, answer: dict) -> list[str]:
        if question_type == QuestionType.TRUE_FALSE:
            return ["A"] if answer.get("value") is True else ["B"]
        if question_type in (QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE):
            v = answer.get("value")
            return [v] if isinstance(v, str) else list(v or [])
        return []

    @staticmethod
    def _answer_text(question_type: str, answer: dict) -> str:
        """答案的展示文本。★ 委托公共函数，避免与答案 PDF 两套规则。"""
        from apps.questionbank.answer_text import answer_text_of

        return answer_text_of(question_type, answer)

    @staticmethod
    def _subject_of(org_id: int, course_id: int) -> str:
        from apps.knowledge.models import Course

        c = Course.objects.for_org(org_id).filter(pk=course_id).first()
        if c is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")
        return c.code

    @staticmethod
    def _grade_band_of(org_id: int, course_id: int) -> str:
        from apps.knowledge.models import Course

        c = Course.objects.for_org(org_id).filter(pk=course_id).first()
        if c is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")
        return c.grade_band

    # ── 知识点关联 ──
    #
    #  ★★ 2026-12-01「一题多知识点」：一道选择题的四个选项可能分别考四个
    #     知识点，题只挂一个点会让另外三个考点永远「0 题」——按那些点做
    #     学情与个性化练习永远是空，而且不会报错。
    #
    #     模型层早就支持（`QuestionKnowledge` 一行一个点 + `weight` +
    #     `is_primary`），缺的是写入端：原来 `weight` 恒写 1.0、
    #     不删被取消的旧关联、不校验同课程。
    #
    #     规则（全项目只有这一份）：
    #       · **主知识点有且仅有 1 个**（库层条件唯一索引兜底）
    #       · 主知识点必须属于**本题所在任务** —— 组卷按「任务 + 知识点」
    #         抽题，主点决定章节归属；主点跨任务会让题出现在别的章里
    #       · **次要知识点可以多个、可以跨任务**，但必须同课程
    #       · 权重：主 1.0、次 0.3。`analytics.mastery.build_allocation`
    #         按权重归一化分摊，所以 1 主 + 2 次时掌握度按
    #         0.625 / 0.1875 / 0.1875 记 —— 一份得分率不会因为多标点而翻倍
    PRIMARY_WEIGHT = Decimal("1.00")
    SECONDARY_WEIGHT = Decimal("0.30")

    @staticmethod
    def _assert_nodes_bindable(
        *, question: Question, nodes: list, primary_id: int,
    ) -> None:
        """多知识点挂载的判据（唯一一处，`link_knowledge` 与
        `set_primary_knowledge` 共用）。

        ★ 两个入口各写一套的后果：补标页允许的挂法，编辑页拒绝；
          老师在哪个页面操作，结论不一样，而这类分叉**不会报错**。
        """
        primary_node = next((n for n in nodes if n.pk == primary_id), None)
        if primary_node is None:
            raise ValidationFailed(detail="主知识点不在关联列表内")

        if question.course_id:
            off_course = sorted({
                n.course_id for n in nodes if n.course_id != question.course_id
            } - {None})
            if off_course:
                raise ValidationFailed(
                    detail=(
                        "这些知识点不属于本题所在课程（课程 id："
                        + "、".join(str(c) for c in off_course)
                        + "）。一道题只能挂本课程的知识点。"
                    ),
                    extra={"conflict_course_ids": off_course},
                )

        # ★ 只约束**主**知识点同任务：次要知识点常常正是「别的章节里
        #   被这道题顺带考到的概念」，一律要求同任务就又把多挂堵死了。
        if question.task_id and primary_node.task_id != question.task_id:
            raise ValidationFailed(
                detail=(
                    f"主知识点属于任务「{getattr(primary_node.task, 'name', '?')}」，"
                    f"而本题属于任务「{getattr(question.task, 'name', '?')}」。"
                    "主知识点决定这道题归哪一章，必须和题目同任务；"
                    "如果只是想「顺带考到」它，请把它设为次要知识点。"
                ),
                extra={"primary_must_share_task": question.task_id},
            )

    @staticmethod
    @transaction.atomic
    def link_knowledge(
        *,
        org_id: int,
        question_id: int,
        node_ids: list[int],
        source: str = KnowledgeLinkSource.TEACHER,
        primary_node_id: int | None = None,
        weights: dict[int, float] | None = None,
        operator_id: int | None = None,
    ) -> int:
        """把题目的知识点关联**整体设为** `node_ids`（全量替换）。

        契约：
          - `node_ids` 是「这道题涉及的全部知识点」，**不在列表里的旧关联会被删除**
            （原来只 update_or_create，于是编辑页取消勾选后刷新又出现，
            老师以为没保存成功，反复点）
          - `primary_node_id` 不传时：保留原主（若仍在列表内）→ 否则取第一个
          - 权重：主 1.0、次 0.3；`weights` 可按点覆盖（导入/AI 用）
          - 幂等：集合、主次、权重都没变 → 不写库、不记审计

        返回关联条数。空列表是「清空关联」，不是「不变」。
        """
        from apps.knowledge.models import KnowledgeNode

        q = QuestionService._must_get(org_id, question_id)

        if not node_ids:
            # ★ 显式空列表 = **清空关联**，不是「不变」。
            #   调用方都有 `if node_ids is not None` 守卫（不传 ≠ 传空），
            #   所以这里把「传了空」当清空不会误伤。
            #   ★ 原来这里直接 `return 0` —— 于是编辑页把知识点全删掉、
            #     保存、刷新，关联原样还在，老师以为没保存成功。
            old_links = list(
                QuestionKnowledge.objects.for_org(org_id)
                .filter(question=q).select_related("knowledge_node")
            )
            if not old_links:
                return 0
            QuestionKnowledge.objects.for_org(org_id).filter(
                question=q).delete()
            if operator_id is not None:
                audit_log.record_strict(
                    A_QUESTION_KNOWLEDGE, q, operator_id, org_id=org_id,
                    before={"links": [
                        {
                            "node_id": x.knowledge_node_id,
                            "node_code": getattr(x.knowledge_node, "code", ""),
                            "is_primary": x.is_primary,
                            "weight": str(x.weight),
                        }
                        for x in old_links
                    ]},
                    after={"links": []},
                    reason="清空题目知识点关联",
                )
            return 0
        ids = list(dict.fromkeys(int(i) for i in node_ids if i))
        nodes = list(
            KnowledgeNode.objects.for_org(org_id)
            .filter(pk__in=ids, deleted_at__isnull=True)
            .select_related("task")
        )
        if len(nodes) != len(ids):
            bad = sorted(set(ids) - {n.pk for n in nodes})
            raise ValidationFailed(detail=f"知识点不存在：{bad}")

        existing = list(
            QuestionKnowledge.objects.for_org(org_id)
            .filter(question=q)
            .select_related("knowledge_node")
        )
        old_primary = next((x for x in existing if x.is_primary), None)
        if primary_node_id:
            primary = int(primary_node_id)
        elif old_primary and old_primary.knowledge_node_id in ids:
            # ★ 老师只加/删次要知识点时，**不要顺手改主**：
            #   主知识点决定这道题归哪一章，被一次无关的编辑挪走，
            #   组卷与学情都会跟着漂，而界面上看不出发生过什么。
            primary = old_primary.knowledge_node_id
        else:
            primary = ids[0]

        QuestionService._assert_nodes_bindable(
            question=q, nodes=nodes, primary_id=primary,
        )

        before = [
            {
                "node_id": x.knowledge_node_id,
                "node_code": getattr(x.knowledge_node, "code", ""),
                "is_primary": x.is_primary,
                "weight": str(x.weight),
            }
            for x in existing
        ]
        # ★★ 权重不能一律按档位重写。
        #
        #   真库里已有 1034 道题挂了多个知识点，权重是 0.70/0.30、0.80/0.20
        #   这类**精细比例**（导入时按选项考查比重给的）。而编辑抽屉会
        #   把 `node_ids` 全量回传 —— 只要老师改了一个错别字，就会把所有
        #   权重冲成默认档，掌握度分摊比例随之改变，**而界面上看不出发生过什么**。
        #
        #   规则：
        #     · 主次**没变** → 保留原权重（幂等：只改题干不碰归因）
        #     · 新成为主 → 1.0；新成为次 → 0.3
        #     · 显式 `weights` → 覆盖（导入/AI 用）
        want: dict[int, tuple[bool, Decimal]] = {}
        old_by_node = {x.knowledge_node_id: x for x in existing}
        for nid in ids:
            is_primary = nid == primary
            old = old_by_node.get(nid)
            if old is not None and old.is_primary == is_primary:
                weight = Decimal(str(old.weight))
            elif is_primary:
                weight = QuestionService.PRIMARY_WEIGHT
            else:
                weight = QuestionService.SECONDARY_WEIGHT
            override = (weights or {}).get(nid)
            if override is not None:
                weight = Decimal(str(override))
            want[nid] = (is_primary, weight)

        # 幂等判据：集合 + 主次 + 权重逐项比对（不按「有没有传参数」）
        now_state = {
            x.knowledge_node_id: (x.is_primary, Decimal(str(x.weight)))
            for x in existing
        }
        if now_state == want:
            return len(ids)

        # ① 先撤销旧的主归属，避免撞 `uq_question_primary_node`
        QuestionKnowledge.objects.for_org(org_id).filter(
            question=q, is_primary=True,
        ).update(is_primary=False)

        # ② 删除被取消的知识点（全量替换的关键一步）
        dropped = sorted(set(now_state) - set(want))
        if dropped:
            QuestionKnowledge.objects.for_org(org_id).filter(
                question=q, knowledge_node_id__in=dropped,
            ).delete()

        # ③ 写入/更新
        for nid, (is_primary, weight) in want.items():
            QuestionKnowledge.objects.update_or_create(
                question=q,
                knowledge_node_id=nid,
                defaults={
                    "org_id": org_id,
                    "is_primary": is_primary,
                    "source": source,
                    "weight": weight,
                },
            )

        if operator_id is not None:
            audit_log.record_strict(
                A_QUESTION_KNOWLEDGE, q, operator_id, org_id=org_id,
                before={"links": before},
                after={
                    "links": [
                        {
                            "node_id": nid,
                            "is_primary": is_primary,
                            "weight": str(weight),
                        }
                        for nid, (is_primary, weight) in want.items()
                    ],
                    "primary_node_id": primary,
                    "source": source,
                },
                reason="题目知识点关联整体更新（一题多知识点）",
            )
        return len(ids)

    # ── 状态流转 ──
    @staticmethod
    @transaction.atomic
    def submit_for_review(
        *, org_id: int, question_id: int, operator_id: int | None = None
    ) -> Question:
        """提交审核（DRAFT → PENDING_REVIEW）。"""
        q = QuestionService._must_get(org_id, question_id)

        if q.status != QuestionStatus.DRAFT:
            raise ValidationFailed(
                detail=f"只有草稿可提交审核，当前状态 {q.status}"
            )
        if q.referenced_figure_missing:
            raise ZfError(
                ErrorCode.FIGURE_MISSING_REFERENCED,
                detail="题干提到图但无配图，请先上传配图或改题干",
                extra={"question_id": q.id},
            )

        before = {"status": q.status}
        q.status = QuestionStatus.PENDING_REVIEW
        q.save(update_fields=["status", "updated_at"])
        audit_log.record(
            A_QUESTION_STATUS, q, operator_id,
            before=before, after={"status": q.status},
        )
        return q

    @staticmethod
    @transaction.atomic
    def approve_question(
        *,
        org_id: int,
        question_id: int,
        operator_id: int | None = None,
        reason: str = "",
        operator=None,
    ) -> Question:
        """审核通过。

        ★ **配图门禁在这一步生效**：模型层 `approve()` 会拒绝有未确认配图的题。
          本方法不重复实现该判断，而是让异常自然抛出——保证只有一处判据。
        """
        q = QuestionService._must_get(org_id, question_id)
        if q.status == QuestionStatus.APPROVED:
            return q

        if q.status not in (QuestionStatus.DRAFT, QuestionStatus.PENDING_REVIEW):
            raise ValidationFailed(
                detail=f"当前状态 {q.status} 不能审核通过"
            )

        before = {"status": q.status}
        # ★ 直接调模型层入口，不在这里重复配图判断
        q.approve(user=operator)
        # ── 两级计分（P1-C）：采纳只记在这道题**引用过**的条目上 ──
        #
        # ★ 放在审核通过之后、审计日志之前：审计日志失败会抛
        #   `record_strict` 的异常让整笔回滚，此时计数也一起回滚，
        #   口径一致（要么都算，要么都不算）。
        QuestionService._backfill_adopted(org_id=org_id, q=q)
        audit_log.record_strict(
            A_QUESTION_APPROVE, q, operator_id,
            before=before, after={"status": q.status},
            reason=reason,
        )
        return q

    @staticmethod
    def _backfill_adopted(*, org_id: int, q: Question) -> None:
        """审核通过 → 题目引用的知识库条目 `adopted_count + 1`。

        ★★ 只认 `source_ref.cited_entry_ids`（题目**自报**的依据），
          不认 `kb_entry_ids`（注入清单）。用注入清单会把一次采纳
          平摊给 6 条，其中 5 条模型根本没引用 —— 采纳率瞬间失真，
          而这正是「知识库到底有没有用」唯一要看的指标。

        ★ 幂等靠 `source_ref.adopted_counted`：打回后重新通过会把
          采纳数算两遍，而这个错误在指标上只表现为「采纳率偏高」，
          没有任何报错可查。

        ★ 非 AI 生成的题（老师手写）没有 `cited_entry_ids`，直接跳过：
          它们的依据不是知识库条目。
        """
        ref = dict(q.source_ref or {})
        if ref.get("adopted_counted"):
            return
        ids = [i for i in (ref.get("cited_entry_ids") or [])
               if isinstance(i, int) and not isinstance(i, bool)]
        if not ids:
            return

        from apps.knowledge.services import KnowledgeEntryService

        n = KnowledgeEntryService.mark_adopted(org_id=org_id, entry_ids=ids)
        if not n:
            # 条目已被硬删：不写标记，下次通过时它会再试一次 ——
            # 但不会报错阻断审核（条目的存亡不该挡住老师过题）。
            return
        ref["adopted_counted"] = True
        Question.objects.for_org(org_id).filter(pk=q.pk).update(source_ref=ref)
        q.source_ref = ref

    @staticmethod
    @transaction.atomic
    def reject_question(
        *,
        org_id: int,
        question_id: int,
        reason: str,
        operator_id: int | None = None,
        operator=None,
    ) -> Question:
        """审核不通过。★ `reason` 必填——否则教师不知道要改什么。"""
        if not (reason or "").strip():
            raise ValidationFailed(detail="打回必须填写理由")

        q = QuestionService._must_get(org_id, question_id)
        before = {"status": q.status}
        q.reject(user=operator, reason=reason)
        audit_log.record_strict(
            A_QUESTION_STATUS, q, operator_id,
            before=before, after={"status": q.status}, reason=reason,
        )
        return q

    @staticmethod
    @transaction.atomic
    def batch_approve(
        *,
        org_id: int,
        question_ids: Iterable[int],
        operator_id: int | None = None,
        operator=None,
        skip_blocked: bool = True,
    ) -> dict[str, Any]:
        """批量审核。

        ★ **逐条独立处理**：不能因为一条题有未确认配图就整批失败。
          返回 `{approved, blocked, failed}` 三类清单，让教师看到哪几条没过。

          `skip_blocked=True`（默认）时，被配图门禁拦住的题**跳过但不报错**；
          传 False 则遇到第一条被拦就整体抛出。
        """
        approved: list[int] = []
        blocked: list[dict] = []
        failed: list[dict] = []

        for qid in question_ids:
            try:
                q = QuestionService._must_get(org_id, int(qid))
                if q.has_unconfirmed_figure:
                    blocked.append({
                        "question_id": q.id,
                        "reason": "存在未确认的配图",
                    })
                    if not skip_blocked:
                        raise ZfError(
                            ErrorCode.FIGURE_PENDING_CONFIRM,
                            detail=f"题目 {q.id} 存在未确认的配图",
                            extra={"question_id": q.id},
                        )
                    continue
                QuestionService.approve_question(
                    org_id=org_id, question_id=q.id,
                    operator_id=operator_id, operator=operator,
                    reason="批量审核",
                )
                approved.append(q.id)
            except ZfError as exc:
                failed.append({"question_id": qid, "reason": str(exc)})

        return {"approved": approved, "blocked": blocked, "failed": failed}

    # ── 配图门禁（三闸门）──
    @staticmethod
    @transaction.atomic
    def confirm_figure(
        *,
        org_id: int,
        image_id: int,
        method: str,
        operator_id: int | None = None,
        operator=None,
        crop_box: dict | None = None,
    ) -> QuestionImage:
        """确认配图（三闸门之一通过）。

        `method` 取值：
          - `AUTO`     自动识别置信度达标，无需人工
          - `TEACHER`  教师逐张确认/裁剪
          - `SAMPLED`  抽检通过（抽到的样本全部合格，未抽到的视为通过）

        ★ **配图未确认的题不可组卷**（模型层 `usable_for_paper` 保证），
          所以这是解开组卷门禁的唯一入口。
        """
        img = (
            QuestionImage.objects.for_org(org_id)
            .filter(pk=image_id)
            .first()
        )
        if img is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")

        before = {
            "review_status": img.review_status,
            "confirm_method": img.confirm_method,
            "crop_history_len": len(img.crop_history or []),
        }
        img.confirm(method=method, user=operator, crop_box=crop_box)

        # ★ 同步题目的配图计数缓存。`has_figure` / `figure_count`
        #   是反规范化字段，不在这里同步就会漂移——历史上就漏过，
        #   导致「题干提到图但无图」的门禁对**有图**的题也误报。
        q = (
            Question.objects.for_org(org_id)
            .private_only()
            .filter(pk=img.question_id)
            .first()
        )
        if q is not None:
            q.sync_figure_counters(save=True)

        audit_log.record_strict(
            A_FIGURE_RECROP if crop_box else A_FIGURE_CONFIRM,
            img, operator_id,
            before=before,
            after={
                "review_status": img.review_status,
                "confirm_method": img.confirm_method,
                "crop_history_len": len(img.crop_history or []),
            },
        )
        return img

    @staticmethod
    @transaction.atomic
    def attach_figure(
        *,
        org_id: int,
        question_id: int,
        asset_id: int,
        attach_point: str = "STEM",
        seq_in_question: int = 1,
        caption: str = "",
        figure_category: str = "",
        src_path: str = "CROPPED",
        source_ref: dict | None = None,
    ) -> QuestionImage:
        """给题目挂一张配图（状态初始为 PENDING）。

        ★ 新挂的图**必须人工确认**（`review_status=PENDING`）——
          v2.1 起不存在「自动通过」。
        ★ 挂图后同步题目的 `has_figure` / `figure_count`。
        """
        from apps.media.models import Asset

        q = QuestionService._must_get(org_id, question_id)
        # ★★ 小问挂点必须真的存在（2026-11-16 · V-163）：`SUB_7` 只在
        #   「这题至少有 7 个小问」时才有意义。不校验的话挂上去保存成功、
        #   详情页显示「第 7 问」，而卷面排版找不到这一问 —— 图会被排到
        #   最后一个问之后（`PAPER.SUB_FIGURE_NO_MATCH`）或者干脆不印。
        #   校验放在服务层而不只是 view/serializer：`attach_figure()` 是
        #   挂图的唯一入口，换个调用方也得受同一条约束。
        _point = str(attach_point or "STEM").upper()
        if _point.startswith("SUB_"):
            _subs = [
                s for s in (q.sub_questions or []) if isinstance(s, dict)
            ]
            try:
                _no = int(_point[len("SUB_"):])
            except (TypeError, ValueError):
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"不支持的小问挂载点 {_point}",
                ) from None
            if not q.sub_questions:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail="这道题没有小问，不能把图挂到小问上",
                )
            if _no > len(_subs):
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=(f"这题只有 {len(_subs)} 个小问，"
                            f"没有第 {_no} 问（挂载点 {_point}）"),
                )
        if not Asset.objects.for_org(org_id).filter(pk=asset_id).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资源不存在")

        img = QuestionImage.objects.create(
            org_id=org_id,
            question_id=question_id,
            asset_id=asset_id,
            attach_point=attach_point,
            seq_in_question=seq_in_question,
            caption=caption,
            figure_category=figure_category,
            src_path=src_path,
            source_ref=source_ref or {},
            review_status="PENDING",
        )

        # ★★★ 挂图必须**同时**给资源加一次引用计数（2026-10-17 修的真缺陷）。
        #
        #   原来只建 `QuestionImage` 而不 `add_ref()`。而全项目**除 `media` 自己
        #   之外没有任何地方**调用 `add_ref` / `release_ref`（grep 实测）——
        #   于是配图资源的 `ref_count` **恒为 0**，`MediaService.delete_asset()`
        #   那条「`ref_count > 0` 就拒删」的铁律对配图**永不触发**。
        #
        #   实测（`scripts/verify_acceptance_figures.py`，A33）：
        #     · 同一 asset 被 2 条 `question_image` 引用时 `ref_count = 0`；
        #     · 在**仍有 1 条存活引用**的情况下 `delete_asset()` **删除成功**。
        #   ★ 后果不是「数字不好看」：已发布试卷的配图会变成**死链**，
        #     而删除当时没有任何报错。
        from apps.media.services import MediaService

        MediaService.attach(org_id=org_id, asset_id=asset_id, count=1)

        # ★ `private_only()`：写路径不能命中公共题，理由见 `QuestionService._must_get`
        q = (
            Question.objects.for_org(org_id)
            .private_only()
            .filter(pk=question_id)
            .first()
        )
        if q is not None:
            q.sync_figure_counters(save=True)
        return img

    @staticmethod
    @transaction.atomic
    def detach_figure(
        *,
        org_id: int,
        image_id: int,
        operator_id: int | None = None,
        operator=None,
        reason: str = "",
    ) -> None:
        """解挂一张配图（软删 `QuestionImage` 并**释放**引用计数）。

        ★ 为什么两件事必须**一起**做（`attach_figure` 加了一条引用）：

          · 只软删记录、不 `release_ref()` → `ref_count` 永远降不下来，
            资源永远删不掉（反向的引用泄漏）；
          · 只 `release_ref()`、不软删记录 → 引用计数与引用关系对不上，
            而 `delete_asset()` 的铁律**正是**靠这个计数 —— 计数错了，
            铁律就形同虚设。

        ★ 解挂是**软删**：已印出的答题卡/已定稿的试卷快照还要按 `asset` 找回原图，
          物理删掉会让历史记录指空。
        """
        from apps.media.services import MediaService

        img = (
            QuestionImage.objects.for_org(org_id)
            .filter(pk=image_id)
            .first()
        )
        if img is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")

        before = {
            "question_id": img.question_id,
            "asset_id": img.asset_id,
            "review_status": img.review_status,
        }
        asset_id = img.asset_id
        question_id = img.question_id
        img.delete()          # 软删（`SoftDeleteModel`）
        MediaService.detach(org_id=org_id, asset_id=asset_id, count=1)

        # ★ `private_only()`：写路径不能命中公共题，理由见 `QuestionService._must_get`
        q = (
            Question.objects.for_org(org_id)
            .private_only()
            .filter(pk=question_id)
            .first()
        )
        if q is not None:
            q.sync_figure_counters(save=True)

        audit_log.record_strict(
            A_FIGURE_DETACH,
            img, operator_id,
            before=before,
            after={"detached": True},
            reason=reason or "解挂配图",
        )

    # ── 跨机构复制配图（公共库带图，B4·方案三）──
    @staticmethod
    def _copy_figure_across_orgs(
        *,
        src_img: QuestionImage,
        target_org_id: int,
        target_question: Question,
        created_by_id: int | None,
        review_status: str,
        confirm_method: str,
    ) -> QuestionImage:
        """把一张配图**连同它的 asset** 复制到另一个机构。

        ★ 不复制「谁确认的」：`confirmed_by` 置空。
          原机构的确认人对目标机构没有意义，留着会让审计与界面
          显示成「是我们学校某人确认的」—— 而那个人根本没看过这张图。

        ★ `confirmed_at` 只在 `review_status=CONFIRMED` 时写。
          给 PENDING 的图写确认时间是自相矛盾的记录，
          而 `gate_passed` 只看状态不看时间，这种矛盾永远不会报错。

        ★ 调用方负责 `sync_figure_counters()`：单张调用时它没必要，
          批量复制后调一次更准确（也少几条 UPDATE）。
        """
        from apps.media.services import MediaService

        asset = MediaService.copy_to_org(
            src_org_id=src_img.org_id,
            asset_id=src_img.asset_id,
            target_org_id=target_org_id,
            created_by_id=created_by_id,
        )
        confirmed = review_status == FigureReviewStatus.CONFIRMED
        img = QuestionImage.objects.create(
            org_id=target_org_id,
            question=target_question,
            asset=asset,
            attach_point=src_img.attach_point,
            seq_in_question=src_img.seq_in_question,
            caption=src_img.caption,
            figure_category=src_img.figure_category,
            description=src_img.description,
            # ★ `text_inside` 用 list() 深拷一层：JSONField 存的是同一个引用时，
            #   改了副本会连带改原图 —— 复制出的两份从此不独立。
            text_inside=list(src_img.text_inside or []),
            src_path=src_img.src_path,
            source_ref={
                **(src_img.source_ref or {}),
                # ★ 留一条回源线索：这张图是从哪家机构哪个 asset 复制来的。
                #   图显示不对时（水印、旧版本、裁切区域错）这是唯一追溯入口 ——
                #   `QuestionImage` 本身没有「上一手」字段，删了记录就永远查不到。
                "copied_from_org_id": src_img.org_id,
                "copied_from_asset_id": src_img.asset_id,
            },
            review_status=review_status,
            confirm_method=confirm_method,
            confirmed_by=None,
            confirmed_at=timezone.now() if confirmed else None,
        )
        MediaService.attach(org_id=target_org_id, asset_id=asset.id, count=1)
        return img

    @staticmethod
    @transaction.atomic
    def delete_question(
        *,
        org_id: int,
        question_id: int,
        operator_id: int | None = None,
        reason: str = "",
    ) -> None:
        """删除题目（软删除）。

        ★ 删除前检查是否已被试卷引用——**已用于已发布任务的题不可删**，
          否则历史成绩与学情分析会出现指向空题目的记录。
        """
        q = QuestionService._must_get(org_id, question_id)

        from apps.paper.models import PaperItem

        refs = PaperItem.objects.for_org(org_id).filter(question_id=q.id).count()
        if refs:
            # ★ 这里用 ValidationFailed 而不是专用错误码：
            #   `ErrorCode` 里没有 QUESTION_IN_USE（那是种业务状态而非请求错误），
            #   而调用方需要的是「不能删 + 为什么」这两点信息。
            raise ValidationFailed(
                detail=f"该题已被 {refs} 处试卷引用，不能删除",
                extra={"paper_item_count": refs},
            )

        snapshot = {
            "stem_text": q.stem_text,
            "type": q.type,
            "status": q.status,
        }
        audit_log.record_strict(
            A_QUESTION_DELETE, q, operator_id,
            before=snapshot, after=None, reason=reason,
        )
        q.delete()          # 软删除

    # ── 查重 ──
    @staticmethod
    def find_similar(
        *, org_id: int, stem_text: str, threshold: int = 6, limit: int = 20
    ) -> list[dict[str, Any]]:
        """找相似题（用于「疑似重复」提示）。

        ★ 只返回提示，**不阻断**——重复判定最终要人来定，
          自动阻断会误伤大量正常题。
        """
        target = simhash(stem_text)
        rows = (
            Question.objects.for_org(org_id)
            .private_only()
            .exclude(simhash__isnull=True)
            .values_list("id", "stem_text", "simhash")[:2000]
        )
        out: list[dict[str, Any]] = []
        for qid, stem, sh in rows:
            if sh is None:
                continue
            d = hamming(target, sh)
            if d <= threshold:
                out.append({
                    "question_id": qid,
                    "distance": d,
                    "kind": classify(target, sh),
                    "stem_text": stem[:120],
                })
        out.sort(key=lambda x: x["distance"])
        return out[:limit]

    # ── 内部 ──
    @staticmethod
    def _must_get(org_id: int, question_id: int) -> Question:
        """取**本机构私有**题目用于写操作。

        ★★ 双轨之后这里必须收紧到 `private_only()`，否则会出现一个
          很隐蔽的越权面：

          `for_org()` 放开公共题之后，`Question.objects.for_org(1).filter(pk=公共题id)`
          **能查到**那道题（它本来就该被看到）。于是任何一个学校的老师
          都能调 `PATCH /questions/<公共题id>/` 去改别人提交、平台已审核的题——
          改完还会连带污染公共库。

          ★ 这个洞的形态：所有「读」都正常、所有「写」都不报错，
            只有平台管理员某天发现公共题被人改过。
            所以写路径的判据与读路径**必须分开写**，不能复用同一个取数。

        ★ 公共题的情况单独给一条消息：老师看到「不存在」会以为自己
          点错了，而正确做法是「先下载到私有库」。
        """
        q = (
            Question.objects.for_org(org_id)
            .private_only()
            .filter(pk=question_id)
            .first()
        )
        if q is not None:
            return q

        # ★ 只区分「公共题」这一种情况。别的机构的私有题一律按 404 处理——
        #   告诉对方「这题存在但不属于你」等于泄露了它存在。
        pub = (
            Question.objects.all_orgs()
            .filter(pk=question_id, bank__kind=QuestionBankKind.PUBLIC)
            .exists()
        )
        if pub:
            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail=(
                    f"题目 {question_id} 在公共库中，只能由平台管理员修改；"
                    f"如需改动请先下载到本校私有库"
                ),
            )
        raise ZfError(
            ErrorCode.COMMON_NOT_FOUND,
            detail=f"题目 {question_id} 不存在或不属于本机构",
        )

    @staticmethod
    def _must_get_public(question_id: int) -> Question:
        """取**公共库**的题目（平台管理员审核/下架用）。

        ★ 不用 `for_org()`：平台管理员的账号 `org_id` 挂在某所测试学校上
          （历史遗留，见 `OrgType.PLATFORM` 的说明），
          用 `for_org(user.org_id)` 会查不到公共库。
          公共库的权限由 `role=PLATFORM_ADMIN` 在视图层判定，
          这里只负责按 `kind=PUBLIC` 取数。
        """
        q = (
            Question.objects.all_orgs()
            .filter(pk=question_id, bank__kind=QuestionBankKind.PUBLIC)
            .first()
        )
        if q is None:
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail=f"公共题 {question_id} 不存在",
            )
        return q


class QuestionRelationService:
    """题目关系写操作（变式题、前置题等）。"""

    @staticmethod
    @transaction.atomic
    def link_relation(
        *,
        org_id: int,
        from_question_id: int,
        to_question_id: int,
        relation: str,
        similarity: float = 1.0,
        created_by_id: int | None = None,
    ) -> QuestionRelation:
        """建立题目关系。

        契约：
          - 不能自关联
          - 两个题目必须在同一机构且都存在
          - `PREREQUISITE_QUESTION` 关系需无环（前置题不能互相依赖）

        ★ 相似度字段名是 `similarity`（不是 `weight`）——
          `question_relation` 表存的是「两题有多像」，与
          `question_knowledge.weight`（知识点权重）语义不同。
        """
        if from_question_id == to_question_id:
            raise ValidationFailed(detail="题目不能与自己建立关系")

        QuestionService._must_get(org_id, from_question_id)
        QuestionService._must_get(org_id, to_question_id)

        # ★ 环检测必须查**两个方向**。
        #
        #   现在要加的是 `from → to`，加完后是否成环？
        #
        #   ① 若已有路径 `to ⇝ from`，则新边构成环（可能是长环）。
        #   ② 若已有路径 `from ⇝ to`，则**这条边本来就存在**，
        #      再加一条反向边 `to → from` 就构成二元环。
        #      注意：第 ② 种情况用 ① 查不出来——
        #      已有 `A→B` 时，`to=B` 并不可达 `from=A`（边是 A→B，方向相反）。
        #
        #   ★ 只有前置类关系才要求无环：`VARIANT`（变式题）与
        #     `RELATED`（相关题）是**无向**语义，互相指认完全正常。
        if relation == "PREREQUISITE_QUESTION":
            for start, target, why in (
                (to_question_id, from_question_id,
                 "该前置关系会成环（后者已是前者的前置）"),
                (from_question_id, to_question_id,
                 "两者之间已有同向关系，再加反向边会构成二元环"),
            ):
                if QuestionRelationService._can_reach(
                    org_id, start=start, target=target
                ):
                    raise ValidationFailed(detail=f"{why}，已拒绝")

        defaults: dict = {
            "org_id": org_id,
            "similarity": similarity,
        }
        # ★ 用 `created_by`（不是 `created_by_id`）——Django 的
        #   `update_or_create(defaults=...)` 接受的是字段名，
        #   外键字段名是 `created_by`。
        if created_by_id is not None:
            defaults["created_by_id"] = created_by_id

        obj, _ = QuestionRelation.objects.update_or_create(
            from_question_id=from_question_id,
            to_question_id=to_question_id,
            relation=relation,
            defaults=defaults,
        )
        return obj

    @staticmethod
    def _can_reach(org_id: int, *, start: int, target: int) -> bool:
        """沿 PREREQUISITE_QUESTION 边做可达性检查。"""
        visited: set[int] = set()
        stack = [start]
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            if cur in visited:
                continue
            visited.add(cur)
            nxt = (
                QuestionRelation.objects.for_org(org_id)
                .filter(from_question_id=cur, relation="PREREQUISITE_QUESTION")
                .values_list("to_question_id", flat=True)
            )
            stack.extend(n for n in nxt if n not in visited)
        return False


class QuestionEditService:
    """题目编辑（改题干 / 答案 / 选项 / 解析 / 难度 / 知识点）。"""

    #: 允许编辑的状态
    #:
    #: ★★ **只有 DRAFT 与 REJECTED 能直接改**；
    #:   已 APPROVED 的题要先「撤回为草稿」（`revise_question()`）。
    #:
    #: ★★★ 但**前端已经把这步自动化了**（`P1-26b`）：
    #:   点「保存」时若题目是 APPROVED，前端会**先静默撤回草稿再保存**，
    #:   并在页面上显示一行「已从『已通过』撤回为草稿」。
    #:   所以老师**感觉不到**这一步的存在，也不需要去别处找入口。
    #:
    #: ★★ 为什么自动撤回是**安全**的（这一点我原来写错过，特此更正）：
    #:
    #:   `PaperItem.snapshot_json` 是**题干快照** ——
    #:   已生成的试卷用的是快照，**改题库不影响它**。
    #:
    #:   ★ 本注释原来写的是「老师改完题库后以为卷子也变了，
    #:     于是不再去重发卷子」—— 那个顾虑**不成立**：
    #:     卷子用的是快照，题库怎么改它都不会变，
    #:     不存在「以为变了」的问题。
    #:
    #:   → 所以自动撤回**不会**造成「题库与卷子不一致」。
    #:     仍然保留「必须走撤回」这条路径，是为了让**状态机的变化可见**
    #:     （APPROVED → DRAFT 会记审计），而不是为了防上面那个不存在的问题。
    EDITABLE_STATUSES: frozenset[str] = frozenset({
        QuestionStatus.DRAFT, QuestionStatus.REJECTED,
    })

    @staticmethod
    @transaction.atomic
    def set_primary_knowledge(
        *,
        org_id: int,
        question_id: int,
        knowledge_node_id: int,
        operator_id: int | None = None,
        source: str = "TEACHER",
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """把某题的主知识点改成指定知识点（15 文档 §六 的补标写入）。

        ★★★ 这是「22 个知识点 0 题」的修复入口。

        **背景**：`题目包.json` 里只有任务级 `task_code`，
        导入器把每题挂到「该任务的**第一个**知识点」当**占位**
        （`source=IMPORT`）。于是 44 个知识点里 22 个一题都没有 ——
        按那些点做学情与个性化练习会**永远为空**。

        ## 三条约束（都来自模型层，必须显式处理）

        ① **每题有且仅有一个主知识点**
           （`uq_question_primary_node` 条件唯一索引）。
           所以改主知识点必须**先降旧的、再升新的** ——
           顺序反了会撞唯一约束。

        ② **同一 (题, 知识点) 只能有一条关联**
           （`uq_question_knowledge`）。
           若新知识点已作为**次要**关联存在，不能 `create`，
           要改成 `update`（升为主）。

        ③ **不能把主知识点降成"没有"** ——
           降旧的时候若直接删，中间态会出现「这题没有主知识点」，
           而组卷/学情都假设主知识点必然存在。
           → 这里**保留**旧关联，只把它 `is_primary=False` +
             `weight` 降到次要档（0.3），而不是删除。

           ★ 保留而非删除还有一个好处：**旧值可回溯**。
             老师标错了要能看出「原来是哪个」。

        ## 关于 `confidence`（对齐 15 文档 §六 的 AI 流程）

        `source="AI"` 时带 `confidence`；**< 0.8 视为不可信**。
        ★ 但本方法与阈值判断**分开**：它只负责写入，
          是否进人工队列由调用方按 `confidence` 决定 ——
          阈值口径只维护一份，不在这里再抄一遍。
        """
        from apps.knowledge.models import KnowledgeNode
        from apps.questionbank.models import QuestionKnowledge

        q = QuestionService._must_get(org_id, question_id)
        node = KnowledgeNode.objects.for_org(org_id).filter(
            pk=knowledge_node_id).first()
        if node is None:
            raise ValidationFailed(detail="知识点不存在")

        # ★ 校验与 `link_knowledge` **同一处**（`_assert_nodes_bindable`）：
        #   补标页与编辑页曾经各写一套，补标允许的挂法编辑页拒绝，
        #   老师在哪个页面操作结论都不一样，而这类分叉不会报错。
        QuestionService._assert_nodes_bindable(
            question=q, nodes=[node], primary_id=node.id,
        )

        links = list(QuestionKnowledge.objects.for_org(org_id).filter(
            question=q))
        before = [
            {"node_id": x.knowledge_node_id,
             "node_code": getattr(x.knowledge_node, "code", ""),
             "is_primary": x.is_primary, "source": x.source}
            for x in links
        ]
        old_primary = next(
            (x for x in links if x.is_primary), None)
        target = next(
            (x for x in links if x.knowledge_node_id == node.id), None)

        if (old_primary is not None
                and old_primary.knowledge_node_id == node.id
                and old_primary.source == source):
            # ★ 已是目标值 → **不写库、不记审计**（幂等，避免噪声记录）
            return {
                "question_id": q.id,
                "primary_node_id": node.id,
                "primary_node_code": node.code,
                "changed": False,
                "before": before,
                "reason": "该题的主知识点已经是它",
            }

        # ① 先降旧的（保留关联，只改标记与权重）
        if old_primary is not None and old_primary.knowledge_node_id != node.id:
            old_primary.is_primary = False
            # ★ 权重降到次要档而不是 0：
            #   0 会让它等同「无关」，而它其实是「也可能是这个点」。
            old_primary.weight = QuestionService.SECONDARY_WEIGHT
            old_primary.save(update_fields=["is_primary", "weight"])

        # ② 再升新的（已存在则升，不存在则建）
        defaults: dict[str, Any] = {
            "org_id": org_id, "is_primary": True,
            "weight": Decimal("1.00"), "source": source,
        }
        if target is not None:
            QuestionKnowledge.objects.for_org(org_id).filter(
                pk=target.id).update(**{k: v for k, v in defaults.items()
                                        if k != "org_id"})
            target.refresh_from_db()
            link = target
        else:
            link = QuestionKnowledge.objects.create(
                question=q, knowledge_node=node, **defaults)

        after = [
            {"node_id": x.knowledge_node_id,
             "node_code": getattr(x.knowledge_node, "code", ""),
             "is_primary": x.is_primary, "source": x.source}
            for x in QuestionKnowledge.objects.for_org(org_id)
            .filter(question=q).select_related("knowledge_node")
        ]

        audit_log.record_strict(
            A_QUESTION_KNOWLEDGE, q, operator_id, org_id=org_id,
            before={"links": before},
            after={"links": after, "primary_node_code": node.code,
                   "source": source,
                   **({"confidence": confidence}
                      if confidence is not None else {})},
            reason="知识点补标（任务级 → 知识点级）",
        )
        return {
            "question_id": q.id,
            "primary_node_id": node.id,
            "primary_node_code": node.code,
            "primary_node_name": node.name,
            "link_id": link.id,
            "changed": True,
            "before": before,
            "after": after,
        }

    # ══════════════════════════════════════════════════════════
    #  知识点补标 · 批量（2026-10-16：需求方口径 = 选点 → 批量勾题 → 覆盖）
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def set_primary_knowledge_batch(
        *,
        org_id: int,
        knowledge_node_id: int,
        question_ids: Iterable[int],
        operator_id: int | None = None,
        source: str = "TEACHER",
    ) -> dict[str, Any]:
        """批量把若干题的主知识点改成指定知识点（**覆盖**原值）。

        ★★ 两条设计决定，都是被上一轮的经验逼出来的：

        ① **逐题独立事务**，不是整批一个事务。
           老师勾 50 道，其中 3 道属于别的任务（跨任务挂点会被拒），
           那 47 道应当照常写进去。整批回滚只会让老师不知道
           「到底哪几道没成」，只能整批重来。

        ② **逐题写审计**（复用单题路径的 `A_QUESTION_KNOWLEDGE`）。
           批量不是「一次操作」，它是 N 次操作按一下按钮 ——
           只记一条汇总，事后就查不出「这题的点是谁改的」。

        ★ 返回分三桶：`updated`（真改了）/ `skipped`（本来就是它）/
          `failed`（被拒或出错，带原因）。**三类必须分开**：
          把 skipped 算成 updated 会让老师以为改了 50 道，其实一道没动。
        """
        # 去重且保持传入顺序：稳定输出便于对账
        seen: set[int] = set()
        ids: list[int] = []
        for qid in question_ids:
            try:
                n = int(qid)
            except (TypeError, ValueError):
                continue
            if n not in seen:
                seen.add(n)
                ids.append(n)

        updated: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        for qid in ids:
            try:
                with transaction.atomic():
                    res = QuestionEditService.set_primary_knowledge(
                        org_id=org_id, question_id=qid,
                        knowledge_node_id=knowledge_node_id,
                        operator_id=operator_id, source=source,
                    )
            except ZfError as exc:
                # ★ 业务拒绝（跨任务 / 题不存在 / 知识点不存在）——
                #   这是**正常路径**，不是 bug：把原因如实带回去。
                failed.append({
                    "question_id": qid,
                    "code": str(getattr(exc, "code", "") or ""),
                    "detail": str(getattr(exc, "detail", "") or exc)[:200],
                })
                continue
            except Exception as exc:  # noqa: BLE001
                # 意外错误也记账，否则前端会显示「成功 49 / 失败 0」而少了 1 道
                failed.append({
                    "question_id": qid, "code": "UNEXPECTED",
                    "detail": str(exc)[:200],
                })
                continue

            row = {
                "question_id": qid,
                "primary_node_code": res.get("primary_node_code"),
                "before": res.get("before"),
            }
            if res.get("changed"):
                updated.append(row)
            else:
                row["reason"] = res.get("reason", "")
                skipped.append(row)

        return {
            "knowledge_node_id": knowledge_node_id,
            "requested": len(ids),
            "updated": len(updated),
            "skipped": len(skipped),
            "failed": len(failed),
            "updated_items": updated,
            "skipped_items": skipped,
            "failed_items": failed,
        }

    @staticmethod
    @transaction.atomic
    def mark_difficulty(
        *,
        org_id: int,
        question_id: int,
        difficulty: int,
        operator_id: int | None = None,
    ) -> Question:
        """人工打难度标（`P1-100b`）。

        ★★★ 这个方法**刻意不复用 `update_question()`**，
          也**不要求** `EDITABLE_STATUSES` 里的状态。

        **为什么**：`EDITABLE_STATUSES` 那条限制的**理由**是
        「改题干会让**已发布试卷的快照与题库不一致**」——
        但 `PaperItem.snapshot_json` 里**已经冻结了难度**
        （见 `PaperService._build_snapshot` 的字段清单）。
        所以：

          · 改**题干/选项/答案** → 快照里的内容会过时 → **必须**撤回草稿
          · 改**难度**             → 快照里有自己那一份 → **不影响**已发布卷

        ★ 而 `update_question()` 会把 `difficulty_source` 写成
          `MANUAL_OVERRIDE`，本方法写 `MANUAL`（首次人工标 vs 覆盖系统值）。

        ★★ 若不这么做，`P1-100b` 就**不可用**：
          题库里 1945 道题绝大多数是 `APPROVED`，
          而打标页正是用来给它们标难度的 ——
          要求「先撤回草稿再标」等于让老师对 1945 道题各做两次操作。

        ★ 仍然做的两件事：
          ① 调 `q.sync_difficulty_band()` 同步档位 ——
             档位是**筛选与组卷的依据**，不同步会出现
             「改了难度但按难度筛选还是老结果」
          ② 记审计（`record_strict`）—— 难度影响组卷，
             谁改的要能追溯
        """
        q = QuestionService._must_get(org_id, question_id)

        lvl = int(difficulty)
        if not 1 <= lvl <= 5:
            raise ValidationFailed(detail="难度必须是 1–5 的整数")

        before = {
            "difficulty_manual": q.difficulty_manual,
            "difficulty_effective": str(q.difficulty_effective),
            "difficulty_band": q.difficulty_band,
            "difficulty_source": q.difficulty_source,
        }
        q.difficulty_manual = lvl
        q.difficulty_source = "MANUAL"
        q.difficulty_effective = Decimal(str(lvl))
        # ★ 用模型自己的 `sync_difficulty_band()`，不在这里重算阈值 ——
        #   阈值只在模型里维护一份（见 `update_question` 的同款注释）
        q.sync_difficulty_band(save=False)
        q.save(update_fields=[
            "difficulty_manual", "difficulty_source",
            "difficulty_effective", "difficulty_band", "updated_at",
        ])

        audit_log.record_strict(
            A_QUESTION_DIFFICULTY, q, operator_id, org_id=org_id,
            before=before,
            after={
                "difficulty_manual": q.difficulty_manual,
                "difficulty_effective": str(q.difficulty_effective),
                "difficulty_band": q.difficulty_band,
                "difficulty_source": q.difficulty_source,
            },
            reason="难度快速打标",
        )
        return q

    @staticmethod
    @transaction.atomic
    def revise_question(
        *,
        org_id: int,
        question_id: int,
        operator_id: int | None = None,
        reason: str = "",
    ) -> Question:
        """把已审核的题**撤回为草稿**，以便编辑。

        ★ 这是编辑已审核题目的**唯一**合法路径。
          直接改会让「题库变了而卷子没变」这件事无声发生。
        """
        q = QuestionService._must_get(org_id, question_id)
        if q.status == QuestionStatus.DRAFT:
            return q
        if q.status == QuestionStatus.ARCHIVED:
            raise ValidationFailed(detail="已归档的题不能撤回为草稿")

        before = {"status": q.status}
        q.status = QuestionStatus.DRAFT
        q.save(update_fields=["status", "updated_at"])
        audit_log.record_strict(
            A_QUESTION_STATUS, q, operator_id,
            before=before, after={"status": q.status},
            reason=reason or "撤回为草稿以便编辑",
        )
        return q

    @staticmethod
    @transaction.atomic
    def update_question(
        *,
        org_id: int,
        question_id: int,
        stem_text: str | None = None,
        answer: dict | None = None,
        options: list[dict] | None = None,
        explanation: str | None = None,
        difficulty: float | None = None,
        difficulty_source: str | None = None,
        cognitive_level: str | None = None,
        task_id: int | None = None,
        node_ids: list[int] | None = None,
        primary_node_id: int | None = None,
        operator_id: int | None = None,
        tags: list[str] | None = None,
        sub_questions: list[dict] | None = None,
        figure_order: list[int] | None = None,
        is_starred: bool | None = None,
        option_layout: str | None = None,
        figure_layout: str | None = None,
        allow_approved_in_place: bool = False,
    ) -> Question:
        """编辑题目。只改传入的字段。

        ★ 改题干会**重算 `stem_hash` 与 `simhash`**：
          不重算会让查重彻底失效——同一道题改几个字后
          既搜不到旧的相似题，也挡不住自己重复入库。
        """
        q = QuestionService._must_get(org_id, question_id)
        can_in_place = (
            allow_approved_in_place
            and q.status == QuestionStatus.APPROVED
            and (q.bank is None or q.bank.kind == QuestionBankKind.PRIVATE)
        )
        if q.status not in QuestionEditService.EDITABLE_STATUSES and not can_in_place:
            raise ZfError(
                ErrorCode.QUESTION_NOT_APPROVED,
                detail=(
                    f"当前状态 {q.status} 的题目不能直接编辑"
                    f"（只有 DRAFT / REJECTED 可改）。"
                    # ★★ 错误信息里**带上真实可调的路径**，不要只说
                    #   「请先调用 revise」——原来那句让老师无处可去：
                    #   服务方法 `revise_question()` 存在，而 HTTP 端点
                    #   当时**没有**。照着提示做只会再碰一次壁。
                    #   ★ 教训：错误信息里承诺的入口必须**真的存在**，
                    #     而且最好写成能直接照抄的路径。
                    f"请先调用 POST /api/v1/questions/{q.id}/revise/ "
                    f"撤回为草稿再改——否则已发布试卷的快照与题库会不一致"
                ),
                extra={"status": q.status,
                       "editable": sorted(
                           QuestionEditService.EDITABLE_STATUSES)},
            )

        before: dict[str, Any] = {}
        changed: list[str] = []

        # ★★ 整题的父题答案**不许单独改**（2026-11-07）。
        #   `answer` 是从 `sub_questions` 派生的（`{"sub": {no: 文本}}`），
        #   单独写它就会出现「各小问写着 3 分、父题答案写着另一套」——
        #   展示、判分、导出各读一处，而且谁都不报错。
        #   ★ 判据是「**改成了别的值**」而不是「传了 answer」：
        #     编辑界面会把原值一并回传，那种情况是空操作，不该被拦。
        if answer is not None and q.sub_questions:
            derived = QuestionService._sub_answer_of(q.sub_questions)
            if answer != derived and answer != q.answer:
                raise ValidationFailed(
                    detail=(
                        f"这道题是整题（{len(q.sub_questions)} 个小问），"
                        f"父题答案由各小问派生，不能单独改。"
                        f"要改答案请改对应小问的答案（小题增删改在录入/导入页）"
                    ),
                )

        if stem_text is not None:
            stem = stem_text.strip()
            if len(stem) < 5:
                raise ValidationFailed(
                    detail="题干不能为空且长度不少于 5 个字符")
            from apps.questionbank.stem import stem_hash as _sh

            from apps.questionbank.dedup import simhash as _sim
            before["stem_text"] = q.stem_text
            q.stem_text = stem
            q.stem_html = sanitize_html(stem)
            q.stem_hash = _sh(stem)
            q.simhash = _sim(stem)
            changed += ["stem_text", "stem_html", "stem_hash", "simhash"]

        if task_id is not None:
            before["task_id"] = q.task_id
            q.task_id = task_id
            changed.append("task_id")

        if difficulty is not None:
            before["difficulty_effective"] = str(q.difficulty_effective)
            q.difficulty_manual = int(round(difficulty))
            # ★★★ 两种「人工难度」要区分（设计文档 20 §四）：
            #
            #   `MANUAL`            —— **首次人工打标**（难度打标页）
            #   `MANUAL_OVERRIDE`   —— **覆盖已有的统计/AI 值**
            #                          （题库详情里改一道已有难度的题）
            #
            #   ★ 为什么必须区分：前者是「这道题以前没人定过难度」，
            #     后者是「系统算了一个值，老师不同意」。
            #     教研看「多少题是人工定的」时，两者的含义不同；
            #     而且 `MANUAL_OVERRIDE` 应当**保留被覆盖的原值**
            #     以便复核（那正是 `difficulty_stat` / `difficulty_ai`
            #     两个字段还在的原因）。
            #
            #   ★ `difficulty_source` 参数由调用方给（默认保持原行为
            #     `MANUAL_OVERRIDE`，不改变已有调用方的语义）。
            q.difficulty_source = difficulty_source or "MANUAL_OVERRIDE"
            q.difficulty_effective = Decimal(str(difficulty))
            # ★ 用模型自己的 `sync_difficulty_band()`，不要在这里重算阈值。
            #   阈值口径在模型里唯一维护；抄一份到这里，
            #   将来调阈值时必然漏改一处，表现为「手动改了难度但档位没变」。
            q.sync_difficulty_band(save=False)
            changed += ["difficulty_manual", "difficulty_source",
                        "difficulty_effective", "difficulty_band"]

        if cognitive_level is not None:
            # ★ 三态要分清：不传 = 不改；传 "" = 清空为未标注；
            #   传值 = 改成该档。合并成 truthy 判断的话，
            #   老师就永远没法把标错的层级去掉（只能改成另一个错的值）。
            from apps.common.constants import CognitiveLevel

            level = (cognitive_level or "").strip().upper()
            if level and level not in CognitiveLevel.values:
                raise ValidationFailed(
                    detail=f"认知层级取值不合法：{cognitive_level}"
                )
            before["cognitive_level"] = q.cognitive_level
            q.cognitive_level = level or None
            changed.append("cognitive_level")

        if explanation is not None:
            before["explanation_text"] = q.explanation_text
            q.explanation_text = explanation
            q.explanation_html = sanitize_html(explanation)
            changed += ["explanation_text", "explanation_html"]

        if tags is not None:
            from apps.questionbank.collections import normalize_tags

            before["tags"] = list(q.tags or [])
            q.tags = normalize_tags(tags)
            changed.append("tags")

        if is_starred is not None:
            before["is_starred"] = bool(q.is_starred)
            q.is_starred = bool(is_starred)
            changed.append("is_starred")

        # 答案与选项必须**一起**处理：答案的合法性依赖选项标签
        if options is not None or answer is not None:
            opts = options
            if opts is None:
                opts = [
                    {"label": o.label, "content_text": o.content_text,
                     "content_html": o.content_html}
                    for o in q.options.order_by("sort_order")
                ]
            labels = [str(o.get("label", "")).strip().upper() for o in opts]
            new_answer = answer if answer is not None else q.answer
            # ★ 判断题：从库里读出来的选项是空的（历史数据缺陷），
            #   或前端把空数组原样传回来 —— 都补规范选项，别让它继续空着。
            if q.type == QuestionType.TRUE_FALSE and not opts:
                from apps.common.constants import canonical_true_false_options

                opts = canonical_true_false_options()
                labels = [o["label"] for o in opts]
                if options is not None:
                    options = opts      # ★ 让下面的「重建选项」真的执行
            QuestionService._validate_answer(q.type, new_answer, labels)

            if options is not None:
                before["options"] = [
                    {"label": o.label, "content_text": o.content_text}
                    for o in q.options.order_by("sort_order")
                ]
                # ★★ `is_correct` 必须**从答案反推**，不能靠入参传。
                #
                #   这是创建路径的做法（见 `QuestionService.create_question`：
                #   `correct = set(_correct_labels(...))` 后
                #   `is_correct=label in correct`）。
                #
                #   更新路径原先漏了这一步，于是选项重建后
                #   **所有 `is_correct` 都变成默认值 False** ——
                #   而判分读的正是这个字段，后果是：
                #     改一次选项 → 这道题**所有答案都判错**。
                #
                #   ★ 而且它**不报错**：接口 200、选项看着也在，
                #     只有真去批改才发现全班都错。
                #     `answer` 是唯一权威，`is_correct` 是它的派生物。
                correct_labels = set(
                    QuestionService._correct_labels(q.type, new_answer)
                )
                QuestionOption.objects.for_org(org_id).filter(
                    question=q
                ).delete()
                from apps.questionbank.figures import option_attach_point as _opt_ap

                opt_figure_touched = False
                for i, o in enumerate(opts):
                    label = str(o.get("label", "")).strip().upper()
                    QuestionOption.objects.create(
                        org_id=org_id, question=q,
                        label=label,
                        content_text=o.get("content_text", "") or "",
                        content_html=sanitize_html(
                            o.get("content_html")
                            or o.get("content_text", "") or ""),
                        sort_order=i,
                        is_correct=label in correct_labels,
                    )
                    if "image_asset_id" in o and label:
                        ap = _opt_ap(label)
                        req_aid = o.get("image_asset_id")
                        cur_imgs = list(
                            QuestionImage.objects.for_org(org_id)
                            .filter(question_id=q.id, attach_point=ap)
                            .order_by("id")
                        )
                        if req_aid:
                            req_aid_int = int(req_aid)
                            if len(cur_imgs) == 1 and cur_imgs[0].asset_id == req_aid_int:
                                continue
                            for old_img in cur_imgs:
                                QuestionService.detach_figure(
                                    org_id=org_id,
                                    image_id=old_img.id,
                                    operator_id=operator_id,
                                    reason=f"编辑题目替换选项 {label} 配图",
                                )
                            new_img = QuestionService.attach_figure(
                                org_id=org_id,
                                question_id=q.id,
                                asset_id=req_aid_int,
                                attach_point=ap,
                                seq_in_question=i + 1,
                                src_path="TEACHER_UPLOAD",
                            )
                            QuestionService.confirm_figure(
                                org_id=org_id,
                                image_id=new_img.id,
                                method="TEACHER",
                                operator_id=operator_id,
                            )
                            opt_figure_touched = True
                        elif cur_imgs:
                            for old_img in cur_imgs:
                                QuestionService.detach_figure(
                                    org_id=org_id,
                                    image_id=old_img.id,
                                    operator_id=operator_id,
                                    reason=f"编辑题目移除选项 {label} 配图",
                                )
                            opt_figure_touched = True
                if opt_figure_touched:
                    q.sync_figure_counters(save=True)

            if sub_questions is not None:
                cleaned_subs = [dict(s) for s in sub_questions if isinstance(s, dict)]
                q.sub_questions = cleaned_subs
                changed.append("sub_questions")

            if figure_order is not None:
                for seq_idx, img_id in enumerate(figure_order, start=1):
                    QuestionImage.objects.for_org(org_id).filter(
                        question_id=q.id, pk=int(img_id)
                    ).update(seq_in_question=seq_idx)
                # ★★ **不要** `changed.append("options")`。
                #
                #   选项是**反向关系**（`QuestionOption.question` 的
                #   related_name），不是 `Question` 表上的物理列。
                #   把它放进 `save(update_fields=...)` 会让 Django 抛：
                #
                #     ValueError: The following fields do not exist in this
                #     model, are m2m fields, or are non-concrete fields: options
                #
                #   后果是 **任何带选项的 PATCH 都 500**，也就是
                #   「改选项」这个功能完全不可用 —— 而它正是题目编辑器
                #   最常用的操作之一。
                #
                #   ★ 选项在上面已经**单独落库**了（`QuestionOption.create`），
                #     不需要、也不该再借 `q.save()` 去写。

            if answer is not None:
                before["answer"] = q.answer
                q.answer = new_answer
                q.answer_text = QuestionService._answer_text(
                    q.type, new_answer)
                changed += ["answer", "answer_text"]

        if option_layout is not None:
            if option_layout not in ("", "1x4", "2x2", "1x1"):
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"不支持的 option_layout：{option_layout!r}",
                )
            before["option_layout"] = q.option_layout
            q.option_layout = option_layout
            changed.append("option_layout")

        if figure_layout is not None:
            from apps.common.constants import VALID_FIGURE_LAYOUTS
            if figure_layout not in VALID_FIGURE_LAYOUTS:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"不支持的 figure_layout：{figure_layout!r}",
                )
            before["figure_layout"] = q.figure_layout
            q.figure_layout = figure_layout
            changed.append("figure_layout")

        if changed:
            changed.append("updated_at")
            q.save(update_fields=list(dict.fromkeys(changed)))

        if node_ids is not None:
            # ★ 传 `primary_node_id=None` 时 link_knowledge 会**保留原主**
            #   （只要它还在列表里），不再无条件把第一个点设成主——
            #   否则老师只是加一个次要知识点，题的章节归属就被挪走了。
            QuestionService.link_knowledge(
                org_id=org_id, question_id=question_id,
                node_ids=list(node_ids),
                primary_node_id=primary_node_id,
                operator_id=operator_id,
            )

        if before:
            audit_log.record(
                A_QUESTION_UPDATE, q, operator_id,
                before=before, after={"changed": changed},
            )
        return q


#: 一次批量确认最多几张图。
#:
#: ★★ 为什么要有上限，而且必须是「超了整批拒绝」而不是「悄悄分批跑完」：
#:   `suspicious_speed` 的判据是 `viewed_seconds / 图数`。一次确认 200 张，
#:   分母大到怎么算都远小于 2 秒，于是**每一批都会被标可疑** ——
#:   而这个信号的全部价值就在于「少数批次可疑」。
#:   全都可疑等于全都不可疑，等于这个判据没做。
#:   （界面上一次框选能选中的数量本来也在 20 上下。）
MAX_BATCH_CONFIRM = 50

#: 每张图平均停留少于这么多秒 → 标 `suspicious_speed`。
#: ★ 取值来自 A34 的阈值口径（`viewed_seconds / 图数 < 2s`），不要在别处再写一遍。
SUSPICIOUS_SECONDS_PER_FIGURE = 2.0


class FigureService:
    """配图确认 / 驳回 / 重绑 / 重裁 / 换图 / 批量确认（视图层入口）。"""

    #: 动作 → `QuestionImage.confirm_method` 取值
    METHOD_OF: dict[str, str] = {
        "CONFIRM": "CLICK",
        "REJECT": "CLICK",
        "REBIND": "CLICK",
        "RECROP": "RECROP",
        # ★ 手动截图与换图的差别不是「方法名不同」，是**能不能核对这块是从哪来的**：
        #   · `MANUAL_CAPTURE` 必须带 `crop`（从原卷页的哪一块截的）——
        #     不带就是一上来历不明的图，而它会印进作业发给学生
        #   · `REPLACE` 必须有 `asset_id`（换成哪一张）
        #   两者都**同时完成确认**（`img.confirm()`），不设「换完还要再点确认」
        #   两步 —— 多一步的后果是老师换完图就关页面，图停在 PENDING，
        #   题从此不可组卷，而界面上看不出任何异常。
        "MANUAL_CAPTURE": "MANUAL_CAPTURE",
        "REPLACE": "REPLACE",
    }

    @staticmethod
    @transaction.atomic
    def _swap_asset(
        *,
        org_id: int,
        img: "QuestionImage",
        new_asset_id: int,
        method: str,
        operator_id: int | None = None,
        operator=None,
        crop_box: dict | None = None,
    ) -> None:
        """把一张配图的 asset 换成新的，同时完成确认。

        为什么单独一个方法（而不是在 `handle_action` 里写两遍）
        ------------------------------------------------------
        `MANUAL_CAPTURE` 与 `REPLACE` 只差「要不要 crop 证据」，
        换 asset 的四件事完全一样。写两遍必然在某一版里分叉，
        而分叉的表现是「手动截图会把 `ref_count` 减对、换图不会」——
        次数错了不报错，只在某天 `delete_asset()` 该拒的时候没拒，
        已发布的试卷配图变成死链。

        四个必须一起做的动作
        --------------------
        1. **新 asset 加一次引用**（`attach`）：挂在题上了就得计数
        2. **旧 asset 释放一次引用**（`detach`）：★ 顺序必须是**先加后减** ——
           先减的话中间态 `ref_count` 可能掉到 0，此时若有并发的
           `delete_asset()` 就会把旧图删掉，而新图还没挂上
        3. **清掉描述旧图内容的字段**（`figure_category` / `description` /
           `text_inside`）：它们描述的是**旧那张图**，换了图还留着，
           后续按分类筛图、按 `text_inside` 做图文检索都会命中错的东西
        4. **留一条回源线索**（`source_ref.replaced_from_asset_id`）：
           图显示不对时（水印、旧版本、裁切区域错）这是唯一追溯入口

        ★ 不写 `origin_image`：它表示**跨题借用**（指回另一道题的那张图）。
          换图的前一状态不是独立的行，没法指 —— 硬指会指向不存在的实体。
        """
        from apps.media.models import Asset
        from apps.media.services import MediaService

        if not Asset.objects.for_org(org_id).filter(pk=new_asset_id).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="要换上的资源不存在")

        old_asset_id = img.asset_id
        if int(new_asset_id) == int(old_asset_id):
            # ★ 同号换图必须拒，不能「照做」：`attach` 与 `detach` 各一次
            #   会把 `ref_count` 抵消成原值（看起来没毛病），
            #   但 `crop_history` 与审计里会多出一条「换过图」的记录 ——
            #   事后复盘时会去找一张根本不存在的新图。
            raise ZfError(
                ErrorCode.FIGURE_BATCH_CONFIRM_REJECTED,
                detail="新旧配图是同一张，不需要换",
            )

        img.asset_id = int(new_asset_id)
        img.source_ref = {
            **(img.source_ref or {}),
            "replaced_from_asset_id": old_asset_id,
        }
        # 旧图的文字描述必须清掉（新图还没看过，不能继承旧图的描述）
        img.figure_category = ""
        img.description = ""
        img.text_inside = []
        img.save(update_fields=[
            "asset", "source_ref", "figure_category", "description",
            "text_inside", "updated_at",
        ])

        MediaService.attach(org_id=org_id, asset_id=int(new_asset_id), count=1)
        MediaService.detach(org_id=org_id, asset_id=old_asset_id, count=1)

        img.confirm(method=method, user=operator, crop_box=crop_box)

    @staticmethod
    @transaction.atomic
    def handle_action(
        *,
        org_id: int,
        figure_id: int,
        action: str,
        operator_id: int | None = None,
        operator=None,
        question_id: int | None = None,
        crop: list[float] | None = None,
        asset_id: int | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """处理一次配图操作。

        ★ `REBIND` 与 `RECROP` 的区别：
          · `REBIND` 改的是**归属**（这张图属于哪道题）——
            归属错了会让一道题缺图、另一道题多图
          · `RECROP` 改的是**内容**（裁切框）——
            裁错了会把邻题的图切进来

          两者都要记审计：配图归属错误是「题目看起来正常但图不对」，
          老师批改时才可能发现。

        ★★ `operator` 必须传（User 实例），只传 `operator_id` 不够：
          `img.confirm(user=operator)` 才是写 `confirmed_by` 的地方，
          而 `operator_id` 只进审计。早先视图层只传了 id，
          于是**通过 HTTP 确认的配图，确认人一列永远是空** ——
          而「这张图谁看过」正是事后追责与批量确认抽检的唯一依据。
          这种错不抛异常，只在需要它的时候才被发现：查不到人。
        """
        img = QuestionImage.objects.for_org(org_id).filter(
            pk=figure_id
        ).select_related("question").first()
        if img is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")

        before = {
            "review_status": img.review_status,
            "question_id": img.question_id,
            # ★ 必须记 asset：不记的话「换了图」在审计里与「普通确认」
            #   长得一模一样（都是 PENDING → CONFIRMED），
            #   而换图改的是**印给学生看的那张图**
            "asset_id": img.asset_id,
        }

        if action == "CONFIRM":
            QuestionService.confirm_figure(
                org_id=org_id, image_id=figure_id,
                method=FigureService.METHOD_OF["CONFIRM"],
                operator_id=operator_id,
                operator=operator,
            )
        elif action == "MANUAL_CAPTURE":
            # 手动截图：必须带 crop，否则「这块是从哪儿截的」无从核对
            if not crop:
                raise ValidationFailed(
                    detail="手动截图需要传 crop=[x, y, w, h]（相对比例 0–1）")
            if not asset_id:
                raise ValidationFailed(detail="手动截图需要传 asset_id（截出来的图）")
            box = {"x": crop[0], "y": crop[1], "w": crop[2], "h": crop[3]}
            FigureService._swap_asset(
                org_id=org_id, img=img, new_asset_id=int(asset_id),
                method=FigureService.METHOD_OF["MANUAL_CAPTURE"],
                operator_id=operator_id, operator=operator, crop_box=box,
            )
            img.question.sync_figure_counters()
        elif action == "REPLACE":
            if not asset_id:
                raise ValidationFailed(detail="换图需要传 asset_id")
            FigureService._swap_asset(
                org_id=org_id, img=img, new_asset_id=int(asset_id),
                method=FigureService.METHOD_OF["REPLACE"],
                operator_id=operator_id, operator=operator,
            )
            img.question.sync_figure_counters()
        elif action == "REJECT":
            img.review_status = FigureReviewStatus.DELETED
            img.confirmed_by_id = operator_id
            img.confirmed_at = timezone.now()
            img.save(update_fields=["review_status", "confirmed_by",
                                    "confirmed_at", "updated_at"])
            # ★ 删图后要同步题目的 `figure_count` / `has_figure`：
            #   不同步会让「未确认配图阻断入库/定稿」那条保证失效——
            #   因为闸门判据是 `has_figure` 与配图状态。
            img.question.sync_figure_counters()
        elif action == "REBIND":
            target = question_id or img.question_id
            q = QuestionService._must_get(org_id, target)
            img.question = q
            img.review_status = FigureReviewStatus.PENDING
            img.binding_method = "MANUAL"
            img.save(update_fields=["question", "review_status",
                                    "binding_method", "updated_at"])
            img.question.sync_figure_counters()
            # ★ 改绑后**原题**的计数也要同步：不同步的话原题会
            #   一直以为自己有图，「未确认配图阻断定稿」的闸门就失效了。
            if target != before["question_id"]:
                from apps.questionbank.models import Question as _Q

                old = _Q.objects.for_org(org_id).filter(
                    pk=before["question_id"]).first()
                if old is not None:
                    old.sync_figure_counters()
        elif action == "RECROP":
            if not crop:
                raise ValidationFailed(
                    detail="RECROP 需要传 crop=[x, y, w, h]（相对比例 0–1）")
            box = {"x": crop[0], "y": crop[1], "w": crop[2], "h": crop[3]}
            QuestionService.confirm_figure(
                org_id=org_id, image_id=figure_id,
                method=FigureService.METHOD_OF["RECROP"],
                operator_id=operator_id,
                operator=operator,
                crop_box=box,
            )
        else:
            raise ValidationFailed(detail=f"未知动作 {action!r}")

        img.refresh_from_db()
        audit_log.record_strict(
            A_FIGURE_CONFIRM, img, operator_id,
            before=before,
            after={"review_status": img.review_status,
                   "question_id": img.question_id,
                   "asset_id": img.asset_id,
                   "confirm_method": img.confirm_method,
                   "action": action},
            reason=reason or f"配图操作 {action}",
        )
        return {
            "id": img.id,
            "question_id": img.question_id,
            "review_status": img.review_status,
            # ★ 返回新 asset：换过图之后前端必须换缩略图，
            #   不换的话老师会以为「换了没生效」，然后再换一次
            "asset_id": img.asset_id,
            "confirm_method": img.confirm_method,
            "action": action,
        }

    @staticmethod
    @transaction.atomic
    def batch_confirm(
        *,
        org_id: int,
        figure_ids: list[int],
        operator_id: int | None = None,
        operator=None,
        viewed_seconds: float | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """一次确认一批配图，并把「停留了多久」留成证据（A34）。

        四类非法条件**整批拒绝**（不是「跳过那一张、其余照做」）
        --------------------------------------------------------
        1. 空列表 / 超过 `MAX_BATCH_CONFIRM`
        2. 有 id 不存在或不属于本机构
        3. 有图已经是「判定为非配图」（`DELETED`）——
           再确认它等于说「它不是图，是图」，自相矛盾
        4. 有图所在题已被**已定稿**试卷引用 ——
           改它等于改一份已经定稿、可能已经印出去的卷面

        ★ 为什么整批拒绝而不是跳过一次：老师点的是「确认这 12 张」。
          跳掉 1 张却返回成功，他会以为 12 张都确认了，
          而那 1 张所在的题**仍然不可组卷** —— 而界面上看不出任何异常，
          下次发现是「这道题怎么也抽不出来」的时候，早就忘了点过这一下。

        幂等：已经 `CONFIRMED` 的**跳过**并计入 `skipped`，不刷新 `confirmed_at`。
        ★ 刷新确认时间是错的：「谁在什么时候确认的」会变成
          「最后一次有人批量点确认的时间」，那个时间点他可能根本没打开这张图。

        `viewed_seconds` 不传时**不判**可疑（记为 `None`），不假装有证据
        ---------------------------------------------------------------
        「没计时」与「看得很快」是两件事。把没计时写成 `suspicious_speed=False`
        是静默降级；写成 `True` 是诬告。如实记 `None`，
        让 `confirm_evidence` 自己说明「这一批没有计时依据」。
        """
        from apps.paper.models import PaperItem, PaperStatus

        ids = list(dict.fromkeys(int(x) for x in (figure_ids or [])))
        if not ids:
            raise ZfError(
                ErrorCode.FIGURE_BATCH_CONFIRM_REJECTED,
                detail="没有选中任何配图",
            )
        if len(ids) > MAX_BATCH_CONFIRM:
            raise ZfError(
                ErrorCode.FIGURE_BATCH_CONFIRM_REJECTED,
                detail=(
                    f"一次最多确认 {MAX_BATCH_CONFIRM} 张，本次选了 "
                    f"{len(ids)} 张。分几次确认"
                ),
            )

        imgs = list(
            QuestionImage.objects.for_org(org_id)
            .filter(pk__in=ids)
            .select_related("question")
        )
        if len(imgs) != len(ids):
            missing = sorted(set(ids) - {i.id for i in imgs})
            # ★ 400 而不是 404：这是一批里的局部问题，
            #   报 404 会让前端以为「这个端点不存在」。真正的原因写在 detail 里。
            raise ZfError(
                ErrorCode.FIGURE_BATCH_CONFIRM_REJECTED,
                detail=f"有 {len(missing)} 张配图不存在或不属于本校：{missing[:10]}",
            )

        already_deleted = [i.id for i in imgs
                           if i.review_status == FigureReviewStatus.DELETED]
        if already_deleted:
            raise ZfError(
                ErrorCode.FIGURE_BATCH_CONFIRM_REJECTED,
                detail=(
                    f"有 {len(already_deleted)} 张已被判定为非配图，"
                    f"不能再确认：{already_deleted[:10]}"
                ),
            )

        qids = {i.question_id for i in imgs if i.question_id}
        finalized = sorted(
            set(
                PaperItem.objects
                .filter(question_id__in=qids,
                        paper__status=PaperStatus.FINALIZED)
                .values_list("question_id", flat=True)
            )
        )
        if finalized:
            raise ZfError(
                ErrorCode.FIGURE_BATCH_CONFIRM_REJECTED,
                detail=(
                    f"有 {len(finalized)} 道题的试卷已定稿，配图不能再批量确认："
                    f"题 id {finalized[:10]}"
                ),
            )

        todo = [i for i in imgs
                if i.review_status != FigureReviewStatus.CONFIRMED]
        skipped = [i.id for i in imgs
                   if i.review_status == FigureReviewStatus.CONFIRMED]

        per_figure = None
        suspicious = False
        if viewed_seconds is not None and todo:
            per_figure = round(float(viewed_seconds) / len(todo), 3)
            suspicious = per_figure < SUSPICIOUS_SECONDS_PER_FIGURE

        evidence = {
            "criteria": {
                "max_batch": MAX_BATCH_CONFIRM,
                "suspicious_seconds_per_figure": SUSPICIOUS_SECONDS_PER_FIGURE,
            },
            "viewed_seconds": (None if viewed_seconds is None
                               else round(float(viewed_seconds), 3)),
            "count": len(todo),
            "per_figure_seconds": per_figure,
            "suspicious_speed": suspicious,
        }

        now = timezone.now()
        for img in todo:
            img.review_status = FigureReviewStatus.CONFIRMED
            img.confirm_method = FigureConfirmMethod.BATCH
            img.confirmed_by = operator
            img.confirmed_at = now
            img.confirm_evidence = evidence
            img.save(update_fields=[
                "review_status", "confirm_method", "confirmed_by",
                "confirmed_at", "confirm_evidence", "updated_at",
            ])
        # ★ 确认不改变「有没有图」，所以**不调** `sync_figure_counters()`：
        #   在这里调一次会让每条批量确认都写 N 次空 UPDATE，
        #   而同步的唯一触发点是挂图/解挂/驳回（那才是计数真的变了）。

        if todo:
            audit_log.record_strict(
                A_FIGURE_BATCH_CONFIRM,
                # ★ target 用 `(type, 0)`：批量操作没有单一对象，
                #   硬指向第一张图的题会让事后查「这次批量确认动了谁」查不全。
                #   完整 id 清单在 `after.figure_ids` 里。
                ("question_image_batch", 0),
                operator_id,
                org_id=org_id,
                before={"confirmed": 0},
                after={
                    "figure_ids": [i.id for i in todo],
                    "count": len(todo),
                    "suspicious_speed": suspicious,
                    "per_figure_seconds": per_figure,
                },
                reason=(reason or f"批量确认 {len(todo)} 张配图")[:200],
            )

        return {
            "confirmed": len(todo),
            "skipped": len(skipped),
            "skipped_ids": skipped,
            "suspicious_speed": suspicious,
            "viewed_seconds": evidence["viewed_seconds"],
            "per_figure_seconds": per_figure,
            "ids": [i.id for i in todo],
        }


# ══════════════════════════════════════════════════════════════
#  题组（材料题 / 分析题）
# ══════════════════════════════════════════════════════════════


class QuestionGroupService:
    """题组的创建与维护。

    ★ 题组与小题的关系是 `Question.group` 外键 + `group_seq`。
      一期只做「建组 + 挂小题 + 组内查看」；**组级组卷**（把整组作为
      一道大题抽进试卷）在下一步接入 `PaperItem` 时实现。
    """

    @staticmethod
    @transaction.atomic
    def create_group(
        *,
        org_id: int,
        course_id: int,
        created_by_id: int,
        kind: str = QuestionGroupKind.MATERIAL,
        task_id: int | None = None,
        stem_text: str = "",
        figure_asset_ids: list[int] | None = None,
    ) -> QuestionGroup:
        from apps.common.sanitize import sanitize_html

        stem = (stem_text or "").strip()
        if not stem:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="材料题干不能为空")
        return QuestionGroup.objects.create(
            org_id=org_id,
            course_id=course_id,
            task_id=task_id,
            kind=kind,
            stem_text=stem,
            stem_html=sanitize_html(stem),
            figure_asset_ids=list(figure_asset_ids or []),
            created_by_id=created_by_id,
        )

    @staticmethod
    def answer_text(group) -> str:
        """整组的按小问答案：`(1) A\\n(2) 3.5mm`。

        ★★ B3（2026-11-04）：一题多问的答案要能**按小问读出**。
          在「保留题组 + N 道小题」的结构下，答案本来就分存在每道小题的
          `answer` 里；这个函数只负责按 `group_seq` 拼成一份可读文本，
          **不复制、不改写**任何子题答案 —— 复制就是第二份事实源，
          老师改了一处、另一处还是旧的，而且不报错。

        ★ 复用 `answer_text_of()`：不另写一套「答案怎么展示」，
          否则卷面（小题各自）与答案页（整组）会慢慢对不上。
        ★ 没有答案的小问**整行不出**（不输出 `(2) `）：
          空行会让老师以为那题答案是空的，而不是「还没录」。
        """
        from apps.questionbank.answer_text import answer_text_of

        children = list(
            group.questions.filter(deleted_at__isnull=True)
            .order_by("group_seq", "id")
        )
        lines: list[str] = []
        for i, q in enumerate(children, 1):
            text = answer_text_of(q.type, q.answer or {}).strip()
            if not text:
                continue
            seq = q.group_seq or i
            lines.append(f"({seq}) {text}")
        return "\n".join(lines)

    @staticmethod
    def list_by_task(*, org_id: int, task_id: int) -> list[QuestionGroup]:
        return list(
            QuestionGroup.objects.for_org(org_id)
            .filter(task_id=task_id)
            .prefetch_related("questions")
            .order_by("id")
        )

    @staticmethod
    @transaction.atomic
    def delete_group(
        *, org_id: int, group_id: int, operator_id: int | None = None,
        force: bool = False,
    ) -> None:
        """删除题组。

        ★★ 组里还有小题时**拒绝**（不能靠数据库 PROTECT —— 题组是软删模型，
          `delete()` 只打删除标记，不会触发 PROTECT）。这条校验必须显式做：
          否则「删掉题组」之后，小题成了没有材料、又不在组卷池的孤儿。
        """
        g = QuestionGroup.objects.for_org(org_id).filter(pk=group_id).first()
        if g is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题组不存在")
        n = g.questions.count()
        if n and not force:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"题组里还有 {n} 道小题，请先删除小题（或整组丢弃）",
            )
        if force:
            for q in g.questions.all():
                q.deleted_at = timezone.now()
                q.save(update_fields=["deleted_at"])
        g.delete()
