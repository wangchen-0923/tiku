"""独立知识库 · 资料域端点（P1 HTTP 闭环，v6.1a 冻结基线）。

═══════════════════════════════════════════════════════════════════
 纯加法新建文件：在 urls.py 挂载即可生效，不碰既有 views.py 一行。
═══════════════════════════════════════════════════════════════════

 端点契约见设计方案第七节；权限见第六节：
  · 资料管理列表/详情  → scope_assets（教师只看自己，管理员 ?owner_id=）
  · 资料写操作          → can_write_content（管理员也只认创建者）
  · 知识点反向导航      → 按 document.visibility（PERSONAL 不入他人视图）
  · 证据 trace          → can_read_content 绑题目
  · 导入端点            → IsTeacherAccount
"""

from __future__ import annotations

import logging
from typing import Any

from django.db.models import QuerySet
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.constants import AssetKind
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.pagination import StandardPagination
from apps.common.permissions import IsSchoolAdmin, IsTeacherAccount
from apps.common.responses import created, ok
from apps.common.scoping import (
    can_read_content,
    can_write_content,
    scope_assets,
    scope_of,
    Scope,
)
from apps.knowledge.library_service import (
    KnowledgeLibraryService,
    block_dict,
    document_dict,
    flags_for_current_equivalent,
)
from apps.knowledge.models import (
    KnowledgeDocument,
    KnowledgeEntryBlockRef,
    KnowledgeSourceBlock,
    QuestionEvidenceRef,
    KnowledgeEntry,
    KnowledgeEntryNode,
    Task,
)
from apps.knowledge.serializers import (
    KnowledgeDocumentCommitSerializer,
    KnowledgeDocumentCourseSerializer,
    KnowledgeDocumentCreateSerializer,
    KnowledgeDocumentExtractSerializer,
    KnowledgeDocumentNodesSerializer,
    KnowledgeDocumentParseSerializer,
    KnowledgeDocumentVisibilitySerializer,
    KnowledgeEvidenceTraceSerializer,
    KnowledgeSegmentErrorSerializer,
)


logger = logging.getLogger(__name__)


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


def _get_document(org_id: int, pk: int) -> KnowledgeDocument:
    doc = KnowledgeDocument.objects.filter(
        pk=pk, org_id=org_id, deleted_at__isnull=True,
    ).first()
    if doc is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
    return doc


def _assert_writable(request: Request, doc: KnowledgeDocument) -> None:
    # ★ 平台管理员不碰教学明细；写操作统一走 can_write_content。
    if scope_of(request.user) == Scope.PLATFORM.value:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="系统管理员不能修改知识库资料")
    if not can_write_content(request.user, doc):
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="你不是这份资料的创建者，只能修改自己上传的")


def _max_upload_bytes() -> int:
    from apps.knowledge.views import _import_max_bytes
    return _import_max_bytes()


# ══════════════════════════════════════════════════════════════
#  资料 列表 / 上传
# ══════════════════════════════════════════════════════════════


