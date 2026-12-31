"""批改（客观题、填空、主观题录分） · 路由。

★ 静态路径（`scores/`）排在动态路径之前。
"""

from __future__ import annotations

from django.urls import path

from apps.grading.views import (
    AiAutoGradeView,
    AutoGradeAssignmentView,
    ConfirmClassView,
    ConfirmErrorTagView,
    ConfirmScoreView,
    CorrectAnswerView,
    ErrorTagCandidateView,
    GradingBoardView,
    GradingProgressView,
    GradingRosterView,
    GradingStudentItemsView,
    JudgeErrorTagView,
    JudgeErrorTagsBatchView,
    JudgeFillBlankEquivBatchView,
    JudgeFillBlankEquivView,
    TranscribeScoreCropView,
    ScanFillBlankView,
    ScanFillBlankBatchView,
    ScanFillBlankJobCancelView,
    ScanFillBlankJobView,
    SuggestForStudentView,
    SuggestSubjectiveScoreBatchView,
    SuggestSubjectiveScoreView,
    BatchManualScoreView,
    ManualScoreView,
    ReviewCropView,
    ReviewClustersView,
    ReviewItemsView,
    ReviewQueueView,
    ReviewScoreView,
    ReviewStudentsView,
    ReviewSummaryView,
    ScoreDetailView,
    ScoreListView,
    VoidScoreView,
)

app_name = "grading"

