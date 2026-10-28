"""真题库 · 路由。

★ 按「集合在前、明细在后、动作挂明细下」排，与其它 app 一致。

★ `specs/<int:course_id>/` 用课程 id 而不是规范自己的 id：一门课一条规范，
  老师心里的主键就是课程。用规范 id 会逼前端先查一次「这门课的规范 id 是多少」。
"""

from __future__ import annotations

from django.urls import path

from .views import (
    ExamCourseHeatView,
    ExamItemAIApplyView,
    ExamItemAIProofreadView,
    ExamItemDetailView,
    ExamNodeProfileView,
    ExamPaperDetailView,
    ExamPaperItemListCreateView,
    ExamPaperListCreateView,
    ExamPaperVerifyView,
    ExamSpecResetView,
    ExamSpecView,
)

urlpatterns = [
    # 卷子
    path("papers/", ExamPaperListCreateView.as_view(), name="exam-papers"),
    path("papers/<int:pk>/", ExamPaperDetailView.as_view(), name="exam-paper-detail"),
    path(
        "papers/<int:pk>/verify/",
        ExamPaperVerifyView.as_view(),
        name="exam-paper-verify",
    ),
    path(
        "papers/<int:pk>/items/",
        ExamPaperItemListCreateView.as_view(),
        name="exam-paper-items",
    ),
    # 题目
    path("items/<int:pk>/", ExamItemDetailView.as_view(), name="exam-item-detail"),
    # ★ AI 校对（P1-1/P1-2）：`proofread` 只出建议、`ai-apply` 才写库。
    #   拆两个端点而不是一个 `?apply=1`：两者的副作用完全不同，
    #   一个是幂等读取、一个会改数据并写审计，合成一个会让权限与审计都难做对。
    path(
        "items/<int:pk>/proofread/",
        ExamItemAIProofreadView.as_view(),
        name="exam-item-proofread",
    ),
    path(
        "items/<int:pk>/ai-apply/",
        ExamItemAIApplyView.as_view(),
        name="exam-item-ai-apply",
    ),
    # 考点画像
    path(
        "profile/nodes/",
        ExamCourseHeatView.as_view(),
        name="exam-node-heat",
    ),
    path(
        "profile/nodes/<int:node_id>/",
        ExamNodeProfileView.as_view(),
        name="exam-node-profile",
    ),
    # 命题规范
    path("specs/<int:course_id>/", ExamSpecView.as_view(), name="exam-spec"),
    path(
        "specs/<int:course_id>/reset/",
        ExamSpecResetView.as_view(),
        name="exam-spec-reset",
    ),
]
