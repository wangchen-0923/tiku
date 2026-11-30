"""批改（客观题、填空、主观题录分） · 输入校验与输出序列化。

★ 禁止放业务规则（业务规则在 services）。

★ 输出里**不含** `paper_item.snapshot_json`：
  批改界面只需要题号、题型、分数与学生答案；
  题干全文由「试卷预览」接口提供，不必在这里重复。
"""

from __future__ import annotations

from rest_framework import serializers

from apps.grading.models import ScoreResult


class ScoreResultSerializer(serializers.ModelSerializer):
    """评分输出。"""

    seq = serializers.IntegerField(
        source="paper_item.seq", read_only=True, default=0)
    section_title = serializers.CharField(
        source="paper_item.section_title", read_only=True, default="")
    question_type = serializers.CharField(
        source="paper_item.question.type", read_only=True, default="")
    student_name = serializers.CharField(
        source="student.real_name", read_only=True, default="")
    is_final = serializers.BooleanField(read_only=True)
    score_ratio = serializers.FloatField(read_only=True)
    state_label = serializers.SerializerMethodField()
    #: ★ 学生作答（归一化后的短文本）——「查看详情」要显示「他答了什么」
    student_answer = serializers.SerializerMethodField()
    #: ★ 标准答案文本（取自卷面快照，快照随卷冻结）
    correct_answer = serializers.SerializerMethodField()

    class Meta:
        model = ScoreResult
        fields = [
            "id", "assignment_id", "student_id", "student_name",
            "paper_item_id", "seq", "section_title", "question_type",
            "response_id",
            "score", "max_score", "score_ratio", "is_correct",
            "method", "confidence", "state", "state_label", "is_final",
            "score_points", "deduction_reasons",
            "student_answer", "correct_answer",
            "graded_at", "confirmed_at", "created_at", "updated_at",
        ]

    def get_state_label(self, obj) -> str:
        from apps.common.labels import score_state_label

        return score_state_label(obj.state)

    def get_student_answer(self, obj) -> str:
        """学生答了什么。

        ★ `answer_normalized` 已经是**还原到原题字母**的形态
          （乱序已在写入时还原），所以可以直接拿来看；
          填空题则是逐空文本的 JSON 串。
        """
        resp = obj.response
        if resp is None:
            return ""
        return (resp.answer_normalized or resp.answer_raw or "")[:200]

    def get_correct_answer(self, obj) -> str:
        """标准答案文本（`snapshot.answer_text`）。"""
        snap = getattr(obj.paper_item, "snapshot_json", None) or {}
        return str(snap.get("answer_text") or "")[:200]


class AutoGradeAssignmentSerializer(serializers.Serializer):
    """整卷自动批改输入。"""

    #: 不传则批改该任务下所有**已交卷**的学生
    student_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_null=True)
    #: 多选题部分分（默认关闭；必须由老师显式确认）
    allow_partial = serializers.BooleanField(required=False, default=False)
    partial_factor = serializers.FloatField(
        required=False, default=0.5, min_value=0.0, max_value=1.0)
    subject = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=20)


class ManualScoreSerializer(serializers.Serializer):
    """人工录分输入。

    ★ 整题（一道题 N 个小问）可以只给总分（`score`），也可以按小问给
      （`sub_scores`）。两者混传且不一致会被服务层拒掉 —— 静默取其中一个
      会让「界面显示 8 分、库里 7 分」，而这种分叉不会报错。
    """

    student_id = serializers.IntegerField()
    paper_item_id = serializers.IntegerField()
    # ★ 给了 `sub_scores` 时总分由各问求和，`score` 可以不传
    score = serializers.FloatField(min_value=0.0, required=False, allow_null=True)
    #: `{"2": 3, "3": 2}` —— 键是小问序号（JSON 的键只能是字符串）
    sub_scores = serializers.DictField(
        child=serializers.FloatField(min_value=0.0),
        required=False, allow_null=True,
    )
    reason = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=500)

    def validate(self, attrs):
        if attrs.get("score") is None and not attrs.get("sub_scores"):
            raise serializers.ValidationError(
                {"score": "请给出分数（整题可按 sub_scores 逐问给）"})
        return attrs


