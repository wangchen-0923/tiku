"""批改（客观题、填空、主观题录分） · 视图层。

职责：参数校验、权限、调 Service/Selector、序列化。
★ 禁止业务计算、禁止直接 ORM 写。

★★ 本模块的接口围绕「**教师批改工作台**」的两种模式：

    整卷批改   `POST /grading/assignments/{id}/auto-grade/`
               一次批完所有客观题（逐题独立，失败不拖垮全卷）
    逐题仲裁   `GET  /grading/assignments/{id}/review-queue/`
               + `POST /grading/scores/{id}/confirm/`

  ★ 「批量确认」刻意**只处理 `AUTO_GRADED`**——`NEEDS_REVIEW` 的
    必须逐条看。批量确认会把机器不确定的当成已确认的，
    等于跳过仲裁环节。
"""

from __future__ import annotations

import logging

from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.pagination import StandardPagination
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.common.scoping import (
    assert_assignment_scope,
    assert_student_scope,
    scope_assets,
    scope_scores,
)
from apps.grading.selectors import GradingSelector
from apps.grading.serializers import (
    AutoGradeAssignmentSerializer,
    BatchManualScoreSerializer,
    ConfirmClassSerializer,
    ConfirmScoreSerializer,
    ManualScoreSerializer,
    ScoreResultSerializer,
    VoidScoreSerializer,
)
from apps.grading.services import GradingService
from apps.grading.tasks import dispatch_auto_grade

logger = logging.getLogger(__name__)


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


class _AssignmentScopedView(APIView):
    """作业维度的教学数据视图基类。

    ★★ 在进入任何业务逻辑之前先校验作用域：

        教师只能看**自己所教班级**的作业数据。
        系统管理员一律拒绝（只能看跨校汇总）。

      这一层如果漏了，后果不是「界面多显示几行」——
      而是新入职的老师登录后能看到全校三年的成绩。
      以前所有列表都走 `filter(org_id=...)`，就是这个状态。

    ★ 放在 `initial()` 而不是各 `get()` 里：DRF 的 `initial()` 在
      权限类之后、方法之前执行，改一处覆盖全类，
      以后新加的方法不会再漏。
    """

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        pk = kwargs.get("pk")
        if pk is not None:
            assert_assignment_scope(request.user, int(pk))


# ══════════════════════════════════════════════════════════════
#  列表 / 详情
# ══════════════════════════════════════════════════════════════


class GradingBoardView(APIView):
    """`GET /api/v1/grading/board/` 跨班待批总控台。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.assignment.models import Assignment

        org_id = _org_id(request)
        q = request.query_params
        scope = q.get("scope", "todo")
        if scope not in ("todo", "all"):
            scope = "todo"
        raw_cid = q.get("classroom_id")
        classroom_id: int | None = None
        if raw_cid not in (None, ""):
            try:
                classroom_id = int(raw_cid)
            except (TypeError, ValueError):
                raise ValidationFailed(detail="classroom_id 必须是整数")
        try:
            limit = min(max(int(q.get("limit", 30)), 1), 60)
        except (TypeError, ValueError):
            limit = 30

        visible_qs = scope_assets(Assignment.objects.for_org(org_id), request.user)
        return ok(
            GradingSelector.grading_board(
                org_id,
                visible_qs,
                scope=scope,
                classroom_id=classroom_id,
                limit=limit,
            )
        )


class ScoreListView(APIView):
    """`GET /api/v1/grading/scores/` 评分列表。

    ★ `all=1` / `limit=N`：按条件**全量返回**（查看详情要看到该生全部
      评分，不能被默认 20 条分页截掉）。不加参数时仍走标准分页。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        qs = GradingSelector.list_scores(
            org_id,
            assignment_id=int(q["assignment_id"]) if q.get("assignment_id")
            else None,
            student_id=int(q["student_id"]) if q.get("student_id") else None,
            # ★ 阅卷页「批改记录」按当前这一题取（2026-11-22）。
            #   前端一直在传这个参数，视图层没接 ⇒ 静默返回整卷记录。
            paper_item_id=(
                int(q["paper_item_id"]) if q.get("paper_item_id") else None),
            states=_strs(q.get("state")),
            methods=_strs(q.get("method")),
            only_needs_review=q.get("needs_review") in ("1", "true", "True"),
            only_final=q.get("only_final") in ("1", "true", "True"),
        )
        # ★ 教师只能看自己所教班级的成绩；系统管理员得空集（明细不给）。
        #   ★★ 这一行是「教师能看到全校成绩」那个缺陷的唯一修复点 ——
        #      不接这里，前面所有权限类都拦不住它，因为接口本身是合法的。
        qs = scope_scores(qs, request.user)
        all_rows = q.get("all") in ("1", "true", "True")
        limit = int(q.get("limit") or 0)
        if all_rows or limit:
            cap = max(1, min(limit or 5000, 5000))
            rows = list(qs[:cap])
            return ok({
                "items": ScoreResultSerializer(rows, many=True).data,
                "total": len(rows),
                "truncated": len(rows) >= cap,
            })
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(
            ScoreResultSerializer(page, many=True).data)


