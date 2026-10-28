"""App 配置。"""

from __future__ import annotations

from django.apps import AppConfig


class FigureConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.figure"
    verbose_name = "图库（figure asset / family / annotation）"
