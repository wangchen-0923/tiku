"""真题库 · 视图层。

职责：参数校验、权限、调 Service/Selector、序列化。
★ 禁止业务判断、禁止直接 ORM 写。

接口一览
--------
| 方法 | 路径 | 干什么 |
|---|---|---|
| GET/POST | `/exams/papers/` | 列卷子 / 建卷子 |
| GET/PATCH/DELETE | `/exams/papers/{id}/` | 单卷读写删 |
| POST | `/exams/papers/{id}/verify/` | 标记 / 取消「已校对」（过完整性闸门） |
| GET/POST | `/exams/papers/{id}/items/` | 卷内题列表 / 录一道题 |
| GET/PATCH/DELETE | `/exams/items/{id}/` | 单题读写删 |
| POST | `/exams/items/{id}/proofread/` | **OCR 校对**（只出建议，不改字段） |
| POST | `/exams/items/{id}/ai-apply/` | 采纳校对建议（改字段 + 审计 + 留痕） |
| POST | `/exams/papers/{id}/proofread/` | **整卷批量校对**（投递异步任务，不动字段） |
| GET | `/exams/papers/{id}/proofread/suggestions/` | 整卷校对建议列表（按题分组，带 `is_stale`） |
| POST | `/exams/suggestions/{id}/adopt/` | 采纳一条整卷建议（走单字段采纳同一链路） |
| POST | `/exams/suggestions/{id}/ignore/` | 忽略一条建议（不改原文、不记审计） |
| GET | `/exams/profile/nodes/{node_id}/` | **考点画像**（考几次 / 考到哪层 / 爱配图） |
| GET | `/exams/profile/nodes/?course_id=` | 课程内各知识点热度排行 |
| GET/PUT | `/exams/specs/{course_id}/` | 课程级命题规范 |
| POST | `/exams/specs/{course_id}/reset/` | 恢复默认 6 条 |

★ 画像接口用 `?verified=0` 才关掉「只算已校卷」，默认是开着的。
  响应里必定带 `scope.verified_only`，前端要显示出来 —— 统计口径不能只有
  后端知道，否则老师拿着一份含未校卷的数字去定出题深度，没有任何提示。
"""

from __future__ import annotations

from django.db.models import Count, Q
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.pagination import StandardPagination
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import created, ok

from .models import ExamItem, ExamPaper
from .selectors import ExamLearningSelector, ExamProfile
from .serializers import (
    ExamAiApplySerializer,
    ExamFolderUpdateSerializer,
    ExamFolderWriteSerializer,
    ExamItemSerializer,
    ExamItemUpdateSerializer,
    ExamItemWriteSerializer,
    ExamPaperSerializer,
    ExamPaperUpdateSerializer,
    ExamPaperWriteSerializer,
    ExamProofreadSerializer,
    ExamSpecWriteSerializer,
    ExamSuggestionQuerySerializer,
)
from .services import (
    ExamFolderService,
    ExamItemService,
    ExamPaperService,
    ExamProofreadService,
    ExamSpecService,
)


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


def _int(q, key: str) -> int | None:
    v = q.get(key)
    if v in (None, ""):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR, detail=f"参数 {key} 必须是整数"
        )


def _bool(q, key: str, *, default: bool) -> bool:
    """解析布尔查询参数。

    ★ 只认 `0/1/true/false/yes/no`，其余**报错**而不是当默认值。
      「随手写个 no 就当默认」正是本项目吃过大亏的一类静默降级：
      调用方以为关掉了某个过滤，实际开着，结论反了还查不出原因。
    """
    v = q.get(key)
    if v in (None, ""):
        return default
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "y"):
        return True
    if s in ("0", "false", "no", "n"):
        return False
    raise ZfError(
        ErrorCode.COMMON_VALIDATION_ERROR,
        detail=f"参数 {key} 只接受 0/1/true/false",
    )


def _reject_unknown(payload, allowed, *, where: str) -> None:
    """请求里出现未知字段 → 400。

    ★★ DRF 对未声明字段是**静默丢弃**的，于是 `PATCH {"verified": true}`
      会返回 200 而什么都不改 —— 老师以为标好了，画像里却没有这套卷，
      而且不会有任何提示。这类「收了不用」的静默降级在本项目
      （`QuestionOption.image_asset` 那次）已经吃过一次，这里直接拒。
    """
    unknown = sorted(set(payload) - set(allowed))
    if unknown:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"{where}不支持这些字段：{unknown}",
        )


