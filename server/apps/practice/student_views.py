"""学生端「我的练习 / 我的结果」视图。

★★ 与扫码答题链路（`assignment.student_urls`）、教师端（`practice.urls`）**物理分开**：

    · 教师端   JWT + `IsTeacherAccount`
    · 扫码答题 publish_token（URL 随机串）+ session_token（单任务）
    · 学生空间 班级练习码认人 → 学生令牌（跨任务，仅列表与结果）

  学生空间**不接教师 JWT**。入口有两种，签发出**同一种学生令牌**：
    · 无账号：班级练习码 + 学号 + 姓名认人（`/p/enter/`）；
    · 已升级：学号/账号 + 密码登录（`/p/login/`），首次设密走 `/p/password/`。
  两条路都落到既有 `role=STUDENT` 身份行，令牌带签名、仅授权本人数据。

★ 取卷与提交仍走原 `/s/{publish_token}/`，学生令牌只用于「发现」与「回看」。
"""
from __future__ import annotations

from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.serializers import (
    ResetPasswordSerializer,
    StudentLoginSerializer,
    StudentPasswordSerializer,
)
from apps.accounts.services import StudentAccountService, UserService
from apps.common.exceptions import ErrorCode, ZfError
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok, branch
from apps.common.scoping import assert_classroom_manage
from apps.practice.models import PracticeSet
from apps.practice.tokens import (
    InvalidCredential,
    issue_student_token,
    verify_student_token,
)

#: 学生令牌请求头
TOKEN_HEADER = "HTTP_X_STUDENT_TOKEN"


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


def _client_ip(request: Request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def _password_meta(sid: int) -> dict:
    """给认人接口补「是否已设密码 + 账号」，供前端决定是否提示设密。"""
    u = User._base_manager.filter(pk=sid).first()
    if u is None:
        return {"username": "", "has_password": False}
    return {"username": u.username, "has_password": bool(u.can_login)}


def _student_token(request: Request) -> str:
    raw = request.META.get(TOKEN_HEADER, "").strip()
    if not raw:
        raise ZfError(ErrorCode.AUTH_INVALID_CREDENTIALS,
                      detail="缺少学生令牌，请重新认人")
    return raw


def _identity(request: Request) -> dict:
    try:
        return verify_student_token(_student_token(request))
    except InvalidCredential as exc:
        raise ZfError(ErrorCode.AUTH_TOKEN_EXPIRED, detail=str(exc)) from exc


class StudentEnterView(APIView):
    """`POST /api/v1/p/enter/` 班级练习码 + 学号 + 姓名 → 学生令牌。"""

    permission_classes: list = []
    authentication_classes: list = []

    def post(self, request: Request) -> Response:
        from apps.assignment.views import _match_student
        from apps.practice.tokens import verify_entry_code

        code = str(request.data.get("entry_code", "")).strip()
        student_no = str(request.data.get("student_no", "")).strip()
        name = str(request.data.get("name", "")).strip()
        if not code or not student_no or not name:
            # ★ 校验失败是**错误**，必须 400，不能走 `branch()`（那会返回 200，
            #   前端拿到 200 会当成业务分支，日志里也看不出这是坏请求）。
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="班级练习码、学号、姓名均为必填")
        try:
            ctx = verify_entry_code(code)
        except InvalidCredential as exc:
            # ★ 练习码过期/伪造属于凭据无效（401），同样不是业务分支。
            raise ZfError(ErrorCode.AUTH_INVALID_CREDENTIALS,
                          detail=str(exc)) from exc

        sid = _match_student(
            org_id=ctx["org_id"], classroom_id=ctx["classroom_id"],
            student_no=student_no, name=name,
        )
        if sid is None:
            # ★ 非错误分支：名册里查无此人 / 姓名不符。不泄露「哪个学号存在」。
            return branch(ErrorCode.SCAN_STUDENT_NO_UNMATCHED,
                          message="班级、学号或姓名不匹配，请核对后重试")
        token = issue_student_token(
            org_id=ctx["org_id"], classroom_id=ctx["classroom_id"],
            student_identity_id=sid, student_no=student_no,
        )
        return ok({
            "token": token,
            "student_no": student_no,
            "name": name,
            **_password_meta(sid),
        }, message="认人成功")


