# -*- coding: utf-8 -*-
"""预置考纲种子（高考 / 学考）。

为什么单独一个迁移而不是塞进 0011：
  0011 已经在本机库应用过，改已应用的迁移会破坏 django_migrations 一致性。
  新增 0012 属于同一批升级，部署时一起上，不增加服务器切换次数。

★ 预置考纲**初始成员为空**（决策 C2）：这里只建考纲壳 + 共享标签
  （created_by=NULL, origin=SYLLABUS_PUBLIC），具体知识点由教研在考纲页
  勾选。成员写不在这里。

★ 幂等：按 `(org=NULL, kind=PUBLIC_PRESET, code)` 查，已存在就跳过。
★ reverse 删除这两个考纲及其标签（仅限本迁移建的预置壳）。
"""

from django.db import migrations

PRESETS = [
    {"code": "GAOKAO", "name": "高考考纲", "description": "普通高考要求掌握的知识点范围"},
    {"code": "XUEKAO", "name": "学考考纲", "description": "学业水平考试要求掌握的知识点范围"},
]


def seed(apps, schema_editor):
    ExamSyllabus = apps.get_model("knowledge", "ExamSyllabus")
    KnowledgeTag = apps.get_model("knowledge", "KnowledgeTag")
    alias = schema_editor.connection.alias

    for p in PRESETS:
        existing = (
            ExamSyllabus.objects.using(alias)
            .filter(org__isnull=True, kind="PUBLIC_PRESET", code=p["code"])
            .first()
        )
        if existing is not None:
            continue
        tag = KnowledgeTag.objects.using(alias).create(
            org=None, created_by=None,
            name=p["name"], color="", sort_order=0,
            origin="SYLLABUS_PUBLIC", copy_from_id=None, is_preset=True,
        )
        ExamSyllabus.objects.using(alias).create(
            org=None, created_by=None,
            name=p["name"], code=p["code"], description=p["description"],
            kind="PUBLIC_PRESET", status="PUBLISHED", tag=tag,
        )


def unseed(apps, schema_editor):
    ExamSyllabus = apps.get_model("knowledge", "ExamSyllabus")
    KnowledgeTag = apps.get_model("knowledge", "KnowledgeTag")
    alias = schema_editor.connection.alias

    for p in PRESETS:
        s = (
            ExamSyllabus.objects.using(alias)
            .filter(org__isnull=True, kind="PUBLIC_PRESET", code=p["code"])
            .first()
        )
        if s is None:
            continue
        tag_id = s.tag_id
        s.delete()
        KnowledgeTag.objects.using(alias).filter(
            pk=tag_id, origin="SYLLABUS_PUBLIC", is_preset=True,
        ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0011_exam_syllabus_tag_versions"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
