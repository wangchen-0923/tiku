# 阶段 0 · 把 `question.created_by_id` 的 NOT NULL 约束补到数据库上
#
# ★★ 修的是什么（2026-11-23 实测，不是推测）：
#
#   模型里 `Question.created_by` 是 `ForeignKey(on_delete=PROTECT)`，
#   没写 `null=True` ⇒ 声明为**非空**；迁移状态里也是非空，
#   所以 `makemigrations` 一直报 "No changes detected"。
#
#   但**数据库实际是 `is_nullable = YES`**（information_schema 查证）。
#   三方不一致，Django 只比「模型 vs 迁移 state」，**不比实际 schema**，
#   于是这个漂移永远检测不出来。
#
#   后果已经发生过：本校 `org=1` 有 **1992 条** `created_by IS NULL` 的题
#   （2026-10-03 试卷识别批量导入留下的）。批次 E·D1 把题库列表收窄成
#   `scope_assets()`（默认只看 `created_by=自己`）之后，这批题**谁都看不见**
#   —— 教师看不到（不是他建的），管理员也看不到（不是他建的）。
#   界面上表现为「题目不见了」，而**接口一路 200，没有任何报错**。
#
#   ★ 为什么 `objects.create()` 写得进 NULL：`Model.save()` **不跑**
#     `full_clean()`，`null=False` 只是 Python 层的声明，
#     真正的守门人是数据库的 NOT NULL 约束。约束不在，NULL 就进得去。
#     这正是本项目最贵的那类坑：**声明与约束不一致，失败是静默的**。
#
# ★ 本次两步：
#   ① `RunPython` 前置体检：若还有 NULL，**直接抛错终止迁移**。
#      不在这里偷偷回填 —— 归给谁（学校账户？某个管理员？）是业务决策，
#      写死在迁移里等于把一个业务判断伪装成技术细节。
#      本次数据已由 `scripts/migrate_content_to_school_account.py` 归到 admin。
#   ② `AlterField` 把列设为 `NOT NULL`，从此任何写 NULL 的路径
#      （裸 SQL / `bulk_create` / 忘了传参数的脚本）都会**当场炸**，
#      而不是留下一批谁都看不见的题。
#
# ★ 回退：`AlterField` 的反向操作会把约束撤掉（恢复可空），
#   这是安全的 —— 它不会动数据，只是回到「允许 NULL」的旧状态。
#   `RunPython` 的反向留空操作：约束撤了以后 NULL 本来就合法，无需还原。
import django.db.models.deletion
from django.db import migrations, models


def _assert_no_null_creator(apps, schema_editor):
    """加约束前的体检：有 NULL 就不能继续。

    ★ 用**错误**而不是 `print` 警告：迁移里打印的东西没人会看，
      而约束加上去时 PG 会自己报 "column contains null values" ——
      那时错误信息离业务很远（说的是列名，不是「哪个机构的题」）。
      在这里抛，能把「有多少条、属于哪个机构」直接说出来。
    """
    Question = apps.get_model("questionbank", "Question")
    orphans = Question.objects.filter(created_by__isnull=True)
    total = orphans.count()
    if not total:
        return

    by_org = list(
        orphans.values_list("org_id")
        .order_by()
        .annotate(__n=models.Count("id"))
        .values_list("org_id", "__n")
    )
    detail = "、".join(f"org={o} 有 {n} 条" for o, n in by_org)
    raise RuntimeError(
        f"还有 {total} 条题目的 created_by 为空（{detail}）。\n"
        f"先跑 `python scripts/migrate_content_to_school_account.py "
        f"--org <机构id> --to-username <学校账户>` 把归属补齐，再执行本迁移。\n"
        f"★ 不在迁移里自动回填：归给谁是业务决策，不该藏在 schema 变更里。"
    )


class Migration(migrations.Migration):

    dependencies = [
        ("questionbank", "0014_fix_sub_questions_default_and_sub12"),
    ]

    operations = [
        migrations.RunPython(
            _assert_no_null_creator,
            migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="question",
            name="created_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="created_questions",
                to="accounts.user",
                verbose_name="创建人",
            ),
        ),
    ]
