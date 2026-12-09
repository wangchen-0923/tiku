"""修正 0017 的 JSONB 默认值 / 回填存量坏形状。

★★ 0017 写的是 `db_default=Value("[]", output_field=JSONField())`，
   在 PG 侧落成 `'"[]"'::jsonb` —— 即「内容是字符串 `[]` 的 JSON」，
   不是空数组。本仓库已经踩过一次同样的问题（`common/fields.py`
   里 `StrictJSONListField` 的类注释有完整复盘：`len()` 得 2、
   `if x:` 恒真、`for` 遍历拿到两个字符）。

★ 为什么这个坑在这里特别危险：`quality_defects` 的消费方是
  「引文是否落在污染带内」的判断。拿到字符串 `"[]"` 时
  `for d in defects` 会遍历出 `[` 和 `]` 两个字符，
  `d.get("code")` 抛 AttributeError —— 表现为"生成时偶发 500"，
  而数据层看起来完全正常（列非空、类型 jsonb）。

处置：① 改列默认值为 `'[]'::jsonb`；② 把存量 `'"[]"'` 回填成 `[]`。
"""
from __future__ import annotations

from django.db import migrations


def fix_forward(apps, schema_editor):
    # ★★ 只对 PostgreSQL 生效（2026-12-06 修正）：
    #   本迁移的 SQL 是 PG 专有的（`ALTER COLUMN ... SET DEFAULT '[]'::jsonb` /
    #   `jsonb_typeof`）。不加这个 guard，**任何用 sqlite 自检的脚本一启动就炸**：
    #   `sqlite3.OperationalError: near "DEFAULT": syntax error`
    #   （实测打红 verify_org_management / verify_paper_scoring 两个脚本，
    #    它们连的是 sqlite 而不是真库 —— 与业务无关，纯迁移不兼容）。
    #   而 0017 在 sqlite 上能正常建列（实测 Applying 0017 ... OK），
    #   本迁移修的是 PG 侧 `'"[]"'::jsonb` 的坏形状，对 sqlite 无意义。
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cur:
        for col in ("quality_defects", "quality_anchors"):
            # ① 列默认值：必须是 jsonb 空数组，不是 JSON 字符串
            cur.execute(
                f"ALTER TABLE knowledge_source_block "
                f"ALTER COLUMN {col} SET DEFAULT '[]'::jsonb"
            )
            # ② 存量：把 "[]"（JSON 字符串）改成 []（JSON 数组）
            cur.execute(
                f"UPDATE knowledge_source_block SET {col} = '[]'::jsonb "
                f"WHERE jsonb_typeof({col}) = 'string'"
            )


def fix_backward(apps, schema_editor):
    """回滚：把默认值改回 0017 的形态（不再把数组改回字符串——那是坏数据）。"""
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cur:
        for col in ("quality_defects", "quality_anchors"):
            cur.execute(
                f"ALTER TABLE knowledge_source_block "
                f"ALTER COLUMN {col} SET DEFAULT '\"[]\"'::jsonb"
            )


class Migration(migrations.Migration):

    dependencies = [("knowledge", "0017_block_quality_archive")]

    operations = [migrations.RunPython(fix_forward, fix_backward)]
