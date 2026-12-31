"""真题库 · 序列化器。

★ 只做「字段 → JSON」与**形状**校验（类型、必填、选项结构）。
  业务判据（重复卷、残缺卷、题号冲突、跨课程挂点）一律在 `services.py`——
  放两份的话，HTTP 路径收紧、批量导入路径放松，而这种不一致不报错。
"""

from __future__ import annotations

from rest_framework import serializers

from apps.common.constants import CognitiveLevel, QuestionType

from .models import ExamItem, ExamPaper, ExamSuggestionStatus, ExamType


class ExamPaperSerializer(serializers.ModelSerializer):
    """试卷输出。"""

    course_name = serializers.CharField(source="course.name", read_only=True, default="")
    exam_type_display = serializers.CharField(
        source="get_exam_type_display", read_only=True
    )
    # ★ 已录题数**现算**，不存字段：存了就要在每次增删题时同步，
    #   漏一处就永久偏（本项目最熟的一类缺陷）。列表页由视图 annotate 传入。
    recorded_count = serializers.SerializerMethodField()
    exemplar_count = serializers.SerializerMethodField()
    #: ★ 显式声明：ModelSerializer 对 FK 只会给 `source_batch`（返回 id），
    #:   而前端要的是 `source_batch_id` 这个名字（与 `source_file_id` 对齐）。
    source_batch_id = serializers.IntegerField(read_only=True, allow_null=True)
    folder_id = serializers.IntegerField(read_only=True, allow_null=True)
    folder_name = serializers.CharField(source="folder.name", read_only=True, default="")

    class Meta:
        model = ExamPaper
        fields = [
            "id", "course_id", "course_name", "folder_id", "folder_name",
            "title", "exam_type", "exam_type_display",
            "year", "region",
            "item_count", "recorded_count", "exemplar_count", "total_score",
            "source_file_id", "source_batch_id", "verified", "note",
            "created_at", "updated_at",
        ]

    def get_recorded_count(self, obj: ExamPaper) -> int:
        annotated = getattr(obj, "recorded_count", None)
        if isinstance(annotated, int):
            return annotated
        return obj.items.count()

    def get_exemplar_count(self, obj: ExamPaper) -> int:
        annotated = getattr(obj, "exemplar_count", None)
        if isinstance(annotated, int):
            return annotated
        return obj.items.filter(is_exemplar=True).count()


class ExamPaperWriteSerializer(serializers.Serializer):
    """试卷写入。`year` 可空（来源不明的卷子照样能录）。"""

    course_id = serializers.IntegerField(min_value=1)
    title = serializers.CharField(max_length=200)
    exam_type = serializers.ChoiceField(
        choices=ExamType.choices, required=False, default=ExamType.SCHOOL
    )
    year = serializers.IntegerField(
        required=False, allow_null=True, min_value=1990, max_value=2100
    )
    region = serializers.CharField(
        max_length=80, required=False, allow_blank=True, default=""
    )
    item_count = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=200
    )
    total_score = serializers.DecimalField(
        max_digits=5, decimal_places=1, required=False, allow_null=True
    )
    source_file_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    folder_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    #: 框选录入的批次锚点（跨天续录用）
    source_batch_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    note = serializers.CharField(
        max_length=200, required=False, allow_blank=True, default=""
    )


class ExamPaperUpdateSerializer(serializers.Serializer):
    """局部更新。

    ★ 刻意**没有 `course_id`**：换课程等于换一套卷（知识点、题型分布、规范都变），
      要改只能删了重建 —— 否则那套卷子的题会挂在上一个课程的知识点上，
      而校验只在录入时做，事后改课程这条路绕过了它。
    """

    title = serializers.CharField(max_length=200, required=False)
    exam_type = serializers.ChoiceField(choices=ExamType.choices, required=False)
    year = serializers.IntegerField(
        required=False, allow_null=True, min_value=1990, max_value=2100
    )
    region = serializers.CharField(
        max_length=80, required=False, allow_blank=True
    )
    item_count = serializers.IntegerField(
        required=False, allow_null=True, min_value=1, max_value=200
    )
    total_score = serializers.DecimalField(
        max_digits=5, decimal_places=1, required=False, allow_null=True
    )
    source_file_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    source_batch_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    folder_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


class ExamFolderWriteSerializer(serializers.Serializer):
    """文件夹创建。"""

    name = serializers.CharField(max_length=80)
    parent_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    sort_order = serializers.IntegerField(required=False, default=0)