def _paper_qs(org_id: int):
    """列表用查询集：把「已录题数」一次算出来，避免每行一次 count。"""
    return (
        ExamPaper.objects.for_org(org_id)
        .select_related("course", "folder")
        .annotate(
            recorded_count=Count(
                "items", filter=Q(items__deleted_at__isnull=True), distinct=True
            ),
            exemplar_count=Count(
                "items",
                filter=Q(items__deleted_at__isnull=True, items__is_exemplar=True),
                distinct=True,
            ),
        )
        # ★ `annotate` 会让 Django 丢掉 `Meta.ordering`，不显式排回来
        #   分页会给出「每次顺序不同」的结果（同一个老师刷新两次看到两种排法）。
        .order_by("-year", "-id")
    )


# ══════════════════════════════════════════════════════════════
#  试卷
# ══════════════════════════════════════════════════════════════


class ExamFolderListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        course_id = _int(request.query_params, "course_id")
        exam_type = request.query_params.get("exam_type") or None
        return ok(
            ExamFolderService.tree(
                org_id=org_id, course_id=course_id, exam_type=exam_type,
            )
        )

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = ExamFolderWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        folder = ExamFolderService.create(org_id=org_id, **s.validated_data)
        return created(
            {
                "id": folder.id,
                "name": folder.name,
                "parent_id": folder.parent_id,
                "sort_order": folder.sort_order,
            },
            message="文件夹已创建",
        )


