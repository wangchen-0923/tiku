"""题目、选项、配图、题目关系 · 视图层。

职责：参数校验、权限、调 Service/Selector、序列化。
★ 禁止业务计算、禁止直接 ORM 写。

★★ 视图层的三件事，一以贯之：

    1. **取 org_id 只从 request 走**（`request.user.org_id`），
       绝不受理 body/query 里的 `org_id`——那是越权入口
    2. **写操作一律调 Service**，读操作调 Selector
    3. **不吞异常**：`ZfError` 由全局 exception_handler 转成统一错误结构，
       在这里 `except` 再包一层会让「业务分支」与「真错误」混在一起
"""

from __future__ import annotations

from rest_framework import status
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.pagination import StandardPagination
from apps.common.scoping import (
    assert_content_writable,
    can_read_question,
    scope_assets,
)
from apps.common.permissions import (
    IsSchoolAdmin,
    IsTeacherAccount,
)
from apps.common.responses import created, ok
from apps.questionbank.selectors import QuestionSelector
from apps.questionbank.serializers import (
    FigureAttachSerializer,
    FigureBatchConfirmSerializer,
    FigureConfirmSerializer,
    MarkDifficultySerializer,
    PublicBatchReviewSerializer,
    PublicDownloadSerializer,
    QuestionApproveSerializer,
    QuestionCreateSerializer,
    QuestionDetailSerializer,
    QuestionDiscardSerializer,
    QuestionKnowledgeQueueSerializer,
    QuestionListSerializer,
    QuestionMarkSerializer,
    QuestionReviseSerializer,
    QuestionSubmitPublicSerializer,
    GenerateExplanationSerializer,
    SetPrimaryKnowledgeBatchSerializer,
    SetPrimaryKnowledgeSerializer,
    QuestionUpdateSerializer,
)
from apps.questionbank.services import (
    FigureService,
    QuestionBankService,
    QuestionEditService,
    QuestionService,
)


def _org_id(request: Request) -> int:
    """从认证信息取机构 id。

    ★★ 只从 `request.user` 取，**绝不**读 query/body 里的 org_id。
      受理调用方自报的 org_id 等于让任何人访问任何机构的数据——
      而且这种漏洞在功能测试里完全看不出来（同一个测试账号
      传自己的 org_id 一切正常）。
    """
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN,
            detail="当前账号未绑定机构，无法访问题库",
        )
    return int(org_id)


def _assert_question_writable(request: Request, pk: int) -> None:
    """取题 + 校验写权限。**所有「改已有题」的端点都走这里**。

    ★ 为什么不各自写一遍：判据一旦分叉，漂移时**不报错**——
      有的端点拦、有的不拦，而后者只在越权时才体现出来，
      功能测试全绿。判据只有 `assert_content_writable` 一份，
      这里只负责「先取到题」这一件共同的准备工作。
    """
    q = QuestionSelector.get(_org_id(request), pk)
    if q is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
    assert_content_writable(request.user, q, what="该题目", question_id=pk)


def _assert_figure_writable(request: Request, figure_id: int) -> None:
    """配图端点的 `pk` 是**图 id**，先换成它所属的题，再判归属。

    ★ 不能拿配图自己去判：`QuestionImage` 没有 `created_by`，它的归属
      是**题**的。按图的字段判会恒定放行或恒定拒绝，而且不报错——
      正是本项目最常见的静默降级形态。
    """
    from apps.questionbank.models import QuestionImage

    img = (
        QuestionImage.objects.filter(pk=figure_id, deleted_at__isnull=True)
        .select_related("question")
        .first()
    )
    if img is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")
    assert_content_writable(
        request.user, img.question, what="该题目的配图", figure_id=figure_id,
    )


def _assert_questions_writable(request: Request, question_ids: list[int]) -> None:
    """批量版：**任一题不属于自己就整批拒绝**，不做静默过滤。

    ★ 静默过滤（只处理自己有权的、跳过其余）看起来更"友好"，实际更坏：
      老师点了「批量关联知识点」，界面提示成功，而其中一半被跳过、
      一句提示都没有。宁可整批 403 让他知道「这里面有不属于你的题」。
    """
    ids = [int(i) for i in question_ids]
    if not ids:
        return
    rows = list(
        QuestionSelector.list_questions(_org_id(request)).filter(pk__in=ids)
    )
    found = {q.pk for q in rows}
    missing = [i for i in ids if i not in found]
    if missing:
        raise ZfError(
            ErrorCode.COMMON_NOT_FOUND,
            detail=f"{len(missing)} 道题目不存在或不在本机构",
            extra={"missing": missing[:20]},
        )
    for q in rows:
        assert_content_writable(request.user, q, what="该题目",
                                question_id=q.pk)


def _assert_figures_writable(request: Request, figure_ids: list[int]) -> None:
    """批量配图版，规则同上：先确认都存在，再逐条判归属。"""
    from apps.questionbank.models import QuestionImage

    ids = [int(i) for i in figure_ids]
    if not ids:
        return
    rows = list(
        QuestionImage.objects.filter(pk__in=ids, deleted_at__isnull=True)
        .select_related("question")
    )
    found = {img.pk for img in rows}
    missing = [i for i in ids if i not in found]
    if missing:
        raise ZfError(
            ErrorCode.COMMON_NOT_FOUND,
            detail=f"{len(missing)} 张配图不存在",
            extra={"missing": missing[:20]},
        )
    for img in rows:
        assert_content_writable(request.user, img.question,
                                what="该题目的配图", figure_id=img.pk)


# ══════════════════════════════════════════════════════════════
#  题目
# ══════════════════════════════════════════════════════════════

#: 算失分率的最小作答人次。低于它只报次数、不报比例。
#: ★ 与 `ItemStat.MIN_SAMPLES`（30，用来判定题目好坏的难度/区分度）**不是一回事**：
#:   这里只给老师一个「这题学生错多少」的参考，10 人以上就有意义。
#:   本地库实测 ItemStat 最大 n=1，这条闸门会让大多数题显示「样本不足」——
#:   那是**事实**，不是缺陷：报「失分 100%」才是骗人。
USAGE_RATE_MIN_N = 10


def _usage_map(org_id: int, qids: list[int]) -> dict[int, dict]:
    """一批题目的使用情况（一次查询覆盖整页，不做 N+1）。

    ★★ 两个数**口径不同，不能互相替代**：

      `used_papers`  `PaperItem` 里出现过的**不同试卷数** —— 回答「我组过这题吗」，
                     包含组了但还没考的卷子。
      `exam_count`   `ItemStat` 的场次数 —— 回答「这题考过几次」，只有考过才有
                     学生表现可参考。
      `lost_rate`    `1 - Σ(p·n)/Σn` —— 只累加 `n >= USAGE_RATE_MIN_N` 的场次，
                     `p` 是 `mean / max_score`（得分率），所以失分率 = 1 - p。
    """
    from django.db.models import Count

    from apps.analytics.models import ItemStat
    from apps.paper.models import PaperItem

    if not qids:
        return {}

    used: dict[int, int] = {}
    for row in (
        PaperItem.objects.for_org(org_id)
        .filter(question_id__in=qids)
        .values("question_id")
        .annotate(n=Count("paper_id", distinct=True))
    ):
        used[int(row["question_id"])] = int(row["n"])

    exams: dict[int, set[int]] = {}
    num: dict[int, float] = {}
    den: dict[int, int] = {}
    for row in (
        ItemStat.objects.for_org(org_id)
        .filter(paper_item__question_id__in=qids)
        .values("paper_item__question_id", "assignment_id", "n", "p")
    ):
        qid = int(row["paper_item__question_id"])
        exams.setdefault(qid, set()).add(row["assignment_id"])
        n = int(row["n"] or 0)
        p = row["p"]
        # ★ 样本不足 / 没有 p 的场次两种都不进失分率，但**场次仍算**：
        #   「考过 1 次 · 样本不足」这句话依赖 exam_count 有这个 1。
        if n < USAGE_RATE_MIN_N or p is None:
            continue
        num[qid] = num.get(qid, 0.0) + float(p) * n
        den[qid] = den.get(qid, 0) + n

    out: dict[int, dict] = {}
    for qid in qids:
        d = den.get(qid, 0)
        out[qid] = {
            "used_papers": used.get(qid, 0),
            "exam_count": len(exams.get(qid, ())),
            "lost_rate": round(1 - num[qid] / d, 4) if d else None,
            # 让前端能区分「没有成绩」和「样本不够算比例」
            "rate_min_n": USAGE_RATE_MIN_N,
        }
    return out