class ExamFolderUpdateSerializer(serializers.Serializer):
    """文件夹重命名 / 移动 / 排序。"""

    name = serializers.CharField(max_length=80, required=False)
    parent_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    sort_order = serializers.IntegerField(required=False)


class ExamOptionField(serializers.JSONField):
    """选项数组：`[{label, text}]`。

    ★ 只校验形状，不改写内容 —— 真题选项要原样留着（真题的价值就在「原文」）。
    """

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if value in (None, ""):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("选项必须是数组")
        out = []
        for i, row in enumerate(value):
            if not isinstance(row, dict):
                raise serializers.ValidationError(f"第 {i + 1} 个选项必须是对象")
            label = str(row.get("label", "")).strip()
            text = str(row.get("text", "")).strip()
            if not label:
                raise serializers.ValidationError(f"第 {i + 1} 个选项缺 label")
            out.append({"label": label, "text": text})
        return out


class ExamItemSerializer(serializers.ModelSerializer):
    """题目的输出。"""

    question_type_display = serializers.CharField(
        source="get_question_type_display", read_only=True
    )
    cognitive_level_display = serializers.CharField(
        source="get_cognitive_level_display", read_only=True, default=""
    )
    paper_title = serializers.CharField(source="paper.title", read_only=True, default="")
    paper_year = serializers.IntegerField(source="paper.year", read_only=True, default=None)
    nodes = serializers.SerializerMethodField()
    figures = serializers.SerializerMethodField()

    class Meta:
        model = ExamItem
        fields = [
            "id", "paper_id", "paper_title", "paper_year",
            "seq", "question_type", "question_type_display",
            "stem_text", "options", "answer_text", "analysis_text",
            "cognitive_level", "cognitive_level_display",
            "difficulty_p", "score", "figure_layout",
            "is_exemplar", "exemplar_note",
            "source_ref",
            # ★ AI 采纳留痕（P1-2）：前端要据此在字段旁标「AI 改过」，
            #   并且能一键回滚到 `before`。不暴露它，老师就永远不知道
            #   自己看的是原文还是 AI 改过的文本。
            "ai_applied",
            "nodes", "figures", "created_at", "updated_at",
        ]

    def get_nodes(self, obj: ExamItem) -> list[dict]:
        return [
            {
                "id": link.knowledge_node_id,
                "name": link.knowledge_node.name,
                "code": link.knowledge_node.code,
                "is_primary": link.is_primary,
            }
            for link in obj.node_links.all()
        ]

    def get_figures(self, obj: ExamItem) -> list[dict]:
        return [
            {
                "asset_id": link.asset_id,
                "caption": link.caption,
                # ★ 真题图走本机构 media 端点（图属于本校，不进跨机构白名单）。
                "content_url": f"/api/v1/media/assets/{link.asset_id}/content/",
            }
            for link in obj.figure_links.all()
        ]


class ExamItemWriteSerializer(serializers.Serializer):
    """题目写入。

    ★ `cognitive_level` 允许空串：真题库里一半的题本来就没人标过层级，
      强制必填的结果是老师随手全选「应用」，统计反而失真。
    """

    seq = serializers.IntegerField(min_value=1, max_value=200)
    question_type = serializers.ChoiceField(choices=QuestionType.choices)
    stem_text = serializers.CharField()
    options = ExamOptionField(required=False, default=list)
    answer_text = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    analysis_text = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    cognitive_level = serializers.ChoiceField(
        choices=CognitiveLevel.choices, required=False, allow_blank=True, default=""
    )
    difficulty_p = serializers.DecimalField(
        max_digits=4, decimal_places=3, required=False, allow_null=True,
        min_value=0, max_value=1,
    )
    score = serializers.DecimalField(
        max_digits=5, decimal_places=1, required=False, allow_null=True,
    )
    figure_layout = serializers.ChoiceField(
        choices=["", "below", "right", "grid2"],
        required=False, allow_blank=True, default="",
    )
    node_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False, default=list
    )
    primary_node_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    figure_asset_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False, default=list
    )
    #: 框选录入的来源位置 `{page, bbox}`。★ 只收不改语义，形状坏当空处理 ——
    #  它是回看用的辅助信息，不该因为一个框的坐标格式不标准就拒掉整道题。
    source_ref = serializers.JSONField(required=False, default=dict)
    is_exemplar = serializers.BooleanField(required=False, default=False)
    exemplar_note = serializers.CharField(
        max_length=300, required=False, allow_blank=True, default=""
    )

    def validate_source_ref(self, value):
        if not isinstance(value, dict):
            return {}
        page = value.get("page")
        bbox = value.get("bbox")
        out = {}
        if isinstance(page, int) and page >= 1:
            out["page"] = page
        if (isinstance(bbox, list) and len(bbox) == 4
                and all(isinstance(v, (int, float)) for v in bbox)):
            out["bbox"] = [float(v) for v in bbox]
        return out