class ConfirmScoreSerializer(serializers.Serializer):
    """确认单条评分输入。"""

    modified = serializers.BooleanField(required=False, default=False)
    reason = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=500)


class ConfirmClassSerializer(serializers.Serializer):
    """批量确认输入。

    ★ `max_count` 是一道**误点防线**：
      「一键确认全班」是个危险动作（它会把机器不确定的当成已确认的），
      所以给一个上限。超过时**拒绝并告知数量**，
      让老师改成分批或先去处理待确认队列。
    """

    reason = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=500)
    max_count = serializers.IntegerField(
        required=False, default=500, min_value=1, max_value=5000)


class VoidScoreSerializer(serializers.Serializer):
    """作废评分输入。

    ★ `reason` **必填**：作废一条成绩是合规动作，
      没有理由的作废事后无法解释。
    """

    reason = serializers.CharField(max_length=500, allow_blank=False)


class ReviewScoreSerializer(serializers.Serializer):
    """主观题阅卷的评分输入（21 文档 2.4-3）。

    ★ 步长 0.5 由**前端**约束（快捷按钮 + `step`），后端只校验范围：
      后端不拦 3.25 分——中职实操题按步骤给 0.25 分是合理的，
      而「后端硬编码步长」会把它变成不可表达的规则。

    ★ 范围上限（`max_score`）在这里只能检查 ≥0，
      真正的「不得超过该题配分」在服务层按卷面配分判（`GRADING.SCORE_EXCEED_MAX`）。
    """

    student_id = serializers.IntegerField()
    paper_item_id = serializers.IntegerField()
    #: ★ 整题（一道题 N 个小问）可按小问给：此时总分由服务层按各问求和，
    #:   `score` 可以不传（传了就必须与各问之和相等，否则报错 —— 见
    #:   `enter_manual_score` 的「不一致」分支）。
    score = serializers.FloatField(
        min_value=0.0, required=False, allow_null=True)
    #: `{"2": 3, "3": 2}` —— 键是小问序号（JSON 的键只能是字符串）
    sub_scores = serializers.DictField(
        child=serializers.FloatField(min_value=0.0),
        required=False, allow_null=True,
    )
    #: 评语（最多 500 字，可选）
    reason = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=500)
    #: ★ P1：这份分数是**采纳 AI 建议**后提交的。
    #:   只影响留痕（`A_SCORE_AI_ADOPT`）与后续校准，不参与判分——
    #:   分数本身仍走同一套范围校验与审计。
    ai_adopted = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        if attrs.get("score") is None and not attrs.get("sub_scores"):
            raise serializers.ValidationError(
                {"score": "请给出分数（整题可按 sub_scores 逐问给）"})
        return attrs


class ReviewStudentsQuerySerializer(serializers.Serializer):
    """阅卷学生清单的查询参数。"""

    filter = serializers.ChoiceField(
        choices=["pending", "all"], required=False, default="pending")
    page = serializers.IntegerField(required=False, default=1, min_value=1)
    page_size = serializers.IntegerField(
        required=False, default=50, min_value=1, max_value=200)
    #: ★★ 默认**不**现生成切图（2026-11-21 改，原默认 True）。
    #:
    #:   原因是一次「打开一道题」会为整页学生逐个跑「读整页图 → 裁剪 →
    #:   存切图」，200 人的题首次进入要几十秒，而老师在那一刻只想看图。
    #:   补切图改为**按份**：批到谁就给谁补（`grade_one` 开头调
    #:   `ensure_crops_for_student_item`），一份一次整页读，成本可控。
    #:   想批量补走离线 backfill，不在 HTTP 请求里做。
    ensure_crops = serializers.BooleanField(required=False, default=False)


# ══════════════════════════════════════════════════════════════
#  错因标签（U32）
# ══════════════════════════════════════════════════════════════


class ConfirmErrorTagSerializer(serializers.Serializer):
    """教师确认错因输入。

    ★ `tags` **允许为空数组**，这不是疏忽：
      它的语义是「我看过了，这道题不属于这六类」（涂错卡、笔误）。
      必须与「还没人看」区分——前者要把 AI 线索清掉，后者要留着。
      所以这里 `required=True`（必须显式表态），但不设 `min_length`。
    """

    tags = serializers.ListField(
        child=serializers.CharField(max_length=50),
        required=True,
        allow_empty=True,
        help_text="确认的学习错因标签；空数组表示「不属于任何一类」",
    )
    note = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=500)


