"""题库编辑工作台（QuestionStudio）API 视图。"""
from __future__ import annotations

from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ValidationFailed
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.questionbank import studio_tools
from apps.questionbank.views import _assert_question_writable, _org_id


class _SmartSplitPreviewSerializer(serializers.Serializer):
    asset_id = serializers.IntegerField(min_value=1)
    question_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    expected_options = serializers.ListField(
        child=serializers.CharField(max_length=4), required=False
    )
    strip_labels = serializers.BooleanField(required=False, default=True)


class _SmartSplitApplySerializer(serializers.Serializer):
    source_asset_id = serializers.IntegerField(min_value=1)
    stem_box = serializers.ListField(
        child=serializers.FloatField(), required=False, allow_null=True
    )
    option_boxes = serializers.DictField(
        child=serializers.ListField(child=serializers.FloatField()), required=False, default=dict
    )
    strip_labels = serializers.BooleanField(required=False, default=True)
    question_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    source_image_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    clear_placeholder_options = serializers.BooleanField(required=False, default=True)


class _SliceDividersSerializer(serializers.Serializer):
    asset_id = serializers.IntegerField(min_value=1)
    layout = serializers.ChoiceField(choices=["1x4", "2x2"])
    x_splits = serializers.ListField(child=serializers.FloatField())
    y_split = serializers.FloatField(required=False, allow_null=True)
    strip_labels = serializers.BooleanField(required=False, default=True)


class _EraseSerializer(serializers.Serializer):
    asset_id = serializers.IntegerField(min_value=1)
    strokes = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    rects = serializers.ListField(
        child=serializers.ListField(child=serializers.FloatField(), min_length=4, max_length=4),
        required=False,
        default=list,
    )
    auto_trim = serializers.BooleanField(required=False, default=False)


class _CropSerializer(serializers.Serializer):
    asset_id = serializers.IntegerField(min_value=1)
    box = serializers.ListField(child=serializers.FloatField())
    normalized = serializers.BooleanField(required=False, default=False)


class _DraftAISolveSerializer(serializers.Serializer):
    question_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    type = serializers.CharField(required=False, default="SINGLE_CHOICE")
    stem_text = serializers.CharField(required=False, allow_blank=True, default="")
    options = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    figures = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    answer = serializers.JSONField(required=False, allow_null=True)
    answer_raw = serializers.CharField(required=False, allow_blank=True, default="")
    explanation = serializers.CharField(required=False, allow_blank=True, default="")
    sub_questions = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    mode = serializers.ChoiceField(
        choices=["all", "fill_missing", "review_existing"], required=False, default="all"
    )
    override_multi = serializers.BooleanField(required=False, allow_null=True, default=None)
    force_explanation = serializers.BooleanField(required=False, default=False)


class _DraftAIOptimizeSerializer(serializers.Serializer):
    question_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    course_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    type = serializers.CharField(required=False, default="SINGLE_CHOICE")
    stem_text = serializers.CharField(required=False, allow_blank=True, default="")
    options = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    figures = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    answer = serializers.JSONField(required=False, allow_null=True)
    answer_raw = serializers.CharField(required=False, allow_blank=True, default="")
    explanation = serializers.CharField(required=False, allow_blank=True, default="")
    sub_questions = serializers.ListField(child=serializers.DictField(), required=False, default=list)


class _DraftAIMetaSerializer(serializers.Serializer):
    question_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    course_id = serializers.IntegerField(min_value=1)
    type = serializers.CharField(required=False, default="SINGLE_CHOICE")
    stem_text = serializers.CharField(required=False, allow_blank=True, default="")
    options = serializers.ListField(child=serializers.DictField(), required=False, default=list)
    explanation = serializers.CharField(required=False, allow_blank=True, default="")


class FigureSmartSplitPreviewView(APIView):
    """POST /api/v1/questions/figures/smart-split/preview/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _SmartSplitPreviewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        data = studio_tools.preview_smart_split_figure(
            org_id=_org_id(request),
            user=request.user,
            asset_id=v["asset_id"],
            question_id=v.get("question_id"),
            expected_options=v.get("expected_options"),
            strip_labels=v.get("strip_labels", True),
        )
        return ok(data)


class FigureSmartSplitApplyView(APIView):
    """POST /api/v1/questions/figures/smart-split/apply/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _SmartSplitApplySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        qid = v.get("question_id")
        if qid is not None:
            _assert_question_writable(request, qid)
        data = studio_tools.apply_smart_split_figure(
            org_id=_org_id(request),
            user=request.user,
            source_asset_id=v["source_asset_id"],
            stem_box=v.get("stem_box"),
            option_boxes=v.get("option_boxes") or {},
            strip_labels=v.get("strip_labels", True),
            question_id=qid,
            source_image_id=v.get("source_image_id"),
            clear_placeholder_options=v.get("clear_placeholder_options", True),
        )
        return ok(data)


class FigureSliceDividersView(APIView):
    """POST /api/v1/questions/figures/slice-dividers/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _SliceDividersSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        data = studio_tools.slice_figure_by_dividers(
            org_id=_org_id(request),
            user=request.user,
            asset_id=v["asset_id"],
            layout=v["layout"],
            x_splits=v["x_splits"],
            y_split=v.get("y_split"),
            strip_labels=v.get("strip_labels", True),
        )
        return ok(data)


class FigureEraseView(APIView):
    """POST /api/v1/questions/figures/erase/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _EraseSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        if not v.get("strokes") and not v.get("rects"):
            raise ValidationFailed(detail="请至少绘制一条橡皮擦路径或框选一个擦除区域")
        data = studio_tools.erase_figure(
            org_id=_org_id(request),
            user=request.user,
            asset_id=v["asset_id"],
            strokes=v.get("strokes"),
            rects=v.get("rects"),
            auto_trim=v.get("auto_trim", False),
        )
        return ok(data)


class FigureCropView(APIView):
    """POST /api/v1/questions/figures/crop/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _CropSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        data = studio_tools.crop_figure(
            org_id=_org_id(request),
            user=request.user,
            asset_id=v["asset_id"],
            box=v["box"],
            normalized=v.get("normalized", False),
        )
        return ok(data)


class QuestionDraftAISolveView(APIView):
    """POST /api/v1/questions/ai-solve/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _DraftAISolveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        data = studio_tools.ai_solve_question_draft(
            org_id=_org_id(request),
            user=request.user,
            payload=v,
            mode=v.get("mode", "all"),
            override_multi=v.get("override_multi"),
            force_explanation=v.get("force_explanation", False),
        )
        return ok(data)


class QuestionDraftAIOptimizeView(APIView):
    """POST /api/v1/questions/ai-optimize/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _DraftAIOptimizeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        data = studio_tools.ai_optimize_question_draft(
            org_id=_org_id(request),
            user=request.user,
            payload=v,
        )
        return ok(data)


class QuestionDraftAISuggestMetaView(APIView):
    """POST /api/v1/questions/ai-suggest-meta/"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _DraftAIMetaSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        data = studio_tools.ai_suggest_question_meta(
            org_id=_org_id(request),
            user=request.user,
            payload=v,
        )
        return ok(data)
