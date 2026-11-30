"""批次 B2 第 3 条：把 `owner` 为空的班级归到该机构的平台管理员。

★ 为什么必须回填（不是「留着当历史数据」）：

  `Classroom.owner` 不是审计字段，而是**数据隔离的判据** ——
  `ClassroomListCreateView` 对教师按 `owner=自己` 收窄，
  `AssetTeacherListView` 的班级计数也按 `owner=该教师` 数。

  一个 `owner` 为空的班，于是同时表现为：
    · 教师端：任何人都看不到（合理，但它其实是在职班级）
    · 资产页：任何教师名下都查不到（老师会说「我的班不见了」）
    · 管理员：能看到，但「这班是谁的」永远没有答案
  这三条都不会报错。实测服务器与本机各有一个这样的班
  （`2507数控1`），是批次 B 明确要求回填而当时漏做的一项。

★ 为什么归给平台管理员而不是「第一个教师」：

  平台管理员（ORG_ADMIN）是学校账户，本来就是历史导入数据的归属人；
  随便挑一个教师等于替他认领一个班，而班里有学生、有成绩、
  有答题卡 —— 认错人的代价远大于「先归到学校账户，由管理员移交」。

★ 幂等：只处理 `owner IS NULL` 的行，重复执行是空操作。
  反向迁移**故意留空** —— 回填后无法区分「原来就归管理员」与
  「这次回填的」，硬回滚会误伤。
"""
from django.db import migrations


def _admin_for_org(User, org_id):
    """该机构的平台管理员（ORG_ADMIN），没有就退到系统管理员。"""
    admin = User.objects.filter(
        role="ORG_ADMIN", org_id=org_id, deleted_at__isnull=True,
    ).order_by("id").first()
    if admin is not None:
        return admin
    return User.objects.filter(
        role="PLATFORM_ADMIN", deleted_at__isnull=True).order_by("id").first()


def backfill(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Classroom = apps.get_model("org", "Classroom")

    rows = Classroom.objects.filter(owner__isnull=True, deleted_at__isnull=True)
    total = rows.count()
    if not total:
        return

    fixed = 0
    for org_id in set(rows.values_list("org_id", flat=True)):
        admin = _admin_for_org(User, org_id)
        if admin is None:
            # 全新环境（连一个账号都没有）：留空不阻塞迁移
            continue
        fixed += rows.filter(org_id=org_id).update(owner_id=admin.id)


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("org", "0009_fix_seat_layout_default"),
        ("accounts", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(backfill, noop),
    ]
