"""真题库 · 数据模型。

设计依据：`docs/tech/24-知识库整体方案-v3四库制.md` §4.3 / §4.4 / §4.5。

五张表的分工
------------
| 表 | 一句话 |
|---|---|
| `exam_paper` | 一套卷子（哪年、哪地、什么考试、有没有校过） |
| `exam_item` | 卷内一道题（题干原文 + 答案 + 层级 + 难度标注） |
| `exam_item_node` | 真题挂知识点（人工归，可多个） |
| `exam_item_figure` | 真题配图（指向 `media.Asset`） |
| `exam_spec` | 课程级命题规范（一期一条，JSON 文字规则） |

★★ 四条不能改的硬约束
--------------------
1. **真题不进 `question` 表。** 真题是参考资料，一旦落进题库就会污染组卷池、
   把 `usable_for_paper()` 的判据搅乱（那道题没有配图确认态、没有审核人、
   没有 `cognitive_level` 之外的属性），最终表现是「组卷时抽到一道没有答案的题」。
   真要与题库互通，走「照真题新建一道题」，不共享行。

2. **统计只算 `verified=True` 的卷子。** 网上流传的真题大量残缺：选项缺失、
   答案标错、图丢失（24 号 §5.4 第一条）。这些卷子照样可以录入、可以看，
   但**不能进考点画像**——否则「这个点考了 11 次」里有 4 次是错题算出来的，
   老师据此定出题深度，错得无声无息。
   因此画像接口默认 `verified_only=True`，关闭必须显式传参。

3. **`item_count`（卷面题数）与「已录题数」分开。** 前者是卷子封面写的
   （25 题），后者是实际录进来的（可能只有 20 题）。两个数不同说明**这套卷没录完**，
   此时不允许标记 `verified`。若只用「已录题数」一个数，缺的 5 题永远不会被发现。

4. **配图挂 `media.Asset`，不挂 `figure.FigureAsset`。**
   24 号 §4.3 原文写的是「关联 `figure_asset`」，实现上改为 `media.Asset`：
   `figure_asset` 是**出题用的底图**，要求填视图种类、共同形体、还要挂知识点、
   进族才能参与 F3；真题图只是「原卷上的一块图」，让它背上族与标注的负担，
   等于录一套真题前先给每张图建一次图族——人力翻几倍，而收益为零
   （真题图不参与选项图替换，也不需要标注方案）。

★ 为什么不建 `node_exam_profile`（考点画像表）
--------------------------------------------
24 号 §4.6 已给结论，这里再落一次：画像 = `exam_item` 按知识点聚合，
一门课几百道真题，毫秒级。存表就要在每次增删真题时同步维护，
漏一处就永久错——本项目反复吃亏的「静默降级」正是这个形状
（详见 `.workbuddy/memory/PITFALLS.md`）。因此画像**每次现算**。
"""

from __future__ import annotations

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.common.constants import CognitiveLevel, QuestionType
from apps.common.managers import (
    OrgScopeRequired,
    OrgScopedManager,
    SoftDeleteModel,
    SoftDeleteQuerySet,
)

# ══════════════════════════════════════════════════════════════
#  1. 枚举与常量
# ══════════════════════════════════════════════════════════════


class ExamType(models.TextChoices):
    """考试类型。

    ★ 只列 24 号 §4.3 给的四种 + `OTHER`。中职学校的「对口升学」「技能高考」
      归到 `PROVINCE` 或 `OTHER` 均可——**不新增枚举值**，因为一新增就要
      在统计口径、前端筛选项、规范生成三处同步，而这三处目前都不区分它们。
    """

    GAOKAO = "GAOKAO", "高考"
    PROVINCE = "PROVINCE", "省联考"
    CITY = "CITY", "市模拟"
    SCHOOL = "SCHOOL", "校考"
    OTHER = "OTHER", "其它"