class QuestionListCreateView(APIView):
    """`GET /api/v1/questions/` 列表 · `POST` 新建。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        """题库列表。

        支持的筛选（都可组合）：
          `type` / `status` / `difficulty_band` / `course_id` / `chapter_id`
          / `task_id` / `node_id`
          / `keyword`（题干模糊）/ `source_type` / `has_figure`
          / `figure_pending=1`（配上图待确认的题，见下）
          / `bank=private|public`（双轨，默认 private）
          / `unused=1`（只看**没组过卷**的题）
          `only_usable=true` 只返回**可用于组卷**的题

        ★ `only_usable=true` 是关键筛选：它走
          `QuestionSelector.usable_for_paper()`——**三个不可绕过保证之一
          的唯一取数入口**（排除 DRAFT 与未确认配图）。
          前端在「组卷选题」界面上必须传它。

        ★★ `bank`（2026-10-21 双轨，U16 双 Tab 的数据源）：

          - `private`（**默认**）：本校私有题，且按「本人创建 + 学校公共」
            收窄。默认值放在这里而不是选择器里——见 `list_questions` 的说明。
          - `public`：平台公共库**已审核**的题。**不收窄创建人**：
            公共库的存在意义就是给全平台的老师浏览。
            安全性由 `for_org()` 保证（只有 APPROVED 放行）。

          ★ 单独的 `all` **不支持**：私有列表要按创建人收窄、公共列表不收窄，
            两者拼进一个 QuerySet 就必须用 `|` 做 union，
            而 union 与分页/排序/`distinct` 的组合在 DRF 分页器下
            会出现「第 2 页重复第 1 页」这类问题。
            真要「一起搜」时应当做成两次请求，而不是一个脆弱的 SQL。

        ★★ `figure_pending=1`（2026-10-21，首页工作台 U25 需要它）：
          配图未确认的题**进不了组卷池**，而它本身在题库列表里
          看起来和正常题一模一样 —— 老师只会在「组卷时说题不够」时
          间接感受到它。这个筛选就是那个待办的可点击入口。

          判据用 `FIGURE_BLOCKING_STATUSES`（与 `usable_for_paper()`
          同一份常量），用 `Exists` 子查询而不是 `exclude(images__...)`：
          后者在多张配图时会因 SQL 的 join 语义变成「只要有一张已确认就
          排除整题」，与单题属性的判据不一致。
        """
        org_id = _org_id(request)
        q = request.query_params

        # ── 双轨：默认私有 ──
        bank_kind = (q.get("bank") or "private").strip().lower()
        if bank_kind not in ("private", "public"):
            raise ValidationFailed(
                detail=f"bank 只支持 private / public，收到 {bank_kind!r}"
            )
        is_public = bank_kind == "public"

        only_usable = q.get("only_usable") in ("1", "true", "True")
        if is_public and only_usable:
            # ★ 显式拒绝而不是返回空列表：空列表会让前端显示
            #   「没有可组卷的题」，老师会以为公共库是空的。
            raise ValidationFailed(
                detail="公共题不能直接组卷，请先下载到本校私有库"
            )

        if only_usable:
            qs = QuestionSelector.usable_for_paper(
                org_id,
                course_id=_int_or_none(q.get("course_id")),
                chapter_ids=_int_list(q.get("chapter_id")),
                task_ids=_int_list(q.get("task_id")),
                node_ids=_int_list(q.get("node_id")),
                question_types=_str_list(q.get("type")),
                difficulty_bands=_str_list(q.get("difficulty_band")),
                cognitive_levels=_str_list(q.get("cognitive_level")),
                keyword=(q.get("keyword") or "").strip(),
                has_figure=_bool_or_none(q.get("has_figure")),
                quality_issue=(q.get("quality_issue") or "").strip(),
            )
        else:
            qs = QuestionSelector.list_questions(
                org_id,
                course_id=_int_or_none(q.get("course_id")),
                chapter_ids=_int_list(q.get("chapter_id")),
                question_types=_str_list(q.get("type")),
                statuses=_str_list(q.get("status")),
                difficulty_bands=_str_list(q.get("difficulty_band")),
                cognitive_levels=_str_list(q.get("cognitive_level")),
                task_ids=_int_list(q.get("task_id")),
                node_ids=_int_list(q.get("node_id")),
                source_types=_str_list(q.get("source_type")),
                keyword=(q.get("keyword") or "").strip(),
                has_figure=_bool_or_none(q.get("has_figure")),
                bank_kind="PUBLIC" if is_public else "PRIVATE",
                quality_issue=(q.get("quality_issue") or "").strip(),
            )

        if not is_public:
            # ★★ 私有库：教师**只看自己建的**（2026-11-22 口径回归）。
            #
            #   曾经这里是 `scope_owned_or_public`（自己的 + 学校账户建的 +
            #   无主的）。那个写法是为了「教师登录后别一题都没有」，
            #   但它把「可见」放到了「可写」前面 —— 列表能看见的题，
            #   PATCH/DELETE 也就能改能删（当时两处都不校验 created_by）。
            #   实测：教师能改掉学校账户的草稿题、能删掉它。
            #
            #   模块头的定稿（2026-10-21）本来就写着「教师只看 created_by=自己，
            #   要共享走公共题库（上传→审核→全校可见）」。所以这里换回
            #   `scope_queryset`，与 `can_access_content` 同一口径：
            #   **看得见的一定改得动，看不见的一定改不动**。
            #
            #   ★ 学校统一导入的存量题已归到学校账户名下（见
            #     `scripts/migrate_content_to_school_account.py`），
            #     教师需要时从「公共题库」下载到本校私有库，那是另一条路。
            #
            #   ★ 只对**私有**列表收窄。公共库不收窄的原因见 docstring：
            #     它本来就是跨机构共享的，按创建人收窄等于「公共库只有
            #     自己提交的那几道」，双轨也就失去意义了。
            # ★★ D1（2026-11-23 复核补做）：默认**只看自己**，管理员也一样。
            #
            #   原来走 `scope_queryset`，它对学校平台账户（ORG_ALL）放行
            #   **本校全部** —— 实测 admin 打开题库是 1993 道，其中只有
            #   3 道是他自己建的，其余是历史账号与教师的题混在一起。
            #   这正是第 2 条意见要治的「全校数据混在一个列表里分不清谁的」。
            #   当时只做了「知识库课程」这条线，题目/试卷/作业漏了。
            #
            #   要看某位教师的题库走「资产管理」页（`?owner_id=<教师>`）：
            #   那是**显式选择**，不是默认混排。
            qs = scope_assets(qs, request.user, owner_id=q.get("owner_id"))

        # ★ 只看没组过卷的题（A1 配套，2026-12-02）。
        #   防的是「同一份题反复出」：题库 2000 道，老师下意识会从
        #   眼熟的那几道里挑，越挑越集中。
        #   ★ 判据用 `PaperItem` 而不是 `usage`：这是**取数**（决定返回哪些行），
        #     不是**展示**（决定每行显示什么）。两者必须同源，
        #     否则会出现「筛了『没组过』却显示『组过 2 次』」。
        if q.get("unused") in ("1", "true", "True"):
            from apps.paper.models import PaperItem

            qs = qs.exclude(
                id__in=PaperItem.objects.for_org(org_id)
                .values("question_id")
            )

        # ★ 待绑定知识点（批次 B · D6）：从公共库下载、还没选自己知识点的题。
        #   这些题**不进组卷池**（见 `usable_for_paper` 条件 4），
        #   必须有入口能筛出来，否则教师只能凭记忆找。
        # ★★ 这一行 import 必须放在**所有分支之前**。
        #   原来每个分支各自 `from django.db.models import Exists`，
        #   而 Python 把函数内任何一处的 import 都当成**整个函数的局部变量** ——
        #   于是当那个分支没走到时，后面的 `Exists(...)` 直接
        #   `UnboundLocalError: cannot access local variable 'Exists'`。
        from django.db.models import Count, Exists, OuterRef

        from apps.questionbank.models import QuestionImage
        from apps.questionbank.models import QuestionKnowledge as _QK

        if q.get("needs_knowledge") in ("1", "true", "True"):

            qs = qs.filter(source_question_id__isnull=False).annotate(
                _has_kp=Exists(_QK.objects.filter(question_id=OuterRef("pk")))
            ).filter(_has_kp=False)

        # ★ 配图待确认（放在作用域收窄**之后**：两者都只是 filter，
        #   顺序不影响结果，但放在这里读起来是「先定能看哪些题，再筛状态」）
        if q.get("figure_pending") in ("1", "true", "True"):
            from apps.questionbank.models import FIGURE_BLOCKING_STATUSES

            qs = qs.filter(Exists(
                QuestionImage.objects.filter(
                    question_id=OuterRef("pk"),
                    review_status__in=FIGURE_BLOCKING_STATUSES,
                )
            ))

        # ★★ A1/A4/A5（2026-12-02）：三处改动都改这一个接口，一次改完 ——
        #   否则「加使用记录」一次、「加缺图标」一次、「加题卡字段」又一次。
        #
        #   · `_has_img` 一次 Exists 覆盖整页（`missing_figure` 用它，不再逐条查）
        #   · `options` / `knowledge_links` 一次 prefetch（卡片视图渲染选项与知识点）
        #   · `task` / `bank` 一次 join：它们由 `task_name` / `bank_kind` 的
        #     `source=` 直接取属性，原来每行各查一次（5 行 6 次查询，实测）
        # ── 新增筛选：题夹 / 自由标签 / 星标 / 排序 ──
        col_id = _int_or_none(q.get("collection_id"))
        if col_id is not None:
            from apps.questionbank.collections import QuestionCollectionService
            from apps.questionbank.models import QuestionCollectionItem

            QuestionCollectionService.get_readable(org_id, request.user, col_id)
            col_qids = list(
                QuestionCollectionItem.objects.filter(collection_id=col_id)
                .order_by("seq", "id")
                .values_list("question_id", flat=True)
            )
            qs = qs.filter(pk__in=col_qids) if col_qids else qs.none()

        if q.get("starred") in ("1", "true", "True"):
            qs = qs.filter(is_starred=True)

        tag_filter = (q.get("tag") or "").strip()
        if tag_filter:
            matched_ids = [
                qid
                for qid, tlist in qs.values_list("id", "tags")
                if isinstance(tlist, list) and any(str(t) == tag_filter for t in tlist)
            ]
            qs = qs.filter(pk__in=matched_ids) if matched_ids else qs.none()

        ordering = (q.get("ordering") or "-id").strip()
        if ordering == "-updated_at":
            qs = qs.order_by("-updated_at", "-id")
        elif ordering == "difficulty_asc":
            qs = qs.order_by("difficulty_effective", "-id")
        elif ordering == "difficulty_desc":
            qs = qs.order_by("-difficulty_effective", "-id")
        else:
            qs = qs.order_by("-id")

        qs = qs.select_related("task", "bank").annotate(
            _has_img=Exists(
                QuestionImage.objects.filter(
                    question_id=OuterRef("pk"), deleted_at__isnull=True)
            )
        ).prefetch_related(
            "options",
            "knowledge_links__knowledge_node",
            "images",
            "collection_items__collection",
        )

        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        from apps.media.services import MediaService

        asset_ids: list[int] = []
        col_map: dict[int, list[dict]] = {}
        for row in page:
            for img in row.images.all():
                if img.deleted_at is None and img.asset_id:
                    asset_ids.append(img.asset_id)
            col_map[row.id] = [
                {"id": it.collection_id, "name": it.collection.name}
                for it in row.collection_items.all()
                if it.collection.owner_id == request.user.id
                and it.collection.deleted_at is None
            ]
        public_fig_ids = (
            MediaService.public_figure_asset_ids(asset_ids) if asset_ids else set()
        )
        data = QuestionListSerializer(
            page, many=True,
            context={
                "request": request,
                "usage_map": _usage_map(_org_id(request), [q.id for q in page]),
                "public_figure_ids": public_fig_ids,
                "collection_map": col_map,
            },
        ).data
        return paginator.get_paginated_response(data)

    def post(self, request: Request) -> Response:
        """新建题目（默认 DRAFT）。"""
        org_id = _org_id(request)
        s = QuestionCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        q = QuestionService.create_question(
            org_id=org_id,
            course_id=v["course_id"],
            question_type=v["question_type"],
            stem_text=v["stem_text"],
            answer=v["answer"],
            task_id=v.get("task_id"),
            options=v.get("options") or [],
            node_ids=v.get("node_ids") or [],
            primary_node_id=v.get("primary_node_id"),
            explanation=v.get("explanation", ""),
            difficulty=v.get("difficulty"),
            # ★ 视图**逐字段列举**，漏一个就是「序列化器收了、服务层支持、
            #   这里丢掉，接口还返 201」。实测就是这么漏掉 cognitive_level 的：
            #   界面选好「应用」，落库是 NULL，列表显示「—」。
            cognitive_level=v.get("cognitive_level"),
            source_type=v.get("source_type", "TEACHER_INPUT"),
            source_ref=v.get("source_ref") or {},
            created_by_id=request.user.id,
            check_duplicate=v.get("check_duplicate", True),
            sub_questions=v.get("sub_questions") or None,
            tags=v.get("tags") or [],
            is_starred=bool(v.get("is_starred", False)),
            option_layout=v.get("option_layout", ""),
            figure_layout=v.get("figure_layout", ""),
            auto_approve=bool(v.get("auto_approve", False)),
        )
        col_id = v.get("collection_id")
        if col_id:
            from apps.questionbank.collections import QuestionCollectionService

            QuestionCollectionService.add_questions(
                org_id, request.user, int(col_id), [q.id]
            )
        detail = QuestionSelector.get(org_id, q.id)
        return created(QuestionDetailSerializer(detail, context={"request": request}).data)


class QuestionDetailView(APIView):
    """`GET/PATCH/DELETE /api/v1/questions/{id}/`"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        q = QuestionSelector.get(org_id, pk)
        if q is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
        # ★ 列表已按 D1 收窄到「自己」，但**详情的读**仍放行管理员：
        #   资产页（显式选人）与纠错需要看得到别人的题。
        #   写则由 `assert_content_writable` 挡住（只认创建者）。
        #   —— 这就是 D1 要求的「看得到、改不动」两件事分开判。
        # ★ 公共题单独走 `can_read_question`：它的 org 是平台机构，
        #   通用判据会把「别的学校点开公共题」判成越权（V-179）。
        if not can_read_question(request.user, q):
            raise ZfError(
                ErrorCode.AUTH_FORBIDDEN,
                detail="你无权查看该题目",
                extra={"question_id": pk},
            )
        return ok(QuestionDetailSerializer(q, context={"request": request}).data)

    def patch(self, request: Request, pk: int) -> Response:
        """编辑题目。

        ★ 只有 **DRAFT 或 REJECTED** 能改题干与答案（服务层拦）。
          已审核通过的题被改会让「已发布试卷的题目变了」——
          而试卷用的其实是快照，改了题库不影响历史卷，
          但会让老师以为改的是同一题。
        """
        org_id = _org_id(request)

        # ★★ 先判归属，再验参数。
        #   顺序不能反：先验参数会把「这个字段非法」透给一个本不该
        #   碰这道题的人，等于免费给他一个校验器探针。
        _assert_question_writable(request, pk)

        s = QuestionUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        QuestionEditService.update_question(
            org_id=org_id,
            question_id=pk,
            stem_text=v.get("stem_text"),
            answer=v.get("answer"),
            options=v.get("options"),
            explanation=v.get("explanation"),
            difficulty=v.get("difficulty"),
            cognitive_level=v.get("cognitive_level"),
            task_id=v.get("task_id"),
            node_ids=v.get("node_ids"),
            primary_node_id=v.get("primary_node_id"),
            operator_id=request.user.id,
            tags=v.get("tags"),
            sub_questions=v.get("sub_questions"),
            figure_order=v.get("figure_order"),
            is_starred=v.get("is_starred"),
            option_layout=v.get("option_layout"),
            figure_layout=v.get("figure_layout"),
            allow_approved_in_place=bool(v.get("in_place", False)),
        )
        q = QuestionSelector.get(org_id, pk)
        return ok(QuestionDetailSerializer(q, context={"request": request}).data)

    def delete(self, request: Request, pk: int) -> Response:
        """删除题目（软删，且校验引用）。"""
        org_id = _org_id(request)

        _assert_question_writable(request, pk)

        s = QuestionDiscardSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        QuestionService.delete_question(
            org_id=org_id, question_id=pk,
            operator_id=request.user.id,
            reason=s.validated_data.get("reason", ""),
        )
        return ok({"id": pk}, message="已删除")


