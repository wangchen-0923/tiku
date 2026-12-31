"""发布任务、逐生乱序映射 · 视图层。

职责：参数校验、权限、调 Service/Selector、序列化。
★ 禁止业务计算、禁止直接 ORM 写。

★★ 本模块有两类接口，认证方式**完全不同**：

    教师端  `/api/v1/assignments/...`         JWT
    学生端  `/api/v1/s/...`                   扫码 token → session token

  ★ 两类的视图类分开写、不共用权限类。学生端接口**不能**接受
    JWT 直接调用——那样一个学生用自己账号就能拿到整班的答题接口
    （包括别人的 `session_token`）。

★★ 学生端最危险的一件事是**泄题**：

  学生拿到的题面里绝不能含 `answer`。这不是「注意一下」能保证的，
  所以学生端用的是**独立序列化函数**（`_student_question`），
  它显式列举允许的字段，而不是从教师端序列化器里删几个字段。
  删字段的写法在将来加字段时必然泄漏。
"""

from __future__ import annotations

from datetime import timedelta
import logging

from django.db import transaction
from django.db.models import Count
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.assignment.models import Assignment, AssignmentStudent
from apps.assignment.selectors import AssignmentSelector
from apps.assignment.serializers import (
    HandInSerializer,
    AssignmentCloseSerializer,
    AssignmentCreateSerializer,
    AssignmentDetailSerializer,
    AssignmentListSerializer,
    AssignmentPublishSerializer,
    AssignmentStudentDetailSerializer,
    AssignmentStudentSerializer,
    AssignmentUpdateSerializer,
    MarkAbsentSerializer,
    StudentBindSerializer,
    StudentSubmitSerializer,
)
from apps.assignment.services import AssignmentService
from apps.common.constants import (
    TRUE_FALSE_CONTENTS,
    printed_option_labels,
)
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.pagination import StandardPagination
from apps.common.scoping import (
    assert_classroom_manage,
    assert_classroom_scope,
    assert_content_readable,
    assert_content_writable,
    scope_assets,
)
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import branch, created, ok
from apps.questionbank.figures import resolve_option_images, snapshot_images

logger = logging.getLogger(__name__)

#: 学生端 session 的请求头
SESSION_HEADER = "HTTP_X_SESSION_TOKEN"


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                      detail="当前账号未绑定机构")
    return int(org_id)


def _must_get(org_id: int, assignment_id: int) -> Assignment:
    a = AssignmentSelector.get_assignment(org_id, assignment_id)
    if a is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="任务不存在")
    return a


def _must_get_readable(request: Request, org_id: int, assignment_id: int) -> Assignment:
    a = _must_get(org_id, assignment_id)
    assert_content_readable(request.user, a, what="该作业")
    return a


def _must_get_writable(request: Request, org_id: int, assignment_id: int) -> Assignment:
    a = _must_get(org_id, assignment_id)
    assert_content_writable(request.user, a, what="该作业")
    return a


# ══════════════════════════════════════════════════════════════
#  教师端：任务
# ══════════════════════════════════════════════════════════════


class AssignmentListCreateView(APIView):
    """`GET /api/v1/assignments/` 列表 · `POST` 新建。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        qs = AssignmentSelector.list_assignments(
            org_id,
            user=request.user,
            status=q.get("status") or None,
            classroom_id=int(q["classroom_id"]) if q.get("classroom_id") else None,
            paper_id=int(q["paper_id"]) if q.get("paper_id") else None,
            keyword=q.get("keyword") or "",
            owner_id=q.get("owner_id"),
        )

        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        aids = [a.id for a in page]
        hand_in_counts = AssignmentSelector.hand_in_counts_for_assignments(org_id, aids)
        return paginator.get_paginated_response(
            AssignmentListSerializer(
                page,
                many=True,
                context={"request": request, "hand_in_counts": hand_in_counts},
            ).data
        )

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = AssignmentCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        # ★★ 只能给自己建的班发作业，且只能使用自己有权查看的试卷。
        assert_classroom_manage(request.user, v["classroom_id"], what="该班级")
        from apps.paper.models import Paper

        paper = Paper.objects.for_org(org_id).filter(pk=v["paper_id"]).first()
        if paper is not None:
            assert_content_readable(request.user, paper, what="该试卷")
        a = AssignmentService.create_assignment(
            org_id=org_id,
            paper_id=v["paper_id"],
            classroom_id=v["classroom_id"],
            title=v["title"],
            start_at=v["start_at"],
            end_at=v["end_at"],
            # ★ 新建表单不再带答题卡；绑定只在作业详情页完成。
            shuffle_questions=v.get("shuffle_questions", False),
            shuffle_options=v.get("shuffle_options", False),
            answer_visibility=v.get("answer_visibility", "AFTER_GRADE"),
            score_visibility=v.get("score_visibility", "TOTAL"),
            allow_late=v.get("allow_late", False),
            pass_ratio=v.get("pass_ratio", 0.6),
            auto_practice=v.get("auto_practice", True),
            auto_grade_on_submit=v.get("auto_grade_on_submit", False),
            created_by_id=request.user.id,
        )
        return created(AssignmentDetailSerializer(
            _must_get(org_id, a.id), context={"request": request}).data)


class AssignmentDetailView(APIView):
    """`GET/PATCH /api/v1/assignments/{id}/` 详情 / 改设置。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        a = _must_get_readable(request, org_id, pk)
        data = AssignmentDetailSerializer(a, context={"request": request}).data
        data["stats"] = AssignmentService.submission_stats(org_id, pk)
        return ok(data)

    def patch(self, request: Request, pk: int) -> Response:
        """改作业设置（白名单字段，见 `AssignmentUpdateSerializer`）。

        ★ 允许改的只有「非结构性」开关、时间窗与**发布前改绑答题卡**；
          `shuffle_*` / `paper_id` / `classroom_id` 一律拒 ——
          乱序已逐生冻结，换卷换班等于换一场考试。
        """
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        s = AssignmentUpdateSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        a = AssignmentService.update_settings(
            org_id=org_id, assignment_id=pk,
            changes=dict(s.validated_data),
            operator_id=request.user.id,
        )
        data = AssignmentDetailSerializer(
            _must_get(org_id, a.id), context={"request": request}).data
        data["stats"] = AssignmentService.submission_stats(org_id, pk)
        return ok(data, message="设置已保存")