class ScoreDetailView(APIView):
    """`GET /api/v1/grading/scores/{id}/` 评分详情。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        r = GradingSelector.get(org_id, pk)
        if r is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")
        assert_assignment_scope(request.user, r.assignment_id, what="这条评分")
        return ok(ScoreResultSerializer(r).data)


# ══════════════════════════════════════════════════════════════
#  自动批改
# ══════════════════════════════════════════════════════════════


class AutoGradeAssignmentView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/auto-grade/` 整卷自动批改。

    ★ 不传 `student_ids` 时批改**已交卷**的学生——而不是全班。
      给未交卷的学生建一批 0 分记录会让成绩单出现大量假的 0 分，
      而老师需要的是「谁还没交」这个信息。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = AutoGradeAssignmentSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        sids = v.get("student_ids")
        if not sids:
            sids = _submitted_students(org_id, pk)
        if not sids:
            return ok({
                "students": 0, "graded": 0, "skipped_subjective": 0,
                "no_response": 0, "needs_review": 0, "failed": [],
            }, message="该任务下还没有已交卷的学生")

        # ★★ 批改循环已抽到 `apps.grading.tasks.run_auto_grade_batch`
        #    （U28b）。原因不是「整洁」：
        #    同步与异步必须跑**同一份**循环，否则「界面点批改」和
        #    「队列里跑的批改」会在某次改动后开始分叉 ——
        #    而分叉的表现是「线上异步批的分比本地少几题」，极难发现。
        #
        #    ★ `dispatch_auto_grade` 内部按 `ZF_TASK_MODE` 分叉：
        #      inline（默认）→ 当场同步判完，返回结构与本轮之前一致；
        #      queued        → 投 `p2_recompute`，返回 `task_id` 供轮询。
        res = dispatch_auto_grade(
            org_id=org_id,
            assignment_id=pk,
            student_ids=[int(x) for x in sids],
            created_by_id=getattr(request.user, "pk", None),
            options={
                "allow_partial": v.get("allow_partial", False),
                "partial_factor": v.get("partial_factor", 0.5),
                "subject": v.get("subject") or "",
            },
        )

        if res["queued"]:
            # ★ 异步受理：**不返回假汇总**（见 dispatch 的 docstring）。
            #   计数一律 0，前端必须去轮询 `GET /api/v1/tasks/{run_id}/`。
            return ok({
                "run_id": res["run_id"],
                "task_id": res["task_id"],
                "queued": True,
                "students": len(sids),
                "graded": 0, "skipped_subjective": 0,
                "no_response": 0, "needs_review": 0,
                "failed": [], "failed_count": 0,
                "recompute_ok": 0, "recompute_failed": [],
            }, message=(
                f"已提交批改任务（{len(sids)} 名学生），可以关闭页面，"
                f"稍后在任务进度里查看结果"
            ))

        summ = res["summary"]
        return ok({
            "run_id": res["run_id"],
            "task_id": "",
            "queued": False,
            "students": summ["students"],
            "graded": summ["graded"],
            "skipped_subjective": summ["skipped_subjective"],
            "no_response": summ["no_response"],
            "needs_review": summ["needs_review"],
            "failed": summ["failed"],
            "failed_count": summ["failed_count"],
            "recompute_ok": summ["recompute_ok"],
            "recompute_failed": summ["recompute_failed"],
        }, message=(
            f"已批改 {summ['students']} 名学生，"
            f"{summ['graded']} 题自动判分，"
            f"{summ['needs_review']} 题待人工确认"
            + (f"；{len(summ['recompute_failed'])} 人学情重算失败"
               if summ["recompute_failed"] else "")
        ))


def _submitted_students(org_id: int, assignment_id: int) -> list[int]:
    """该任务下**已交卷**的学生。"""
    from apps.assignment.models import AssignmentStudent

    return list(
        AssignmentStudent.objects.for_org(org_id)
        .filter(assignment_id=assignment_id,
                status__in=["SUBMITTED", "SCANNED"])
        .values_list("student_id", flat=True)
    )


class GradingRosterView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/roster/` 批改工作台的学生名单。

    ★★ 2026-10-17 新增（需求方口径）：

        「批改界面应该显示学生名单、显示交卷情况；已交卷的可以在
          该学生后面点『批改』，批改后可以点『查看详情』；
          也可以点『批改全班』。」

      → 这个接口就是那张表的**唯一数据源**：每生一行，带
        交卷状态、批改进度、待人工确认数、总分。

    ★ 它是**只读**的；「批改」动作仍走既有的
      `/grading/assignments/{id}/auto-grade/`（带 `student_ids=[该生身份行 id]`），
      不在这里另开第二个批改入口。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        return ok(GradingSelector.roster(org_id, pk))


class GradingStudentItemsView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/students/{sid}/items/`

    该生**全部卷面题** + 评分/作答（未批的题也返回）。
    查看详情弹窗与主观题录分入口共用它。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, sid: int) -> Response:
        org_id = _org_id(request)
        try:
            return ok(GradingSelector.student_items(org_id, pk, sid))
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=str(exc)) from exc


class GradingProgressView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/progress/` 批改进度。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        return ok(GradingSelector.progress(org_id, pk))


class ReviewQueueView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/review-queue/` 待人工确认队列。

    ★ 返回**完整列表**而不分页：队列是「老师要一次看完的工作量」，
      分页会让他不知道还剩多少。上限由 `limit` 参数控制（默认 200），
      超过时返回 `truncated=true` 提示。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        limit = int(request.query_params.get("limit") or 200)
        prog = GradingSelector.progress(org_id, pk)
        rows = list(GradingSelector.review_queue(org_id, pk, limit=limit + 1))
        truncated = len(rows) > limit
        rows = rows[:limit]
        return ok({
            "assignment_id": pk,
            "count": len(rows),
            "needs_review_total": prog["needs_review"],
            "truncated": truncated,
            "items": ScoreResultSerializer(rows, many=True).data,
        })


# ══════════════════════════════════════════════════════════════
#  人工录分 / 确认 / 作废
# ══════════════════════════════════════════════════════════════


class ManualScoreView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/manual-score/` 人工录分。

    ★ 超过配分会被拒（`GRADING.SCORE_EXCEED_MAX`），
      且**改分写审计**——成绩修改是合规关注点，
      要能追溯「谁在什么时候把 3 分改成了 5 分」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = ManualScoreSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        obj = GradingService.enter_manual_score(
            org_id=org_id, assignment_id=pk,
            student_id=v["student_id"], paper_item_id=v["paper_item_id"],
            score=v.get("score"), operator_id=request.user.id,
            reason=v.get("reason", ""),
            # ★ 整题按小问录分（2026-11-07）：键是序号，服务层校验上限并求和
            sub_scores=v.get("sub_scores") or None,
        )
        return ok(ScoreResultSerializer(obj).data, message="已录分")


class BatchManualScoreView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/batch-manual-score/` 整列粘贴录分。

    ★ 逐行复用单题录分逻辑，业务校验失败逐行返回、不静默吞掉。
    """
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = BatchManualScoreSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = GradingService.batch_enter_manual_score(
            org_id=org_id, assignment_id=pk, rows=v["scores"],
            operator_id=request.user.id, reason=v.get("reason", ""),
        )
        return ok(res, message=f"批量录分完成：成功 {res['count']} 行，失败 {res['failed']} 行")


