"""App 配置。"""

from __future__ import annotations

from django.apps import AppConfig


class ExamConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.exam"
    verbose_name = "真题库（exam paper / item / spec）"