class KnowledgeDocumentListCreateView(APIView):
    """`POST/GET /api/v1/knowledge/documents/`

    GET：资料管理列表 → `scope_assets`（教师只看自己，管理员 `?owner_id=`）。
    POST：上传文件 → 落 Asset + 建资料（初始 PENDING，抽取另调 /extract/）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        owner_id = request.query_params.get("owner_id") or None
        qs: QuerySet[KnowledgeDocument] = scope_assets(
            KnowledgeDocument.objects.filter(org_id=org_id).select_related("course"),
            request.user, owner_id=owner_id,
        )
        # ★★ 2026-12-01 课程隔离：列表必须能按课程收窄。
        #   `course_id` 传了就校验可读（否则 404，而不是静默空列表——
        #   静默空会让人以为「这门课没资料」，实际是 id 打错或越权）。
        course_id = request.query_params.get("course_id")
        if course_id:
            from apps.knowledge.views import _must_course

            try:
                cid = int(course_id)
            except (TypeError, ValueError):
                raise ValidationFailed(detail="course_id 必须是整数")
            _must_course(org_id, cid, request.user)
            qs = qs.filter(course_id=cid)
        elif str(request.query_params.get("unassigned") or "") in ("1", "true"):
            # ★ 显式「未归类」桶：存量资料 course 为空时仍可见、可归位。
            #   不做 `course_id=0` 这种魔法值（0 不是合法课程 id）。
            qs = qs.filter(course__isnull=True)
        status = request.query_params.get("parse_status")
        if status:
            qs = qs.filter(parse_status=status)
        qs = qs.order_by("-created_at")
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(
            [document_dict(d) for d in page]
        )

    def post(self, request: Request) -> Response:
        from apps.knowledge.extract import extract_document
        from apps.knowledge.views import _must_course
        from apps.media.services import MediaService

        org_id = _org_id(request)
        s = KnowledgeDocumentCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        upload = v["file"]
        content = upload.read()

        # 抽取层是「后缀+魔数+大小」唯一真源——先抽取验证，再落 Asset。
        doc_extract = extract_document(
            upload.name or "", content, max_bytes=_max_upload_bytes(),
        )
        asset = MediaService.upload_directly(
            org_id=org_id,
            kind=AssetKind.KNOWLEDGE_ATTACH.value,
            filename=upload.name or "未命名资料",
            data=content,
            mime=getattr(upload, "content_type", "") or "",
            created_by_id=request.user.id,
        )
        visibility = v.get("visibility") or "ORG"
        if visibility == "PERSONAL" and scope_of(request.user) == Scope.PLATFORM.value:
            raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="系统管理员不能上传教学资料")

        kdoc = KnowledgeLibraryService.create_document(
            org_id=org_id, asset=asset,
            title=v.get("title") or (upload.name or "未命名资料"),
            source_filename=upload.name or "",
            created_by_id=request.user.id, visibility=visibility,
            # ★ 课程必填（序列化器已拦）：上传就把归属定死，不留给
            #   「以后按挂的点反推」——反推只用于存量回填。
            # ★ 只要求**可读**：资料所有权仍归上传者（列表走 scope_assets），
            #   课程在这里是分类维度；「课程不可写」拦的是改课程结构，
            #   不是不能把自己的资料归到这门课下。要求 write=True 会让老师
            #   无法往公共课程（只读模板）放资料，只能先挂载副本——过度限制。
            course=_must_course(org_id, v["course_id"], request.user),
        )
        # ★ 2026-12-05：抽取后**先 AI 整理、再切块**。整理要分片多次调模型，
        #   同步跑必然超时，所以走后台任务；切块在任务成功后才发生。
        from apps.knowledge.normalize_job import submit as submit_normalize

        kdoc.full_text = doc_extract.text
        kdoc.char_count = len(doc_extract.text)
        kdoc.save(update_fields=["full_text", "char_count", "updated_at"])
        # ★ 2026-12-06（方案 49 §B6.4 第一道闸）：同内容重复上传 → **提示不拒绝**。
        #   老师可能故意重传（换课程/换可见性），拦住会堵死正常操作；
        #   但不提示会白花一次 AI 整理（实测 128 次调用里已有重复）。
        dup_hint = KnowledgeLibraryService.find_duplicate_document(
            org_id=org_id, raw_text=doc_extract.text, exclude_id=kdoc.pk,
        )
        run_id = submit_normalize(
            org_id=org_id, document_id=kdoc.pk,
            raw_text=doc_extract.text,
            page_char_counts=doc_extract.page_char_counts or None,
            operator_id=request.user.id,
        )
        kdoc.refresh_from_db()
        data = document_dict(kdoc)
        data["normalize_run_id"] = run_id
        data["extract"] = {
            "document_id": kdoc.pk,
            "block_count": 0,
            "normalize_run_id": run_id,
        }
        data["warnings"] = doc_extract.warnings
        if dup_hint:
            data.update(dup_hint)
            data.setdefault("warnings", [])
            data["warnings"] = list(data["warnings"]) + [
                f'这份资料的原文与「{dup_hint["duplicate_of_title"]}」'
                f'（doc {dup_hint["duplicate_of_document_id"]}）完全相同，'
                f'可能已经上传过；如确需保留两份可忽略本提示。'
            ]
        return created(data, message="资料已上传，正在由 AI 整理原文")


# ══════════════════════════════════════════════════════════════
#  资料 详情 / 软删
# ══════════════════════════════════════════════════════════════


class KnowledgeDocumentDetailView(APIView):
    """`GET/DELETE /api/v1/knowledge/documents/{id}/`"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        # ★ 资料「管理详情」与列表同一收窄口径（方案第六节 / R61）：
        #   教师只看自己创建；管理员显式 ?owner_id= 才看他人。
        #   旧实现只按 org 取，猜到 id 就能读他人原文块 —— 越权，已堵。
        owner_id = request.query_params.get("owner_id") or None
        doc = scope_assets(
            KnowledgeDocument.objects.filter(
                pk=pk, org_id=org_id, deleted_at__isnull=True,
            ),
            request.user, owner_id=owner_id,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        data = document_dict(doc)
        # ★★ 2026-12-06（方案 51 §7.3）：资料详情**默认不返回块**。
        #   实测这一项让响应变成 582 KB（624 块全文），而块 UI 已随方案删除，
        #   返回它只是把一份没人看的数据塞进每次详情请求。
        #   `?with_blocks=1` 留给 S6 之前的排障（块表删掉后这个参数一并删）。
        if str(request.query_params.get("with_blocks") or "") in ("1", "true"):
            blocks = KnowledgeSourceBlock.objects.filter(
                document=doc, deleted_at__isnull=True,
                revision=doc.current_revision,
            ).order_by("seq")
            data["blocks"] = [
                {
                    **block_dict(b),
                    "historical_flags": flags_for_current_equivalent(
                        org_id=org_id, block=b,
                    ),
                }
                for b in blocks
            ]
        else:
            data["blocks"] = []
            #: 段数在详情里给一个数（前端要显示"知识点段 N 个"），不回正文。
            data["segment_count"] = doc.segment_count
        nodes = doc.document_nodes.select_related("node").order_by("id")
        data["nodes"] = [
            {"id": n.node_id, "name": n.node.name, "source": n.source}
            for n in nodes
        ]
        return ok(data)

    def patch(self, request: Request, pk: int) -> Response:
        """改资料所属课程（存量资料归位 / 传错课修正）。

        ★ 只改课程，不动标题与共享范围：标题在导入链路里已定，
          共享范围有专属端点（会级联重算知识卡可见性），
          混进这条 PATCH 会让人以为改课程顺带改了可见性。
        """
        from apps.knowledge.views import _must_course

        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentCourseSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        course = _must_course(
            org_id, s.validated_data["course_id"], request.user,
        )
        doc = KnowledgeLibraryService.set_document_course(
            org_id=org_id, document_id=pk, course=course,
        )
        return ok(document_dict(doc), message="所属课程已更新")

    def delete(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        result = KnowledgeLibraryService.soft_delete_document(
            org_id=org_id, document_id=pk,
        )
        return ok(result, message="资料已软删，历史引用仍可追溯")


# ══════════════════════════════════════════════════════════════
#  资料 子操作：extract / nodes / visibility / reextract
# ══════════════════════════════════════════════════════════════


class KnowledgeDocumentExtractView(APIView):
    """`POST /documents/{id}/extract/` 重新抽取+切块（同步，可重试）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.knowledge.extract import extract_document
        from apps.media.services import MediaService

        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentExtractSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        if v.get("file"):
            upload = v["file"]
            content = upload.read()
            extracted = extract_document(
                upload.name or "", content, max_bytes=_max_upload_bytes(),
            )
            full_text = extracted.text
            page_counts = extracted.page_char_counts or None
        else:
            full_text = v.get("text") or doc.full_text
            page_counts = None
            if not (full_text or "").strip():
                raise ValidationFailed(detail="必须提供 file 或 text 才能抽取")

        # ★ 2026-12-05：重新抽取也必须先 AI 整理再切块，走后台任务。
        from apps.knowledge.normalize_job import submit as submit_normalize

        run_id = submit_normalize(
            org_id=org_id, document_id=pk, raw_text=full_text,
            page_char_counts=page_counts, operator_id=request.user.id,
        )
        return ok({
            "document_id": pk,
            "block_count": 0,
            "normalize_run_id": run_id,
        }, message="已受理，正在由 AI 整理原文")


class KnowledgeDocumentNodesView(APIView):
    """`PUT /documents/{id}/nodes/` 维护资料↔知识点。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def put(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentNodesSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        result = KnowledgeLibraryService.set_nodes(
            org_id=org_id, document_id=pk,
            node_ids=s.validated_data["node_ids"],
        )
        return ok(result, message="资料知识点关联已更新")


class KnowledgeDocumentVisibilityView(APIView):
    """`PUT /documents/{id}/visibility/` 共享切换 + 同事务级联（R37/R45）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def put(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentVisibilitySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        result = KnowledgeLibraryService.set_visibility(
            org_id=org_id, document_id=pk,
            visibility=s.validated_data["visibility"],
        )
        return ok(result, message="共享范围已更新，DERIVED 知识卡已级联重算")


class KnowledgeDocumentReextractView(APIView):
    """`POST /documents/{id}/reextract/` 整份重建：revision+1、旧块软删。

    ★ R43/R46：回退提示按 full_text_sha256 区分内容变更 / 切块边界调整。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentExtractSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data
        full_text = v.get("text") or doc.full_text
        # ★ 整段编排（软删旧块 + 新 revision 切块 + 推进 revision）收口到
        #   service 的同一事务，切块失败时旧块回滚、不丢资料内容（R43/R46）。
        result = KnowledgeLibraryService.reextract_document(
            org_id=org_id, document_id=pk, full_text=full_text,
        )
        return ok(result, message=f"已重建到第 {result['revision']} 版")


class KnowledgeDocumentParseView(APIView):
    """`POST /documents/{id}/parse/` AI 拆解资料全文 → 候选知识卡。

    ★ 本端点**不落库知识卡**：只写 `parse_status` / `analysis_batch_ref` 与
      `ai_call_log`（调用台账）。入库必须老师确认后调 `/commit/`。
    ★ 权限与 extract 同档：`IsTeacherAccount` + `can_write_content`，
      教师能把自己上传的资料走完整条链，不再要求机构管理员。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentParseSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        result = KnowledgeLibraryService.parse_document_candidates(
            org_id=org_id,
            document_id=pk,
            operator_id=getattr(request.user, "id", None),
            node_hints=v.get("node_hints"),
            batch_ref=v.get("batch_ref") or "",
            segment_ids=v.get("segment_ids"),
        )
        n = len(result.get("candidates") or [])
        message = (
            f"AI 拆出 {n} 条候选（{result.get('blocks_total', 0)} 块"
            f" / {result.get('batch_count', 1)} 批）；"
            "尚未入库，请逐条确认后提交"
        )
        if result.get("errors"):
            message += f"；{len(result['errors'])} 块未解析成功，见 errors"
        return ok(result, message=message)


class KnowledgeDocumentParseAsyncView(APIView):
    """`POST /documents/{id}/parse-async/` 后台 AI 拆解，立即返回 `run_id`。

    ★ 为什么要有它：44 块资料 = 44 次模型调用，同步跑必然超过网关 60s，
      超时后老师会重试 → 同一批调用付两遍钱。受理与执行分离后，
      关掉抽屉也不会中断，回来还能接着看结果。
    ★ 判据与同步端点**共用** `parse_job.submit` → `assert_parseable`，
      不存在「同步拦住、异步放过」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.knowledge import parse_job

        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentParseSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        r = parse_job.submit(
            org_id=org_id,
            document_id=pk,
            teacher_id=getattr(request.user, "id", None),
            node_hints=v.get("node_hints"),
            batch_ref=v.get("batch_ref") or "",
            segment_ids=v.get("segment_ids"),
        )
        if not r.get("submitted"):
            raise ZfError(
                ErrorCode.COMMON_INTERNAL_ERROR,
                detail=f"后台任务投递失败：{r.get('error') or '未知原因'}",
            )
        return ok(
            {
                "run_id": r["run_id"],
                "status": "PENDING",
                "blocks_total": r.get("blocks_total", 0),
            },
            message="已开始后台拆解，可以关掉页面，回来再看结果",
        )


class KnowledgeDocumentParseJobView(APIView):
    """`GET /documents/{id}/parse-job/` 拆解进度；成功时一并返回候选。

    ★ 轮询期间只返回进度（体积小）；终态成功才带 `candidates` 整包。
      缓存过期时返回 `expired: true`，前端提示「重跑」——
      不给一个空数组让老师以为「AI 一条都没拆出」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.knowledge import parse_job

        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        # ★ 读进度也要判读权限：候选正文就是资料内容。
        if not can_read_content(request.user, doc):
            raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="没有查看这份资料的权限")
        return ok(parse_job.progress(org_id=org_id, document_id=pk))


class KnowledgeDocumentCommitView(APIView):
    """`POST /documents/{id}/commit/` 老师确认后的候选逐条入库。

    ★ 必须带资料上下文：`commit_candidates(document_id=...)` 才会把知识卡
      绑到原文块（P2-A）。这是 P4 之前真实库 BlockRef=0 的根因。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        s = KnowledgeDocumentCommitSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = s.validated_data

        result = KnowledgeLibraryService.commit_document_candidates(
            org_id=org_id,
            document_id=pk,
            candidates=v["candidates"],
            batch_ref=v.get("batch_ref") or "",
            operator_id=getattr(request.user, "id", None),
            allow_unmatched=bool(v.get("allow_unmatched", True)),
        )
        bound = sum(
            1 for item in result.get("created_items") or []
            if item.get("block_ids")
        )
        message = (
            f"入库完成：新增 {result.get('created', 0)} 条，"
            f"跳过 {result.get('skipped', 0)} 条，失败 {result.get('failed', 0)} 条；"
            f"其中 {bound} 条已绑定原文块"
        )
        # ★ 待匹配不是失败：入库成功但暂时没有知识点，必须单独说出来，
        #   否则老师看到「新增 12 条」却不知道 5 条没归属。
        if result.get("pending_count"):
            message += (
                f"；{result['pending_count']} 条待匹配知识点"
                "（可在知识库「待匹配知识卡」里自动或手动匹配）"
            )
        if result.get("failed"):
            message += "；失败原因见 failed_items"
        return ok(result, message=message)


# ══════════════════════════════════════════════════════════════
#  原文块 详情 / 标记
# ══════════════════════════════════════════════════════════════


class KnowledgeBlockDetailView(APIView):
    """`GET /api/v1/knowledge/blocks/{id}/` 含上下文与标记历史。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        block = KnowledgeSourceBlock.objects.filter(
            pk=pk, org_id=org_id,
        ).first()
        if block is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="原文块不存在")
        # 可见性：PERSONAL 资料只有创建者能读。
        if block.document.visibility == "PERSONAL" and \
                block.document.created_by_id != request.user.id:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="原文块不存在")
        data = block_dict(block, context=True)
        data["historical_flags"] = flags_for_current_equivalent(
            org_id=org_id, block=block,
        )
        return ok(data)


class KnowledgeSegmentErrorView(APIView):
    """`POST /blocks/{id}/mark-segment-error/` 标记切块错误。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        # ★ 标记错误会改 block.lifecycle / 插 flag，属于写操作（方案第六节
        #   「资料写操作 → can_write_content」）。旧实现只验「同机构 + 是教师」，
        #   任何教师都能篡改他人资料的块状态 —— 越权，补写权限校验。
        block = KnowledgeSourceBlock.objects.filter(
            pk=pk, org_id=org_id, deleted_at__isnull=True,
        ).select_related("document").first()
        if block is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="原文块不存在")
        _assert_writable(request, block.document)
        s = KnowledgeSegmentErrorSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        result = KnowledgeLibraryService.mark_segment_error(
            org_id=org_id, block_id=pk,
            reason=s.validated_data.get("reason") or "",
            user_id=request.user.id,
        )
        return ok(result, message="已标记切块错误，等待复核")


# ══════════════════════════════════════════════════════════════
#  反向导航 / 证据追溯
# ══════════════════════════════════════════════════════════════


class KnowledgeNodeDocumentsView(APIView):
    """`GET /nodes/{id}/documents/` 知识点下资料（按 visibility 过滤）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        # 私有资料：仅当请求者是该资料的创建者才额外并入。
        docs = KnowledgeLibraryService.node_documents(
            org_id=org_id, node_id=pk, visibility="ORG",
        )
        mine = KnowledgeLibraryService.node_documents(
            org_id=org_id, node_id=pk, visibility="PERSONAL",
        )
        mine = [d for d in mine if d["created_by_id"] == request.user.id]
        return ok({"items": docs + mine, "total": len(docs) + len(mine)})


class KnowledgeEvidenceTraceView(APIView):
    """`GET /evidence/{ref_id}/trace/` 历史证据追溯（绑题目读权限，R29）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.common.scoping import can_read_question
        from apps.knowledge.services import EvidenceService

        org_id = _org_id(request)
        ref = QuestionEvidenceRef.objects.filter(
            pk=pk, org_id=org_id,
        ).select_related("question_ref__question").first()
        if ref is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="证据引用不存在")
        question = ref.question_ref.question
        if not can_read_question(request.user, question):
            raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="无权查看该题的证据")
        items = EvidenceService.trace(
            type("Ctx", (), {"user": request.user, "can_read": True})(),
            question_ref_id=ref.question_ref_id,
        )
        return ok({"question_id": question.pk, "ref_id": ref.pk, "items": items})