class ConfirmScoreView(APIView):
    """`POST /api/v1/grading/scores/{id}/confirm/` 确认单条评分。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = ConfirmScoreSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        _row = GradingSelector.get(org_id, pk)
        if _row is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")
        assert_assignment_scope(request.user, _row.assignment_id, what="这条评分")
        obj = GradingService.confirm_score(
            org_id=org_id, score_result_id=pk,
            operator_id=request.user.id,
            modified=v.get("modified", False),
            reason=v.get("reason", ""),
        )
        return ok(ScoreResultSerializer(obj).data, message="已确认")


class ConfirmClassView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/confirm-class/` 批量确认。

    ★★ 只处理 `AUTO_GRADED`：

        批量确认会把机器**不确定**的当成已确认的，等于跳过仲裁环节。
        所以 `NEEDS_REVIEW` 的必须逐条走 `ConfirmScoreView`。

    ★ 超过 `max_count` 时**拒绝并告知数量**：
      「一键确认全班」是危险动作，给一道误点防线。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = ConfirmClassSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        from apps.grading.models import ScoreResult

        n = ScoreResult.objects.for_org(org_id).filter(
            assignment_id=pk, state="AUTO_GRADED").count()
        if n > v.get("max_count", 500):
            raise ValidationFailed(
                detail=f"待确认 {n} 条，超过单次上限 {v['max_count']} 条。"
                       f"请分批确认，或先处理完待人工确认的题目",
                extra={"pending": n, "max_count": v["max_count"]},
            )

        res = GradingService.confirm_class(
            org_id=org_id, assignment_id=pk,
            operator_id=request.user.id, reason=v.get("reason", ""),
        )
        return ok(res, message=(
            f"已确认 {res['confirmed']} 条，"
            f"仍有 {res['needs_review_remaining']} 条待人工确认"
        ))


class VoidScoreView(APIView):
    """`POST /api/v1/grading/scores/{id}/void/` 作废一条评分。

    ★ 作废**必须给理由**（序列化器 `allow_blank=False`）：
      作废是合规动作，没有理由的作废事后无法解释。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = VoidScoreSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        _row = GradingSelector.get(org_id, pk)
        if _row is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")
        assert_assignment_scope(request.user, _row.assignment_id, what="这条评分")
        obj = GradingService.void_score(
            org_id=org_id, score_result_id=pk,
            operator_id=request.user.id,
            reason=s.validated_data["reason"],
        )
        return ok(ScoreResultSerializer(obj).data, message="已作废")


def _strs(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [p.strip() for p in str(raw).replace("，", ",").split(",")
            if p.strip()] or None


# ══════════════════════════════════════════════════════════════
#  ★ 主观题阅卷（21 文档任务一 · 2.4）
# ══════════════════════════════════════════════════════════════
#
#  路由前缀与其它批改接口一致（`/api/v1/grading/`），
#  但**语义是另一条轴**：
#
#      roster/  按学生看（谁交、谁批完）
#      review/  按题看（第 11 题批了几份、下一份是谁）
#
#  ★ 四个端点都不写状态机，只读写 `score_result` / `subjective_crop`。


class ReviewItemsView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/review/items/`

    主观题清单 + 逐题批改进度。阅卷页左栏的数据源。

    ★ 只含**主观题**：客观题机器批完了，列在这里只会让老师
      以为「还要我批」，白点 20 次。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.grading.selectors import review_item_progress

        org_id = _org_id(request)
        items, overall = review_item_progress(org_id, pk)
        return ok({
            "assignment_id": pk,
            "items": items,
            "overall": overall,
            "pending": max(0, overall["total"] - overall["graded"]),
        })


class ReviewStudentsView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/review/items/{paper_item_id}/students/`

    某题的逐份学生清单（左滑切换 / 右栏名单）。

    ★ `filter=pending` 排除已评分；`ensure_crops=1`（默认）会为
      当前页缺切图的学生**现生成**切图——历史卡也能直接批。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, paper_item_id: int) -> Response:
        from apps.grading.selectors import review_students
        from apps.grading.serializers import ReviewStudentsQuerySerializer

        org_id = _org_id(request)
        s = ReviewStudentsQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        try:
            data = review_students(
                org_id, pk, paper_item_id,
                only_pending=(v["filter"] == "pending"),
                page=v["page"], page_size=v["page_size"],
                ensure_crops=bool(v["ensure_crops"]),
            )
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=str(exc)) from exc
        return ok(data)


class ReviewScoreView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/review/score/`

    保存一道题的分数并返回**下一位**。

    ★ 越界（> 该题配分）返回 400 `GRADING.SCORE_EXCEED_MAX`；
      重复给分视为修改（状态转 `TEACHER_MODIFIED`），不新增记录。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import ReviewScoreSerializer

        org_id = _org_id(request)
        s = ReviewScoreSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = GradingService.review_score(
            org_id=org_id, assignment_id=pk,
            student_id=v["student_id"], paper_item_id=v["paper_item_id"],
            score=v.get("score"), operator_id=request.user.id,
            reason=v.get("reason", ""),
            sub_scores=v.get("sub_scores"),
            ai_adopted=bool(v.get("ai_adopted")),
        )
        return ok(res, message="已保存")


class ReviewSummaryView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/review/summary/`

    整卷主观题完成情况。全部批完后自动跳到这个汇总页。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.grading.selectors import review_summary

        org_id = _org_id(request)
        try:
            return ok(review_summary(org_id, pk))
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=str(exc)) from exc