class QuestionReviseView(APIView):
    """`POST /api/v1/questions/{id}/revise/` 撤回为草稿以便编辑。

    ★★ 这个端点**补出来的**，原因是「编辑已审核的题」这条路
      原本是**断的**：

        · `update_question` 对 APPROVED 的题返回 409，
          错误信息写着「**请先调用 revise 撤回为草稿**」
        · 而 `revise_question()` 服务方法**存在**，
          `urls.py` 里却**没有对应的路径**

      于是老师照着提示做，**没有任何接口可调** ——
      已审核的题就改不了了。而「打标」（关联知识点）是
      M2 出口判据之一，很多题审核完才发现漏打标。

    ★ 语义（服务层的契约）：撤回会同时把引用它的**未发布**试卷
      标记为需重新定稿，让影响面可见 —— 这正是「不能直接改」
      的原因：已发布试卷用**快照**，改了题库老师会以为卷子也变了。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        # ★ 撤回会改动题与引用它的未发布卷，属于写操作，必须先判归属。
        _assert_question_writable(request, pk)
        s = QuestionReviseSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        # ★ `revise_question` 在 **`QuestionEditService`** 上，
        #   不在 `QuestionService`（后者只管创建/审核/删除）。
        #   写错会 500：`type object 'QuestionService' has no attribute
        #   'revise_question'` —— 实测踩到过。
        QuestionEditService.revise_question(
            org_id=org_id, question_id=pk,
            operator_id=request.user.id,
            reason=s.validated_data.get("reason", ""),
        )
        q = QuestionSelector.get(org_id, pk)
        return ok(QuestionDetailSerializer(q, context={"request": request}).data,
                  message="已撤回为草稿，现在可以编辑")


class QuestionApproveView(APIView):
    """`POST /api/v1/questions/{id}/approve/` 审核。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = QuestionApproveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        action_v = s.validated_data["action"]
        reason = s.validated_data.get("reason", "")

        if action_v == "APPROVE":
            QuestionService.approve_question(
                org_id=org_id, question_id=pk,
                operator_id=request.user.id, reason=reason,
            )
            msg = "已通过审核"
        else:
            QuestionService.reject_question(
                org_id=org_id, question_id=pk,
                operator_id=request.user.id, reason=reason,
            )
            msg = "已驳回"

        q = QuestionSelector.get(org_id, pk)
        return ok(QuestionDetailSerializer(q, context={"request": request}).data, message=msg)


