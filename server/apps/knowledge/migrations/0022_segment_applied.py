# 手工编写（Docker/WSL 不可用，跑不了 makemigrations）。
# 只加两个字段，全部带 null/default，存量行无需回填。

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0021_evidence_span"),
    ]

    operations = [
        migrations.AddField(
            model_name="knowledgedocumentsegment",
            name="applied_at",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="动作执行时间",
            ),
        ),
        migrations.AddField(
            model_name="knowledgedocumentsegment",
            name="applied_result",
            field=models.JSONField(
                blank=True, default=dict, verbose_name="执行结果",
            ),
        ),
    ]
