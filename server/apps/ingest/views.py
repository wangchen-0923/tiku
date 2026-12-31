"""导入流水线 · 视图层。

职责：参数校验、权限、调 `pipeline`、序列化输出。
★ 不做业务计算（切题、题型推断、重复判定都在 `pipeline.py` / `segmenter.py`）。
"""

from __future__ import annotations

import logging

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.common.scoping import can_read_content, resolve_asset_owner
from apps.ingest import pipeline
from apps.ingest.models import (
    PURPOSE_BANK,
    PURPOSE_MANUAL,
    IngestBatch,
    IngestItem,
)
from apps.ingest.serializers import (
    IngestApplySerializer,
    IngestBatchScopeSerializer,
    IngestExamMetaSerializer,
    IngestFigureMoveSerializer,
    IngestItemPatchSerializer,
    IngestUploadSerializer,
)

logger = logging.getLogger(__name__)

#: 单份上传上限（MB）。★ 单老师一次一份，20MB 够装 100 页带图 Word
MAX_UPLOAD_MB = 20


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                      detail="当前账号未绑定机构")
    return int(org_id)


def _truthy(raw: str | None) -> bool:
    """查询串里的布尔。★ 只认显式写法，`""` 与 `0` 都是 False。"""
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _int_param(request: Request, name: str, default: int,
               lo: int, hi: int) -> int:
    """整数查询参数。

    ★ 越界**夹取**而不是抛 400：分页参数被前端写错不该让列表整页空白；
      非数字则报 400 —— 那说明调用方 bug，静默按默认值会掩盖它。
    """
    raw = request.query_params.get(name)
    if raw in (None, ""):
        return default
    try:
        v = int(raw)
    except (TypeError, ValueError):
        raise ValidationFailed(detail=f"{name} 必须是整数，收到 {raw!r}")
    return max(lo, min(hi, v))


def _read_upload(f, label: str = "文件") -> bytes:
    """读上传字节，大小与空文件校验**只此一处**。

    ★ 试卷与答案文件共用：两处各写一份上限，迟早出现「答案文件能传 40MB、
      试卷只能 20MB」这种没人解释得清的差异，而错误文案还会各说一套。
    """
    if f.size > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValidationFailed(
            detail=f"{label}过大（{f.size // 1024 // 1024}MB），"
                   f"上限 {MAX_UPLOAD_MB}MB")
    data = f.read()
    if not data:
        raise ValidationFailed(detail=f"{label}是空的")
    return data


class IngestBatchListCreateView(APIView):
    """`GET /api/v1/ingest/batches/` 列表 · `POST` 上传并切题。

    `POST` 是 `multipart/form-data`，字段名 `file`。
    ★★ 切题**后台化**（F2）：这里只做归档 + 建批次行，立刻返回，
      真正的抽取/切题在 `parse_job` 线程里跑，进度由
      `GET batches/{id}/parse-progress/` 供数。
      修前是同步的 —— 而同步请求里不可能有中途进度，
      界面上的「进度条」只能是定时器走的动画。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        # ★★ 默认只列**题库导入**批次。框选录入（MANUAL）的批次也在这张表里，
        #   但它没有 `IngestItem`、「待确认题」永远是 0 —— 混进这个列表
        #   只会让老师以为有一批活没干。要看就显式 `?purpose=MANUAL`。
        purpose = request.query_params.get("purpose") or "BANK"
        # ★★ 只列当前账号创建的导入任务（2026-11-23）。
        #   修前只按 org_id 过滤 → 普通教师能看到同校其他账号建的批次
        #   （「没做完的导入」混着别人的活）。与题/卷/作业统一口径：
        #   默认只看自己；管理员显式 ?owner_id= 才看他人（资产管理页）。
        owner_id = resolve_asset_owner(
            request.user, request.query_params.get("owner_id"))
        rows, meta = pipeline.list_batches(
            org_id=org_id,
            purpose=purpose,
            unfinished=_truthy(request.query_params.get("unfinished")),
            limit=_int_param(request, "limit", 50, 1, 200),
            offset=_int_param(request, "offset", 0, 0, 100_000),
            owner_id=owner_id,
        )
        return ok({"items": rows, **meta})

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = IngestUploadSerializer(
            data=request.data, context={"org_id": org_id})
        s.is_valid(raise_exception=True)
        f = s.validated_data["file"]
        data = _read_upload(f)
        # ★ 答案文件（2026-11-09）：可选。**不传时一个键都不往后传** ——
        #   `answer_data=None` 是「这次没有答案文件」，与「传了个空文件」
        #   必须是两种结果（后者是 400，见 `_read_upload`）。
        answer_f = s.validated_data.get("answer_file")
        answer_data = (_read_upload(answer_f, "答案文件")
                       if answer_f is not None else None)

        purpose = s.validated_data.get("purpose") or PURPOSE_BANK
        # ★★ F2：切题后台化。同步跑的时候 HTTP 响应只在最后发一次，
        #   期间前端收不到任何字节 —— 「进度条」只能靠定时器匀速走到 90%，
        #   那是动画不是进度。现在这里只做「归档 + 建批次行」这两件快事，
        #   立刻返回 `batch_id`，前端拿它轮询 `parse-progress/`。
        res = pipeline.start_batch_async(
            org_id=org_id, user=request.user,
            filename=f.name or "upload.docx", data=data,
            ai_scope=list(s.validated_data.get("ai_scope") or []),
            purpose=purpose,
            course_id=s.validated_data.get("course_id"),
            # ★ 多选科目（2026-11-15）。空列表 = 全部科目 —— 由序列化器
            #   归一成 `[]`，流水线据此写 `course_ids=[]` 而不是 NULL。
            course_ids=list(s.validated_data.get("course_ids") or []),
            answer_filename=(answer_f.name or "answer.docx") if answer_f else "",
            answer_data=answer_data,
            engine=s.validated_data.get("engine") or "LOCAL",
            target_collection_id=s.validated_data.get("target_collection_id"),
            default_tags=list(s.validated_data.get("default_tags") or []),
            auto_approve=bool(s.validated_data.get("auto_approve", True)),
            page_roles=dict(s.validated_data.get("page_roles") or {}),
        )
        return ok(res, message="已上传，正在切题")


class IngestBatchDetailView(APIView):
    """`GET /api/v1/ingest/batches/{id}/` 批次 + 逐题校对数据。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        # ★ 教师只能打开自己建的批次（列表既已收窄，详情不能用 id 绕过）。
        #   404 而非 403：与列表「看不到」同口径，不泄露别人批次的存在。
        if batch is None or not can_read_content(request.user, batch):
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        items = [pipeline.serialize_item(it)
                 for it in batch.items.order_by("seq")]
        pipeline.attach_reading_group_shared_figures(items)
        counts: dict[str, int] = {}
        for it in items:
            counts[it["status"]] = counts.get(it["status"], 0) + 1
        from apps.ingest.clean_gate import summarize_batch_health

        return ok({
            "id": batch.id,
            "source_type": batch.source_type,
            "source_type_label": batch.get_source_type_display(),
            "purpose": batch.purpose,
            "status": batch.status,
            "status_label": batch.get_status_display(),
            "engine": batch.engine,
            "auto_approve": batch.auto_approve,
            "default_tags": batch.default_tags or [],
            "target_collection_id": batch.target_collection_id,
            "detected_count": batch.detected_count,
            "confirmed_count": batch.confirmed_count,
            "course_ids": batch.scope_course_ids,
            "warnings": batch.warnings or [],
            "parse_log": batch.parse_log or {},
            "answer_match": batch.answer_match,
            "exam_meta": batch.exam_meta or {},
            "counts": counts,
            "health": summarize_batch_health(org_id=org_id, batch_id=batch.id),
            "items": items,
        })

    def patch(self, request: Request, pk: int) -> Response:
        """改本批次的科目范围（校对页「科目」可改，2026-11-16）。

        body：`{"course_ids": [1, 2], "clear_out_of_scope": false}`

        ★ 为什么放在批次详情上而不是新开一条路由：改的是**批次的同一个属性**
          （`course_ids`），GET 已经在这里返回它；另开 `/scope/` 会让
          「读这条属性」和「写这条属性」落在两个端点，权限与校验迟早分叉。
        ★ 越界知识点默认**拒绝**（400 + `out_of_scope` 明细），
          要清空必须显式传 `clear_out_of_scope=true`（见
          `pipeline.set_batch_scope` 的 docstring）。
        """
        data = request.data or {}
        if "exam_meta" in data and "course_ids" not in data:
            org_id = _org_id(request)
            batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
            if batch is None or not can_read_content(request.user, batch):
                raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
            es = IngestExamMetaSerializer(data=data.get("exam_meta") or {})
            es.is_valid(raise_exception=True)
            merged = dict(batch.exam_meta or {})
            merged.update(es.validated_data)
            batch.exam_meta = merged
            batch.save(update_fields=["exam_meta"])
            return ok(
                {"id": batch.id, "exam_meta": batch.exam_meta},
                message="真题标记已更新",
            )

        s = IngestBatchScopeSerializer(
            data=data, context={"org_id": _org_id(request)})
        s.is_valid(raise_exception=True)
        res = pipeline.set_batch_scope(
            org_id=_org_id(request), user=request.user, batch_id=pk,
            course_ids=list(s.validated_data.get("course_ids") or []),
            clear_out_of_scope=bool(
                s.validated_data.get("clear_out_of_scope") or False),
        )
        if "exam_meta" in data:
            batch = IngestBatch.objects.for_org(_org_id(request)).filter(pk=pk).first()
            if batch is not None:
                es = IngestExamMetaSerializer(data=data.get("exam_meta") or {})
                es.is_valid(raise_exception=True)
                merged = dict(batch.exam_meta or {})
                merged.update(es.validated_data)
                batch.exam_meta = merged
                batch.save(update_fields=["exam_meta"])
                res["exam_meta"] = batch.exam_meta
        scope = res.get("course_ids") or []
        # ★ 数字与量词之间留一个空格：「已改为1 门课」是能读，但一眼看着像笔误。
        msg = "科目范围已改为" + ("全部科目" if not scope else f" {len(scope)} 门课")
        cleared = int(res.get("cleared_count") or 0)
        if cleared:
            msg += f"，已清空 {cleared} 道题的知识点"
        # ★ 回执里 `ai_rerun=false`：不重跑 AI 是**设计**，但必须说出来 ——
        #   老师改科目多半就是因为推荐错了，不说清就会以为系统偷偷重推了。
        msg += "（AI 建议未重算，需要请用「批量 AI → 知识点」）"
        return ok(res, message=msg)

    def delete(self, request: Request, pk: int) -> Response:
        """删除这条导入任务（F1）。

        ★★ **硬删**，不是软删（2026-11-04 更正）：删批次 + 级联
          `IngestItem` / `IngestPage`，行从表里消失（`ingest_batch` 没有
          `deleted_at`）。原注释写「软删」而实现是硬删，误删事故就被它放大了。
        ★ **已入库的 `question` 保留**（`IngestItem.question` 是 SET_NULL）。
        ★ 不物理删配图资源。
        ★ 返回**回执**（文件名 / 题数 / 页数 / 已入库题数 / `hard_deleted`）——
          不可逆操作要让调用方当场核对删掉的是不是这一条。
        """
        res = pipeline.delete_batch(
            org_id=_org_id(request), user=request.user, batch_id=pk)
        kept = int(res.get("kept_questions") or 0)
        return ok(res, message=(
            f"任务已删除（{res.get('deleted_items')} 题 / "
            f"{res.get('deleted_pages')} 页"
            + (f"，保留已入库的 {kept} 道题" if kept else "") + "）"))


