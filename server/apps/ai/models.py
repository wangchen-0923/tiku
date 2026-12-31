"""AI 编排 · 数据模型。

  - `AIPromptTemplate`  提示词模板（版本化，只能新增）
  - `AICallLog`         AI 调用日志（**数据资产源头**）
  - `AIFeedback`        教师对 AI 输出的修正
  - `KBRetrievalLog`    知识库检索日志

★ 四条设计要点：
  1. **`AICallLog.request_payload` 必须已脱敏**。这里存的是实际发出去的
     内容，绝不是原始含 PII 的payload——否则脱敏形同虚设。
  2. **`response_raw` 永不丢弃**。厂商原始返回留档，便于事后复核
     「是模型错了还是我们解析错了」。
  3. **`reject_reason` 三值必须区分**：`KB_EMPTY`（空召回）、
     `KB_INSUFFICIENT`（条目不足）、`MODEL_INSUFFICIENT`（模型自述依据不足）。
     混在一起就无法归因防幻觉到底拦住了什么。
  4. **`KBRetrievalLog.ai_call_log` 必须关联**。否则 `result_accepted`
     只能靠时间窗口回填，同题多次生成时会串号（见 14 文档 D-13）。
"""

from __future__ import annotations

from django.db import models
from django.db.models import Value
from django.utils.translation import gettext_lazy as _

from apps.common.constants import (
    GradeBand,
    PromptTemplateStatus,
)
from apps.common.managers import OrgScopedManager


# ══════════════════════════════════════════════════════════════
#  AI 任务与状态
# ══════════════════════════════════════════════════════════════


