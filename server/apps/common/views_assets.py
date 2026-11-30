"""资产管理 · 平台管理员查看某位教师名下的资产（决策 D1）。

★★ 为什么需要一个**独立页面**，而不是给题库/试卷页加个「看全校」开关：

   用户 2026-11-22 的原话是「admin 可以看全校，但不是混在一起的，
   专门设计一个资产管理页面，选择教师账号，查看该教师账号下的资产」。

   混合视图的问题不在于「能看到」，而在于**列表里分不清谁是谁的**：
   一页 20 条里 3 条自己的、17 条别人的，而列上没有归属人字段，
   管理员一旦误操作就改在别人的资产上。分开之后：
   「日常视图 = 我的」，「资产页 = 某个人的、只读」。

★★ 三条硬约束（每条对应一个真实的越权路径）：

   1. **只读**。资产页所有接口都是 GET。要看内容就走对应模块的详情页 ——
      那条路上有 `assert_content_writable`，会自动 403。
      在这里另开写接口等于又造一条不经过归属判据的写路径。

   2. **只允许查看教师**。`?teacher_id` 指向的账号必须是本校 `TEACHER`。
      允许指向管理员会让人用「资产页」绕开「日常只看自己」：
      平台管理员 A 通过资产页看平台管理员 B 的资产，而 B 的资产
      本来该对 A 不可见（同角色之间没有隶属关系）。

   3. **计数与列表同源**。`teachers/` 里的 `question_count`
      必须等于 `teachers/{id}/questions/` 的 `total` ——
      两处各写一遍 SQL 一定会漂移，而漂移时页面只是"数字对不上"。
      所以计数走 `_count_for`，列表走同一组 filter。
"""

from __future__ import annotations

from django.db.models import Count, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.pagination import StandardPagination
from apps.common.permissions import IsSchoolAdmin
from apps.common.responses import ok


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


def _assert_teacher(org_id: int, teacher_id: int):
    """目标必须是**本校教师**。

    ★ 两种情况都返 404（不返 403）：跨机构的账号连「存在」都不该暴露。
    """
    from apps.accounts.models import Role, User

    u = User._base_manager.filter(
        pk=teacher_id, org_id=org_id, deleted_at__isnull=True).first()
    if u is None or u.role != Role.TEACHER:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="该教师账号不存在")
    return u


def _count_for(model, org_id: int, *, extra: Q | None = None,
               base=None) -> Subquery:
    """「某位教师名下有多少条」的子查询。

    ★ 用 Subquery 而不是 `annotate(Count("question"))`：
      `Count` 走 related_name 会 join 整张表再分组，
      5 类资产 × N 位教师 = 5 个巨型 join；而这里每位教师只取一个数。
      更重要的是：related_name 写错会 **AttributeError 或静默 0**，
      Subquery 用 `created_by_id=OuterRef("pk")` 不会拼错。

    ★★ `base` 参数（2026-11-23，V-182）：题目要传 `for_org()` 的结果。
      `Question.for_org()` 是双轨可见性的唯一收口点（本校题 ∪ 公共库已审题），
      而这里原来写的是 `_base_manager.filter(org_id=...)` —— 只认「本校」。
      两者对「某位教师提交到公共库并过审的题」给出不同答案，
      于是资产页出现「列表 8 / 明细 9」（明细走 `for_org`）。
      凡是该模型有自己的 `for_org` 覆写，这里就必须把同一个 QuerySet 传进来，
      不能退回到 `_base_manager`。
    """
    if base is not None:
        qs = base.filter(created_by_id=OuterRef("pk"))
        if extra is not None:
            qs = qs.filter(extra)
    else:
        qs = model._base_manager.filter(
            org_id=org_id, created_by_id=OuterRef("pk"), deleted_at__isnull=True)
        if extra is not None:
            qs = qs.filter(extra)
    # ★ 必须包 `Coalesce(..., 0)`：Subquery 在「一条都没有」时返回 **NULL**，
    #   而前端拿到 null 会显示成「—」或者整列排序错乱。
    #   实测：教师列表里没有题的教师，`question_count` 全是 null。
    return Coalesce(
        Subquery(
            qs.order_by().values("created_by_id")
            .annotate(n=Count("id")).values("n")[:1],
            output_field=IntegerField(),
        ),
        0,
    )