class IngestItemDetailView(APIView):
    """`PATCH /api/v1/ingest/items/{id}/` 校对单题（改字段 / 确认 / 丢弃）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def patch(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = IngestItemPatchSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = pipeline.update_item(
            org_id=org_id, user=request.user, item_id=pk,
            patch=dict(s.validated_data),
        )
        return ok(res, message="已保存")


class IngestItemAIRewriteView(APIView):
    """`POST /api/v1/ingest/items/{id}/ai/rewrite/` 单题 AI 建议（A1/A3/A4）。

    请求：`{kind: "stem"|"explanation"|"answer", use_web?: bool}`
    返回：
      · `stem`/`explanation` → `{ok, code, before, after, source_ref, detail}`
      · `answer`            → `{ok, code, answer:{before,after,blocked,
                              low_confidence}, explanation:{…}, source_ref}`

    ★★ **只产出建议，不写库**。采纳走 `.../ai/apply/`。
      这是一条硬约束：AI 产物直接覆盖题干/解析会让「命题规范的 ground truth」
      变成「AI 写过的东西」，而且改错了在界面上看不出来。
    ★ 被保护性判据拦下时 `ok=false` 但仍返回 `after`：
      老师要能看见「AI 想把 45 钢改成 46 钢」，而不是只收到一句「已拦截」。
    ★ 失败分档（`code`）：空题干 / 数字变了 / 符号变了 / 太长 /
      编排层不可用 / 结构不合 schema / 联网未配置 —— 七档各说各的处置。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import ai_rewrite
        from apps.ingest.models import IngestItem
        from apps.ingest.serializers import IngestAIRewriteSerializer

        org_id = _org_id(request)
        s = IngestAIRewriteSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        item = (IngestItem.objects.for_org(org_id)
                .filter(pk=pk).select_related("batch").first())
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

        if v["kind"] == "stem":
            res = ai_rewrite.polish_stem(
                org_id=org_id, teacher_id=request.user.id, item=item,
                course_id=pipeline._course_id_of_item(item),
                sub_no=v.get("sub_no"),
            )
        elif v["kind"] == "answer":
            # ★ A1：一次调用拿到**答案 + 解析**两份建议。
            #   不为答案单独发一次请求 —— 那除了成本翻倍，
            #   还会让「答案说 A、解析说选 B」这类矛盾无法被发现。
            res = ai_rewrite.suggest_answer(
                org_id=org_id, teacher_id=request.user.id, item=item,
                sub_no=v.get("sub_no"))
        else:
            res = ai_rewrite.optimize_explanation(
                org_id=org_id, teacher_id=request.user.id, item=item,
                use_web=bool(v.get("use_web")),
                sub_no=v.get("sub_no"),
            )
        return ok(res)


