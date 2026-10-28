"""导入流水线 · 路由。

★ 静态段（`batches/`、`items/`）不冲突；这里按
  「先集合、后单体、最后动作/子资源」排，读起来顺。
"""

from __future__ import annotations

from django.urls import path

from apps.ingest.views import (
    IngestBatchApplyView,
    IngestBatchCanFinalizeView,
    IngestBatchDetailView,
    IngestBatchFinalizeView,
    IngestBatchListCreateView,
    IngestBatchFigureCropView,
    IngestBatchPageImageView,
    IngestBatchPagesView,
    IngestBatchPageView,
    IngestBatchRecognizeView,
    IngestItemDetailView,
    IngestItemFigureMoveView,
    IngestItemFigureView,
)

app_name = "ingest"

urlpatterns: list = [
    path("batches/", IngestBatchListCreateView.as_view(), name="batches"),
    path("batches/<int:pk>/", IngestBatchDetailView.as_view(),
         name="batch-detail"),
    path("batches/<int:pk>/apply/", IngestBatchApplyView.as_view(),
         name="batch-apply"),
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
    path("items/<int:pk>/", IngestItemDetailView.as_view(),
         name="item-detail"),
    # ★ 配图字节流（前端 fetch 成 blob 显示，理由见视图 docstring）
    path("items/<int:pk>/figures/<int:index>/", IngestItemFigureView.as_view(),
         name="item-figure"),
    # ★ 人工调整配图归属（拖拽/指定题目）
    path("items/<int:pk>/figures/<int:index>/move/",
         IngestItemFigureMoveView.as_view(), name="item-figure-move"),
]