class AssignmentBindSheetView(APIView):
    """`POST /api/v1/assignments/{id}/bind-sheet/` 作业页唯一绑定入口。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        tid = request.data.get("template_id") or request.data.get(
            "sheet_template_id")
        try:
            tid = int(tid)
        except (TypeError, ValueError):
            raise ValidationFailed(detail="请选择要绑定的答题卡")
        AssignmentService.bind_sheet(
            org_id=org_id, assignment_id=pk, template_id=tid,
            operator_id=request.user.id,
        )
        a = _must_get(org_id, pk)
        data = AssignmentDetailSerializer(a, context={"request": request}).data
        data["stats"] = AssignmentService.submission_stats(org_id, pk)
        return ok(data, message="答题卡已绑定")


class AssignmentPublishView(APIView):
    """`POST /api/v1/assignments/{id}/publish/` 发布。

    ★ 发布是**幂等**的：重复发布不会重新乱序（服务层保证）。
      所以前端可以安全地重试——这对「点了发布但网络断了」
      这种常见情况很重要。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        s = AssignmentPublishSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = AssignmentService.publish(
            org_id=org_id, assignment_id=pk,
            operator_id=request.user.id,
            student_ids=s.validated_data.get("student_ids"),
        )
        msg = ("已重新发布（名单已补齐，乱序映射未变）"
               if res.get("republished") else "已发布")
        return ok(res, message=msg)


class AssignmentCloseView(APIView):
    """`POST /api/v1/assignments/{id}/close/` 关闭。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        s = AssignmentCloseSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        a = AssignmentService.close(
            org_id=org_id, assignment_id=pk,
            operator_id=request.user.id,
            reason=s.validated_data.get("reason", ""),
        )
        return ok(
            AssignmentDetailSerializer(
                _must_get(org_id, a.id), context={"request": request}
            ).data,
            message="已关闭",
        )


class AssignmentArchiveView(APIView):
    """`POST /api/v1/assignments/{id}/archive/` 归档。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        a = AssignmentService.archive(
            org_id=org_id, assignment_id=pk, operator_id=request.user.id)
        return ok(
            AssignmentDetailSerializer(
                _must_get(org_id, a.id), context={"request": request}
            ).data,
            message="已归档",
        )


class AssignmentDeleteView(APIView):
    """`DELETE /api/v1/assignments/{id}/` 删除草稿作业。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def delete(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        AssignmentService.delete_draft(
            org_id=org_id, assignment_id=pk, operator_id=request.user.id)
        return ok({"id": pk}, message="草稿作业已删除")


class AssignmentScanCardsView(APIView):
    """`GET /api/v1/assignments/{id}/scan-cards/` 学生 × 扫描页。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.omr.selectors import ScanCardSelector

        org_id = _org_id(request)
        _must_get_readable(request, org_id, pk)
        return ok(ScanCardSelector.assignment_scan_cards(org_id, pk))


class AssignmentStudentsView(APIView):
    """`GET /api/v1/assignments/{id}/students/` 名单与状态。

    ★ 不返回 `question_order` / `option_order` 全文：
      一份 25 题的任务 × 45 人 = 上千条映射，列表接口带上它
      会让响应体到几 MB，而老师根本不需要逐条看。
      需要核对走 `/{id}/students/{sid}/` 单生详情。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_readable(request, org_id, pk)
        qs = AssignmentSelector.list_assignment_students(
            org_id, pk, status=request.query_params.get("status") or None
        )

        # ★ 学号与姓名**直接来自 `assignment_student` 的身份快照**
        #   （2026-10-16 修）：原来学号要去名册表按 `student_id` 取，
        #   而未绑账号的学生 `student_id` 为空 → 整列空白。
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(
            AssignmentStudentSerializer(page, many=True).data)


class AssignmentStudentDetailView(APIView):
    """`GET /api/v1/assignments/{id}/students/{sid}/` 单生详情（含乱序映射）。

    ★ `sid` 是 `student_id`（该生的**身份行 id**，见
      `accounts.StudentIdentityService`）。发布任务时每个学号都会建一行，
      所以这里永远能取到确定的一条 —— 不再有「未绑账号 → `student_id`
      为空 → 取不到人」的情况。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, sid: int) -> Response:
        org_id = _org_id(request)
        _must_get_readable(request, org_id, pk)
        row = AssignmentSelector.get_assignment_student(org_id, pk, sid)
        if row is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail="该学生不在本任务名单里")
        return ok(AssignmentStudentDetailSerializer(row).data)