class ReviewCropView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/review/items/{paper_item_id}/crop/?student_id=`

    直接返回切图字节（`image/jpeg`）。

    ★ 为什么不在 JSON 里给 URL 让前端 `<img src>`：
      资产接口要 JWT，`<img>` 带不上 `Authorization` 头。
      所以统一走后端中转（前端 `fetchBlob` + `URL.createObjectURL`），
      并在离开页面时 `revokeObjectURL`——否则 45 张切图会一直占着内存。

    ★ 顺序：优先该题切图；没有则回退该生**整页校正图**
      （前端按 `rect` 高亮），最后回退原图。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, paper_item_id: int) -> Response:
        from django.http import HttpResponse

        from apps.grading.selectors import reviewable_students
        from apps.media.services import MediaService
        from apps.omr.models import ScanCard, SubjectiveCrop

        org_id = _org_id(request)
        sid = int(request.query_params.get("student_id") or 0)
        if not sid:
            raise ValidationFailed(detail="缺少 student_id")

        # ★★ 2026-11-21 重写：原实现为「取一张图」调
        #   `review_students(page_size=500, ensure_crops=True)`，
        #   会把这 500 名学生的名单、切图、线上答案全部算一遍，
        #   并在缺切图时**逐个现生成**（每人一次整页图解码 + 裁剪 + 存库）。
        #   中栏每换一个人都可能触发几十秒的写库风暴。
        #
        #   现在：① 名额校验（1 条 exists）；② 取这道题这一份的切图
        #   （1 条）；③ 没有才回退整页图（1 条）。共 3 条只读 SQL。
        if not reviewable_students(org_id, pk).filter(student_id=sid).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail="该生不在这道题的阅卷名单里")

        crop = (
            SubjectiveCrop.objects.for_org(org_id)
            .filter(assignment_id=pk, paper_item_id=paper_item_id,
                    student_id=sid, asset__isnull=False)
            .order_by("page_no", "part_index")
            .only("asset_id")
            .first()
        )
        asset_id = crop.asset_id if crop else None
        if asset_id:
            try:
                blob = MediaService.read_bytes(org_id=org_id, asset_id=asset_id)
                resp = HttpResponse(blob, content_type="image/jpeg")
                resp["Cache-Control"] = "private, max-age=3600"
                return resp
            except Exception:      # noqa: BLE001 —— 回退整页图
                logger.warning("读取切图失败 asset=%s，回退整页图", asset_id)

        # 回退：整页校正图（前端按 rect 定位）
        card = (ScanCard.objects.for_org(org_id)
                .filter(assignment_id=pk, student_id=sid)
                .exclude(status="VOID")
                .order_by("page_no", "id").first())
        fallback_id = (
            (card.display_asset_id or card.rectified_asset_id or card.raw_asset_id)
            if card else None
        )
        if not fallback_id:
            raise ZfError(ErrorCode.SCAN_DISPLAY_UNAVAILABLE,
                          detail="该生没有可展示的答卷图，无法阅卷")
        blob = MediaService.read_bytes(org_id=org_id, asset_id=fallback_id)
        resp = HttpResponse(blob, content_type="image/png")
        resp["Cache-Control"] = "private, max-age=600"
        resp["X-Zf-Fallback"] = "PAGE"
        return resp


class CorrectAnswerView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/review/items/{paper_item_id}/answer/`

    阅卷时就地更正**这道题在这一份卷上的**标准答案。

    ★ 为什么不是在题库里改：判分取 `snapshot_json["answer"]` 优先，
      而已定稿卷子的快照被刻意冻结（`refresh_snapshots` 只允许 DRAFT）。
      老师批改时发现答案写漏了，改题库对这份卷一点用都没有 ——
      这条端点改的是卷面快照，只影响这一份卷。

    ★ 不改任何已落库的成绩：`ScoreResult` 一条都不动。要让历史分变，
      必须老师自己改分或重批（都有审计）。否则一次改答案会让全班
      已公布的成绩静默变化。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, paper_item_id: int) -> Response:
        from apps.grading.serializers import CorrectAnswerSerializer

        org_id = _org_id(request)
        s = CorrectAnswerSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = GradingService.correct_answer(
            org_id=org_id,
            assignment_id=pk,
            paper_item_id=paper_item_id,
            answer=v["answer"],
            reason=v.get("reason") or "",
            sync_to_question=bool(v.get("sync_to_question")),
            operator_id=request.user.id,
        )
        msg = f"标准答案已更正，已有 {res['affected_scores']} 份按旧答案判过"
        if res["synced_to_question"]:
            msg += "；题库已同步"
        return ok(res, message=msg)


# ══════════════════════════════════════════════════════════════
#  ★★ 错因标签（U32）：AI 先判 + 老师一键审
# ══════════════════════════════════════════════════════════════
#
#  四个端点分两类：
#
#    · 写：`ai-error-tags/`（批量让模型判）、`error-tags/`（老师确认）
#    · 读：`error-tag-candidates/`（待核实线索清单）
#
#  ★★ 读的那一支**刻意不叫** `error-tags/`：
#     它与 `GET /analytics/error-tags/`（正式错因分布）是两个东西。
#     名字撞上之后，前端一定会有人接错，而接错的表现是
#     「拿未经核对的猜测当统计结论」—— 恰恰是方案 B 要避免的事。


def _require_score(request: Request, pk: int):
    """取评分记录并校验教学数据作用域。

    ★ 与 `ConfirmScoreView` 同样的两道检查，抽成函数是为了
      两个新端点（判定 / 确认）不各写一遍 —— 少写一次就是
      「新入职老师能看到全校成绩」那类缺陷的入口。
    """
    org_id = _org_id(request)
    row = GradingSelector.get(org_id, pk)
    if row is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="评分记录不存在")
    assert_assignment_scope(request.user, row.assignment_id, what="这条评分")
    return org_id, row


