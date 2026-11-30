# 第十轮第 6 项 · 分析题整题化（阶段 A：schema）
#
# ★★ 两个新列都带 `db_default`，这是**硬要求**而不是习惯：
#   后端是 `runserver --noreload`，迁移跑完到进程重启之间有窗口期，
#   老进程仍按**旧的列清单** INSERT。NOT NULL 又没 db_default 的新列会让
#   那条 INSERT 违反约束 → 整个事务回滚 → 界面上只显示「服务内部错误」，
#   而批次行都不留（V-84 就是这么踩的）。
#   `JSONField` 的 db_default 要用 `Value("[]", output_field=JSONField())`，
#   直接写 `default=list` 生成的是可调用对象，PG 不接受。
from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0012_alter_question_difficulty_source"),
    ]

    operations = [
        migrations.AddField(
            model_name="question",
            name="sub_questions",
            field=models.JSONField(
                blank=True,
                db_default=models.Value("[]", output_field=models.JSONField()),
                default=list,
                help_text="分析题/材料题的小问：[{no, stem_text, qtype, answer, score}]",
                verbose_name="小问",
            ),
        ),
        migrations.AddField(
            model_name="question",
            name="sub_count",
            field=models.SmallIntegerField(
                db_default=0, default=0,
                validators=[MinValueValidator(0)],
                verbose_name="小问数",
            ),
        ),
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
                ],
                default="STEM",
                max_length=20,
                verbose_name="挂载点",
            ),
        ),
    ]