class JudgeErrorTagSerializer(serializers.Serializer):
    """批量 AI 判定输入。

    ★ `score_result_ids` 与 `paper_item_ids` **二选一**，不能都传：
      两者叠加时「判哪些题」的语义会耦合到无法解释
      （是先按题筛再按记录筛？还是并集？）。
    """

    score_result_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )
    paper_item_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )
    limit = serializers.IntegerField(
        required=False, min_value=1, max_value=200, default=30)

    def validate(self, attrs):
        sids = attrs.get("score_result_ids") or []
        pids = attrs.get("paper_item_ids") or []
        if sids and pids:
            raise serializers.ValidationError(
                "`score_result_ids` 与 `paper_item_ids` 只能传一个")
        return attrs


class CropTranscribeSerializer(serializers.Serializer):
    """卷面题块转录输入（P0.5）：只看图、不落分，可选成本上限。"""

    max_cost_yuan = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0,
        max_value=100.0, default=None,
    )


class JudgeFillBlankEquivSerializer(serializers.Serializer):
    """批量填空等价判定输入（P0-1）。

    与 `JudgeErrorTagSerializer` 同构：`score_result_ids` 与 `paper_item_ids`
    二选一。`force=True` 允许对已定稿记录重判（教师主动要求）。
    """

    score_result_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )
    paper_item_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )
    limit = serializers.IntegerField(
        required=False, min_value=1, max_value=200, default=30)
    force = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        sids = attrs.get("score_result_ids") or []
        pids = attrs.get("paper_item_ids") or []
        if sids and pids:
            raise serializers.ValidationError(
                "`score_result_ids` 与 `paper_item_ids` 只能传一个")
        return attrs


class CorrectAnswerSerializer(serializers.Serializer):
    """阅卷时就地更正标准答案的入参。

    ★ `answer` 用 `JSONField` 而不是按题型建 N 个序列化器：答案形状由
      题型决定，校验必须走**题库那一套**（`QuestionService._validate_answer`），
      在这里再写一遍必然分叉。这里只保证「是个 JSON 对象」。
    """

    answer = serializers.JSONField()
    #: 只影响这一份卷；勾选后才把新答案写回题库（下届复用）
    sync_to_question = serializers.BooleanField(required=False, default=False)
    #: 审计理由。可空，服务层给默认文案。
    reason = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=200)


class ScanFillBlankOneSerializer(serializers.Serializer):
    """单份扫描填空的 AI 批改入参。

    ★ 用**坐标**（学生 + 卷面题）而不是 `score_result_id`：扫描填空在
      自动批改里被整类跳过，绝大多数学生**根本没有评分行**。
      按 id 传参等于「没批过的都点不了」，那是这个功能唯一要解决的场景。
    """

    student_id = serializers.IntegerField(min_value=1)
    paper_item_id = serializers.IntegerField(min_value=1)
    #: 对「上次判定存疑」的记录重跑。默认不吃二遍成本。
    force = serializers.BooleanField(required=False, default=False)
    max_cost_yuan = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0,
        max_value=100.0, default=None,
    )


class AutoGradeOneSerializer(ScanFillBlankOneSerializer):
    """主观题自动批改入参（与扫描填空**同一组字段**）。

    ★ 刻意继承而不是重写：两条链路的入参口径必须一致（按坐标传，
      不按 `score_result_id`）——主观题同样有大量「一行都没有」的份，
      按 id 传参等于「没出过建议的都点不了」。
    """


class ScanFillBlankBatchSerializer(serializers.Serializer):
    """整题批量：这道填空题把这个班一次批完。"""

    paper_item_id = serializers.IntegerField(min_value=1)
    student_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )
    max_students = serializers.IntegerField(
        required=False, min_value=1, max_value=60, default=None,
        allow_null=True,
    )
    force = serializers.BooleanField(required=False, default=False)
    max_cost_yuan = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0,
        max_value=100.0, default=None,
    )


