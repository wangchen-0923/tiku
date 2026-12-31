"""真题库 · 路由。

★ 按「集合在前、明细在后、动作挂明细下」排，与其它 app 一致。

★ `specs/<int:course_id>/` 用课程 id 而不是规范自己的 id：一门课一条规范，
  老师心里的主键就是课程。用规范 id 会逼前端先查一次「这门课的规范 id 是多少」。
"""

from __future__ import annotations

from django.urls import path

from .views import (
    ExamCourseHeatView,
    ExamExemplarListView,
    ExamFolderDetailView,
    ExamFolderListCreateView,
    ExamItemAIApplyView,
    ExamItemAIProofreadView,
    ExamItemDetailView,
    ExamLearningContextView,
    ExamNodeProfileView,
    ExamPaperAIProofreadView,
    ExamPaperDetailView,
    ExamPaperItemListCreateView,
    ExamPaperListCreateView,
    ExamPaperSuggestionListView,
    ExamPaperVerifyView,
    ExamSpecDeriveView,
    ExamSpecResetView,
    ExamSpecView,
    ExamSuggestionAdoptView,
    ExamSuggestionIgnoreView,
)

urlpatterns = [
    # 文件夹与卷子
    path("folders/", ExamFolderListCreateView.as_view(), name="exam-folders"),
    path("folders/<int:pk>/", ExamFolderDetailView.as_view(), name="exam-folder-detail"),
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
    # ★ 整卷校对（P1-3）：投递 → 建议列表 → 逐条采纳 / 忽略。
    #   ★ 两条 proofread 路径互不遮蔽：Django 的 path 是**整段匹配**，
    #     `papers/<int:pk>/proofread/` 不会吃掉后面多一层的 `suggestions/`。
    #     所以这里不需要靠「谁写在前面」来保证正确性。
    path(
        "papers/<int:pk>/proofread/",
        ExamPaperAIProofreadView.as_view(),
        name="exam-paper-proofread",
    ),
    path(
        "papers/<int:pk>/proofread/suggestions/",
        ExamPaperSuggestionListView.as_view(),
        name="exam-paper-suggestions",
    ),
    # ★ 建议不挂在卷子下面：前端拿到一条建议时手里只有它的 id
    #   （列表里点「采纳」），再拼 paper_id 是多余的往返。
    path(
        "suggestions/<int:pk>/adopt/",
        ExamSuggestionAdoptView.as_view(),
        name="exam-suggestion-adopt",
    ),
    path(
        "suggestions/<int:pk>/ignore/",
        ExamSuggestionIgnoreView.as_view(),
        name="exam-suggestion-ignore",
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
    path(
        "specs/<int:course_id>/derive/",
        ExamSpecDeriveView.as_view(),
        name="exam-spec-derive",
    ),
    # AI 学习标杆与上下文
    path("exemplars/", ExamExemplarListView.as_view(), name="exam-exemplars"),
    path(
        "learning-context/",
        ExamLearningContextView.as_view(),
        name="exam-learning-context",
    ),
]
