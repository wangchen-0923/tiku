"""真题库 · 序列化器。

★ 只做「字段 → JSON」与**形状**校验（类型、必填、选项结构）。
  业务判据（重复卷、残缺卷、题号冲突、跨课程挂点）一律在 `services.py`——
  放两份的话，HTTP 路径收紧、批量导入路径放松，而这种不一致不报错。
"""

from __future__ import annotations

from rest_framework import serializers

from apps.common.constants import CognitiveLevel, QuestionType

from .models import ExamItem, ExamPaper, ExamType


class ExamPaperSerializer(serializers.ModelSerializer):
    """试卷输出。"""

    course_name = serializers.CharField(source="course.name", read_only=True, default="")
    exam_type_display = serializers.CharField(
        source="get_exam_type_display", read_only=True
    )
    # ★ 已录题数**现算**，不存字段：存了就要在每次增删题时同步，
    #   漏一处就永久偏（本项目最熟的一类缺陷）。列表页由视图 annotate 传入。
    recorded_count = serializers.SerializerMethodField()
    #: ★ 显式声明：ModelSerializer 对 FK 只会给 `source_batch`（返回 id），
    #:   而前端要的是 `source_batch_id` 这个名字（与 `source_file_id` 对齐）。
    source_batch_id = serializers.IntegerField(read_only=True, allow_null=True)

    class Meta:
        model = ExamPaper
        fields = [
            "id", "course_id", "course_name",
            "title", "exam_type", "exam_type_display",
            "year", "region",
            "item_count", "recorded_count", "total_score",
            "source_file_id", "source_batch_id", "verified", "note",
            "created_at", "updated_at",
        ]

    def get_recorded_count(self, obj: ExamPaper) -> int:
        annotated = getattr(obj, "recorded_count", None)
        if isinstance(annotated, int):
            return annotated
        return obj.items.count()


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
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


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
            "difficulty_p", "score",
            "source_ref",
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
    node_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False
    )
    primary_node_id = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    figure_asset_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False
    )


class ExamSpecWriteSerializer(serializers.Serializer):
    """命题规范写入。`rules` 只校验「是个非空对象」，内容由教研组自己定。"""

    rules = serializers.JSONField()
    derived_from = serializers.JSONField(required=False, default=dict)

    def validate_rules(self, value):
        if not isinstance(value, dict) or not value:
            raise serializers.ValidationError("规则不能为空")
        return value
