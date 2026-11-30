"""个性化练习（结构约束生成、批量导出） · 路由。

★ 静态路径（`generate/`、`generate-batch/`、`mark-stale/`）必须排在
  `<int:pk>/` 之前。
"""

from __future__ import annotations

from django.urls import path

from apps.practice.views import (
    AssignmentPendingReviewView,
    AssignmentPracticeStatsView,
    ClassEntryCodeView,
    ExportPracticePackView,
    GenerateBatchView,
    GenerateForStudentView,
    MarkStaleView,
    PracticeApproveView,
    PracticePublishView,
    PracticeSetDetailView,
    PracticeSetListView,
    StudentPracticeView,
)

app_name = "practice"

urlpatterns: list = [
    # ── 静态路径（必须在前）──
    path("generate/", GenerateForStudentView.as_view(), name="generate"),
    path("generate-batch/", GenerateBatchView.as_view(), name="generate-batch"),
    path("mark-stale/", MarkStaleView.as_view(), name="mark-stale"),
    path("export/", ExportPracticePackView.as_view(), name="export"),
    # ── 练习集 ──
    path("sets/", PracticeSetListView.as_view(), name="sets"),
    path("sets/<int:pk>/", PracticeSetDetailView.as_view(), name="set-detail"),
    path("sets/<int:pk>/approve/", PracticeApproveView.as_view(),
         name="set-approve"),
    path("sets/<int:pk>/publish/", PracticePublishView.as_view(),
         name="set-publish"),
    path("sets/<int:pk>/student/", StudentPracticeView.as_view(),
         name="set-student"),
    # ── 班级练习码（教师端签发）──
    path("classes/<int:classroom_id>/entry-code/",
         ClassEntryCodeView.as_view(), name="class-entry-code"),
    # ── 按作业的汇总 ──
    path("assignments/<int:pk>/stats/", AssignmentPracticeStatsView.as_view(),
         name="assignment-stats"),
    path("assignments/<int:pk>/pending/",
         AssignmentPendingReviewView.as_view(), name="assignment-pending"),
]