def _question_count_subquery(org_id: int) -> Subquery:
    """题目的计数 —— **必须**与明细列表用同一个 `for_org()`。"""
    from apps.questionbank.models import Question

    return _count_for(
        Question, org_id,
        base=Question.objects.for_org(org_id),
    )


def _course_count_subquery(org_id: int) -> Subquery:
    from apps.knowledge.models import Course

    return Coalesce(
        Subquery(
            Course._base_manager.filter(
                org_id=org_id, created_by_id=OuterRef("pk"),
                deleted_at__isnull=True,
            ).order_by().values("created_by_id").annotate(
                n=Count("id")).values("n")[:1],
            output_field=IntegerField(),
        ),
        0,
    )


def _classroom_count_subquery(org_id: int) -> Subquery:
    """班级归属字段是 `owner`，不是 `created_by` —— 别照抄。"""
    from apps.org.models import Classroom

    return Coalesce(
        Subquery(
            Classroom._base_manager.filter(
                org_id=org_id, owner_id=OuterRef("pk"), deleted_at__isnull=True
            ).order_by().values("owner_id").annotate(
                n=Count("id")).values("n")[:1],
            output_field=IntegerField(),
        ),
        0,
    )


class AssetTeacherListView(APIView):
    """`GET /api/v1/admin/assets/teachers/` 教师列表（含资产计数）。

    ★ 只列 `TEACHER` 角色的账号：
      「资产页」的用途是「学校要接管 / 纠错某位教师的产出」，
      管理员之间的资产互查没有业务场景，有反而是越权。
    """

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request) -> Response:
        from apps.accounts.models import Role, User
        from apps.assignment.models import Assignment
        from apps.paper.models import Paper
        from apps.questionbank.models import Question

        org_id = _org_id(request)
        q = request.query_params

        qs = User._base_manager.filter(
            org_id=org_id, role=Role.TEACHER, deleted_at__isnull=True)
        if q.get("search"):
            kw = q["search"]
            qs = qs.filter(
                Q(username__icontains=kw) | Q(real_name__icontains=kw))

        qs = qs.annotate(
            question_count=_question_count_subquery(org_id),
            paper_count=_count_for(Paper, org_id),
            assignment_count=_count_for(Assignment, org_id),
            course_count=_course_count_subquery(org_id),
            classroom_count=_classroom_count_subquery(org_id),
        ).order_by("id")

        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        items = [
            {
                "id": u.id,
                "username": u.username,
                "real_name": getattr(u, "real_name", "") or "",
                "phone": getattr(u, "phone", "") or "",
                "is_active": u.is_active,
                "question_count": u.question_count,
                "paper_count": u.paper_count,
                "assignment_count": u.assignment_count,
                "course_count": u.course_count,
                "classroom_count": u.classroom_count,
            }
            for u in page
        ]
        return paginator.get_paginated_response(items)


class AssetQuestionListView(APIView):
    """`GET /api/v1/admin/assets/teachers/{id}/questions/` 该教师的题目（只读）。"""

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request, pk: int) -> Response:
        from apps.questionbank.models import Question

        org_id = _org_id(request)
        teacher = _assert_teacher(org_id, pk)
        qs = Question.objects.for_org(org_id).filter(created_by=teacher)
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"])

        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs.order_by("-id"), request, view=self)
        return paginator.get_paginated_response([
            {
                "id": q.id,
                "type": q.type,
                # ★ 用 `stem_text` 直接属性访问。`getattr(q, "stem", "")`
                #   在 Question 上恒为空串（它没有 `stem` 字段），
                #   而整列「（无题干）」却接口 200 —— 这个坑踩过一次了。
                "stem": (q.stem_text or "")[:120],
                "status": q.status,
                "difficulty_band": q.difficulty_band,
                "bank_id": q.bank_id,
                "created_at": q.created_at,
            }
            for q in page
        ])


class AssetPaperListView(APIView):
    """`GET /api/v1/admin/assets/teachers/{id}/papers/` 该教师的试卷（只读）。"""

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request, pk: int) -> Response:
        from apps.paper.models import Paper

        org_id = _org_id(request)
        teacher = _assert_teacher(org_id, pk)
        qs = Paper.objects.for_org(org_id).filter(created_by=teacher)

        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs.order_by("-id"), request, view=self)
        return paginator.get_paginated_response([
            {
                "id": p.id,
                "title": p.title,
                "status": p.status,
                "total_score": str(p.total_score) if p.total_score else None,
                "created_at": p.created_at,
            }
            for p in page
        ])