class MarkAbsentView(APIView):
    """`POST /api/v1/assignments/{id}/mark-absent/` 标记缺考。

    ★ 必须**显式指定学生**（序列化器 `allow_empty=False` 拦空列表）。
      不提供「全部未交的都算缺考」这种批量动作——
      那会把「卡还没扫」的学生一起判缺考，
      而缺考与未交在成绩单上是两件事。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        s = MarkAbsentSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        n = AssignmentService.mark_absent(
            org_id=org_id, assignment_id=pk,
            student_ids=s.validated_data["student_ids"],
            operator_id=request.user.id,
            reason=s.validated_data.get("reason", ""),
        )
        return ok({"marked": n}, message=f"已标记 {n} 人为缺考")


class HandInView(APIView):
    """`/api/v1/assignments/{id}/hand-in/` 实物收交登记（P1）。

    - `GET`：一次给全 `stats` / `map` / `missing`
      · `map` 给座位收交图层上色（`{student_id: HANDED|MISSING|UNKNOWN}`）
      · `missing` 给「复制未交名单」，**只含明确未交**，不含未登记
    - `POST`：`{student_ids, status}` 批量登记 / 撤销

    ★ 一次给全的理由：座位图层和未交名单是同一屏的两个出口，
      分两个接口会让「图层说 3 人未交、名单只有 2 条」这种不一致
      有机会发生（中间隔了一次登记）。同一次响应必须自洽。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_readable(request, org_id, pk)
        return ok({
            "stats": AssignmentService.hand_in_stats(org_id, pk),
            "map": {
                str(k): v
                for k, v in AssignmentService.hand_in_map(org_id, pk).items()
            },
            "missing": AssignmentService.missing_list(org_id, pk),
        })

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        s = HandInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        res = AssignmentService.set_hand_in(
            org_id=org_id,
            assignment_id=pk,
            student_ids=s.validated_data["student_ids"],
            status=s.validated_data["status"],
            operator_id=request.user.id,
        )
        stats = AssignmentService.hand_in_stats(org_id, pk)
        msg = f"已更新 {res['updated']} 人"
        if res["skipped"]:
            # ★ 跳过的原因必须说出来：老师点了 10 个人只变了 8 个，
            #   不解释的话他会以为界面卡了
            msg += f"，{res['skipped']} 人已有「已交」记录未改动"
        if res["unmatched"]:
            msg += f"，{res['unmatched']} 人未绑定账号、无法登记"
        return ok({**res, "stats": stats}, message=msg)


class AssignmentProgressView(APIView):
    """`GET /api/v1/assignments/{id}/progress/` 一套卷子到哪了（P2）。

    ★ 每段的判据都是已发生的可观测事实（见 `progress_timeline` 的注释）；
      「讲评」只能手工标记，系统推断不了「老师讲过没有」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_readable(request, org_id, pk)
        return ok(AssignmentService.progress_timeline(org_id, pk))


class MarkReviewedView(APIView):
    """`POST /api/v1/assignments/{id}/mark-reviewed/` 标记 / 撤销已讲评。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        _must_get_writable(request, org_id, pk)
        reviewed = bool((request.data or {}).get("reviewed", True))
        res = AssignmentService.mark_reviewed(
            org_id=org_id, assignment_id=pk, reviewed=reviewed,
            operator_id=request.user.id,
        )
        return ok(res, message="已标记讲评" if reviewed else "已撤销讲评标记")


def _board_qs(request, org_id: int):
    """看板可见的作业范围 —— **直接复用列表那个函数**。

    ★★ 为什么不再自己判角色：实测踩到「看板 12 份、列表 10 次」，
      根因就是这里按 `Scope.ORG_ALL` 判断、列表按 `scope_assets` 判断，
      两个函数对 L2 学校账户的处理不同。
      归属口径只允许存在于 `scope_assets` 一处。
    """
    return scope_assets(
        Assignment.objects.for_org(org_id), request.user, owner_id=None)


