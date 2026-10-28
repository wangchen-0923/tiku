"""资源（asset）与对象存储 · 路由。"""

from __future__ import annotations

from django.urls import path

from apps.media.views import (
    AssetContentView,
    AssetUploadView,
    PublicFigureContentView,
)

app_name = "media"

urlpatterns: list = [
    # 上传一张图（建题时的选项图 / 题干图）→ 返回 asset_id
    path("assets/", AssetUploadView.as_view(), name="asset-upload"),
    # ★ 取原始字节（认证 + 本机构校验）
    path("assets/<int:pk>/content/", AssetContentView.as_view(),
         name="asset-content"),
    # ★ 公共题配图字节（认证 + 五道白名单闸门，跨机构）
    #   ★★ 必须是独立路径，不能并进上面那条：前端缓存键是 URL，
    #      同一 `asset_id` 在「本校」和「平台公共库」下是两个不同文件。
    path("public-figures/<int:pk>/content/", PublicFigureContentView.as_view(),
         name="public-figure-content"),
]
