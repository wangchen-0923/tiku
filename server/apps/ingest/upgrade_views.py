"""导入板块升级视图：健康预检、AI 一键补全、无异常一键确认、纠偏 4 件套、Excel 模板与报告。"""

from __future__ import annotations

from django.http import HttpResponse
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.ingest import clean_gate, extract, item_ops, page_classifier


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        from apps.common.exceptions import ErrorCode, ZfError

        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


class IngestExcelTemplateView(APIView):
    """`GET /api/v1/ingest/template/` 下载标准 Excel 导入模板。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> HttpResponse:
        raw = extract.build_excel_template()
        resp = HttpResponse(
            raw,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = 'attachment; filename="zhifou_question_template.xlsx"'
        return resp


class IngestXlsxInspectView(APIView):
    """`POST /api/v1/ingest/xlsx-inspect/` 探查 Excel 表头与前 3 行样本。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        f = request.FILES.get("file")
        if f is None:
            return Response({"code": "COMMON.VALIDATION_ERROR", "message": "请上传 Excel 文件"}, status=400)
        info = extract.inspect_xlsx(f.read())
        return ok(info)


class IngestPagesInspectView(APIView):
    """`POST /api/v1/ingest/inspect-pages/` 导入前识别每页角色（0.3s 秒返缩略图，扫描页转后台轮询）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        f = request.FILES.get("file")
        if f is None:
            return Response({"code": "COMMON.VALIDATION_ERROR", "message": "请上传试卷文件"}, status=400)
        data = f.read()
        if not data:
            return Response({"code": "COMMON.VALIDATION_ERROR", "message": "上传文件为空"}, status=400)
        info = page_classifier.start_inspect_pages(
            data,
            f.name or "upload.pdf",
            org_id=int(getattr(request.user, "org_id", None) or 0),
            user_id=int(request.user.id),
        )
        return ok(info)


class IngestPagesInspectStatusView(APIView):
    """`GET /api/v1/ingest/inspect-pages/{inspect_id}/` 查询扫描页渐进预检状态。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, inspect_id: str) -> Response:
        info = page_classifier.get_inspect_pages_status(
            inspect_id,
            org_id=int(getattr(request.user, "org_id", None) or 0),
            user_id=int(request.user.id),
        )
        if info is None:
            return Response({"code": "COMMON.NOT_FOUND", "message": "预检任务不存在或已过期"}, status=404)
        return ok(info)


class IngestBatchHealthView(APIView):
    """`GET /api/v1/ingest/batches/{id}/health/` 批次健康分桶汇总。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        res = clean_gate.summarize_batch_health(org_id=_org_id(request), batch_id=pk)
        return ok(res)


class IngestBatchAIAutofillView(APIView):
    """`POST /api/v1/ingest/batches/{id}/ai-autofill/` 一键补全缺失知识点与难度。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        force = bool((request.data or {}).get("force", False))
        res = clean_gate.ai_autofill_batch(
            org_id=_org_id(request), user=request.user, batch_id=pk, force=force,
        )
        return ok(res, message=f"已补全 {res['filled_nodes']} 道知识点、{res['filled_difficulty']} 道难度")


class IngestBatchConfirmCleanView(APIView):
    """`POST /api/v1/ingest/batches/{id}/items/confirm-clean/` 一键确认无异常题。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        res = clean_gate.confirm_clean_items(
            org_id=_org_id(request), user=request.user, batch_id=pk,
        )
        return ok(res, message=f"已确认 {res['confirmed_count']} 道无异常题")


class IngestBatchPatchItemsView(APIView):
    """`POST /api/v1/ingest/batches/{id}/items/batch-patch/` 批量改题型/知识点/难度。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        d = request.data or {}
        res = item_ops.batch_patch_items(
            org_id=_org_id(request),
            user=request.user,
            batch_id=pk,
            item_ids=[int(x) for x in (d.get("item_ids") or [])],
            qtype=d.get("qtype"),
            node_id=d.get("node_id"),
            difficulty=d.get("difficulty"),
            status=d.get("status"),
        )
        return ok(res, message=f"已批量更新 {res['updated']} 题")


class IngestBatchPasteAnswersView(APIView):
    """`POST /api/v1/ingest/batches/{id}/paste-answers/` 快捷粘贴答案串。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        d = request.data or {}
        res = item_ops.paste_answers_batch(
            org_id=_org_id(request),
            user=request.user,
            batch_id=pk,
            raw_text=str(d.get("raw_text") or ""),
            apply=bool(d.get("apply", True)),
        )
        return ok(res, message=f"匹配 {res['matched_count']} 题，更新 {res['updated']} 题")


class IngestBatchReportView(APIView):
    """`GET /api/v1/ingest/batches/{id}/report/` 导入去向报告。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        res = clean_gate.build_batch_report(org_id=_org_id(request), batch_id=pk)
        return ok(res)