class IngestItemAIOptimizeView(APIView):
    """`POST /api/v1/ingest/items/{id}/ai/optimize/` 「AI 优化」三段建议（5.3）。

    请求：`{use_web?: bool, sub_no?: int}`
    返回：`{ok, segments:[{field, status, before, after, code, detail,
                          source_ref, low_confidence, skip_reason}],
            precheck, stopped_unit, sub_no}`

    ★ 仍然**只产出建议，不写库** —— 采纳走 `.../ai/apply/`（唯一写入口）。
    ★ 它取代了原来的「AI 改写 / AI 生成答案 / AI 生成解析」三个按钮，
      但**不删** `.../ai/rewrite/`：批量与后台任务那条链路还在用它，
      前端只是不再有对应的三个按钮。
    ★ `segments` 恒定三段、固定顺序（题干/答案/解析），没跑的段带
      `skip_reason` 说人话 —— 不许少一段让老师猜。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import ai_rewrite
        from apps.ingest.models import IngestItem
        from apps.ingest.serializers import IngestAIOptimizeSerializer

        org_id = _org_id(request)
        s = IngestAIOptimizeSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        item = (IngestItem.objects.for_org(org_id)
                .filter(pk=pk).select_related("batch").first())
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

        res = ai_rewrite.optimize_item(
            org_id=org_id, teacher_id=request.user.id, item=item,
            sub_no=v.get("sub_no"), use_web=bool(v.get("use_web")),
        )
        return ok(res)


class IngestItemAIApplyView(APIView):
    """`POST /api/v1/ingest/items/{id}/ai/apply/` 采纳 AI 建议（A3/A4）。

    请求：`{kind, text, source_ref?, sub_no?, options?}`

    ★ `kind='options'` 时 `options=[{label, text}]` 是**真正的载荷**，
      `text` 只是拼好的展示文本（后端会按字母逐条合并，不整块覆盖）。
    ★ 唯一写入口：采纳时**再跑一次** `check_rewrite`
      （不信前端回传的文本 —— 它可能被手工编辑过）。
      **例外**：`kind='options'` 与 `source_ref.format_only` 的答案不跑它 ——
      格式规范化必然在动写法，跑它等于让这一段永远采纳不了；
      异常改由建议端逐条列进 `warnings`，由老师判断。
    ★ 采纳后状态标 `EDITED`，与 V-101 手动切题同口径：
      AI 改过的题不许被「重框」静默覆盖。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import ai_rewrite
        from apps.ingest.models import IngestItem
        from apps.ingest.serializers import IngestAIApplySerializer

        org_id = _org_id(request)
        s = IngestAIApplySerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        item = (IngestItem.objects.for_org(org_id).filter(pk=pk).first())
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

        res = ai_rewrite.apply_suggestion(
            item=item, kind=v["kind"], text=v["text"],
            user=request.user, source_ref=v.get("source_ref") or {},
            sub_no=v.get("sub_no"),
            # ★ 需求 2：`kind="options"` 的结构化正文（按字母逐条合并）
            options=v.get("options") or None,
        )
        if not res["ok"]:
            # ★ 400 而不是 200+false：这是「这次没改成」，前端要停在建议态，
            #   不能像保存成功那样把面板关掉。
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(f"不能采纳：{res['code']}。"
                        "改动了数字/单位/公式序列时会被拦下，请手动改。"),
                extra={"code": res["code"]},
            )
        return ok(pipeline.serialize_item(item), message="已采纳")


class IngestItemAIApplyAllView(APIView):
    """`POST /api/v1/ingest/items/{id}/ai/apply-all/` 一次采纳多段建议。

    请求：`{segments: [{kind, text, source_ref?, options?}], sub_no?}`

    ★★ 为什么要有它：四段建议是同一道题的同一批建议，老师一段段点四下
      是纯机械劳动。但**原子性必须由后端给**：前端循环调单段端点时，
      第 2 段被拦，第 1 段已经写进库了 —— 界面上只能说「改了 1 段」，
      而老师点的是「全部采纳」，他没法从这句话推出自己该去核对哪一段。
    ★ 不新增任何写库判据：仍是逐段调 `ai_rewrite.apply_suggestion()`
      （唯一写入口），事务只负责「要么全成、要么全不改」。
    ★ 失败时 `extra` 带 `kind`：前端要能指出**是哪一段**被拦，
      而不是只说「不能采纳」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from django.db import transaction

        from apps.ingest import ai_rewrite
        from apps.ingest.models import IngestItem
        from apps.ingest.serializers import IngestAIApplyAllSerializer

        org_id = _org_id(request)
        s = IngestAIApplyAllSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        item = (IngestItem.objects.for_org(org_id).filter(pk=pk).first())
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

        sub_no = v.get("sub_no")
        applied: list[str] = []
        with transaction.atomic():
            for seg in v["segments"]:
                res = ai_rewrite.apply_suggestion(
                    item=item, kind=seg["kind"], text=seg["text"],
                    user=request.user, source_ref=seg.get("source_ref") or {},
                    sub_no=sub_no, options=seg.get("options") or None,
                )
                if not res["ok"]:
                    # ★ 抛出即回滚（含前面已写的那几段）。文案写明「整批未改动」，
                    #   否则老师会以为前面几段已经生效、只需重试后面那段。
                    raise ZfError(
                        ErrorCode.COMMON_VALIDATION_ERROR,
                        detail=(f"第 {len(applied) + 1} 段（{seg['kind']}）"
                                f"不能采纳：{res['code']}。整批没有改动任何字段。"),
                        extra={"code": res["code"], "kind": seg["kind"]},
                    )
                applied.append(seg["kind"])

        return ok(pipeline.serialize_item(item),
                  message=f"已采纳 {len(applied)} 段")


class IngestBulkAIView(APIView):
    """`POST /api/v1/ingest/batches/{id}/items/ai/bulk/` 批量 AI（B 组）。

    请求：`{item_ids: [int], actions: [str], use_web?: bool}`
    返回：`{precheck, results[], summary, stopped}`

    ★★ `item_ids` **必填**（序列化层 `min_length=1`）：留空当「全部」是最
      危险的一种默认值 —— 勾了 5 道却改了 43 道，而且界面上看不出。
    ★ 余额不足 → **402 整批拒绝**，`extra.precheck` 带「需多少 / 有多少」，
      前端据此显示「预计需 3.60 元，当前 0.00 元」，而不是「成功了 0 道」。
    ★ 逐题逐动作返回 `{item_id, seq, action, ok, code, detail}`：
      批量最怕只给一个总数 —— 第 12 题为什么没成，老师必须看得到。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import bulk
        from apps.ingest.serializers import IngestBulkAISerializer

        org_id = _org_id(request)
        s = IngestBulkAISerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        res = bulk.run_bulk_ai(
            org_id=org_id, user=request.user, batch_id=pk,
            item_ids=list(v["item_ids"]),
            # ★ 重复动作去重（保留首次顺序）：同一个动作跑两遍会**扣两次积分**
            #   且第二次结果覆盖第一次，纯属烧钱。去重是幂等的，不算降级。
            actions=list(dict.fromkeys(v["actions"])),
            use_web=bool(v.get("use_web")),
        )
        return ok(res, message="批量任务已处理")