# ══════════════════════════════════════════════════════════════
#  证据取数（生成链路 collect 的诊断端点）
# ══════════════════════════════════════════════════════════════


class KnowledgeQuestionEvidencesView(APIView):
    """`GET /questions/{question_id}/evidences/` 题目「依据」区逐条证据（P3）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, question_id: int) -> Response:
        from apps.common.scoping import can_read_question
        from apps.knowledge.library_service import question_evidences
        from apps.questionbank.models import Question

        org_id = _org_id(request)
        # ★ 统一走 for_org（verify_question_bank 静态判据：apps 下不许
        #   绕过 for_org 直查 Question）；deleted_at 由 for_org 已过滤，
        #   这里再显式写一次是为了让「软删题仍可追溯」的口径可见。
        question = Question.objects.for_org(org_id).filter(
            pk=question_id, deleted_at__isnull=True,
        ).first()
        if question is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
        # ★ 与历史 trace 同一读判据：管理员本校可读，其它人只看自己。
        if not can_read_question(request.user, question):
            raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="无权查看该题的依据")
        return ok(question_evidences(org_id=org_id, question=question))


class KnowledgeBlockQuestionsView(APIView):
    """`GET /blocks/{id}/questions/` 原文块 → 反向题目导航（P3）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.common.scoping import can_read_question

        org_id = _org_id(request)
        block = KnowledgeSourceBlock.objects.filter(
            pk=pk, org_id=org_id,
        ).select_related("document").first()
        if block is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="原文块不存在")
        if block.document.visibility == "PERSONAL" and \
                block.document.created_by_id != request.user.id:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="原文块不存在")
        questions: dict[int, dict[str, Any]] = {}
        refs = QuestionEvidenceRef.objects.filter(
            org_id=org_id, block_id=pk,
        ).select_related(
            "question_ref__question", "question_ref__entry_version",
        ).order_by("question_ref__question_id", "pk")
        for ref in refs:
            question = ref.question_ref.question
            if question.pk in questions or not can_read_question(request.user, question):
                continue
            questions[question.pk] = {
                "id": question.pk,
                "stem_text": (question.stem_text or "")[:200],
                "status": question.status,
                "question_ref_id": ref.question_ref_id,
                "verify_state": ref.verify_state,
                "entry_title": (
                    ref.question_ref.entry_version.title
                    if ref.question_ref.entry_version_id else ""
                ),
            }
        items = sorted(questions.values(), key=lambda q: q["id"])
        return ok({"block_id": pk, "items": items, "total": len(items)})