class ExamFolderDetailView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def patch(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _reject_unknown(request.data, ExamFolderUpdateSerializer().fields, where="文件夹")
        s = ExamFolderUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        fields = {k: v for k, v in s.validated_data.items() if k in request.data}
        folder = ExamFolderService.update(org_id=org_id, folder_id=pk, **fields)
        return ok(
            {
                "id": folder.id,
                "name": folder.name,
                "parent_id": folder.parent_id,
                "sort_order": folder.sort_order,
            },
            message="文件夹已更新",
        )

    def delete(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        res = ExamFolderService.remove(org_id=org_id, folder_id=pk)
        return ok(res, message="文件夹已删除，真题卷已自动移出")


class ExamPaperListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        qs = _paper_qs(org_id)
        if (course_id := _int(request.query_params, "course_id")):
            qs = qs.filter(course_id=course_id)
        if (year := _int(request.query_params, "year")):
            qs = qs.filter(year=year)
        exam_type = request.query_params.get("exam_type")
        if exam_type:
            qs = qs.filter(exam_type=exam_type)
        verified = _bool(request.query_params, "verified", default=False)
        if verified:
            qs = qs.filter(verified=True)
        folder_raw = request.query_params.get("folder_id")
        if folder_raw is not None and folder_raw != "":
            if folder_raw in ("0", "unfiled", "null"):
                qs = qs.filter(folder__isnull=True)
            else:
                fid = _int(request.query_params, "folder_id")
                if fid:
                    ids = ExamFolderService.descendant_ids(org_id, fid)
                    qs = qs.filter(folder_id__in=ids)
        q_kw = (request.query_params.get("q") or "").strip()
        if q_kw:
            qs = qs.filter(Q(title__icontains=q_kw) | Q(region__icontains=q_kw))

        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(
            ExamPaperSerializer(page, many=True).data
        )

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = ExamPaperWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        paper = ExamPaperService.create(org_id=org_id, **s.validated_data)
        return created(ExamPaperSerializer(paper).data, message="试卷已建立")


class ExamPaperDetailView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        paper = _paper_qs(org_id).filter(pk=pk).first()
        if paper is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="试卷不存在")
        return ok(ExamPaperSerializer(paper).data)

    def patch(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _reject_unknown(request.data, ExamPaperUpdateSerializer().fields, where="试卷")
        s = ExamPaperUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        # ★ 只取「请求里真的出现的字段」：序列化器的 default 会让缺席字段
        #   也进 validated_data，直接透传会把没提的字段一并覆盖成默认值。
        fields = {k: v for k, v in s.validated_data.items() if k in request.data}
        paper = ExamPaperService.update(org_id=org_id, paper_id=pk, **fields)
        return ok(ExamPaperSerializer(paper).data, message="已保存")

    def delete(self, request: Request, pk: int) -> Response:
        ExamPaperService.remove(org_id=_org_id(request), paper_id=pk)
        return ok({"deleted": True})


class ExamPaperVerifyView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        verified = _bool(request.data, "verified", default=True)
        paper = ExamPaperService.set_verified(
            org_id=org_id, paper_id=pk, verified=verified
        )
        msg = "已标记为已校对，这套卷会进考点画像" if verified else "已取消校对"
        return ok(ExamPaperSerializer(paper).data, message=msg)


# ══════════════════════════════════════════════════════════════
#  卷内题目
# ══════════════════════════════════════════════════════════════


def _item_qs(org_id: int):
    return (
        ExamItem.objects.for_org(org_id)
        .select_related("paper")
        .prefetch_related("node_links__knowledge_node", "figure_links")
    )


class ExamPaperItemListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        # ★ 先确认试卷存在且属于本机构：否则 `/papers/999/items/` 会返回空列表，
        #   看起来像「这套卷还没录题」，实际是卷子根本不存在。
        ExamPaperService.must_get(org_id, pk)
        qs = _item_qs(org_id).filter(paper_id=pk)
        if request.query_params.get("is_exemplar") not in (None, ""):
            only_ex = _bool(request.query_params, "is_exemplar", default=True)
            qs = qs.filter(is_exemplar=only_ex)
        q_kw = (request.query_params.get("q") or "").strip()
        if q_kw:
            qs = qs.filter(
                Q(stem_text__icontains=q_kw) | Q(exemplar_note__icontains=q_kw)
            )
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(
            ExamItemSerializer(page, many=True).data
        )

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = ExamItemWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        item = ExamItemService.create(
            org_id=org_id, paper_id=pk, **s.validated_data
        )
        item = _item_qs(org_id).get(pk=item.pk)
        paper = item.paper
        msg = f"已录第 {item.seq} 题（这套卷 {paper.items.count()}/{paper.item_count or '?'}）"
        return created(ExamItemSerializer(item).data, message=msg)


class ExamItemDetailView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        item = _item_qs(org_id).filter(pk=pk).first()
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="真题题目不存在")
        return ok(ExamItemSerializer(item).data)

    def patch(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _reject_unknown(request.data, ExamItemUpdateSerializer().fields, where="真题题目")
        s = ExamItemUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        fields = {k: v for k, v in s.validated_data.items() if k in request.data}
        ExamItemService.update(org_id=org_id, item_id=pk, **fields)
        item = _item_qs(org_id).get(pk=pk)
        return ok(ExamItemSerializer(item).data, message="已保存")

    def delete(self, request: Request, pk: int) -> Response:
        ExamItemService.remove(org_id=_org_id(request), item_id=pk)
        return ok({"deleted": True})


class ExamItemAIProofreadView(APIView):
    """OCR 校对：只产出建议，**不动字段**（P1-1）。

    ★ 为什么是独立端点而不是塞进单题更新端点：
      更新是「我把最终值给你」，而校对的语义是「你先看看能改啥」。
      混进去会让「采纳」和「手改」在审计里无法区分 ——
      而两者的合规含义不同（前者是 AI 参与，后者是人改的）。

    ★★ 本类**只实现 POST**。文档里不要写别的方法名：
      `verify_api_contracts.py` 会把文档中出现的方法名当成「承诺实现」，
      多写一个动词就判红 —— 而那不是误报，是本类真的没有那个方法。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from .proofread import proofread

        org_id = _org_id(request)
        s = ExamProofreadSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        item = _item_qs(org_id).filter(pk=pk).first()
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="真题题目不存在")

        data = proofread(
            org_id=org_id,
            item=item,
            field=s.validated_data["field"],
            operator_id=request.user.id,
        )
        # ★ 不可用也返回 200：它不是错误，是「这次没帮上忙」。
        #   返回 5xx 会让前端把整个录入页标红，而老师此刻还能正常存题。
        msg = "校对完成" if data["status"] == "OK" else "本次校对不可用"
        return ok(data, message=msg)


class ExamItemAIApplyView(APIView):
    """采纳 AI 建议：改字段 + 留痕 + 记审计（P1-2）。

    ★ 一次调用 = 一条审计（带 count 与逐条摘要）。
      「一键全采纳」与「勾了 3 条采纳」走同一个接口，区别只在 `spans` 的长度。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = ExamAiApplySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        ExamItemService.apply_ai_text(
            org_id=org_id,
            item_id=pk,
            field=s.validated_data["field"],
            spans=s.validated_data["spans"],
            user=request.user,
        )
        item = _item_qs(org_id).get(pk=pk)
        return ok(ExamItemSerializer(item).data, message="已采纳")


# ══════════════════════════════════════════════════════════════
#  整卷批量校对（P1-3）
# ══════════════════════════════════════════════════════════════


class ExamPaperAIProofreadView(APIView):
    """整卷批量校对：投递异步任务，**不动任何原文**。

    ★ 与单字段校对（`items/{id}/proofread/`）的分工：
      单字段是「我正看着这道题，帮我看一眼」；整卷是「整套卷录完了，
      帮我扫一遍哪几处有问题」。前者同步返回建议，后者只返回一个任务号 ——
      100 多次模型调用不可能在前端等完。

    ★★ 两种模式返回体的形状不同（`queued` 分叉），前端必须按它分支：
      `queued=True` 时 `summary` 是 `None`，此时显示「校对完成，发现 0 处」
      是彻底的谎话 —— 任务还没开始跑。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from .tasks import dispatch_proofread_paper

        org_id = _org_id(request)
        data = dispatch_proofread_paper(
            org_id=org_id, paper_id=pk, operator_id=request.user.id,
        )
        msg = "已开始校对" if data["queued"] else "校对完成"
        return ok(data, message=msg)


class ExamPaperSuggestionListView(APIView):
    """整卷校对建议列表（按题分组，每条带 `is_stale`）。

    ★ 默认只返回**最新一批**，见 `ExamSuggestionQuerySerializer` 的三态说明。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = ExamSuggestionQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        data = ExamProofreadService.list_for_paper(
            org_id=org_id,
            paper_id=pk,
            status=s.validated_data.get("status") or "",
            # ★ 用 `.get()` 而不是 `.get("run_id", None)` 的默认值：
            #   不传 → None（取最新批次）；传 0 → 0（不看批次）。
            #   两者语义不同，写成同一个默认值就分不开了。
            run_id=s.validated_data.get("run_id"),
        )
        return ok(data)


class ExamSuggestionAdoptView(APIView):
    """采纳一条整卷校对建议：改原文 + 留痕 + 审计。

    ★ 内部走的是**单字段采纳的同一条链路**（`ExamItemService.apply_ai_text`），
      所以过期 409、受保护 token 400 这两道闸门在这里同样生效。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        data = ExamProofreadService.adopt(
            org_id=org_id, suggestion_id=pk, user=request.user,
        )
        msg = "这条已经采纳过了" if data.get("already") else "已采纳"
        return ok(data, message=msg)


class ExamSuggestionIgnoreView(APIView):
    """忽略一条建议：只改状态，**不动原文、不记审计**。

    ★ 不做成「删除」：忽略是老师做出的判断（「这个字没错」），
      是采纳率的分母之一。删掉之后「AI 提了 10 条、老师采纳 3 条」
      就变成了「AI 提了 3 条」，采纳率永远是 100%。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        data = ExamProofreadService.ignore(org_id=org_id, suggestion_id=pk)
        return ok(data, message="已忽略")


# ══════════════════════════════════════════════════════════════
#  考点画像
# ══════════════════════════════════════════════════════════════


class ExamNodeProfileView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, node_id: int) -> Response:
        org_id = _org_id(request)
        verified_only = _bool(request.query_params, "verified", default=True)
        course_id = _int(request.query_params, "course_id")

        from apps.knowledge.models import KnowledgeNode

        node = KnowledgeNode.objects.filter(pk=node_id).first()
        if node is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识点不存在")
        # ★ 节点要么属于本机构，要么是平台通用点（org 为空）。
        #   否则会变成「输入任意 id 就能看别校的真题统计」——那比看不到更糟。
        if node.org_id and node.org_id != org_id:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识点不存在")

        data = ExamProfile.node_profile(
            org_id=org_id,
            node_id=node_id,
            course_id=course_id or node.course_id,
            verified_only=verified_only,
        )
        data["node"] = {
            "id": node.id,
            "name": node.name,
            "code": node.code,
            "course_id": node.course_id,
        }
        return ok(data)


class ExamCourseHeatView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        course_id = _int(request.query_params, "course_id")
        if not course_id:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR, detail="必须指定 course_id"
            )
        limit = _int(request.query_params, "limit")
        data = ExamProfile.course_heat(
            org_id=org_id,
            course_id=course_id,
            verified_only=_bool(request.query_params, "verified", default=True),
            limit=limit,
        )
        return ok(data)