class ClassroomProgressBoardView(APIView):
    """`GET /api/v1/assignments/progress-board/?classroom_id={id}`

    班级看板：**每份进行中的作业卡在哪一步**，按「卡住多少」降序。

    ★ 与 `progress/` 用同一个 `progress_timeline`，不给第二套口径 ——
      看板说卡在批改、点进去说批改完成，是最伤信任的一种不一致。
      代价是每份 74 ms，所以按 `limit` 截断（默认 8）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        """`classroom_id` 可选：

        - **传了** → 这个班看板（`classroom_progress_board`）
        - **没传** → **我教的班**跨班看板（`teacher_progress_board`）

        ★ 跨班是「教 6 个班」的实际场景：老师不该为了知道哪份卷子该批
          而点开 6 次。判据是 `teacher_classroom_ids`（owner ∪ head_teacher），
          **不是**「布置过作业的班」—— 后者是推断，2026-10-21 已明确退场。

        ★ L2 学校平台账户没有「任课班级」，不传 classroom_id 时按本校全部班取。
          否则管理员打开看板永远是空的，会以为功能坏了。
        """
        from apps.common.scoping import Scope, scope_of, teacher_classroom_ids

        org_id = _org_id(request)
        try:
            limit = min(max(int(request.query_params.get("limit", 8)), 1), 20)
        except (TypeError, ValueError):
            limit = 8

        raw = request.query_params.get("classroom_id")
        if raw:
            try:
                classroom_id = int(raw)
            except (TypeError, ValueError):
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail="classroom_id 必须是数字")
            assert_classroom_scope(request.user, classroom_id)
            return ok(AssignmentService.classroom_progress_board(
                org_id, classroom_id, limit=limit,
                visible_qs=_board_qs(request, org_id)))

        if scope_of(request.user) == Scope.ORG_ALL:
            from apps.org.models import Classroom

            ids = list(
                Classroom.objects.filter(org_id=org_id, deleted_at__isnull=True)
                .values_list("id", flat=True)
            )
        else:
            ids = list(teacher_classroom_ids(request.user))
        return ok(AssignmentService.teacher_progress_board(
            org_id, ids, limit=limit, visible_qs=_board_qs(request, org_id)))


# ══════════════════════════════════════════════════════════════
#  ★ 学生端（扫码入口，**不用 JWT**）
# ══════════════════════════════════════════════════════════════


def _resolve_by_publish_token(token: str) -> Assignment:
    """按 `publish_token` 定位任务。

    ★ `publish_token` 是 32 字节随机串（不可枚举），
      等价于一个「任务级的一次性口令」。
      它只授权「进入这个任务」，不授权「以谁的身份」——
      身份由后面的绑定步骤确定。
    """
    token = (token or "").strip()
    if not token:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="缺少扫码令牌")
    a = Assignment.objects.filter(
        publish_token=token
    ).select_related("paper", "classroom").first()
    if a is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                      detail="扫码链接无效或已失效")
    if a.status != "PUBLISHED":
        raise ZfError(
            ErrorCode.ASSIGNMENT_WINDOW_CLOSED,
            detail=f"任务当前状态为 {a.status}，不能作答",
        )
    return a


class StudentEntryView(APIView):
    """`GET /api/v1/s/{publish_token}/` 扫码入口信息。

    ★ **不需要认证**：学生还没登录，这一屏是「确认这是哪个任务」。
      返回的信息必须**最小**——只有任务标题、时间窗、是否需要绑身份。
      多返回一点（如班级名册）就是在未认证的接口上泄漏班级信息。
    """

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def get(self, request: Request, publish_token: str) -> Response:
        a = _resolve_by_publish_token(publish_token)
        now = timezone.now()
        return ok({
            "assignment_id": a.id,
            "title": a.title,
            "start_at": a.start_at,
            "end_at": a.end_at,
            "is_open": a.is_open_at(now),
            "allow_late": a.allow_late,
            "need_bind": True,
        })


class StudentBindView(APIView):
    """`POST /api/v1/s/{publish_token}/bind/` 绑定学生身份。

    用学号 + 姓名匹配班级名册，成功则发 `session_token`。

    ★ 返回的是 `session_token`，后续请求放 `X-Session-Token` 头。
      它绑定到 `(任务, 学生)`，**不能跨任务使用**——
      换成任务级通用 token 的话，一个学生拿到一次就能替全班答题。
    """

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def post(self, request: Request, publish_token: str) -> Response:
        a = _resolve_by_publish_token(publish_token)
        s = StudentBindSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        no = str(v["student_no"]).strip()

        # ★ 先保证该班每个学号都有**学生身份行**（幂等）。
        #   覆盖两种「发布时还没有身份行」的情况：
        #     ① 任务发布早于本功能上线；② 发布之后才加进名册的学生。
        #   不补的话他们会卡在认人这一步（而这正是 2026-10-16 的线上故障）。
        from apps.org.services import ClassroomService

        ClassroomService.ensure_student_identities(
            org_id=a.org_id, classroom_id=a.classroom_id)

        sid = _match_student(
            org_id=a.org_id, classroom_id=a.classroom_id,
            student_no=no, name=v.get("name", ""),
        )
        if sid is None:
            # ★ 业务分支（非错误）：HTTP 200 + `ok=false`，
            #   与 05 文档 1.2 的约定一致。
            return branch(
                "SCAN.STUDENT_NO_UNMATCHED",
                data={"student_no": no},
                message="学号不在本任务名册中，请确认学号与姓名是否正确",
            )

        # ★ 按**学号快照**取名单行，而不是按 `student_id`：
        #   学号是本任务的权威身份（发布时冻结），而 `student_id`
        #   在老任务里可能还是空的（身份行上线之前建的）。
        row = AssignmentStudent.objects.for_org(a.org_id).filter(
            assignment_id=a.id, student_no=no).first()
        if row is None:
            return branch(
                "SCAN.STUDENT_NO_UNMATCHED",
                data={"student_no": no},
                message="该学生不在本任务名单中，请联系老师",
            )
        if row.student_id != sid:
            # ★ 顺手补身份（不重新乱序）：老任务的名单行 `student_id` 为空时，
            #   不补的话后面的 `enter()` 与作答落库都取不到这一行。
            row.student_id = sid
            if not row.student_no:
                row.student_no = no
            row.save(update_fields=["student", "student_no", "updated_at"])

        # 进入（幂等，已交卷则原样返回）
        row = AssignmentService.enter(
            org_id=a.org_id, assignment_id=a.id, student_id=sid,
            device_fingerprint=v.get("device_fingerprint", ""),
        )
        token = _ensure_session_token(row)
        return ok({
            "session_token": token,
            "student_id": sid,
            "status": row.status,
            "has_submitted": row.has_submitted,
        }, message="已进入答题")


class StudentPaperView(APIView):
    """`GET /api/v1/s/{publish_token}/paper/` 取卷面（**不含答案**）。

    ★★ 这是全项目**最需要防泄题**的接口：

        学生拿到的必须只有题面与选项。
        `answer` / `answer_text` / `explanation_*` 一个都不能有。

      实现上用**独立函数** `_student_question()` 显式列举允许字段，
      而不是「拿教师端序列化器删几个字段」——
      删字段的写法在将来给教师端加字段时必然泄漏。
    """

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def get(self, request: Request, publish_token: str) -> Response:
        a = _resolve_by_publish_token(publish_token)
        row = _require_session(request, a)
        if row is None:
            raise ZfError(ErrorCode.AUTH_TOKEN_EXPIRED,
                          detail="请先绑定身份（缺少或无效的 session_token）")

        ordering = _ordering_for(a, row)
        questions = _student_questions(a, ordering, row)
        # ★ 断点续答：把该生未交卷的草稿按卷面题号回填（不含答案）。
        if row.student_id:
            from apps.response.services import ResponseService
            drafts = ResponseService.drafts_payload(
                org_id=a.org_id, assignment_id=a.id,
                student_id=row.student_id,
            )
            for q in questions:
                d = drafts.get(int(q["sheet_seq"]))
                if d:
                    q["draft"] = d
        return ok({
            "assignment_id": a.id,
            "title": a.title,
            "end_at": a.end_at,
            "status": row.status,
            "shuffled_questions": a.shuffle_questions,
            "shuffled_options": a.shuffle_options,
            "total_items": len(questions),
            "items": questions,
        })


class StudentSubmitView(APIView):
    """`POST /api/v1/s/{publish_token}/submit/` 交卷。"""

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def post(self, request: Request, publish_token: str) -> Response:
        a = _resolve_by_publish_token(publish_token)
        row = _require_session(request, a)
        if row is None:
            raise ZfError(ErrorCode.AUTH_TOKEN_EXPIRED,
                          detail="请先绑定身份")
        if row.has_submitted:
            raise ZfError(
                ErrorCode.ASSIGNMENT_ALREADY_SUBMITTED,
                detail="你已交卷，不能重复提交",
            )
        now = timezone.now()
        # ★ 给正在作答的学生 60 秒网络宽限（仅在截止边界之后，不提前放行开考前）
        in_window = a.start_at <= now < (a.end_at + timedelta(seconds=60))
        if not in_window and not a.allow_late:
            raise ZfError(
                ErrorCode.ASSIGNMENT_WINDOW_CLOSED,
                detail="已超过作答截止时间，无法提交（如需补交请联系老师开启允许迟交）",
            )

        s = StudentSubmitSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        from apps.response.services import ResponseService

        saved = 0
        errors: list[dict] = []
        is_final = bool(v.get("final", True))
        for i, ans in enumerate(v.get("answers") or []):
            try:
                payload = {
                    "labels": [str(x).upper() for x in (ans.get("labels") or [])],
                    "blanks": [str(x) for x in (ans.get("blanks") or [])],
                    "subs": dict(ans.get("subs") or {}),
                    "text": str(ans.get("text") or ""),
                }
                elapsed = int(ans.get("elapsed_ms") or 0)
                with transaction.atomic():
                    if is_final:
                        # ★★ final=true 才写正式作答记录。
                        #   走 `record_online`：它内部完成乱序还原，且同时支持
                        #   选项题、填空题、独立主观题与整题（调用方只给卷面题号）。
                        ResponseService.record_online(
                            org_id=a.org_id, assignment_id=a.id,
                            student_id=row.student_id,
                            sheet_seq=ans["sheet_seq"],
                            marked_labels=payload["labels"],
                            blanks=payload["blanks"],
                            subs=payload["subs"],
                            text=payload["text"],
                            source="ONLINE",
                            elapsed_ms=elapsed,
                        )
                    else:
                        # ★★ 草稿只写 ResponseDraft，绝不写 Response：
                        #   自动保存频率高，写进正式表会造海量版本行、
                        #   污染 answered_at 与学情，且让「是否交卷」语义不清。
                        ResponseService.save_draft(
                            org_id=a.org_id, assignment_id=a.id,
                            student_id=row.student_id,
                            sheet_seq=ans["sheet_seq"],
                            payload=payload, elapsed_ms=elapsed,
                        )
                saved += 1
            except Exception as exc:      # noqa: BLE001
                # ★ 逐题独立：一道题数据异常不该让整卷提交失败，
                #   否则学生会丢掉已答的全部内容。
                errors.append({
                    "sheet_seq": ans.get("sheet_seq"),
                    "error": str(exc)[:200],
                })
                logger.warning(
                    "学生作答写入失败 assignment=%s student=%s seq=%s: %s",
                    a.id, row.student_id, ans.get("sheet_seq"), exc,
                )

        if is_final:
            AssignmentService.mark_submitted(
                org_id=a.org_id, assignment_id=a.id,
                student_id=row.student_id,
            )
            # ★ 交卷后清除草稿（草稿只在作答期间有意义）。
            ResponseService.clear_drafts(
                org_id=a.org_id, assignment_id=a.id,
                student_id=row.student_id,
            )

        # ★★ 交卷自动批改（2026-10-17 需求方口径，任务设置里可勾选）。
        #
        #   ★ 只批**他这一份**（不是全班）：他不是最后一个交卷的人。
        #   ★ 批改失败**绝不能**影响交卷 —— 交卷是学生的动作，
        #     批改是派生数据；这里吞掉异常并记日志，
        #     老师仍可在批改工作台点「批改」重来。
        auto_grade: dict | None = None
        if v.get("final", True) and a.auto_grade_on_submit:
            from apps.grading.services import GradingService

            try:
                r = GradingService.auto_grade_assignment(
                    org_id=a.org_id, assignment_id=a.id,
                    student_id=row.student_id,
                )
                auto_grade = {
                    "graded": r.get("graded", 0),
                    "needs_review": r.get("needs_review", 0),
                    "skipped_subjective": r.get("skipped_subjective", 0),
                    "recompute_ok": bool((r.get("recompute") or {}).get("ok")),
                }
            except Exception as exc:      # noqa: BLE001
                logger.warning(
                    "交卷自动批改失败 assignment=%s student=%s: %s",
                    a.id, row.student_id, exc,
                )
                auto_grade = {"error": str(exc)[:200]}

        return ok({
            "saved": saved,
            "failed": len(errors),
            "errors": errors,
            "submitted": is_final,
            #: 草稿保存时间（final=false 时供前端显示「草稿已保存于 HH:MM」）
            "draft_saved_at": None if is_final else timezone.now().isoformat(),
            #: ★ 勾选了「交卷自动批改」时，这里回批改结果（否则为 null）
            "auto_grade": auto_grade,
        }, message=(f"已交卷（{saved} 题）" if is_final
                    else f"草稿已保存（{saved} 题）"))


class StudentFigureContentView(APIView):
    """`GET /api/v1/s/{publish_token}/figures/{asset_id}/` 学生端安全取图。

    ★ 鉴权 + 白名单：必须带有效 `X-Session-Token`，且 `asset_id` 必须属于
      本作业试卷快照引用的题干图或选项图；否则返回 404。
    """

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def get(self, request: Request, publish_token: str, asset_id: int) -> HttpResponse:
        a = _resolve_by_publish_token(publish_token)
        row = _require_session(request, a)
        if row is None:
            raise ZfError(ErrorCode.AUTH_TOKEN_EXPIRED, detail="请先绑定身份")

        from apps.media.models import Asset
        from apps.media.services import MediaService
        from apps.paper.models import PaperItem

        allowed_ids: set[int] = set()
        for snap in (
            PaperItem.objects.for_org(a.org_id)
            .filter(paper_id=a.paper_id)
            .values_list("snapshot_json", flat=True)
        ):
            s = snap or {}
            for img in snapshot_images(s):
                aid = img.get("asset_id")
                if aid is not None:
                    allowed_ids.add(int(aid))
            for opt in (s.get("options") or []):
                if isinstance(opt, dict) and opt.get("image_asset_id") is not None:
                    allowed_ids.add(int(opt["image_asset_id"]))
            for sq in (s.get("sub_questions") or []):
                if not isinstance(sq, dict):
                    continue
                for opt in (sq.get("options") or []):
                    if isinstance(opt, dict) and opt.get("image_asset_id") is not None:
                        allowed_ids.add(int(opt["image_asset_id"]))

        if int(asset_id) not in allowed_ids:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")

        asset = Asset.objects.for_org(a.org_id).filter(pk=asset_id).first()
        if asset is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")

        data = MediaService.read_bytes(org_id=a.org_id, asset_id=int(asset_id))
        resp = HttpResponse(data, content_type=asset.mime or "application/octet-stream")
        resp["Cache-Control"] = "private, max-age=300"
        resp["Content-Length"] = str(len(data))
        return resp


class StudentResultView(APIView):
    """`GET /api/v1/s/{publish_token}/result/` 学生交卷后按可见性规则看结果。"""

    permission_classes = [AllowAny]
    authentication_classes: list = []

    def get(self, request: Request, publish_token: str) -> Response:
        a = _resolve_by_publish_token(publish_token)
        row = _require_session(request, a)
        if row is None:
            raise ZfError(ErrorCode.AUTH_TOKEN_EXPIRED, detail="请先绑定身份")
        if not row.has_submitted:
            raise ZfError(
                ErrorCode.COMMON_INVALID_STATE_TRANSITION,
                detail="尚未交卷，不能查看结果",
            )

        from apps.common.constants import SCORE_FINAL_STATES
        from apps.grading.models import ScoreResult
        from apps.paper.models import PaperItem
        from apps.questionbank.answer_text import answer_text_of
        from apps.response.models import StudentTotalScore

        ordering = _ordering_for(a, row)
        items_by_id = {
            it.id: it
            for it in PaperItem.objects.for_org(a.org_id)
            .filter(paper_id=a.paper_id)
            .select_related("question")
        }
        scores_by_pid = {
            sr.paper_item_id: sr
            for sr in ScoreResult.objects.for_org(a.org_id).filter(
                assignment=a, student_id=row.student_id
            )
        }
        total_row = StudentTotalScore.objects.for_org(a.org_id).filter(
            assignment=a, student_id=row.student_id
        ).first()

        item_ids = list(ordering.question_order)
        graded_done = bool(item_ids) and all(
            (sr := scores_by_pid.get(pid)) is not None
            and str(sr.state) in SCORE_FINAL_STATES
            for pid in item_ids
        )

        score_vis = str(a.score_visibility)
        ans_vis = str(a.answer_visibility)
        show_score = score_vis in ("TOTAL", "DETAIL")
        show_score_detail = score_vis == "DETAIL"
        show_answer = (ans_vis == "AFTER_SUBMIT") or (
            ans_vis == "AFTER_GRADE" and graded_done
        )

        summary = None
        if show_score:
            max_total = sum(
                (float(items_by_id[pid].score) for pid in item_ids if pid in items_by_id),
                0.0,
            )
            if total_row is not None and (graded_done or total_row.graded_at is not None):
                summary = {
                    "pending_grade": False,
                    "total_score": str(total_row.total_score),
                    "max_score": str(round(max_total, 2)),
                    "passed": total_row.passed,
                    "correct_count": total_row.correct_count,
                    "wrong_count": total_row.wrong_count,
                    "blank_count": total_row.blank_count,
                }
            else:
                summary = {
                    "pending_grade": True,
                    "total_score": None,
                    "max_score": str(round(max_total, 2)),
                    "passed": None,
                    "correct_count": 0,
                    "wrong_count": 0,
                    "blank_count": 0,
                }

        items: list[dict] = []
        if show_score_detail or show_answer:
            for idx, pid in enumerate(item_ids, 1):
                it = items_by_id.get(pid)
                if it is None:
                    continue
                snap = it.snapshot_json or {}
                q = it.question
                q_type = str(snap.get("type") or q.type)
                entry: dict = {
                    "sheet_seq": idx,
                    "type": q_type,
                    "max_score": str(it.score),
                    "stem_text": str(snap.get("stem_text") or q.stem_text or ""),
                }
                if show_score_detail:
                    sr = scores_by_pid.get(pid)
                    entry["score"] = str(sr.score) if sr is not None else None
                    entry["is_correct"] = sr.is_correct if sr is not None else None
                    entry["state"] = str(sr.state) if sr is not None else "PENDING"
                if show_answer:
                    subs = snap.get("sub_questions") or []
                    if subs:
                        entry["answer_text"] = "；".join(
                            f"({sq.get('no')}) {answer_text_of(str(sq.get('qtype') or ''), sq.get('answer') or {})}"
                            for sq in subs if isinstance(sq, dict)
                        )
                    else:
                        entry["answer_text"] = answer_text_of(
                            q_type, snap.get("answer") or q.answer or {}
                        )
                    entry["explanation_text"] = str(
                        snap.get("explanation_text") or q.explanation_text or ""
                    )
                items.append(entry)

        return ok({
            "score_visibility": score_vis,
            "answer_visibility": ans_vis,
            "graded_done": graded_done,
            "show_score": show_score,
            "show_score_detail": show_score_detail,
            "show_answer": show_answer,
            "summary": summary,
            "items": items,
        })


# ── 学生端辅助 ──


def _match_student(
    *, org_id: int, classroom_id: int, student_no: str, name: str
) -> int | None:
    """按学号（+ 姓名）在名册里找人，返回该生的**身份行 id**。

    ★ 返回的是 `accounts.User.id`，而这一行可能是
      **没有登录凭据的学生身份行**（`role=STUDENT`）——
      这正是「学生不绑账号也能答题」的关键：认人不需要账号，只需要身份。

    ★ 姓名传了就**必须匹配**：只凭学号的话，
      任何学生输入同学学号就能替人答题，而学号在班上是公开的。

    ★★ 2026-10-16 修复的缺陷（原实现）：

        return row.student_id if row and row.student_id else None

      名册里**找到了**这一行，但学生没绑账号时 `student_id` 是 `None`，
      于是被上层当成「名册里没有这个人」，报「学号不在本任务名册中」。
      **「没绑账号」与「查无此人」是两件事**，必须分开：
      现在找不到行才返回 `None`；行在但还没接身份行的，就地补上。
    """
    from apps.accounts.services import StudentIdentityService
    from apps.org.models import ClassroomStudent

    row = ClassroomStudent.objects.for_org(org_id).filter(
        classroom_id=classroom_id, student_no=str(student_no).strip()
    ).first()
    if row is None:
        return None

    # ★ 双因子强制校验：只要名册记录有姓名，前端传入的姓名必须非空且严格匹配，
    #   防止只凭学号绕过前端校验替他人答题。
    expected_name = (row.name or "").strip()
    given_name = (name or "").strip()
    if expected_name and given_name != expected_name:
        return None

    if row.student_id is None:
        # ★ 名册行还没接身份行（发布早于本功能上线、或发布后才加进名册的
        #   学生）→ 就地建并接上，别把学生挡在门外。
        user = StudentIdentityService.ensure(
            org_id=org_id, student_no=row.student_no, name=row.name)
        row.student = user
        row.save(update_fields=["student", "updated_at"])

    return row.student_id


def _ensure_session_token(row: AssignmentStudent) -> str:
    """确保该生有 `session_token`（没有则生成）。

    ★ 同一个 `(任务, 学生)` 重复绑定时**返回同一个 token**：
      刷新页面不该让之前的会话失效（学生正在答题）。
    """
    if row.session_token:
        return row.session_token
    import uuid

    row.session_token = uuid.uuid4().hex
    row.save(update_fields=["session_token", "updated_at"])
    return row.session_token


def _require_session(
    request: Request, a: Assignment
) -> AssignmentStudent | None:
    """校验 `X-Session-Token` 并返回对应的名单行。"""
    token = (request.META.get(SESSION_HEADER) or "").strip()
    if not token:
        return None
    return AssignmentStudent.objects.filter(
        assignment_id=a.id, session_token=token
    ).first()


def _ordering_for(a: Assignment, row: AssignmentStudent):
    """取该生的卷面顺序。

    ★ 按**名单行**取，不按 `student_id` 回查 —— 老任务的名单行
      `student_id` 可能为空，那时 `filter(student_id=None)` 会命中
      **另一条**名单行，学生会看到别人的乱序卷。
    """
    from apps.response.services import ResponseService

    return ResponseService.ordering_for_row(org_id=a.org_id, row=row)


def _student_sub_questions(snap: dict) -> list[dict]:
    """整题的小问（**绝不含答案**）。

    ★★ 为什么必须下发：整题（材料 + N 个小问）在卷面上是**一道题**，
      学生端如果只渲染一个大文本框，学生就没法分问作答，交上来的
      `answer_json` 里没有 `subs`，判分侧 `_auto_grade_multi()` 会
      整题交人工 —— 于是「整题自动判分」在真实链路上一次都不会发生。

    ★ 只给作答必需的五项（序号/题型/题干/配分/选项）：
      `answer` / `answer_text` 是答案，一个字节都不能出站。
    ★ 小问的选项**不参与卷面乱序**（卷面乱序是按卷面题的印位算的，
      一整道题只有一个框），所以 `position_label` 直接用题库标签。
    """
    raw = [s for s in (snap.get("sub_questions") or [])
           if isinstance(s, dict)]
    out: list[dict] = []
    for s in sorted(raw, key=lambda x: int(x.get("no") or 0)):
        opts = []
        for o in (s.get("options") or []):
            if not isinstance(o, dict):
                continue
            label = str(o.get("label") or "").upper()
            text = str(o.get("content_text") or "")
            opts.append({
                "sheet_label": label,
                "position_label": label,
                "content_html": str(o.get("content_html") or text),
                "content_text": text,
                "image_asset_id": o.get("image_asset_id"),
            })
        out.append({
            "no": int(s.get("no") or 0),
            "type": str(s.get("qtype") or ""),
            "score": str(s.get("score") or 0),
            # ★ 两个字段分开给：小问的 `stem_html` 可能为空（只有纯文本），
            #   把纯文本塞进 html 字段会让它被当富文本渲染（换行丢失）。
            "stem_html": str(s.get("stem_html") or ""),
            "stem_text": str(s.get("stem_text") or ""),
            "options": opts,
        })
    return out


def _student_questions(a: Assignment, ordering, row) -> list[dict]:
    """构造**学生可见**的题面。

    ★★ 显式列举允许字段。**绝不要**从教师端序列化器删字段——
      将来给教师端加 `answer` 之外的字段时必然泄漏。

    ★ 选项顺序按该生卷面顺序重排（`ordering.printed_labels`），
      这样学生看到的选项字母与答题卡上印的一致。
    """
    from apps.paper.models import PaperItem

    items = {
        it.id: it for it in PaperItem.objects.for_org(a.org_id)
        .filter(paper_id=a.paper_id).select_related("question")
    }
    out: list[dict] = []
    for idx, pid in enumerate(ordering.question_order, 1):
        it = items.get(pid)
        if it is None:
            continue
        snap = it.snapshot_json or {}
        q = it.question

        # 选项按卷面顺序重排
        printed = ordering.printed_labels(pid)
        # ★ 选项图由 `images[]` 的 attach_point 解析（快照 options 无此键）
        snap_options = resolve_option_images(
            snap.get("options"), snapshot_images(snap)
        )
        by_label = {
            str(o.get("label", "")).upper(): o
            for o in snap_options
        }
        q_type = snap.get("type") or q.type
        # ★★ 判断题兜底（2026-10-17 线上缺陷）：
        #   题库里 618/619 道判断题没有选项行，快照 `options` 是空数组，
        #   于是**学生端这一题没有任何可点的选项**、答了也存不下来。
        #   这里按规范内容补 `A` = 正确 / `B` = 错误。
        if not printed and (q_type or "").upper() == "TRUE_FALSE":
            printed = ("A", "B")
            by_label = {
                lbl: {"label": lbl, "content_text": text, "content_html": text}
                for lbl, text in TRUE_FALSE_CONTENTS
            }
        # ★ 学生屏幕上看到的标签必须与**印在卡上的**一致：
        #   判断题是 `T`/`F`，其余 `A`/`B`/…（2026-10-16 裁决）。
        #   ★ 两边不一致正是学生最容易涂错的地方。
        labels = printed_option_labels(q_type, len(printed))
        options = [
            {
                #: 显示用标签（判断题是 T/F）——**只用于显示**
                "sheet_label": labels[i],
                #: 作答回传用标签（位置字母 A/B/…）——**提交这个**
                #:
                #: ★★ 判分侧按「卷面第几个框」还原成原题选项，
                #:    `T`/`F` 不是位置字母（`label_index("T")` = 19 → 越界），
                #:    前端把 `sheet_label` 当提交值会直接抛
                #:    「卷面选项 T 超出该题的卷面选项数」。
                "position_label": chr(ord("A") + i),
                "content_html": by_label.get(lbl, {}).get("content_html", ""),
                "content_text": by_label.get(lbl, {}).get("content_text", ""),
                "image_asset_id": by_label.get(lbl, {}).get("image_asset_id"),
            }
            for i, lbl in enumerate(printed)
        ]

        out.append({
            "sheet_seq": idx,                      # ★ 卷面题号
            "score": str(it.score),
            "type": q_type,
            "stem_html": snap.get("stem_html") or q.stem_html,
            "stem_text": snap.get("stem_text") or q.stem_text,
            "options": options,
            # ★ 快照键名是 `images`；对外仍叫 `figures`（前端契约）
            "figures": snapshot_images(snap),
            #: ★ 整题的小问（独立题为空数组）。学生端据此逐问作答 ——
            #:   不下发就只能整题一个文本框，交上来没有 `subs`，
            #:   判分侧会整题交人工（「整题自动判分」永远不会发生）。
            "sub_questions": _student_sub_questions(snap),
            # 以下**刻意不返回**：answer / answer_text /
            # explanation_html / explanation_text / knowledge_nodes /
            # difficulty_* / question_id
        })
    return out