class KnowledgeEvidenceCollectView(APIView):
    """`GET /evidence/collect/?node_ids=1,2` 诊断证据池（R29 collect 路径）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.knowledge.services import EvidenceService

        org_id = _org_id(request)
        raw = request.query_params.get("node_ids") or ""
        try:
            node_ids = [int(x) for x in raw.split(",") if x.strip().isdigit()]
        except ValueError:
            raise ValidationFailed(detail="node_ids 必须是逗号分隔的整数")
        if not node_ids:
            raise ValidationFailed(detail="缺少 node_ids")
        # ★ R21：显式传 org_id，让 collect 按租户收窄。node_id 是全局主键，
        #   不收窄则教师可传他校 node_id 探测他校 ORG 资料全文（跨校泄露）。
        ctx = type("Ctx", (), {
            "user": request.user, "can_read": True, "org_id": org_id,
        })()
        items = EvidenceService.collect(ctx, node_ids)
        return ok({"items": items, "total": len(items)})


# ══════════════════════════════════════════════════════════════
#  块质量治理（2026-12-06，方案 49 §B3）
# ══════════════════════════════════════════════════════════════


class KnowledgeBlockQualityView(APIView):
    """`GET /documents/{id}/quality/` 段质量总览 + 缺陷清单（P1 读路径已迁段）。

    ★ 2026-12-20（P1）：读的已是当前 revision 的 `KnowledgeDocumentSegment`，
      不再查询/依赖 `KnowledgeSourceBlock`。判据仍是同一个纯函数
      `block_scan.scan_block(seg.text)`，所以新旧文本的 A/B/C、缺陷区间、锚点同源。
      URL 与历史 view 名保留给调用方迁移；响应字段用 segments / *_segments。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        doc = scope_assets(
            KnowledgeDocument.objects.filter(
                pk=pk, org_id=org_id, deleted_at__isnull=True),
            request.user,
            owner_id=request.query_params.get("owner_id") or None,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")

        from apps.knowledge.block_scan import scan_block
        from apps.knowledge.models import KnowledgeDocumentSegment

        segments = list(
            KnowledgeDocumentSegment.objects.filter(
                document=doc, revision=doc.current_revision,
            ).order_by("ordinal").only("id", "ordinal", "heading_path", "text")
        )
        dist = {"A": 0, "B": 0, "C": 0}
        detail = []
        info = 0
        for seg in segments:
            grade, defects, _anchors = scan_block(seg.text)
            dist[grade] = dist.get(grade, 0) + 1
            if defects:
                detail.append({
                    "segment_id": seg.pk, "ordinal": seg.ordinal,
                    "heading_path": seg.heading_path, "grade": grade,
                    "defects": [
                        {"code": d.get("code"), "start": d.get("start"),
                         "end": d.get("end"), "text": (d.get("text") or "")[:40]}
                        for d in defects
                    ],
                })
                if all(d.get("code") == "TAIL" for d in defects):
                    info += 1
        return ok({
            "document_id": doc.pk,
            "revision": doc.current_revision,
            "segments": len(segments),
            "grade_dist": dist,
            # ★ 两个口径分开报（2026-12-06）：`defect_blocks` 是「有标记的块」，
            #   含 TAIL 这种**零宽信息标记**（块尾是图注/公式，教材常态）；
            #   `degraded_blocks` 才是「真的降级了」的块（B/C）。
            #   只报前一个会让老师以为"189 个块有问题"，而其中 187 个是 A 级。
            #   P1 后统计单位改为段，字段名同步为 *_segments；口径不变。
            "defect_segments": len(detail),
            "degraded_segments": dist.get("B", 0) + dist.get("C", 0),
            "info_segments": info,
            "items": detail[:200],
        })


class KnowledgeDocumentReviseView(APIView):
    """`POST /documents/{id}/revise/` 对 B/C 级块跑 AI 修订（**只出建议，不写库**）。

    ★ 边界：本端点返回 `revised_text` 供老师确认，**不直接改块**。
      理由：块是引文校验的基准，未经确认就改，历史引文会集体失效。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.knowledge.revise_service import revise_block

        org_id = _org_id(request)
        doc = KnowledgeDocument.objects.filter(
            pk=pk, org_id=org_id, deleted_at__isnull=True).select_related("course").first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        _assert_writable(request, doc)

        limit = min(int(request.data.get("limit") or 20), 50)
        blocks = list(
            KnowledgeSourceBlock.objects.filter(
                document=doc, revision=doc.current_revision,
                deleted_at__isnull=True,
            ).exclude(quality_grade="A").order_by("seq")[:limit]
        )
        if not blocks:
            return ok({"document_id": doc.pk, "candidates": 0, "items": []},
                      message="没有 B/C 级块需要修订")

        items = []
        for b in blocks:
            r = revise_block(
                org_id=org_id,
                block={"seq": b.seq, "text": b.text,
                       "heading_path": b.heading_path,
                       "quality_grade": b.quality_grade,
                       "quality_defects": b.quality_defects},
                course_name=doc.course.name if doc.course_id else "",
                operator_id=request.user.id,
            )
            items.append({
                "block_id": b.pk, "seq": b.seq, "page_no": b.page_no,
                "grade": b.quality_grade,
                "accepted": r["accepted"],
                "partial": r.get("partial", False),
                "changes": r["changes"],
                "rejected": r["rejected"],
                "uncertain": r["uncertain"],
                "before": (b.text or "")[:400],
                "after": (r["revised_text"] or "")[:400],
                "status": (r["call"] or {}).get("status"),
            })
        return ok({
            "document_id": doc.pk,
            "candidates": len(blocks),
            "accepted": sum(1 for x in items if x["accepted"]),
            "items": items,
        })


class KnowledgeSemanticMountView(APIView):
    """`POST /documents/{id}/mount-semantic/` 对未绑定卡跑 AI 语义回挂。

    ★ 参数：`limit`（本次最多判几条，默认 20 / 上限 50）。
    ★ 只写 SUPPORT 且证据可反查的；`dry_run=true` 时只返回判定不写库。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.knowledge.semantic_mount import mount_entries

        org_id = _org_id(request)
        doc = KnowledgeDocument.objects.filter(
            pk=pk, org_id=org_id, deleted_at__isnull=True).select_related("course").first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")

        limit = min(int(request.data.get("limit") or 20), 50)
        dry = bool(request.data.get("dry_run"))

        blocks = list(KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True,
        ).order_by("seq"))
        # 块 → 任务：用 heading_path 第 2 段（任务标题）分组，按出现顺序对齐库内任务
        tasks = list(
            Task.objects.filter(course_id=doc.course_id, deleted_at__isnull=True)
            .select_related("chapter").order_by("chapter__seq", "seq"))
        task_names: list[str] = []
        for b in blocks:
            parts = [x.strip() for x in (b.heading_path or "").split(" / ") if x.strip()]
            if len(parts) >= 2 and parts[1] not in task_names:
                task_names.append(parts[1])
        order = [(t.chapter.seq, t.seq) for t in tasks]
        name2tid = {n: tasks[i].pk for i, n in enumerate(task_names) if i < len(tasks)}
        tid2blocks: dict[int, list] = {}
        for b in blocks:
            parts = [x.strip() for x in (b.heading_path or "").split(" / ") if x.strip()]
            tid = name2tid.get(parts[1]) if len(parts) >= 2 else None
            if tid:
                tid2blocks.setdefault(tid, []).append(b)

        bound = {r["entry_id"] for r in KnowledgeEntryBlockRef.objects.filter(
            block__document=doc, block__revision=doc.current_revision).values("entry_id")}
        entry_tasks: dict[int, set[int]] = {}
        for eid, tid in KnowledgeEntryNode.objects.filter(
            entry__course_id=doc.course_id, entry__deleted_at__isnull=True,
            node__task_id__isnull=False,
        ).values_list("entry_id", "node__task_id"):
            entry_tasks.setdefault(eid, set()).add(tid)

        items = []
        for e in KnowledgeEntry.objects.filter(
                course_id=doc.course_id, deleted_at__isnull=True).values("id", "title", "content"):
            if e["id"] in bound:
                continue
            wanted = entry_tasks.get(e["id"]) or set()
            cands = [b for t in wanted for b in tid2blocks.get(t, [])]
            if not cands:
                continue
            items.append({
                "entry_id": e["id"], "title": e["title"], "content": e["content"],
                "candidates": [
                    {"block_id": b.pk, "text": b.text, "page_no": b.page_no,
                     "heading_path": b.heading_path}
                    for b in cands[:8]
                ],
            })
            if len(items) >= limit:
                break

        if not items:
            return ok({"document_id": doc.pk, "pending": 0, "written": 0},
                      message="没有待回挂的知识卡")

        res = mount_entries(org_id=org_id, items=items, operator_id=request.user.id)
        written = 0
        if not dry:
            for r in res["results"]:
                if r["verdict"] != "SUPPORT" or not r["block_ids"]:
                    continue
                entry = KnowledgeEntry.objects.filter(pk=r["entry_id"]).first()
                if entry is None:
                    continue
                for bid in r["block_ids"]:
                    blk = next((b for b in blocks if b.pk == bid), None)
                    if blk is None:
                        continue
                    KnowledgeEntryBlockRef.objects.get_or_create(
                        entry=entry, block=blk,
                        defaults={"org_id": org_id, "seq": blk.seq, "weight": 0.8})
                    written += 1
        return ok({
            "document_id": doc.pk,
            "pending": len(items),
            "supported": res["supported"],
            "errors": res["errors"],
            "written": written,
            "dry_run": dry,
            "results": res["results"][:50],
        })