class ScanFillBlankJobSubmitSerializer(serializers.Serializer):
    """整卷「一键后台批改填空题」的提交参数（2026-11-21）。

    ★ `confirm_cost` 不是「我有钱」的声明，而是「我看到预估金额了」的
      确认。超预算时不带它 → 400 且**不投递**：钱一旦扣掉退不回来，
      拦在投递前是唯一有效的时点。
    """

    paper_item_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )
    force = serializers.BooleanField(required=False, default=False)
    confirm_cost = serializers.BooleanField(required=False, default=False)


class ReviewClustersQuerySerializer(serializers.Serializer):
    """同题答案聚类的查询参数（P1-8）。

    ★ 没有「套分」相关参数：聚类是只读的组织视图，
      任何批量给分都必须走人工录分入口并逐份留痕。
    """

    paper_item_id = serializers.IntegerField(min_value=1)
    #: 近邻合并门槛（字符 bigram Jaccard）。默认 0.6：
    #: 同一答案两种写法实测 ≈0.65，不同答案 ≈0.0。
    similarity_min = serializers.FloatField(
        required=False, min_value=0.1, max_value=1.0, default=0.6)


class SuggestSubjectiveScoreSerializer(serializers.Serializer):
    """主观题建议分输入（P1）。

    ★ 只有两个开关：`force`（已定稿也重新建议）与 `max_cost_yuan`
      （单次成本上限）。**没有「直接给分」的参数**——建议分不落分，
      落分一律走人工录分入口。
    """

    force = serializers.BooleanField(required=False, default=False)
    #: ★ P1：双评（两个模型独立评分 + 分歧仲裁）。成本翻倍以上，
    #:   默认关闭——大考/统考这类高利害场景才值得开。
    dual = serializers.BooleanField(required=False, default=False)
    max_cost_yuan = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0,
        max_value=100.0, default=None,
    )


class SuggestForStudentSerializer(serializers.Serializer):
    """按「哪个学生 + 哪道题」取建议（P1）。

    ★ 为什么需要这条入口（而不是只用 `/scores/{id}/ai-suggest/`）：

      主观题在教师动手之前**没有评分记录**（自动批改按设计跳过主观题），
      而建议要挂在 `ScoreResult.score_points` 上。于是「45 份全都没批过」
      这个最常见的场景下，只有按 `score_id` 的入口等于**不可用**——
      教师得先随手给个分才能取建议，那正好毁掉建议的意义。

      本入口先用 `ensure_score_row` 取/建一个 `PENDING` 空行再出建议。
      建的是空行，不是分数：`state=PENDING` 已表示「还没批」。
    """

    student_id = serializers.IntegerField(min_value=1)
    paper_item_id = serializers.IntegerField(min_value=1)
    force = serializers.BooleanField(required=False, default=False)
    dual = serializers.BooleanField(required=False, default=False)
    max_cost_yuan = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0,
        max_value=100.0, default=None,
    )


class SuggestSubjectiveScoreBatchSerializer(serializers.Serializer):
    """批量主观题建议分输入（P1）。

    与判等比量刻意更小：建议分要逐评分点推理，单份成本与耗时都更高。
    """

    score_result_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True,
    )
    paper_item_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, default=None)
    limit = serializers.IntegerField(
        required=False, min_value=1, max_value=100, default=20)
    dual = serializers.BooleanField(required=False, default=False)
    max_cost_yuan = serializers.FloatField(
        required=False, allow_null=True, min_value=0.0,
        max_value=100.0, default=None,
    )


class BatchManualScoreSerializer(serializers.Serializer):
    """批量人工录分（整列粘贴）。

    ★ 每行 =(学生, 卷面题, 分数)；逐行调用同一个 `enter_manual_score`，
      因此具备单题录分的全部契约（上限校验、幂等覆盖、改分审计）。
    """
    scores = serializers.ListField(child=serializers.DictField(), allow_empty=False)
    reason = serializers.CharField(
        required=False, allow_blank=True, default="批量录分", max_length=500)

    def validate_scores(self, value):
        for i, row in enumerate(value):
            if "student_id" not in row or "paper_item_id" not in row:
                raise serializers.ValidationError(
                    f"第 {i+1} 行缺 student_id 或 paper_item_id")
            if "score" not in row and "sub_scores" not in row:
                raise serializers.ValidationError(
                    f"第 {i+1} 行缺 score 或 sub_scores")
        return value
