"""图库 · 序列化器。

★ 只做「字段 → JSON」与输入校验，业务判断（族一致性、够不够出题）一律在
  service 里。放在序列化器里会导致同一个判据在 HTTP 路径与 AI 路径各写一份。
"""

from __future__ import annotations

from rest_framework import serializers

from apps.common.serializers import ContentPermissionMixin

from .models import (
    Arrangement,
    DefectKind,
    FamilyRole,
    FigureAnnotation,
    FigureAsset,
    FigureFamily,
    FigureOptionSet,
    FigureSourceType,
    FigureType,
    LifecycleStatus,
    ViewKind,
)


class FigureAssetSerializer(ContentPermissionMixin, serializers.ModelSerializer):
    """底图输出。

    ★ `can_edit` 来自 `ContentPermissionMixin`：图库写权限只认创建者。
      前端据此把别人的图以**只读**打开，而不是「能填、保存才 403」。

    ★ `thumb_url` 由 `media.Asset.thumb_keys` 拼——不在这里现算，靠
      `asset_thumb` 上下文预置；没有就返回空串而不是报错（老图可能还没缩略图）。
    """

    family_name = serializers.CharField(source="family.name", read_only=True, default="")
    figure_type_display = serializers.CharField(
        source="get_figure_type_display", read_only=True
    )
    view_kind_display = serializers.SerializerMethodField()
    asset_id = serializers.IntegerField(source="file_id", read_only=True)
    created_by_id = serializers.IntegerField(read_only=True, allow_null=True)
    #: 上传人显示名。★ 用 SerializerMethodField 而不是
    #: `source="created_by.name"`：迁移前的图 `created_by` 为 NULL，
    #: 点号取值会在 None 上中断（老数据的名字得先判定再取）。
    created_by_name = serializers.SerializerMethodField()
    question_count = serializers.SerializerMethodField()

    # ★★ 尺寸与字节数必须跟着返回，否则前端只能等图片下载完才知道比例，
    #   一屏 30 张图会先跳一下再归位。`media.Asset` 上传时已解析宽高
    #   （可能为 null —— 老图未解析），所以 `default=None` 而不是必填。
    #   `byte_size` 还用来提示「这张是原图，加载慢」，不拿它编任何话术。
    width = serializers.IntegerField(source="file.width", read_only=True, default=None)
    height = serializers.IntegerField(source="file.height", read_only=True, default=None)
    byte_size = serializers.IntegerField(source="file.byte_size", read_only=True, default=None)

    def get_view_kind_display(self, obj: FigureAsset) -> str:
        return obj.get_view_kind_display() if obj.view_kind else ""

    def get_question_count(self, obj: FigureAsset) -> int:
        counts = self.context.get("question_counts")
        if isinstance(counts, dict):
            return int(counts.get(obj.file_id, 0))
        from apps.questionbank.models import QuestionImage

        return (
            QuestionImage.objects.filter(
                deleted_at__isnull=True, asset_id=obj.file_id
            )
            .values("question_id")
            .distinct()
            .count()
        )

    def get_created_by_name(self, obj: FigureAsset) -> str:
        """上传人显示名。空串表示「未标注归属」，由前端决定怎么称呼。

        ★ 字段是 `real_name`，不是 `name`：`User` 上没有 `name` 这一列。
          写成 `user.name` 会 `AttributeError` —— 而这个错误只在**有图**的
          列表里出现（空列表不触发序列化），最容易被当成「图库偶尔 500」。
        """
        user = obj.created_by
        return user.real_name if user is not None else ""

    class Meta:
        model = FigureAsset
        fields = [
            "id", "asset_id", "title", "figure_type", "figure_type_display",
            "view_kind", "view_kind_display", "subject_shape", "complexity",
            "width", "height", "byte_size", "question_count",
            "tags", "question_types",
            "family", "family_name", "family_role", "defect_kind",
            "source_type", "copyright_note", "usable_publicly", "status",
            "course_id", "created_by_id", "created_by_name",
            "created_at", "updated_at", "can_edit",
        ]
        read_only_fields = ["created_at", "updated_at"]


class FigureAssetCreateSerializer(serializers.Serializer):
    """新建底图。`asset_id` 必须是本机构已上传的 `QUESTION_FIGURE`。"""

    asset_id = serializers.IntegerField(min_value=1)
    course_id = serializers.IntegerField(min_value=1)
    title = serializers.CharField(max_length=200)
    figure_type = serializers.ChoiceField(
        choices=FigureType.choices, default=FigureType.OTHER
    )
    view_kind = serializers.ChoiceField(
        choices=ViewKind.choices, required=False, allow_blank=True, default=""
    )
    subject_shape = serializers.CharField(max_length=100, required=False, allow_blank=True)
    complexity = serializers.IntegerField(min_value=1, max_value=3, default=1)
    tags = serializers.ListField(child=serializers.CharField(max_length=30), required=False)
    question_types = serializers.ListField(
        child=serializers.CharField(max_length=20), required=False
    )
    source_type = serializers.ChoiceField(
        choices=FigureSourceType.choices, default=FigureSourceType.SELF_DRAWN
    )
    copyright_note = serializers.CharField(max_length=200, required=False, allow_blank=True)
    usable_publicly = serializers.BooleanField(default=False)
    status = serializers.ChoiceField(choices=LifecycleStatus.choices, default=LifecycleStatus.DRAFT)