class QuestionSubmitToPublicView(APIView):
    """`POST /api/v1/questions/{id}/submit-to-public/` 提交到公共库（U13）。

    ★ 语义是**复制**，本校那道题原地不动。理由见
      `QuestionBankService.submit_to_public` 的 docstring。

    ★ 权限：教师只能提交自己创建的题；机构管理员可提交本机构任意题。
      平台管理员不受限（他自己造公共题时走这条路）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = QuestionSubmitPublicSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        result = QuestionBankService.submit_to_public(
            org_id=org_id,
            question_id=pk,
            operator=request.user,
            note=v.get("note", ""),
            drop_figures=bool(v.get("drop_figures")),
        )
        return created(
            result,
            message=(
                "已提交到公共库，等待平台审核"
                + (
                    f"（{result['shared_figures']} 张配图已一同提交）"
                    if result["shared_figures"] else ""
                )
                + (
                    f"（已丢弃 {result['dropped_figures']} 张配图）"
                    if result["dropped_figures"] else ""
                )
            ),
        )


class MySharesView(APIView):
    """`GET /api/v1/questions/my-shares/` 我提交到公共库的题及审核状态。

    ★★ 这个接口补的是 R7 的另一半：「教师等不到反馈」不只是审核慢，
      还因为**教师根本看不到自己那道题现在在哪**。提交成功只有一个
      toast，之后状态只能靠问管理员，被驳回了也不知道理由。

    ★ 教师看自己提交的，学校平台账户看本校全部（判据在
      `QuestionBankService.my_shares_qs`，不在视图里复制一份）。

    ★ 只读，且**不返回题干全文**（给 120 字预览）：
      列表页不需要全文；要看去公共详情端点，那里有归属校验。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        q = request.query_params
        statuses = _str_list(q.get("status")) or None
        limit = min(int(q.get("limit") or 200), 500)

        # ★ 一次取全量，再在内存里筛状态并算 stats。
        #   分两次查（不筛 + 筛）会出现「刚被驳回一道，页签数字变了列表没变」，
        #   而这两者在同一个响应里必须自洽。
        all_rows = QuestionBankService.my_shares(user=request.user, limit=500)
        stats = {"PENDING_REVIEW": 0, "APPROVED": 0, "REJECTED": 0, "ARCHIVED": 0}
        for r in all_rows:
            if r["status"] in stats:
                stats[r["status"]] += 1

        rows = [
            r for r in all_rows if not statuses or r["status"] in statuses
        ][:limit]
        return ok({"items": rows, "total": len(rows), "stats": stats})


class PublicQuestionDetailView(APIView):
    """`GET /api/v1/questions/public/{id}/` 公共题详情（U14，含待审）。

    ★★ 为什么不能复用 `GET /questions/{id}/`：

      `QuestionSelector.get()` 走 `for_org()`，而 `for_org()` 只放行
      `APPROVED` 的公共题（未审核的不能给别人看）。审核员要看的恰恰是
      `PENDING_REVIEW` —— 于是「审核队列里点进去看全文」会 404，
      审核只能盲审。这个缺口是双轨设计里最容易漏的一环。

    ★★ 权限（批次 E / D3）：学校平台账户可看**本校提交的**未审题，
      系统管理员看全部。不能只看「谁能调这个接口」—— 机构管理员拿
      别校的 id 直接 GET，等于绕过审核队列读别人还没上架的题。
    """

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request, pk: int) -> Response:
        from apps.common.scoping import in_review_scope

        q = QuestionService._must_get_public(pk)
        if not in_review_scope(request.user, q):
            # ★ 已通过审核的题对所有人都可见（公共库本来就是公开的），
            #   只有「未审 / 被驳回 / 已下架」才受归属限制。
            from apps.questionbank.models import QuestionStatus

            if q.status != QuestionStatus.APPROVED:
                raise ZfError(
                    ErrorCode.AUTH_FORBIDDEN,
                    detail="未通过审核的公共题只有提交校与系统管理员可以查看",
                )
        return ok(QuestionDetailSerializer(q, context={"request": request}).data)