class AITask(models.TextChoices):
    """AI 能力任务。

    ★★ 取值**必须**与 `apps.ai.routing.ALL_TASKS` 及各任务文档一致。

      我第一版在这里用了 `gen_question` / `cite_evidence` /
      `estimate_difficulty` / `gen_distractor`，而 `routing.py`
      与 06 文档用的是 `generate_question` / `kb_cite` /
      `calibrate_difficulty` / `design_distractors`——**两套名字**。

      为什么它一直没报错：`AICallLog.objects.create()` **不跑**
      `full_clean()`，`choices` 只是声明。于是
      `AICallLog.task` 里存的是 `routing` 那套，而 `choices`
      声明的是另一套。后果：

        · admin 按任务筛选时列出的选项**永远匹配不到任何记录**
        · `full_clean()` 校验会失败（导入/清洗脚本里会炸）
        · 排障时按 `task="gen_question"` 查日志返回 0 条 ——
          而实际有几百条，只是名字是 `generate_question`

      ★ 权威来源是 06 文档（也是 `routing.py` 的实现），所以改这里。
        `verify_ai_orchestrator.py` 里有断言守着两处不再分叉。
    """

    # ── 八项能力（06 文档 9.x）──
    OCR_QUESTION = "ocr_question", "识别题目"
    TAG_QUESTION = "tag_question", "知识点打标"
    POLISH_STEM = "polish_stem", "题干润色"
    # ── OCR 校对（P1-1）──
    #
    # ★★ **不复用 `polish_stem`**，尽管两者都是「对一段题干文本下手」：
    #
    #   · 润色**允许**改写风格（把「如图所示」改成「如下图所示」是可以的）
    #   · 校对**只允许**改「不是原意」的字（末/未、断行粘连），
    #     改一个措辞就把这道题从「命题规范的 ground truth」变成
    #     「AI 写过的东西」，而真题的价值全部在原文上
    #
    #   共用一条模板，收紧校对那侧会让润色变得畏手畏脚；
    #   放松润色那侧会让校对开始改写原文。**改一处坏两处**。
    PROOFREAD_OCR = "proofread_ocr", "OCR 校对"
    # ── 按真题风格优化题干（A3）──
    #
    # ★★ 第三类，**两个都不复用**：
    #   · `polish_stem`     —— 泛化润色，没有任何「参照对象」，改完像谁不知道
    #   · `proofread_ocr`   —— 只许改错字，不许动措辞
    #   本场景的目的是「让自编题读起来像真实统考卷」：**有参照样本**（来自
    #   `exam_item.stem_text`）、允许改句式、但**保护性判据比润色更严**
    #   （数字/单位/公式/术语序列不许变）。三者的失败语义也不同，
    #   混用会让「改错了」和「没改成」分不清。
    POLISH_STEM_STYLE = "polish_stem_style", "按真题风格优化题干"
    # ── 解析优化（A4）──
    #
    # ★ 与 `gen_explanation` 不同：那个是「从无到有」，这个可能**已有解析**，
    #   只补推理步骤、不删关键结论。空/非空两种行为共用这一条场景，
    #   由 payload 的 `mode` 区分 —— 因为它们的保护性判据是同一套。
    OPTIMIZE_EXPLANATION = "optimize_explanation", "解析优化"
    GEN_EXPLANATION = "gen_explanation", "生成解析"
    DESIGN_DISTRACTORS = "design_distractors", "生成干扰项"
    CALIBRATE_DIFFICULTY = "calibrate_difficulty", "难度校准"
    GENERATE_QUESTION = "generate_question", "AI 生题"
    KB_CITE = "kb_cite", "知识库引证"
    # ── 生成后校验（P1-B）──
    #
    # ★★ 单独成一个任务，**不复用** `generate_question`：
    #   两者成本与失败语义完全不同 —— 生题失败 = 一道题都没有；
    #   反查失败 = 题照常在，只是少一个质量信号。
    #   混在一个任务里，成本报表看不出「反查花了多少」，
    #   而它正是「1.3 倍成本」这笔账的唯一凭据。
    #
    # ★ 归 `TEXT_TASKS`（不另开一组）：它发生在**题目编辑阶段**
    #   （生成后、审核前），输入输出都是文本，与生成同类。
    VERIFY_ANSWER = "verify_answer", "答案反查校验"
    # ── 支撑能力 ──
    EMBED_TEXT = "embed_text", "文本向量化"
    EXTRACT_FIGURES = "extract_figures", "配图识别"
    VERIFY_FIGURE_BINDING = "verify_figure_binding", "配图归属校验"
    FILL_BLANK_EQUIV = "fill_blank_equiv", "填空等价判定"
    # ── P0.5 题块精确裁切接通 ──
    # ★ 真看图：图来自 SubjectiveCrop 的精确 mm 题块（+ 大题框上下文），
    #   归视觉组、走 vision 模型与视觉限流，绝不降到文本模型假装看过。
    GRADING_CROP_TRANSCRIBE = "grading_crop_transcribe", "卷面题块转录（视觉）"
    #: ★ P1：主观题逐评分点建议分。**只产建议，不落分**——
    #:   输出写进 `ScoreResult.score_points["ai_suggest"]`，
    #:   `score` / `state` / `method` 一律不动（教师确认后才生效）。
    SUBJECTIVE_SCORE_SUGGEST = "subjective_score_suggest", "主观题评分建议"
    # ── 知识库运营 ──
    # ★ 需求 3 / `P1-18c`：把一份文档拆成多个条目 + 自动归类（8 种类型）
    #   + 建议知识点关联。★ 它是**知识库导入**任务，不是「编辑题目阶段」
    #   的文本任务（`TEXT_TASKS` 那句注释：只在新建/编辑题目阶段使用），
    #   所以在 `routing.py` 里单独归到 `KB_IMPORT_TASKS`。
    PARSE_KB_DOCUMENT = "parse_kb_document", "文档拆条归类"
    #: ★ 2026-12-05：切块前的原文整理。抽取器给的文本常带页眉页脚、
    #:   断行、OCR 错字；不先整理就按标题切，块边界会碎在句子中间。
    #:   ★ 与 `parse_kb_document` 分开：整理只清洗原文、不拆知识点，
    #:     失败语义也不同（整理失败 = 这份资料不能进入切块，不是少几条候选）。
    NORMALIZE_KB_SOURCE = "normalize_kb_source", "资料原文整理"
    #: ★ 2026-12-06（方案 49 §B3.1）：语义回挂。
    #:   规则判不了「这条卡讲的是不是这块原文」——条目是 30–80 字的概括，
    #:   块是 167–1400 字的原文，字面重合天然低（实测限域后 top1 最高 0.41）。
    #:   ★ AI 只产出「建议 + 块内原句证据」，落库由规则按阈值执行。
    MOUNT_KB_BLOCK = "mount_kb_block", "知识卡语义回挂"
    #: ★ 2026-12-06（方案 49 §B3.2）：切块边界语义确认。
    #:   ★ AI **不产出文本**，只产出「合并 / 保持」决策——原文一字不改。
    SPLIT_KB_BOUNDARY = "split_kb_boundary", "切块边界语义确认"
    #: ★ 2026-12-06（方案 49 §B3.3）：原文修订。
    #:   ★ 只治 B/C 级块；产出「建议 + 依据」，落库由规则执行（五道防护）。
    REVISE_KB_SOURCE = "revise_kb_source", "资料原文修订"
    #: ★ 2026-12-06（方案 51 §5）：依据原文**重构知识卡正文**。
    #:   只产候选（`KnowledgeEntryRewrite`），采纳才升版——所以它属于
    #:   知识库治理链，不是生题链。
    REFORGE_KB_ENTRY = "reforge_kb_entry", "知识卡正文重构"
    #: ★ 2026-12-07（方案 51 §五 第 ③ 环）：复核「这段讲的是不是这张卡」。
    #:   输入是段落 + 同任务卡清单，产出 MATCH / MISMATCH——不产文本。
    MATCH_KB_ENTRY = "match_kb_entry", "段落与卡匹配复核"
    # ── 批改后的学情判定（U32）──
    #
    # ★ 它**不是**「编辑题目阶段」的文本任务（见 `TEXT_TASKS` 那句注释），
    #   所以单独归 `routing.GRADING_TASKS`：输入是「题目 + 标准答案 +
    #   学生答案」，产出是错因候选，既不读也不写题目。
    #
    # ★★ 产出**只是待核实线索**（`tag_source=AI`），不直接进统计。
    #    见 `apps/grading/error_tags.py` 的口径表。
    JUDGE_ERROR_TAG = "judge_error_tag", "错因判定"
    # ── 单题重切（2026-11-05 第六轮第 7 项）──
    #
    # ★★ **不复用 `ocr_question`**，尽管两者都是「把一段卷面文字变成题目」：
    #
    #   · `ocr_question` 的输入是**整份卷子的行表**，任务是「切开」——
    #     它要决定在哪里分段，输出是 N 道题；
    #   · 本场景的输入是**老师刚框住的一小块**，边界已经由人给定，
    #     任务是「这一块到底是什么」——题干？带选项的整题？材料引子？
    #     它**只输出一道题**，并且必须回答「这块里是不是还有更小的问」。
    #
    #   共用模板会让模型分不清「切」与「认」：实测同一条 prompt 里
    #   既给 `questions[]` 又给单个字段，模型会把一整块拆成多题再塞回来，
    #   而这正好是老师点「重新切题」想修的那个毛病。
    #
    # ★ 归 `TEXT_TASKS`：输入是**已经识别好的行表**（`IngestPage.lines`），
    #   不重新读图 —— 与 `ocr_question` 的文本模式同源，不额外上传附件。
    RESEGMENT_QUESTION = "resegment_question", "单题重切"
    # ── 单题重切 · 视觉增强（2026-11-10 需求 4）──
    #
    # ★★ 与 `resegment_question` **分成两个任务**，不是给它加一个开关：
    #
    #   · `resegment_question` 读的是 `IngestPage.lines`（OCR 行表），
    #     模型看不到图。行表里 `φ80h7` 早被拆成 `φ80` + `h7`，
    #     上下偏差被拍成一行 —— 公式在到达模型之前就已经错了，
    #     再聪明的提示词也补不回来；
    #   · 本场景把**框选区域的图像**一起发给多模态模型，让它看图重认，
    #     目标是「公式、上下偏差、公差代号、分数、根式」能写成 TeX。
    #
    #   两者的成本差一个量级（视觉模型单价高、限流走 vision 桶），
    #   失败语义也不同（视觉没接通 vs 文本没接通）。混成一个任务，
    #   成本报表看不出「增强识别花了多少」，限流也会把它算进文本桶。
    #
    # ★ 归 `VISION_TASKS`（队列 p0_critical、限流 vision）：
    #   它确实读图，与 `ocr_question` 同类。
    RESEGMENT_VISION = "resegment_vision", "单题增强识别（视觉）"
    INGEST_PAGE_VISION = "ingest_page_vision", "整页试卷视觉识别"
    # ── 字段格式规范（2026-11-10 需求 2）──
    #
    # ★★ **不复用 `proofread_ocr`**：那个的边界是「只改不是原意的字」，
    #   连措辞都不许动；本场景要动的恰恰是**格式**——标点、空格、
    #   全半角、单位与数值之间的排法、公式写法（`φ` → `$\varphi$`）。
    #   合成一条，收紧格式就没法校错字，放松又会让校对开始改格式。
    #
    # ★ 也**不复用 `polish_stem_style`**：那个改写**题干句式**，本场景
    #   一个字都不许改写内容，只许统一写法。
    FORMAT_FIELDS = "format_fields", "选项/答案格式规范"
    # ── 智能组卷辅助（方案 64）──
    PLAN_PAPER_BLUEPRINT = "plan_paper_blueprint", "组卷蓝图规划"
    AUDIT_PAPER_SEMANTICS = "audit_paper_semantics", "试卷语义审校"
    GENERATE_VARIANT_QUESTION = "generate_variant_question", "组卷变式题生成"
    EXPLAIN_PAPER_DESIGN = "explain_paper_design", "试卷命题说明"

    # ── 旧名别名（**只读**，新数据不许再写）──
    #
    # ★ 保留它们是为了让「已经落库的旧记录」在代码里仍可被引用。
    #   一旦确认生产库里没有旧值，就该删掉这一段。
    GEN_DISTRACTOR = "gen_distractor", "（旧名）生成干扰项"
    ESTIMATE_DIFFICULTY = "estimate_difficulty", "（旧名）难度估计"
    GEN_QUESTION = "gen_question", "（旧名）AI 生题"
    CITE_EVIDENCE = "cite_evidence", "（旧名）引证"