#: 命题规范默认值（24 号 §5.3 的 6 条）。
#:
#: ★ 是**常量而不是表里的初始行**：新建课程时若批量插行，历史课程不会补，
#:   而老师打开「命题规范」看到空规则会以为坏掉了。放在这里，接口在
#:   `ExamSpec` 不存在时直接返回这份，保存后才落行。
DEFAULT_SPEC_RULES: dict = {
    "single_choice": {
        "option_count": 4,
        "distractor_rules": [
            "干扰项必须与正确答案同范畴（同为机构名/同为失效形式）",
            "禁止与正确答案情感极性相反（正确为「会」则干扰项不得是「绝对不会」）",
            "禁止「以上都对/都不对」",
            "禁止把正确答案的表述在题干里回显",
        ],
    },
    "stem": {
        "max_chars": 120,
        "context_style": "车间/设备/工件情境，如「某车间一台带式输送机…」",
        "forbidden": ["约为", "大概", "可能"],
    },
    "judge": {"must_be_full_proposition": True},
    "calc": {"must_have_verifiable_data": True},
    "cognitive_default": "APPLY",
    "avoid_repeat_window": 20,
}


# ══════════════════════════════════════════════════════════════
#  2. 文件夹与试卷
# ══════════════════════════════════════════════════════════════


