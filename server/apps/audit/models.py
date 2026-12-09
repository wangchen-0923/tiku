"""审计与合规 · 数据模型。

  - `AuditLog`       操作审计
  - `DataExportLog`  数据导出记录
  - `PiiMapping`     脱敏映射表（独立、加密）

★ 三条设计要点：
  1. **成绩修改必须记录 `before` / `after`**。家长质疑分数时，
     要能回答「谁在什么时候把 78 改成了 85，理由是什么」。
  2. **`PiiMapping` 与业务表物理分离**是刻意的：便于独立加密、
     独立清理、独立授权。**值必须字段级加密（AES-GCM）存储**，
     不允许明文——否则这张表本身就是最大的数据泄露风险点。
  3. **`AuditLog` 只增不改**：不允许 update，也不走软删除。
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class AuditAction(models.TextChoices):
    """审计动作。★ 命名格式 `模块.动作`。"""

    SCORE_RESULT_MODIFY = "score_result.modify", "修改成绩"
    SCORE_RESULT_CONFIRM = "score_result.confirm", "确认成绩"
    # ★★ 2026-10-26（U32）补登记：`A_SCORE_VOID` 早就在写，但不在 choices 里。
    #   与下面 `response.superseded` 是同一类缺陷：DB 列是 varchar 照收，
    #   而 `/audit/logs/actions/` 的下拉里没有它 —— 管理员**筛不出作废操作**，
    #   列表里显示的也是英文码。作废一条评分是合规关注动作，尤其不能漏。
    SCORE_RESULT_VOID = "score_result.void", "作废评分"
    # ★ 错因标签（U32）。两个码分开，因为它们的**责任主体不同**：
    #   `ai_judge` 是系统写的（operator 为空），`confirm` 是老师拍的。
    #   合成一个码会让「这条错因是模型猜的、还是老师认的」在审计里消失 ——
    #   而这正是方案 B 要区分的那件事。
    ERROR_TAG_AI_JUDGE = "error_tag.ai_judge", "AI 错因判定"
    ERROR_TAG_CONFIRM = "error_tag.confirm", "确认错因标签"
    QUESTION_DELETE = "question.delete", "删除题目"
    QUESTION_APPROVE = "question.approve", "审核题目"
    QUESTION_STATUS_CHANGE = "question.status_change", "题目状态变更"
    # ★ 2026-11-21：阅卷时**就地更正标准答案**（写的是卷面快照，不是题库）。
    #   必须单独登记：它改的是「判分的尺子」，与「改某个学生的分」
    #   是两种责任，事后追问「这次改答案影响了哪些班」只能靠这一条筛。
    QUESTION_ANSWER_CORRECT = "question.answer_correct", "更正标准答案"
    # ★ AI 生成解析：产物是「AI 说的」，落库必须可追溯到哪次调用（call_log_id）
    QUESTION_EXPLAIN = "question.generate_explanation", "AI 生成解析"
    QUESTION_FIGURE_RECROP = "question_figure.recrop", "配图重裁"
    QUESTION_FIGURE_CONFIRM = "question_figure.confirm", "配图确认"
    QUESTION_FIGURE_DETACH = "question_figure.detach", "配图解挂"
    QUESTION_FIGURE_BATCH_CONFIRM = (
        "question_figure.batch_confirm", "批量确认配图")
    ASSIGNMENT_PUBLISH = "assignment.publish", "发布任务"
    ASSIGNMENT_CLOSE = "assignment.close", "关闭任务"
    ASSIGNMENT_SETTINGS = "assignment.settings", "修改作业设置"
    SCAN_CARD_REBIND_STUDENT = "scan_card.rebind_student", "重新指定学生"
    SHEET_TEMPLATE_CREATE = "sheet_template.create", "生成答题卡模板"
    PAPER_FINALIZE = "paper.finalize", "试卷定稿"
    CLASSROOM_STUDENT_IMPORT = "classroom_student.import", "导入名册"
    # ★ 座位表（28 文档）。两个码分开：保存是老师一个个拖出来的，
    #   一键排座是系统按学号铺的 —— 事后追问「这位置是谁定的」时，
    #   合并成一个码就答不上来。
    CLASSROOM_SEATMAP_SAVE = "classroom.seatmap_save", "保存座位表"
    CLASSROOM_SEATMAP_AUTO = "classroom.seatmap_auto", "一键排座"
    KNOWLEDGE_ENTRY_DELETE = "knowledge_entry.delete", "删除知识库条目"
    # ★ 需求 3 / `P1-18c`：AI 拆条归类经老师确认后**批量入库**。
    #   刻意**不复用** `knowledge_entry.delete`，也不借用 `question.*`：
    #   审计要能回答「这条条目是怎么进来的」——
    #   「老师手工录入」与「文档拆条入库」在事后追溯上完全是两件事。
    KNOWLEDGE_ENTRY_IMPORT = "knowledge_entry.import", "导入知识库条目"
    PROMPT_TEMPLATE_ACTIVATE = "prompt_template.activate", "启用提示词模板"
    DATA_EXPORT = "data.export", "导出数据"
    USER_LOGIN = "user.login", "登录"
    USER_PERMISSION_CHANGE = "user.permission_change", "权限变更"
    # ★ 计费（U22）：三件事都必须留痕，因为都直接动钱
    #   ① 改积分规则（单价/月配额）影响全机构的扣费口径
    #   ② 人工调账等于凭空增减余额
    #   ③ 发放月配额是批量建钱，出错会双发
    CREDIT_SETTINGS_CHANGE = "credit.settings_change", "修改积分规则"
    CREDIT_ADJUST = "credit.adjust", "积分调账"
    CREDIT_GRANT = "credit.grant", "发放月配额"
    # ★ 批次 D：给某个教师单独设月配额。它与「改积分规则」不是一回事 ——
    #   规则改的是全机构的默认值，这条改的是一个人，且不回写默认值。
    #   两者混一个码的话，「为什么张老师是 200 别人是 100」查不出来。
    CREDIT_QUOTA_CHANGE = "credit.quota_change", "修改教师月配额"
    # ★ 双通道合并修复（U29）：重新选定生效作答。
    #   它不是「改答案」，但它决定**哪条答案算数**——
    #   一次手点可能让学生的某题从 0 分变成满分，
    #   所以必须能回答「谁在什么时候把它改成了哪条」。
    #   ★ 只在真的换了生效记录时才记，幂等重算不刷审计。
    RESPONSE_MERGE = "response.merge", "重新选定生效作答"
    # ★★ 2026-10-26（U29）补登记：这个码**早就在用，却不在 choices 里**。
    #   `apps/response/services.py:165` 写的是字符串字面量
    #   `"response.superseded"`，而 `AuditAction` 没有对应项。
    #   后果是静默的：DB 列是 varchar 照收，但
    #     ① `/audit/logs/actions/` 的下拉里没有它，管理员筛不出来；
    #     ② 列表里显示的是英文码而不是「新记录被覆盖」；
    #     ③ 任何按 choices 做的校验都会漏。
    #   实测库中已有 1 条这样的记录（系统操作，operator 为空）。
    RESPONSE_SUPERSEDED = "response.superseded", "新记录被既有记录覆盖"
    # ★★ 2026-10-26（U29 顺带清理）：下面 4 个同样是「早就在写、却没登记」的码。
    #   它们原先以裸字符串写在服务层，注释还特意说明「不注册，与既有做法一致」。
    #   但那个「既有做法」本身就是缺陷：`/audit/logs/actions/` 的下拉里没有它们，
    #   管理员按动作筛选**筛不出这些操作**，列表里也显示英文码。
    #   现在由 `apps/audit/tests/test_services.py::test_no_unregistered_action_code_written_as_literal`
    #   守着，源码里再写裸码就会红。
    KNOWLEDGE_ENTRY_UPDATE = "knowledge_entry.update", "修改知识库条目"
    # ★★ 2026-12-06（方案 51）：重构候选的采纳/驳回、出处区间写入。
    #   与 `update` 分开：这三类动作都能改「AI 生题的依据」，
    #   排障时要能单独筛出「谁把候选变成正式版本」。
    KNOWLEDGE_ENTRY_REWRITE_ACCEPT = (
        "knowledge_entry.rewrite_accept", "采纳知识卡重构",
    )
    KNOWLEDGE_ENTRY_REWRITE_REJECT = (
        "knowledge_entry.rewrite_reject", "驳回知识卡重构",
    )
    KNOWLEDGE_ENTRY_SPAN_SET = (
        "knowledge_entry.span_set", "设置知识卡出处",
    )
    QUESTION_KNOWLEDGE_REVIEW = (
        "question_knowledge.review", "知识点关联审核",
    )
    PAPER_DELETE = "paper.delete", "删除试卷"
    # ★ 真题采纳 AI 校对建议（P1-2）。**一次采纳记一条**，
    #   不是一条建议记一条：老师点的是「全采纳」这个动作，
    #   审计要能回答「哪一次操作把这段话改了」，
    #   而不是「第 3 个逗号是谁改的」——后者谁也回答不了。
    #   逐条明细进 `reason`（带 count + 前若干条 before/after 摘要）。
    EXAM_ITEM_AI_APPLY = "exam_item.ai_apply", "采纳 AI 校对建议"
    USER_TRANSFER = "user.transfer", "移交教学资产"
    # ★★ 删除导入任务（R5 · 2026-11-04）。**这是硬删 + 级联**：
    #   题目/页表随批次一起没了，只有已入库的 `question` 留着。
    #   不可逆的动作必须能回答「谁在什么时候删了哪个文件」——
    #   实测事故：一条按位置取按钮的脚本删掉了 54 题 / 11 页的批次，
    #   事后只能靠同一份 PDF 的另一个解析批次逐题对照才恢复。
    INGEST_BATCH_DELETE = "ingest.batch_delete", "删除导入任务"
    # ★★ 改批次科目范围（2026-11-16）。它决定「AI 推荐知识点在哪些课里找」，
    #   收回范围时还可能**清空已挂的知识点** —— 后者是一次内容变更，
    #   必须能回答「谁把范围从 A+B 收成 A、顺带清了哪几道题」。
    INGEST_BATCH_SCOPE = "ingest.batch_scope", "修改导入科目范围"


class AuditLog(models.Model):
    """操作审计。

    ★ **只增不改**：不提供 update 入口，也不走软删除。
      审计记录可被查询但不可被修改——否则审计无意义。
    """

    org = models.ForeignKey(
        "org.Org",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="audit_logs",
        verbose_name=_("机构"),
        help_text=_("平台级操作可能为空"),
    )
    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="audit_logs",
        verbose_name=_("操作人"),
        help_text=_("为空表示系统操作"),
    )

    action = models.CharField(_("动作"), max_length=80, choices=AuditAction.choices)
    target_type = models.CharField(_("对象类型"), max_length=50)
    target_id = models.BigIntegerField(_("对象 ID"))

    before = models.JSONField(
        _("变更前"), null=True, blank=True,
        help_text=_("★ 成绩修改必须记录"),
    )
    after = models.JSONField(_("变更后"), null=True, blank=True)
    reason = models.CharField(_("理由"), max_length=200, blank=True, default="")

    ip = models.GenericIPAddressField(_("IP"), null=True, blank=True)
    user_agent = models.CharField(_("User-Agent"), max_length=300, blank=True, default="")
    request_id = models.CharField(
        _("请求 ID"), max_length=64, blank=True, default="",
        help_text=_("与日志串联，便于定位完整调用链"),
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "audit_log"
        verbose_name = _("操作审计")
        verbose_name_plural = _("操作审计")
        indexes = [
            models.Index(
                fields=["org", "-created_at"], name="idx_audit_org_time"
            ),
            models.Index(
                fields=["target_type", "target_id", "-created_at"],
                name="idx_audit_target",
            ),
            models.Index(
                fields=["action", "-created_at"], name="idx_audit_action"
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.action}→{self.target_type}:{self.target_id}"

    def save(self, *args, **kwargs):
        """★ 禁止更新：审计记录只增不改。"""
        if self.pk is not None:
            raise ValueError("审计日志不可修改（只增不改）")
        super().save(*args, **kwargs)


class ExportType(models.TextChoices):
    """导出类型。"""

    SCORE_SHEET = "SCORE_SHEET", "成绩单"
    STUDENT_REPORT = "STUDENT_REPORT", "学生报告"
    CLASS_REPORT = "CLASS_REPORT", "班级报告"
    QUESTION_BANK = "QUESTION_BANK", "题库导出"
    PRACTICE_PACK = "PRACTICE_PACK", "练习包"


class DataExportLog(models.Model):
    """数据导出日志（合规需要）。"""

    org = models.ForeignKey(
        "org.Org", on_delete=models.PROTECT, related_name="export_logs",
        verbose_name=_("机构"),
    )
    user = models.ForeignKey(
        "accounts.User", on_delete=models.PROTECT, related_name="export_logs",
        verbose_name=_("导出人"),
    )
    export_type = models.CharField(
        _("导出类型"), max_length=50, choices=ExportType.choices
    )
    scope = models.JSONField(
        _("导出范围"), default=dict, blank=True,
        help_text=_("{classroom_id, assignment_id, date_range}"),
    )
    row_count = models.IntegerField(_("记录数"), null=True, blank=True)
    file_asset = models.ForeignKey(
        "media.Asset",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="+",
        verbose_name=_("导出文件"),
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "data_export_log"
        verbose_name = _("数据导出记录")
        verbose_name_plural = _("数据导出记录")
        indexes = [
            models.Index(
                fields=["org", "-created_at"], name="idx_export_log_org_time"
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.export_type}@{self.created_at:%Y-%m-%d}"


class PiiMapping(models.Model):
    """脱敏映射表（独立、加密）。

    ★ 与业务表**物理分离**是刻意的：便于独立加密、独立清理、独立授权。

    ★★ `encrypted_value` 必须是**字段级加密（AES-GCM）后的密文**，
      不允许明文。这张表集中了全系统的 PII，一旦泄露影响最大。

    token 由 `S{sha256(value)[:10]}` 生成——确定性，因此同一姓名多次脱敏
    得到同一个 token，模型才能理解「这两个 S1a2b3c 是同一个人」。
    """

    org = models.ForeignKey(
        "org.Org", on_delete=models.CASCADE, related_name="pii_mappings",
        verbose_name=_("机构"),
    )
    token = models.CharField(
        _("脱敏 token"), max_length=64,
        help_text=_("形如 S1a2b3c4d5；由 sha256 前 10 位生成"),
    )
    field_name = models.CharField(
        _("字段名"), max_length=50,
        help_text=_("student_name / student_no / phone …"),
    )
    encrypted_value = models.BinaryField(
        _("加密值"),
        help_text=_("★ AES-GCM 密文，绝不存明文"),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(
        _("过期时间"), null=True, blank=True,
        help_text=_("到期由清理任务删除"),
    )

    class Meta:
        db_table = "pii_mapping"
        verbose_name = _("脱敏映射")
        verbose_name_plural = _("脱敏映射")
        constraints = [
            models.UniqueConstraint(
                "org", "token", "field_name", name="uq_pii_mapping"
            ),
        ]
        indexes = [
            models.Index(
                fields=["expires_at"], name="idx_pii_mapping_expiry",
                condition=models.Q(expires_at__isnull=False),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.token}:{self.field_name}"

    @property
    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return self.expires_at <= timezone.now()
