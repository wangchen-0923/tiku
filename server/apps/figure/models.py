"""图库 · 数据模型。

设计依据：`docs/tech/24-知识库整体方案-v3四库制.md` §4.2（5 张表）。

五张表的分工
------------
| 表 | 一句话 |
|---|---|
| `figure_asset` | 一张底图 + 它的元数据（类型 / 复杂度 / 标签 / 版权） |
| `figure_family` | 一批「可以互为选项」的图（F3 选项图的唯一组织方式） |
| `figure_option_set` | 一次 F3 出题选定的 4 张图（A~D 绑定 + 排列策略） |
| `figure_annotation` | 同一张底图上的 N 套标注（一次标注 = 一道题的问法） |
| `figure_asset_node` | 图挂知识点（一张图可挂多个点） |

★★ 三条不能改的硬约束
--------------------
1. **F3 的选项图必须落 `QuestionImage(OPTION_A..D)`，禁止走
   `QuestionOption.image_asset`。** 组卷门禁 `usable_for_paper()` 只查
   `QuestionImage`，图一旦走另一条路就完全绕过逐图确认——表现是「明明有图
   却说我没图」，题被踢出组卷池。
2. **同一族内 `view_kind` 必须一致、`subject_shape` 必须一致。** 否则一道
   「四选一」题里放着主视图和轴测图，题干再问「下列说法正确的是」，
   这道题没有答案。跨表约束数据库表达不了，落在
   `FigureAssetService.assert_family_compatible()`（模型 `clean()` 兜底）。
3. **标注坐标一律归一化 0~1**，与图片尺寸解耦。换分辨率、换缩放都不用重标。

★ 为什么「够不够出题」是算出来的，不是存字段
------------------------------------------
24 号文档说要给半成品族标 `INCOMPLETE`。实现上**不存这个状态**：
一个族只有 2 张图时是半成品，补到 1 正 3 错就该自动变成可出题。存字段就必须
在每次增删成员时同步维护，漏一处就永久错——这正是本项目反复吃亏的
「静默降级」型缺陷（详见 `.workbuddy/memory/PITFALLS.md`）。
因此 `FigureFamily` 只存**人工生命周期**（`DRAFT/ACTIVE/ARCHIVED`），
「是否够出题」由 `selector.is_complete()` 现算。
"""

from __future__ import annotations

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.common.managers import OrgScopedManager, SoftDeleteModel


# ══════════════════════════════════════════════════════════════
#  1. 枚举
# ══════════════════════════════════════════════════════════════


class FigureType(models.TextChoices):
    """图形类型。★ 与 `questionbank.FigureCategory` 不是一套，别混用：
    前者描述「这张图怎么画出来的」，后者描述「这道题挂的是哪类图」。
    """

    ASSEMBLY = "ASSEMBLY", "装配图"
    PART = "PART", "零件图"
    KINEMATIC = "KINEMATIC", "机构简图"
    SECTION = "SECTION", "剖视图"
    TOLERANCE = "TOLERANCE", "公差标注"
    PROCESS = "PROCESS", "工艺流程图"
    THREE_VIEW = "THREE_VIEW", "三视图"
    INSTRUMENT = "INSTRUMENT", "仪器读数"
    SCHEMATIC = "SCHEMATIC", "原理/电路图"
    CHART = "CHART", "图表曲线"
    OTHER = "OTHER", "通用配图"


class ViewKind(models.TextChoices):
    """视图种类。★ 一族内必须同一种，否则选项之间不可比。"""

    FRONT = "FRONT", "主视"
    TOP = "TOP", "俯视"
    LEFT = "LEFT", "左视"
    SECTION = "SECTION", "剖视"
    AXONO = "AXONO", "轴测"


class FamilyRole(models.TextChoices):
    """图在族内的角色。★ 仅 `family` 非空时有意义。"""

    CORRECT = "CORRECT", "正确画法"
    DISTRACTOR = "DISTRACTOR", "干扰画法"
    NEUTRAL = "NEUTRAL", "无关"


class DefectKind(models.TextChoices):
    """干扰图的错误类型。用于「按错法筛干扰项」——想让每题只考一种错法时用。"""

    MISSING_LINE = "MISSING_LINE", "漏线"
    WRONG_LINETYPE = "WRONG_LINETYPE", "虚实线错"
    ALIGNMENT = "ALIGNMENT", "长对正错"
    SECTION_POS = "SECTION_POS", "剖切位置错"
    WRONG_VIEW = "WRONG_VIEW", "视图选错"