class ExamFolder(SoftDeleteModel):
    """真题库文件夹（机构内多级目录树，安全软删不级联删卷）。"""

    org = models.ForeignKey(
        "org.Org", on_delete=models.PROTECT, related_name="exam_folders",
        verbose_name=_("机构"),
    )
    parent = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="children", verbose_name=_("上级文件夹"),
    )
    name = models.CharField(_("文件夹名称"), max_length=80)
    sort_order = models.SmallIntegerField(_("排序"), default=0, db_default=0)

    objects = OrgScopedManager()

    class Meta:
        verbose_name = verbose_name_plural = _("真题文件夹")
        db_table = "exam_folder"
        ordering = ["sort_order", "id"]
        indexes = [
            models.Index(fields=["org", "parent"], name="idx_exam_folder_org_parent"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["org", "name"],
                condition=models.Q(deleted_at__isnull=True, parent__isnull=True),
                name="uq_exam_folder_root_name",
            ),
            models.UniqueConstraint(
                fields=["org", "parent", "name"],
                condition=models.Q(deleted_at__isnull=True, parent__isnull=False),
                name="uq_exam_folder_child_name",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class ExamPaper(SoftDeleteModel):
    """一套真题卷。"""

    org = models.ForeignKey(
        "org.Org", on_delete=models.PROTECT, related_name="exam_papers",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        "knowledge.Course", on_delete=models.CASCADE, related_name="exam_papers",
        verbose_name=_("课程"),
    )
    folder = models.ForeignKey(
        ExamFolder, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="papers", verbose_name=_("所属文件夹"),
    )

    title = models.CharField(_("卷名"), max_length=200)
    exam_type = models.CharField(
        _("考试类型"), max_length=20, choices=ExamType.choices,
        default=ExamType.SCHOOL,
    )
    year = models.PositiveSmallIntegerField(
        _("年份"), null=True, blank=True,
        validators=[MinValueValidator(1990), MaxValueValidator(2100)],
        help_text=_("★ 可空：来源不明的卷子照样能录，只是不会进「近 3 年」统计"),
    )
    region = models.CharField(
        _("地区"), max_length=80, blank=True, default="",
        help_text=_("如「浙江省温州市」，可空"),
    )

    item_count = models.PositiveSmallIntegerField(
        _("卷面题数"), null=True, blank=True,
        help_text=_("★ 卷子封面写的题数（如 25）。与「已录题数」不同：两者不等说明没录完"),
    )
    total_score = models.DecimalField(
        _("卷面总分"), max_digits=5, decimal_places=1, null=True, blank=True,
    )

    source_file = models.ForeignKey(
        "media.Asset", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("原始文件"),
        help_text=_("原卷 PDF/图片的 asset；删文件不影响已录入的题目"),
    )
    source_batch = models.ForeignKey(
        "ingest.IngestBatch", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="exam_papers", verbose_name=_("录入批次"),
        help_text=_(
            "★★ 框选录入用的 ingest 批次。录一套卷常常跨天（25 题录不完），"
            "必须有个服务端锚点能回到原来的页表与行坐标——"
            "只记在浏览器里，换台机器或清了缓存就得把整卷重新 OCR 一遍"
        ),
    )

    verified = models.BooleanField(
        _("已人工校对"), default=False,
        help_text=_("★★ 只有已校对的卷子进考点画像——残缺真题会算错「考了几次」"),
    )
    note = models.CharField(_("备注"), max_length=200, blank=True, default="")

    objects = OrgScopedManager()

    class Meta:
        verbose_name = verbose_name_plural = _("真题卷")
        db_table = "exam_paper"
        ordering = ["-year", "-id"]
        indexes = [
            models.Index(fields=["org", "course", "year"], name="idx_exam_paper_course_year"),
            models.Index(fields=["org", "verified"], name="idx_exam_paper_verified"),
            models.Index(fields=["org", "folder"], name="idx_exam_paper_folder"),
        ]
        constraints = [
            # ★ 同一机构内不许两套同课程同年同名的卷子：重复录入是最高频的
            #   数据质量问题，且它**不会报错**——只会在画像里把次数算成两倍。
            models.UniqueConstraint(
                fields=["org", "course", "year", "title"],
                condition=models.Q(deleted_at__isnull=True),
                name="uq_exam_paper_org_course_year_title",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.year or '—'} {self.title}"


# ══════════════════════════════════════════════════════════════
#  3. 卷内题目
# ══════════════════════════════════════════════════════════════


class ExamItemQuerySet(SoftDeleteQuerySet):
    """卷内题目查询集。

    ★ 机构隔离走 `paper__org_id`，**不在 `exam_item` 上再存一份 org**：
      两份真源会在「paper.org=A、item.org=B」时分叉，而这种分叉不报错，
      只会在某一次跨机构查询里把别人的真题算进本校画像。

    ★★ 还要求**卷子本身没被软删**。删卷不会级联删题（题目留着可恢复），
      若这里不过滤，一套删掉的卷子里的题会继续进考点画像 ——
      「这套卷我明明删了，怎么统计里还有 10 次」。这种错不报错，只是数不对。
    """

    def for_org(self, org_id: int) -> ExamItemQuerySet:
        if not org_id:
            raise OrgScopeRequired(
                f"ExamItem.objects.for_org() 需要有效的 org_id，收到 {org_id!r}"
            )
        return self.filter(
            paper__org_id=org_id, paper__deleted_at__isnull=True
        )


class ExamItemManager(models.Manager.from_queryset(ExamItemQuerySet)):  # type: ignore[misc]
    def get_queryset(self) -> ExamItemQuerySet:
        return super().get_queryset().filter(deleted_at__isnull=True)

    def for_org(self, org_id: int) -> ExamItemQuerySet:
        return self.get_queryset().for_org(org_id)


class ExamItem(SoftDeleteModel):
    """卷内一道题（**不是**题库成员）。"""

    paper = models.ForeignKey(
        ExamPaper, on_delete=models.CASCADE, related_name="items",
        verbose_name=_("所属试卷"),
    )
    seq = models.PositiveSmallIntegerField(
        _("卷内题号"), validators=[MinValueValidator(1)],
        help_text=_("★ 卷面题号，不是数组下标：真题常按 1、2、3… 编，跳号是正常的"),
    )
    question_type = models.CharField(
        _("题型"), max_length=20, choices=QuestionType.choices,
    )

    stem_text = models.TextField(
        _("题干原文"), help_text=_("★ 原样照录，不做改写；改写过就不能拿来算命题规范了"),
    )
    options = models.JSONField(
        _("选项原文"), default=list, blank=True,
        help_text=_(
            "`[{label, text}]`，原样照录。★ 存原文而不是拆成 QuestionOption："
            "选项一旦结构化就成了题库成员，还会把真题拖进组卷池"
        ),
    )
    answer_text = models.TextField(_("答案"), blank=True, default="")
    analysis_text = models.TextField(_("解析"), blank=True, default="")

    cognitive_level = models.CharField(
        _("认知层级"), max_length=20, choices=CognitiveLevel.choices,
        blank=True, default="",
        help_text=_("★★ 空串 = **未标**，与四档并列统计但不混入任何一档"),
    )
    difficulty_p = models.DecimalField(
        _("难度系数"), max_digits=4, decimal_places=3, null=True, blank=True,
        help_text=_("卷面有标注才记（0~1）；没有就留空，不猜"),
    )
    score = models.DecimalField(
        _("分值"), max_digits=5, decimal_places=1, null=True, blank=True,
    )
    figure_layout = models.CharField(
        _("题干配图排列"),
        max_length=16,
        blank=True,
        default="",
        db_default="",
        help_text=_("与题库 Question.figure_layout 共用同一套取值：'' / below / right / grid2"),
    )

    source_ref = models.JSONField(
        _("来源位置"), default=dict, blank=True,
        help_text=_(
            "框选录入时记下 `{page, bbox}`。★ 它的用途不是审计，是**回看**："
            "录入页要把「这一页哪几题已经框过」画出来，"
            "标「已校」时也要能核对「卷面 25 题是不是都框到了」。"
            "没有它，老师只能靠自己记，重复框同一题会撞题号 409"
        ),
    )

    #: ★ 采纳 AI 校对建议的留痕（P1-1/P1-2）。
    #:
    #:   形状 `{field: {"before": 采纳前的原文, "audit_id": 审计 id,
    #:                "count": 最终采纳了几条, "at": ISO 时间}}`。
    #:
    #: ★★ 为什么必须存 `before`（而不是只存审计 id）：
    #:
    #:   真题库的**全部价值**在于「这是命题规范的 ground truth」。
    #:   一旦 AI 改过字，这段文本就不再是原文；而「改过」这件事
    #:   在文本本身里**看不出来**（改的正是形近字，肉眼几乎无差）。
    #:   没有 `before`，将来想复算「按原文统计的考点画像」时，
    #:   原文已经不可恢复 —— 这与 V-56 是同一族缺陷（写进去了，看不出被改过）。
    #:
    #: ★ 它是 JSON 而不是一列一字段：字段集合会变（题干/选项/答案/解析），
    #:   每加一个就加一列会让这张表随功能膨胀。
    ai_applied = models.JSONField(
        _("AI 采纳留痕"), default=dict, blank=True,
        help_text=_("`{field: {before, audit_id, count, at}}`；画像与导出回看原文用"),
    )
    is_exemplar = models.BooleanField(
        _("AI 学习标杆"), default=False, db_default=False,
        help_text=_("标星的高质量真题，AI 生题时优先召回作为出题范例"),
    )
    exemplar_note = models.CharField(
        _("标杆出题要点"), max_length=300, blank=True, default="", db_default="",
        help_text=_("简短标注这道真题值得 AI 学习的设问方式、情境或陷阱设计"),
    )

    knowledge_nodes = models.ManyToManyField(
        "knowledge.KnowledgeNode", through="ExamItemNode",
        related_name="exam_item_refs", verbose_name=_("知识点"),
        blank=True,
    )
    figures = models.ManyToManyField(
        "media.Asset", through="ExamItemFigure",
        related_name="exam_item_refs", verbose_name=_("配图"),
        blank=True,
    )

    objects = ExamItemManager()

    class Meta:
        verbose_name = verbose_name_plural = _("真题题目")
        db_table = "exam_item"
        ordering = ["paper_id", "seq"]
        constraints = [
            models.UniqueConstraint(
                fields=["paper", "seq"],
                condition=models.Q(deleted_at__isnull=True),
                name="uq_exam_item_paper_seq",
            ),
        ]
        indexes = [
            models.Index(fields=["paper", "seq"], name="idx_exam_item_paper_seq"),
            models.Index(fields=["cognitive_level"], name="idx_exam_item_level"),
            models.Index(fields=["question_type"], name="idx_exam_item_type"),
        ]

    def __str__(self) -> str:
        return f"{self.paper_id}#{self.seq}"


class ExamItemNode(models.Model):
    """真题 ↔ 知识点。★ 人工归，不用 AI 猜——归错会让画像直接跑偏。"""

    item = models.ForeignKey(
        ExamItem, on_delete=models.CASCADE, related_name="node_links",
        verbose_name=_("真题题目"),
    )
    knowledge_node = models.ForeignKey(
        "knowledge.KnowledgeNode", on_delete=models.CASCADE,
        related_name="exam_item_links", verbose_name=_("知识点"),
    )
    is_primary = models.BooleanField(
        _("主考点"), default=False,
        help_text=_("一道真题可能涉及多个点，主考点用于「这题算在哪个点上」"),
    )

    class Meta:
        verbose_name = verbose_name_plural = _("真题知识点关联")
        db_table = "exam_item_node"
        constraints = [
            models.UniqueConstraint(
                fields=["item", "knowledge_node"], name="uq_exam_item_node",
            ),
        ]
        indexes = [
            models.Index(fields=["knowledge_node", "item"], name="idx_exam_item_node_rev"),
        ]


class ExamItemFigure(models.Model):
    """真题 ↔ 配图。

    ★ 只记「这道题有没有图」，图是什么、画得对不对不在这里判——
      真题图不参与绘图质量闭环，那是 `figure` app 的事。
    """

    item = models.ForeignKey(
        ExamItem, on_delete=models.CASCADE, related_name="figure_links",
        verbose_name=_("真题题目"),
    )
    asset = models.ForeignKey(
        "media.Asset", on_delete=models.PROTECT, related_name="exam_item_figure_links",
        verbose_name=_("图片资源"),
    )
    caption = models.CharField(_("图注"), max_length=100, blank=True, default="")

    class Meta:
        verbose_name = verbose_name_plural = _("真题配图关联")
        db_table = "exam_item_figure"
        constraints = [
            models.UniqueConstraint(
                fields=["item", "asset"], name="uq_exam_item_figure",
            ),
        ]


# ══════════════════════════════════════════════════════════════
#  4. 命题规范
# ══════════════════════════════════════════════════════════════


class ExamSpec(SoftDeleteModel):
    """课程级命题规范（一期一条）。

    ★ 用 JSON 存文字规则而不是拆成列：规则要能由教研组随时改、随时加，
      拆列意味着每加一条规则就要一次迁移。代价是没法按单条规则查询——
      而本期的用法只有「取出来整份注入出题」，不需要按条查。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.PROTECT, related_name="exam_specs",
        verbose_name=_("机构"),
    )
    course = models.ForeignKey(
        "knowledge.Course", on_delete=models.CASCADE, related_name="exam_specs",
        verbose_name=_("课程"),
    )

    rules = models.JSONField(
        _("规范内容"), default=dict,
        help_text=_("形态见 24 号 §5.3；空 dict 视为未配置，接口会返回默认 6 条"),
    )
    derived_from = models.JSONField(
        _("统计来源"), default=dict, blank=True,
        help_text=_("{paper_ids, item_count, generated_at}，用于追溯这份规范从哪批真题来"),
    )
    updated_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("最后修改人"),
    )

    objects = OrgScopedManager()

    class Meta:
        verbose_name = verbose_name_plural = _("命题规范")
        db_table = "exam_spec"
        constraints = [
            models.UniqueConstraint(
                fields=["org", "course"],
                condition=models.Q(deleted_at__isnull=True),
                name="uq_exam_spec_org_course",
            ),
        ]

    def __str__(self) -> str:
        return f"spec:{self.org_id}/{self.course_id}"


# ══════════════════════════════════════════════════════════════
#  7. 整卷校对建议（P1-3）
# ══════════════════════════════════════════════════════════════


class ExamSuggestionStatus(models.TextChoices):
    """建议的生命周期。

    ★ 只有三个值，且**没有**「待定」之外的中间态：一条建议要么还没人看，
      要么被采纳进原文，要么被老师判为「这条不该改」。
      加第四态（比如 `EXPIRED`）没有必要 —— 过期与否取决于原文有没有被改，
      那件事在采纳时用 `before` 逐字比对就能判出来（见 `build_applied_text`），
      存一条状态反而会出现「状态说待处理、实际早已失效」的错位。
    """

    PENDING = "PENDING", "待处理"
    ADOPTED = "ADOPTED", "已采纳"
    IGNORED = "IGNORED", "已忽略"


class ExamProofreadSuggestion(models.Model):
    """整卷批量校对产出的一条建议（P1-3）。

    为什么落表，而不是塞进 `TaskRun.result`
    ----------------------------------------
    `TaskRun.result` 是**受理凭据的摘要**，`task_runs.bump()` 更新它时是
    「整体读-改-写、后写覆盖先写」（见该模块注释），本来就不是给聚合数据用的。
    一套卷 40 题 × 5 个字段扫下来可能上百条建议，塞进去有三个后果：
    单行 JSON 过大拖慢每一次任务列表查询、无法按状态筛选、无法统计采纳率。

    ★★ 与 `TaskRun` 的关系是**弱引用**（`run_id` 是普通整数，不设外键）：
      `TaskRun` 会被 `prune_task_runs` 定期清理（它是凭据，不是业务数据），
      而建议是业务数据 —— 清理凭据不该连带删掉「这道题有个错字没处理」。
      设成外键（哪怕 `SET_NULL`）也会在清理时扫这张表。

    为什么 `before`/`after` 都要存
    ------------------------------
    只存偏移的话，老师看到的是「第 12~14 字」，得自己回原文里数。
    而这两段文字还兼着**过期判据**的作用：采纳时拿 `before` 与原文
    `[start,end)` 逐字比，不等就说明老师中途改过这段（`EXAM.ITEM_AI_STALE`）。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.PROTECT, related_name="exam_suggestions",
        verbose_name=_("机构"),
    )
    paper = models.ForeignKey(
        ExamPaper, on_delete=models.CASCADE, related_name="ai_suggestions",
        verbose_name=_("所属试卷"),
    )
    item = models.ForeignKey(
        ExamItem, on_delete=models.CASCADE, related_name="ai_suggestions",
        verbose_name=_("所属题目"),
    )

    #: 产出这批建议的任务 id。★ 弱引用，见类文档。
    run_id = models.IntegerField(
        _("任务 id"), default=0, db_index=True,
        help_text=_("`TaskRun.id` 的弱引用；0 表示不是批量校对产出的"),
    )

    #: `stem` / `answer` / `analysis` / `option:A`
    field = models.CharField(_("字段"), max_length=20)

    #: 偏移指向 `field` 的**原文**（不是脱敏文本）。★ 为什么不用 `start` 作列名：
    #:   `start` 在 SQL 里是保留字意味的关键词，PG 上不加引号会报错。
    char_start = models.PositiveIntegerField(_("起始偏移"))
    char_end = models.PositiveIntegerField(_("结束偏移"))

    before_text = models.TextField(_("原文片段"))
    after_text = models.TextField(_("建议文本"))

    kind = models.CharField(
        _("类别"), max_length=10,
        choices=[("GLYPH", "字形"), ("CONTENT", "内容")], default="CONTENT",
        help_text=_("字形级可一键全勾（认错字），内容级必须逐条看（可能改原意）"),
    )
    reason = models.CharField(
        _("理由"), max_length=200, blank=True, default="",
        help_text=_("★ 200 是刻意的上限：界面上只显示一行，更长的理由没人读"),
    )
    confidence = models.DecimalField(
        _("置信度"), max_digits=4, decimal_places=3, default=0,
        help_text=_("0~1；与 `difficulty_p` 同一精度口径"),
    )

    status = models.CharField(
        _("状态"), max_length=10,
        choices=ExamSuggestionStatus.choices,
        default=ExamSuggestionStatus.PENDING,
    )

    created_at = models.DateTimeField(_("产出时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    objects = OrgScopedManager()

    class Meta:
        verbose_name = verbose_name_plural = _("整卷校对建议")
        db_table = "exam_proofread_suggestion"
        ordering = ["paper_id", "item_id", "char_start"]
        indexes = [
            models.Index(
                fields=["paper", "status"], name="idx_exam_sug_paper_status"),
            models.Index(fields=["item", "field"], name="idx_exam_sug_item_field"),
        ]
        constraints = [
            # ★ 同一批次内同一条建议只落一次。
            #   任务被重投时（`acks_late` 已关，但人工重新点一次也会重跑），
            #   没有这条约束就会出现「同一条错字出现两遍」——
            #   老师会以为有两处错，采纳第一条后第二条立刻变成过期建议。
            models.UniqueConstraint(
                fields=["run_id", "item", "field", "char_start"],
                name="uq_exam_sug_run_item_field_start",
            ),
        ]

    def __str__(self) -> str:
        return f"sug:{self.item_id}/{self.field}@{self.char_start}"