class IngestItemFigureView(APIView):
    """`GET /api/v1/ingest/items/{id}/figures/{index}/` 取校对页配图的字节流。

    ★ 为什么不让 `<img src>` 直连：本项目的鉴权是 **JWT 存在 localStorage**，
      浏览器发 `<img>` 请求不会带 `Authorization` 头。前端用 `fetch` 带
      token 取回 blob 再显示 —— 这个端点就是给那条路径用的。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, index: int):
        from django.http import HttpResponse

        from apps.media.services import MediaService

        org_id = _org_id(request)
        item = IngestItem.objects.for_org(org_id).filter(pk=pk).first()
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
        figs = (item.raw_segment or {}).get("figures") or []
        if index < 0 or index >= len(figs):
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")
        asset_id = figs[index].get("asset_id")
        if not asset_id:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图未保存")
        data = MediaService.read_bytes(org_id=org_id, asset_id=int(asset_id))
        asset = MediaService._must_get(org_id, int(asset_id))  # noqa: SLF001
        return HttpResponse(data, content_type=asset.mime or "image/png")

    def delete(self, request: Request, pk: int, index: int) -> Response:
        """删掉这一题的一张素材（B1 · 2.1）。

        ★ 只摘引用，**不物理删 `Asset`** —— 同一张图可能还挂在别的题上，
          物理删了就是一片死链，而当时不报错。归零后由既有清理策略处理。
        ★ `index` 删完会重排，返回值带**完整 figures**，前端照它重画，
          不许自己算下标（那是「删中间一张后预览显示错图」的根因）。
        """
        res = pipeline.remove_figure(
            org_id=_org_id(request), user=request.user,
            item_id=pk, index=index,
        )
        return ok(res, message="素材已删除")


class IngestItemFigureUndoSplitView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/undo-split/` 撤销自动拆分（C1）。

    ★ 还原靠**拆分记录**（`raw_segment.auto_splits`），不靠「原图还在」——
      原图按 C2 已经从 `figures` 里移除了，但资源一直留着，放得回来。
    ★ 请求体 `source_figure_ref` 留空时撤销**最近一次**拆分。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        res = pipeline.undo_auto_split(
            org_id=_org_id(request), user=request.user, item_id=pk,
            source_figure_ref=str(
                (request.data or {}).get("source_figure_ref") or ""),
        )
        return ok(res, message=(
            f"已撤销自动拆分（移除 {res['removed']} 张，原图已放回）"))


class IngestItemFigureMoveView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/{index}/move/` 人工调整配图归属。

    ★ 需求：切题后必须支持手动调整图片归属（拖拽或指定题目），
      错误匹配的图片可被人工纠正。前端两种入口都走这个端点。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, index: int):
        org_id = _org_id(request)
        s = IngestFigureMoveSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = pipeline.move_figure(
            org_id=org_id, user=request.user, item_id=pk, index=index,
            target_item_id=v.get("target_item_id"),
            target_seq=v.get("target_seq"),
            attach_point=v.get("attach_point") or "",
        )
        return ok(res, message="配图归属已调整")


class IngestItemFigureScaleView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/{index}/scale/` 调配图大小。

    请求体：`{scale: 0.8}`，语义是**相对原尺寸**（1.0 = 按自身 dpi 的尺寸）。

    ★ 返回**完整 figures**，让前端照它重画 —— 与删除/调整归属同一口径：
      前端自己算下标或自己拼列表，是「改完显示的还是旧值」的老根因。
    ★ 只写 `raw_segment.figures[i].display_scale`，不写库表新列：
      理由见 `pipeline.set_figure_scale` 的文档（同一事实不许有两个位置）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, index: int) -> Response:
        from apps.ingest.models import IngestBatch
        from apps.ingest.serializers import IngestFigureScaleSerializer

        s = IngestFigureScaleSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = pipeline.set_figure_scale(
            org_id=_org_id(request), user=request.user,
            item_id=pk, index=index, scale=s.validated_data["scale"],
        )
        pct = round(float(res["display_scale"]) * 100)
        return ok(res, message=f"配图大小已调为原尺寸的 {pct}%")


class IngestItemFigureConfirmView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/{index}/confirm/` 确认这张素材挂对了。

    ★ 与 `questionbank` 的 `FigureConfirmView` **不是同一件事**：
      那个打的是已入库的 `QuestionImage`（组卷门禁看它），
      这个只清核对界面的 `needs_review` 标签。业务口径见
      `pipeline.confirm_figure` 的文档（「只标在核对阶段」）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, index: int) -> Response:
        res = pipeline.confirm_figure(
            org_id=_org_id(request), user=request.user,
            item_id=pk, index=index,
        )
        msg = "这张素材已确认过" if res["confirmed"]["already"] else "素材已确认"
        return ok(res, message=msg)


class IngestItemFigureShareView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/{index}/share/` 一图多配。

    请求：`{targets: [item_id, ...]}`（同批次的题）。
    返回：`{item, shared: [{id, seq}], skipped: [{id, reason}], touched: [...]}`。

    ★★ 为什么跳过要**逐条报**而不是只回「部分成功」：
      目标是「已入库」时这次共用根本没发生（入库题的配图在题库侧）。
      只说「成功 3 道」会让老师以为剩下的也挂上了，而那几道题下次开学
      才发现缺图。`reason` 是稳定码，文案在前端映射。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, index: int) -> Response:
        raw_targets = (request.data or {}).get("targets")
        if not isinstance(raw_targets, list) or not raw_targets:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="请至少勾选一道题")
        try:
            targets = [int(t) for t in raw_targets]
        except (TypeError, ValueError):
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"targets 里有不是题号的值：{raw_targets!r}") from None
        if len(targets) > 60:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"一次最多共用给 60 道题（收到 {len(targets)} 道）")

        res = pipeline.share_figure(
            org_id=_org_id(request), user=request.user,
            item_id=pk, index=index, targets=targets,
        )
        n, sk = len(res["shared"]), len(res["skipped"])
        if n and not sk:
            msg = f"已共用给 {n} 道题"
        elif n and sk:
            msg = f"共用给 {n} 道题，{sk} 道跳过（见下方说明）"
        else:
            msg = "没有挂上：勾选的题都不能加这张图（原因见下）"
        return ok(res, message=msg)


class IngestBatchAIProgressView(APIView):
    """`GET /api/v1/ingest/batches/{id}/ai-progress/` AI 后台进度。

    ## 为什么进度要落库、要单独的端点

    ★ 切题同步、AI 异步（G4）。上传响应立刻返回，AI 在后面逐题补。
      老师会**关页面、切路由、刷新、第二天再来** —— 进度若只存在前端
      内存或某个模块字典里，这些动作全都会让它归零，界面显示「未跑过 AI」
      而实际上题已经补了一半。

    ★ 所以进度存在 `TaskRun`（`kind=INGEST_AI`、`biz_id=batch_id`），
      这个端点只做三件事：取最新一条、做过期检测、原样吐给前端。

    ## stale 的语义（★ 别把它当「还在跑」）

    `RUNNING` 且 5 分钟没动静 → 判 `FAILED` 并写「进程中断」。前端据此
    显示「AI 处理中断 · 重跑」，点它走**已有的**批量接口，不新写重跑逻辑。
    ★ 不做启动时自动续跑：那会在老师不知情下再扣一遍积分，且没有撤销路径。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.ingest import ai_job

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        return ok(ai_job.progress(org_id=org_id, batch_id=pk))


