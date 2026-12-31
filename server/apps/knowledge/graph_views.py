"""课程知识图谱 API 视图。"""

from __future__ import annotations

from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.knowledge import graph_service
from apps.knowledge.models import Course, KnowledgeEdge, KnowledgeNode, KnowledgeRelation
from apps.knowledge.scoping import assert_course_readable, assert_course_writable


def _org_id(request: Request) -> int:
    return int(getattr(request.user, "org_id", 0) or 0)


class EdgeCreateSerializer(serializers.Serializer):
    from_node_id = serializers.IntegerField()
    to_node_id = serializers.IntegerField()
    relation = serializers.ChoiceField(
        choices=[KnowledgeRelation.PREREQUISITE, KnowledgeRelation.RELATED],
        default=KnowledgeRelation.PREREQUISITE,
    )
    weight = serializers.FloatField(default=1.0, min_value=0.1, max_value=9.99)


class EdgeBulkSerializer(serializers.Serializer):
    course_id = serializers.IntegerField()
    edges = EdgeCreateSerializer(many=True)


class CourseGraphView(APIView):
    """`GET /api/v1/knowledge/courses/<pk>/graph/` 获取课程知识图谱。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        course = Course.objects.filter(pk=pk).first()
        assert_course_readable(request.user, course)

        cid_raw = request.query_params.get("classroom_id")
        sid_raw = request.query_params.get("student_id")
        classroom_id = int(cid_raw) if cid_raw and cid_raw.isdigit() else None
        student_id = int(sid_raw) if sid_raw and sid_raw.isdigit() else None

        data = graph_service.course_graph(
            org_id=org_id,
            course=course,
            classroom_id=classroom_id,
            student_id=student_id,
        )
        return ok(data)


class CourseGraphAutoBuildView(APIView):
    """`POST /api/v1/knowledge/courses/<pk>/graph/auto-build/` AI 推断图谱边。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        course = Course.objects.filter(pk=pk).first()
        assert_course_readable(request.user, course)
        assert_course_writable(request.user, course)

        chapter_id = request.data.get("chapter_id")
        apply = bool(request.data.get("apply", False))
        data = graph_service.auto_build_graph(
            org_id=org_id,
            course=course,
            operator_id=request.user.id,
            chapter_id=int(chapter_id) if chapter_id else None,
            apply=apply,
        )
        return ok(data)


class KnowledgeEdgeCreateView(APIView):
    """`POST /api/v1/knowledge/edges/` 新建一条图谱关系边。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = EdgeCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        src = KnowledgeNode.objects.for_org(org_id).filter(
            pk=v["from_node_id"], deprecated_at__isnull=True
        ).select_related("course").first()
        if src is None or src.course is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="源知识点不存在")
        assert_course_writable(request.user, src.course)

        edge = graph_service.create_edge(
            org_id=org_id,
            from_node_id=v["from_node_id"],
            to_node_id=v["to_node_id"],
            relation=v["relation"],
            weight=v["weight"],
        )
        return ok({
            "id": edge.id,
            "from_node_id": edge.from_node_id,
            "to_node_id": edge.to_node_id,
            "relation": edge.relation,
            "weight": float(edge.weight),
        }, message="已添加图谱关系")


class KnowledgeEdgeBulkCreateView(APIView):
    """`POST /api/v1/knowledge/edges/bulk/` 批量保存图谱关系边。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = EdgeBulkSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        course = Course.objects.filter(pk=v["course_id"]).first()
        assert_course_readable(request.user, course)
        assert_course_writable(request.user, course)

        res = graph_service.bulk_create_edges(
            org_id=org_id,
            course=course,
            edges=v["edges"],
        )
        return ok(res, message=f"已保存 {res['created']} 条关系")


class KnowledgeEdgeDetailView(APIView):
    """`DELETE /api/v1/knowledge/edges/<pk>/` 删除图谱关系边。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def delete(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        edge = KnowledgeEdge.objects.for_org(org_id).filter(pk=pk).select_related("from_node__course").first()
        if edge is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="关系边不存在")
        if edge.from_node.course:
            assert_course_writable(request.user, edge.from_node.course)
        graph_service.delete_edge(org_id=org_id, edge_id=pk)
        return ok({"id": pk}, message="已删除关系")


class NodeTraceWeakView(APIView):
    """`GET /api/v1/knowledge/nodes/<pk>/trace-weak/` 追溯薄弱前置链。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        node = KnowledgeNode.objects.for_org(org_id).filter(
            pk=pk, deprecated_at__isnull=True
        ).select_related("course").first()
        if node is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识点不存在")
        if node.course_id:
            assert_course_readable(request.user, node.course)

        cid_raw = request.query_params.get("classroom_id")
        sid_raw = request.query_params.get("student_id")
        depth_raw = request.query_params.get("max_depth")
        classroom_id = int(cid_raw) if cid_raw and cid_raw.isdigit() else None
        student_id = int(sid_raw) if sid_raw and sid_raw.isdigit() else None
        max_depth = int(depth_raw) if depth_raw and depth_raw.isdigit() else 3

        data = graph_service.trace_weak_prerequisites(
            org_id=org_id,
            node=node,
            classroom_id=classroom_id,
            student_id=student_id,
            max_depth=max_depth,
        )
        return ok(data)
