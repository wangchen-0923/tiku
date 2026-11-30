"""资产管理 · 路由（决策 D1）。

挂在 `/api/v1/admin/assets/`。

★ 为什么是 `admin/` 而不是 `/api/v1/assets/`：
  这批接口**只给平台管理员**（`IsSchoolAdmin`），路径上写清楚
  「这是管理入口」，与前端入口（「设置 › 资产管理」）对得上。
  放在 `assets/` 下会让人以为教师也能用，然后点进去 403。

★ 但**前端路由叫 `/admin-assets`，不是 `/admin/assets`**（2026-11-22 部署踩到）：
  站点 nginx 把 `location ^~ /admin/` 整段代理给了 Django 后台，
  `^~` 会压过 history fallback，所以那个地址进不了 SPA ——
  浏览器直接停在「Django 管理」的登录页上。
  退一步用 `/assets` 也不行：它与构建产物目录 `dist/assets` 同名，
  nginx 当目录处理，301 跳到 `/assets/`。接口路径不受影响（在 `/api/v1/` 下）。
"""

from __future__ import annotations

from django.urls import path

from apps.common.views_assets import (
    AssetClassroomListView,
    AssetCourseListView,
    AssetPaperListView,
    AssetQuestionListView,
    AssetSummaryView,
    AssetTeacherListView,
)

app_name = "admin-assets"

urlpatterns: list = [
    path("teachers/", AssetTeacherListView.as_view(), name="teachers"),
    # ★ `<int:pk>/` 的汇总必须放在四类细分列表**之后**吗？
    #   不需要：Django 按路径段数匹配，`teachers/{id}/` 与
    #   `teachers/{id}/questions/` 段数不同，不会互抢。
    path("teachers/<int:pk>/", AssetSummaryView.as_view(), name="summary"),
    path("teachers/<int:pk>/questions/", AssetQuestionListView.as_view(),
         name="teacher-questions"),
    path("teachers/<int:pk>/papers/", AssetPaperListView.as_view(),
         name="teacher-papers"),
    path("teachers/<int:pk>/courses/", AssetCourseListView.as_view(),
         name="teacher-courses"),
    path("teachers/<int:pk>/classrooms/", AssetClassroomListView.as_view(),
         name="teacher-classrooms"),
]