class JudgeErrorTagView(APIView):
    """`POST /api/v1/grading/scores/{id}/ai-error-tag/` 让模型判一条错因。

    ★★ 产出是**待核实线索**（`tag_source=AI`），**不计入任何统计**。

    ★ 老师已确认过的记录会返回 `SKIPPED_TEACHER_CONFIRMED` 而不是覆盖。
      HTTP 仍是 200 —— 这不是错误，是「按设计没动」。用 4xx 会让前端
      弹一个红框，老师以为判失败了。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.services import ErrorTagService

        org_id, _row = _require_score(request, pk)
        res = ErrorTagService.judge_one(
            org_id=org_id, score_result_id=pk,
            operator_id=request.user.id,
        )
        msg = {
            "OK": "已生成错因线索（待老师确认后才进统计）",
            "SKIPPED_BLANK": "学生没有作答，这一类由系统直接统计，无需 AI 判断",
            "SKIPPED_TEACHER_CONFIRMED": "这道题老师已经确认过，未被覆盖",
            "NO_TAG": "信息不足以判断错因，已如实留空",
            "UNKNOWN_TAG": "模型返回了无法识别的错因，未采纳",
            "FAILED": "AI 判定失败，可稍后重试",
        }.get(res["status"], "已处理")
        return ok(res, message=msg)


class ConfirmErrorTagView(APIView):
    """`PATCH /api/v1/grading/scores/{id}/error-tags/` 老师确认/修改错因。

    ★★ 这是**唯一**能让错因进正式统计的入口。

    ★ `tags: []` 是合法输入（「我看过了，不属于这六类」），
      与「还没人看」必须区分：前者清掉 AI 线索，后者留着。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def patch(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import ConfirmErrorTagSerializer
        from apps.grading.services import ErrorTagService

        org_id, _row = _require_score(request, pk)
        s = ConfirmErrorTagSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = ErrorTagService.confirm(
            org_id=org_id, score_result_id=pk,
            tags=list(v["tags"]), operator_id=request.user.id,
            note=v.get("note", ""),
        )
        n = len(res["confirmed_tags"])
        return ok(res, message=(
            f"已确认 {n} 个错因，已计入正式统计" if n
            else "已确认这道题不属于六类错因，未计入统计"
        ))


class JudgeErrorTagsBatchView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/ai-error-tags/` 批量判定。

    ★ 不传 `score_result_ids` / `paper_item_ids` 时，自动挑
      「这一批里答错的、老师还没确认过的」题（最多 `limit` 条）。
      自动挑而不是全判：一个班 45 人 × 25 题 = 1125 次调用，
      而其中大半是同一处错，判 30 条已经够看出模式。

    ★★ 按 `ZF_TASK_MODE` 分叉：`queued` 时**不返回假汇总**
      （`summary=None`），前端必须去轮询 `/api/v1/tasks/{run_id}/`。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import JudgeErrorTagSerializer
        from apps.grading.services import MAX_JUDGE_ITEMS, ErrorTagService
        from apps.grading.tasks import dispatch_judge_error_tags

        org_id = _org_id(request)
        s = JudgeErrorTagSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        sids = [int(x) for x in (v.get("score_result_ids") or [])]
        pids = [int(x) for x in (v.get("paper_item_ids") or [])]
        limit = min(int(v["limit"]), MAX_JUDGE_ITEMS)

        if sids:
            # ★ 显式指定时也要过一遍筛选：老师可能把答对的题也传进来，
            #   判它没有意义（模型会硬凑一个错因）。
            sids = ErrorTagService.judge_candidates(
                org_id=org_id, assignment_id=pk, limit=limit,
                score_result_ids=sids,
            )
        else:
            sids = ErrorTagService.judge_candidates(
                org_id=org_id, assignment_id=pk, limit=limit,
                paper_item_ids=pids or None,
            )

        if not sids:
            return ok({
                "run_id": None, "task_id": "", "queued": False,
                "candidates": 0, "summary": None,
            }, message=(
                "没有需要判定的题（可能都已确认过，或没有答错的题）"
            ))

        res = dispatch_judge_error_tags(
            org_id=org_id, assignment_id=pk,
            score_result_ids=sids,
            created_by_id=getattr(request.user, "pk", None),
        )

        if res["queued"]:
            return ok({
                "run_id": res["run_id"],
                "task_id": res["task_id"],
                "queued": True,
                "candidates": len(sids),
                "summary": None,
            }, message=(
                f"已提交 {len(sids)} 条错因判定，可以关闭页面，"
                f"稍后在任务进度里查看结果"
            ))

        summ = res["summary"] or {}
        return ok({
            "run_id": res["run_id"],
            "task_id": "",
            "queued": False,
            "candidates": len(sids),
            "summary": summ,
            "dispatch_fallback": res.get("dispatch_fallback", ""),
        }, message=(
            f"已判定 {summ.get('judged', 0)} 条错因线索，"
            f"{summ.get('skipped', 0)} 条无需判定，"
            f"{summ.get('no_tag', 0)} 条信息不足；"
            f"这些都还没进统计，请老师确认"
        ))


class ErrorTagCandidateView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/error-tag-candidates/`

    **待核实线索**清单（AI 判了、没人确认）。

    ★★ 与 `GET /api/v1/analytics/error-tags/` 是两个不同的东西：
      那个是正式统计（只含教师确认的 + 空白未答），这个是待办清单。
      前端的正确用法是「两张表分开显示」，不是把两者相加。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.grading.services import ErrorTagService

        org_id = _org_id(request)
        limit = int(request.query_params.get("limit") or 100)
        # ★ 按当前题的题型排错因顺序（2026-11-21）：
        #   计算题把「计算错误」推第一，简答题把「概念混淆」推第一。
        #   ★ 只影响顺序与折叠，四类一个都不删 —— 主观题也会算错。
        qtype = ""
        item_id = int(request.query_params.get("paper_item_id") or 0)
        if item_id:
            from apps.paper.models import PaperItem

            item = (
                PaperItem.objects.for_org(org_id)
                .filter(pk=item_id)
                .select_related("question")
                .first()
            )
            if item is None:
                raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                              detail="该卷面题不存在")
            qtype = str(getattr(item.question, "type", "") or "")
        return ok(ErrorTagService.pending_list(
            org_id=org_id, assignment_id=pk,
            limit=max(1, min(limit, 500)), question_type=qtype))