class IngestBatchIssuesCsvView(APIView):
    """`GET /api/v1/ingest/batches/{id}/issues.csv` 导出异常题目 CSV。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> HttpResponse:
        raw = clean_gate.export_issues_csv(org_id=_org_id(request), batch_id=pk)
        resp = HttpResponse(raw, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="ingest_batch_{pk}_issues.csv"'
        return resp


class IngestItemMergePrevView(APIView):
    """`POST /api/v1/ingest/items/{id}/merge-prev/` 合并到上一题。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        res = item_ops.merge_item_with_prev(
            org_id=_org_id(request), user=request.user, item_id=pk,
        )
        return ok(res, message="已合并到上一题")


class IngestItemSplitView(APIView):
    """`POST /api/v1/ingest/items/{id}/split/` 拆分为两题。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        d = request.data or {}
        res = item_ops.split_item(
            org_id=_org_id(request),
            user=request.user,
            item_id=pk,
            split_at=d.get("split_at"),
            second_stem=str(d.get("second_stem") or ""),
        )
        return ok(res, message="已拆分为两道题")


class IngestItemFigureSplitDividersView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/split-dividers/` 分割线微调切分选项图。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        d = request.data or {}
        res = item_ops.split_figure_by_dividers(
            org_id=_org_id(request),
            user=request.user,
            item_id=pk,
            layout=str(d.get("layout") or ""),
            x_splits=list(d.get("x_splits") or []),
            y_split=d.get("y_split"),
            source_index=d.get("source_index"),
            source_asset_id=d.get("source_asset_id"),
            page=d.get("page"),
            rect=d.get("rect"),
            strip_labels=bool(d.get("strip_labels", True)),
            attach=bool(d.get("attach", True)),
        )
        return ok(res, message="选项图已按分割线切分" if res.get("attached") else "已生成切分预览")


class IngestItemFigureEraseView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/{index}/erase/` 魔术橡皮擦（支持撤销）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, index: int) -> Response:
        d = request.data or {}
        res = item_ops.erase_figure_regions(
            org_id=_org_id(request),
            user=request.user,
            item_id=pk,
            index=index,
            strokes=d.get("strokes"),
            rects=d.get("rects"),
            auto_trim=bool(d.get("auto_trim", False)),
            revert=bool(d.get("revert", False)),
        )
        return ok(res, message="已撤回擦除" if d.get("revert") else "已擦除多余区域")


class IngestItemFigureUploadView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/upload/` 截图粘贴 / 本地上传配图并绑定。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        f = request.FILES.get("file")
        d = request.data or {}
        raw_bytes = f.read() if f is not None else None
        raw_replace = d.get("replace_by_attach_point", True)
        replace_flag = (
            raw_replace.lower() not in ("false", "0", "no")
            if isinstance(raw_replace, str)
            else bool(raw_replace)
        )
        res = item_ops.upload_figure_for_item(
            org_id=_org_id(request),
            user=request.user,
            item_id=pk,
            attach_point=str(d.get("attach_point") or "STEM"),
            raw_bytes=raw_bytes,
            data_url=str(d.get("data_url") or ""),
            replace_by_attach_point=replace_flag,
        )
        return ok(res, message="配图已上传并绑定")


class IngestAISolverConfigView(APIView):
    """`GET/PUT /api/v1/ingest/ai-solver-config/` 读写单/多 AI 求解复核配置。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.ingest import ai_solver

        res = ai_solver.get_solver_config(
            org_id=_org_id(request),
            user_id=getattr(request.user, "id", None),
        )
        return ok(res)

    def put(self, request: Request) -> Response:
        from apps.ingest import ai_solver

        res = ai_solver.save_solver_config(
            org_id=_org_id(request),
            user_id=getattr(request.user, "id", None),
            data=request.data or {},
        )
        return ok(res, message="AI 求解与复核配置已保存")


class IngestItemAISolveView(APIView):
    """`POST /api/v1/ingest/items/{id}/ai-solve/` 单题一键生成答案、解析与交叉复核。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import ai_solver

        d = request.data or {}
        mode = str(d.get("mode") or "all")
        override_multi = d.get("multi_ai", None)
        res = ai_solver.solve_item(
            org_id=_org_id(request),
            user=request.user,
            item_id=pk,
            mode=mode,
            override_multi=None if override_multi is None else bool(override_multi),
            force_explanation=True,
        )
        return ok(res, message="已完成 AI 答案与解析生成")


class IngestItemAISolveAdoptView(APIView):
    """`POST /api/v1/ingest/items/{id}/ai-solve/adopt/` 采纳某个模型或保留原答案。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import ai_solver

        d = request.data or {}
        action = str(d.get("action") or "use_model")
        model_index = d.get("model_index")
        res = ai_solver.adopt_review_choice(
            org_id=_org_id(request),
            user=request.user,
            item_id=pk,
            action=action,
            model_index=int(model_index) if model_index is not None else None,
            answer_raw=d.get("answer_raw"),
            explanation=d.get("explanation"),
        )
        return ok(res, message="已更新答案与复核状态")


class IngestBatchAISolveView(APIView):
    """`POST /api/v1/ingest/batches/{id}/ai-solve-batch/` 批量一键生成/复核全批次题目。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import ai_job

        d = request.data or {}
        mode = str(d.get("mode") or "fill_missing")
        res = ai_job.submit_solve(
            org_id=_org_id(request),
            batch_id=pk,
            user=request.user,
            mode=mode,
        )
        return ok(res, message="已启动批量 AI 答案与解析任务")
