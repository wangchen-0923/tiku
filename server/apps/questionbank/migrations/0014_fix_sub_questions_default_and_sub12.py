# 阶段 0 · 修 `sub_questions` 的列默认值与存量脏值 + 小问挂点扩到 12
#
# ★★ 修的是什么（2026-11-07 实测，不是推测）：
#   迁移 `0013` 用 `db_default=Value("[]", output_field=JSONField())` 建列，
#   Django 把这个 Python **字符串** 当成 JSON 值序列化，PG 侧落成
#   `'"[]"'::jsonb` —— 「内容是字符串 `[]` 的 JSON」，不是空数组。
#   存量 2073 行里 2071 行是这个形态，读出来是 Python `str`：
#     · `len(q.sub_questions)` 得 2（字符 `[` 和 `]`）；
#     · `if q.sub_questions:` 恒为真 —— 每道题都像有 2 个小问。
#   它**不抛错**，所以谁都没发现，直到准备接入库链路时才查出来。
#
# ★ 本次两步：
#   ① `AlterField` 把列默认值改成 `'[]'::jsonb`（`Value([])` 传列表即可，
#      `sqlmigrate` 可核：`ALTER COLUMN "sub_questions" SET DEFAULT '[]'::jsonb`）；
#   ② `RunSQL` 把存量字符串行回填成空数组。
#   两步缺一不可：只改默认值，存量 2071 行照样是字符串；
#   只回填数据，下次走 DB 默认值的 INSERT（老进程 / 裸 SQL）又写回字符串。
#
# ★ 回退只留空操作：把数据改回坏形态没有任何意义，
#   而且会让 `StrictJSONListField` 的读取守卫从此一读就炸。
import apps.common.fields
from django.db import migrations, models


def _fix_string_json(apps, schema_editor):
    """把「内容是字符串的 JSON」回填成空数组（`'"[]"'::jsonb` → `'[]'::jsonb`）。

    ★★ 必须按 vendor 分支，不能用 `RunSQL` 硬写：
      `::jsonb` 与 `jsonb_typeof()` 是 **PostgreSQL 专有**语法，sqlite 会把
      `:` 当成参数占位符，直接报 `unrecognized token: ":"`。
      而 `verify_org_management.py` 这类自检脚本会**在内存 sqlite 上跑全量迁移**
      —— `RunSQL` 版本在 PG 上跑得通、在 sqlite 上把整条迁移链断掉，
      且报错位置在 `_run_sql` 里，离这一行很远，查起来很贵（2026-11-07 实测）。

    ★ sqlite 分支直接 return 是对的，不是「偷懒跳过」：那个库是**每次新建的
      空库**，根本不存在存量脏行；而 PG 开发库/生产库才需要回填。
    """
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "UPDATE question SET sub_questions = '[]'::jsonb "
            "WHERE jsonb_typeof(sub_questions) = 'string'"
        )


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0013_question_sub_questions"),
    ]

    operations = [
        migrations.AlterField(
            model_name="question",
            name="sub_questions",
            field=apps.common.fields.StrictJSONListField(
                blank=True,
                db_default=models.Value([], output_field=models.JSONField()),
                default=list,
                help_text="分析题/材料题的小问：[{no, stem_text, qtype, answer, score}]",
                verbose_name="小问",
            ),
        ),
        migrations.RunPython(_fix_string_json, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="questionimage",
            name="attach_point",
            field=models.CharField(
                choices=[
                    ("STEM", "题干"),
                    ("MATERIAL", "材料"),
                    ("OPTION_A", "选项 A"),
                    ("OPTION_B", "选项 B"),
                    ("OPTION_C", "选项 C"),
                    ("OPTION_D", "选项 D"),
                    ("SUB_1", "第 1 小问"),
                    ("SUB_2", "第 2 小问"),
                    ("SUB_3", "第 3 小问"),
                    ("SUB_4", "第 4 小问"),
                    ("SUB_5", "第 5 小问"),
                    ("SUB_6", "第 6 小问"),
                    ("SUB_7", "第 7 小问"),
                    ("SUB_8", "第 8 小问"),
                    ("SUB_9", "第 9 小问"),
                    ("SUB_10", "第 10 小问"),
                    ("SUB_11", "第 11 小问"),
                    ("SUB_12", "第 12 小问"),
                ],
                default="STEM",
                max_length=20,
                verbose_name="挂载点",
            ),
        ),
    ]
