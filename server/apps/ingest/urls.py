"""导入流水线 · 路由。

★ 静态段（`batches/`、`items/`）不冲突；这里按
  「先集合、后单体、最后动作/子资源」排，读起来顺。
"""

from __future__ import annotations

from django.urls import path

from apps.ingest.upgrade_views import (
    IngestAISolverConfigView,
    IngestBatchAIAutofillView,
    IngestBatchAISolveView,
    IngestBatchConfirmCleanView,
    IngestBatchHealthView,
    IngestBatchIssuesCsvView,
    IngestBatchPasteAnswersView,
    IngestBatchPatchItemsView,
    IngestBatchReportView,
    IngestExcelTemplateView,
    IngestItemAISolveAdoptView,
    IngestItemAISolveView,
    IngestItemFigureEraseView,
    IngestItemFigureSplitDividersView,
    IngestItemFigureUploadView,
    IngestItemMergePrevView,
    IngestItemSplitView,
    IngestPagesInspectStatusView,
    IngestPagesInspectView,
    IngestXlsxInspectView,
)
from apps.ingest.views import (
    IngestBatchAIProgressView,
    IngestBatchApplyView,
    IngestBatchBackupExamView,
    IngestBatchAbandonView,
    IngestBatchCanFinalizeView,
    IngestBatchDetailView,
    IngestBatchFinalizeView,
    IngestBatchFigureCropBatchView,
    IngestBatchFigureCropView,
    IngestBatchFigureSuggestView,
    IngestBatchItemCreateView,
    IngestBatchListCreateView,
    IngestBatchPageImageView,
    IngestBatchPagesView,
    IngestBatchPageView,
    IngestBatchParseProgressView,
    IngestBatchRecognizeView,
    IngestBatchSymbolsView,
    IngestTrainingBatchItemsView,
    IngestTrainingDraftsView,
    IngestTrainingJudgeView,
    IngestTrainingProfileView,
    IngestTrainingPublishView,
    IngestTrainingReasonsView,
    IngestTrainingPendingView,
    IngestTrainingReviewView,
    IngestTrainingReplayView,
    IngestTrainingSamplesView,
    IngestBulkAIView,
    IngestItemDetailView,
    IngestItemAIApplyAllView,
    IngestItemAIApplyView,
    IngestItemAIOptimizeView,
    IngestItemResegmentView,
    IngestItemAIRewriteView,
    IngestItemFigureAttachView,
    IngestItemFigureConfirmView,
    IngestItemFigureScaleView,
    IngestItemFigureShareView,
    IngestItemFigureMoveView,
    IngestItemFigureUndoSplitView,
    IngestItemFigureView,
)

app_name = "ingest"

