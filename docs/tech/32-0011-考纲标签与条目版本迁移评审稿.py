# -*- coding: utf-8 -*-
"""
【评审稿 · 未启用】knowledge / 0011_exam_syllabus_tag_versions.py

评审通过后，复制本文件到 server/apps/knowledge/migrations/0011_exam_syllabus_tag_versions.py，
并同步实施 docs/tech/32-...交互设计.md 中列出的 models.py 变更，再按以下顺序验证：

  1. 测试库演练：python3 manage.py migrate knowledge 0011（务必先连对库，打印 host:port/name）
  2. makemigrations --check 必须零差异（models.py 与本迁移完全一致）
  3. 回填抽查：KnowledgeEntryVersion 数 == KnowledgeEntry 数；origin 全为 PERSONAL
  4. 全量基线：python3 scripts/run_verify_all.py
  5. 重启服务（start.bat --restart），判据 /health/ 的 code_stamp 变化
  6. 真库迁移前额外全量备份一次；回滚用 migrate knowledge 0010

依赖图核验（无环）：
  knowledge 0011 → questionbank 0015 → ... → questionbank 0001 → knowledge 0002 → ... → knowledge 0010
  两条路径在 knowledge 0002 汇合，0011 是后代节点，不成环。

关键约束处理：
  - KnowledgeTag.created_by 由 NOT NULL 改 nullable（C1 放行）。
  - PG 中 NULL 互不相等，直接改 nullable 会让「公共标签」唯一性失效，
    故用 Coalesce(org, 0)/Coalesce(created_by, 0) 表达式唯一约束，替代原 (org, created_by, name)。
  - ★ Django 5.1 的 UniqueConstraint 中 fields 与 expressions 互斥（constraints.py:317），
    不能 fields=[...] 混表达式，必须全部写成表达式（含 F("origin")/F("name")）。已实测构造通过。
  - org 也包 Coalesce：平台级预置考纲 org=NULL，PG 里 NULL 互不相等会让唯一性对它们失效。
  - 新列带 db_default（项目铁律），存量行由数据库层直接填默认值。
  - 条目 v1 快照由 RunPython 生成，幂等可重跑；reverse 用 noop
    （回滚会 drop 新建表，快照随之消失，无需手工清理）。
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models.functions import Coalesce


# —— 回填：为每个存量条目建立 version_no=1 不可变快照 ——
def backfill_entry_versions(apps, schema_editor):
    KnowledgeEntry = apps.get_model("knowledge", "KnowledgeEntry")
    KnowledgeEntryVersion = apps.get_model("knowledge", "KnowledgeEntryVersion")
    alias = schema_editor.connection.alias

    for entry in KnowledgeEntry.objects.using(alias).all().iterator(chunk_size=500):
        content = entry.content or ""
        structure = {
            "definition": "",
            "classification": "",
            "principle": "",
            "explanation": content,
            "application": "",
            "key_points": [],
        }
        # 幂等：v1 若已存在则更新为「原 content」口径，不重复建行。
        # v1 是不可变快照，用户只能在 v2+ 上编辑，因此覆盖 v1 不会抹掉用户改动。
        KnowledgeEntryVersion.objects.using(alias).update_or_create(
            entry_id=entry.pk,
            version_no=1,
            defaults={
                "title": entry.title,
                "structure": structure,
                "content_snapshot": content,
                "change_note": "存量迁移：按原 content 建立首个不可变快照",
                "created_by_id": entry.created_by_id,
            },
        )
        KnowledgeEntry.objects.using(alias).filter(pk=entry.pk).update(
            current_version_no=1,
            structure=structure,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0010_knowledgetag_knowledgenodetag_and_more"),
        ("questionbank", "0015_question_created_by_not_null"),
        ("org", "0009_fix_seat_layout_default"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # ── 1. 标签：created_by 改 nullable（C1），为公共考纲标签 created_by=NULL 让路 ──
        migrations.AlterField(
            model_name="knowledgetag",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="knowledge_tags",
                to=settings.AUTH_USER_MODEL,
                verbose_name="创建人",
            ),
        ),
        # ── 2. 标签：新增来源/血缘/预设字段，带 db_default ──
        migrations.AddField(
            model_name="knowledgetag",
            name="origin",
            field=models.CharField(
                choices=[
                    ("PERSONAL", "个人标签"),
                    ("SYLLABUS_PUBLIC", "考纲预置标签"),
                    ("SYLLABUS_COPY", "考纲副本标签"),
                ],
                db_default="PERSONAL",
                default="PERSONAL",
                max_length=24,
                verbose_name="标签来源",
            ),
        ),
        migrations.AddField(
            model_name="knowledgetag",
            name="copy_from_id",
            field=models.BigIntegerField(
                blank=True,
                null=True,
                verbose_name="副本来源标签ID",
            ),
        ),
        migrations.AddField(
            model_name="knowledgetag",
            name="is_preset",
            field=models.BooleanField(
                db_default=False,
                default=False,
                verbose_name="预设标签",
            ),
        ),
        # ── 3. 唯一约束：旧约束含 created_by，NULL 化后失效，换成 Coalesce 表达式 ──
        migrations.RemoveConstraint(
            model_name="knowledgetag",
            name="uq_knowledge_tag_org_owner_name",
        ),
        migrations.AddConstraint(
            model_name="knowledgetag",
            constraint=models.UniqueConstraint(
                Coalesce("org", models.Value(0)),
                Coalesce("created_by", models.Value(0)),
                models.F("origin"),
                models.F("name"),
                condition=models.Q(("deleted_at__isnull", True)),
                name="uq_kt_org_owner_origin_name",
            ),
        ),
        # ── 4. 考纲实体（一个考纲 = 一个标签，1:1）──
        migrations.CreateModel(
            name="ExamSyllabus",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("deleted_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("name", models.CharField(max_length=100, verbose_name="考纲名称")),
                ("code", models.CharField(blank=True, max_length=80, null=True, verbose_name="预置编码")),
                ("description", models.TextField(blank=True, verbose_name="说明")),
                (
                    "kind",
                    models.CharField(
                        choices=[("PUBLIC_PRESET", "平台预置"), ("PERSONAL_COPY", "个人副本")],
                        db_default="PERSONAL_COPY",
                        default="PERSONAL_COPY",
                        max_length=20,
                        verbose_name="类型",
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[("DRAFT", "草稿"), ("PUBLISHED", "已发布")],
                        db_default="DRAFT",
                        default="DRAFT",
                        max_length=20,
                        verbose_name="状态",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="exam_syllabi",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="创建人",
                    ),
                ),
                (
                    "org",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="exam_syllabi",
                        to="org.org",
                        verbose_name="机构",
                    ),
                ),
                (
                    "source",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="copies",
                        to="knowledge.examsyllabus",
                        verbose_name="副本来源考纲",
                    ),
                ),
                (
                    "tag",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="syllabus",
                        to="knowledge.knowledgetag",
                        verbose_name="绑定标签",
                    ),
                ),
            ],
            options={
                "verbose_name": "考纲",
                "verbose_name_plural": "考纲",
                "db_table": "exam_syllabus",
                "ordering": ["kind", "name", "id"],
            },
        ),
        migrations.AddConstraint(
            model_name="examsyllabus",
            constraint=models.UniqueConstraint(
                fields=("org", "name"),
                condition=models.Q(("deleted_at__isnull", True)),
                name="uq_syllabus_org_name",
            ),
        ),
        migrations.AddIndex(
            model_name="examsyllabus",
            index=models.Index(fields=["org", "kind", "status"], name="idx_syllabus_scope"),
        ),
        # ── 5. 条目不可变版本快照 ──
        migrations.CreateModel(
            name="KnowledgeEntryVersion",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("version_no", models.IntegerField(verbose_name="版本号")),
                ("title", models.CharField(max_length=300, verbose_name="条目标题")),
                ("structure", models.JSONField(default=dict, verbose_name="六段结构")),
                ("content_snapshot", models.TextField(blank=True, verbose_name="纯文本快照")),
                ("embedding", models.JSONField(blank=True, null=True, verbose_name="版本向量")),
                ("change_note", models.CharField(blank=True, max_length=300, verbose_name="变更说明")),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="entry_versions",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="修改人",
                    ),
                ),
                (
                    "entry",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="versions",
                        to="knowledge.knowledgeentry",
                        verbose_name="知识库条目",
                    ),
                ),
            ],
            options={
                "verbose_name": "条目版本快照",
                "verbose_name_plural": "条目版本快照",
                "db_table": "knowledge_entry_version",
                "ordering": ["entry", "-version_no"],
            },
        ),
        migrations.AddConstraint(
            model_name="knowledgeentryversion",
            constraint=models.UniqueConstraint(
                fields=("entry", "version_no"), name="uq_entry_version_no"
            ),
        ),
        migrations.AddIndex(
            model_name="knowledgeentryversion",
            index=models.Index(fields=["entry", "-version_no"], name="idx_entry_ver_latest"),
        ),
        # ── 6. 条目：当前版本 + 结构（双读回落）──
        migrations.AddField(
            model_name="knowledgeentry",
            name="current_version_no",
            field=models.IntegerField(db_default=0, default=0, verbose_name="当前版本号"),
        ),
        migrations.AddField(
            model_name="knowledgeentry",
            name="structure",
            field=models.JSONField(default=dict, verbose_name="六段结构"),
        ),
        # ── 7. 题目 → 条目版本精确引用（锁定快照，依据不漂移）──
        migrations.CreateModel(
            name="QuestionEntryRef",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "section",
                    models.CharField(
                        choices=[
                            ("DEFINITION", "定义"),
                            ("CLASSIFICATION", "分类"),
                            ("PRINCIPLE", "原理"),
                            ("EXPLANATION", "解释"),
                            ("APPLICATION", "应用"),
                            ("KEY_POINTS", "细节要点"),
                        ],
                        db_default="EXPLANATION",
                        default="EXPLANATION",
                        max_length=20,
                        verbose_name="引用段落",
                    ),
                ),
                ("section_index", models.IntegerField(db_default=0, default=0, verbose_name="段内下标")),
                (
                    "weight",
                    models.DecimalField(
                        db_default=1.0,
                        decimal_places=2,
                        default=1.0,
                        max_digits=3,
                        verbose_name="相关性权重",
                    ),
                ),
                (
                    "source",
                    models.CharField(db_default="AI", default="AI", max_length=20, verbose_name="来源"),
                ),
                (
                    "entry_version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="question_refs",
                        to="knowledge.knowledgeentryversion",
                        verbose_name="条目版本",
                    ),
                ),
                (
                    "node",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="knowledge.knowledgenode",
                        verbose_name="知识点",
                    ),
                ),
                (
                    "question",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="entry_refs",
                        to="questionbank.question",
                        verbose_name="题目",
                    ),
                ),
            ],
            options={
                "verbose_name": "题目条目引用",
                "verbose_name_plural": "题目条目引用",
                "db_table": "question_entry_ref",
                "ordering": ["question", "id"],
            },
        ),
        migrations.AddConstraint(
            model_name="questionentryref",
            constraint=models.UniqueConstraint(
                fields=("question", "entry_version", "section", "section_index"),
                name="uq_q_entry_ref",
            ),
        ),
        migrations.AddIndex(
            model_name="questionentryref",
            index=models.Index(fields=["entry_version"], name="idx_qer_version"),
        ),
        migrations.AddIndex(
            model_name="questionentryref",
            index=models.Index(fields=["question"], name="idx_qer_question"),
        ),
        # ── 8. 回填：存量条目 v1 快照（Policy C3：不建 QuestionEntryRef）──
        migrations.RunPython(backfill_entry_versions, migrations.RunPython.noop),
    ]
