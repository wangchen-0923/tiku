"""导入流水线 · 数据模型。

  - `IngestBatch`  导入批次
  - `IngestItem`   批次中的单题（校对对象）

★ 一期范围说明：实测存量题库 **0 题含图**，配图识别降为二期。
  因此本模块的配图相关字段（`IngestItem.figure_*` 不在此表，见 `questionbank`）
  仍保留以便二期启用，但一期不写入。

★ `discard_reason` 的价值：记录**为什么丢弃这道题**，
  积累后能回答「哪类卷面识别效果差」，是优化解析算法的数据基础。
"""

from __future__ import annotations

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Value
from django.utils.translation import gettext_lazy as _

from apps.common.managers import OrgScopedManager


class IngestSourceType(models.TextChoices):
    """导入源类型。"""

    IMAGE = "IMAGE", "图片"
    PDF = "PDF", "电子版 PDF"
    PDF_SCANNED = "PDF_SCANNED", "扫描版 PDF"
    DOCX = "DOCX", "Word"
    XLSX = "XLSX", "Excel"
    MANUAL = "MANUAL", "手工录入"


class IngestBatchStatus(models.TextChoices):
    """批次状态。"""

    UPLOADED = "UPLOADED", "已上传"
    PARSING = "PARSING", "解析中"
    SEGMENTED = "SEGMENTED", "切题完成"
    REVIEWING = "REVIEWING", "校对中"
    COMPLETED = "COMPLETED", "已完成"
    FAILED = "FAILED", "失败"


class ParseStrategy(models.TextChoices):
    """解析策略。"""

    TEXT_LAYER = "TEXT_LAYER", "文本层"
    VISION = "VISION", "视觉识别"
    HYBRID = "HYBRID", "混合"


class IngestItemStatus(models.TextChoices):
    """单题校对状态。"""

    PENDING = "PENDING", "待校对"
    CONFIRMED = "CONFIRMED", "已确认"
    EDITED = "EDITED", "修改后确认"
    DISCARDED = "DISCARDED", "已丢弃"


class IngestPurpose(models.TextChoices):
    """批次用途。★ 两条动线共用一张表，但**不共用一个列表**。

    - `BANK`：上传 → 自动切题 → 逐题校对 → 入库成 `question`
    - `MANUAL`：上传 → 老师框选切题 → 直接落 `exam_item`（真题）

    为什么必须分开（而不是靠 `detected_count==0` 认出来）：
    MANUAL 批次如果也跑切题，会生成一批永远不用的 `IngestItem`，
    在「导入批次」列表里显示成「25 题待确认」——老师会以为有一批活没干。
    靠计数猜用途属于「不报错的错」，加一列是唯一可靠的做法。
    """

    BANK = "BANK", "题库导入"
    MANUAL = "MANUAL", "框选录入"


#: 供 `pipeline.start_batch()` 用的短别名（那里 lambda 太多，写全名太吵）
PURPOSE_BANK = IngestPurpose.BANK
PURPOSE_MANUAL = IngestPurpose.MANUAL