class KnowledgeDocumentSegmentsView(APIView):
    """资料的知识点段列表（方案 51 §7.3 资料页）。

    ★ 替代 `blocks/*` 与 `documents/{id}/quality`：资料页只展示
      「知识点段 N 个 / 候选卡 M 张 / 待采纳 K」，块维度的接口随块一起退场。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.knowledge.segments import (
            ensure_segments,
            segment_payload,
            segments_of,
        )

        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        if not doc.segment_count:
            # ★ 首次访问补建：老资料没走过新链路，不能让人看到空页面。
            #   幂等（`(document, revision, ordinal)`），重复访问不会新增。
            try:
                ensure_segments(doc, refresh=True)
            except ValidationFailed:
                # 切段失败（正文为空/超长）不该让页面 500：返回空列表 +
                # 明确原因，老师看到的是「为什么没有段」而不是一个红块。
                logger.exception("资料 %s 切段失败", doc.pk)
        segs = segments_of(doc)
        actions: dict[str, int] = {}
        for s in segs:
            actions[s.action] = actions.get(s.action, 0) + 1
        pending_actionable = sum(
            1 for s in segs
            if s.action in ("NEW", "UPDATE") and s.applied_at is None
        )
        # ★ 分页（默认 200 段）：624 段 × 200 字正文 ≈ 470 KB，
        #   一次全给会让首屏渲染卡 6–12 秒（实测）。分页只切"渲染量"，
        #   上面的 total / actions 统计仍按**全量**算——数字必须是真的。
        try:
            page = max(1, int(request.query_params.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            size = min(500, max(1, int(request.query_params.get("page_size") or 200)))
        except (TypeError, ValueError):
            size = 200
        full = str(request.query_params.get("full") or "") in ("1", "true")
        chunk = segs[(page - 1) * size: page * size]
        return ok({
            "document_id": doc.pk,
            "revision": doc.current_revision,
            "total": len(segs),
            "actions": actions,
            "pending_actionable": pending_actionable,
            "candidates": sum(s.candidate_count for s in segs),
            "page": page,
            "page_size": size,
            "items": [segment_payload(s, full=full) for s in chunk],
        })


class KnowledgeSegmentActionView(APIView):
    """就地改判一段的卡动作（新建卡 / 更新卡 / 跳过）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def patch(self, request: Request, pk: int) -> Response:
        from apps.knowledge.segments import segment_payload, set_segment_action

        org_id = _org_id(request)
        payload = request.data or {}
        seg = set_segment_action(
            org_id=org_id,
            segment_id=pk,
            action=str(payload.get("action") or ""),
            entry_id=payload.get("entry_id"),
            operator_id=getattr(request.user, "pk", None),
        )
        # ★ 改判要留审计：卡动作决定"这段会不会建卡"，
        #   事后追「这张卡为什么没建」只有审计能回答。
        from apps.audit.models import AuditAction
        from apps.audit.services import audit_log

        # ★★ `audit_log` 是 `AuditService` 的**实例**，不是函数 ——
        #   必须 `audit_log.record(action, target, operator_id, *, org_id=...)`。
        #   写成 `audit_log(...)` 直接 `TypeError: 'AuditService' object is not callable`
        #   → 接口 500，而业务数据其实已经写进去了（最坏的一种失败形态）。
        #   ★ 同一个坑 `paper/services.py:345` 已经记过注释，我仍踩了一次：
        #     新写审计调用前，先 grep 一处既有用法。
        audit_log.record(
            AuditAction.KNOWLEDGE_ENTRY_UPDATE.value,
            ("knowledge_document_segment", seg.pk),
            operator_id=getattr(request.user, "pk", None),
            org_id=org_id,
            after={"action": seg.action, "matched_entry_id": seg.matched_entry_id},
            reason="段落卡动作改判",
        )
        return ok(segment_payload(seg))


