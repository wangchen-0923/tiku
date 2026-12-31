"""个人题夹、自由标签、粘贴快录、批量整理、专题题包克隆与一键导 Word 视图。"""

from __future__ import annotations

from urllib.parse import quote

from django.http import HttpResponse
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ValidationFailed
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import created, ok
from apps.media.services import MediaService
from apps.questionbank.collections import QuestionCollectionService
from apps.questionbank.export_docx import render_questions_docx
from apps.questionbank.models import CollectionVisibility, Question, QuestionCollectionItem
from apps.questionbank.quick_paste import bulk_create_quick_paste, preview_quick_paste
from apps.questionbank.serializers import QuestionListSerializer
from apps.questionbank.views import _org_id


class _QuickPastePreviewSerializer(serializers.Serializer):
    raw_text = serializers.CharField(allow_blank=True, default="")
    course_id = serializers.IntegerField(required=False, allow_null=True)


class _QuickPasteCommitSerializer(serializers.Serializer):
    course_id = serializers.IntegerField()
    items = serializers.ListField(child=serializers.DictField(), min_length=1, max_length=50)
    auto_approve = serializers.BooleanField(required=False, default=True)
    collection_id = serializers.IntegerField(required=False, allow_null=True)
    tags = serializers.ListField(child=serializers.CharField(max_length=24), required=False, default=list)
    difficulty = serializers.FloatField(required=False, allow_null=True, min_value=1.0, max_value=5.0)


class _BatchUpdateSerializer(serializers.Serializer):
    question_ids = serializers.ListField(child=serializers.IntegerField(), min_length=1, max_length=200)
    add_tags = serializers.ListField(child=serializers.CharField(max_length=24), required=False, default=list)
    remove_tags = serializers.ListField(child=serializers.CharField(max_length=24), required=False, default=list)
    difficulty = serializers.FloatField(required=False, allow_null=True, min_value=1.0, max_value=5.0)
    cognitive_level = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=20)
    is_starred = serializers.BooleanField(required=False, allow_null=True)


class _ExportDocxSerializer(serializers.Serializer):
    title = serializers.CharField(required=False, allow_blank=True, default="知否练习题集", max_length=120)
    mode = serializers.ChoiceField(choices=["student", "teacher", "answer_end"], required=False, default="student")
    question_ids = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    collection_id = serializers.IntegerField(required=False, allow_null=True)


class _CollectionCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    description = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)
    course_id = serializers.IntegerField(required=False, allow_null=True)
    tags = serializers.ListField(child=serializers.CharField(max_length=24), required=False, default=list)
    visibility = serializers.ChoiceField(
        choices=CollectionVisibility.values, required=False, default=CollectionVisibility.PRIVATE
    )
    question_ids = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)


class _CollectionUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(required=False, max_length=120)
    description = serializers.CharField(required=False, allow_blank=True, max_length=500)
    course_id = serializers.IntegerField(required=False, allow_null=True)
    tags = serializers.ListField(child=serializers.CharField(max_length=24), required=False)
    visibility = serializers.ChoiceField(choices=CollectionVisibility.values, required=False)


class _CollectionItemsSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=["add", "remove"])
    question_ids = serializers.ListField(child=serializers.IntegerField(), min_length=1, max_length=200)


class _CollectionCloneSerializer(serializers.Serializer):
    new_name = serializers.CharField(required=False, allow_blank=True, max_length=120)
    course_id = serializers.IntegerField(required=False, allow_null=True)
    question_ids = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)


class QuickPastePreviewView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _QuickPastePreviewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        return ok(
            preview_quick_paste(
                _org_id(request),
                v.get("raw_text", ""),
                course_id=v.get("course_id"),
            )
        )


class QuickPasteCommitView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _QuickPasteCommitSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = bulk_create_quick_paste(
            _org_id(request),
            request.user,
            course_id=v["course_id"],
            items=v["items"],
            auto_approve=v.get("auto_approve", True),
            collection_id=v.get("collection_id"),
            tags=v.get("tags"),
            difficulty=v.get("difficulty"),
        )
        return created(res)


class QuestionBatchUpdateView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        s = _BatchUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = QuestionCollectionService.batch_update_questions(
            _org_id(request),
            request.user,
            question_ids=v["question_ids"],
            add_tags=v.get("add_tags"),
            remove_tags=v.get("remove_tags"),
            difficulty=v.get("difficulty"),
            cognitive_level=v.get("cognitive_level"),
            is_starred=v.get("is_starred"),
        )
        return ok(res)


