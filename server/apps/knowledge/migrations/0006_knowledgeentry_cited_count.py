"""知识库条目加 `cited_count`（两级计分的分子之一）。

★ 为什么默认 0 且**不回填**：
  这是个行为计数器，历史数据里「有没有被引用过」这件事从来没记过，
  任何回填值都是编的（比如用 `adopted_count` 复制一份）。
  0 的语义在这里是准确的：「本次升级之前没有记录」，
  指标看板按「升级后新增引用」计算即可。

★ 为什么不用 `adopted_count` 兼着用：两者写入时机不同
  （生成时 vs 审核通过时），合成一个字段后「引用多、过审少」这个
  最重要的信号（依据写得含糊）就消失了。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0005_knowledgenode_deprecated_at_knowledgealias_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="knowledgeentry",
            name="cited_count",
            field=models.IntegerField(
                default=0, verbose_name="被 AI 引用次数"
            ),
        ),
    ]