class ExamItemUpdateSerializer(ExamItemWriteSerializer):
    """局部更新。`seq` 等字段全部可选。"""

    seq = serializers.IntegerField(required=False, min_value=1, max_value=200)
    question_type = serializers.ChoiceField(choices=QuestionType.choices, required=False)
    stem_text = serializers.CharField(required=False)
    figure_layout = serializers.ChoiceField(
        choices=["", "below", "right", "grid2"],
        required=False, allow_blank=True, default="",
    )
    node_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False
    )
    primary_node_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    figure_asset_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False
    )


    is_exemplar = serializers.BooleanField(required=False)
    exemplar_note = serializers.CharField(
        max_length=300, required=False, allow_blank=True
    )


class ExamProofreadSerializer(serializers.Serializer):
    """校对请求：就一个字段名。

    ★ 不收 `text` —— 校对**必须**对着库里存的原文做。
      收前端传的文本，会出现「校对的是一段，存下来的是另一段」，
      而两端都不报错，只有老师发现「我明明看到它改了这里」才暴露。
    """

    field = serializers.CharField(max_length=20)


class ExamAiApplySerializer(serializers.Serializer):
    """采纳请求：字段名 + 被采纳的建议（前端勾选后的子集）。

    ★ `spans` **必填且非空**：空数组等于「什么都不改」，
      而它会带出一条「采纳 0 条」的审计，把采纳率算高。
      真想不改就别调这个接口。
    """

    field = serializers.CharField(max_length=20)
    spans = serializers.ListField(
        child=serializers.DictField(), allow_empty=False, max_length=40,
    )

    def validate_spans(self, value):
        """形状校验：四条必需键 + 偏移是非负整数 + `after` 是字符串。

        ★ 这里**不校验偏移是否落在文本范围内** —— 那需要读库里的原文，
          属于业务判断，放在 `proofread.build_applied_text()` 里统一拦。
        """
        out = []
        for i, row in enumerate(value):
            try:
                start = int(row.get("start"))
                end = int(row.get("end"))
            except (TypeError, ValueError):
                raise serializers.ValidationError(
                    f"第 {i + 1} 条的 start/end 必须是整数"
                )
            if not (0 <= start <= end):
                raise serializers.ValidationError(
                    f"第 {i + 1} 条的偏移不合法（start={start}, end={end}）"
                )
            after = row.get("after")
            if not isinstance(after, str):
                raise serializers.ValidationError(
                    f"第 {i + 1} 条缺 after（改后的文字）"
                )
            out.append({
                "start": start,
                "end": end,
                "before": str(row.get("before") or ""),
                "after": after,
                "kind": str(row.get("kind") or "CONTENT").upper(),
            })
        return out


class ExamSpecWriteSerializer(serializers.Serializer):
    """命题规范写入。`rules` 只校验「是个非空对象」，内容由教研组自己定。"""

    rules = serializers.JSONField()
    derived_from = serializers.JSONField(required=False, default=dict)

    def validate_rules(self, value):
        if not isinstance(value, dict) or not value:
            raise serializers.ValidationError("规则不能为空")
        return value


class ExamSuggestionQuerySerializer(serializers.Serializer):
    """整卷校对建议列表的筛选参数（P1-3）。

    ★ `status` 用 `ChoiceField` 而不是 `CharField`：写错一个值
      （`PENDDING`）时 DRF 直接 400。用 `CharField` 的话会静默返回空列表，
      而老师看到「没有待处理建议」会以为这批校对一条问题都没发现 ——
      实际上是参数拼错了。

    ★ `run_id` 的三态语义（不是「可选/必填」那种二态）：

      | 不传 | 该卷**最新一批**建议（默认） |
      | `0`  | 不看批次，全部历史建议 |
      | `>0` | 指定批次（用于「上一轮还剩几条没处理」的复查） |
    """

    status = serializers.ChoiceField(
        choices=ExamSuggestionStatus.choices,
        required=False, allow_blank=True,
    )
    run_id = serializers.IntegerField(required=False, min_value=0)