#: 已被规范名取代的旧名 → 规范名。
#:
#: ★★ 必须放在**类外**：`TextChoices` 的类体里每个赋值都会变成
#:   一个枚举成员，`dict` 不是 `str`，直接
#:   `TypeError: {'gen_distractor': ...} is not a string`。
AITASK_LEGACY_ALIASES: dict[str, str] = {
    "gen_distractor": "design_distractors",
    "estimate_difficulty": "calibrate_difficulty",
    "gen_question": "generate_question",
    "cite_evidence": "kb_cite",
}


def normalize_ai_task(task: str) -> str:
    """把旧任务名规范成新名。

    ★ 读历史 `AICallLog` 时用得到：旧记录里存的是旧名，
      而排障查询写的是新名，不归一化就查不到。
    """
    return AITASK_LEGACY_ALIASES.get(task, task)


class AICallStatus(models.TextChoices):
    """AI 调用状态。"""

    SUCCESS = "SUCCESS", "成功"
    FAILED = "FAILED", "失败"
    TIMEOUT = "TIMEOUT", "超时"
    SCHEMA_INVALID = "SCHEMA_INVALID", "输出不符合 Schema"
    RATE_LIMITED = "RATE_LIMITED", "被限流"
    REJECTED_NO_KB = "REJECTED_NO_KB", "无知识库依据，主动拒绝"
    #: ★ P1：单次调用超过业务给定的成本上限（`AIRequest.max_cost_yuan`）。
    #:   必须与 `FAILED` 区分——「嫌贵不调」不是「调了失败」。
    COST_CAP_EXCEEDED = "COST_CAP_EXCEEDED", "超出单次成本上限"