class StudentLoginView(APIView):
    """`POST /api/v1/p/login/` 学号/账号 + 密码登录，签发学生令牌。"""

    permission_classes: list = []
    authentication_classes: list = []

    def post(self, request: Request) -> Response:
        s = StudentLoginSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        res = StudentAccountService.login(
            account=s.validated_data["account"],
            password=s.validated_data["password"],
            entry_code=s.validated_data.get("entry_code", ""),
            ip=_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )
        return ok(res, message="登录成功")


class StudentPasswordView(APIView):
    """`POST /api/v1/p/password/` 首次设密 / 已设密后改密。

    ★ 鉴权只认学生令牌，不接教师 JWT；令牌里的身份行 id 是唯一写目标。
    """

    permission_classes: list = []
    authentication_classes: list = []

    def post(self, request: Request) -> Response:
        ident = _identity(request)
        s = StudentPasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = StudentAccountService.activate_password(
            org_id=int(ident["org_id"]),
            student_identity_id=int(ident["student_identity_id"]),
            student_no=str(ident["student_no"]),
            new_password=s.validated_data["new_password"],
            old_password=s.validated_data.get("old_password") or None,
        )
        return ok({
            "username": user.username,
            "has_password": True,
        }, message="密码已设置，下次可直接用账号登录")