# ══════════════════════════════════════════════════════════════
#  填空等价判定（P0-1，2026-11-20 接通）
# ══════════════════════════════════════════════════════════════
#
#  两个端点与错因判定同构：
#    · 写：`scores/{id}/ai-fill-equiv/`（单条）、`assignments/{id}/ai-fill-equvs/`（批量）
#    · 判等结论高置信会改分，但写 `method=AI_EQUIV` 审计留痕、教师可推翻；
#      低置信转 NEEDS_REVIEW，不进最终统计。

class JudgeFillBlankEquivView(APIView):
    """`POST /api/v1/grading/scores/{id}/ai-fill-equiv/` 判一条填空等价。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import JudgeFillBlankEquivSerializer
        from apps.grading.services import FillBlankEquivService

        org_id, _row = _require_score(request, pk)
        s = JudgeFillBlankEquivSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = FillBlankEquivService.judge_one(
            org_id=org_id, score_result_id=pk,
            operator_id=request.user.id,
            force=bool(s.validated_data.get("force")),
        )
        msg = {
            "OK": "已按语义等价判定结果更新（教师可在复核里推翻）",
            "UNSURE": "AI 拿不准，已转人工确认",
            "FAILED": "判定失败，可稍后重试",
            "UNKNOWN": "模型输出不合法，未采纳",
            "SKIPPED_NOT_FILL_BLANK": "这不是填空题，未处理",
            "SKIPPED_FINAL": "已定稿，未覆盖教师结论",
            "SKIPPED_ALREADY_CORRECT": "规则已明确判对，未重复判定",
        }.get(res["status"], "已处理")
        return ok(res, message=msg)


class TranscribeScoreCropView(APIView):
    """`POST /api/v1/grading/scores/{id}/ai-transcribe/` 转录精确题块图。

    ★ 只读线索：不判分、不改状态，模型看不清就返回 UNSURE。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.crop_vision import CropVisionService
        from apps.grading.serializers import CropTranscribeSerializer

        org_id, _row = _require_score(request, pk)
        s = CropTranscribeSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = CropVisionService.transcribe_score(
            org_id=org_id, score_result_id=pk,
            operator_id=request.user.id,
            max_cost_yuan=s.validated_data.get("max_cost_yuan"),
        )
        msg = {
            "OK": "已从精确题块图转录作答（仅供核对，不自动改分）",
            "UNSURE": "图中字迹看不清，未猜测",
            "FAILED": "转录失败，可稍后重试",
            "UNKNOWN": "模型输出不合法，未采纳",
        }.get(res["status"], "已处理")
        return ok(res, message=msg)


class ReviewClustersView(_AssignmentScopedView):
    """`GET /api/v1/grading/assignments/{id}/review/clusters/` 同题答案聚类。

    ★ 只读组织视图：返回「哪些人写法一样」，**不返回任何套分能力**。
      依据 5.2 章：相似答案不等于相同得分。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.grading.answer_cluster import AnswerClusterService
        from apps.grading.serializers import ReviewClustersQuerySerializer

        org_id = _org_id(request)
        s = ReviewClustersQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = AnswerClusterService.clusters(
            org_id=org_id, assignment_id=pk,
            paper_item_id=int(v["paper_item_id"]),
            similarity_min=float(v.get("similarity_min") or 0.6),
        )
        return ok(res, message=(
            f"共 {len(res['clusters'])} 组，覆盖 {res['total_students']} 名学生"
        ))


def _suggest_message(res: dict) -> str:
    """建议分结果 → 一句人话（两个入口共用，避免两处文案分叉）。"""
    sug = res.get("ai_suggest") or {}
    if res.get("review_mode") == "dual":
        rv = res.get("review") or {}
        prefix = (
            f"双评（{'+'.join(rv.get('models') or [])}）："
            f"总分 {' / '.join(rv.get('totals') or [])}，"
            f"分差 {rv.get('spread')}（阈值 {rv.get('threshold')}）"
            + ("，已仲裁" if rv.get("arbitrated") else "")
            + ("，**存在分歧，请人工判分**" if rv.get("disagreement") else "")
            + f"；建议 {sug.get('total', '—')} / {sug.get('max', '—')} 分"
        )
    else:
        prefix = (
            f"已给出建议 {sug.get('total', '—')} / {sug.get('max', '—')} 分，"
            f"请逐点确认后保存（不会自动改分）"
        )
    return {
        "OK": prefix,
        "PARTIAL": (
            f"已给出部分建议（{len(sug.get('invalid') or [])} 个评分点不可用），"
            f"请逐点确认"
        ),
        "UNSURE": "AI 没有把握，未给出建议，请按卷面判分",
        "FAILED": "建议生成失败，可稍后重试",
        "UNKNOWN": "模型输出不合法，未采纳",
        "SKIPPED_NOT_SUBJECTIVE": "这不是主观题，不需要评分建议",
        "SKIPPED_FINAL": "已定稿，未覆盖教师结论",
    }.get(res.get("status") or "", "已处理")


def _scan_fill_message(res: dict) -> str:
    """扫描填空批改结果 → 一句人话。

    ★ 文案要把「AI 看到了什么」带出来：教师看到 `0 分` 时最需要知道
      的是转录原文，否则无法判断这条结论该不该信。
    """
    st = res.get("status") or ""
    tr = res.get("transcription")
    seen = f"（AI 认作「{tr}」）" if tr else ""
    if st == "OK":
        if res.get("state") == "NEEDS_REVIEW":
            return f"已批改但转人工复核{seen}：{res.get('note') or '结论不确定'}"
        return (f"AI 已判分 {res.get('score')} / {res.get('max_score')} 分"
                f"{seen}，可在复核里覆盖")
    if st == "NEEDS_REVIEW":
        why = res.get("error") or res.get("note") or "结论不确定"
        return f"转人工复核{seen}：{why}"
    return {
        "SKIPPED_LOCKED": "这一份教师已定稿，未覆盖",
        "SKIPPED_NOT_FILL_BLANK": "这不是填空题，本入口不处理",
        "NO_CROP": "这道题没有可用的题块切图，无法转录",
        "FAILED": "判分失败，可稍后重试",
    }.get(st, "已处理")


class SuggestSubjectiveScoreView(APIView):
    """`POST /api/v1/grading/scores/{id}/ai-suggest/` 逐评分点建议分。

    ★ 只写建议：`score` / `state` / `method` / `score_points["subs"]`
      一律不动。教师采纳走人工录分入口（`review/score`）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import SuggestSubjectiveScoreSerializer
        from apps.grading.services import SubjectiveScoreService

        org_id, _row = _require_score(request, pk)
        s = SuggestSubjectiveScoreSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = SubjectiveScoreService.suggest_one(
            org_id=org_id, score_result_id=pk,
            operator_id=request.user.id,
            force=bool(s.validated_data.get("force")),
            max_cost_yuan=s.validated_data.get("max_cost_yuan"),
            dual=bool(s.validated_data.get("dual")),
        )
        return ok(res, message=_suggest_message(res))