class IngestBatchParseProgressView(APIView):
    """`GET /api/v1/ingest/batches/{id}/parse-progress/` 上传/切题进度（F2）。

    ★★ 进度来自 `TaskRun`（`kind=INGEST_PARSE`），**不是前端定时器**。
      关页面、刷新、第二天回来都还在，因为它落在库里。
    ★ `percent` 为 `null` 表示这一阶段**没有确定总数** ——
      前端必须显示「阶段名 + 已处理数」，**不许**自己补一个百分比。
      这是「不许用假进度」的落点：给 null 就是明说「这里算不出来」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.ingest import parse_job

        org_id = _org_id(request)
        if not IngestBatch.objects.for_org(org_id).filter(pk=pk).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        return ok(parse_job.progress(org_id=org_id, batch_id=pk))


class IngestBatchAbandonView(APIView):
    """`POST /api/v1/ingest/batches/{id}/abandon/` 放弃剩余题目（F1）。

    ★ 破坏性动作，**前端必须二次确认**（这条接口不替老师确认）：
      未确认的题会被标丢弃，确认过的先入库，剩下的也标丢弃，批次收尾。
    ★ 已入库的题不受影响 —— 返回 `imported` 说明这次顺带入库了几道。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        res = pipeline.abandon_batch(
            org_id=_org_id(request), user=request.user, batch_id=pk)
        return ok(res, message=(
            f"已放弃剩余题目（丢弃 {res['discarded']} 道，"
            f"顺带入库 {res['imported']} 道）"))


class IngestBatchCanFinalizeView(APIView):
    """`GET /api/v1/ingest/batches/{id}/can-finalize/` 这套批次能不能标完成。

    ★ 单独一个查询端点而不塞进批次详情：详情是**列表/跳转**用的，
      会被频繁调用；门禁要扫该批次所有题与所有配图，塞进去等于
      每次打开批次都扫一遍。而「能不能完成」只在老师要收尾时看一次。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        return ok(pipeline.can_finalize_ingest_batch(
            org_id=org_id, batch_id=pk))


class IngestBatchFinalizeView(APIView):
    """`POST /api/v1/ingest/batches/{id}/finalize/` 把批次标成已完成。

    ★ 门禁不过一律 409 并带 `blocking` 清单，**不做静默完成**。
      配图未确认的题入库后会被 `usable_for_paper()` 排除，
      批次标完成后老师不会回来处理，那些题就永久不可组卷了。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        res = pipeline.finalize_ingest_batch(
            org_id=org_id, batch_id=pk, user=request.user)
        return ok(res, message="批次已完成")


class IngestBatchApplyView(APIView):
    """`POST /api/v1/ingest/batches/{id}/apply/` 把已确认的题写进题库。

    请求体：`{"explain_missing": true}`

    ★ 不需要 `task_id`：任务由每道题选的知识点反推。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        s = IngestApplySerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = pipeline.apply_batch(
            org_id=org_id, user=request.user, batch_id=pk,
            explain_missing=bool(v.get("explain_missing", True)),
            target_collection_id=v.get("target_collection_id"),
            auto_create_collection_name=str(v.get("auto_create_collection_name") or ""),
            default_tags=v.get("default_tags"),
            auto_approve=v.get("auto_approve"),
            partial=bool(v.get("partial", False)),
            exam_meta=v.get("exam_meta"),
        )
        if res.get("mode") == "EXAM_ONLY":
            eb = res.get("exam_backup") or {}
            msg = f"已仅备份到真题库（{eb.get('item_count', 0)} 题）"
        else:
            msg = (f"入库 {res['created']} 道"
                   f"（跳过 {res['skipped']} 道，失败 {res['failed']} 道）")
            if res.get("exam_backup"):
                msg += f"，已同步备份真题库（{res['exam_backup'].get('item_count', 0)} 题）"
            elif res.get("exam_backup_error"):
                msg += f"；真题同步失败：{res['exam_backup_error']}"
        return ok(res, message=msg)


class IngestBatchBackupExamView(APIView):
    """`POST /api/v1/ingest/batches/{id}/backup-exam/` 独立/补录备份真题到真题库。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None or not can_read_content(request.user, batch):
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        meta_input = None
        if request.data:
            s = IngestExamMetaSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            meta_input = dict(s.validated_data)
        from apps.exam.services import ExamPaperService

        res = ExamPaperService.backup_from_ingest_batch(
            org_id=org_id,
            batch_id=pk,
            user=request.user,
            exam_meta=meta_input,
            only_confirmed=True,
        )
        msg = (
            "该批次已备份过真题库"
            if res.get("already_backed_up")
            else f"已备份到真题库《{res['title']}》（{res['item_count']} 题）"
        )
        return ok(res, message=msg)


# ══════════════════════════════════════════════════════════════
#  框选切题（P0-2）：页清单 / 页详情 / 页图字节流
# ══════════════════════════════════════════════════════════════
#
# ★ 为什么页图也要走"字节流端点"而不是给个 URL 让 `<img>` 直连：
#   本项目 JWT 存在 localStorage，`<img src>` 不会带 `Authorization`。
#   和 `IngestItemFigureView` 同一个理由，处置也要一致（fetch → blob）。


class IngestBatchPagesView(APIView):
    """`GET /api/v1/ingest/batches/{id}/pages/` 页清单（不含行表）。

    返回 `{pages: [...], rebuildable: bool}`。

    ★ `rebuildable=false` + 空 pages 不是"出错"，是**老批次**：
      P0-1 之前导入的批次没有页表（当时行坐标根本不落库）。
      这种情况要明确告诉前端"重新导入才能框选"，
      而不是让画布空白 —— 空白会被理解成"页面加载失败"。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.ingest.models import IngestPage

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        rows = list(
            IngestPage.objects.filter(batch=batch).order_by("page_no")
        )
        return ok({
            "batch_id": batch.id,
            "pages": [{
                "page_no": p.page_no,
                "width": p.width,
                "height": p.height,
                "dpi": p.dpi,
                "line_count": len(p.lines or []),
                "has_image": bool(p.asset_id),
            } for p in rows],
            "rebuildable": bool(batch.file_keys),
        })


class IngestBatchPageView(APIView):
    """`GET /api/v1/ingest/batches/{id}/pages/{no}/` 一页的行表 + 已有题目。

    行表是**吸附**的依据：老师拖一个框，后端把框吸附到最近的行 bbox，
    否则手抖 2px 就把下一行字带进来。

    ★ 同时返回这一页上**已经录好的题**（`seq` + 来源框），
      前端据此把已有的框画出来 —— 不然老师不知道哪几题已经录过，
      会重复框第二遍（而 `seq` 是唯一的，第二遍会撞 409）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, no: int) -> Response:
        from apps.ingest.models import IngestPage

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        page = IngestPage.objects.filter(batch=batch, page_no=no).first()
        if page is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {no} 页不存在（老批次需重新导入）")

        items = []
        for it in IngestItem.objects.filter(batch=batch).order_by("seq"):
            ref = it.source_ref or {}
            if int(ref.get("page") or 0) != int(no):
                continue
            items.append({
                "id": it.id,
                "seq": it.seq,
                "status": it.status,
                "bbox": ref.get("bbox"),
                "stem_preview": (it.raw_segment or {}).get("stem_text", "")[:40],
            })

        return ok({
            "page_no": page.page_no,
            "width": page.width,
            "height": page.height,
            "dpi": page.dpi,
            "has_image": bool(page.asset_id),
            "lines": page.lines or [],
            "items": items,
        })