class TeacherStudentPasswordResetView(APIView):
    """`POST /api/v1/p/classes/{cid}/students/{sid}/reset-password/`

    教师个案重置：仅限**自己可管理的班级**里的学生身份行，个案才用。
    首次设密优先让学生自助完成，教师不必批量发密码。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, classroom_id: int, student_id: int) -> Response:
        from apps.org.models import ClassroomStudent

        org_id = _org_id(request)
        assert_classroom_manage(request.user, classroom_id)
        roster = ClassroomStudent.objects.for_org(org_id).filter(
            classroom_id=classroom_id, student_id=student_id,
        ).first()
        if roster is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="该学生不在此班级名册中")
        s = ResetPasswordSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        UserService.reset_password(
            org_id=org_id, user_id=student_id,
            new_password=s.validated_data["new_password"],
            operator_id=request.user.id, operator=request.user,
        )
        return ok(None, message="密码已重置，请通知学生尽快自行修改")


class StudentMineView(APIView):
    """`GET /api/v1/p/mine/` 我的练习（三态分组）。"""

    permission_classes: list = []
    authentication_classes: list = []

    def get(self, request: Request) -> Response:
        ident = _identity(request)
        qs = (
            PracticeSet.objects.filter(
                org_id=ident["org_id"],
                student_id=ident["student_identity_id"],
                status__in=("PUBLISHED", "COMPLETED", "EXPIRED"),
                assignment__isnull=False,
            )
            .select_related("assignment")
            .order_by("-created_at")
        )
        # ★ 双重保险：学号快照也对齐（防御令牌里的身份行 id 与名册漂移）
        qs = qs.filter(assignment__students__student_no=ident["student_no"])
        groups: dict[str, list] = {"pending": [], "completed": [], "expired": []}
        key_of = {"PUBLISHED": "pending", "COMPLETED": "completed",
                  "EXPIRED": "expired"}
        seen = set()
        for ps in qs:
            if ps.id in seen:
                continue
            seen.add(ps.id)
            a = ps.assignment
            groups[key_of[ps.status]].append({
                "id": ps.id,
                "serial_no": ps.serial_no,
                "status": ps.status,
                "title": a.title,
                "end_at": a.end_at.isoformat() if a.end_at else None,
                "entry_url": f"/s/{a.publish_token}/",
                "item_count": ps.items.count(),
            })
        return ok(groups)


class StudentResultView(APIView):
    """`GET /api/v1/p/mine/{ps_id}/result/` 我的结果。"""

    permission_classes: list = []
    authentication_classes: list = []

    def get(self, request: Request, ps_id: int) -> Response:
        ident = _identity(request)
        ps = (
            PracticeSet.objects.filter(
                org_id=ident["org_id"], pk=ps_id,
                student_id=ident["student_identity_id"],
            )
            .select_related("assignment")
            .first()
        )
        if ps is None:
            # ★ 越权与不存在统一 404，不泄露他人练习是否存在
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="练习不存在")
        if ps.status == "PUBLISHED":
            raise ZfError(ErrorCode.ASSIGNMENT_WINDOW_CLOSED,
                          detail="练习尚未完成，暂不能查看结果")

        from apps.grading.models import ScoreResult

        scores = ScoreResult.objects.filter(
            org_id=ident["org_id"], assignment_id=ps.assignment_id,
            student_id=ident["student_identity_id"],
        ).select_related("paper_item")
        per_item = []
        for sr in scores:
            review = sr.state == "NEEDS_REVIEW"
            per_item.append({
                "seq": sr.paper_item.seq,
                "score": None if review else str(sr.score),
                "max_score": str(sr.max_score),
                "is_correct": None if review else sr.is_correct,
                "needs_review": review,
                "error_reasons": sr.deduction_reasons or [],
            })
        per_item.sort(key=lambda x: x["seq"])
        delta = ps.effect_delta or {}
        return ok({
            "serial_no": ps.serial_no,
            "status": ps.status,
            "total_score": str(sum(
                float(x["score"]) for x in per_item if x["score"] is not None)),
            "items": per_item,
            "mastery_changes": delta.get("nodes", {}),
            "effect_measured_at": ps.effect_measured_at.isoformat()
            if ps.effect_measured_at else None,
        })


class StudentGraphCoursesView(APIView):
    """`GET /api/v1/p/graph/courses/` 学生个人图谱可读课程列表。"""

    permission_classes: list = []
    authentication_classes: list = []

    def get(self, request: Request) -> Response:
        from apps.knowledge import graph_service

        ident = _identity(request)
        items = graph_service.student_graph_courses(
            org_id=int(ident["org_id"]),
            student_id=int(ident["student_identity_id"]),
        )
        return ok({"items": items})


class StudentCourseGraphView(APIView):
    """`GET /api/v1/p/graph/courses/{course_id}/` 学生个人知识图谱（强制本人掌握度）。"""

    permission_classes: list = []
    authentication_classes: list = []

    def get(self, request: Request, course_id: int) -> Response:
        from apps.knowledge import graph_service

        ident = _identity(request)
        org_id = int(ident["org_id"])
        course = graph_service._student_visible_courses_qs(org_id).filter(pk=course_id).first()
        if course is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")

        data = graph_service.student_course_graph(
            org_id=org_id,
            course=course,
            student_id=int(ident["student_identity_id"]),
        )
        return ok(data)


class StudentNodeTraceWeakView(APIView):
    """`GET /api/v1/p/graph/nodes/{node_id}/trace-weak/` 学生前置溯源 + ACTIVE 知识卡。"""

    permission_classes: list = []
    authentication_classes: list = []

    def get(self, request: Request, node_id: int) -> Response:
        from apps.knowledge import graph_service
        from apps.knowledge.models import KnowledgeNode

        ident = _identity(request)
        org_id = int(ident["org_id"])
        node = (
            KnowledgeNode.objects.for_org(org_id)
            .filter(pk=node_id, deprecated_at__isnull=True, status="ACTIVE")
            .select_related("course")
            .first()
        )
        if node is None or node.course is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识点不存在")
        if not graph_service._student_visible_courses_qs(org_id).filter(pk=node.course_id).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识点不存在")

        depth_raw = request.query_params.get("max_depth")
        max_depth = int(depth_raw) if depth_raw and depth_raw.isdigit() else 3
        data = graph_service.student_node_trace_weak(
            org_id=org_id,
            node=node,
            student_id=int(ident["student_identity_id"]),
            max_depth=max_depth,
        )
        return ok(data)