class KnowledgeDocumentApplyView(APIView):
    """`POST /documents/{id}/apply/` 执行段落的卡动作（方案 51 §S4）。

    请求体：
    ```json
    {"segment_ids": [12, 13], "limit": 5}
    ```

    - `segment_ids` 省略 → 按段号顺序取前 `limit` 个 NEW/UPDATE 段；
    - 响应带 `remaining`，前端循环调用直到它为 0（每批都有明确结果，
      不用再发明一套任务状态机）。

    ★ 分批不做成异步任务：一批 5 段约 40 秒，落在网关 60 秒内；
      而异步任务要多一套「状态机 + 轮询 + 断点续跑」，收益不抵复杂度。
      （上传解析是 600 段 × 8 秒，所以才必须异步——两者规模不同。）
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.knowledge.segment_apply import apply_document_segments

        org_id = _org_id(request)
        doc = _get_document(org_id, pk)
        _assert_writable(request, doc)
        payload = request.data or {}
        raw_ids = payload.get("segment_ids") or []
        try:
            seg_ids = [int(x) for x in raw_ids][:50] if raw_ids else None
        except (TypeError, ValueError):
            raise ValidationFailed(detail="segment_ids 必须是整数数组")
        try:
            limit = int(payload.get("limit") or 5)
        except (TypeError, ValueError):
            limit = 5

        res = apply_document_segments(
            doc, org_id=org_id,
            operator_id=getattr(request.user, "pk", None),
            segment_ids=seg_ids, limit=limit,
        )
        if res["created"] or res["rewrites"]:
            # ★ 这两个 import 不能少：`audit_log` / `AuditAction` 只在
            #   `KnowledgeSegmentActionView` 方法内 import 过，本方法看不到。
            #   缺了的表现是 `NameError` → 500，而**建卡已经写进库了**——
            #   前端看到失败、数据其实成功，最难对账的一种失败。
            from apps.audit.models import AuditAction
            from apps.audit.services import audit_log

            audit_log.record(
                AuditAction.KNOWLEDGE_ENTRY_UPDATE.value,
                ("knowledge_document", doc.pk),
                operator_id=getattr(request.user, "pk", None),
                org_id=org_id,
                after={
                    "created": len(res["created"]),
                    "rewrites": len(res["rewrites"]),
                    "failed": len(res["failed"]),
                },
                reason="按段落动作生成知识卡 / 重构候选",
            )
        return ok(res, message=(
            f"新建 {len(res['created'])} 张、生成候选 {len(res['rewrites'])} 条"
            f"，剩余 {res['remaining']} 段"
        ))