class PublicReviewQueueView(APIView):
    """`GET /api/v1/questions/public/review-queue/` 公共题审核队列（U14）。

    ★★ 权限（批次 E / D3 定稿）：

      · 系统管理员：全部机构的提交
      · 学校平台账户：**只看本校提交的**（`source_ref.submitted_from_org_id`）
      · 教师：无权进入

      原实现是「仅系统管理员」。而这一页的用户在界面上自称「平台管理员」
      却看不到队列 —— 这就是第 3.1 条说的「审核人只有 sysadmin」。
      放开时必须同时收窄，否则一所学校能看到同行在提交什么。

    ★ 返回 `stats`（待审/已过/已拒/已下架）+ `items` 两段：
      审核工作台首屏既要数字也要列表，分两个请求会闪一次。
      ★ 两段必须用**同一个** `submitting_org_id`，否则会出现
      「待审 3、列表 0 条」（V-173 的统计/列表不同源）。
    """

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request) -> Response:
        from apps.common.scoping import content_review_org_id

        q = request.query_params
        statuses = _str_list(q.get("status")) or None
        limit = min(int(q.get("limit") or 50), 200)
        offset = max(int(q.get("offset") or 0), 0)

        # ★ 自己的机构范围由登录身份决定；系统管理员才允许用参数筛某一校
        scope_org = content_review_org_id(request.user)
        asked_org = _int_or_none(q.get("submitting_org_id"))
        submitting_org_id = (
            asked_org if scope_org is None and asked_org is not None else scope_org
        )

        qs = QuestionBankService.review_queue(
            statuses=statuses,
            keyword=(q.get("keyword") or "").strip(),
            submitting_org_id=submitting_org_id,
            after_id=_int_or_none(q.get("after_id")),
        )
        total = qs.count()
        rows = qs[offset: offset + limit]

        from apps.org.models import Org

        org_ids = {
            (r.source_ref or {}).get("submitted_from_org_id")
            for r in rows
        }
        org_ids.discard(None)
        org_names = dict(
            Org.objects.filter(id__in=org_ids).values_list("id", "name")
        ) if org_ids else {}

        now = timezone.now()
        items = []
        for r in rows:
            ref = r.source_ref or {}
            org_id = ref.get("submitted_from_org_id")
            waited = None
            if r.created_at:
                waited = round((now - r.created_at).total_seconds() / 3600, 1)
            items.append({
                "id": r.id,
                "stem_preview": (r.stem_text or "")[:120],
                "type": r.type,
                "status": r.status,
                "course_name": getattr(r.course, "name", "") or "",
                "task_name": getattr(r.task, "name", "") or "",
                "submitted_from_org_id": org_id,
                "submitted_from_org_name": org_names.get(org_id, ""),
                "submitted_from_question_id": ref.get("submitted_from_question_id"),
                "submitted_at": ref.get("submitted_at") or (
                    r.created_at.isoformat() if r.created_at else None),
                "submit_note": ref.get("submit_note", ""),
                "node_codes": ref.get("source_node_codes") or [],
                # ★ 审核员要知道这道题**带几张图**：图是这道题能不能用的
                #   关键，而它是纯文字页面上唯一看不出来的东西。
                "shared_figures": ref.get("shared_figures") or 0,
                "dropped_figures": ref.get("dropped_figures") or 0,
                # ★ 等待时长（天/小时）：R7「提交堆积、教师等不到反馈」
                #   唯一的可视化抓手。超过 72 小时该在界面上变红。
                "waiting_hours": waited,
            })

        return ok({
            "stats": QuestionBankService.review_queue_stats(
                submitting_org_id=submitting_org_id
            ),
            "scope_org_id": submitting_org_id,
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": items,
        })


class PublicReviewView(APIView):
    """`POST /api/v1/questions/public/{id}/review/` 审核单道公共题（U14）。"""

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def post(self, request: Request, pk: int) -> Response:
        s = QuestionApproveSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        result = QuestionBankService.review_public(
            question_id=pk,
            action=v["action"],
            operator=request.user,
            reason=v.get("reason", ""),
        )
        return ok(
            result,
            message="已通过审核" if v["action"] == "APPROVE" else "已驳回",
        )


class PublicBatchReviewView(APIView):
    """`POST /api/v1/questions/public/batch-review/` 批量审核（U14）。"""

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def post(self, request: Request) -> Response:
        s = PublicBatchReviewSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        result = QuestionBankService.batch_review_public(
            question_ids=v["question_ids"],
            action=v["action"],
            operator=request.user,
            reason=v.get("reason", ""),
        )
        return ok(
            result,
            message=(
                f"已处理 {len(result['done'])} 道"
                + (f"，跳过 {len(result['skipped'])} 道" if result["skipped"] else "")
            ),
        )


class PublicArchiveView(APIView):
    """`POST /api/v1/questions/public/{id}/archive/` 下架公共题（U14）。"""

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def post(self, request: Request, pk: int) -> Response:
        s = QuestionDiscardSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        result = QuestionBankService.archive_public(
            question_id=pk, operator=request.user,
            reason=s.validated_data.get("reason", ""),
        )
        return ok(result, message="已下架（已下载的副本不受影响）")


class PublicQuestionKnowledgeView(APIView):
    """`GET /api/v1/questions/public/{id}/knowledge/` 原题挂了哪些考点。

    ★★ 为什么需要这个接口（D6 第 2 步）：

      下载公共题时，知识点必须由教师在**自己的树上手动选**——
      `code` 在每人的树里各有一份，按 code 自动匹配会挂到别人的树
      或挂空，而且不报错。但教师看不到来源机构的课程树，
      要知道「该在自己树上找什么」，前提是知道原题讲了什么。

      所以这里只返回**知识点的名字与编码**（不返回题干、答案、解析）——
      题干的边界仍由 `public/{id}/` 详情的归属校验把关（批次 E：
      只有提交校与系统管理员能看未审题的全文）。

    ★ 只放已审核的公共题：未审核的题不该被任意教师看到挂了什么考点。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.questionbank.models import (QuestionKnowledge,
                                              QuestionStatus)

        src = QuestionService._must_get_public(pk)
        if src.status != QuestionStatus.APPROVED:
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail="该题未通过审核，不能查看",
            )

        links = (
            QuestionKnowledge.objects.filter(question_id=pk)
            .select_related("knowledge_node", "knowledge_node__task",
                            "knowledge_node__task__chapter",
                            "knowledge_node__course")
            .order_by("-is_primary", "id")
        )
        items = []
        for link in links:
            node = link.knowledge_node
            task = node.task if node.task_id else None
            chapter = task.chapter if task and task.chapter_id else None
            items.append({
                "code": node.code,
                "name": node.name,
                "is_primary": bool(link.is_primary),
                # ★ 带上出处，教师才知道该在自己树的哪个项目下找
                "course_name": node.course.name if node.course_id else "",
                "chapter_name": chapter.name if chapter else "",
                "task_name": task.name if task else "",
            })
        return ok({
            "question_id": pk,
            "source_nodes": items,
            # ★ 空列表要说清是「原题本来就没挂考点」，而不是「加载失败」
            "note": "" if items else "这道公共题本身没有挂知识点",
        })


class PublicDownloadView(APIView):
    """`POST /api/v1/questions/public/{id}/download/` 下载到私有库（U15）。

    ★ 任何教师都能下载：公共库的意义就是把好题扩散出去。
      下载得到的副本是 `DRAFT`，还要过本校自己的审核才能组卷。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = PublicDownloadSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        result = QuestionBankService.download_public(
            org_id=org_id,
            question_id=pk,
            operator=request.user,
            course_id=v["course_id"],
            task_id=v.get("task_id"),
            bank_id=v.get("bank_id"),
            node_ids=v.get("node_ids") or None,
        )
        msg = "已下载到你的题库（草稿，需审核后组卷）"
        if result["needs_knowledge_binding"]:
            # ★ 这句话必须说清后果，否则教师只会觉得「下载完了怎么组卷抽不到」
            msg += "；还没有绑定知识点，绑定前这道题不会进入组卷"
        return created(result, message=msg)


class QuestionSourceStatusView(APIView):
    """`GET /api/v1/questions/{id}/source-status/` 副本来源与漂移（U15）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        return ok(QuestionBankService.source_status(org_id=org_id, question_id=pk))


class QuestionSimilarView(APIView):
    """`GET /api/v1/questions/{id}/similar/` 相似题。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        # ★ 用 `QuestionService.find_similar`（按题干算 simhash 后查）——
        #   `QuestionSelector.find_similar` 收的是 `simhash`（整数），
        #   不是 `question_id`。传错会 500。
        q = QuestionSelector.get(org_id, pk)
        if q is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
        rows = QuestionService.find_similar(
            org_id=org_id,
            stem_text=q.stem_text,
            threshold=int(request.query_params.get("threshold") or 6),
            limit=int(request.query_params.get("limit") or 10),
        )
        # ★ 键名以服务层返回为准（`question_id` / `stem_text` /
        #   `distance` / `kind`）。不要凭猜测写 `r["question"]`——
        #   那是模型实例，不是 id。
        return ok([
            {
                "id": r["question_id"],
                "stem_preview": r["stem_text"],
                "distance": r.get("distance"),
                "kind": r.get("kind"),
            }
            for r in rows
        ])


