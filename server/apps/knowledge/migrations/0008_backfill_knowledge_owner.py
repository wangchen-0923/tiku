# -*- coding: utf-8 -*-
"""回填知识库归属（批次 B · B2）。

★ 这一步**必须**跟着 0007 一起跑：0007 只加了列，如果不回填，
  「按人收窄」一上线，所有历史课程（`created_by IS NULL`）
  会对**所有人**同时消失 —— 包括平台管理员自己，
  教师端组卷时连一个知识点都选不到。这种断崖不报错，只表现为「空的」。

回填口径（2026-11-22 用户定稿 D6「教师账号一开始就是干净的」）：
  现有课程是教材体系（机械基础 / 零件测量），属于全校共用资源
  → 归属平台管理员（`ORG_ADMIN`）、`kind=PUBLIC`、`review_status=APPROVED`。
  教师账号从此从零开始，需要时从公共课程库挂载（复制副本）。

★ 幂等：所有 update 都带 `created_by__isnull=True` / `kind` 未改的条件，
  重复执行不会覆盖后来的人工调整。
"""

from django.db import migrations
from django.utils import timezone


def _admin_for_org(User, org_id):
    """取该机构的平台管理员；没有则退到任意管理员，再退到 id 最小的活跃用户。

    ★ 不能硬编码 admin 的 id：换一台机器、换一个库，id 就不是 1。
      而写死 id 的脚本在别人的库上会「静默什么都没做」。
    """
    qs = User.objects.filter(org_id=org_id, deleted_at__isnull=True)
    for role in ("ORG_ADMIN", "PLATFORM_ADMIN", "SYS_ADMIN", "TEACHER"):
        hit = qs.filter(role=role).order_by("id").first()
        if hit:
            return hit
    return qs.order_by("id").first()


def backfill(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Course = apps.get_model("knowledge", "Course")
    Chapter = apps.get_model("knowledge", "Chapter")
    Task = apps.get_model("knowledge", "Task")
    KnowledgeNode = apps.get_model("knowledge", "KnowledgeNode")
    KnowledgeEntry = apps.get_model("knowledge", "KnowledgeEntry")
    KnowledgeEntryNode = apps.get_model("knowledge", "KnowledgeEntryNode")

    now = timezone.now()

    # ── ① 课程：无归属的历史课程 → 该机构平台的公共课程 ──
    by_org_admin = {}
    for c in Course.objects.filter(deleted_at__isnull=True,
                                   created_by__isnull=True):
        if c.org_id not in by_org_admin:
            by_org_admin[c.org_id] = _admin_for_org(User, c.org_id)
        admin = by_org_admin[c.org_id]
        if admin is None:
            # 连一个用户都没有的库（全新环境）：留空，不阻塞迁移
            continue
        c.created_by_id = admin.id
        c.kind = "PUBLIC"
        c.review_status = "APPROVED"
        c.reviewed_at = now
        c.save(update_fields=["created_by", "kind", "review_status",
                              "reviewed_at"])

    # ── ② 章/任务/知识点：从课程带入（逐课 update，课程只有个位数）──
    #
    # ★ 不用 `update(created_by_id=F("course__created_by_id"))`：
    #   Django 的 `QuerySet.update()` **不允许** F() 跨关联取字段
    #   （`Joined field references are not permitted in this query`）。
    #   按课程循环，2 门课 2 次 update，比 raw SQL 可读。
    for c in Course.objects.filter(deleted_at__isnull=True):
        if c.created_by_id is None:
            continue
        Chapter.objects.filter(course_id=c.id,
                               created_by__isnull=True).update(
            created_by_id=c.created_by_id, kind=c.kind)
        Task.objects.filter(course_id=c.id, created_by__isnull=True).update(
            created_by_id=c.created_by_id, kind=c.kind)
        KnowledgeNode.objects.filter(
            course_id=c.id, created_by__isnull=True).update(
            created_by_id=c.created_by_id, kind=c.kind)

    # ── ③ 知识库条目：沿「条目 → 知识点 → 课程」推归属 ──
    for c in Course.objects.filter(deleted_at__isnull=True):
        if c.created_by_id is None:
            continue
        node_ids = list(KnowledgeNode.objects.filter(
            course_id=c.id).values_list("id", flat=True))
        if not node_ids:
            continue
        # ★ 分批：一条条目可能挂多个知识点，`entry_id__in` 直接摊平
        entry_ids = list(KnowledgeEntryNode.objects.filter(
            node_id__in=node_ids).values_list("entry_id", flat=True))
        for i in range(0, len(entry_ids), 500):
            chunk = entry_ids[i:i + 500]
            KnowledgeEntry.objects.filter(
                id__in=chunk, created_by__isnull=True).update(
                created_by_id=c.created_by_id)

    # ── ④ 兜底：仍无归属的条目按机构归给管理员 ──
    #   实测服务器 1871 条条目的归属字段全是空；其中一部分没挂知识点
    #   （早期从知识点清单导入、尚未建立关联），走这一条兜底。
    for org_id in set(KnowledgeEntry.objects.filter(
            created_by__isnull=True).values_list("org_id", flat=True)):
        if org_id not in by_org_admin:
            by_org_admin[org_id] = _admin_for_org(User, org_id)
        admin = by_org_admin[org_id]
        if admin is None:
            continue
        KnowledgeEntry.objects.filter(
            org_id=org_id, created_by__isnull=True).update(
            created_by_id=admin.id)


def noop(apps, schema_editor):
    """回滚不撤销归属：把 `created_by` 清空等于让数据重新消失一次。"""


class Migration(migrations.Migration):

    dependencies = [
        # ★ 0007 已经带 `swappable_dependency(AUTH_USER_MODEL)`；
        #   这里再写一个 `("accounts", ...)` 会引入不必要的跨 app 依赖，
        #   而且 accounts 的初始迁移编号换过，写死会迁移失败。
        ("knowledge", "0007_chapter_created_by_chapter_kind_course_created_by_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill, noop),
    ]