class IngestBatchPageImageView(APIView):
    """`GET /api/v1/ingest/batches/{id}/pages/{no}/image/` 页图字节流。

    ★ 首次访问时**按需渲染**（`pages.ensure_page_asset`）：导入时不预渲染，
      因为多数批次老师一眼看完、根本不会打开框选，预渲染等于白占存储。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, no: int):
        from django.http import HttpResponse

        from apps.ingest.pages import ensure_page_asset
        from apps.media.services import MediaService

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        try:
            asset, _w, _h = ensure_page_asset(batch, no)
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=str(exc),
                          extra={"code": "INGEST.PAGE_NOT_RENDERABLE"}) from exc
        data = MediaService.read_bytes(org_id=org_id, asset_id=asset.id)
        return HttpResponse(data, content_type=asset.mime or "image/png")


class IngestBatchRecognizeView(APIView):
    """`POST /api/v1/ingest/batches/{id}/recognize/` 识别一个框（P0-3）。

    请求体：`{page, rect:[x0,y0,x1,y1], field, qtype}`，rect 是**图 px**。

    ★ 返回**原样值 + 告警**，不写库：老师看到结果后自己决定采用/修改，
      改完再走既有的校对接口（`/ingest/items/{id}/` 的部分更新）或 `/apply/`。
      识别即写库会让「框错一次」直接变成「库里错一条」，而框错很常见。
      ★ 本视图**只有 POST**：不提供局部更新，识别结果是一次性的读。
        （`verify_api_contracts.py` 会把文档里出现的大写方法名当成承诺，
        所以这里只描述、不写方法名 —— 写一个不打算实现的方法名，
        比不写更糟：读者会当真。）

    ★ `field=ITEM` 一次给全（题干/选项/答案/解析/分值），
      逐项框选只给那一格。两条路走**同一个** `manual.recognize()`。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import manual
        from apps.ingest.models import IngestPage
        from apps.ingest.serializers import IngestRecognizeSerializer

        org_id = _org_id(request)
        s = IngestRecognizeSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        page = IngestPage.objects.filter(
            batch=batch, page_no=v["page"]).first()
        if page is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {v['page']} 页不存在（老批次需重新导入）")

        res = manual.recognize(
            lines=page.lines or [],
            rect=v["rect"],
            field=v["field"],
            page_width=float(page.width or 0),
        )
        res["page_no"] = page.page_no
        res["qtype"] = v.get("qtype") or ""
        return ok(res)


class IngestItemResegmentView(APIView):
    """`POST /api/v1/ingest/items/{id}/resegment/` 单题重新框选（第六轮第 7 项）。

    请求体：`{page, rect:[x0,y0,x1,y1], use_ai, course_name?}`，rect 是**图 px**。
    返回：与 `batches/{id}/recognize/` **同形**的字段块，外加 `{source, ai}`。

    ★ 只读，不写库：采纳走既有的单题修改接口（`IngestItemDetailView`），
      小问/选项/题型的那份校验只有一处实现 —— 在这里再写一遍必然漂移。
    ★ `use_ai=false` 也照常返回规则结果 —— 老师可以先不花积分看一眼切分，
      再决定要不要开 AI。默认就跑一次大模型等于「没同意就先花钱」。
    ★ AI 失败时 `ai.ok=false` 并**保留规则结果**，界面据此明说
      「AI 这次没成，下面是按行切的结果」，不许静默降级。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import resegment
        from apps.ingest.models import IngestItem, IngestPage
        from apps.ingest.serializers import IngestResegmentSerializer

        org_id = _org_id(request)
        s = IngestResegmentSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        # ★ 按 `batch__org_id` 收口，不是按 `item.org`：`IngestItem` 上没有
        #   org 字段，隔离判据只有批次那一层。写成 `item.org` 会直接报
        #   AttributeError，而更糟的写法是「查不到也不报错、返回空预览」。
        item = (IngestItem.objects
                .filter(pk=pk, batch__org_id=org_id)
                .select_related("batch").first())
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

        page = IngestPage.objects.filter(
            batch=item.batch, page_no=v["page"]).first()
        if page is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {v['page']} 页不存在（老批次需重新导入）")

        res = resegment.preview(
            org_id=org_id,
            teacher_id=getattr(request.user, "id", None),
            item=item,
            page=page,
            rect=v["rect"],
            use_ai=bool(v["use_ai"]),
            course_name=v.get("course_name") or "",
        )
        return ok(res)


class IngestBatchFigureCropView(APIView):
    """`POST /api/v1/ingest/batches/{id}/figures/` 按框裁配图（P0-4）。

    请求体：`{page, rect:[x0,y0,x1,y1]}`，rect 是**页图 px**（200dpi）。
    返回 `{asset_id, width, height, byte_size, dpi}`。

    ★ 裁出来直接是 `QUESTION_FIGURE` 资源，**不需要前端再上传一次**：
      前端上传等于把"裁得对不对"这件事交给浏览器，而裁图是几何运算，
      后端有源文件、有坐标，做这件事没有歧义。

    ★ 不要求 `CONFIRMED`：真题图是从原卷整体带过来的，不参与出题，
      逐图确认只会把"录一套卷"变成"确认 25 张图"。但前端要给缩略图，
      让老师确认"裁对了"。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest.models import IngestPage
        from apps.ingest.pages import crop_figure
        from apps.ingest.serializers import IngestRecognizeSerializer

        org_id = _org_id(request)
        s = IngestRecognizeSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        if not IngestPage.objects.filter(
                batch=batch, page_no=v["page"]).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {v['page']} 页不存在")

        try:
            asset, width, height = crop_figure(
                batch, v["page"], v["rect"])
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail=str(exc),
                          extra={"code": "INGEST.CROP_FAILED"}) from exc
        return ok({
            "asset_id": asset.id,
            "width": width,
            "height": height,
            "byte_size": asset.byte_size,
            "dpi": asset.dpi,
        })


class IngestBatchFigureCropBatchView(APIView):
    """`POST /api/v1/ingest/batches/{id}/figures/batch/` 一次框选裁 N 张（V-100）。

    请求：`{page, rects: [[x0,y0,x1,y1], …]}`（页图 px，最多 8 个）。
    返回：`{items: [{asset_id, rect, width, height, byte_size}]}`。

    ★ 这一步**只裁不绑**：老师要先把四张预览图看一眼「裁对了没有」，
      再决定哪张挂题干、哪张挂 A/B/C/D。裁完直接绑等于让他闭着眼睛提交。

    ★ 全程一个事务：第 3 个框失败时，前 2 张不该留在库里 —— 老师重来一次
      会得到两套图，然后分不清哪套是有效的那套。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from django.db import transaction

        from apps.ingest.models import IngestPage
        from apps.ingest.pages import crop_figure
        from apps.ingest.serializers import IngestFigureCropBatchSerializer

        org_id = _org_id(request)
        s = IngestFigureCropBatchSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        if not IngestPage.objects.filter(
                batch=batch, page_no=v["page"]).exists():
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail=f"第 {v['page']} 页不存在")

        out: list[dict] = []
        with transaction.atomic():
            for i, rect in enumerate(v["rects"], 1):
                try:
                    asset, width, height = crop_figure(batch, v["page"], rect)
                except ValueError as exc:
                    raise ZfError(
                        ErrorCode.COMMON_VALIDATION_ERROR,
                        detail=f"第 {i} 个框裁不出来：{exc}",
                    ) from exc
                out.append({
                    "asset_id": asset.id,
                    "rect": rect,
                    "width": width,
                    "height": height,
                    "byte_size": asset.byte_size,
                })
        return ok({"items": out})


class IngestBatchFigureSuggestView(APIView):
    """`POST /api/v1/ingest/batches/{id}/figures/suggest/` 拼图自动拆分建议（C4）。

    请求：`{page, rect?}`（rect 是页图 px，省略=整页）
    返回：`{is_montage, blocks: [{rect, label}], reason}`

    ★ 只给建议，**不裁不绑**：
      切得对不对只有看了才知道；直接裁等于让老师闭着眼睛提交 4 张图。
      前端把 blocks 填进画布，老师可以拖、可以删，确认后再走
      `figures/batch/`（裁）→ `items/{id}/figures/attach/`（绑）。

    ★ 几何全部在后端算（空白投影 + 字母坐标）。前端若自己裁一次，
      就会有两套坐标口径，而两套口径的偏差**不报错**，只表现为「图偏了一点」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest.pages import suggest_montage
        from apps.ingest.serializers import IngestFigureSuggestSerializer

        org_id = _org_id(request)
        s = IngestFigureSuggestSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        try:
            result = suggest_montage(batch, v["page"], v.get("rect"))
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail=str(exc),
                          extra={"code": "INGEST.SUGGEST_FAILED"}) from exc
        return ok(result)