class SuggestForStudentView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/ai-suggest/` 按坐标取建议。

    ★ 与 `/scores/{id}/ai-suggest/` 的区别只有一处：**评分记录不存在时
      先建一个 `PENDING` 空行**。主观题在教师动手前没有评分记录
      （自动批改跳过主观题），所以阅卷页上「45 份全都没批」时
      只有这条入口能用。

    ★ 建的是空行不是分数：`state=PENDING`、`score=0`，任何统计都只读
      终态，因此不会被当成「给了 0 分」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import SuggestForStudentSerializer
        from apps.grading.services import SubjectiveScoreService

        org_id = _org_id(request)
        s = SuggestForStudentSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        sr = SubjectiveScoreService.ensure_score_row(
            org_id=org_id, assignment_id=pk,
            paper_item_id=int(v["paper_item_id"]),
            student_id=int(v["student_id"]),
        )
        res = SubjectiveScoreService.suggest_one(
            org_id=org_id, score_result_id=sr.id,
            operator_id=request.user.id,
            force=bool(v.get("force")),
            max_cost_yuan=v.get("max_cost_yuan"),
            dual=bool(v.get("dual")),
        )
        return ok(res, message=_suggest_message(res))


def _ai_auto_message(res: dict) -> str:
    """主观题自动批改结果 → 一句人话。

    ★ 文案必须带**理由**：`NEEDS_REVIEW` 时老师要知道是「置信度低」还是
      「第 (2) 问判不出」——两者的处理方式完全不同（前者看一眼，
      后者要自己判那一问）。
    """
    st = res.get("status") or ""
    score = res.get("score")
    max_score = res.get("max_score")
    note = res.get("note") or res.get("error") or ""
    if st == "OK":
        return (f"AI 已自动给分 {score} / {max_score} 分"
                f"（{note or '双评一致'}），可随时覆盖")
    if st == "NEEDS_REVIEW":
        return f"转人工复核：{note or 'AI 没把握'}"
    return {
        "SKIPPED_LOCKED": "这一份教师已定稿，未覆盖",
        "SKIPPED_NOT_SUBJECTIVE": "这不是主观题，本入口不处理",
        "SKIPPED_DISABLED": note or "机构未开启主观题自动批改",
        "SKIPPED_NOT_AUTO_TYPE": note or "该题型只给建议、不自动落分",
        "SKIPPED_DUAL_UNAVAILABLE": note or "未配置双评，自动落分不可用",
        "FAILED": note or "批改失败，可稍后重试",
    }.get(st, "已处理")


class ScanFillBlankView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/ai-scan-fill-blank/` 批一份。

    ★ 为什么扫描填空要单独一条链路：自动批改里扫描来源的填空题被整类
      跳过（`SCAN_AUTO_GRADABLE_TYPES` 不含 FILL_BLANK）——因为答题卡
      上确实只有涂点。但**整页扫描/拍照**的填空字就在纸上，只是没人认。
      这条端点把它接上：切图 → 视觉转录 → 判等 → 落分。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.scan_fill_blank import ScanFillBlankService
        from apps.grading.serializers import ScanFillBlankOneSerializer

        org_id = _org_id(request)
        s = ScanFillBlankOneSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = ScanFillBlankService.grade_one(
            org_id=org_id, assignment_id=pk,
            student_id=int(v["student_id"]),
            paper_item_id=int(v["paper_item_id"]),
            operator_id=request.user.id,
            max_cost_yuan=v.get("max_cost_yuan"),
            force=bool(v.get("force")),
        )
        # ★ 让左栏标签**逐份**变（2026-11-21）：前端拿到就就地 +1，
        #   不再等整题跑完再整表刷新。1 条聚合 SQL，按单份摊薄可忽略。
        from apps.grading.selectors import review_item_progress_one

        res["item_progress"] = review_item_progress_one(
            org_id, pk, int(v["paper_item_id"]))
        return ok(res, message=_scan_fill_message(res))