urlpatterns: list = [
    # ── 跨班待批总控台（静态在前）──
    path("board/", GradingBoardView.as_view(), name="board"),
    # ── 评分列表 / 详情（静态在前）──
    path("scores/", ScoreListView.as_view(), name="scores"),
    path("scores/<int:pk>/", ScoreDetailView.as_view(), name="score-detail"),
    path("scores/<int:pk>/confirm/", ConfirmScoreView.as_view(),
         name="score-confirm"),
    path("scores/<int:pk>/void/", VoidScoreView.as_view(), name="score-void"),
    # ── ★ 错因标签（U32）：AI 判定 / 教师确认 ──
    #   `ai-error-tag/` 产出**线索**（不计入统计）；
    #   `error-tags/` 是老师确认（唯一进统计的入口）。
    #   ★ 两个名字只差一个 `ai-`，是刻意的：它们在语义上是一件事的
    #     两个阶段，路径相邻更容易让调用方看清「先判、后确认」。
    path("scores/<int:pk>/ai-error-tag/",
         JudgeErrorTagView.as_view(), name="score-ai-error-tag"),
    path("scores/<int:pk>/error-tags/",
         ConfirmErrorTagView.as_view(), name="score-error-tags"),
    # ── ★ 填空等价判定（P0-1）：单条 / 批量 ──
    path("scores/<int:pk>/ai-fill-equiv/",
         JudgeFillBlankEquivView.as_view(), name="score-ai-fill-equiv"),
    path("assignments/<int:pk>/ai-fill-equvs/",
         JudgeFillBlankEquivBatchView.as_view(), name="ai-fill-equvs"),
    # ── ★ P0.5：精确题块图 → AI 转录线索（不改分） ──
    path("scores/<int:pk>/ai-transcribe/",
         TranscribeScoreCropView.as_view(), name="score-ai-transcribe"),
    # ── ★ 扫描填空 AI 自动批改：转录 → 判等 → 落分（单份 / 整题） ──
    path("assignments/<int:pk>/ai-scan-fill-blank/",
         ScanFillBlankView.as_view(), name="ai-scan-fill-blank"),
    path("assignments/<int:pk>/ai-scan-fill-blanks/",
         ScanFillBlankBatchView.as_view(), name="ai-scan-fill-blanks"),
    # ── ★ 整卷「一键后台批改填空题」（异步，关页面也在跑）──
    #: `job/` 与 `job/cancel/` 是两条不同路径（Django 的 path 精确匹配，
    #: 不会互相吃掉）。放在一起只为读起来成组。
    path("assignments/<int:pk>/ai-scan-fill-blanks/job/",
         ScanFillBlankJobView.as_view(), name="ai-scan-fill-blanks-job"),
    path("assignments/<int:pk>/ai-scan-fill-blanks/job/cancel/",
         ScanFillBlankJobCancelView.as_view(),
         name="ai-scan-fill-blanks-job-cancel"),
    # ── ★ 主观题 AI 自动批改：双评一致 → 落分；异常 → 转人工（单份） ──
    path("assignments/<int:pk>/ai-auto-grade/",
         AiAutoGradeView.as_view(), name="ai-auto-grade"),
    # ── ★ P1：主观题逐评分点建议分（只写建议，不改分） ──
    path("scores/<int:pk>/ai-suggest/",
         SuggestSubjectiveScoreView.as_view(), name="score-ai-suggest"),
    #: ★ 按坐标取建议：评分记录不存在时先建 PENDING 空行。
    #:   阅卷页在「一份都没批过」时只有这条能用（见 serializers 注释）。
    path("assignments/<int:pk>/ai-suggest/",
         SuggestForStudentView.as_view(), name="ai-suggest-for-student"),
    path("assignments/<int:pk>/ai-suggests/",
         SuggestSubjectiveScoreBatchView.as_view(), name="ai-suggests"),
    # ── ★ P1：同题答案聚类（只读组织视图，不套分） ──
    path("assignments/<int:pk>/review/clusters/",
         ReviewClustersView.as_view(), name="review-clusters"),
    # ── 按任务的批改动作 ──
    path("assignments/<int:pk>/auto-grade/",
         AutoGradeAssignmentView.as_view(), name="auto-grade"),
    path("assignments/<int:pk>/progress/",
         GradingProgressView.as_view(), name="progress"),
    # ★ 批改工作台的学生名单（交卷情况 + 批改进度），2026-10-17 新增
    path("assignments/<int:pk>/roster/",
         GradingRosterView.as_view(), name="roster"),
    # ★ 单生全量逐题（查看详情 / 主观题录分）
    path("assignments/<int:pk>/students/<int:sid>/items/",
         GradingStudentItemsView.as_view(), name="student-items"),
    path("assignments/<int:pk>/review-queue/",
         ReviewQueueView.as_view(), name="review-queue"),
    path("assignments/<int:pk>/manual-score/",
         ManualScoreView.as_view(), name="manual-score"),
    # ★ 整列粘贴批量录分（A39）：整列分数一次提交，逐行复用单题逻辑
    path("assignments/<int:pk>/batch-manual-score/",
         BatchManualScoreView.as_view(), name="batch-manual-score"),
    path("assignments/<int:pk>/confirm-class/",
         ConfirmClassView.as_view(), name="confirm-class"),
    # ── ★ 主观题阅卷（21 文档任务一）──
    #   注意 `review/items/` 与 `review-queue/` 是**两个不同的东西**：
    #      review/items/     主观题逐题进度（按题批）
    #      review-queue/     机器不确定的评分（逐条确认）
    path("assignments/<int:pk>/review/items/",
         ReviewItemsView.as_view(), name="review-items"),
    path("assignments/<int:pk>/review/items/<int:paper_item_id>/students/",
         ReviewStudentsView.as_view(), name="review-students"),
    path("assignments/<int:pk>/review/items/<int:paper_item_id>/crop/",
         ReviewCropView.as_view(), name="review-crop"),
    # ★ 阅卷时就地更正标准答案（写卷面快照，不动历史成绩）
    path("assignments/<int:pk>/review/items/<int:paper_item_id>/answer/",
         CorrectAnswerView.as_view(), name="review-correct-answer"),
    path("assignments/<int:pk>/review/score/",
         ReviewScoreView.as_view(), name="review-score"),
    path("assignments/<int:pk>/review/summary/",
         ReviewSummaryView.as_view(), name="review-summary"),
    # ── ★ 错因标签（U32）──
    #   ★★ 这里的 `error-tag-candidates/` **不是**错因分布。
    #     错因分布在 `/api/v1/analytics/error-tags/`（只含教师确认 + 空白未答）。
    #     两者混用会让「AI 猜的」直接变成报表结论 —— 正是方案 B 要挡的。
    path("assignments/<int:pk>/ai-error-tags/",
         JudgeErrorTagsBatchView.as_view(), name="ai-error-tags"),
    path("assignments/<int:pk>/error-tag-candidates/",
         ErrorTagCandidateView.as_view(), name="error-tag-candidates"),
]