urlpatterns: list = [
    path("template/", IngestExcelTemplateView.as_view(), name="excel-template"),
    path("xlsx-inspect/", IngestXlsxInspectView.as_view(), name="xlsx-inspect"),
    path("inspect-pages/", IngestPagesInspectView.as_view(), name="pages-inspect"),
    path("inspect-pages/<str:inspect_id>/", IngestPagesInspectStatusView.as_view(), name="pages-inspect-status"),
    path("batches/", IngestBatchListCreateView.as_view(), name="batches"),
    path("ai-solver-config/", IngestAISolverConfigView.as_view(), name="ai-solver-config"),
    path("batches/<int:pk>/ai-solve-batch/", IngestBatchAISolveView.as_view(), name="batch-ai-solve"),
    path("items/<int:pk>/ai-solve/", IngestItemAISolveView.as_view(), name="item-ai-solve"),
    path("items/<int:pk>/ai-solve/adopt/", IngestItemAISolveAdoptView.as_view(), name="item-ai-solve-adopt"),
    path("batches/<int:pk>/health/", IngestBatchHealthView.as_view(), name="batch-health"),
    path("batches/<int:pk>/ai-autofill/", IngestBatchAIAutofillView.as_view(), name="batch-ai-autofill"),
    path("batches/<int:pk>/items/confirm-clean/", IngestBatchConfirmCleanView.as_view(), name="batch-confirm-clean"),
    path("batches/<int:pk>/items/batch-patch/", IngestBatchPatchItemsView.as_view(), name="batch-patch-items"),
    path("batches/<int:pk>/paste-answers/", IngestBatchPasteAnswersView.as_view(), name="batch-paste-answers"),
    path("batches/<int:pk>/report/", IngestBatchReportView.as_view(), name="batch-report"),
    path("batches/<int:pk>/issues.csv", IngestBatchIssuesCsvView.as_view(), name="batch-issues-csv"),
    path("items/<int:pk>/merge-prev/", IngestItemMergePrevView.as_view(), name="item-merge-prev"),
    path("items/<int:pk>/split/", IngestItemSplitView.as_view(), name="item-split"),
    path("batches/<int:pk>/", IngestBatchDetailView.as_view(),
         name="batch-detail"),
    path("batches/<int:pk>/apply/", IngestBatchApplyView.as_view(),
         name="batch-apply"),
    path("batches/<int:pk>/backup-exam/", IngestBatchBackupExamView.as_view(),
         name="batch-backup-exam"),
    # ★ G4：AI 后台进度。前端轮询它显示「AI 处理中 5/20」，
    #   关页面/刷新回来接着显示（进度在 TaskRun 里，不在内存里）。
    path("batches/<int:pk>/ai-progress/",
         IngestBatchAIProgressView.as_view(), name="batch-ai-progress"),
    # ★ F1 任务管理：放弃剩余题目（显式收尾，不绕过门禁以外的任何判据）
    path("batches/<int:pk>/abandon/", IngestBatchAbandonView.as_view(),
         name="batch-abandon"),
    # ★ F2 上传/切题进度（后台化之后才有真进度；与 ai-progress 同形状）
    path("batches/<int:pk>/parse-progress/",
         IngestBatchParseProgressView.as_view(), name="batch-parse-progress"),
    # ★ 批次完成门禁（A31）：先查能不能完成，再显式完成。
    #   `apply/` 结束时也会过一次门禁，但不过只是停在 REVIEWING ——
    #   老师确认完配图后需要这个端点来收尾。
    path("batches/<int:pk>/can-finalize/",
         IngestBatchCanFinalizeView.as_view(), name="batch-can-finalize"),
    path("batches/<int:pk>/finalize/", IngestBatchFinalizeView.as_view(),
         name="batch-finalize"),
    # ── 框选切题的取景底座（P0-2）──
    path("batches/<int:pk>/pages/", IngestBatchPagesView.as_view(),
         name="batch-pages"),
    path("batches/<int:pk>/pages/<int:no>/", IngestBatchPageView.as_view(),
         name="batch-page"),
    # ★ 页图字节流：JWT 在 localStorage，`<img src>` 带不了头，只能 fetch→blob
    path("batches/<int:pk>/pages/<int:no>/image/",
         IngestBatchPageImageView.as_view(), name="batch-page-image"),
    # ★ 框选识别：一个框 → 一个字段值（或整题）
    path("batches/<int:pk>/recognize/", IngestBatchRecognizeView.as_view(),
         name="batch-recognize"),
    # ★ 配图裁剪：按框从源文件 300dpi 裁出 QUESTION_FIGURE
    path("batches/<int:pk>/figures/", IngestBatchFigureCropView.as_view(),
         name="batch-figure-crop"),
    # ★ 一次框 N 个框（四选项图拆分）：只裁不绑，先让老师看预览
    path("batches/<int:pk>/figures/batch/",
         IngestBatchFigureCropBatchView.as_view(), name="batch-figure-crop-batch"),
    # ★ 拼图自动拆分建议（C4）：只给框，不裁不绑。前端填进画布让老师调。
    path("batches/<int:pk>/figures/suggest/",
         IngestBatchFigureSuggestView.as_view(), name="batch-figure-suggest"),
    # ══════════════════════════════════════════════════════════
    #  切题训练（P6）—— 二级动线，不进一级导航
    #  ★ `training/` 是静态段，与 `batches/<int:pk>/` 不冲突。
    # ══════════════════════════════════════════════════════════
    path("training/reasons/", IngestTrainingReasonsView.as_view(),
         name="training-reasons"),
    # ★ G 组（方案 A）：待复核列表 + 复核动作。训练页改成「复核器」，
    #   首页显示「切题训练 · N 条待复核」的 N 来自这里。
    path("training/pending/", IngestTrainingPendingView.as_view(),
         name="training-pending"),
    path("training/review/", IngestTrainingReviewView.as_view(),
         name="training-review"),
    path("training/samples/", IngestTrainingSamplesView.as_view(),
         name="training-samples"),
    path("training/profile/", IngestTrainingProfileView.as_view(),
         name="training-profile"),
    path("training/drafts/", IngestTrainingDraftsView.as_view(),
         name="training-drafts"),
    path("training/drafts/<int:pk>/replay/", IngestTrainingReplayView.as_view(),
         name="training-draft-replay"),
    path("training/drafts/<int:pk>/publish/", IngestTrainingPublishView.as_view(),
         name="training-draft-publish"),
    path("training/batches/<int:pk>/items/",
         IngestTrainingBatchItemsView.as_view(), name="training-batch-items"),
    path("training/batches/<int:pk>/judge/",
         IngestTrainingJudgeView.as_view(), name="training-batch-judge"),
    # ★ P5：行内符号字典 —— 标注一次，全卷/后续卷子复用
    path("batches/<int:pk>/symbols/", IngestBatchSymbolsView.as_view(),
         name="batch-symbols"),
    # ★ 手动框选切题（V-101）：自动切题漏掉的题，老师框一下补进来。
    #   只收 BANK 批次 —— 真题录入走 `apps.exam`，两条线不串。
    path("batches/<int:pk>/items/", IngestBatchItemCreateView.as_view(),
         name="batch-item-create"),
    # ★ B 组：批量 AI（只对勾选的题生效，余额不足整批 402）
    path("batches/<int:pk>/items/ai/bulk/", IngestBulkAIView.as_view(),
         name="batch-items-ai-bulk"),
    path("items/<int:pk>/", IngestItemDetailView.as_view(),
         name="item-detail"),
    # ★ A3/A4：AI 改写（出建议，不写库）/ 采纳（唯一写入口）
    path("items/<int:pk>/ai/rewrite/", IngestItemAIRewriteView.as_view(),
         name="item-ai-rewrite"),
    # ★ 5.3：三合一「AI 优化」（题干/答案/解析三段建议，仍不写库）。
    #   上面的 `rewrite/` 保留给批量与后台链路，前端已无对应按钮。
    path("items/<int:pk>/ai/optimize/", IngestItemAIOptimizeView.as_view(),
         name="item-ai-optimize"),
    path("items/<int:pk>/ai/apply/", IngestItemAIApplyView.as_view(),
         name="item-ai-apply"),
    # ★ 2026-11-16：一次采纳多段（全部采纳）。每段仍走同一个
    #   `apply_suggestion`，本端点只负责「整批原子」。
    path("items/<int:pk>/ai/apply-all/", IngestItemAIApplyAllView.as_view(),
         name="item-ai-apply-all"),
    # ★ 第六轮第 7 项：单题重新框选（出预览，不写库；采纳走 item-detail 的 PATCH）
    path("items/<int:pk>/resegment/", IngestItemResegmentView.as_view(),
         name="item-resegment"),
    # ★ 把裁好的图绑到题干 / OPTION_A~D；带 family 时顺带建图族
    path("items/<int:pk>/figures/attach/",
         IngestItemFigureAttachView.as_view(), name="item-figure-attach"),
    # ★ V5 改图工具：分割线微调、魔术橡皮擦、截图粘贴/上传
    path("items/<int:pk>/figures/split-dividers/",
         IngestItemFigureSplitDividersView.as_view(), name="item-figure-split-dividers"),
    path("items/<int:pk>/figures/<int:index>/erase/",
         IngestItemFigureEraseView.as_view(), name="item-figure-erase"),
    path("items/<int:pk>/figures/upload/",
         IngestItemFigureUploadView.as_view(), name="item-figure-upload"),
    # ★ 配图字节流（前端 fetch 成 blob 显示，理由见视图 docstring）
    path("items/<int:pk>/figures/<int:index>/", IngestItemFigureView.as_view(),
         name="item-figure"),
    # ★ C1：撤销自动拆分（还原成母图；靠 `auto_splits` 记录，不是靠原图还在）
    path("items/<int:pk>/figures/undo-split/",
         IngestItemFigureUndoSplitView.as_view(), name="item-figure-undo-split"),
    # ★ 人工调整配图归属（拖拽/指定题目）
    path("items/<int:pk>/figures/<int:index>/move/",
         IngestItemFigureMoveView.as_view(), name="item-figure-move"),
    # ★ 确认这张素材挂对了（只清核对界面的 needs_review，不改变组卷门禁）
    path("items/<int:pk>/figures/<int:index>/confirm/",
         IngestItemFigureConfirmView.as_view(), name="item-figure-confirm"),
    # ★ 2026-11-10 需求 1：配图在卷面上的大小（相对原尺寸，1.0 = 100%）。
    #   一路传到导出的 `layout.figure_geometry`，不是只改预览。
    path("items/<int:pk>/figures/<int:index>/scale/",
         IngestItemFigureScaleView.as_view(), name="item-figure-scale"),
    # ★ 一图多配（第十轮）：同一张图挂给本批多道题。
    #   真题里「第 12-15 题图」是常态，自动判据覆盖图注规整的那部分，
    #   剩下的靠老师勾几道题。
    path("items/<int:pk>/figures/<int:index>/share/",
         IngestItemFigureShareView.as_view(), name="item-figure-share"),
]
