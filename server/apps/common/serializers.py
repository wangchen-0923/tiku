"""公共序列化器 mixin。

★★ 为什么单独一个文件：`ContentPermissionMixin` 被题库与试卷两个 app 共用。
   如果放在 `apps/questionbank/serializers.py`，试卷就要反向依赖题库 ——
   两个平级业务模块互相 import，半年后谁都不敢动。
"""

from __future__ import annotations

from rest_framework import serializers


class ContentPermissionMixin(serializers.Serializer):
    """下发 `can_edit`：当前用户能不能改这一行。

    ★★ 为什么必须由后端给，而不是前端按 `status` 猜：

      前端原来的写法是 `canEdit = paper.status === 'DRAFT'` ——
      它只看状态，不看归属。于是教师点开学校账户的草稿题/卷，
      界面上**编辑按钮是亮的**，点下去接口也真的放行
      （当时 `update_paper` / `update_question` 不校验 `created_by`，
      实测 PATCH 返 200、DELETE 返 200）。

      判据只能有一份：`apps.common.scoping.can_access_content()`。
      前端照抄一份一定漂移，而**漂移时不报错** —— 按钮能点、点了 403。

    ★ 视图实例化序列化器时**必须传** `context={"request": request}`。
      漏传时这里取不到 user 会返回 False（不 500）：那是安全侧的失败
      （按钮消失、功能不可用），但很难从日志看出，所以改视图时务必一起传。
    """

    can_edit = serializers.SerializerMethodField()

    def get_can_edit(self, obj) -> bool:
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False

        from apps.common.scoping import can_write_content

        # ★ 用**写**判据（不是 `can_access_content`）：管理员看得到别人的题，
        #   但编辑按钮必须是灭的。用读判据会让按钮亮起来、点下去 403
        #   —— 正是本类 docstring 说的「漂移时不报错，只是点了才报」。
        return can_write_content(user, obj)
