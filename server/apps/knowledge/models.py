"""知识体系 · 数据模型。

层级（职业教育形态）::

    专业 major
     └─ 课程 course           ← 原 subject 字段升级为独立实体
         └─ 章 chapter        ← 「篇」是 chapter 的属性，不独立成层
             └─ 任务 task      ← ★ 组卷的最小粒度；题库只标到这一级
                 └─ 知识点 knowledge_node
                     └─ 知识库条目 knowledge_entry（AI 生题的依据来源）

★ 两个关键约定：
  1. **题库章节号 `X.Y` 的 Y 是任务号，不是节号**。导入必须按
     `(chapter.seq=X, task.seq=Y)` 映射校验，映射不到就进异常清单。
  2. **`code` 是内部稳定标识**（改名不变、可跨机构对齐），
     `name` 是展示名（与纸质教材一致）。两者都存，不允许只存其一。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.common.constants import (
    KB_MIN_ENTRIES,
    KnowledgeEntryStatus,
    KnowledgeEntryType,
    KnowledgeSourceType,
    MajorLevel,
    QuestionStyle,
    GradeBand,
)
from apps.common.managers import OrgScopedManager, SoftDeleteModel
from apps.org.models import CODE_VALIDATOR


# ══════════════════════════════════════════════════════════════
#  4.1 course — 课程
# ══════════════════════════════════════════════════════════════


class CourseStatus(models.TextChoices):
    """课程状态。"""

    ACTIVE = "ACTIVE", "启用"
    ARCHIVED = "ARCHIVED", "归档"


class KnowledgeScope(models.TextChoices):
    """知识库归属域。

    ★★ 为什么课程树需要「域」而不是只有 `org`（2026-11-22，批次 B）：

      在此之前 `Course` 只有 `org` —— 一个机构只有一套课程树，
      全校共用、谁都能改。教师既没有「自己的课程」，
      也没有「公共课程库」这个概念，所以「个人知识库」无从谈起。

      · `PERSONAL` —— 教师自己建的（或从公共库挂载出来的副本）；
      · `PUBLIC`   —— 公共课程库里的源课程，只读，
                      教师挂载时**复制**一份到自己名下（D4 定稿）。

    ★ 与 `QuestionBank.kind` 同构（题库早就分了个人库/公共库，
      知识库一直缺这一层），命名与语义刻意保持一致。
    """

    PERSONAL = "PERSONAL", "个人"
    PUBLIC = "PUBLIC", "公共"


class KnowledgeReviewStatus(models.TextChoices):
    """课程共享审核状态（个人课程 → 公共课程库）。

    ★ 与题库的 `submit_to_public` / `review_public` 同构：
      提交是**复制**（原地不动），审核通过才进公共库。
      `NONE` 是默认值 —— 绝大多数课程从未提交过共享。
    """

    NONE = "NONE", "未提交"
    PENDING = "PENDING", "待审核"
    APPROVED = "APPROVED", "已通过"
    REJECTED = "REJECTED", "已驳回"


class Course(SoftDeleteModel):
    """课程。

    ★ `org` 为空表示**平台模板课程**（可被机构深拷贝）。
    """

    org = models.ForeignKey(
        "org.Org",
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="courses",
        verbose_name=_("机构"),
        help_text=_("为空表示平台模板"),
    )
    major = models.ForeignKey(
        "org.Major",
        on_delete=models.PROTECT,
        null=True, blank=True,
        related_name="courses",
        verbose_name=_("所属专业"),
        help_text=_("K12 场景留空"),
    )
    name = models.CharField(_("课程名"), max_length=200)
    code = models.CharField(
        _("课程编码"), max_length=80, validators=[CODE_VALIDATOR],
        help_text=_("如 JXJC（机械基础）。全部知识点编码以此开头，确定后不要改"),
    )
    grade_band = models.CharField(
        _("学段"), max_length=20, choices=GradeBand.choices,
        default=GradeBand.SECONDARY_VOCATIONAL,
    )
    level = models.CharField(
        _("层次"), max_length=20, choices=MajorLevel.choices,
        default=MajorLevel.SECONDARY,
    )

    textbook = models.JSONField(
        _("教材信息"), default=dict, blank=True,
        help_text=_("{name, publisher, edition, isbn}"),
    )
    total_hours = models.IntegerField(_("总课时"), null=True, blank=True)

    style_config = models.JSONField(
        _("命题风格"), default=dict, blank=True,
        help_text=_("含 context_required 情境规则；见 13 文档"),
    )

    sort_order = models.IntegerField(_("排序"), default=0)
    is_template = models.BooleanField(_("平台模板"), default=False)
    status = models.CharField(
        _("状态"), max_length=20, choices=CourseStatus.choices,
        default=CourseStatus.ACTIVE,
    )

    # ── 归属与共享（批次 B，2026-11-22）──
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True, blank=True,
        related_name="owned_courses",
        verbose_name=_("创建人"),
        help_text=_("课程归属人；为空表示历史数据尚未回填（迁移后应为 0 条）"),
    )
    kind = models.CharField(
        _("归属域"), max_length=20, choices=KnowledgeScope.choices,
        default=KnowledgeScope.PERSONAL,
        db_default=KnowledgeScope.PERSONAL,
        help_text=_("PERSONAL=教师的个人课程；PUBLIC=公共课程库（只读，可供挂载）"),
    )
    review_status = models.CharField(
        _("共享审核"), max_length=20, choices=KnowledgeReviewStatus.choices,
        default=KnowledgeReviewStatus.NONE,
        db_default=KnowledgeReviewStatus.NONE,
        help_text=_("个人课程提交到公共库的审核状态"),
    )
    source_id = models.BigIntegerField(
        _("来源课程"), null=True, blank=True,
        help_text=_("从公共课程库挂载而来时，记源课程 id（用于判重与「检查更新」）"),
    )
    source_name = models.CharField(
        _("来源课程名"), max_length=200, blank=True, default="",
        help_text=_("冗余存源课程名：源课程下架后，挂载副本仍能显示「来自哪门课」"),
    )
    submitted_at = models.DateTimeField(_("提交审核时间"), null=True, blank=True)
    reviewed_at = models.DateTimeField(_("审核时间"), null=True, blank=True)
    review_note = models.CharField(
        _("审核意见"), max_length=500, blank=True, default="",
        help_text=_("驳回理由；通过时留空"),
    )

    # ★ `created_at` / `updated_at` / `deleted_at` 由 `SoftDeleteModel` 提供，
    #   不要在这里重复声明——重复声明会遮蔽基类字段，
    #   并让 `hard_delete()` / `is_deleted` 的行为与字段定义脱节。

    objects = OrgScopedManager()

    class Meta:
        db_table = "course"
        verbose_name = _("课程")
        verbose_name_plural = _("课程")
        constraints = [
            # ★★ 唯一键是 **(org, code, created_by)**，不是 (org, code)。
            #   2026-11-22 批次 B：课程按人归属之后，每位教师都该能拥有
            #   自己的一门「机械基础」。若仍旧全机构唯一，第二个建课的教师
            #   会拿到 400「编码已存在」—— 而他并没有重复建课，
            #   只是别人的课先占了这个编码。
            models.UniqueConstraint(
                models.functions.Coalesce("org_id", models.Value(0)),
                "code",
                "created_by",
                name="uq_course_org_code_owner",
                condition=models.Q(deleted_at__isnull=True),
            )
        ]
        indexes = [
            models.Index(
                fields=["major", "sort_order"], name="idx_course_major",
                condition=models.Q(deleted_at__isnull=True),
            ),
        ]
        ordering = ["sort_order", "id"]

    def __str__(self) -> str:
        return self.name

    # ── 情境规则（★ 职教硬规则）──
    @property
    def context_required(self) -> bool:
        """命题是否必须嵌入真实岗位/企业情境。

        ★ 机械基础的题库**每一题都有真实工业情境**（宝武集团机床床身、
          比亚迪电池外壳冲压、减速器维护…）。AI 生题与改写**必须保留情境**，
          不得去情境化，否则产出与存量题库风格不一致。
        """
        return bool((self.style_config or {}).get("context_required", False))

    @property
    def question_style(self) -> str:
        return (self.style_config or {}).get(
            "question_style", QuestionStyle.TASK_DRIVEN
        )

    # ── 编码生成 ──
    def chapter_code(self, seq: int) -> str:
        return f"{self.code}-C{seq:02d}"

    def task_code(self, chapter_seq: int, task_seq: int) -> str:
        return f"{self.code}-C{chapter_seq:02d}-T{task_seq:02d}"

    def node_code(self, chapter_seq: int, task_seq: int, k_seq: int) -> str:
        return f"{self.code}-C{chapter_seq:02d}-T{task_seq:02d}-K{k_seq:02d}"


# ══════════════════════════════════════════════════════════════
#  4.5 chapter — 章
# ══════════════════════════════════════════════════════════════


class Chapter(SoftDeleteModel):
    """章。

    ★ **「篇」不独立成层**，而是 `part_seq` + `part_name` 两个属性列。
      理由：篇只起分组显示作用（共 3 篇），建成独立实体会让树深一层、
      增加 join 与维护成本，而业务上没有「对篇整体操作」的需求。
    """

    org = models.ForeignKey(
        "org.Org",
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="chapters",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="chapters",
        verbose_name=_("课程"),
    )
    subject = models.CharField(
        _("课程编码"), max_length=20,
        help_text=_("冗余存 course.code，兼容既有查询"),
    )
    grade_band = models.CharField(
        _("学段"), max_length=20, choices=GradeBand.choices,
        default=GradeBand.SECONDARY_VOCATIONAL,
    )

    seq = models.SmallIntegerField(
        _("章号"), help_text=_("对应题库章节号 X.Y 的 X")
    )
    name = models.CharField(_("章名"), max_length=200)

    # ── 「篇」作为属性 ──
    part_seq = models.SmallIntegerField(_("篇号"), null=True, blank=True)
    part_name = models.CharField(_("篇名"), max_length=100, blank=True, default="")

    code = models.CharField(
        _("章编码"), max_length=80, blank=True, default="",
        validators=[CODE_VALIDATOR],
    )
    path = models.CharField(_("物化路径"), max_length=500, blank=True, default="")

    sort_order = models.IntegerField(_("排序"), default=0)
    textbook = models.CharField(_("教材名"), max_length=100, blank=True, default="")
    volume = models.CharField(_("册次"), max_length=50, blank=True, default="")
    is_template = models.BooleanField(_("平台模板"), default=False)
    status = models.CharField(_("状态"), max_length=20, default="ACTIVE")

    # ── 归属（批次 B）★ 冗余跟随课程，见 `apps.knowledge.services` ──
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT,
        null=True, blank=True, related_name="owned_chapters",
        verbose_name=_("创建人"),
    )
    kind = models.CharField(
        _("归属域"), max_length=20, choices=KnowledgeScope.choices,
        default=KnowledgeScope.PERSONAL, db_default=KnowledgeScope.PERSONAL,
    )

    # ★ `created_at` / `updated_at` / `deleted_at` 由 `SoftDeleteModel` 提供，
    #   不要在这里重复声明——重复声明会遮蔽基类字段，
    #   并让 `hard_delete()` / `is_deleted` 的行为与字段定义脱节。

    objects = OrgScopedManager()

    class Meta:
        db_table = "chapter"
        verbose_name = _("章")
        verbose_name_plural = _("章")
        constraints = [
            models.UniqueConstraint(
                "course", "seq", name="uq_chapter_course_seq",
                condition=models.Q(deleted_at__isnull=True),
            ),
            models.UniqueConstraint(
                models.functions.Coalesce("org_id", models.Value(0)),
                "code",
                "created_by",
                name="uq_chapter_org_code_owner",
                condition=models.Q(deleted_at__isnull=True) & ~models.Q(code=""),
            ),
        ]
        indexes = [
            models.Index(
                fields=["org", "course", "part_seq", "sort_order"],
                name="idx_chapter_tree",
            ),
        ]
        ordering = ["course", "seq"]

    def __str__(self) -> str:
        return self.name


# ══════════════════════════════════════════════════════════════
#  4.3 task — 任务
# ══════════════════════════════════════════════════════════════


class Task(SoftDeleteModel):
    """任务。

    ★ **组卷的最小粒度**，也是题目标签的最细粒度（存量题库只标到这一级）。
    """

    org = models.ForeignKey(
        "org.Org",
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="tasks",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="tasks", verbose_name=_("课程")
    )
    chapter = models.ForeignKey(
        Chapter, on_delete=models.CASCADE, related_name="tasks", verbose_name=_("所属章")
    )
    seq = models.SmallIntegerField(
        _("任务号"), help_text=_("对应题库章节号 X.Y 的 Y")
    )
    name = models.CharField(_("任务名"), max_length=200)
    code = models.CharField(
        _("任务编码"), max_length=80, validators=[CODE_VALIDATOR]
    )
    path = models.CharField(_("物化路径"), max_length=500, blank=True, default="")

    objectives = models.JSONField(
        _("教学目标"), default=list, blank=True,
        help_text=_('如 ["了解…", "能…"]'),
    )
    is_practical = models.BooleanField(
        _("是否实训任务"), default=False, help_text=_("职教特有")
    )
    sort_order = models.IntegerField(_("排序"), default=0)
    status = models.CharField(_("状态"), max_length=20, default="ACTIVE")

    # ── 归属（批次 B）★ 冗余跟随课程，见 `apps.knowledge.services` ──
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT,
        null=True, blank=True, related_name="owned_tasks",
        verbose_name=_("创建人"),
    )
    kind = models.CharField(
        _("归属域"), max_length=20, choices=KnowledgeScope.choices,
        default=KnowledgeScope.PERSONAL, db_default=KnowledgeScope.PERSONAL,
    )

    # ★ `created_at` / `updated_at` / `deleted_at` 由 `SoftDeleteModel` 提供，
    #   不要在这里重复声明——重复声明会遮蔽基类字段，
    #   并让 `hard_delete()` / `is_deleted` 的行为与字段定义脱节。

    objects = OrgScopedManager()

    class Meta:
        db_table = "task"
        verbose_name = _("任务")
        verbose_name_plural = _("任务")
        constraints = [
            # ★ 唯一键是 **(chapter, seq)**，不是 (course, seq)。
            #
            #   实测数据：`task.seq`（即题库章节号 `X.Y` 的 Y）**在每章内从 1 重排**——
            #   第1章有 T01–T07，第5章也有 T01–T06。若按 `(course, seq)` 约束，
            #   各章同序号任务会互相覆盖（实测把 23 个任务压成 6 个），
            #   且与「Y = 章内任务号」这个题库约定直接冲突。
            #
            #   本条与 02 文档 DDL 4.3 的写法不同，以**实际数据与用途为准**，
            #   文档已同步更正。
            models.UniqueConstraint(
                "chapter", "seq", name="uq_task_chapter_seq",
                condition=models.Q(deleted_at__isnull=True),
            ),
            models.UniqueConstraint(
                models.functions.Coalesce("org_id", models.Value(0)),
                "code",
                "created_by",
                name="uq_task_org_code_owner",
                condition=models.Q(deleted_at__isnull=True),
            ),
        ]
        indexes = [
            models.Index(fields=["chapter", "seq"], name="idx_task_chapter"),
        ]
        ordering = ["chapter", "seq"]

    def __str__(self) -> str:
        return self.name


# ══════════════════════════════════════════════════════════════
#  4.2 knowledge_node — 知识点
# ══════════════════════════════════════════════════════════════


class KnowledgeNode(SoftDeleteModel):
    """知识点节点。

    ★ `parent_id` **废弃**：原设计用两级父子表达「章 → 节」，
      实际数据里「节」的角色由 `task` 承担。层级改由 `task` 外键表达。
    """

    org = models.ForeignKey(
        "org.Org",
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="knowledge_nodes",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="knowledge_nodes",
        null=True, blank=True, verbose_name=_("课程"),
    )
    subject = models.CharField(
        _("课程编码"), max_length=20, blank=True, default="",
        help_text=_("冗余存 course.code，兼容既有查询"),
    )
    grade_band = models.CharField(
        _("学段"), max_length=20, choices=GradeBand.choices,
        default=GradeBand.SECONDARY_VOCATIONAL,
    )
    task = models.ForeignKey(
        Task,
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="knowledge_nodes",
        verbose_name=_("所属任务"),
    )

    name = models.CharField(_("知识点名"), max_length=200)
    code = models.CharField(
        _("知识点编码"), max_length=80, blank=True, default="",
        validators=[CODE_VALIDATOR],
        help_text=_("分层生成，如 JXJC-C01-T01-K01"),
    )
    path = models.CharField(_("物化路径"), max_length=500, blank=True, default="")
    level = models.SmallIntegerField(_("层级"), default=1)
    sort_order = models.IntegerField(_("排序"), default=0)

    exam_weight = models.DecimalField(
        _("考纲权重"), max_digits=3, decimal_places=2, default=1.0,
        # ★ `9.99` 要写成 `Decimal`，不能是 float。
        #   DRF 会把模型的 `MaxValueValidator` 搬成序列化器的 `max_value`，
        #   而 `DecimalField` 拿到 float 会打警告：
        #     "max_value should be an integer or Decimal instance"
        #   （实测 2026-10-16：每次加载 `KnowledgeNodeSerializer` 都刷一条）。
        validators=[MinValueValidator(0), MaxValueValidator(Decimal("9.99"))],
        help_text=_("学情组卷加权用；建议教研按课时比例填"),
    )
    seq_in_task = models.SmallIntegerField(
        _("教材原始序号"), null=True, blank=True,
        help_text=_("如「1.」，用于教师对照纸质书"),
    )

    is_template = models.BooleanField(_("平台模板"), default=False)
    template_source_id = models.BigIntegerField(_("模板来源"), null=True, blank=True)
    status = models.CharField(_("状态"), max_length=20, default="ACTIVE")

    # ── 归属（批次 B）★ 冗余跟随课程 ──
    #   `KnowledgeNode` 要这一列不只是为了「显示」，而是为了**组卷取数**：
    #   题目挂知识点，组卷按知识点抽题，必须能一条 SQL 把范围限死到
    #   「自己的树」或「公共库」，否则就要 join 三层（node→task→chapter→course）。
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT,
        null=True, blank=True, related_name="owned_knowledge_nodes",
        verbose_name=_("创建人"),
    )
    kind = models.CharField(
        _("归属域"), max_length=20, choices=KnowledgeScope.choices,
        default=KnowledgeScope.PERSONAL, db_default=KnowledgeScope.PERSONAL,
    )
    #: ★ 21 文档任务五：「节点 id 稳定，不删除；废弃用 `deprecated_at`」。
    #:   `status=ARCHIVED` 是「已并入别处」，`deprecated_at` 是「这个考点
    #:   课标已删」——两者语义不同：前者还能查历史，后者不再参与组卷。
    deprecated_at = models.DateTimeField(
        _("废弃时间"), null=True, blank=True,
        help_text=_("非空表示该考点已废弃：不参与组卷与覆盖统计，但保留历史引用"),
    )

    # ★ `created_at` / `updated_at` / `deleted_at` 由 `SoftDeleteModel` 提供，
    #   不要在这里重复声明——重复声明会遮蔽基类字段，
    #   并让 `hard_delete()` / `is_deleted` 的行为与字段定义脱节。

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_node"
        verbose_name = _("知识点")
        verbose_name_plural = _("知识点")
        constraints = [
            models.UniqueConstraint(
                models.functions.Coalesce("org_id", models.Value(0)),
                "code",
                "created_by",
                name="uq_knowledge_node_org_code_owner",
                condition=models.Q(deleted_at__isnull=True) & ~models.Q(code=""),
            ),
        ]
        indexes = [
            models.Index(
                fields=["org", "course", "sort_order"], name="idx_knowledge_node_tree"
            ),
            models.Index(fields=["task", "sort_order"], name="idx_knowledge_node_task"),
            models.Index(fields=["path"], name="idx_knowledge_node_path"),
        ]
        ordering = ["course", "task", "sort_order"]

    def __str__(self) -> str:
        return self.name

    # ── 知识库门禁 ──
    def active_entry_count(self) -> int:
        """该知识点下 ACTIVE 的知识库条目数。★ L1 门禁的判据之一。

        ★★ `entry__deleted_at__isnull=True` **不可省**：
          `knowledge_entry_node` 是纯关联表（没有 `deleted_at`），
          `KnowledgeEntryNode.objects` 因此**不会**排除已软删的条目；
          而 `entry__status=ACTIVE` 只是 join 上的过滤条件，
          Django 不会顺带套用 `KnowledgeEntry.objects` 的默认管理器。
          少了这一句，软删掉的条目会一直算作「有依据」——
          门禁说够、检索却拿不到，AI 会以「无依据」失败而不是
          `KB_INSUFFICIENT`，排查时完全看不出原因。
        """
        return KnowledgeEntryNode.objects.filter(
            node=self,
            entry__status=KnowledgeEntryStatus.ACTIVE,
            entry__deleted_at__isnull=True,
        ).count()

    @property
    def is_kb_sufficient(self) -> bool:
        """知识库是否有参考依据 —— 2026-11-24 起**不再是生成门禁**（D7）。

        ★ 旧口径「≥ KB_MIN_ENTRIES 条才准生成」已取消：条目改六段结构后
          数量不代表质量。这里保留为「至少 1 条」供前端软提示用；
          AI 侧 `check_kb_gate` 恒放行，0 条也只给 warning。
        """
        return self.active_entry_count() > 0


# ══════════════════════════════════════════════════════════════
#  4.9 knowledge_entry — 知识库条目
# ══════════════════════════════════════════════════════════════


class KnowledgeEntry(SoftDeleteModel):
    """知识库条目。

    ★ **AI 生题的依据来源**。召回为空必须拒绝生成。
      实测初稿：110 条（来自知识点清单「核心内容」列，类型 CONCEPT）。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="knowledge_entries",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="knowledge_entries",
        null=True, blank=True, verbose_name=_("课程"),
    )
    chapter = models.ForeignKey(
        Chapter, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="entries", verbose_name=_("所属章"),
    )

    title = models.CharField(_("标题"), max_length=300, blank=True, default="")
    #: ★★ 2026-12-01 P3 收口：**单段正文是唯一事实源**。
    #:   原 `structure`（六段 JSON）物理删除。删前已核过真库：
    #:   3128 条条目的 `structure` 只有 `explanation` 且与 `content` 逐字相同
    #:   （非 explanation 段全为空），删除**零信息损失**；
    #:   版本快照 `KnowledgeEntryVersion.content_snapshot` 同样已存全文。
    content = models.TextField(_("内容"))
    #: 当前不可变版本号。v1 由迁移回填，之后每次编辑生成 v2+。
    current_version_no = models.IntegerField(_("当前版本号"), default=0, db_default=0)
    entry_type = models.CharField(
        _("条目类型"), max_length=20, choices=KnowledgeEntryType.choices,
        default=KnowledgeEntryType.CONCEPT,
    )
    source_type = models.CharField(
        _("来源类型"), max_length=20, choices=KnowledgeSourceType.choices,
        default=KnowledgeSourceType.TEACHER_INPUT,
    )
    source_ref = models.CharField(
        _("来源引用"), max_length=300, blank=True, default="",
        help_text=_("如教材页码、文档名；供引证与追溯"),
    )

    # ── 向量检索 ──
    embedding = models.JSONField(
        _("向量"), null=True, blank=True,
        help_text=_("pgvector 列；迁移时改为 vector 类型"),
    )
    embedding_model = models.CharField(_("向量模型"), max_length=100, blank=True, default="")

    status = models.CharField(
        _("状态"), max_length=20, choices=KnowledgeEntryStatus.choices,
        default=KnowledgeEntryStatus.ACTIVE,
    )
    #: 被 AI 生成**引用**（申报为某道题的依据）的次数。
    #:
    #: ★★ 与 `adopted_count` 是两件事，别混：
    #:   `cited_count`  = 「生成时被引用」 → 度量**引用率**
    #:   `adopted_count`= 「引用后题目通过审核」 → 度量**依据质量**
    #: 只有一个计数时语义是糊的：条目被引用很多但一道题都没过审，
    #: 「利用率」照样 100%，而事实是这条依据写得很含糊。
    #: 写入点只有一处：`generation.py` 落库成功后按**题目自报的**条目 id +1。
    cited_count = models.IntegerField(_("被 AI 引用次数"), default=0)
    #: 被 AI 生成采纳的次数（健康度「采纳率」用）
    adopted_count = models.IntegerField(_("被采纳次数"), default=0)

    # ── 独立知识库（P0 加法；R22/R37/R54/R67）──
    #: 可见范围：ORG / PERSONAL。知识卡取所有来源块文档的最严格值。
    visibility = models.CharField(
        _("可见范围"), max_length=10, default="ORG", db_default="ORG",
    )
    #: DERIVED（按来源推导，随文档切换级联）/ MANUAL（老师手改，不被级联）
    visibility_source = models.CharField(
        _("可见范围来源"), max_length=16, default="DERIVED", db_default="DERIVED",
    )
    #: 候选幂等三元组（document, origin_batch_ref, origin_candidate_seq）的持久化位置。
    #: 手工录入的条目两字段留空/为 NULL，不参与唯一约束。
    origin_batch_ref = models.CharField(
        _("来源批次标识"), max_length=100, default="", db_default="",
    )
    origin_candidate_seq = models.IntegerField(
        _("来源候选序号"), null=True, blank=True,
    )
    #: 主来源展示字段（SET_NULL, null，不参与校验）；真正的多块依据走 KnowledgeEntryBlockRef。
    document = models.ForeignKey(
        "KnowledgeDocument", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="entries", verbose_name=_("来源资料"),
    )
    source_block = models.ForeignKey(
        "KnowledgeSourceBlock", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("主来源原文块"),
    )

    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("创建人"),
    )
    # ★ `created_at` / `updated_at` / `deleted_at` 由 `SoftDeleteModel` 提供，
    #   不要在这里重复声明——重复声明会遮蔽基类字段，
    #   并让 `hard_delete()` / `is_deleted` 的行为与字段定义脱节。

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_entry"
        verbose_name = _("知识库条目")
        verbose_name_plural = _("知识库条目")
        indexes = [
            models.Index(
                fields=["org", "entry_type", "status"], name="idx_kb_entry_org_type"
            ),
            models.Index(fields=["chapter", "status"], name="idx_kb_entry_chapter"),
        ]
        constraints = [
            # R67：三元组必须全进 fields——两字段写法下同 batch 第二条候选即撞键。
            # 部分条件排除手工条目（origin_candidate_seq 为 NULL）。
            models.UniqueConstraint(
                fields=["document", "origin_batch_ref", "origin_candidate_seq"],
                condition=Q(origin_candidate_seq__isnull=False),
                name="uq_entry_candidate",
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.title or self.content[:40]


# ══════════════════════════════════════════════════════════════
#  4.10 knowledge_entry_node — 条目与知识点映射
# ══════════════════════════════════════════════════════════════


class KnowledgeEntryNode(models.Model):
    """知识库条目 ↔ 知识点映射。

    ★ 按 DDL 4.10 实现：带 `weight`（检索排序用）与 `source`（AI/教师标注）。
      早期版本误用 `is_primary` 且漏了 `org`，与 DDL 不符，已更正。

    ★ 关系名说明：本表两条外键都用 `related_name="entry_links"` / `"node_links"`，
      避免与 `KnowledgeEntry.chapter` 的 `entries` 关系名冲突
      （`KnowledgeNode.entries` 已在别处用于查条目）。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+", verbose_name=_("机构")
    )
    entry = models.ForeignKey(
        KnowledgeEntry, on_delete=models.CASCADE, related_name="entry_links",
        verbose_name=_("条目"),
    )
    node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE, related_name="entry_links",
        db_column="knowledge_node_id",
        verbose_name=_("知识点"),
    )
    weight = models.DecimalField(
        _("相关性权重"), max_digits=3, decimal_places=2, default=1.0,
        help_text=_("检索排序用"),
    )
    source = models.CharField(
        _("标注来源"), max_length=20, default="TEACHER",
        choices=[("AI", "AI 标注"), ("TEACHER", "教师标注")],
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_entry_node"
        verbose_name = _("条目知识点映射")
        verbose_name_plural = _("条目知识点映射")
        constraints = [
            models.UniqueConstraint(
                "entry", "node", name="uq_kb_entry_node",
            ),
        ]
        indexes = [
            models.Index(
                fields=["node", "-weight"], name="idx_kb_entry_node_node"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.entry_id}↔{self.node_id}"


# ══════════════════════════════════════════════════════════════
#  4.4 knowledge_edge — 知识点关系
# ══════════════════════════════════════════════════════════════


class KnowledgeRelation(models.TextChoices):
    """知识点关系类型。"""

    PREREQUISITE = "PREREQUISITE", "前置知识"
    RELATED = "RELATED", "相关"
    CONTAINS = "CONTAINS", "包含"


class KnowledgeEdge(models.Model):
    """知识点关系。

    ★ `PREREQUISITE` 必须**无环**。校验在应用层做（`apps.knowledge.services`），
      并由每日定时任务检测——**发现环只告警，不自动修复**，
      因为自动修复可能删掉正确的边。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+", verbose_name=_("机构")
    )
    from_node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE, related_name="edges_from",
        verbose_name=_("起点"),
    )
    to_node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE, related_name="edges_to",
        verbose_name=_("终点"),
    )
    relation = models.CharField(
        _("关系"), max_length=20, choices=KnowledgeRelation.choices
    )
    weight = models.DecimalField(_("权重"), max_digits=3, decimal_places=2, default=1.0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_edge"
        verbose_name = _("知识点关系")
        verbose_name_plural = _("知识点关系")
        constraints = [
            models.UniqueConstraint(
                "from_node", "to_node", "relation", name="uq_knowledge_edge"
            ),
            # ★ 自环无意义，库层拦掉
            models.CheckConstraint(
                condition=~models.Q(from_node=models.F("to_node")),
                name="ck_knowledge_edge_no_self_loop",
            ),
        ]
        indexes = [
            models.Index(
                fields=["to_node", "relation"], name="idx_knowledge_edge_to"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.from_node_id}-{self.relation}->{self.to_node_id}"


# ══════════════════════════════════════════════════════════════
#  4.7 task_knowledge — 任务与知识点映射
# ══════════════════════════════════════════════════════════════


class TaskKnowledge(models.Model):
    """任务与知识点映射（多对多）。

    ★ **为什么必须有这张表**：知识点按名称去重后，**一个知识点可能被多个
      任务关联**（实测 106 行中 64 处是同名跨任务复用）。
      而 `knowledge_node.task` 是单值外键，表达不了多任务关系。

    ★ 使用约定：
      - `knowledge_node.task` = **主任务**（首次出现位置），用于展示与默认查询
      - `task_knowledge`     = **完整的多任务关系**，
        **组卷按知识点抽题与学情聚合时必须用它**，不能只看 `knowledge_node.task`
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+", verbose_name=_("机构")
    )
    task = models.ForeignKey(
        Task, on_delete=models.CASCADE, related_name="knowledge_links",
        verbose_name=_("任务"),
    )
    knowledge_node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE, related_name="task_links",
        verbose_name=_("知识点"),
    )
    seq_in_task = models.SmallIntegerField(
        _("任务内序号"), null=True, blank=True,
        help_text=_("该知识点在此任务下的教材原始序号，用于与纸质教材对照"),
    )
    is_primary = models.BooleanField(
        _("主归属任务"), default=False,
        help_text=_("该任务是此知识点的主归属"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "task_knowledge"
        verbose_name = _("任务知识点映射")
        verbose_name_plural = _("任务知识点映射")
        constraints = [
            models.UniqueConstraint(
                "task", "knowledge_node", name="uq_task_knowledge"
            ),
            # 一个知识点只能有一个主归属任务
            models.UniqueConstraint(
                "knowledge_node", name="uq_task_knowledge_primary",
                condition=models.Q(is_primary=True),
            ),
        ]
        indexes = [
            models.Index(
                fields=["knowledge_node"], name="idx_task_knowledge_node"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.task_id}↔{self.knowledge_node_id}"


# ══════════════════════════════════════════════════════════════
#  4.8 chapter_knowledge — 章与知识点映射
# ══════════════════════════════════════════════════════════════


class ChapterKnowledge(models.Model):
    """章与知识点映射（多对多）。

    ★ 用于**跨任务合并**的场景：按章统计覆盖率、按章组卷时，
      需要章维度的知识点全集，而不是逐任务累加。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+", verbose_name=_("机构")
    )
    chapter = models.ForeignKey(
        Chapter, on_delete=models.CASCADE, related_name="knowledge_links",
        verbose_name=_("章"),
    )
    knowledge_node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE, related_name="chapter_links",
        verbose_name=_("知识点"),
    )
    is_primary = models.BooleanField(
        _("主覆盖"), default=False,
        help_text=_("该章主覆盖的知识点"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "chapter_knowledge"
        verbose_name = _("章知识点映射")
        verbose_name_plural = _("章知识点映射")
        constraints = [
            models.UniqueConstraint(
                "chapter", "knowledge_node", name="uq_chapter_knowledge"
            ),
        ]
        indexes = [
            models.Index(
                fields=["knowledge_node"], name="idx_chapter_knowledge_node"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.chapter_id}↔{self.knowledge_node_id}"


# ══════════════════════════════════════════════════════════════
#  4.11 knowledge_alias — 知识点别名（21 文档任务五）
# ══════════════════════════════════════════════════════════════


class KnowledgeAliasSource(models.TextChoices):
    """别名来源。"""

    MANUAL = "MANUAL", "教师录入"
    IMPORT = "IMPORT", "导入"
    MERGE = "MERGE", "合并时自动生成"


class KnowledgeAlias(models.Model):
    """知识点的别名 / 同义词 / 错写。

    ★★ 为什么别名要单独建表，而不是塞进 `KnowledgeNode.name`：

      「带传动」与「皮带传动」是同一个考点，但教材、试卷、导入文件里
      三种写法都有。如果把别名当节名放进树里，树会长出一堆重复节点，
      而组卷按节点抽题会各抽一半——覆盖率永远上不去。

    ★ 解析规则（`KnowledgeAliasService.resolve`）：
      先精确匹配 `name`，再匹配 `alias_normalized`。
      两者都命中不同节点时**不猜**：返回冲突，由教师裁决。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+",
        verbose_name=_("机构"), null=True, blank=True,
    )
    node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE, related_name="aliases",
        verbose_name=_("知识点"),
    )
    alias = models.CharField(_("别名"), max_length=200)
    #: 归一化后的检索键（去空格、全角转半角、去「的/与」等虚词）
    alias_normalized = models.CharField(
        _("归一化别名"), max_length=200, db_index=True)
    source = models.CharField(
        _("来源"), max_length=20, choices=KnowledgeAliasSource.choices,
        default=KnowledgeAliasSource.MANUAL,
    )
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("创建人"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_alias"
        verbose_name = _("知识点别名")
        verbose_name_plural = _("知识点别名")
        constraints = [
            models.UniqueConstraint(
                "node", "alias_normalized", name="uq_knowledge_alias"),
        ]
        indexes = [
            models.Index(fields=["org", "alias_normalized"],
                         name="idx_knowledge_alias_lookup"),
        ]

    def __str__(self) -> str:
        return f"{self.alias} → {self.node_id}"


# ══════════════════════════════════════════════════════════════
#  4.12 knowledge_merge_log — 合并日志（可回滚）
# ══════════════════════════════════════════════════════════════


class KnowledgeMergeLog(models.Model):
    """知识点合并日志。

    ★★ 为什么必须能回滚：

      合并只改引用、不物理删除——但「改引用」本身也是破坏性的：
      一旦把「带传动」并进「摩擦轮传动」，覆盖统计立刻变了。
      如果合错了而无法反向恢复，老师只能手工重建 1944 条关联。

    ★ `detail` 存**可反向执行的快照**（迁移了哪些关联、丢弃了哪些重复），
      而不是只存计数。回滚靠它重放，不靠猜。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+",
        verbose_name=_("机构"), null=True, blank=True,
    )
    source_node_id = models.BigIntegerField(_("源知识点 id"))
    target_node_id = models.BigIntegerField(_("目标知识点 id"))
    source_name = models.CharField(_("源知识点名"), max_length=200, blank=True,
                                   default="")
    target_name = models.CharField(_("目标知识点名"), max_length=200, blank=True,
                                   default="")
    #: 各项迁移计数（`question_links_moved` 等）
    counts = models.JSONField(_("迁移计数"), default=dict, blank=True)
    #: 可重放的明细快照（见类注释）
    detail = models.JSONField(_("明细快照"), default=dict, blank=True)

    operator = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("操作人"),
    )
    reason = models.CharField(_("原因"), max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    rolled_back_at = models.DateTimeField(_("回滚时间"), null=True, blank=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_merge_log"
        verbose_name = _("知识点合并日志")
        verbose_name_plural = _("知识点合并日志")
        indexes = [
            models.Index(fields=["org", "-created_at"],
                         name="idx_knowledge_merge_org"),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"merge {self.source_node_id}→{self.target_node_id}"


# ══════════════════════════════════════════════════════════════
#  4.13 knowledge_tag — 知识点个性标签（批次 C · 第 4 条）
# ══════════════════════════════════════════════════════════════


class KnowledgeTag(SoftDeleteModel):
    """教师**自己**的知识点标签（「重点」「易错」「实训必考」…）。

    ★★ 为什么这是新模型，而不是复用 `KnowledgeAlias`：

      `KnowledgeAlias` 解决的是「同一个考点有多个名字」（带传动 / 皮带传动）
      —— 它的语义是**收敛**：把不同写法归到同一个节点，命中不同节点时要报冲突
      让老师裁决。标签的语义是**分组**：一个节点可以同时是「重点」和「易错」，
      一个标签也可以横跨多个章、多个任务，甚至跨课程。两者方向相反。

    ★★ 为什么标签**必须**按人归属，而不是机构共享：

      标签是教研口味，不是教材事实。甲老师把「公差配合」标成「必考」，
      乙老师认为它只是「了解」—— 如果共享，乙老师的组卷范围会被甲老师
      的口味悄悄改变，而界面上看不出来源。所以 `created_by` 是**硬边界**。

    ★ 归属带来一个真实边界（必须写进界面，不能装作没有）：
      标签挂在**你的**知识节点上。公共题库里那些题挂在**来源机构**的树上，
      你的标签覆盖不到它们 —— 所以「按标签出题」只对「自己建的题 +
      自己下载的题」生效。做成看起来全能、实际只覆盖一半，
      比不做更糟（老师会以为题库缺题）。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="knowledge_tags",
        null=True, blank=True, verbose_name=_("机构"),
    )
    #: ★ `PROTECT` 而非 `CASCADE`：账号被误删时标签跟着消失，
    #:   会让「按标签组过的卷子」失去可解释性，也没法回溯是谁的口味。
    #: ★ nullable：平台预置考纲标签 `created_by=NULL`（不属于任何老师），
    #:   服务端据此强制其只读（见 tags.py 的三道闸）。
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT,
        related_name="knowledge_tags", verbose_name=_("创建人"),
        null=True, blank=True,
    )
    name = models.CharField(_("标签名"), max_length=50)
    #: 展示色（`#RRGGBB`）。空串 = 用界面默认色。
    #: ★ 不让前端自己按名字哈希取色：同一批标签在不同页面颜色不同，
    #:   老师会以为是两个不同的标签。
    color = models.CharField(_("颜色"), max_length=20, blank=True, default="")
    sort_order = models.IntegerField(_("排序"), default=0)
    #: 标签来源：个人手打 / 考纲预置（平台维护、只读）/ 考纲个人副本。
    origin = models.CharField(
        _("标签来源"), max_length=24,
        choices=[
            ("PERSONAL", "个人标签"),
            ("SYLLABUS_PUBLIC", "考纲预置标签"),
            ("SYLLABUS_COPY", "考纲副本标签"),
        ],
        default="PERSONAL", db_default="PERSONAL",
    )
    #: 副本标签的血缘：指向被复制的预置标签 id。预置/个人标签为 NULL。
    copy_from_id = models.BigIntegerField(_("副本来源标签ID"), null=True, blank=True)
    #: 是否为预设标签（考纲模板标签）。
    is_preset = models.BooleanField(_("预设标签"), default=False, db_default=False)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_tag"
        verbose_name = _("知识点标签")
        verbose_name_plural = _("知识点标签")
        constraints = [
            # ★ 唯一性按「机构 + 人 + 来源 + 名字」：副本与预置同名也不冲突，
            #   同一人不同来源下可以有同名标签（组卷按具体 tag_id 解析，口径清晰）。
            # ★★ PG 里 NULL 互不相等，created_by/org 为 NULL 时原 fields 约束失效：
            #    故全部写成表达式并用 Coalesce 兜底，且 Django 5.1 规定
            #    UniqueConstraint 的 fields 与表达式互斥，不能混用。
            models.UniqueConstraint(
                Coalesce("org", models.Value(0)),
                Coalesce("created_by", models.Value(0)),
                models.F("origin"),
                models.F("name"),
                condition=models.Q(deleted_at__isnull=True),
                name="uq_kt_org_owner_origin_name",
            ),
        ]
        ordering = ["sort_order", "id"]
        indexes = [
            models.Index(fields=["org", "created_by"],
                         name="idx_knowledge_tag_owner"),
        ]

    def __str__(self) -> str:
        return self.name


class KnowledgeNodeTag(models.Model):
    """知识点 ↔ 标签（多对多，带机构冗余）。"""

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+",
        null=True, blank=True, verbose_name=_("机构"),
    )
    node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE, related_name="tag_links",
        verbose_name=_("知识点"),
    )
    tag = models.ForeignKey(
        KnowledgeTag, on_delete=models.CASCADE, related_name="node_links",
        verbose_name=_("标签"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_node_tag"
        verbose_name = _("知识点标签关联")
        verbose_name_plural = _("知识点标签关联")
        constraints = [
            models.UniqueConstraint(
                fields=["node", "tag"], name="uq_knowledge_node_tag",
            ),
        ]
        indexes = [
            models.Index(fields=["tag", "node"], name="idx_knt_tag_node"),
            models.Index(fields=["node"], name="idx_knt_node"),
        ]

    def __str__(self) -> str:
        return f"{self.node_id}·{self.tag_id}"


# ══════════════════════════════════════════════════════════════
#  4.15 考纲（一个考纲 = 一个标签，1:1）
# ══════════════════════════════════════════════════════════════


class SyllabusKind(models.TextChoices):
    PUBLIC_PRESET = "PUBLIC_PRESET", "平台预置"
    PERSONAL_COPY = "PERSONAL_COPY", "个人副本"


class SyllabusStatus(models.TextChoices):
    DRAFT = "DRAFT", "草稿"
    PUBLISHED = "PUBLISHED", "已发布"


class ExamSyllabus(SoftDeleteModel):
    """考纲 = 一份知识点名单（成员写入 KnowledgeNodeTag），与 KnowledgeTag 1:1。

    ★ 一个考纲对应一个标签对象：平台预置考纲的 tag 是共享标签（created_by=NULL），
      个人复制后生成独立 tag（origin=SYLLABUS_COPY，带 copy_from_id 血缘），
      两份考纲的成员清单互不影响；组卷按选中的具体 tag_id 解析，口径清晰。

    ★ 考纲标签在知识点页只读：服务端强制（见 tags.py 三道闸），只能经考纲页改。
    """

    name = models.CharField(_("考纲名称"), max_length=100)
    code = models.CharField(_("预置编码"), max_length=80, null=True, blank=True)
    description = models.TextField(_("说明"), blank=True)
    kind = models.CharField(
        _("类型"), max_length=20,
        choices=SyllabusKind.choices,
        default=SyllabusKind.PERSONAL_COPY,
        db_default=SyllabusKind.PERSONAL_COPY.value,
    )
    status = models.CharField(
        _("状态"), max_length=20,
        choices=SyllabusStatus.choices,
        default=SyllabusStatus.DRAFT,
        db_default=SyllabusStatus.DRAFT.value,
    )
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT,
        related_name="exam_syllabi", verbose_name=_("创建人"),
        null=True, blank=True,
    )
    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="exam_syllabi", verbose_name=_("机构"),
        null=True, blank=True,
    )
    source = models.ForeignKey(
        "self", on_delete=models.SET_NULL,
        related_name="copies", verbose_name=_("副本来源考纲"),
        null=True, blank=True,
    )
    tag = models.OneToOneField(
        KnowledgeTag, on_delete=models.PROTECT,
        related_name="syllabus", verbose_name=_("绑定标签"),
    )

    objects = OrgScopedManager()

    class Meta:
        db_table = "exam_syllabus"
        verbose_name = _("考纲")
        verbose_name_plural = _("考纲")
        ordering = ["kind", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=("org", "name"),
                condition=models.Q(deleted_at__isnull=True),
                name="uq_syllabus_org_name",
            ),
        ]
        indexes = [
            models.Index(fields=["org", "kind", "status"], name="idx_syllabus_scope"),
        ]

    def __str__(self) -> str:
        return self.name


# ══════════════════════════════════════════════════════════════
#  4.16 条目不可变版本快照（编辑生成 v2+，题目引用锁版本）
# ══════════════════════════════════════════════════════════════


class KnowledgeEntryVersion(models.Model):
    """知识库条目的不可变版本快照。

    ★ 一旦写入不再修改：题目经 QuestionEntryRef 指向具体版本，
      条目改版生成 v2+ 时，老题仍指向 v1，依据不漂移。
    """

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    version_no = models.IntegerField(_("版本号"))
    title = models.CharField(_("条目标题"), max_length=300)
    #: ★ 2026-12-01：`structure` 已删（单段正文）。版本正文看 `content_snapshot`，
    #:   这才是不可变快照的**唯一**事实源；`structure` 当年只是它的结构化重复。
    content_snapshot = models.TextField(_("纯文本快照"), blank=True)
    #: ★ 2026-12-06（方案 51 §2.3）：出处区间快照。卡改版后老题仍锁旧版，
    #:   出处不能跟着新表漂移，所以和正文一起冻结在这里。
    #:   形状：[{document_id, start, end, heading_path, quote, primary}]
    source_spans = models.JSONField(_("出处区间快照"), default=list, blank=True)
    embedding = models.JSONField(_("版本向量"), null=True, blank=True)
    change_note = models.CharField(_("变更说明"), max_length=300, blank=True)
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL,
        related_name="entry_versions", verbose_name=_("修改人"),
        null=True, blank=True,
    )
    entry = models.ForeignKey(
        KnowledgeEntry, on_delete=models.CASCADE,
        related_name="versions", verbose_name=_("知识库条目"),
    )

    class Meta:
        db_table = "knowledge_entry_version"
        verbose_name = _("条目版本快照")
        verbose_name_plural = _("条目版本快照")
        ordering = ["entry", "-version_no"]
        constraints = [
            models.UniqueConstraint(fields=("entry", "version_no"), name="uq_entry_version_no"),
        ]
        indexes = [
            models.Index(fields=["entry", "-version_no"], name="idx_entry_ver_latest"),
        ]

    def __str__(self) -> str:
        return f"{self.entry_id}·v{self.version_no}"


# ══════════════════════════════════════════════════════════════
#  4.17 题目 → 条目版本精确引用（锁定快照 + 定位到段）
# ══════════════════════════════════════════════════════════════


class QuestionEntryRef(models.Model):
    """一道题引用某个**条目版本**（版本即快照，不再细分到段）。

    ★ 2026-12-01：`section` / `section_index` 已删。知识卡在 P3 收口为
      **单段正文**（`KnowledgeEntry.structure` 六段同步下线），引用定位到
      「哪一版」就够——再分段只会在单段卡上恒为 EXPLANATION/0，
      是个永远不变、却要每个写入点都记得传的字段。
    ★ on_delete=PROTECT：版本被题目引用时不可删除，保证历史题目依据可追溯。
    """

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    weight = models.DecimalField(
        _("相关性权重"), max_digits=3, decimal_places=2,
        default=Decimal("1.0"), db_default=Decimal("1.0"),
    )
    source = models.CharField(_("来源"), max_length=20, default="AI", db_default="AI")
    entry_version = models.ForeignKey(
        KnowledgeEntryVersion, on_delete=models.PROTECT,
        related_name="question_refs", verbose_name=_("条目版本"),
    )
    node = models.ForeignKey(
        KnowledgeNode, on_delete=models.SET_NULL,
        related_name="+", verbose_name=_("知识点"),
        null=True, blank=True,
    )
    question = models.ForeignKey(
        "questionbank.Question", on_delete=models.CASCADE,
        related_name="entry_refs", verbose_name=_("题目"),
    )

    # ── 独立知识库引用生命周期（P0 加法；R38/R56/R69）──
    #: 本地冗余字段，恒等于 entry_version.entry；供 uq_current_ref 使用
    #: （Django 唯一约束的 fields 不接受跨关系路径）。save() 校验一致。
    entry = models.ForeignKey(
        KnowledgeEntry, on_delete=models.PROTECT,
        related_name="question_refs", verbose_name=_("知识卡"),
        null=True, blank=True,
    )
    #: 同一 (question, entry) 仅最新 ref 为 True；cited_count 只统计此为真者。
    is_current = models.BooleanField(_("是否当前引用"), default=True, db_default=True)

    class Meta:
        db_table = "question_entry_ref"
        verbose_name = _("题目条目引用")
        verbose_name_plural = _("题目条目引用")
        ordering = ["question", "id"]
        constraints = [
            # ★ 单段后同一题对同一版本只应有 1 条引用（原 4 字段键的最后
            #   两段恒为 EXPLANATION/0，等价于这两字段）。
            models.UniqueConstraint(
                fields=("question", "entry_version"),
                name="uq_q_entry_ref",
            ),
            # R56：数据库兜底"同一 (question, entry) 最多一条 is_current=True"。
            models.UniqueConstraint(
                fields=["question", "entry"], condition=Q(is_current=True),
                name="uq_current_ref",
            ),
        ]
        indexes = [
            models.Index(fields=["entry_version"], name="idx_qer_version"),
            models.Index(fields=["question"], name="idx_qer_question"),
        ]

    def __str__(self) -> str:
        return f"Q{self.question_id}·v{self.entry_version.version_no}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """R69：entry 必须等于 entry_version.entry，且创建后不可单独改。"""
        if self.entry_version_id and self.entry_id is None:
            self.entry_id = self.entry_version.entry_id
        elif self.entry_version_id and self.entry_id != self.entry_version.entry_id:
            from django.core.exceptions import ValidationError

            raise ValidationError(
                "QuestionEntryRef.entry 必须等于 entry_version.entry，禁止单独修改"
            )
        super().save(*args, **kwargs)


# ══════════════════════════════════════════════════════════════
#  4.18 独立知识库板块（P0 新建，v6.1a 冻结基线）
#
#  ★ 三层链路：KnowledgeDocument（资料）→ KnowledgeSourceBlock（原文块）
#    → KnowledgeEntry（知识卡，多块 M2M）→ QuestionEntryRef（引用版本）
#      → QuestionEvidenceRef（逐条引文证据）
#
#  ★ 2026-12-01 P0 收口完成：`KnowledgeEntry.structure` /
#    `KnowledgeEntryVersion.structure` / `QuestionEntryRef.section` /
#    `section_index` 全部物理删除（单段正文 + 引用只锁版本）。
#    删前核过真库：六段只有 explanation = content（零信息损失）；
#    引用段恒为 EXPLANATION/0，去掉后定位精度不变。
# ══════════════════════════════════════════════════════════════


class DocumentParseStatus(models.TextChoices):
    """资料抽取/解析状态（R58：进行态与失败态分开）。"""

    PENDING = "PENDING", "待抽取"
    EXTRACTING = "EXTRACTING", "抽取中"
    EXTRACTED = "EXTRACTED", "已抽取"
    PARSING = "PARSING", "解析中"
    PARSED = "PARSED", "已解析"
    EXTRACT_FAILED = "EXTRACT_FAILED", "抽取失败"
    PARSE_FAILED = "PARSE_FAILED", "解析失败"
    RETRYING = "RETRYING", "重试中"
    CANCELED = "CANCELED", "已取消"


class DocumentNormalizeStatus(models.TextChoices):
    """切块前的 AI 原文整理状态（2026-12-05）。

    ★ 与 `parse_status` 分开：整理失败时资料还没有可切块的干净文本，
      不能复用 EXTRACT_FAILED（那表示文件本身抽不出来）。
    """

    PENDING = "PENDING", "待整理"
    RUNNING = "RUNNING", "整理中"
    DONE = "DONE", "已整理"
    FAILED = "FAILED", "整理失败"
    SKIPPED = "SKIPPED", "无需整理"


class KnowledgeAssetVisibility(models.TextChoices):
    """资料可见范围（R22）。"""

    ORG = "ORG", "机构可见"
    PERSONAL = "PERSONAL", "仅创建人可见"


class KnowledgeDocument(SoftDeleteModel):
    """上传的教材/资料本体。

    ★ 证据链起点：原文块、知识卡、题目引文都可回溯到这份资料。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_documents", verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE, related_name="documents",
        null=True, blank=True, verbose_name=_("课程"),
    )
    title = models.CharField(_("资料标题"), max_length=200)
    asset = models.ForeignKey(
        "media.Asset", on_delete=models.PROTECT,
        related_name="knowledge_documents", verbose_name=_("媒体资产"),
    )
    source_filename = models.CharField(_("原始文件名"), max_length=255, default="")
    page_count = models.IntegerField(_("页数"), default=0, db_default=0)
    char_count = models.IntegerField(_("字数"), default=0, db_default=0)

    parse_status = models.CharField(
        _("解析状态"), max_length=20, default="PENDING", db_default="PENDING",
        choices=DocumentParseStatus.choices,
    )
    needs_ocr = models.BooleanField(_("是否需要 OCR"), default=False, db_default=False)
    ocr_page_numbers = models.JSONField(_("需 OCR 的页码"), default=list)
    current_revision = models.IntegerField(
        _("当前修订号"), default=1, db_default=1,
    )  # R10：整份重建时 +1

    visibility = models.CharField(
        _("可见范围"), max_length=10, default="ORG", db_default="ORG",
        choices=KnowledgeAssetVisibility.choices,
    )
    commit_batch_count = models.IntegerField(
        _("提交批次数"), default=0, db_default=0,
    )  # R59：一次成功 commit 请求 +1（成本核算）
    commit_entry_count = models.IntegerField(
        _("入库候选数"), default=0, db_default=0,
    )  # R59：成功入库的不同候选数（判据 1 依据）
    full_text_sha256 = models.CharField(
        _("全文内容哈希"), max_length=64, default="", db_default="",
    )  # R60：首次 extract 的 EXTRACTED 时即写入，reextract 重算
    full_text = models.TextField(_("抽取全文"), default="")
    #: AI 整理后的 Markdown 正文；切块只读这一份，`full_text` 保留原始抽取结果供追溯。
    normalized_text = models.TextField(_("AI 整理全文"), default="", blank=True)
    normalize_status = models.CharField(
        _("AI 整理状态"), max_length=20, default="PENDING", db_default="PENDING",
        choices=DocumentNormalizeStatus.choices,
    )
    normalized_at = models.DateTimeField(_("AI 整理时间"), null=True, blank=True)
    analysis_batch_ref = models.CharField(
        _("AI 解析批次"), max_length=100, default="", db_default="",
    )
    #: 知识点段（方案 51 §S4）。★ 段是块的替代物：切分器怎么改，段的字符区间
    #: 仍指向同一段原文；块靠 `seq` 定位，换参数就全错。
    segment_count = models.IntegerField(_("知识点段数"), default=0, db_default=0)
    segment_revision = models.IntegerField(
        _("段落修订号"), default=0, db_default=0,
    )
    segmented_at = models.DateTimeField(_("切段时间"), null=True, blank=True)
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("上传者"),
    )

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_document"
        verbose_name = _("知识库资料")
        verbose_name_plural = _("知识库资料")
        indexes = [
            models.Index(fields=["org", "parse_status"], name="idx_kdoc_org_status"),
            models.Index(fields=["org", "created_by"], name="idx_kdoc_org_creator"),
            models.Index(fields=["org", "visibility"], name="idx_kdoc_org_vis"),
        ]

    def __str__(self) -> str:
        return self.title


class KnowledgeSourceBlock(SoftDeleteModel):
    """资料原文块：带页码、字符区间、内容哈希、修订号、生命周期。

    ★ `text` 原文照抄不改写；引文校验就是拿 quote 去匹配它。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_source_blocks", verbose_name=_("机构"),
    )
    document = models.ForeignKey(
        KnowledgeDocument, on_delete=models.CASCADE,
        related_name="blocks", verbose_name=_("来源资料"),
    )
    seq = models.IntegerField(_("块序号"))
    revision = models.IntegerField(_("修订号"), default=1, db_default=1)
    occurrence = models.IntegerField(_("同页同 hash 的第几次出现"), default=0, db_default=0)
    page_no = models.IntegerField(_("页码"), null=True, blank=True)
    heading_path = models.CharField(_("标题路径"), max_length=500, default="")
    text = models.TextField(_("原文"))
    char_count = models.IntegerField(_("字符数"), default=0, db_default=0)
    sha256 = models.CharField(_("内容哈希"), max_length=64)
    stable_key = models.CharField(
        _("同源标识"), max_length=200, default="",
    )  # f"{document_id}:{page_no}:{sha256}:{occurrence}"，非唯一
    start_offset = models.IntegerField(_("全文起始偏移"), default=0, db_default=0)
    end_offset = models.IntegerField(_("全文结束偏移"), default=0, db_default=0)

    lifecycle = models.CharField(
        _("证据生命周期"), max_length=16, default="ACTIVE", db_default="ACTIVE",
    )  # ACTIVE / FLAGGED / DEPRECATED
    error_msg = models.TextField(_("最近标记原因"), default="")

    # ── 块质量档案（2026-12-06，方案 49 §B5）──
    #
    # ★★ 为什么块自己要有质量档案：块是引文校验的**裁判**。裁判自己错时，
    #   现状会「照抄错字的引文判 QUOTE_FOUND、纠正错字的判 QUOTE_NOT_FOUND」
    #   —— 越严格越糟（实测 block 3398「压人/压入」）。所以必须让下游知道
    #   这个块可信到什么程度、哪一段是脏的。
    #
    # ★ 三列都带 `db_default`：迁移窗口期旧 ORM 的 INSERT 不会撞 NOT NULL
    #   （项目铁律，V-84 的教训）。
    quality_grade = models.CharField(
        _("质量分级"), max_length=1, default="A", db_default="A",
        help_text=_("A 可作裁判 / B 可引用但校验失败不归罪模型 / C 不作裁判"),
    )
    #: `[{code, start, end, text}]`。★ 必须带区间：污染中位只占块长 1.7%，
    #: 块级一刀切会废掉整块正文（实测会连带 859 条引用失去依据）。
    quality_defects = models.JSONField(
        _("缺陷带"), default=list, blank=True,
        # ★★ 必须写 `Value([], ...)` 而不是 `Value("[]", ...)`：
        #  后者在 PG 侧落成 `'"[]"'::jsonb`（字符串 "[]"），
        #  `len()` 得 2、`if x:` 恒真 —— 仓库里已踩过一次（common/fields.py 有完整记录）。
        db_default=Value([], output_field=models.JSONField()),
    )
    #: `[{kind, value}]` 锚点清单（牌号 / 标准号 / 公差带 / 数值+单位）。
    #: 生成侧用它做「事实锚点必须有出处」的校验。
    quality_anchors = models.JSONField(
        _("锚点清单"), default=list, blank=True,
        # ★★ 必须写 `Value([], ...)` 而不是 `Value("[]", ...)`：
        #  后者在 PG 侧落成 `'"[]"'::jsonb`（字符串 "[]"），
        #  `len()` 得 2、`if x:` 恒真 —— 仓库里已踩过一次（common/fields.py 有完整记录）。
        db_default=Value([], output_field=models.JSONField()),
    )

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_source_block"
        verbose_name = _("资料原文块")
        verbose_name_plural = _("资料原文块")
        constraints = [
            models.UniqueConstraint(
                fields=["document", "seq", "revision"], name="uq_kblock_doc_seq_rev",
            ),
        ]
        indexes = [
            models.Index(fields=["org", "document"], name="idx_kblock_org_doc"),
            models.Index(fields=["document", "page_no"], name="idx_kblock_doc_page"),
            models.Index(fields=["stable_key"], name="idx_kblock_stable_key"),
            models.Index(fields=["document", "revision"], name="idx_kblock_doc_rev"),
            models.Index(fields=["lifecycle"], name="idx_kblock_lifecycle"),
        ]

    def __str__(self) -> str:
        return f"{self.document_id}·p{self.page_no}·#{self.seq}"


class KnowledgeEntryBlockRef(models.Model):
    """知识卡 ↔ 原文块 多对多中间表（R64 之前缺失的核心链路）。

    ★ 一条知识卡可挂多块、一块可被多卡引用；校验与 prompt 注入只读此表。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_entry_block_refs", verbose_name=_("机构"),
    )
    entry = models.ForeignKey(
        KnowledgeEntry, on_delete=models.CASCADE,
        related_name="block_refs", verbose_name=_("知识卡"),
    )
    block = models.ForeignKey(
        KnowledgeSourceBlock, on_delete=models.PROTECT,
        related_name="entry_refs", verbose_name=_("原文块"),
    )
    weight = models.DecimalField(
        _("权重"), max_digits=5, decimal_places=2,
        default=Decimal("1.0"), db_default=Decimal("1.0"),
    )
    seq = models.IntegerField(_("来源顺序"), default=0, db_default=0)
    info_points = models.JSONField(_("表述片段在块内的区间"), default=list)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_entry_block_ref"
        verbose_name = _("知识卡原文块关联")
        verbose_name_plural = _("知识卡原文块关联")
        constraints = [
            models.UniqueConstraint(fields=["entry", "block"], name="uq_entry_block"),
        ]
        indexes = [
            models.Index(fields=["org", "entry"], name="idx_ebr_org_entry"),
        ]

    def __str__(self) -> str:
        return f"E{self.entry_id}·B{self.block_id}"


# ══════════════════════════════════════════════════════════════
#  4.20 知识卡出处区间（方案 51 · 取代原文块体系）
# ══════════════════════════════════════════════════════════════


class KnowledgeSpanVerifyState(models.TextChoices):
    """出处区间校验状态。

    ★ `UNRESOLVED` 只允许出现在存量迁移里（并在「出处待修」清单可查）；
      新建/重构产出的出处必须是 EXACT，否则拒绝入库（不静默降级）。
    """

    EXACT = "EXACT", "逐字命中"
    ANCHORED = "ANCHORED", "锚点定位"
    UNRESOLVED = "UNRESOLVED", "未能定位"


class KnowledgeEntrySourceSpan(models.Model):
    """知识卡 → 教材原文的出处区间（`normalized_text[start:end)`）。

    ★ 这是「原文块」退场后的唯一追溯单元：
      题目 → 卡版本 → 出处区间 → 原文档，中间不再有 block。
    ★ 区间落在**整理稿**（`KnowledgeDocument.normalized_text`）上，
      因为整理稿才是切块与 AI 读到的正文；原始 `full_text` 保留可对照。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_entry_spans", verbose_name=_("机构"),
    )
    entry = models.ForeignKey(
        KnowledgeEntry, on_delete=models.CASCADE,
        related_name="source_spans", verbose_name=_("知识卡"),
    )
    document = models.ForeignKey(
        KnowledgeDocument, on_delete=models.PROTECT,
        related_name="entry_spans", verbose_name=_("资料"),
    )
    start = models.IntegerField(_("起始偏移"))
    end = models.IntegerField(_("结束偏移"))
    heading_path = models.CharField(
        _("标题路径"), max_length=500, blank=True, default="",
    )
    quote = models.TextField(_("原文摘录"), blank=True, default="")
    primary = models.BooleanField(_("主出处"), default=False)
    verify_state = models.CharField(
        _("校验状态"), max_length=16,
        choices=KnowledgeSpanVerifyState.choices,
        default=KnowledgeSpanVerifyState.EXACT,
    )
    method = models.CharField(
        _("定位方式"), max_length=32, blank=True, default="char_offset",
    )
    verified_at = models.DateTimeField(_("校验时间"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_entry_source_span"
        verbose_name = _("知识卡出处区间")
        verbose_name_plural = _("知识卡出处区间")
        constraints = [
            models.UniqueConstraint(
                fields=["entry", "document", "start", "end"],
                name="uq_entry_span",
            ),
        ]
        indexes = [
            models.Index(fields=["org", "entry"], name="idx_kes_org_entry"),
            models.Index(fields=["document", "start"], name="idx_kes_doc_start"),
        ]

    def __str__(self) -> str:
        return f"E{self.entry_id}@{self.document_id}[{self.start}:{self.end}]"

    def save(self, *args: Any, **kwargs: Any) -> None:
        # org 从卡派生：调用方漏传时不能静默写空（跨租户会查不到或串租户）
        if self.entry_id and self.org_id is None:
            self.org_id = self.entry.org_id
        super().save(*args, **kwargs)


# ══════════════════════════════════════════════════════════════
#  4.21 知识卡重构候选（方案 51 §2.5 · AI 重构必须可采纳）
# ══════════════════════════════════════════════════════════════


class KnowledgeRewriteStatus(models.TextChoices):
    PENDING = "PENDING", "待审核"
    ACCEPTED = "ACCEPTED", "已采纳"
    REJECTED = "REJECTED", "已驳回"
    STALE = "STALE", "已过期"


class KnowledgeEntryRewrite(models.Model):
    """一次「依据原文重构正文」的候选（AI 只产候选，采纳才升版）。

    ★★ 采纳的四条硬约束（`RewriteService.accept` 实现，缺一即视为未完成）：
      1. 版本乐观锁：`entry.current_version_no != base_version_no` → STALE；
      2. 同版唯一：`(entry, base_version_no)` 最多一条 PENDING；
      3. 幂等：同一候选二次采纳 → ALREADY_DECIDED，不写第二版；
      4. 单事务：写版本快照（含 spans）→ 改 entry → 标候选 → 写审计。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_entry_rewrites", verbose_name=_("机构"),
    )
    entry = models.ForeignKey(
        KnowledgeEntry, on_delete=models.CASCADE,
        related_name="rewrites", verbose_name=_("知识卡"),
    )
    document = models.ForeignKey(
        KnowledgeDocument, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="entry_rewrites",
        verbose_name=_("依据资料"),
    )
    base_version_no = models.IntegerField(_("基于版本"))
    status = models.CharField(
        _("状态"), max_length=16, choices=KnowledgeRewriteStatus.choices,
        default=KnowledgeRewriteStatus.PENDING, db_default="PENDING",
    )

    title_before = models.CharField(_("原标题"), max_length=300, blank=True, default="")
    content_before = models.TextField(_("原正文"), blank=True, default="")
    title_after = models.CharField(_("候选标题"), max_length=300, blank=True, default="")
    content_after = models.TextField(_("候选正文"), blank=True, default="")
    entry_type_after = models.CharField(
        _("候选类型"), max_length=20, blank=True, default="",
    )
    #: 候选出处：[{document_id, start, end, heading_path, quote, primary}]
    spans = models.JSONField(_("候选出处"), default=list, blank=True)
    warnings = models.JSONField(_("提醒"), default=list, blank=True)
    prompt_version = models.IntegerField(_("提示词版本"), default=0, db_default=0)

    decided_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("处理人"),
    )
    decided_at = models.DateTimeField(_("处理时间"), null=True, blank=True)
    reason = models.CharField(_("驳回原因"), max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_entry_rewrite"
        verbose_name = _("知识卡重构候选")
        verbose_name_plural = _("知识卡重构候选")
        ordering = ["entry", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["entry", "base_version_no"],
                condition=Q(status="PENDING"),
                name="uq_rewrite_pending",
            ),
        ]
        indexes = [
            models.Index(fields=["org", "status", "-created_at"],
                         name="idx_ker_org_status"),
            models.Index(fields=["entry", "-id"], name="idx_ker_entry"),
        ]

    def __str__(self) -> str:
        return f"E{self.entry_id}·v{self.base_version_no}→{self.status}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.entry_id and self.org_id is None:
            self.org_id = self.entry.org_id
        super().save(*args, **kwargs)