class IngestBatch(models.Model):
    """导入批次。"""

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="ingest_batches",
        verbose_name=_("机构"),
    )
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT, related_name="+",
        verbose_name=_("创建人"),
    )
    source_type = models.CharField(
        _("源类型"), max_length=20, choices=IngestSourceType.choices
    )
    file_keys = models.JSONField(
        _("源文件"), default=list, blank=True,
        help_text=_("asset id 列表"),
    )
    #: 用途。★ 必须能索引：导入列表按它过滤，而列表是最高频的查询。
    purpose = models.CharField(
        _("用途"), max_length=12, choices=IngestPurpose.choices,
        default=IngestPurpose.BANK, db_index=True,
        help_text=_("BANK=题库导入（自动切题）；MANUAL=框选录入（真题）"),
    )

    status = models.CharField(
        _("状态"), max_length=20, choices=IngestBatchStatus.choices,
        default=IngestBatchStatus.UPLOADED,
    )
    parse_strategy = models.CharField(
        _("解析策略"), max_length=20, choices=ParseStrategy.choices,
        blank=True, default="",
    )
    #: 上传时选的那门课（第七轮）。**只用于 AI 推荐知识点的候选范围**。
    #:
    #: ★★ 为什么必须落库、而不是从请求里现取：
    #:   `node` 建议跑在**后台任务**里（`ai_job`），而且老师随时可以
    #:   「重跑 AI」。没有这一列的话，重跑时课程信息已经不在请求里了，
    #:   候选只能退回「全校所有节点」—— 于是同一道题两次推荐给出
    #:   两个不同课程的节点，而界面上看不出区别。
    #:
    #: ★★ **只用于存量批次，新代码不再写这一列。** 单值列表达不了多选，
    #:   多科目范围一律写 `course_ids`；读取走 `scope_course_ids`。
    course = models.ForeignKey(
        "knowledge.Course", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+", verbose_name=_("课程"),
        help_text=_("存量兼容：单科目批次。新批次请用 course_ids"),
    )
    #: 上传时选的**科目范围**（多选）。`[]` = 全部科目。
    #:
    #: ★★ 为什么不是 `ManyToManyField`：这里的语义是「AI 推荐知识点的候选
    #:   范围」，不是一个需要反查的关系 —— 没有任何代码问「哪些批次属于这门
    #:   课」；M2M 却要多一张中间表、多一次 JOIN，还要给存量批次补行。
    #:   它与 `file_keys` 是同一种存法（JSON 列表）。
    #:
    #: ★★ 为什么不选科目就「不带过滤条件」了事：候选是
    #:   `order_by("id")[:200]`，全校 465 个节点里按 id 取前 200 条，
    #:   实测零件测量占 159 条、机械基础只剩 41 条 —— 那样「全部科目」
    #:   实际等于「只覆盖一半的科目」，而且不报错。均衡取样在
    #:   `ai_assist._candidate_rows()`。
    #:
    #: ★ `db_default` 不是多余的：`default=` 只作用于 Python 侧，生成的列是
    #:   NOT NULL 且**没有 DB 默认值**。迁移完成而进程未重启的那个窗口期
    #:   （`runserver --noreload` 下极常见），旧 ORM 的 INSERT 不带这一列 →
    #:   PG 报 not-null violation → 整条导入事务回滚 → 界面只剩「服务内部错误」。
    #:
    #: ★★ 必须传**列表** `[]`，不能传字符串 `"[]"`：
    #:   `Value("[]", output_field=JSONField())` 生成的是 `DEFAULT '"[]"'::jsonb`
    #:   —— 那是 JSON **字符串**，不是数组。读出来 `for x in "[]"` 得到 `'['`，
    #:   `int('[')` 直接崩，批次详情 500（本轮实测踩到）。
    #:   `IngestPage.symbols` 里是同一个错法，待单独订正（不在本轮范围）。
    course_ids = models.JSONField(
        _("科目范围"), default=list, blank=True,
        db_default=Value([], output_field=models.JSONField()),
        help_text=_("AI 推荐知识点的候选科目 id 列表；空 = 全部科目"),
    )

    detected_count = models.IntegerField(_("识别题数"), default=0)
    confirmed_count = models.IntegerField(_("确认入库数"), default=0)

    parse_log = models.JSONField(
        _("解析日志"), default=dict, blank=True,
        help_text=_("各阶段耗时与中间结果"),
    )
    warnings = models.JSONField(_("告警"), default=list, blank=True)

    #: 答案文件的匹配报告（`answerkey.match_items()` 产出）。
    #:
    #: ★★ **`null` 是一个有含义的值**：这个批次没有上传答案文件。
    #:   前端据此**不渲染**「答案匹配 22/25」那一行 —— 渲染成 0/0 会让老师
    #:   以为「答案一个都没配上」，从而去查一份根本不存在的答案册。
    #:   所以这里不用 `default=dict`：`{}` 与「没传文件」必须分得开。
    #:
    #: ★ 为什么单独一列而不是塞进 `parse_log`：`parse_log` 是排查用的日志袋，
    #:   而这份报告要**直接驱动界面**（汇总行、异常筛选、冲突双方值）。
    #:   界面读日志袋，就等于把日志格式变成对外契约。
    #: ★ 可空列不需要 `db_default`：老代码的 INSERT 不带这一列就是 NULL，
    #:   不会撞 NOT NULL（与 `IngestPage.symbols` 那类必填 JSON 列不同）。
    answer_match = models.JSONField(
        _("答案匹配"), null=True, blank=True, default=None,
        help_text=_("答案文件匹配报告；null = 这个批次没有答案文件"),
    )

    auto_approve = models.BooleanField(
        _("直接可用"), default=True, db_default=True,
        help_text=_("入库后是否直接设为 APPROVED（教师私有题立即可用）"),
    )
    engine = models.CharField(
        _("识别引擎"), max_length=16, default="LOCAL", db_default="LOCAL",
        help_text=_("LOCAL=本地/规则免费引擎；VISION=AI 视觉大模型整页识别"),
    )
    target_collection = models.ForeignKey(
        "questionbank.QuestionCollection", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+", verbose_name=_("目标题夹"),
    )
    default_tags = models.JSONField(
        _("统一标签"), default=list, blank=True,
        db_default=Value([], output_field=models.JSONField()),
    )
    exam_meta = models.JSONField(
        _("真题备份标记"), default=dict, blank=True,
        db_default=Value({}, output_field=models.JSONField()),
        help_text=_(
            "导题校对勾选真题标记时写入：{enabled, year, exam_type, region, title, mode(BOTH|EXAM_ONLY), backed_up_paper_id}"
        ),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(_("完成时间"), null=True, blank=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "ingest_batch"
        verbose_name = _("导入批次")
        verbose_name_plural = _("导入批次")
        indexes = [
            models.Index(
                fields=["org", "status", "-created_at"], name="idx_ingest_batch_org"
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"批次{self.pk}({self.source_type})"

    @property
    def confirm_rate(self) -> float:
        """确认率。★ 低确认率说明解析质量差。"""
        if not self.detected_count:
            return 0.0
        return self.confirmed_count / self.detected_count

    @property
    def scope_course_ids(self) -> list[int]:
        """AI 候选的科目范围。`[]` = **全部科目**。

        ★★ 这是唯一读法，不要分别去读 `course_ids` / `course`：
          新批次只有 `course_ids`，存量批次只有 `course`。哪一处漏了另一种
          形态，表现都是「明明选了两门课，AI 只在一门里找」—— 推荐结果
          看着正常、只是偏差，界面上没有任何异常可看。
        """
        raw = self.course_ids or []
        ids = [int(x) for x in raw if x] if raw else []
        if ids:
            return ids
        # 存量批次：第七轮只存了单值。空 `course` 仍是「全部科目」（旧行为）。
        if self.course_id:
            return [int(self.course_id)]
        return []


class IngestPage(models.Model):
    """批次的**页级**中间结果：页图 + 该页的 OCR 行表（含 bbox）。

    ★★ 为什么必须落库（P0-1 三个硬缺口之一）：
      框选切题是「上传之后的第 N 次请求」——老师打开第 3 页、框了 5 次。
      在此之前行坐标只活在 `start_batch()` 的栈上，源文件读完就丢，
      于是要么每次框选重开 PDF 重跑 OCR（20 页扫描件是分钟级），
      要么拿不到行坐标、框吸附不了任何东西（框歪 2px 就带进下一行）。

    ★ 坐标口径：**一律图 px**（渲染 DPI 见 `dpi` 字段，默认 200）。
      文本层 PDF 的行 bbox 是 **PDF 点**，入这张表前必须过
      `pages.pts_to_px()` 换算 —— 不换算会整体偏移且不报错。

    ★ `asset` 用 SET_NULL 而不是 PROTECT：页图是**可重生成的派生件**，
      它挡住 `Asset` 清理就等于给媒体回收加了个永久钉子
      （V-62 那族：`PROTECT` 让清理脚本删不掉东西）。置空后按源文件重渲染即可。
    """

    batch = models.ForeignKey(
        IngestBatch, on_delete=models.CASCADE, related_name="pages",
        verbose_name=_("导入批次"),
    )
    page_no = models.PositiveIntegerField(_("页码"), validators=[
        MinValueValidator(1)
    ])
    asset = models.ForeignKey(
        "media.Asset", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("页图"),
    )
    width = models.IntegerField(_("宽 px"), default=0)
    height = models.IntegerField(_("高 px"), default=0)
    dpi = models.SmallIntegerField(_("渲染 DPI"), default=200)

    lines = models.JSONField(
        _("行表"), default=list, blank=True,
        help_text=_("[{text, bbox:[x0,y0,x1,y1], y}]，bbox 为图 px"),
    )
    #: ★★ 行内符号位图（P5 · 符号字典的**落点**）。
    #:
    #:   这批 5×8pt 的小图不是配图、也不是公式，是**单个制图符号**（批次 2688
    #:   的 15 张是 φ）。它们既不能 OCR 认（RapidOCR 认文字行，不认单字图形），
    #:   也不能进 `images`（会去「悬挂/拆分/裁剪」一个符号）。
    #:
    #:   所以把**出现位置**留在这里，由老师标注一次（「这是 φ」），
    #:   同一个 `key` 在全卷、以及**后续任何一份卷子**里都直接套用。
    #:   存位置而不是只存文本的理由：文本落在题干哪个字符位置取决于版面，
    #:   存了位置才说得清「这 15 处分别在哪」，也才画得出提示。
    #:
    #:   ★ 坐标口径与 `lines` **一致**（图 px），前端同一个画布直接叠。
    #:     混口径会整块偏移且不报错（`pages.pts_to_px` 的注释）。
    #:   ★★ `db_default` 不是多余的：Django 的 `default=` **只作用于 Python 侧**，
    #:     生成的列是 `NOT NULL` 且**没有 DB 默认值**。于是「库已经迁移、进程还是
    #:     旧代码」的那个窗口期（`runserver --noreload` 下极常见：改完模型忘了重启），
    #:     旧 ORM 的 INSERT 不带这一列 → PG 直接
    #:     `null value in column "symbols" violates not-null constraint`
    #:     → 整个导入事务回滚 → 界面只显示「服务内部错误」，连批次都不留。
    #:     实测：19:34 加的这列，10:00 启动的进程在 20:37 上传就 500 了。
    #:     带 `db_default` 后，旧代码写入会由 PG 填 `[]`，两个版本能共存。
    #:
    #:   ★★★ 必须是 `Value([])`（**空列表**），不是 `Value("[]")`（字符串）。
    #:     写成字符串时迁移模板会渲染成 `DEFAULT '"[]"'::jsonb` —— 那是一个
    #:     **JSON 字符串**而不是 JSON 数组：`for x in "[]"` 会按字符迭代、
    #:     `int('[')` 直接崩。`IngestBatch.course_ids` 已经踩过一次
    #:     （V-157：存量 4 行批次详情 500）。此处 0007 迁移写的就是字符串形态，
    #:     因存量 10 行都由 ORM 写入（`default=list` 生效）才没当场炸；
    #:     但「PG 填默认值」这条路径一直是有毒的，0012 迁移一并订正。
    symbols = models.JSONField(
        _("行内符号"), default=list, blank=True,
        db_default=Value([], output_field=models.JSONField()),
        help_text=_("[{key, bbox:[x0,y0,x1,y1], w, h, text}]，bbox 为图 px"),
    )

    auto_approve = models.BooleanField(
        _("直接可用"), default=True, db_default=True,
        help_text=_("入库后是否直接设为 APPROVED（教师私有题立即可用）"),
    )
    engine = models.CharField(
        _("识别引擎"), max_length=16, default="LOCAL", db_default="LOCAL",
        help_text=_("LOCAL=本地/规则免费引擎；VISION=AI 视觉大模型整页识别"),
    )
    target_collection = models.ForeignKey(
        "questionbank.QuestionCollection", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+", verbose_name=_("目标题夹"),
    )
    default_tags = models.JSONField(
        _("统一标签"), default=list, blank=True,
        db_default=Value([], output_field=models.JSONField()),
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ingest_page"
        verbose_name = _("导入页")
        verbose_name_plural = _("导入页")
        constraints = [
            models.UniqueConstraint(
                fields=["batch", "page_no"], name="uq_ingest_page_batch_no"
            ),
        ]
        ordering = ["batch_id", "page_no"]

    def __str__(self) -> str:
        return f"批次{self.batch_id} 第{self.page_no}页"


class IngestItem(models.Model):
    """批次中的单题（校对对象）。"""

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="+", verbose_name=_("机构")
    )
    batch = models.ForeignKey(
        IngestBatch, on_delete=models.CASCADE, related_name="items",
        verbose_name=_("导入批次"),
    )
    seq = models.IntegerField(_("批次内序号"))

    raw_segment = models.JSONField(
        _("切题原始结果"), default=dict,
        help_text=_("解析器输出的原始结构，校对页据此渲染"),
    )
    source_ref = models.JSONField(
        _("来源定位"), default=dict, blank=True,
        help_text=_("{page, bbox, line_range}"),
    )
    confidence = models.DecimalField(
        _("切题置信度"), max_digits=4, decimal_places=3, null=True, blank=True
    )

    status = models.CharField(
        _("状态"), max_length=20, choices=IngestItemStatus.choices,
        default=IngestItemStatus.PENDING,
    )
    question = models.ForeignKey(
        "questionbank.Question",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="ingest_items",
        verbose_name=_("入库题目"),
        help_text=_("确认后写入"),
    )
    discard_reason = models.CharField(
        _("丢弃原因"), max_length=200, blank=True, default="",
        help_text=_("★ 用于分析哪类卷面识别效果差"),
    )

    reviewed_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("校对员"),
    )
    reviewed_at = models.DateTimeField(_("校对时间"), null=True, blank=True)

    auto_approve = models.BooleanField(
        _("直接可用"), default=True, db_default=True,
        help_text=_("入库后是否直接设为 APPROVED（教师私有题立即可用）"),
    )
    engine = models.CharField(
        _("识别引擎"), max_length=16, default="LOCAL", db_default="LOCAL",
        help_text=_("LOCAL=本地/规则免费引擎；VISION=AI 视觉大模型整页识别"),
    )
    target_collection = models.ForeignKey(
        "questionbank.QuestionCollection", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+", verbose_name=_("目标题夹"),
    )
    default_tags = models.JSONField(
        _("统一标签"), default=list, blank=True,
        db_default=Value([], output_field=models.JSONField()),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "ingest_item"
        verbose_name = _("导入单题")
        verbose_name_plural = _("导入单题")
        constraints = [
            models.UniqueConstraint("batch", "seq", name="uq_ingest_item_seq"),
        ]
        indexes = [
            models.Index(fields=["batch", "seq"], name="idx_ingest_item_batch"),
            models.Index(fields=["batch", "status"], name="idx_ingest_item_status"),
        ]
        ordering = ["batch", "seq"]

    def __str__(self) -> str:
        return f"{self.batch_id}#{self.seq}"

    @property
    def needs_review(self) -> bool:
        return self.status == IngestItemStatus.PENDING


# ══════════════════════════════════════════════════════════
#  符号字典（P5）—— 标注一次，全批复用
# ══════════════════════════════════════════════════════════


class IngestSymbol(models.Model):
    """**符号字典**：`symbol_key` → 人话（例如「φ」）。

    ★★ 为什么必须落库、而不是每份卷子各标一次：
      同一个符号（φ、≤、±、▽）一张卷子里出现十几次，下一份卷子还会再出现。
      逐张 OCR 认不出（实测 15 张：13 张空、2 张猜成 '1' 和 'm'），
      而且**猜错比认不出更糟** —— 老师看不出哪个字是猜的。

    ★ 键是 `symbol_key`，即**内在位图字节的 sha1**（`extract._symbol_key`），
      不是位置：位置每次导入都变，字节不变。这也意味着**换分辨率、
      换渲染 dpi 都能复用**。

    ★ 不按 `org` 之外的维度隔离：同一所学校里两个老师对 φ 的标注应当共用，
      否则「标注一次」这句话就是假的。跨机构不共享（各校用的符号体系不同）。

    ★ 不做 `SoftDeleteModel`：字典条目没有业务状态，删了就是没标注过。
      真正的风险是**标注错了** —— 那是 `text` 的更新，不是删除。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="ingest_symbols",
        verbose_name=_("机构"),
    )
    symbol_key = models.CharField(
        _("符号指纹"), max_length=64, db_index=True,
        help_text=_("内在位图字节的 sha1；不是位置，换 dpi 也能复用"),
    )
    text = models.CharField(
        _("符号文本"), max_length=32,
        help_text=_("老师给的写法，如「φ」「≤」「±」。不是 OCR 猜的"),
    )
    #: 这个符号被套用过多少次（每次标注追加，不做覆盖式重置）。
    #: ★ 它是「这个标注帮到了多少处」的度量，不是业务字段，删掉不影响判据。
    uses = models.PositiveIntegerField(_("复用次数"), default=0)
    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("标注人"),
    )
    auto_approve = models.BooleanField(
        _("直接可用"), default=True, db_default=True,
        help_text=_("入库后是否直接设为 APPROVED（教师私有题立即可用）"),
    )
    engine = models.CharField(
        _("识别引擎"), max_length=16, default="LOCAL", db_default="LOCAL",
        help_text=_("LOCAL=本地/规则免费引擎；VISION=AI 视觉大模型整页识别"),
    )
    target_collection = models.ForeignKey(
        "questionbank.QuestionCollection", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+", verbose_name=_("目标题夹"),
    )
    default_tags = models.JSONField(
        _("统一标签"), default=list, blank=True,
        db_default=Value([], output_field=models.JSONField()),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ingest_symbol"
        verbose_name = _("导入符号")
        verbose_name_plural = _("导入符号")
        constraints = [
            models.UniqueConstraint(
                fields=["org", "symbol_key"], name="uq_ingest_symbol_org_key",
            ),
        ]
        indexes = [
            models.Index(fields=["org", "symbol_key"],
                         name="idx_ingest_symbol_org_key"),
        ]

    def __str__(self) -> str:
        return f"{self.text}@{self.symbol_key[:8]}"