# ══════════════════════════════════════════════════════════════
#  命题规范
# ══════════════════════════════════════════════════════════════


class ExamSpecView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, course_id: int) -> Response:
        return ok(ExamSpecService.get(org_id=_org_id(request), course_id=course_id))

    def put(self, request: Request, course_id: int) -> Response:
        s = ExamSpecWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = ExamSpecService.upsert(
            org_id=_org_id(request),
            course_id=course_id,
            rules=s.validated_data["rules"],
            derived_from=s.validated_data.get("derived_from") or {},
            user=request.user,
        )
        return ok(data, message="命题规范已保存")


class ExamSpecResetView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, course_id: int) -> Response:
        data = ExamSpecService.reset(
            org_id=_org_id(request), course_id=course_id, user=request.user
        )
        return ok(data, message="已恢复默认 6 条规则")


class ExamSpecDeriveView(APIView):
    """`POST /api/v1/exams/specs/{course_id}/derive/` 从已校真题反推命题规范。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, course_id: int) -> Response:
        apply_flag = bool((request.data or {}).get("apply", False))
        data = ExamSpecService.derive_from_papers(
            org_id=_org_id(request),
            course_id=course_id,
            apply=apply_flag,
            user=request.user,
        )
        msg = "已从真题反推并保存规范" if data.get("applied") else "已从真题统计出建议规范"
        return ok(data, message=msg)


class ExamExemplarListView(APIView):
    """`GET /api/v1/exams/exemplars/` 标杆真题列表（AI 学习池）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        qs = _item_qs(org_id).filter(paper__verified=True)
        if not _bool(request.query_params, "all", default=False):
            qs = qs.filter(is_exemplar=True)
        if (course_id := _int(request.query_params, "course_id")):
            qs = qs.filter(paper__course_id=course_id)
        if (node_id := _int(request.query_params, "node_id")):
            qs = qs.filter(node_links__knowledge_node_id=node_id).distinct()
        qtype = (request.query_params.get("question_type") or "").strip()
        if qtype:
            qs = qs.filter(question_type=qtype)
        q_kw = (request.query_params.get("q") or "").strip()
        if q_kw:
            qs = qs.filter(
                Q(stem_text__icontains=q_kw) | Q(exemplar_note__icontains=q_kw)
            )
        qs = qs.order_by("-is_exemplar", "-paper__year", "-id")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(
            ExamItemSerializer(page, many=True).data
        )


class ExamLearningContextView(APIView):
    """`GET /api/v1/exams/learning-context/` AI 生题真题学习上下文预览。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        raw_nids = (request.query_params.get("node_ids") or "").strip()
        node_ids: list[int] = []
        if raw_nids:
            for part in raw_nids.split(","):
                p = part.strip()
                if not p:
                    continue
                try:
                    node_ids.append(int(p))
                except ValueError as exc:
                    raise ZfError(
                        ErrorCode.COMMON_VALIDATION_ERROR,
                        detail="node_ids 必须是逗号分隔的整数",
                    ) from exc

        course_id = _int(request.query_params, "course_id")
        if not course_id and node_ids:
            from apps.knowledge.models import KnowledgeNode

            first_node = KnowledgeNode.objects.filter(pk=node_ids[0]).first()
            if first_node and first_node.course_id:
                course_id = first_node.course_id
        if not course_id:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="请提供 course_id 或有效的 node_ids",
            )

        qtype = (request.query_params.get("question_type") or "").strip()
        limit = _int(request.query_params, "limit") or 3
        data = ExamLearningSelector.learning_context(
            org_id=org_id,
            course_id=course_id,
            node_ids=node_ids,
            question_type=qtype,
            limit=limit,
        )
        return ok(data)