class IngestItemFigureAttachView(APIView):
    """`POST /api/v1/ingest/items/{id}/figures/attach/` 把裁好的图绑到题目（V-100）。

    请求：`{figures: [{asset_id, attach_point}], family?: {...},
            replace_index?: int|null}`
    返回：`{item, attached, replaced, family}`

    ★ 与 `move/` 的分工：`move/` 搬已有的图，这个提交**新裁出来的**图。
      `move/` 要求 `index` 必填，所以「刚裁出来的图」根本进不了它。
    ★ `replace_index` 给了就是「调整这张」（替换，素材数不变）；
      不给是「添加」（追加，素材数 +1）。见 `attach_figures()`。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest.pipeline import attach_figures
        from apps.ingest.serializers import IngestFigureAttachSerializer

        org_id = _org_id(request)
        s = IngestFigureAttachSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = attach_figures(
            org_id=org_id,
            user=request.user,
            item_id=pk,
            figures=list(v["figures"]),
            family=v.get("family") or None,
            replace_index=v.get("replace_index"),
            replace_by_attach_point=bool(v.get("replace_by_attach_point", False)),
        )
        return ok(res, message=(
            "素材已替换" if res.get("replaced") else "配图已挂上"))



class IngestBatchItemCreateView(APIView):
    """`POST /api/v1/ingest/batches/{id}/items/` 手动框选切一道题（V-101）。

    请求体：`{page, rect:[x0,y0,x1,y1], qtype}`，rect 是**页图 px**，
    `qtype` 可选（老师明确选题型；留空则由后端推断并在告警里标出来）。
    返回 201：`{item, recognize:{bbox, line_count, warnings}}`

    ★★ 为什么需要这个接口：`manual.recognize()` 是只读的，而 `IngestItem`
      只在自动切题（`start_batch`）里批量创建。于是「自动切题没切出来的题」
      老师能在画布上框出来、能看见识别结果，**却没有办法把它变成一条题**。
      这就是「导入试卷没有手动切题入口」的实质。

    ★★★ 落点必须是**题库那条线**（`IngestItem` → 校对 → `question`）：
      批次 `purpose` 不是 `BANK` 一律拒绝。真题批次走 `apps.exam`，
      两条线串了的后果是真题污染组卷池（`usable_for_paper()` 会把它当真题抽走），
      而且 `ExamItem → Question` 的桥接是明令不做的事。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest.pipeline import create_item_from_rect
        from apps.ingest.serializers import IngestManualItemSerializer

        org_id = _org_id(request)
        s = IngestManualItemSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data
        res = create_item_from_rect(
            org_id=org_id,
            user=request.user,
            batch_id=pk,
            page_no=v["page"],
            rect=v["rect"],
            qtype=v.get("qtype") or "",
        )
        return Response(
            {"code": "OK", "message": "已切出一道题，请核对", "data": res},
            status=status.HTTP_201_CREATED,
        )


class IngestBatchSymbolsView(APIView):
    """`GET/POST /api/v1/ingest/batches/{id}/symbols/` 行内符号字典（P5）。

    GET  返回本批按指纹分组的符号：`{items: [{key, count, text, annotated,
         stale, occurrences: [{page, bbox, text, unit}]}], applied, unplaced,
         has_pending}`
    POST `{key, text}` → 写字典 + 回填页表 + **按定位直接改写本批题干**

    ★★ 为什么需要这个接口（不是「做给验收看的」）：
      2688 的卷面上有 15 个 φ，它们是**位图**，OCR 认不出（15 张里 13 张空、
      2 张猜成 '1' 和 'm'），也不在 PDF 文本层里 —— 于是题干读起来是
      「32H8」而不是「φ32H8」，而**没有任何一处报错**。
      老师要能看见「这里有 15 个符号没认出来」，并且标一次就够。

    ★ E 组（2026-11-03）：POST 现在会按切题时落在
      `IngestItem.source_ref.symbol_slots` 的插入点**直接改写**对应字段，
      不再要求重新导入。改写带 stale 闸门：锚文本对不上就一个字不改并
      在响应里报 `stale_slots`。存量老批次没有定位信息 → 保留
      `needs_reimport=true`，不猜位置（见 `symbols.apply_text`）。
    ★ `has_pending` 由后端算（还有未标注的符号组），前端只用它决定按钮
      是否渲染 —— 不许在前端拿题干文本现猜，那会每次渲染结果不一致。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.ingest import symbols as symbol_svc

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        groups = symbol_svc.group_for_batch(batch)
        return ok({
            "items": groups,
            # ★ 两个计数分开：`applied` 是「字已经补进题干」的，
            #   `unplaced` 是「认出来了但位置读不出」的。合成一个数就会
            #   出现「说补了 15 处，实际只补了 3 处」。
            "applied": sum(1 for g in groups if g["annotated"]),
            "unplaced": sum(
                1 for g in groups for o in g["occurrences"] if not o.get("text")),
            # ★ E 组：只有本批确实存在「需要标记」的符号时才给按钮。
            "has_pending": any(not g["annotated"] for g in groups),
        })

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import symbols as symbol_svc
        from apps.ingest.serializers import IngestSymbolAnnotateSerializer

        org_id = _org_id(request)
        s = IngestSymbolAnnotateSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        v = s.validated_data

        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        result = symbol_svc.apply_text(
            batch=batch, key=v["key"], text=v["text"], user=request.user)
        return ok(result)


# ══════════════════════════════════════════════════════════════
#  切题训练（P6）
# ══════════════════════════════════════════════════════════════


class IngestTrainingReasonsView(APIView):
    """`GET /api/v1/ingest/training/reasons/` 原因枚举（唯一定义源）。

    ★★ 前端**必须**从这个接口取枚举，不许自己写一份：
      两边各写一份的表现是「前端提交 OVER_SPLIT、后端只有 MULTI_CUT」，
      聚合数字少一截而页面看不出异常。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.ingest import training

        return ok({"items": training.reasons()})