class ScanFillBlankBatchView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/ai-scan-fill-blanks/` 批整题。

    ★ 逐条独立：一份图坏掉不影响其余；返回里逐份给出状态，教师能看到
      哪几份没批成、为什么。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.scan_fill_blank import ScanFillBlankService
        from apps.grading.serializers import ScanFillBlankBatchSerializer

        org_id = _org_id(request)
        s = ScanFillBlankBatchSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = ScanFillBlankService.grade_item(
            org_id=org_id, assignment_id=pk,
            paper_item_id=int(v["paper_item_id"]),
            student_ids=list(v.get("student_ids") or []) or None,
            operator_id=request.user.id,
            max_students=v.get("max_students"),
            max_cost_yuan=v.get("max_cost_yuan"),
            force=bool(v.get("force")),
        )
        return ok(res, message=(
            f"AI 批改完成：直接给分 {res['graded']} 份、"
            f"转人工复核 {res['needs_review']} 份、"
            f"跳过 {res['skipped']} 份、失败 {res['failed']} 份"
        ))


class ScanFillBlankJobView(_AssignmentScopedView):
    """整卷填空题「一键后台批改」（2026-11-21）。

        GET  查最近一次任务的进度（前端轮询）
        POST 提交：预检 → 单飞 → 预算闸 → 投递

    ★ 与 `ai-scan-fill-blanks`（按题批量）的区别：
      · 按题批量**同步**跑完一整题就返回，老师在页面上等着；
      · 本端点**异步**跑完整个卷面所有填空题，关页面也在跑。
      90 次视觉调用串行 8–20 分钟，同步必然超过网关 60s。

    ★ 提交成功也把 `estimate` 原样返回：前端要显示 token 与金额，
      而不是只报一个「已提交」。老师看不到钱花在哪，下次就不敢点。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.grading import scan_fill_blank_job as job

        org_id = _org_id(request)
        data = job.progress(org_id=org_id, assignment_id=pk)
        if data["run_id"] is None:
            # ★ 没有任务时顺带做一次预检：按钮旁边要显示「90 份 · 103k
            #   token · 约 ¥1.0」。不留这个数，老师只能盲点。
            data["precheck"] = job.precheck(
                org_id=org_id, assignment_id=pk)
        return ok(data)

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading import scan_fill_blank_job as job
        from apps.grading.serializers import ScanFillBlankJobSubmitSerializer

        org_id = _org_id(request)
        s = ScanFillBlankJobSubmitSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        res = job.submit(
            org_id=org_id, assignment_id=pk,
            operator_id=request.user.id,
            paper_item_ids=list(v.get("paper_item_ids") or []) or None,
            force=bool(v.get("force")),
            confirm_cost=bool(v.get("confirm_cost")),
        )
        if res["error"] and not res["reused"]:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR, detail=res["error"])

        pre = res["precheck"]
        if res["reused"]:
            msg = "已有批改任务在跑，已切到该任务的进度"
        else:
            msg = (
                f"已提交 {pre['total']} 份，预估 "
                f"¥{pre['estimate']['total_yuan']}（"
                f"{pre['estimate']['tokens_in']:,} / "
                f"{pre['estimate']['tokens_out']:,} token）"
            )
        return ok({
            "run_id": res["run_id"],
            "submitted": res["submitted"],
            "reused": res["reused"],
            "total": pre["total"],
            "skipped_locked": pre["skipped_locked"],
            "skipped_review": pre["skipped_review"],
            "estimate": pre["estimate"],
        }, message=msg)


class ScanFillBlankJobCancelView(_AssignmentScopedView):
    """`POST .../ai-scan-fill-blanks/job/cancel/` 取消后台批改。

    ★ 只置标志位，线程在**下一份开始前**退出：请求已经发出，中途掐断
      拿不到结果、钱照扣（与 `AiScanDock` 的暂停口径一致）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading import scan_fill_blank_job as job

        res = job.cancel(
            org_id=_org_id(request), assignment_id=pk,
            operator_id=request.user.id)
        if not res["cancelled"]:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=res["error"] or "没有正在运行的任务")
        return ok(res, message="已请求取消，手上这一份做完就停")


class AiAutoGradeView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/ai-auto-grade/` 主观题自动批改一份。

    ★★ 与 `ai-scan-fill-blank` **同一个结果契约**（`AiGradeResult`）：
      前端只写一套队列渲染，两种题型在后端分叉。这是「一条队列两种链路」
      的落点——如果每个题型各返回一套键名，模板里迟早会出现
      「填空有分数、主观题显示 —」这种只在某一题型上出现的空列。

    ★ 与「AI 评分建议」的区别（同一份作答，两个端点）：
      · `ai-suggest`：**只写建议**，教师逐份确认（P1 口径）
      · `ai-auto-grade`：**过闸就落分**，不过闸转人工（本轮口径）
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import AutoGradeOneSerializer
        from apps.grading.subjective_auto import (
            SubjectiveAutoGradeService,
        )

        org_id = _org_id(request)
        s = AutoGradeOneSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = SubjectiveAutoGradeService.grade_one(
            org_id=org_id, assignment_id=pk,
            student_id=int(v["student_id"]),
            paper_item_id=int(v["paper_item_id"]),
            operator_id=request.user.id,
            max_cost_yuan=v.get("max_cost_yuan"),
        )
        from apps.grading.selectors import review_item_progress_one

        res["item_progress"] = review_item_progress_one(
            org_id, pk, int(v["paper_item_id"]))
        return ok(res, message=_ai_auto_message(res))


class SuggestSubjectiveScoreBatchView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/ai-suggests/` 批量建议分。"""
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import (
            SuggestSubjectiveScoreBatchSerializer,
        )
        from apps.grading.services import SubjectiveScoreService

        org_id = _org_id(request)
        s = SuggestSubjectiveScoreBatchSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = SubjectiveScoreService.suggest_batch(
            org_id=org_id, assignment_id=pk,
            paper_item_id=v.get("paper_item_id"),
            score_result_ids=list(v.get("score_result_ids") or []),
            operator_id=request.user.id,
            limit=min(int(v["limit"]), SubjectiveScoreService.MAX_BATCH_ITEMS),
            max_cost_yuan=v.get("max_cost_yuan"),
            dual=bool(v.get("dual")),
        )
        return ok(res, message=(
            f"已建议 {res['ok']} 份，跳过 {res['skipped']} 份，"
            f"失败 {res['failed']} 份"
        ))


class JudgeFillBlankEquivBatchView(_AssignmentScopedView):
    """`POST /api/v1/grading/assignments/{id}/ai-fill-equvs/` 批量判等。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.grading.serializers import JudgeFillBlankEquivSerializer
        from apps.grading.services import FillBlankEquivService, MAX_JUDGE_ITEMS

        org_id = _org_id(request)
        s = JudgeFillBlankEquivSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        limit = min(int(v["limit"]), MAX_JUDGE_ITEMS)
        res = FillBlankEquivService.judge_batch(
            org_id=org_id, assignment_id=pk,
            score_result_ids=list(v.get("score_result_ids") or []),
            paper_item_ids=list(v.get("paper_item_ids") or []),
            operator_id=request.user.id,
            limit=limit,
        )
        return ok(res, message=(
            f"判等 {res['judged']} 条，改分 {res['changed']} 条，"
            f"转人工 {res['review']} 条"
        ))
