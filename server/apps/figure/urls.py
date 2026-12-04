"""图库 · 路由。

★ 路由顺序：`assets/<int:pk>/nodes/` 与 `assets/<int:pk>/annotations/` 必须在
  `assets/<int:pk>/` **之后**声明也无妨（Django 按顺序匹配，但 `<int:pk>/` 不会
  拦掉带后缀的路径），这里按「先集合、再成员、最后子资源」的阅读顺序排。
"""

from __future__ import annotations

from django.urls import path

from .views import (
    FigureAnnotationView,
    FigureAssetDetailView,
    FigureAssetListCreateView,
    FigureAssetNodeView,
    FigureCreatorListView,
    FigureFamilyDetailView,
    FigureFamilyListCreateView,
    FigureFamilyMemberView,
    FigureOptionSetCreateView,
    FigureOptionSetImagesView,
)

urlpatterns = [
    # 底图
    path("assets/", FigureAssetListCreateView.as_view(), name="figure-assets"),
    # ★ 「谁上传了图」放在 `assets/` **之后**、成员路由之前：
    #   它是筛选条的选项来源，不是某张图的子资源。
    path("creators/", FigureCreatorListView.as_view(), name="figure-creators"),
    path("assets/<int:pk>/", FigureAssetDetailView.as_view(), name="figure-asset-detail"),
    path("assets/<int:pk>/nodes/", FigureAssetNodeView.as_view(), name="figure-asset-nodes"),
    path(
        "assets/<int:pk>/annotations/",
        FigureAnnotationView.as_view(),
        name="figure-annotations",
    ),
    # 图族
    path("families/", FigureFamilyListCreateView.as_view(), name="figure-families"),
    path("families/<int:pk>/", FigureFamilyDetailView.as_view(), name="figure-family-detail"),
    path(
        "families/<int:pk>/members/",
        FigureFamilyMemberView.as_view(),
        name="figure-family-members",
    ),
    # 选项组
    path("option-sets/", FigureOptionSetCreateView.as_view(), name="figure-option-sets"),
    path(
        "option-sets/<int:pk>/images/",
        FigureOptionSetImagesView.as_view(),
        name="figure-option-set-images",
    ),
]