class QuestionExportDocxView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> HttpResponse:
        org_id = _org_id(request)
        s = _ExportDocxSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        title = (v.get("title") or "").strip() or "知否练习题集"
        qids = [int(i) for i in (v.get("question_ids") or []) if int(i) > 0]
        col_id = v.get("collection_id")

        if col_id:
            col = QuestionCollectionService.get_readable(org_id, request.user, int(col_id))
            if not v.get("title"):
                title = col.name
            col_qids = list(
                QuestionCollectionItem.objects.filter(
                    collection_id=col.pk, question__deleted_at__isnull=True
                )
                .order_by("seq", "id")
                .values_list("question_id", flat=True)
            )
            qs_map = {
                q.pk: q
                for q in Question.objects.filter(pk__in=col_qids)
                .prefetch_related("options", "images__asset")
            }
            questions = [qs_map[qid] for qid in col_qids if qid in qs_map]
        elif qids:
            qs_map = {
                q.pk: q
                for q in Question.objects.for_org(org_id)
                .filter(pk__in=qids)
                .prefetch_related("options", "images__asset")
            }
            questions = [qs_map[qid] for qid in qids if qid in qs_map]
        else:
            raise ValidationFailed(detail="请指定要导出的题目或题夹")

        if not questions:
            raise ValidationFailed(detail="没有可导出的题目")

        raw = render_questions_docx(questions, title=title, mode=v.get("mode", "student"))
        fn = quote(f"{title}.docx")
        resp = HttpResponse(
            raw,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{fn}"
        return resp


class MyQuestionTagsView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        return ok({"items": QuestionCollectionService.list_my_tags(_org_id(request), request.user)})


class QuestionCollectionListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        return ok({"items": QuestionCollectionService.list_mine(_org_id(request), request.user)})

    def post(self, request: Request) -> Response:
        s = _CollectionCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        col = QuestionCollectionService.create(
            _org_id(request),
            request.user,
            name=v["name"],
            description=v.get("description", ""),
            course_id=v.get("course_id"),
            tags=v.get("tags"),
            visibility=v.get("visibility", CollectionVisibility.PRIVATE),
            question_ids=v.get("question_ids"),
        )
        return created(col)


class SharedCollectionListView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        q = request.query_params
        scope = (q.get("scope") or "all").strip().lower()
        cid = int(q["course_id"]) if str(q.get("course_id") or "").isdigit() else None
        kw = (q.get("keyword") or "").strip()
        return ok({
            "items": QuestionCollectionService.list_shared(
                _org_id(request), scope=scope, course_id=cid, keyword=kw
            )
        })


class QuestionCollectionDetailView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        col = QuestionCollectionService.get_readable(org_id, request.user, pk)
        col_items = list(
            QuestionCollectionItem.objects.filter(
                collection_id=col.pk, question__deleted_at__isnull=True
            )
            .order_by("seq", "id")
            .values_list("question_id", flat=True)
        )
        qs_map = {
            q.pk: q
            for q in Question.objects.filter(pk__in=col_items)
            .select_related("task", "bank")
            .prefetch_related("options", "knowledge_links__knowledge_node", "images")
        }
        ordered = [qs_map[qid] for qid in col_items if qid in qs_map]
        asset_ids = [
            img.asset_id
            for q in ordered
            for img in q.images.all()
            if img.deleted_at is None and img.asset_id
        ]
        public_fig_ids = (
            MediaService.public_figure_asset_ids(asset_ids) if asset_ids else set()
        )
        col.question_count = len(ordered)
        q_data = QuestionListSerializer(
            ordered,
            many=True,
            context={
                "request": request,
                "public_figure_ids": public_fig_ids,
                "collection_map": {},
            },
        ).data
        return ok({
            "collection": QuestionCollectionService._serialize(col),
            "items": q_data,
        })

    def patch(self, request: Request, pk: int) -> Response:
        s = _CollectionUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        kw = {}
        if "name" in v:
            kw["name"] = v["name"]
        if "description" in v:
            kw["description"] = v["description"]
        if "course_id" in v:
            kw["course_id"] = v["course_id"]
        if "tags" in v:
            kw["tags"] = v["tags"]
        if "visibility" in v:
            kw["visibility"] = v["visibility"]
        return ok(QuestionCollectionService.update(_org_id(request), request.user, pk, **kw))

    def delete(self, request: Request, pk: int) -> Response:
        QuestionCollectionService.delete(_org_id(request), request.user, pk)
        return ok({"deleted": True, "id": pk})


class QuestionCollectionItemsView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        s = _CollectionItemsSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        if v["action"] == "add":
            return ok(
                QuestionCollectionService.add_questions(
                    _org_id(request), request.user, pk, v["question_ids"]
                )
            )
        return ok(
            QuestionCollectionService.remove_questions(
                _org_id(request), request.user, pk, v["question_ids"]
            )
        )


class QuestionCollectionCloneView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        s = _CollectionCloneSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = QuestionCollectionService.clone_collection(
            _org_id(request),
            request.user,
            pk,
            new_name=v.get("new_name") or None,
            course_id=v.get("course_id"),
            question_ids=v.get("question_ids") or None,
        )
        return created(res)