class AssetCourseListView(APIView):
    """`GET /api/v1/admin/assets/teachers/{id}/courses/` 该教师的课程知识库（只读）。

    ★ 返回**树形摘要**（课程 + 章/任务/知识点数），不返回完整树：
      资产页的用途是「知道他有什么」，要看内容去知识库页，
      而那条路有 `assert_course_readable`。
    """

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request, pk: int) -> Response:
        from django.db.models import Count as _Count

        from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task

        org_id = _org_id(request)
        teacher = _assert_teacher(org_id, pk)

        courses = list(
            Course.objects.for_org(org_id).filter(created_by=teacher)
            .order_by("sort_order", "id")
        )
        ids = [c.id for c in courses]
        counts: dict[int, dict[str, int]] = {
            cid: {"chapters": 0, "tasks": 0, "nodes": 0} for cid in ids}
        if ids:
            for model, key in ((Chapter, "chapters"), (Task, "tasks"),
                               (KnowledgeNode, "nodes")):
                for r in (model.objects.for_org(org_id)
                          .filter(course_id__in=ids)
                          .values("course_id").annotate(n=_Count("id"))):
                    counts[int(r["course_id"])][key] = r["n"]

        return ok({
            "owner_id": teacher.id,
            "count": len(courses),
            "items": [
                {
                    "id": c.id,
                    "name": c.name,
                    "code": c.code,
                    "kind": c.kind,
                    "review_status": c.review_status,
                    "source_name": c.source_name,
                    **counts.get(c.id, {}),
                }
                for c in courses
            ],
        })


class AssetClassroomListView(APIView):
    """`GET /api/v1/admin/assets/teachers/{id}/classrooms/` 该教师的班级（只读）。"""

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request, pk: int) -> Response:
        from apps.org.models import Classroom

        org_id = _org_id(request)
        teacher = _assert_teacher(org_id, pk)
        qs = Classroom.objects.for_org(org_id).filter(
            Q(owner_id=teacher.id) | Q(head_teacher_id=teacher.id))

        rows = qs.order_by("id")
        return ok({
            "owner_id": teacher.id,
            "count": rows.count(),
            "items": [
                {
                    "id": c.id,
                    "name": c.name,
                    "grade": getattr(c, "grade", "") or "",
                    "student_count": getattr(c, "student_count", None),
                    "is_owner": c.owner_id == teacher.id,
                }
                for c in rows
            ],
        })


class AssetSummaryView(APIView):
    """`GET /api/v1/admin/assets/teachers/{id}/` 单教师资产汇总（一次拿全）。

    ★ 前端进资产页先打这一枪，拿到「五类各多少」，再按需拉具体列表 ——
      比进页面就并发 5 个列表（每个都是一页 20 条）省得多。
    """

    permission_classes = [IsAuthenticated, IsSchoolAdmin]

    def get(self, request: Request, pk: int) -> Response:
        from apps.assignment.models import Assignment
        from apps.knowledge.models import Course
        from apps.org.models import Classroom
        from apps.paper.models import Paper
        from apps.questionbank.models import Question

        org_id = _org_id(request)
        teacher = _assert_teacher(org_id, pk)

        def n(model, **extra) -> int:
            return model._base_manager.filter(
                org_id=org_id, created_by_id=teacher.id,
                deleted_at__isnull=True, **extra).count()

        return ok({
            "teacher": {
                "id": teacher.id,
                "username": teacher.username,
                "real_name": getattr(teacher, "real_name", "") or "",
            },
            "counts": {
                # ★ 题目走 `for_org()`，与 `AssetQuestionListView` 的明细、
                #   与教师列表里的 `question_count` 三处**同一个取数入口**。
                #   `_base_manager.filter(org_id=)` 会把「他提交到公共库
                #   并过审的题」漏掉 —— 资产页就出现「汇总 8 / 明细 9」。
                "questions": Question.objects.for_org(org_id).filter(
                    created_by_id=teacher.id).count(),
                "papers": n(Paper),
                "assignments": n(Assignment),
                "courses": n(Course),
                # ★ 班级的归属字段是 `owner`，不能走 `created_by`
                "classrooms": Classroom._base_manager.filter(
                    org_id=org_id, deleted_at__isnull=True
                ).filter(Q(owner_id=teacher.id) | Q(head_teacher_id=teacher.id)).count(),
            },
            "readonly": True,
        })