class AIRejectReason(models.TextChoices):
    """★ 拒绝生成的原因，三值**必须可区分**。"""

    KB_EMPTY = "KB_EMPTY", "空召回：检索一条都没命中"
    KB_INSUFFICIENT = "KB_INSUFFICIENT", "条目不足：少于门禁要求"
    MODEL_INSUFFICIENT = "MODEL_INSUFFICIENT", "模型自述依据不足"


# ══════════════════════════════════════════════════════════════
#  14.1 ai_prompt_template
# ══════════════════════════════════════════════════════════════


class AIPromptTemplate(models.Model):
    """提示词模板。

    ★ `version` 只增不改：已产生的 `AICallLog` 记录了 `prompt_version`，
      原地改模板会让历史日志无法复现当时的效果。
    """

    org = models.ForeignKey(
        "org.Org",
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="prompt_templates",
        verbose_name=_("机构"),
        help_text=_("为空表示平台默认模板"),
    )

    key = models.CharField(
        _("模板 key"), max_length=120,
        help_text=_("如 jxzc.secondary_vocational.gen_question"),
    )
    subject = models.CharField(_("课程编码"), max_length=20, blank=True, default="")
    grade_band = models.CharField(
        _("学段"), max_length=20, choices=GradeBand.choices,
        default=GradeBand.SECONDARY_VOCATIONAL,
    )
    task = models.CharField(_("任务"), max_length=40, choices=AITask.choices)

    system_prompt = models.TextField(_("系统提示词"))
    user_prompt = models.TextField(
        _("用户提示词"), help_text=_("含 {{变量}} 占位符")
    )
    output_schema = models.JSONField(_("输出 Schema"), default=dict, blank=True)
    glossary = models.JSONField(
        _("术语表"), default=dict, blank=True,
        help_text=_("强制用词，如「屈服强度」不得写作「屈服极限」"),
    )
    few_shot = models.JSONField(_("少样本示例"), default=list, blank=True)
    kb_injection = models.JSONField(
        _("知识库注入配置"), default=dict, blank=True,
        help_text=_('{types:[...], top_k:5, min_weight:0.3}'),
    )

    version = models.IntegerField(_("版本"), default=1)
    status = models.CharField(
        _("状态"), max_length=20, choices=PromptTemplateStatus.choices,
        default=PromptTemplateStatus.DRAFT,
    )
    metrics = models.JSONField(
        _("效果指标"), default=dict, blank=True,
        help_text=_("{accept_rate, avg_latency_ms, citation_invalid_rate}"),
    )

    created_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+", verbose_name=_("创建人"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "ai_prompt_template"
        verbose_name = _("提示词模板")
        verbose_name_plural = _("提示词模板")
        constraints = [
            models.UniqueConstraint(
                "org", "key", "version", name="uq_prompt_template"
            ),
            # ★ 同一 (org, key) 下只能有一个 ACTIVE
            models.UniqueConstraint(
                "org", "key", name="uq_prompt_template_active",
                condition=models.Q(status=PromptTemplateStatus.ACTIVE),
            ),
        ]
        indexes = [
            models.Index(
                fields=["task", "status"], name="idx_prompt_task_status"
            ),
        ]
        ordering = ["key", "-version"]

    def __str__(self) -> str:
        return f"{self.key} v{self.version}"


