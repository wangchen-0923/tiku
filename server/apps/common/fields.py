"""跨 app 共用的数据库字段类型。

★ 为什么单独一个模块而不是塞进某个 app 的 `models.py`：
  字段类会进迁移文件（`deconstruct` 记的是可导入路径），放在业务 app 里
  会让「迁移依赖某个业务模块」变成隐式约定。放公共层，谁都能用，
  `makemigrations` 也不会因为业务模块重命名而炸。
"""

from __future__ import annotations

from django.db import models


class StrictJSONListField(models.JSONField):
    """只接受 JSON **数组**的 JSONField。

    ★★ 为什么需要这个守卫（2026-11-07 实测）
    ----------------------------------------
    `question.sub_questions` 当初用
    `db_default=Value("[]", output_field=JSONField())` 建列，PG 侧落成
    `'"[]"'::jsonb` —— 也就是「内容是字符串 `[]` 的 JSON」，不是空数组。
    存量 2073 行里 2071 行是这个形态。

    它**不报错，但每个读点都错**：
      · `len(q.sub_questions)` 得 2（字符 `[` 和 `]`）；
      · `if q.sub_questions:` 恒为真 —— 每道题都像有 2 个小问；
      · `for s in q.sub_questions` 拿到两个字符。

    列默认值已经由迁移 `0014` 改正、存量行也回填了。这里的守卫管的是
    **以后**：任何写错形状的路径（裸 SQL、漏迁移的老进程、批量脚本）
    都会在第一次读时炸掉，而不是让「每道题都有小问」悄悄成立。

    ★ 判据必须抛而不是兜底成 `[]`：
      兜底等于把「数据写坏了」翻译成「这题没有小问」，正是本项目
      反复记过的那类「不报错的错」。宁可 500，也不许错得安静。
    """

    def from_db_value(self, value, expression, connection):  # noqa: ANN001
        value = super().from_db_value(value, expression, connection)
        if value is None:
            return []
        if isinstance(value, str):
            raise ValueError(
                "该列的 JSON 值是字符串而不是数组（列默认值被写成了 "
                f'\'"[]"\'::jsonb 那一类）。实际取到 {value[:40]!r}。'
                "请先跑迁移修正列默认值与存量行，不要把它当列表用。"
            )
        if not isinstance(value, list):
            raise ValueError(
                f"该列要求 JSON 数组，实际取到 {type(value).__name__}："
                f"{value!r:.120}"
            )
        return value
