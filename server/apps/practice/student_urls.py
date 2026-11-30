"""学生空间「我的练习」路由 —— 无账号、无 JWT、学生令牌认人。

与扫码入口 `assignment.student_urls`（单任务 session_token）和教师端
`practice.urls`（JWT）三者物理分开，安全模型互不相同。
挂在 `/api/v1/p/` 下。
"""
from __future__ import annotations

from django.urls import path

from apps.practice.student_views import (
    StudentEnterView,
    StudentLoginView,
    StudentMineView,
    StudentPasswordView,
    StudentResultView,
    TeacherStudentPasswordResetView,
)

app_name = "practice_student"

urlpatterns: list = [
    path("enter/", StudentEnterView.as_view(), name="enter"),
    # ── 账号密码升级：学号/账号登录 + 首次设密 ──
    path("login/", StudentLoginView.as_view(), name="login"),
    path("password/", StudentPasswordView.as_view(), name="password"),
    path("mine/", StudentMineView.as_view(), name="mine"),
    path("mine/<int:ps_id>/result/", StudentResultView.as_view(), name="result"),
    # ── 教师个案重置（JWT + 班级管理权）──
    path("classes/<int:classroom_id>/students/<int:student_id>/reset-password/",
         TeacherStudentPasswordResetView.as_view(), name="reset-password"),
]