class QuestionStatsView(APIView):
    """`GET /api/v1/questions/stats/` 题库统计。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        node_ids = _int_list(request.query_params.get("node_id"))
        # ★★ 必须带 `scope_user`：这四个数字要和下面的列表**同一口径**。
        #   漏传过一次，界面出现「可组卷 1946」而列表 0 条的自我矛盾。
        return ok({
            "usable_total": QuestionSelector.count_usable(
                org_id, node_ids=node_ids, scope_user=request.user),
            "by_band": QuestionSelector.stats_by_band(
                org_id, node_ids=node_ids, scope_user=request.user),
            "by_type": QuestionSelector.stats_by_type(
                org_id, node_ids=node_ids, scope_user=request.user),
            # ★★ 难度分层健康度 —— 「决策 7」的机械判据。
            #   题库全是默认难度时，个性化练习取不到题，
            #   而报错只给 `PRACTICE.BANK_INSUFFICIENT`。
            #   把这个数字给界面，界面才能说出**根因是数据**。
            "difficulty": QuestionSelector.difficulty_health(
                org_id, scope_user=request.user),
        })


class QuestionPendingFiguresView(APIView):
    """`GET /api/v1/questions/pending-figures/` 待确认配图的题。

    ★ 这是「未确认图形阻断入库/定稿」这条保证的**运营入口**：
      老师要能看到「哪几道题有未确认的图」，否则那道保证
      只是把题挡在外面而不告诉任何人去处理。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        qs = QuestionSelector.questions_with_pending_figures(org_id)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        data = QuestionListSerializer(page, many=True, context={"request": request}).data
        return paginator.get_paginated_response(data)


# ══════════════════════════════════════════════════════════════
#  配图
# ══════════════════════════════════════════════════════════════


class FigureConfirmView(APIView):
    """`POST /api/v1/questions/figures/{id}/confirm/` 确认 / 驳回 / 重绑 / 重裁 / 截图 / 换图。

    六个动作见 `FigureConfirmSerializer` 的类文档。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _assert_figure_writable(request, pk)
        s = FigureConfirmSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        result = FigureService.handle_action(
            org_id=org_id,
            figure_id=pk,
            action=v["action"],
            operator_id=request.user.id,
            # ★★ 必须传 User 实例：`img.confirm(user=...)` 靠它写
            #   `confirmed_by`，`operator_id` 只进审计。
            #   早先这里只传了 id，于是经 HTTP 确认的配图确认人恒为空。
            operator=request.user,
            question_id=v.get("question_id"),
            crop=v.get("crop"),
            asset_id=v.get("asset_id"),
            reason=v.get("reason", ""),
        )
        return ok(result, message="已处理")


class FigureAttachView(APIView):
    """`POST /api/v1/questions/{id}/figures/` 给已有的题挂一张配图。

    ★ 新挂的图是 `PENDING`（v2.1：不存在自动通过），所以挂完还要确认 ——
      但「挂图」与「确认」是两件事，不能合成一个端点：
      挂完直接确认等于替老师把这一关跳过。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _assert_question_writable(request, pk)
        s = FigureAttachSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        img = QuestionService.attach_figure(
            org_id=org_id,
            question_id=pk,
            asset_id=v["asset_id"],
            attach_point=v["attach_point"],
            seq_in_question=v["seq_in_question"],
            caption=v.get("caption", ""),
            figure_category=v.get("figure_category", ""),
            src_path="MANUAL",
            source_ref=(
                {"origin_image_id": v["origin_image_id"]}
                if v.get("origin_image_id") else {}
            ),
        )
        if v.get("origin_image_id"):
            # ★ 借用要留下「从哪张图借的」。`attach_figure` 只管挂，
            #   `origin_image` 这一列由调用方带过来 —— 而它是
            #   `asset_id` 之外唯一能回答「这张图原本属于谁」的东西。
            from apps.questionbank.models import QuestionImage as _QI

            src = _QI.objects.for_org(org_id).filter(
                pk=v["origin_image_id"]).first()
            if src is not None:
                img.origin_image = src
                img.save(update_fields=["origin_image", "updated_at"])

        return created({
            "id": img.id,
            "question_id": img.question_id,
            "asset_id": img.asset_id,
            "attach_point": img.attach_point,
            "review_status": img.review_status,
        }, message="已挂图，等待确认")


class FigureDetachView(APIView):
    """`POST /api/v1/questions/figures/{id}/detach/` 解挂一张配图。

    ★ 解挂是**软删**：历史卷面快照还要按 asset 找回原图，
      物理删掉会让历史记录指空。所以这里只提供这一个动词，
      不另外开一个「删掉它」的语义 —— 那会让调用方以为可以撤回。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _assert_figure_writable(request, pk)
        reason = str(request.data.get("reason") or "")[:200]
        QuestionService.detach_figure(
            org_id=org_id, image_id=pk,
            operator_id=request.user.id, operator=request.user,
            reason=reason,
        )
        return ok({"id": pk, "detached": True}, message="已解挂")


class FigureBatchConfirmView(APIView):
    """`POST /api/v1/questions/figures/batch-confirm/` 受限批量确认。

    四类非法条件整批拒绝，见 `FigureService.batch_confirm` 的文档。
    `viewed_seconds / 图数 < 2s` 不拒绝，但标 `suspicious_speed` 并留证。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = FigureBatchConfirmSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        _assert_figures_writable(request, v["figure_ids"])

        res = FigureService.batch_confirm(
            org_id=org_id,
            figure_ids=v["figure_ids"],
            operator_id=request.user.id,
            operator=request.user,
            viewed_seconds=v.get("viewed_seconds"),
            reason=v.get("reason", ""),
        )
        msg = f"确认 {res['confirmed']} 张"
        if res["skipped"]:
            msg += f"（{res['skipped']} 张本来已确认）"
        if res["suspicious_speed"]:
            # ★ 必须说出来：这是后台标红的依据，不能只写进库里。
            #   老师看到这句才知道「下次慢点看」，而不是莫名觉得自己被为难。
            msg += f"；每张约 {res['per_figure_seconds']}s，已标为疑似快速确认"
        return ok(res, message=msg)


# ══════════════════════════════════════════════════════════════
#  工具
# ══════════════════════════════════════════════════════════════


def _int_list(raw: str | None) -> list[int] | None:
    """`"1,2,3"` → `[1,2,3]`；空/非法返回 None。

    ★ 非法值的处理：**忽略**而不是抛错。
      筛选参数写错时返回全集比返回 400 更符合教师预期——
      他以为在筛「第 3 章」，其实筛了个不存在的 id，
      给他全量比给他一个他看不懂的错误更好。
    """
    if not raw:
        return None
    out: list[int] = []
    for part in str(raw).replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            continue
    return out or None