class FigureSourceType(models.TextChoices):
    """图从哪来。★ `TEXTBOOK` 默认仅校内可用（版权）。"""

    TEXTBOOK = "TEXTBOOK", "教材"
    SELF_DRAWN = "SELF_DRAWN", "自绘"
    PUBLIC = "PUBLIC", "公开素材"


class LifecycleStatus(models.TextChoices):
    """人工生命周期。★ 与「够不够出题」是两件事，后者现算。"""

    DRAFT = "DRAFT", "草稿"
    ACTIVE = "ACTIVE", "启用"
    ARCHIVED = "ARCHIVED", "归档"


class Arrangement(models.TextChoices):
    """选项排列策略。"""

    FIXED = "FIXED", "固定顺序"
    SHUFFLE = "SHUFFLE", "每次随机"


# ══════════════════════════════════════════════════════════════
#  2. figure_family — 图族
# ══════════════════════════════════════════════════════════════


class FigureFamilyQuerySet(models.QuerySet):
    """图族查询集。"""

    def for_org(self, org_id: int) -> FigureFamilyQuerySet:
        """机构隔离。★ 与 `OrgScopedQuerySet.for_org` 行为一致。"""
        return self.filter(org_id=org_id)

    def active(self) -> FigureFamilyQuerySet:
        return self.filter(status=LifecycleStatus.ACTIVE)

    def with_counts(self) -> FigureFamilyQuerySet:
        """带上正/误/总数。★ 用 annotate 而不是把计数存字段，避免不同步。"""
        return self.annotate(
            n_total=models.Count("assets", filter=models.Q(assets__deleted_at__isnull=True)),
            n_correct=models.Count(
                "assets",
                filter=models.Q(
                    assets__deleted_at__isnull=True,
                    assets__family_role=FamilyRole.CORRECT,
                ),
            ),
            n_distractor=models.Count(
                "assets",
                filter=models.Q(
                    assets__deleted_at__isnull=True,
                    assets__family_role=FamilyRole.DISTRACTOR,
                ),
            ),
        )


class FigureFamilyManager(OrgScopedManager.from_queryset(FigureFamilyQuerySet)):  # type: ignore[misc]
    """图族 Manager。

    ★ 取数入口：`FigureFamily.objects.for_org(org_id).active().with_counts()`。
    """


