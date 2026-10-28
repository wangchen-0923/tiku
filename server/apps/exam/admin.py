"""真题库 · 后台管理。

★ 与其它 app 一致：注册走 `apps.common.admin.register_app()`。

★ 后台**只做排障查看**：真题的录入必须走 `/api/v1/exams/...`，
  因为那里有四道闸门（重复卷 / 残缺卷 / 题号冲突 / 跨课程挂点）。
  在 admin 里直接改 `verified` 可以绕过完整性检查——这正是本 app 最不该
  被绕开的一条，所以后台只给平台管理员（`is_superuser`）使用。
"""

from __future__ import annotations

from apps.common.admin import register_app

register_app("exam")