class KnowledgeSegmentAction(models.TextChoices):
    """段落 → 卡动作（方案 51 §五 第 ③④ 环）。

    ★ `UPDATE` 必须带 `matched_entry`：更新哪张卡是**动作的一部分**，
      不能只留一个置信度让人猜。
    """

    PENDING = "PENDING", "待判定"
    NEW = "NEW", "新建卡"
    UPDATE = "UPDATE", "更新卡"
    SKIP = "SKIP", "跳过"


class KnowledgeSegmentStatus(models.TextChoices):
    PENDING = "PENDING", "待解析"
    PARSED = "PARSED", "已解析"
    FAILED = "FAILED", "解析失败"


class KnowledgeDocumentSegment(models.Model):
    """资料的知识点段（`normalized_text[char_start:char_end)` 的一节）。

    ★★ 为什么它替代「原文块」而不是块换个名字：

      块（`KnowledgeSourceBlock`）是**切块算法的产物**——同一份资料换一次
      切块参数就换一套 seq，卡的引用随之悬空。段是**原文的结构单元**
      （标题路径 + 字符区间），切分器怎么改，区间都指向同一段原文。

      所以：段是持久事实，块是过时中间物。方案 51 §S6 把块表归档删除，
      段表接住「上传 → 解析 → 建卡/更新卡」的全部定位需求。

    ★ 一个段可以产出 0~N 张卡（`SKIP` 就是 0 张）；
      卡与段不是外键一对一，卡的真实依据仍由 `KnowledgeEntrySourceSpan`
      的字符区间表达——段只是「这次解析处理了哪一段」的进度单位。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_document_segments", verbose_name=_("机构"),
    )
    document = models.ForeignKey(
        KnowledgeDocument, on_delete=models.CASCADE,
        related_name="segments", verbose_name=_("资料"),
    )
    revision = models.IntegerField(_("资料修订号"), default=1, db_default=1)
    ordinal = models.IntegerField(_("段序号"), default=1, db_default=1)
    heading_path = models.CharField(
        _("标题路径"), max_length=500, blank=True, default="",
    )
    text = models.TextField(_("段落正文"))
    char_start = models.IntegerField(_("起始偏移"), default=0, db_default=0)
    char_end = models.IntegerField(_("结束偏移"), default=0, db_default=0)
    char_count = models.IntegerField(_("字数"), default=0, db_default=0)

    status = models.CharField(
        _("解析状态"), max_length=10, default="PENDING", db_default="PENDING",
        choices=KnowledgeSegmentStatus.choices,
    )
    action = models.CharField(
        _("卡动作"), max_length=10, default="PENDING", db_default="PENDING",
        choices=KnowledgeSegmentAction.choices,
    )
    matched_entry = models.ForeignKey(
        KnowledgeEntry, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("匹配到的卡"),
    )
    confidence = models.FloatField(_("匹配置信度"), default=0.0, db_default=0.0)
    node_ids = models.JSONField(_("建议知识点"), default=list, blank=True)
    candidate_count = models.IntegerField(_("产出候选数"), default=0, db_default=0)
    warnings = models.JSONField(_("提醒"), default=list, blank=True)
    parsed_at = models.DateTimeField(_("解析时间"), null=True, blank=True)
    #: 段动作被**执行**过的时间（方案 51 §五 第 ④ 环）。
    #:
    #: ★★ 没有它，`apply` 会空转：`_pending_segments` 只按 action 筛，
    #:   执行完的段动作还是 NEW/UPDATE，下一批又取到它，
    #:   `remaining` 永远不归零——前端只能靠"60 批上限"硬停，
    #:   而老师看到的是"处理了 60 次还在跑"。
    applied_at = models.DateTimeField(_("动作执行时间"), null=True, blank=True)
    #: 执行结果摘要：`{kind, entry_id|rewrite_id, title}`。
    #: ★ 存下来是为了界面上能显示「已生成 → 卡 #123」，
    #:   而不是执行完就什么都没了（老师要点进去才能确认）。
    applied_result = models.JSONField(_("执行结果"), default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_document_segment"
        verbose_name = _("资料知识点段")
        verbose_name_plural = _("资料知识点段")
        constraints = [
            models.UniqueConstraint(
                fields=["document", "revision", "ordinal"],
                name="uq_doc_segment",
            ),
        ]
        indexes = [
            models.Index(
                fields=["org", "document", "revision"], name="idx_kds_org_doc",
            ),
            models.Index(fields=["document", "char_start"], name="idx_kds_doc_start"),
        ]
        ordering = ["document_id", "revision", "ordinal"]

    def __str__(self) -> str:
        return f"D{self.document_id}#{self.ordinal} {self.heading_path[-30:]}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.document_id and self.org_id is None:
            self.org_id = self.document.org_id
        super().save(*args, **kwargs)


class KnowledgeDocumentNode(models.Model):
    """资料 ↔ 知识点关联（R25 反向导航：知识点下有哪些资料）。"""

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_document_nodes", verbose_name=_("机构"),
    )
    document = models.ForeignKey(
        KnowledgeDocument, on_delete=models.CASCADE,
        related_name="document_nodes", verbose_name=_("资料"),
    )
    node = models.ForeignKey(
        KnowledgeNode, on_delete=models.CASCADE,
        related_name="document_nodes", verbose_name=_("知识点"),
    )
    source = models.CharField(
        _("标注来源"), max_length=20, default="TEACHER", db_default="TEACHER",
    )  # AI / TEACHER
    weight = models.DecimalField(
        _("权重"), max_digits=5, decimal_places=2,
        default=Decimal("1.0"), db_default=Decimal("1.0"),
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_document_node"
        verbose_name = _("资料知识点关联")
        verbose_name_plural = _("资料知识点关联")
        constraints = [
            models.UniqueConstraint(fields=["document", "node"], name="uq_doc_node"),
        ]
        indexes = [
            models.Index(fields=["org", "node"], name="idx_kdn_org_node"),
        ]

    def __str__(self) -> str:
        return f"D{self.document_id}·N{self.node_id}"


class KnowledgeBlockFlag(models.Model):
    """切块错误标记历史（R64 独立表 + R70 org）。

    ★ JSONField 的 append 不是原子操作，两个老师同时标记会丢一条；
      独立表天然并发安全，且可加 `flagged_by`、按 reason 筛选。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="knowledge_block_flags", verbose_name=_("机构"),
    )
    block = models.ForeignKey(
        KnowledgeSourceBlock, on_delete=models.CASCADE,
        related_name="flags", verbose_name=_("原文块"),
    )
    flagged_at = models.DateTimeField(_("标记时间"), default=timezone.now, db_index=True)
    reason = models.TextField(_("标记原因"), default="")
    flagged_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("标记人"),
    )
    resolved_by_revision = models.IntegerField(
        _("由哪个修订号解决"), null=True, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "knowledge_block_flag"
        verbose_name = _("切块错误标记")
        verbose_name_plural = _("切块错误标记")
        indexes = [
            models.Index(fields=["org", "block"], name="idx_kbf_org_block"),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """R70：org 从 block.document.org 派生，禁止跨租户写标记。"""
        if self.block_id and self.org_id is None:
            self.org_id = self.block.document.org_id
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"B{self.block_id}@{self.flagged_at:%Y-%m-%d}"


class QuestionEvidenceRef(models.Model):
    """题目引用的逐条引文证据（R30 拆子表）。

    ★ 一条 QuestionEntryRef 可挂 N 条独立校验的引文；这是"引文是否真的
      存在于教材"的证据单元。`block` 用 PROTECT，资料软删后依据不丢。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE,
        related_name="question_evidence_refs", verbose_name=_("机构"),
    )
    question_ref = models.ForeignKey(
        QuestionEntryRef, on_delete=models.CASCADE,
        related_name="evidences", verbose_name=_("题目条目引用"),
    )
    #: ★ 2026-12-06（方案 51 §S6）：`block` 从 PROTECT 改为**可空 SET_NULL**。
    #:   块表即将归档删除，PROTECT 会让删表直接失败；而证据的语义
    #:   已经由 `span`（出处区间）承担——块只是存量兜底。
    block = models.ForeignKey(
        KnowledgeSourceBlock, on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="question_evidences", verbose_name=_("依据原文块"),
    )
    #: 卡级出处区间（新口径）。与 `block` 二选一，`span` 优先。
    span = models.ForeignKey(
        KnowledgeEntrySourceSpan, on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="question_evidences", verbose_name=_("依据出处区间"),
    )
    evidence_quote = models.TextField(_("引文"), default="")
    #: ★ P1/P2 出处锁：证据写入时冻结当次的定位与原文（不随 live span/block 删除或改版而变化）。
    #:   span_id/block_id 只是指向当前物；历史可读正文以本快照为准。旧行为空 = 尚未快照。
    locator_snapshot = models.JSONField(_("证据定位快照"), default=dict, blank=True)
    verify_state = models.CharField(
        _("校验状态"), max_length=24, default="UNVERIFIED", db_default="UNVERIFIED",
    )  # QUOTE_FOUND / QUOTE_NOT_FOUND / UNVERIFIED
    verified_at = models.DateTimeField(_("校验时间"), null=True, blank=True)
    verify_method = models.CharField(_("校验方式"), max_length=40, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "question_evidence_ref"
        verbose_name = _("题目引文证据")
        verbose_name_plural = _("题目引文证据")
        indexes = [
            models.Index(fields=["org", "question_ref"], name="idx_qer_org_ref"),
            models.Index(fields=["block"], name="idx_qer_block"),
            models.Index(fields=["span"], name="idx_qer_span"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["question_ref", "span"], condition=Q(span__isnull=False),
                name="uq_qer_ref_span",
            ),
            models.UniqueConstraint(
                fields=["question_ref", "block"], condition=Q(block__isnull=False),
                name="uq_qer_ref_block",
            ),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        # ★ org 从依据派生：QuestionEntryRef 不带 org，
        #   出处区间 / 原文块才是 tenant 锚点（新口径优先 span）。
        # ★★ 用 `values_list` 而不是 `self.span.org_id`：后者在
        #   「传了 span_id 但该行不存在」时抛 `DoesNotExist`——
        #   2026-12-06 实测就是它把一条证据写入变成了 500。查不到时
        #   留给 NOT NULL 约束报错（错误信息明确指向 org_id），不在这里吞掉。
        if self.org_id is None and self.span_id:
            self.org_id = (
                KnowledgeEntrySourceSpan.objects.filter(pk=self.span_id)
                .values_list("org_id", flat=True).first()
            )
        if self.org_id is None and self.block_id:
            self.org_id = (
                KnowledgeSourceBlock.objects.filter(pk=self.block_id)
                .values_list("org_id", flat=True).first()
            )
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"QR{self.question_ref_id}·{self.verify_state}"
