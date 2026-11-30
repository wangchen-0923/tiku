"""知识库归属判据（批次 B · D1/D6 落地）。

★★ 为什么单独成文件，不塞进 `apps/common/scoping.py`：

   课程/章/任务/知识点是**树**，取数与鉴权天然按「整门课」走，
   而公共库那一层（`kind=PUBLIC`）是**只读的共享源**，不在
   `scope_assets`（只看自己）的语义里。硬塞进通用模块会让
   「为什么这门课别人能看」这个问题在通用模块里找不到答案。

═══════════════════════════════════════════════════════════════════
 三条口径（2026-11-22 用户定稿）
═══════════════════════════════════════════════════════════════════

  1. **教师账号一开始就是干净的** —— 课程树只包含 `created_by=自己`。
     没有例外，没有「学校账户建的就共享」这一层（D6）。

  2. **公共课程库是只读的源** —— `kind=PUBLIC AND review_status=APPROVED`。
     教师能浏览、能挂载（复制副本），**不能在源上改一个字**（D4）。

  3. **管理员日常也只看自己的** —— 要看某位教师的课程树，
     走「资产管理」页显式指定 `owner_id`（D1）。

★ 这三条与题库那边（`QuestionBank.kind` + 公共题下载）是**同构**的，
  差异只在「挂载是复制整棵树」而不是「下载单道题」。
"""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.scoping import Scope, scope_assets, scope_of


def scope_courses(qs: QuerySet, user, *, owner_id=None) -> QuerySet:
    """课程列表：默认只看自己；管理员传 `owner_id` 看某位教师（只读）。"""
    return scope_assets(qs, user, owner_id=owner_id)


def public_courses_qs(org_id: int | None) -> QuerySet:
    """公共课程库：**已审核通过**的公共课程。

    ★ 三个条件缺一不可：
      · `kind=PUBLIC`      —— 个人课程哪怕自己标了 public 也不算；
      · `review_status=APPROVED` —— 待审/驳回的不能提前露出来；
      · `deleted_at IS NULL` —— 由 `objects` 管理器兜住。

    ★ `org_id` 允许为空（平台模板课程，`org` 为 NULL）。
      用 `Q(org_id=org_id) | Q(org__isnull=True)` 而不是直接 filter：
      平台级教材课程是 `org=NULL`，只按 org 过滤会把它们全漏掉。
    """
    from apps.knowledge.models import (Course, KnowledgeReviewStatus,
                                       KnowledgeScope)

    qs = Course.objects.filter(
        kind=KnowledgeScope.PUBLIC,
        review_status=KnowledgeReviewStatus.APPROVED,
        status="ACTIVE",
    )
    if org_id:
        qs = qs.filter(Q(org_id=org_id) | Q(org__isnull=True))
    else:
        qs = qs.filter(org__isnull=True)
    return qs.order_by("sort_order", "id")


def can_read_course(user, course) -> bool:
    """能不能**看**这门课（含它的章/任务/知识点）。

    - 自己建的（或资产页显式指定、由视图层另行断言）→ 可以；
    - 公共库已审核的课 → 可以（只读，供浏览与挂载）；
    - 系统管理员 → 公共库可以（审核需要看内容），教师的个人课不行；
    - 其他 → 不行。
    """
    from apps.knowledge.models import KnowledgeReviewStatus, KnowledgeScope

    if course is None:
        return False

    scope = scope_of(user)
    if scope == Scope.PLATFORM.value:
        return (course.kind == KnowledgeScope.PUBLIC
                and course.review_status == KnowledgeReviewStatus.APPROVED)

    if course.kind == KnowledgeScope.PUBLIC and \
            course.review_status == KnowledgeReviewStatus.APPROVED:
        return True

    return course.created_by_id == user.pk


def can_write_course(user, course) -> bool:
    """能不能**改**这门课（含增删章/任务/知识点、改条目）。

    ★ 只有创建者能改，**没有第二个例外**：
      · 公共库的课只有它的创建者（平台管理员）能改 —— 教师挂载出副本后改自己的副本；
      · 系统管理员不能改（平台不碰教学内容）；
      · 其他管理员不能改别人的（D1：只读）。
    """
    from apps.common.scoping import Scope, scope_of

    if course is None:
        return False
    if scope_of(user) == Scope.PLATFORM.value:
        return False
    return course.created_by_id == user.pk


def assert_course_readable(user, course, what: str = "该课程") -> None:
    if can_read_course(user, course):
        return
    raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"{what}不存在")


def assert_course_writable(user, course, what: str = "该课程") -> None:
    """不能改就 403，并说清是哪一种不能改。

    ★ 三种拒绝文案必须分开，否则教师会以为是系统故障：
      · 公共库课程 →「公共课程只能挂载到自己的课程，不能直接修改」；
      · 别人的课程 →「这不是你创建的课程」；
      · 系统管理员 →「系统管理员不能修改教学内容」。
    """
    if can_write_course(user, course):
        return

    from apps.knowledge.models import KnowledgeReviewStatus, KnowledgeScope

    if course is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"{what}不存在")

    scope = scope_of(user)
    if scope == Scope.PLATFORM.value:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                      detail=f"系统管理员不能修改{what}",
                      extra={"scope": scope})
    if (course.kind == KnowledgeScope.PUBLIC
            and course.review_status == KnowledgeReviewStatus.APPROVED):
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN,
            detail=f"{what}在公共课程库中，只能挂载到自己的课程，不能直接修改",
            extra={"public": True, "course_id": course.pk},
        )
    raise ZfError(
        ErrorCode.AUTH_FORBIDDEN,
        detail=f"你不是{what}的创建者，只能修改自己创建的",
        extra={"course_id": course.pk},
    )


def assert_course_owner(user, course, what: str = "该课程") -> None:
    """挂载/提交共享这类**只能对自己的课做**的操作。

    ★ 与 `assert_course_writable` 的差别：后者允许「自己的公共课」（管理员
      维护教材课），这里不允许 —— 把一门公共课再「挂载」一次没有意义，
      只会复制出一个指向自己的副本。
    """
    if course is not None and course.kind == "PUBLIC":
        raise ZfError(
            ErrorCode.COMMON_INVALID_STATE_TRANSITION,
            detail=f"{what}已在公共课程库中，不需要再次挂载或提交",
            extra={"course_id": course.pk},
        )
    assert_course_writable(user, course, what=what)


def assert_public_readonly(user, course, what: str = "公共课程") -> None:
    """公共库课程对**除创建者以外**的所有人只读（含系统管理员）。"""
    if course is not None and can_write_course(user, course):
        return
    raise ZfError(
        ErrorCode.AUTH_FORBIDDEN,
        detail=f"{what}为共享资源，只能挂载到自己的课程后修改",
        extra={"course_id": getattr(course, "pk", None)},
    )


def scope_entries(qs: QuerySet, user, *, owner_id=None) -> QuerySet:
    """知识库条目：与人绑定，不与课程绑定，直接走通用的资产收窄。"""
    return scope_assets(qs, user, owner_id=owner_id)