class IngestTrainingPendingView(APIView):
    """`GET /api/v1/ingest/training/pending/` 待复核的自动记录（G 组 · 方案 A）。

    ★★ 为什么训练入口要挂在这里（用户裁决「方案 A」）：
      训练页原来是「老师专门去一个页面逐条判定」—— 那件事老师不会做，
      于是训练页常年没数据。现在系统在老师改配图时**自动记**，
      训练页变成**复核器**：只需要回答「这算不算判错」，一题一秒。
      首页任务列表旁显示「切题训练 · N 条待复核」，N 就是这里的条数。

    ★ `count` 只数 AUTO 且未复核的：MANUAL 不需要复核，
      已复核的不需要再出现。混着数 = 数字只涨不落 = 假入口。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.ingest import training

        org_id = _org_id(request)
        limit = int(request.query_params.get("limit") or 20)
        limit = max(1, min(limit, 100))
        return ok({
            "items": training.pending_samples(org_id, limit=limit),
            "count": training.pending_review_count(org_id),
        })


class IngestTrainingReviewView(APIView):
    """`POST /api/v1/ingest/training/review/` 复核自动记录（G 组）。

    `{ids: [...], verdict: "CONFIRMED"|"REJECTED"}`

    ★ 只改状态不删记录：删了就不知道「这条看过」，
      下次还会出现在待复核里（数字只涨不落）。
    ★ `REJECTED` 也不删：它是「系统判对了、老师只是调整」的样本，
      将来可以用来校准自动记录的触发条件。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        from apps.ingest import training

        org_id = _org_id(request)
        body = request.data or {}
        ids = body.get("ids")
        ids = [int(i) for i in ids if str(i).lstrip("-").isdigit()] \
            if isinstance(ids, list) else []
        if not ids:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="ids 必须是非空数组")
        res = training.review_auto(
            org_id=org_id, feedback_ids=ids,
            verdict=str(body.get("verdict") or ""), user=request.user)
        if res.get("bad_verdict"):
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="verdict 只能是 CONFIRMED 或 REJECTED")
        return ok(res, message=(
            f"{'已确认' if res['verdict'] == 'CONFIRMED' else '已否决'}"
            f" {res['written']} 条"))


class IngestTrainingSamplesView(APIView):
    """`GET /api/v1/ingest/training/samples/?reason=` 左栏样本列表。

    `reason` 非空时只返回「含该类原因修正」的批次 ——
    对应右侧 Top 原因「点了能筛出对应样本」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.ingest import training

        org_id = _org_id(request)
        reason = str(request.query_params.get("reason") or "").strip().upper()
        limit = int(request.query_params.get("limit") or 50)
        limit = max(1, min(limit, 200))
        items = training.samples(org_id, reason=reason, limit=limit)
        return ok({"items": items, "reason": reason})


class IngestTrainingBatchItemsView(APIView):
    """`GET /api/v1/ingest/training/batches/{id}/items/` 中栏切题结果。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.ingest import training

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        return ok({
            "batch_id": batch.id,
            "label": (batch.parse_log or {}).get("filename") or f"批次 #{batch.id}",
            "items": training.batch_items(batch),
        })


class IngestTrainingJudgeView(APIView):
    """`POST /api/v1/ingest/training/batches/{id}/judge/` 提交判定。

    ★ 只写 `AIFeedback`，**不改** `IngestItem`：训练页判定的是
      「切题器切对没有」，不是「这道题的题干该怎么改」。
      改题的动线在校对页，两处都改会让同一道题有两个真相。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ingest import training
        from apps.ingest.serializers import TrainJudgeSerializer

        org_id = _org_id(request)
        batch = IngestBatch.objects.for_org(org_id).filter(pk=pk).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
        s = TrainJudgeSerializer(data=request.data or {})
        s.is_valid(raise_exception=True)
        res = training.judge(
            batch=batch, rows=s.validated_data["rows"], user=request.user)
        # ★ 有题被跳过时把原因带回去：静默跳过会让老师看到
        #   「已提交」而进度没动。
        return ok(res, message=(
            f"已记录 {res['written']} 题" if not res["skipped"]
            else f"已记录 {res['written']} 题，{len(res['skipped'])} 题未采纳"))


class IngestTrainingProfileView(APIView):
    """`GET /api/v1/ingest/training/profile/` 右栏机构画像。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.ingest import training

        return ok(training.profile(_org_id(request)))


class IngestTrainingDraftsView(APIView):
    """`GET/POST /api/v1/ingest/training/drafts/` 草稿列表 / 生成草稿。

    ★★ 只有这两个方法：读列表、新建一版。**不提供修改与删除** ——
      「ACTIVE 模板一个字段都不许改」这条如果留下一个改的接口，
      迟早有人用它。要改就新建下一版。
    ★ 措辞注意：这里不能写出那两个动词的字面量。`verify_api_contracts.py`
      是按文档字符串里出现的方法名判「承诺了但没实现」的，
      写了它就会把「我们**不**提供」读成「我们承诺提供」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.ingest import training
        from apps.ingest.ai_assist import SEGMENT_PROMPT_KEY

        return ok(training.drafts(
            _org_id(request), key=SEGMENT_PROMPT_KEY))

    def post(self, request: Request) -> Response:
        from apps.common.permissions import require_school_admin
        from apps.ingest import training

        # ★★ 与既有 `ai.TemplateDetailView.patch` **同一门槛**（L2）：
        #   切题模板是全机构导入共用的，一个老师改掉会静默影响全校下一次导入。
        #   判定（judge）仍开放给教师 —— 那是他的专业判断，不改任何共用配置。
        require_school_admin(request)
        res = training.generate_draft(
            org_id=_org_id(request), user=request.user)
        if not res.get("created"):
            # ★ 400 而不是 200：`created=false` 若配 200，
            #   前端拿到的是一个「成功但没有产物」的响应，
            #   很容易被渲染成「已生成」。
            raise ValidationFailed(detail={
                "message": "修正样本还不够，暂时生成不了草稿",
                **res,
            })
        return ok(res, message=f"已生成 v{res['version']} 草稿（未发布）")


class IngestTrainingReplayView(APIView):
    """`POST /api/v1/ingest/training/drafts/{id}/replay/` 回放三列指标。

    ★ 没有真模型时返回 `status="unavailable"` 且**发布会被拦** ——
      「没有数据」与「有提升」必须长得不一样。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ai.models import AIPromptTemplate, PromptTemplateStatus
        from apps.ingest import training

        org_id = _org_id(request)
        draft = AIPromptTemplate.objects.filter(
            pk=pk, org_id=org_id).first()
        if draft is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="草稿不存在")
        if draft.status == PromptTemplateStatus.ACTIVE:
            # ★ 已经发布的模板不重跑回放：回放会把结果写进 metrics，
            #   而 ACTIVE 的 metrics 是「发布时的证据」，事后改写它
            #   等于篡改发布依据。
            raise ValidationFailed(
                detail="已发布的模板不再回放；要再调请生成新版本草稿")
        force = bool(request.data.get("force"))
        res = training.replay(draft, force=force)
        return ok(res)


class IngestTrainingPublishView(APIView):
    """`POST /api/v1/ingest/training/drafts/{id}/publish/` 发布草稿。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        from apps.ai.models import AIPromptTemplate, PromptTemplateStatus
        from apps.common.permissions import require_school_admin
        from apps.ingest import training

        require_school_admin(request)
        org_id = _org_id(request)
        draft = AIPromptTemplate.objects.filter(pk=pk, org_id=org_id).first()
        if draft is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="草稿不存在")
        if draft.status != PromptTemplateStatus.DRAFT:
            raise ValidationFailed(
                detail=f"只有 DRAFT 能发布（当前 {draft.status}）")
        res = training.publish(draft=draft, user=request.user)
        if not res.get("published"):
            raise ValidationFailed(detail={
                "message": "回放指标未达到发布门槛",
                **res,
            })
        return ok(res, message=f"已发布 v{res['version']}")