class FigureFamily(SoftDeleteModel):
    """图族 —— 一批「可以互为选项」的图。

    ★ 为什么需要这个概念：老师挑 F3 的四个选项时不是「搜 4 次图」，而是
      「选一个图族，整族 4 张拖进来」。没有族，每道题都要重新搜四次，
      而且搜出来的 4 张不一定互相比得了。

    ★ 24 号文档 §4.2 给了 `correct_figure` 字段（也可用 `family_role=CORRECT`
      标）。这里**只保留后者**：两个真源会在「族指针指向 A、角色却标在 B」
      时分叉，而这种分叉不报错，直到出题时 A 位不是正确答案。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="figure_families",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        "knowledge.Course", on_delete=models.CASCADE, related_name="figure_families",
        verbose_name=_("课程"),
    )
    knowledge_node = models.ForeignKey(
        "knowledge.KnowledgeNode", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="figure_families", verbose_name=_("主要考点"),
    )

    name = models.CharField(_("族名"), max_length=200)
    view_kind = models.CharField(
        _("视图种类"), max_length=20, choices=ViewKind.choices,
        help_text=_("★ 族内所有图必须与此一致"),
    )
    subject_shape = models.CharField(
        _("共同形体"), max_length=100,
        help_text=_("判断「是否同族」的依据，如「简单支架」「带孔圆柱」"),
    )
    status = models.CharField(
        _("生命周期"), max_length=20, choices=LifecycleStatus.choices,
        default=LifecycleStatus.DRAFT,
    )
    note = models.CharField(_("说明"), max_length=200, blank=True, default="")

    # ── 归属（2026-12-04）──
    # ★★ 这一列是图库写权限的**唯一依据**。没有它时
    #   `can_write_content()` 会在 `getattr(obj, "created_by_id")` 上抛
    #   `AttributeError` —— 表现成「点编辑 500」，而不是「403 不能改」。
    #   为空表示历史数据未回填（本迁移已按课程归属人回填），仅管理员可改。
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("创建人"),
    )

    objects = FigureFamilyManager()

    class Meta:
        verbose_name = verbose_name_plural = _("图族")
        db_table = "figure_family"
        constraints = [
            models.UniqueConstraint(
                fields=["org", "name"],
                condition=models.Q(deleted_at__isnull=True),
                name="uq_figure_family_org_name",
            ),
        ]
        indexes = [
            models.Index(fields=["org", "course", "status"], name="idx_figfam_org_course"),
            models.Index(fields=["org", "view_kind"], name="idx_figfam_view_kind"),
        ]

    def __str__(self) -> str:
        return f"{self.name}（{self.get_view_kind_display()}）"

    @property
    def min_correct(self) -> int:
        """够出单选的最少正解数。★ 恒为 1：单选只有一个正确答案。"""
        return 1

    @property
    def min_distractor(self) -> int:
        """够出单选的最少干扰数。★ 恒为 3：4 选项 = 1 正 3 误。"""
        return 3

    def is_complete(self) -> bool:
        """是否够出题（现算，不读字段）。

        ★ 不要改成读 `self.n_*`：那需要 `with_counts()` 且容易拿到旧值。
          这里按需查库，调用点要么已在 `with_counts()` 的结果上，要么明确
          知道自己在多查一次。
        """
        rows = self.assets.filter(deleted_at__isnull=True).aggregate(
            n_correct=models.Count("id", filter=models.Q(family_role=FamilyRole.CORRECT)),
            n_distractor=models.Count("id", filter=models.Q(family_role=FamilyRole.DISTRACTOR)),
        )
        return (
            rows["n_correct"] or 0
        ) >= self.min_correct and (rows["n_distractor"] or 0) >= self.min_distractor


# ══════════════════════════════════════════════════════════════
#  3. figure_asset — 底图
# ══════════════════════════════════════════════════════════════


class FigureAssetQuerySet(models.QuerySet):
    """底图查询集。"""

    def for_org(self, org_id: int) -> FigureAssetQuerySet:
        return self.filter(org_id=org_id)

    def usable(self) -> FigureAssetQuerySet:
        """可用于出题的图：启用 + 未删。"""
        return self.filter(status=LifecycleStatus.ACTIVE)

    def by_tags(self, tags: list[str]) -> FigureAssetQuerySet:
        """按标签筛。★ JSON 包含查询，PG 上用 `tags @> '["曲柄"]'`。"""
        q = models.Q()
        for t in tags:
            q &= models.Q(tags__contains=[t])
        return self.filter(q)

    def by_node(self, node_id: int) -> FigureAssetQuerySet:
        """按知识点筛（走 `figure_asset_node`）。"""
        return self.filter(node_links__knowledge_node_id=node_id).distinct()

    def by_family(self, family_id: int) -> FigureAssetQuerySet:
        return self.filter(family_id=family_id)


class FigureAssetManager(OrgScopedManager.from_queryset(FigureAssetQuerySet)):  # type: ignore[misc]
    """底图 Manager。

    ★ 取数入口：`FigureAsset.objects.for_org(org_id).usable()`。
    """


class FigureAsset(SoftDeleteModel):
    """图库底图。

    ★ `file` 指向 `media.Asset`（`kind=QUESTION_FIGURE`），不另存一份字节。
      缩略图、感知哈希、引用计数都在 `Asset` 上，已经做好（P0 的 B7 就复用
      了那条缩略图链路）；这里再存一份就是两套真源。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="figure_assets",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        "knowledge.Course", on_delete=models.CASCADE, related_name="figure_assets",
        verbose_name=_("课程"),
    )
    file = models.ForeignKey(
        "media.Asset", on_delete=models.PROTECT, related_name="figure_assets",
        verbose_name=_("图片"),
        help_text=_("kind 必须是 QUESTION_FIGURE"),
    )

    title = models.CharField(_("标题"), max_length=200)
    figure_type = models.CharField(_("图形类型"), max_length=20, choices=FigureType.choices)
    view_kind = models.CharField(
        _("视图种类"), max_length=20, choices=ViewKind.choices,
        blank=True, default="", db_default="",
        help_text=_("★ 可选（仅F1/F2单图可留空）；入族时必填且须与族一致"),
    )
    subject_shape = models.CharField(
        _("形体"), max_length=100, blank=True, default="",
        help_text=_(
            "这张图画的是什么形体（「简单支架」「带孔圆柱」）。"
            "★ 入族时必须与族的 `subject_shape` 一致；"
            "留空表示未标注，不做一致性校验（F1 单图出题不需要它）"
        ),
    )
    complexity = models.SmallIntegerField(
        _("复杂度"), default=1, help_text=_("1 简单 / 2 中等 / 3 复杂，决定能配多难的题"),
    )
    tags = models.JSONField(_("标签"), default=list, blank=True, help_text=_("曲柄、连杆、滑块…"))
    question_types = models.JSONField(
        _("可出题型"), default=list, blank=True, help_text=_("识图 / 判断 / 计算"),
    )

    # ── 族关系（F3）──
    family = models.ForeignKey(
        FigureFamily, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="assets", verbose_name=_("所属图族"),
        help_text=_("★ F3 选项图的唯一组织方式；为空表示这张图不参与成组出题"),
    )
    family_role = models.CharField(
        _("族内角色"), max_length=20, choices=FamilyRole.choices, blank=True, default="",
        help_text=_("仅 family 非空时有意义"),
    )
    defect_kind = models.CharField(
        _("错误类型"), max_length=20, choices=DefectKind.choices, blank=True, default="",
        help_text=_("仅 family_role=DISTRACTOR 时有意义"),
    )

    # ── 来源与版权 ──
    source_type = models.CharField(
        _("来源"), max_length=20, choices=FigureSourceType.choices,
        default=FigureSourceType.SELF_DRAWN,
    )
    copyright_note = models.CharField(_("版权说明"), max_length=200, blank=True, default="")
    usable_publicly = models.BooleanField(
        _("可对外"), default=False,
        help_text=_("能否进对外产品；教材图默认 false"),
    )
    status = models.CharField(
        _("生命周期"), max_length=20, choices=LifecycleStatus.choices,
        default=LifecycleStatus.DRAFT,
    )

    # ── 归属（2026-12-04）──
    # ★★ 同 `FigureFamily.created_by`：写权限只认创建者，
    #   缺这一列时权限函数抛 `AttributeError`，编辑图片直接 500。
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("创建人"),
    )

    objects = FigureAssetManager()

    class Meta:
        verbose_name = verbose_name_plural = _("图库底图")
        db_table = "figure_asset"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(complexity__gte=1) & models.Q(complexity__lte=3),
                name="ck_figure_asset_complexity_1_3",
                violation_error_message=_("复杂度只能是 1 / 2 / 3"),
            ),
            # ★ 角色与族必须同生同灭：有角色却没族 → 这条数据在任何筛选里都
            #   不出现，是典型的「写进去了但读不出来」。
            models.CheckConstraint(
                condition=(
                    models.Q(family__isnull=True, family_role="")
                    | models.Q(family__isnull=False)
                ),
                name="ck_figure_asset_role_needs_family",
                violation_error_message=_("family_role 只能挂在族内的图上"),
            ),
            # ★ 错误类型只能给干扰图：正解标了「漏线」，按错法筛干扰项时会把
            #   正解当成干扰图筛出来，出的题无解。
            models.CheckConstraint(
                condition=~models.Q(family_role=FamilyRole.CORRECT) | models.Q(defect_kind=""),
                name="ck_figure_asset_correct_has_no_defect",
                violation_error_message=_("正确画法不能标错误类型"),
            ),
        ]
        indexes = [
            models.Index(fields=["org", "course", "status"], name="idx_figasset_org_course"),
            models.Index(fields=["org", "figure_type"], name="idx_figasset_type"),
            models.Index(fields=["family", "family_role"], name="idx_figasset_family_role"),
        ]

    def __str__(self) -> str:
        return self.title