# ══════════════════════════════════════════════════════════════
#  14.2 ai_call_log
# ══════════════════════════════════════════════════════════════


class AICallLog(models.Model):
    """AI 调用日志（数据资产源头）。

    ★ 这张表是后续所有 AI 优化的依据：提示词迭代靠 `AIFeedback`，
      成本控制靠 `cost_yuan`，防幻觉效果靠 `reject_reason` 与
      `citation_valid`。
    """

    org = models.ForeignKey(
        "org.Org",
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="ai_call_logs",
        verbose_name=_("机构"),
    )
    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="ai_call_logs",
        verbose_name=_("发起人"),
    )

    task = models.CharField(_("任务"), max_length=40, choices=AITask.choices)
    provider = models.CharField(_("厂商"), max_length=50)
    model = models.CharField(_("模型"), max_length=50)
    prompt_template_key = models.CharField(
        _("模板 key"), max_length=120, blank=True, default=""
    )
    prompt_version = models.IntegerField(_("模板版本"), null=True, blank=True)

    # ── 幂等 ──
    idempotency_key = models.CharField(
        _("幂等键"), max_length=200, blank=True, default="", db_index=True,
        help_text=_("配合 SUCCESS 状态做幂等；仅成功时允许复用结果"),
    )

    # ── 请求（★ 已脱敏）──
    request_payload = models.JSONField(
        _("请求内容"), default=dict,
        help_text=_("★ 已脱敏后的实际请求，不是原始含 PII 的内容"),
    )
    request_images = models.JSONField(_("请求图片"), default=list, blank=True)

    # ── 响应 ──
    response_raw = models.JSONField(
        _("厂商原始返回"), null=True, blank=True,
        help_text=_("★ 永不丢弃：便于复核「模型错了」还是「解析错了」"),
    )
    response_parsed = models.JSONField(
        _("结构化结果"), null=True, blank=True
    )
    schema_valid = models.BooleanField(_("Schema 校验通过"), null=True, blank=True)

    # ── 知识库依据（防幻觉的关键证据）──
    kb_entry_ids = models.JSONField(
        _("注入的知识条目"), default=list, blank=True
    )
    kb_hit_count = models.IntegerField(
        _("检索命中数"), default=0,
        help_text=_("0 表示空召回——此时必须拒绝生成"),
    )
    citation_valid = models.BooleanField(_("引用校验通过"), null=True, blank=True)

    # ── 计量 ──
    input_tokens = models.IntegerField(_("输入 token"), null=True, blank=True)
    output_tokens = models.IntegerField(_("输出 token"), null=True, blank=True)
    cost_yuan = models.DecimalField(
        _("成本(元)"), max_digits=12, decimal_places=6, null=True, blank=True,
        help_text=_(
            "★ 6 位小数，不是 4 位。4 位时一次便宜模型的调用"
            "（约 0.000026 元）会被截断成 0，成本报表长期低估，"
            "且与积分账本（4 位积分 = 更细的元）对账永远差一点。"
        ),
    )
    latency_ms = models.IntegerField(_("耗时(ms)"), null=True, blank=True)

    # ── 结果 ──
    status = models.CharField(_("状态"), max_length=20, choices=AICallStatus.choices)
    reject_reason = models.CharField(
        _("拒绝原因"), max_length=30, choices=AIRejectReason.choices,
        blank=True, default="",
        help_text=_("★ 仅 REJECTED_NO_KB 时有值；三种原因必须可区分"),
    )
    fallback_used = models.BooleanField(_("使用了降级"), default=False)
    error_message = models.TextField(_("错误信息"), blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "ai_call_log"
        verbose_name = _("AI 调用日志")
        verbose_name_plural = _("AI 调用日志")
        indexes = [
            models.Index(
                fields=["org", "task", "-created_at"], name="idx_ai_log_org_task"
            ),
            models.Index(
                fields=["status"], name="idx_ai_log_status"
            ),
            models.Index(
                fields=["idempotency_key"], name="idx_ai_log_idem",
                condition=~models.Q(idempotency_key=""),
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.task}/{self.model}@{self.created_at:%m-%d %H:%M}"

    @property
    def was_rejected_for_kb(self) -> bool:
        """是否因知识库依据不足被拒绝。★ 防幻觉生效的证据。"""
        return self.status == AICallStatus.REJECTED_NO_KB

    @property
    def total_tokens(self) -> int:
        return (self.input_tokens or 0) + (self.output_tokens or 0)


# ══════════════════════════════════════════════════════════════
#  14.3 ai_feedback
# ══════════════════════════════════════════════════════════════


class AIFeedbackAction(models.TextChoices):
    """教师处置动作。"""

    ACCEPTED = "ACCEPTED", "直接采纳"
    MODIFIED = "MODIFIED", "修改后采纳"
    REJECTED = "REJECTED", "拒绝"


class AIFeedbackSource(models.TextChoices):
    """这条反馈是**谁记的**（G 组：切题训练自动化）。

    ★★ 为什么必须区分（不是冗余字段）：
      `MANUAL` = 老师在训练页逐条判定。它准确，但**只有老师专门去训练页
      才会有** —— 而老师的时间花在「把这一批录完」上，不是在做标注。
      于是训练页常年没数据，画像停在「样本不足」。
      `AUTO`   = 老师在校对页改了配图归属，系统顺手记一条。它来自真实动作，
      不额外占老师一秒钟 —— 这就是「在确认题目的过程中自动完成训练」。

    ★ 两者**不许混在一个数字里**报：AUTO 的量会远大于 MANUAL，
      混起来等于用自动记录冒充「老师认可的训练集」，而 AUTO 里必然有
      「老师只是顺手调一下、不算判错」的噪声。训练页要分开列，
      发布提示词时的门槛只认 MANUAL（见 `training.MIN_FIXES_FOR_DRAFT`）。
    """

    MANUAL = "MANUAL", "老师判定"
    AUTO = "AUTO", "系统记录"


class FeedbackReason(models.TextChoices):
    """教师**为什么要改**（P6 切题训练的唯一原因口径）。

    ★★ 为什么必须是枚举、且只有这一份定义：
      训练页的立足点是「按原因聚合出错误画像」——「漏切 8 次」
      这个数字只有在各类原因**互斥且穷尽**时才有意义。
      前后端各写一份字符串表，迟早出现「前端叫 MULTI_CUT、后端叫 OVER_SPLIT」，
      而表现只是聚合数字变小，**不报错**。

    ★ 每一条都对应**一种改法**，不是一种说法：
      `MISSED`         → 补一个框（题没被切出来）
      `OVER_SPLIT`     → 合并（一道题被切成两半）
      `OVER_CUT`       → 删掉多出来的题块（页脚/页眉/装饰行被当成题）
      `BOUNDARY`       → 拖边界（题切出来了，但带上了上一题的尾巴）
      `TYPE`           → 改题型下拉
      `GROUP`          → 题组没识别出来（小题被当成独立题）
      `CAPTION`        → 图注/表标题被并进题干
      `FIGURE_ATTACH`  → 配图挂错了挂载点（G 组：题干图/选项图/材料图判错）
      `OTHER`          → 以上都不是

    ★ `OVER_SPLIT`（一道题被切成两半）与 `OVER_CUT`（多切出非题内容）
      必须分开：前者要合并，后者要删除，处置动作相反。
      合成一个「多切」会让训练页给出错误的修正建议。

    ★★ `FIGURE_ATTACH` 是**第八类**（G 组新增）。为什么单列而不塞进
      `CAPTION`：两者处置动作不同 —— `CAPTION` 改的是题干文字（剥掉图注），
      `FIGURE_ATTACH` 改的是**图挂在哪**（配图归属），ground truth 也不同
      （一个是文本，一个是 `attach_point`）。合成一类会让 few_shot 里
      混进两种无法对齐的示例结构。
    """

    MISSED = "MISSED", "漏切（该切的没切出来）"
    OVER_SPLIT = "OVER_SPLIT", "切碎了（一题被切成多块）"
    OVER_CUT = "OVER_CUT", "多切了（非题内容被切成题）"
    BOUNDARY = "BOUNDARY", "边界偏（带上别的题）"
    TYPE = "TYPE", "题型错"
    GROUP = "GROUP", "题组没识别"
    CAPTION = "CAPTION", "图注/表标题干扰"
    FIGURE_ATTACH = "FIGURE_ATTACH", "配图挂错（挂载点判错）"
    OTHER = "OTHER", "其它"


class AIFeedback(models.Model):
    """教师对 AI 输出的修正。

    ★ 这是**提示词迭代的唯一依据**——没有这张表，AI 质量提升只能靠猜。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="ai_feedbacks",
        verbose_name=_("机构"),
    )
    ai_call_log = models.ForeignKey(
        AICallLog,
        # ★★ P6（2026-11-02）：CASCADE → SET_NULL，并允许为空。
        #   切题有**纯规则**通道（`segment_questions` 的 Level0/1 不调 AI），
        #   老师在训练页判定「对 / 错」时根本没有 `AICallLog` 可挂。
        #   原来的 `null=False` 逼着调用方二选一：要么塞一条假 call_log
        #   （污染成本与命中率报表），要么不记反馈（训练页没有数据）。
        #   两条都比「允许为空」糟 —— 空白的语义是「这条判定与某次 AI 调用无关」，
        #   与「日志被清理了」（SET_NULL）可区分：前者建的时候就 null，
        #   后者是删日志时被置空。
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="feedbacks",
        verbose_name=_("AI 调用"),
    )
    task = models.CharField(_("任务"), max_length=40, choices=AITask.choices)

    business_type = models.CharField(
        _("业务类型"), max_length=30,
        help_text=_("question / question_figure / score_result / knowledge_entry"),
    )
    business_id = models.BigIntegerField(_("业务 ID"))

    ai_output = models.JSONField(_("AI 原始输出"), default=dict)
    final_output = models.JSONField(_("最终采用"), default=dict)
    diff = models.JSONField(
        _("差异"), default=list, blank=True,
        help_text=_("[{path, from, to}]"),
    )
    action = models.CharField(
        _("处置"), max_length=20, choices=AIFeedbackAction.choices
    )

    # ── 为什么改（P6 切题训练）──
    # ★★ `db_default` 是**给窗口期兜底**的，不是多余：Django 的 `default=`
    #   只作用于 Python 侧，列在 PG 里是 `NOT NULL` 且**没有 DEFAULT**。
    #   「库已迁移、进程还是旧代码」时旧 ORM 的 INSERT 不带这两列 → 直接
    #   `null value in column "reason" violates not-null constraint`
    #   （实测：`ingest_page.symbols` 就是这么让上传切题 500 的）。
    #   带上之后两个版本能共存，部署也不必卡在「先重启还是先迁移」上。
    reason = models.CharField(
        _("修正原因"), max_length=20, choices=FeedbackReason.choices,
        blank=True, default="", db_default="", db_index=True,
        help_text=_(
            "★ 只有「修正」类反馈才有值。「采纳」不填原因 —— "
            "给采纳也记原因会把错误画像算歪（没出错的样子和出错一样）"
        ),
    )
    reason_note = models.CharField(
        _("原因补充"), max_length=200, blank=True, default="", db_default="",
        help_text=_(
            "★ 200 字上限不是随手写的：PG 的 varchar 超长会抛 DataError "
            "让整个事务回滚（V-83），而写入方在序列化器里就该截断"
        ),
    )
    # ★★ G 组（2026-11-03）：这条反馈是谁记的（MANUAL / AUTO）。
    #   ★ `db_default` 必须给 —— 不给的后果是**上传切题整片 500**（V-84 同型）：
    #     PG 里该列 `NOT NULL` 且无 DEFAULT，而「库已迁移、进程还是旧代码」
    #     的窗口期内旧 ORM 的 INSERT 不带这一列 → 违反非空约束 → 事务回滚 →
    #     **整批题一行都不留**。给了 db_default，旧进程照旧能写，部署不必
    #     卡在「先重启还是先迁移」上。
    #   ★ 默认 `MANUAL`：存量记录全是老师在训练页判的，默认成 AUTO 会把
    #     历史判定错标成自动记录（反之则只影响新数据，且新数据都会显式传）。
    source = models.CharField(
        _("来源"), max_length=10, choices=AIFeedbackSource.choices,
        blank=True, default=AIFeedbackSource.MANUAL,
        db_default=AIFeedbackSource.MANUAL, db_index=True,
        help_text=_(
            "★ MANUAL = 老师在训练页判定；AUTO = 系统从校对动作里自动记录。"
            "两者在训练页分开统计，发布提示词的门槛只认 MANUAL"
        ),
    )
    #: 自动记录（AUTO）经老师确认/否决后的状态。★ MANUAL 恒为空。
    review_state = models.CharField(
        _("复核状态"), max_length=12, blank=True, default="", db_default="",
        db_index=True,
        help_text=_(
            "★ 空 = 待复核；CONFIRMED = 老师认这是判错；REJECTED = 不算判错"
            "（顺手调整）。AUTO 记录要经复核才进画像，否则噪声会被当证据"
        ),
    )
    teacher = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT, related_name="ai_feedbacks",
        verbose_name=_("教师"),
    )

    created_at = models.DateTimeField(auto_now_add=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "ai_feedback"
        verbose_name = _("AI 反馈")
        verbose_name_plural = _("AI 反馈")
        indexes = [
            models.Index(
                fields=["task", "action", "-created_at"], name="idx_ai_feedback_task_action"
            ),
            models.Index(
                fields=["business_type", "business_id"], name="idx_ai_feedback_business"
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.task}/{self.action}"


# ══════════════════════════════════════════════════════════════
#  14.4 kb_retrieval_log
# ══════════════════════════════════════════════════════════════


class KBRetrievalLog(models.Model):
    """知识库检索日志。

    ★ `ai_call_log` 关联**必须有**（见 14 文档 D-13）：
      否则 `result_accepted` 只能靠时间窗口回填，同题多次生成时会串号。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="kb_retrieval_logs",
        verbose_name=_("机构"),
    )
    ai_call_log = models.ForeignKey(
        AICallLog,
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="kb_retrievals",
        verbose_name=_("AI 调用"),
        help_text=_("★ 关联本次调用，用于精确回填采纳结果"),
    )
    task = models.CharField(_("任务"), max_length=40, choices=AITask.choices)

    query_text = models.TextField(_("检索内容"), blank=True, default="")
    hit_ids = models.JSONField(
        _("命中条目"), default=list, blank=True,
        help_text=_("[{entry_id, score}]"),
    )
    hit_count = models.IntegerField(
        _("命中数"), default=0, help_text=_("0 = 空召回")
    )
    used_ids = models.JSONField(
        _("实际注入条目"), default=list, blank=True
    )
    result_accepted = models.BooleanField(
        _("结果被采纳"), null=True, blank=True,
        help_text=_("由 ai_call_log 精确回填，非时间窗口推断"),
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "kb_retrieval_log"
        verbose_name = _("知识库检索日志")
        verbose_name_plural = _("知识库检索日志")
        indexes = [
            models.Index(
                fields=["org", "task", "-created_at"], name="idx_kb_retrieval_task"
            ),
            models.Index(
                fields=["ai_call_log"], name="idx_kb_retrieval_call"
            ),
            # ★ 空召回率看板
            models.Index(
                fields=["org", "task"], name="idx_kb_retrieval_empty",
                condition=models.Q(hit_count=0),
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.task}:{self.hit_count}"

    @property
    def is_empty(self) -> bool:
        """空召回。★ 空召回时必须拒绝生成。"""
        return self.hit_count == 0
