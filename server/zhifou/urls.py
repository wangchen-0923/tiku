"""URL 总路由。

约定：每个业务 app 自带 `urls.py`，统一挂在 `/api/v1/` 下。
见 05-API契约规范。
"""

from __future__ import annotations

from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path

from apps.common.views import homepage


def health(request):
    """健康检查。★ 不做认证，供容器探针与负载均衡使用。

    分层（见 `apps/common/health.py` 的三层语义）：
      · 默认      —— 探 DB + Redis，**不探 worker**（worker 未起不算故障，
                     否则部署初期容器会被反复杀掉）
      · `?deep=1` —— 追探 Celery worker 在线数，供人工排障

    返回码：db 挂 → 503；仅 redis 挂 → 200 + `status: degraded`。
    """
    from apps.common.health import health_payload

    deep = str(request.GET.get("deep", "")).lower() in ("1", "true", "yes")
    payload, code = health_payload(deep=deep)
    return JsonResponse(payload, status=code)


api_v1 = [
    path("accounts/", include("apps.accounts.urls")),
    # ★ 首页工作台（计划 U25）：6 张待办卡片的聚合端点。
    #   放在 `/api/v1/workbench/` 而不是 `/api/v1/common/`：
    #   它是**教师端的界面数据**，不是一个「通用工具」命名空间。
    path("workbench/", include("apps.common.urls")),
    # ★ 资产管理（批次 B · D1）：平台管理员显式选一位教师查看其资产，**只读**。
    #   独立命名空间是刻意的 —— 它不是一个「资源列表」，而是「某人的资产」，
    #   混进 `/questions/`、`/papers/` 会让「日常只看自己」这条口径失去边界。
    path("admin/assets/", include("apps.common.asset_urls")),
    # ★ 异步任务中心（U28b）：`/api/v1/tasks/{id}/` 是**前端轮询的唯一入口**。
    #   独立命名空间而不是塞进各业务 app：批改与 AI 生题共用一个「进度」
    #   概念，前端不该为两种任务写两套轮询逻辑。
    path("tasks/", include("apps.common.task_urls")),
    # ★ 05 文档 1.3 节的认证路径是 `/api/v1/auth/...`（不是
    #   `/api/v1/accounts/auth/...`）。两组路径指向同一批视图，
    #   拆两个 urlconf 是为了让反查名字不冲突（见 `auth_urls.py`）。
    path("auth/", include("apps.accounts.auth_urls")),
    path("org/", include("apps.org.urls")),
    path("knowledge/", include("apps.knowledge.urls")),
    path("media/", include("apps.media.urls")),
    path("questions/", include("apps.questionbank.urls")),
    path("figures/", include("apps.figure.urls")),
    # ★ 真题库（P3）：往年考卷原本与考点画像。**不是题库**——
    #   真题不进组卷池，只用来算「这个点考了几次 / 考到哪层 / 爱配图」。
    path("exams/", include("apps.exam.urls")),
    path("ingest/", include("apps.ingest.urls")),
    path("ai/", include("apps.ai.urls")),
    # ★ 计费（积分）：`/api/v1/billing/account/` = 我的余额与流水
    path("billing/", include("apps.billing.urls")),
    path("papers/", include("apps.paper.urls")),
    path("sheet/", include("apps.sheet.urls")),
    path("assignments/", include("apps.assignment.urls")),
    path("responses/", include("apps.response.urls")),
    path("omr/", include("apps.omr.urls")),
    path("grading/", include("apps.grading.urls")),
    path("analytics/", include("apps.analytics.urls")),
    # ★ 审计与合规（U29）：`/api/v1/audit/logs/` 三级可见范围不同。
    #   `PiiMapping` **没有**路由，原因见 `apps/audit/urls.py` 顶部。
    path("audit/", include("apps.audit.urls")),
    path("practice/", include("apps.practice.urls")),
    # ★ 学生空间「我的练习」：**不用 JWT**，班级练习码认人 + 签名学生令牌。
    #   与 `/s/` 扫码入口（单任务 session_token）物理分开：
    #   `/p/` 跨任务发现与回看，`/s/` 单卷取题与提交。
    path("p/", include("apps.practice.student_urls")),
    # ★ 学生端扫码入口：**不用 JWT**，用 URL 里的不可枚举 publish_token。
    #   路径极短（`/s/{token}/`）是为了扫码后少一次跳转——
    #   学生用的是手机，多一跳就多一次失败机会。
    path("s/", include("apps.assignment.student_urls")),
]

urlpatterns = [
    # ★ 首页 = 系统状态台（不是营销首页）。
    #   一期前端（`web/`）还没做，这个页面先把「后端在跑、连的哪个库、
    #   存量数据在不在、队列通不通」四件事摊在一页上。
    #   ★ 它不做认证也不暴露业务数据——只有计数与环境信息。
    path("", homepage, name="homepage"),
    path("health/", health, name="health"),
    path("admin/", admin.site.urls),
    path("api/v1/", include((api_v1, "v1"))),
]
