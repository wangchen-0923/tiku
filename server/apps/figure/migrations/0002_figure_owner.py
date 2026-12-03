"""图库补上创建者（写权限的唯一依据）。

★★ 为什么必须补这一列（2026-12-04）：

    上一批把图库的 PATCH / DELETE 接到了 `assert_content_writable()`，
    而这个函数读的是 `obj.created_by_id`。`FigureAsset` / `FigureFamily`
    **从建表起就没有这一列** —— 于是「编辑一张图」不是 403，而是
    `AttributeError: 'FigureAsset' object has no attribute 'created_by_id'`，
    在线上表现成 500。

    这不是权限松紧的问题，是判据读了一个不存在的字段。补列之前，
    图库的写接口实际上只有机构校验，任何同校教师都能改别人的图。

★ 回填口径：图属于某门课程，课程归属人（`Course.created_by`）是
  最接近真实所有者的信息 —— 与「一人一棵树」之后课程的归属规则一致。
  课程也没有归属人的（平台模板 / 历史数据）留空，按既有口径
  「无主资产只放开给管理员」，不为凑数编一个 owner。
"""

from django.db import migrations, models
import django.db.models.deletion


def backfill_owner(apps, schema_editor):
    Course = apps.get_model("knowledge", "Course")
    FigureAsset = apps.get_model("figure", "FigureAsset")
    FigureFamily = apps.get_model("figure", "FigureFamily")

    owners = dict(
        Course.objects.exclude(created_by__isnull=True)
        .values_list("id", "created_by_id")
    )
    for model in (FigureAsset, FigureFamily):
        for course_id, user_id in owners.items():
            model.objects.filter(
                course_id=course_id, created_by__isnull=True,
            ).update(created_by_id=user_id)


def drop_owner(apps, schema_editor):
    """回滚不需要还原数据：列一删，值就没了。"""


class Migration(migrations.Migration):

    dependencies = [
        ("figure", "0001_init_figure_library"),
        ("knowledge", "0015_remove_questionentryref_uq_q_entry_ref_and_more"),
        ("accounts", "0006_platform_admin_no_org"),
    ]

    operations = [
        migrations.AddField(
            model_name="figurefamily",
            name="created_by",
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="accounts.user",
                verbose_name="创建人",
            ),
        ),
        migrations.AddField(
            model_name="figureasset",
            name="created_by",
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+", to="accounts.user",
                verbose_name="创建人",
            ),
        ),
        migrations.RunPython(backfill_owner, drop_owner),
    ]