class FigureAssetUpdateSerializer(serializers.Serializer):
    """改底图。★ 已入族的图不允许改 `view_kind`（视图校验在视图层拦截）。"""

    title = serializers.CharField(max_length=200, required=False)
    figure_type = serializers.ChoiceField(choices=FigureType.choices, required=False)
    view_kind = serializers.ChoiceField(
        choices=ViewKind.choices, required=False, allow_blank=True
    )
    complexity = serializers.IntegerField(min_value=1, max_value=3, required=False)
    tags = serializers.ListField(child=serializers.CharField(max_length=30), required=False)
    question_types = serializers.ListField(
        child=serializers.CharField(max_length=20), required=False
    )
    source_type = serializers.ChoiceField(choices=FigureSourceType.choices, required=False)
    copyright_note = serializers.CharField(
        max_length=200, required=False, allow_blank=True
    )
    usable_publicly = serializers.BooleanField(required=False)
    status = serializers.ChoiceField(choices=LifecycleStatus.choices, required=False)


class FigureFamilySerializer(ContentPermissionMixin, serializers.ModelSerializer):
    """图族输出（含完整性与写权限）。`completeness` 由视图注入，不在这里查库。"""

    view_kind_display = serializers.CharField(source="get_view_kind_display", read_only=True)
    completeness = serializers.DictField(read_only=True, default=dict)
    created_by_id = serializers.IntegerField(read_only=True, allow_null=True)
    created_by_name = serializers.SerializerMethodField()

    def get_created_by_name(self, obj: FigureFamily) -> str:
        user = obj.created_by
        return user.real_name if user is not None else ""

    class Meta:
        model = FigureFamily
        fields = [
            "id", "name", "view_kind", "view_kind_display", "subject_shape",
            "knowledge_node_id", "status", "note", "course_id",
            "created_by_id", "created_by_name", "can_edit",
            "completeness", "created_at", "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]


class FigureFamilyCreateSerializer(serializers.Serializer):
    course_id = serializers.IntegerField(min_value=1)
    name = serializers.CharField(max_length=200)
    view_kind = serializers.ChoiceField(choices=ViewKind.choices)
    subject_shape = serializers.CharField(max_length=100)
    knowledge_node_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    status = serializers.ChoiceField(choices=LifecycleStatus.choices, default=LifecycleStatus.DRAFT)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)


class FamilyMemberAddSerializer(serializers.Serializer):
    asset_id = serializers.IntegerField(min_value=1)
    role = serializers.ChoiceField(choices=FamilyRole.choices)
    defect_kind = serializers.ChoiceField(choices=DefectKind.choices, required=False, allow_blank=True, default="")


class FamilyMemberPatchSerializer(serializers.Serializer):
    """改族内成员。`defect_kind` 传空串表示**清空**，不传表示不变。"""

    asset_id = serializers.IntegerField(min_value=1)
    role = serializers.ChoiceField(choices=FamilyRole.choices, required=False)
    defect_kind = serializers.ChoiceField(
        choices=DefectKind.choices, required=False, allow_blank=True
    )


class FigureFamilyUpdateSerializer(serializers.Serializer):
    """改族。★ `view_kind` 刻意不在这里：它参与族一致性，族内已有图时改它
    等于让全部成员悄悄失配（详情视图会显式拒绝并说明原因）。
    """

    name = serializers.CharField(max_length=200, required=False)
    subject_shape = serializers.CharField(max_length=100, required=False)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True)
    status = serializers.ChoiceField(choices=LifecycleStatus.choices, required=False)
    knowledge_node_id = serializers.IntegerField(
        min_value=1, required=False, allow_null=True
    )


class FigureAnnotationSerializer(serializers.ModelSerializer):
    class Meta:
        model = FigureAnnotation
        fields = ["id", "figure_id", "name", "points", "leader_lines", "created_by_id", "created_at"]
        read_only_fields = ["created_at", "created_by_id"]


class FigureAnnotationUpsertSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    points = serializers.ListField(child=serializers.DictField(), allow_empty=False)
    leader_lines = serializers.ListField(child=serializers.DictField(), required=False)


class FigureOptionSetSerializer(serializers.ModelSerializer):
    class Meta:
        model = FigureOptionSet
        fields = ["id", "family_id", "question_id", "slots", "arrangement", "created_at"]
        read_only_fields = ["created_at"]


class FigureOptionSetCreateSerializer(serializers.Serializer):
    family_id = serializers.IntegerField(min_value=1)
    question_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    arrangement = serializers.ChoiceField(
        choices=Arrangement.choices, default=Arrangement.FIXED
    )
    distractor_kinds = serializers.ListField(
        child=serializers.ChoiceField(choices=DefectKind.choices), required=False
    )
    slots = serializers.ListField(
        child=serializers.DictField(), required=False, allow_empty=False
    )


class FigureAssetCollectSerializer(serializers.Serializer):
    asset_id = serializers.IntegerField(min_value=1)
    course_id = serializers.IntegerField(min_value=1)
    title = serializers.CharField(max_length=200)
    figure_type = serializers.ChoiceField(
        choices=FigureType.choices, required=False, default=FigureType.OTHER
    )
    view_kind = serializers.ChoiceField(
        choices=ViewKind.choices, required=False, allow_blank=True, default=""
    )
    subject_shape = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    node_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False, default=list
    )
    source_type = serializers.ChoiceField(
        choices=FigureSourceType.choices, required=False, default=FigureSourceType.SELF_DRAWN
    )