# ══════════════════════════════════════════════════════════════
#  4. figure_annotation — 标注方案
# ══════════════════════════════════════════════════════════════


class FigureAnnotation(models.Model):
    """一张底图上的 N 套标注方案。

    ★ 一次标注 = 一种问法。同一张「四杆机构简图」：
        · 标 A、B 两点 → 「问 AB 是曲柄还是连杆」
        · 标 C、D 两点 → 「问机架是哪一段」
      这就是「一张底图挂两种标注能出两道不同的题」的落点。

    ★ 坐标用**归一化 0~1** 而非像素：换分辨率、换缩放、前端不同容器尺寸
      都不用重标。像素坐标一存，图一换就全废。
    """

    figure = models.ForeignKey(
        FigureAsset, on_delete=models.CASCADE, related_name="annotations",
        verbose_name=_("底图"),
    )
    name = models.CharField(_("方案名"), max_length=100)
    points = models.JSONField(
        _("标注点"), default=list, blank=True,
        help_text=_('[{"label":"A","x":0.32,"y":0.45}, ...]，坐标归一化 0~1'),
    )
    leader_lines = models.JSONField(
        _("引线"), default=list, blank=True, help_text=_("可选"),
    )
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="figure_annotations", verbose_name=_("创建人"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = _("标注方案")
        db_table = "figure_annotation"
        constraints = [
            models.UniqueConstraint(
                fields=["figure", "name"], name="uq_figure_annotation_figure_name",
            ),
        ]
        indexes = [
            models.Index(fields=["figure"], name="idx_figanno_figure"),
        ]

    def __str__(self) -> str:
        return f"{self.name}@{self.figure_id}"

    def clean(self) -> None:
        """校验坐标归一化。

        ★ 为什么在模型层校验而不是只在序列化器校验：AI 侧也会写标注
          （`figure_spec` 带 `points`），那条路不走序列化器。
        """
        from django.core.exceptions import ValidationError

        bad = []
        for p in self.points or []:
            if not isinstance(p, dict):
                bad.append(p)
                continue
            x, y = p.get("x"), p.get("y")
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                bad.append(p)
            elif not (0.0 <= float(x) <= 1.0 and 0.0 <= float(y) <= 1.0):
                bad.append(p)
        if bad:
            raise ValidationError({"points": _("坐标必须是 0~1 的归一化值：%s") % bad})


# ══════════════════════════════════════════════════════════════
#  5. figure_option_set — 一次 F3 出题选定的 4 张图
# ══════════════════════════════════════════════════════════════


class FigureOptionSet(models.Model):
    """一次 F3 出题选定的 4 张图（A~D 绑定）。

    ★ 为什么还要单独一张表，而不直接写 `QuestionImage.attach_point=OPTION_A`：
      `attach_point` 只能表达「这张图挂在 A 位」，**表达不了「这 4 张图是一个
      整体」**。有了本表才能做到「换一张图自动重排干扰项」「同一个族反复出 N 道
      不同顺序的题」。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="figure_option_sets",
        verbose_name=_("机构"),
    )
    family = models.ForeignKey(
        FigureFamily, on_delete=models.PROTECT, related_name="option_sets",
        verbose_name=_("图族"),
    )
    question = models.ForeignKey(
        "questionbank.Question", on_delete=models.CASCADE, null=True, blank=True,
        related_name="figure_option_sets", verbose_name=_("题目"),
    )
    slots = models.JSONField(
        _("槽位"), default=list,
        help_text=_('[{"label":"A","figure_id":12}, ...]，按 A~D 绑定'),
    )
    arrangement = models.CharField(
        _("排列"), max_length=10, choices=Arrangement.choices, default=Arrangement.FIXED,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = _("选项组")
        db_table = "figure_option_set"
        indexes = [
            models.Index(fields=["family"], name="idx_figoptset_family"),
            models.Index(fields=["question"], name="idx_figoptset_question"),
        ]

    def __str__(self) -> str:
        return f"optset#{self.pk}@{self.family_id}"

    def clean(self) -> None:
        """校验槽位：标签只能在 A~D 且不重复。

        ★ 重复标签会静默生成一份「两个 A、没有 B」的卷面，渲染时看不出错，
          组卷后才在答题卡上炸。
        """
        from django.core.exceptions import ValidationError

        labels = [s.get("label") for s in (self.slots or []) if isinstance(s, dict)]
        if len(labels) != len(set(labels)):
            raise ValidationError({"slots": _("槽位标签重复：%s") % labels})
        bad = [x for x in labels if x not in ("A", "B", "C", "D")]
        if bad:
            raise ValidationError({"slots": _("槽位标签只能是 A/B/C/D：%s") % bad})


# ══════════════════════════════════════════════════════════════
#  6. figure_asset_node — 图挂知识点
# ══════════════════════════════════════════════════════════════


class FigureAssetNode(models.Model):
    """图 ↔ 知识点。与 `knowledge_entry_node` 同构（纯关联表，物理删行）。

    ★ 带 `org`：与 `KnowledgeEntryNode` 一致，隔离判据不能靠 join 两跳去凑。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+", verbose_name=_("机构"),
    )
    figure = models.ForeignKey(
        FigureAsset, on_delete=models.CASCADE, related_name="node_links",
        verbose_name=_("底图"),
    )
    knowledge_node = models.ForeignKey(
        "knowledge.KnowledgeNode", on_delete=models.CASCADE, related_name="figure_links",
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

    class Meta:
        verbose_name = verbose_name_plural = _("图知识点挂载")
        db_table = "figure_asset_node"
        constraints = [
            models.UniqueConstraint(
                fields=["figure", "knowledge_node"], name="uq_figure_asset_node",
            ),
        ]
        indexes = [
            models.Index(fields=["org", "knowledge_node"], name="idx_fignode_org_node"),
        ]

    def __str__(self) -> str:
        return f"figure#{self.figure_id}→node#{self.knowledge_node_id}"