def _str_list(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    out = [p.strip() for p in str(raw).replace("，", ",").split(",")]
    return [p for p in out if p] or None


def _bool_or_none(raw: str | None) -> bool | None:
    if raw is None or raw == "":
        return None
    return str(raw).lower() in ("1", "true", "yes", "y")


def _int_or_none(raw: str | None) -> int | None:
    """单个整数 query 参数；空/非法返回 None。

    ★ 与 `_int_list` 同样「忽略非法值」：筛选参数写错时按「不筛」处理，
      比返回 400 更符合预期（见 `_int_list` 的说明）。
    """
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _truthy(raw: str | None, *, default: bool = False) -> bool:
    """query 参数里的布尔值（**带默认值**）。

    ★ 与 `_bool_or_none` 的分工：后者返回「未给」与「给了 false」的
      三态（`None` / `False` / `True`），用于「不改这一项」的场景；
      这里用于「给了就按给的算、没给就用默认」。
    """
    if raw is None or raw == "":
        return default
    return str(raw).lower() in ("1", "true", "yes", "y", "on")


def _int_or_none(raw: str | None) -> int | None:
    """query 参数里的整数，非法值返回 `None`（不抛异常）。

    ★ 为什么不抛 400：这些参数（`course_id` / `after_id` / `limit`）
      都是**可选的筛选条件**。传了个 `abc` 就整页报错，
      不如当作「没传」——老师刷新页面时不会因为一个脏参数卡住。
    """
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None

# ══════════════════════════════════════════════════
#  难度快速打标（`P1-100b`）
# ══════════════════════════════════════════════════


class QuestionMarkQueueView(APIView):
    """`GET /api/v1/questions/mark-queue/` 取待打标队列。

    查询参数：
        `only_unmarked`  默认 `1`（只列没人工标过的）
        `course_id`      限定课程
        `types`          限定题型（逗号分隔）
        `after_id`       从某题**之后**继续（刷新后可续）
        `limit`          本批返回条数（默认 20）

    ★★ 一次返回 **队列 + 进度**：
      前端要显示「已标 12 / 总数 1942」，而进度是**全库统计**，
      与「当前这一批」不是一回事。分两次请求会出现
      「进度说还剩 1931，但列表是空的」这类不一致。

    ★ `after_id` 是「刷新后仍在同一位置」的实现方式 ——
      不靠前端记滚动位置（那个刷新就没了）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        only_unmarked = _truthy(q.get("only_unmarked"), default=True)
        course_id = _int_or_none(q.get("course_id"))
        types = _str_list(q.get("types"))
        after_id = _int_or_none(q.get("after_id"))
        limit = min(max(_int_or_none(q.get("limit")) or 20, 1), 50)

        qs = QuestionSelector.mark_queue(
            org_id, scope_user=request.user,
            only_unmarked=only_unmarked, course_id=course_id,
            question_types=types, after_id=after_id,
        )
        rows = list(qs[:limit])
        return ok({
            "items": QuestionMarkSerializer(rows, many=True).data,
            "progress": QuestionSelector.mark_progress(
                org_id, scope_user=request.user, course_id=course_id),
            "only_unmarked": only_unmarked,
            "has_more": qs.count() > len(rows),
        })


class QuestionMarkDifficultyView(APIView):
    """`POST /api/v1/questions/{id}/mark-difficulty/` 打标。

    请求体：`{"difficulty": 3}`（**1–5 的整数**）

    ★★★ 响应里**直接带下一题**（设计文档 20 §五）。

      键盘流下每 2 秒前进一题，若还要前端再发一次
      「取下一题」请求，每道题多一个往返 ——
      标 1900 道题就是 1900 次多余往返。
      → 打标接口**顺带把下一题捞出来**。

    ★★ 写入走 `QuestionEditService.mark_difficulty()`（设计文档 20 §四
      要求「复用同一个服务方法」，但它**不复用 `update_question()`**）。

      ★ 为什么不能直接用 `update_question()`：
        它要求题目处于 `DRAFT`/`REJECTED`（那条限制的理由是
        「改题干会让已发布试卷的快照过时」）。
        而**难度已经在快照里冻结了** —— 改难度不影响已发布卷。
        题库里 1945 道题绝大多数是 `APPROVED`，
        要求「先撤回草稿再标」等于每道题做两次操作，打标页就不可用了。

      ★ 两者都调 `q.sync_difficulty_band()` 同步档位 ——
        档位是筛选与组卷的依据，不同步会出现
        「改了难度但按难度筛选还是老结果」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _assert_question_writable(request, pk)
        s = MarkDifficultySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        level = s.validated_data["difficulty"]

        q = QuestionEditService.mark_difficulty(
            org_id=org_id, question_id=pk,
            difficulty=level,
            operator_id=request.user.id,
        )

        # ★ 顺带捞下一题：`after_id=pk` 保证从这题之后继续，
        #   不会把刚标过的题又给一遍。
        q2 = request.query_params
        nxt_qs = QuestionSelector.mark_queue(
            org_id, scope_user=request.user,
            only_unmarked=_truthy(q2.get("only_unmarked"), default=True),
            course_id=_int_or_none(q2.get("course_id")),
            after_id=pk,
        )
        nxt = nxt_qs.first()
        return ok({
            "question_id": q.id,
            "difficulty_manual": q.difficulty_manual,
            "difficulty_effective": str(q.difficulty_effective),
            "difficulty_band": q.difficulty_band,
            "difficulty_source": q.difficulty_source,
            # ★ 下一题（可能为 None = 标完了）
            "next": (QuestionMarkSerializer(nxt).data if nxt else None),
            "progress": QuestionSelector.mark_progress(
                org_id, scope_user=request.user,
                course_id=_int_or_none(q2.get("course_id"))),
        }, message=f"已标为 {level} 级")

class QuestionKpQueueView(APIView):
    """`GET /api/v1/questions/kp-queue/` 取待补标知识点的队列。

    查询参数（与难度打标页同构）：
        `only_unmarked`  默认 `1`（只列主知识点**未经人工确认**的）
        `course_id` / `task_id` / `after_id` / `limit`

    ★★ 「未标注」的判据与难度**不同**：每题都已经有一个关联
      （导入器挂的 K01 **占位**），所以不能按「有没有关联」筛。
      判据是 **主知识点的 `source != TEACHER`**
      （`IMPORT` = 导入占位、`AI` = 待人工确认）。

    ★ 响应里带 `gap`（有多少个知识点一道题都没有）——
      老师补标时要知道自己离「全部知识点都有题」还有多远。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        only_unmarked = _truthy(q.get("only_unmarked"), default=True)
        course_id = _int_or_none(q.get("course_id"))
        task_id = _int_or_none(q.get("task_id"))
        after_id = _int_or_none(q.get("after_id"))
        limit = min(max(_int_or_none(q.get("limit")) or 20, 1), 50)

        qs = QuestionSelector.kp_queue(
            org_id, scope_user=request.user,
            only_unmarked=only_unmarked, course_id=course_id,
            task_ids=[task_id] if task_id else None, after_id=after_id,
        )
        rows = list(qs[:limit])
        return ok({
            "items": QuestionKnowledgeQueueSerializer(rows, many=True).data,
            "progress": QuestionSelector.kp_progress(
                org_id, scope_user=request.user, course_id=course_id),
            "gap": QuestionSelector.kp_gap(
                org_id, scope_user=request.user, course_id=course_id),
            "only_unmarked": only_unmarked,
            "has_more": qs.count() > len(rows),
        })


class QuestionKpCandidatesView(APIView):
    """`GET /api/v1/questions/kp-candidates/?knowledge_node_id=12`

    某知识点**所属任务**下的题（批量补标的候选池）。

    ★★ 为什么必须限定「同任务」：`set_primary_knowledge` 会拒绝跨任务挂点
      （组卷按「任务 + 知识点」取数，跨挂会让「按知识点抽题」抽出不属于
      该章的题）。候选池若不限任务，老师勾一半题都会被拒 —— 那是
      把一条业务约束伪装成随机失败。

    ★ 每题都带 `current_primary`（现在挂的是哪个点），
      因为这一步是**覆盖**：老师得看清自己在覆盖什么。

    查询参数：`knowledge_node_id`（必填）/ `search` / `only_unmarked`
              / `after_id` / `limit`
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.knowledge.models import KnowledgeNode

        org_id = _org_id(request)
        q = request.query_params
        node_id = _int_or_none(q.get("knowledge_node_id"))
        if not node_id:
            raise ValidationFailed(detail="必须指定 knowledge_node_id")

        node = (KnowledgeNode.objects.for_org(org_id)
                .filter(pk=node_id)
                .select_related("task", "course").first())
        if node is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识点不存在")

        # ★★ 候选池只服务「补标写入」，所以这里按**可写**判据拦一次
        #   （V-173，2026-11-23）：一人一棵树之后，教师能在公共课程库里
        #   浏览平台账户的 262 个知识点，前端若把课程选错（旧代码写死
        #   `courseId=1`），他会在别人的树里挑一个点、再看到一堆自己的题
        #   —— 勾完一提交全部 `failed`（跨任务挂点被拒），一屏红色报错，
        #   而真正的原因是「这个点不属于你」。
        #   在取候选这一步就说清楚，比让他勾 50 道再逐条失败好。
        from apps.knowledge.scoping import assert_course_writable

        assert_course_writable(request.user, node.course, what="该知识点所属课程")

        after_id = _int_or_none(q.get("after_id"))
        limit = min(max(_int_or_none(q.get("limit")) or 50, 1), 200)
        only_unmarked = _truthy(q.get("only_unmarked"), default=False)

        base = QuestionSelector.kp_queue(
            org_id, scope_user=request.user,
            only_unmarked=only_unmarked,
            task_ids=[node.task_id] if node.task_id else None,
            after_id=after_id,
            search=q.get("search") or None,
        )
        rows = list(base[:limit])
        return ok({
            "node": {
                "id": node.id, "code": node.code, "name": node.name,
                "task_id": node.task_id,
                "task_name": getattr(node.task, "name", "") or "",
            },
            "items": QuestionKnowledgeQueueSerializer(rows, many=True).data,
            "total": base.count(),
            "has_more": base.count() > len(rows),
            "only_unmarked": only_unmarked,
        })


class QuestionSetKnowledgeBatchView(APIView):
    """`POST /api/v1/questions/set-knowledge-batch/` 批量补标主知识点。

    请求体：`{"knowledge_node_id": 12, "question_ids": [3, 4, 5]}`

    ★★ 语义是**覆盖**：每题原来的主知识点会被降为次要关联
      （保留可回溯，权重 0.30），不删除 —— 见 `set_primary_knowledge`。

    ★ 响应分 `updated` / `skipped` / `failed` 三桶。**不做整批回滚**：
      一道题被拒（例如跨任务）不该让另外 49 道一起白干。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = SetPrimaryKnowledgeBatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        _assert_questions_writable(request, v["question_ids"])

        res = QuestionEditService.set_primary_knowledge_batch(
            org_id=org_id,
            knowledge_node_id=v["knowledge_node_id"],
            question_ids=v["question_ids"],
            operator_id=request.user.id,
            source=v.get("source") or "TEACHER",
        )
        msg = (f"已改标 {res['updated']} 道"
               f"（本来就对 {res['skipped']} 道，被拒 {res['failed']} 道）")
        return ok(res, message=msg)


class QuestionSetKnowledgeView(APIView):
    """`POST /api/v1/questions/{id}/set-knowledge/` 补标主知识点。

    请求体：`{"knowledge_node_id": 12, "source": "TEACHER"}`

    ★★ 响应**直接带下一题**（与难度打标页同一设计）：
      键盘流下每题省一次往返，1881 道题就是 1881 次。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _assert_question_writable(request, pk)
        s = SetPrimaryKnowledgeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        res = QuestionEditService.set_primary_knowledge(
            org_id=org_id, question_id=pk,
            knowledge_node_id=v["knowledge_node_id"],
            operator_id=request.user.id,
            source=v.get("source") or "TEACHER",
            confidence=v.get("confidence"),
        )

        q2 = request.query_params
        course_id = _int_or_none(q2.get("course_id"))
        task_id = _int_or_none(q2.get("task_id"))
        nxt = QuestionSelector.kp_queue(
            org_id, scope_user=request.user,
            only_unmarked=_truthy(q2.get("only_unmarked"), default=True),
            course_id=course_id,
            task_ids=[task_id] if task_id else None,
            after_id=pk,
        ).first()
        res["next"] = (QuestionKnowledgeQueueSerializer(nxt).data
                       if nxt else None)
        res["progress"] = QuestionSelector.kp_progress(
            org_id, scope_user=request.user, course_id=course_id)
        res["gap"] = QuestionSelector.kp_gap(
            org_id, scope_user=request.user, course_id=course_id)
        return ok(res, message=f"已改标为「{res.get('primary_node_name') or res.get('primary_node_code')}」")


class QuestionNodeOptionsView(APIView):
    """`GET /questions/{id}/node-options/` 编辑这道题时可挂的知识点。

    ★★ 为什么要有这个端点：题目编辑抽屉原来把「知识点」下拉的选项
      直接取自 `detail.knowledge_links` —— 也就是**只有已经挂上的点**。
      于是老师既加不了新点（下拉里没有），删了也加不回来。
      看起来是个多选框，实际只能空转。

    ★ 判据由后端给，前端不自己推：
      · `primary_options`：本题所在任务的点 —— 只有这些能当**主**
        （主点决定这道题归哪一章）
      · `secondary_options`：同课程其它点 —— 可以挂成**次要**，
        典型场景是「选项 C 考的是下一章的概念」
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.knowledge.models import KnowledgeNode

        org_id = _org_id(request)
        q = QuestionSelector.get(org_id, pk)
        if q is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

        current = [
            {
                "node_id": link.knowledge_node_id,
                "code": getattr(link.knowledge_node, "code", ""),
                "name": getattr(link.knowledge_node, "name", ""),
                "is_primary": link.is_primary,
                "weight": str(link.weight),
                "source": link.source,
            }
            for link in q.knowledge_links.select_related("knowledge_node")
        ]

        nodes = list(
            KnowledgeNode.objects.for_org(org_id)
            .filter(
                course_id=q.course_id, status="ACTIVE",
                deleted_at__isnull=True,
            )
            .select_related("task")
            .order_by("task_id", "seq_in_task", "id")
        )

        def row(n) -> dict:
            return {
                "id": n.id, "code": n.code, "name": n.name,
                "task_id": n.task_id,
                "task_name": getattr(n.task, "name", "") or "",
                "in_question_task": bool(
                    q.task_id and n.task_id == q.task_id),
            }

        if q.task_id:
            primary_options = [row(n) for n in nodes if n.task_id == q.task_id]
            secondary_options = [
                row(n) for n in nodes if n.task_id != q.task_id
            ]
        else:
            # ★ 未归任务的题（云端 43 道历史题就是这种）：它**没有章节归属**，
            #   所以主知识点不受任务限制 —— 全部点都能当主。
            #   若照上面的写法，这些点会全落进「同课程其它章节（只能作次要）」，
            #   老师会以为只能挂次要点，而其实完全可以设主（后端也只校验
            #   `question.task_id` 非空时的同任务）。
            primary_options = [row(n) for n in nodes]
            secondary_options = []
        return ok({
            "current": current,
            "primary_options": primary_options,
            "secondary_options": secondary_options,
            "task_id": q.task_id,
            "course_id": q.course_id,
            "note": (
                "主知识点只能选本题所在任务下的点（它决定这道题归哪一章）；"
                "次要知识点可以选同课程其它章节的点，用于「顺带考到」的概念。"
                if q.task_id else
                "本题还没有归属任务（未归章节），所以主知识点可从本课程任选；"
                "建议先把它挂到某个任务下，组卷时才知道该出在哪一章。"
            ),
        })


class QuestionGenerateExplanationView(APIView):
    """`POST /api/v1/questions/{id}/generate-explanation/` AI 生成解析。

    请求体：`{"apply": false, "force": false}`

    ★★ 与「AI 生题」的差别（不要照抄那条链路）：

      · AI 生题**必须**先检索知识库，不够就拒绝；解析的依据是**题目本身**，
        知识库只是加分项 —— 没有条目也要能生成，只是标 `grounded=false`。
      · 生题产物是 DRAFT 题目（要审核）；解析产物是某个已有题的解析，
        默认**不落库**，老师确认后带 `apply=true` 再写。

    ★ 三道不落库的闸门（服务层实现）：空解析 / 模型自述依据不足 / 置信度 < 0.6。
      任何一道命中都只回给老师看，不静默改进库。

    返回：`explanation` / `key_points` / `citations` / `confidence` /
          `grounded` / `blocked_reason` / `call_log_id` / tokens / cost。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.questionbank.explain_service import generate_explanation

        org_id = _org_id(request)
        _assert_question_writable(request, pk)
        s = GenerateExplanationSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        res = generate_explanation(
            org_id=org_id, question_id=pk,
            operator_id=request.user.id,
            apply=bool(v.get("apply")),
            force=bool(v.get("force")),
        )
        if res.get("applied"):
            msg = "已生成并写入该题解析"
        elif res.get("blocked_reason"):
            msg = f"已生成但未落库（{res['blocked_reason']}），请人工确认"
        elif res.get("status") == "SKIPPED":
            msg = res.get("reason") or "该题已有解析"
        elif res.get("explanation"):
            msg = "已生成解析（未落库）"
        else:
            msg = f"生成失败：{res.get('error') or res.get('status')}"
        return ok(res, message=msg)
