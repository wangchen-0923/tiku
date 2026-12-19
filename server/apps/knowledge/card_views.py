"""知识库 · 卡级端点（方案 51）：出处 / 重构候选 / 审核队列 / 题绑卡。

★ 与 library_views（资料域）分文件：这一组只读写**知识卡**，
  不碰资料、不碰块；S6 删块时这个文件无需改动。
"""

from __future__ import annotations

from typing import Any

from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.common.scoping import assert_content_writable, can_read_question
from apps.knowledge.card_scope import question_card_scope
from apps.knowledge.library_views import _assert_writable, _org_id
from apps.knowledge.models import (
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeEntryRewrite,
    KnowledgeEntryVersion,
    KnowledgeRewriteStatus,
    QuestionEntryRef,
)
from apps.knowledge.reforge_service import reforge_entry
from apps.knowledge.rewrite_service import RewriteError, RewriteService
from apps.knowledge.spans import SpanError, set_spans, spans_of


def _entry(org_id: int, pk: int) -> KnowledgeEntry:
    entry = KnowledgeEntry.objects.filter(
        pk=pk, org_id=org_id, deleted_at__isnull=True).first()
    if entry is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识卡不存在")
    return entry


def _rewrite_error(exc: RewriteError) -> ZfError:
    code = {
        "NOT_FOUND": ErrorCode.COMMON_NOT_FOUND,
        "STALE": ErrorCode.COMMON_IDEMPOTENT_CONFLICT,
        "ALREADY_DECIDED": ErrorCode.COMMON_IDEMPOTENT_CONFLICT,
        "INVALID": ErrorCode.COMMON_VALIDATION_ERROR,
        "MODEL_FAILED": ErrorCode.COMMON_VALIDATION_ERROR,
    }.get(exc.code, ErrorCode.COMMON_VALIDATION_ERROR)
    return ZfError(code, detail=exc.message)


def _span_payload(s) -> dict[str, Any]:
    return {
        "id": s.pk,
        "document_id": s.document_id,
        "document_title": s.document.title if s.document_id else "",
        "start": s.start, "end": s.end,
        "heading_path": s.heading_path,
        "quote": s.quote,
        "primary": s.primary,
        "verify_state": s.verify_state,
        "method": s.method,
        "verified_at": s.verified_at.isoformat() if s.verified_at else None,
    }


class EntrySpansView(APIView):
    """`GET/POST /entries/{id}/spans/` 卡出处（读 / 全量替换）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)
        rows = entry.source_spans.select_related("document").order_by("-primary", "start")
        return ok([_span_payload(s) for s in rows])

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)
        _assert_writable(request, entry)
        spans = request.data.get("spans")
        if not isinstance(spans, list) or not spans:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="spans 必须是非空数组")
        try:
            rows = set_spans(entry, spans, user_id=request.user.pk)
        except SpanError as exc:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail=str(exc)) from exc
        return ok([_span_payload(s) for s in rows], message="出处已保存")


class EntryRewritesView(APIView):
    """`GET` 候选历史 / `POST` 触发一次重构（同步，幂等：有 PENDING 直接回它）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)
        rows = entry.rewrites.select_related("decided_by").order_by("-id")[:50]
        return ok([{
            "id": r.pk, "status": r.status,
            "base_version_no": r.base_version_no,
            "title_before": r.title_before, "title_after": r.title_after,
            "content_before": r.content_before, "content_after": r.content_after,
            "entry_type_after": r.entry_type_after,
            "spans": r.spans, "warnings": r.warnings,
            "reason": r.reason,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "decided_at": r.decided_at.isoformat() if r.decided_at else None,
        } for r in rows])

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)
        _assert_writable(request, entry)
        existing = entry.rewrites.filter(
            status=KnowledgeRewriteStatus.PENDING,
            base_version_no=entry.current_version_no,
        ).first()
        if existing is not None and not bool(request.data.get("force")):
            return ok({"rewrite_id": existing.pk, "reused": True},
                      message="已有一条待审候选，未重复调用模型")
        try:
            data = reforge_entry(entry, org_id=org_id, operator_id=request.user.pk)
        except RewriteError as exc:
            raise _rewrite_error(exc) from exc
        return ok(data, message="已生成重构候选")


class RewriteAcceptView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, rid: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)
        _assert_writable(request, entry)
        try:
            data = RewriteService.accept(rid, org_id=org_id, user_id=request.user.pk)
        except RewriteError as exc:
            raise _rewrite_error(exc) from exc
        return ok(data, message="已采纳")


class RewriteRejectView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int, rid: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)
        _assert_writable(request, entry)
        try:
            data = RewriteService.reject(
                rid, org_id=org_id, user_id=request.user.pk,
                reason=str(request.data.get("reason") or ""),
            )
        except RewriteError as exc:
            raise _rewrite_error(exc) from exc
        return ok(data, message="已驳回")


class EntryPublishView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)
        _assert_writable(request, entry)
        try:
            data = RewriteService.publish_draft(
                pk, org_id=org_id, user_id=request.user.pk)
        except RewriteError as exc:
            raise _rewrite_error(exc) from exc
        return ok(data, message="已发布")


class ReviewQueueView(APIView):
    """`GET /knowledge/reviews/` 统一审核队列：新卡草稿 + 重构候选。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        kind = (request.query_params.get("kind") or "all").lower()

        items: list[dict[str, Any]] = []
        if kind in ("all", "rewrite"):
            for r in (
                KnowledgeEntryRewrite.objects.filter(
                    org_id=org_id, status=KnowledgeRewriteStatus.PENDING)
                .select_related("entry").order_by("-id")[:100]
            ):
                items.append({
                    "kind": "REWRITE", "id": r.pk, "entry_id": r.entry_id,
                    "title": r.title_after or r.entry.title,
                    "base_version_no": r.base_version_no,
                    "target_version_no": r.base_version_no + 1,
                    "warnings": r.warnings,
                    "stale": r.entry.current_version_no != r.base_version_no,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                })
        if kind in ("all", "new"):
            drafts = (
                KnowledgeEntry.objects.filter(
                    org_id=org_id, status="DRAFT", deleted_at__isnull=True)
                .prefetch_related("entry_links", "source_spans")
                .order_by("-id")[:100]
            )
            for e in drafts:
                items.append({
                    "kind": "NEW", "id": e.pk, "entry_id": e.pk,
                    "title": e.title, "base_version_no": 0,
                    "target_version_no": 1,
                    "warnings": [],
                    "nodes": [x.node_id for x in e.entry_links.all()],
                    "spans": len(list(e.source_spans.all())),
                    "created_at": e.created_at.isoformat() if e.created_at else None,
                })
        # ★ P2：派生 STALE_CARD（不新增冗余状态列）。只列当前仍生效的引用；
        #   是否过期由「引用的版本号」与「卡当前版本号」实时比较，卡升版后
        #   旧题立即出现在独立 kind=stale 清单，重绑当前版即消失。不并入 all
        #   是过渡期兼容：旧审核页只认识 NEW/REWRITE 两种 kind。
        from django.db.models import F
        from apps.knowledge.models import QuestionEntryRef
        stale_items = []
        if kind in ("stale", "all"):
            stale_refs = (
                QuestionEntryRef.objects.filter(
                    entry__org_id=org_id, is_current=True,
                ).exclude(entry_version__version_no=F("entry__current_version_no"))
                .select_related("question", "entry", "entry_version")
                .order_by("-id")[:100]
            )
            for r in stale_refs:
                stale_items.append({
                    "kind": "STALE_CARD", "id": r.pk, "question_id": r.question_id,
                    "entry_id": r.entry_id,
                    "title": r.entry_version.title if r.entry_version_id else r.entry.title,
                    "base_version_no": r.entry_version.version_no if r.entry_version_id else 0,
                    "target_version_no": r.entry.current_version_no,
                    "warnings": [],
                    "ref_version_no": r.entry_version.version_no if r.entry_version_id else None,
                    "current_version_no": r.entry.current_version_no,
                    "stale": True, "stale_code": "STALE_CARD",
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                })
        if kind == "stale":
            items = stale_items
        counts = {
            "all": len(items),
            "rewrite": sum(1 for x in items if x["kind"] == "REWRITE"),
            "new": sum(1 for x in items if x["kind"] == "NEW"),
            "stale": len(stale_items),
        }
        # ★ 不分页：队列上限 200 条（两类各 100），分页只会让「全选采纳」变复杂。
        return ok({"items": items, "counts": counts, "total": len(items)})


class ReviewBatchAcceptView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        rw_ids = [int(x) for x in (request.data.get("rewrite_ids") or [])][:50]
        entry_ids = [int(x) for x in (request.data.get("entry_ids") or [])][:50]
        accepted: list[dict] = []
        failed: list[dict] = []
        if rw_ids:
            res = RewriteService.batch_accept(
                rw_ids, org_id=org_id, user_id=request.user.pk)
            accepted.extend(res["accepted"])
            failed.extend(res["failed"])
        for eid in entry_ids:
            try:
                accepted.append(RewriteService.publish_draft(
                    eid, org_id=org_id, user_id=request.user.pk))
            except RewriteError as exc:
                failed.append({"id": eid, "code": exc.code, "message": exc.message})
        return ok({"accepted": accepted, "failed": failed},
                  message=f"采纳 {len(accepted)} 条，失败 {len(failed)} 条")


class QuestionEntryRefsView(APIView):
    """`POST /questions/{id}/entry-refs/` 手工绑卡；`DELETE .../{ref}/` 解绑。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def _question(self, request: Request, qid: int, *, for_write: bool = False):
        from apps.questionbank.models import Question

        org_id = _org_id(request)
        q = Question.objects.for_org(org_id).filter(pk=qid).first()
        if q is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
        if for_write:
            # ★ P2：绑/解依据卡会改变这道题的依据——必须与改题同写权限，
            #   不能只凭“可读公共题”就动别人/公共库的题。
            assert_content_writable(request.user, q, what="该题目", question_id=qid)
        elif not can_read_question(request.user, q):
            raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="无权操作这道题")
        return q

    def get(self, request: Request, qid: int) -> Response:
        q = self._question(request, qid)
        refs = (
            QuestionEntryRef.objects.filter(question_id=q.pk, is_current=True)
            .select_related("entry", "entry_version")
        )
        out = []
        for r in refs:
            ref_version_no = r.entry_version.version_no if r.entry_version_id else None
            current_version_no = r.entry.current_version_no
            stale = ref_version_no != current_version_no
            out.append({
                "id": r.pk, "entry_id": r.entry_id,
                # 保留旧字段语义；新 UI 应显示 version_title/version_no 的锁定版本。
                "title": r.entry.title,
                "version_title": r.entry_version.title if r.entry_version_id else r.entry.title,
                "version_no": ref_version_no,
                "current_version_no": current_version_no,
                "is_stale": stale,
                "stale_code": "STALE_CARD" if stale else None,
                "source": r.source,
            })
        return ok(out)

    def post(self, request: Request, qid: int) -> Response:
        from apps.knowledge.entry_versions import EntryVersionService

        q = self._question(request, qid, for_write=True)
        entry_id = int(request.data.get("entry_id") or 0)
        entry = _entry(_org_id(request), entry_id)
        if entry.status != "ACTIVE":
            raise ZfError(
                ErrorCode.COMMON_IDEMPOTENT_CONFLICT,
                detail="只有已发布的 ACTIVE 知识卡才能绑定为题目依据",
            )
        # ★ P2：必须精确取卡声明的当前版本。找不到就是 current_version_no 与
        #   不可变版本行不同步——不能静默拿别的版本冒充，否则题会把不同内容
        #   记成“锁定当前版本”。返回冲突让人修数据，宁拒绝不写错依据。
        version = KnowledgeEntryVersion.objects.filter(
            entry=entry, version_no=entry.current_version_no).first()
        if version is None:
            raise ZfError(
                ErrorCode.COMMON_IDEMPOTENT_CONFLICT,
                detail=(
                    f"知识卡版本记录不一致：当前标识 v{entry.current_version_no} "
                    "没有对应版本快照，请先修复版本后再绑定"
                ),
            )
        try:
            data = EntryVersionService.add_reference(
                org_id=entry.org_id, question_id=q.pk,
                entry_version_id=version.pk, source="TEACHER",
            )
        except ZfError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=str(exc)[:200]) from exc
        return ok(data, message="已绑定知识卡")

    def delete(self, request: Request, qid: int, ref_id: int) -> Response:
        q = self._question(request, qid, for_write=True)
        updated = QuestionEntryRef.objects.filter(
            pk=ref_id, question_id=q.pk, is_current=True,
        ).update(is_current=False)
        if not updated:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="引用不存在或已解绑")
        return ok({"id": ref_id, "is_current": False}, message="已解绑")


class QuestionCardScopeView(APIView):
    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, qid: int) -> Response:
        from apps.questionbank.models import Question

        org_id = _org_id(request)
        q = Question.objects.for_org(org_id).filter(pk=qid).first()
        if q is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
        if not can_read_question(request.user, q):
            raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="无权查看这道题")
        scope = question_card_scope(q, org_id=org_id)
        titles = dict(
            KnowledgeEntry.objects.filter(pk__in=scope["all"])
            .values_list("id", "title")
        )
        return ok({
            **scope,
            "cards": [{"id": i, "title": titles.get(i, "")} for i in scope["all"]],
        })


class KnowledgeEntrySearchView(APIView):
    """`GET /knowledge/entries/search/?q=` 跨任务/跨知识点搜可绑的 ACTIVE 卡。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        from apps.knowledge.selectors import KnowledgeEntrySelector

        org_id = _org_id(request)
        q = (request.query_params.get("q") or "").strip()
        try:
            limit = max(1, min(50, int(request.query_params.get("limit") or 20)))
        except (TypeError, ValueError):
            limit = 20
        if not q:
            return ok({"q": "", "total": 0, "items": []})
        qs = KnowledgeEntrySelector.search_active_cards(org_id, request.user, q)
        total = qs.count()
        rows = qs.select_related("course").order_by("-updated_at", "id")[:limit]
        return ok({
            "q": q, "total": total,
            "items": [{
                "id": e.pk, "title": e.title or f"卡 {e.pk}",
                "entry_type": e.entry_type,
                "current_version_no": e.current_version_no,
                "course_id": e.course_id,
                "course_name": e.course.name if e.course_id else "",
            } for e in rows],
        })


class EntryMasteryView(APIView):
    """卡的使用情况：任务级掌握度 + 引用本卡的题正确率（方案 51 §7.2）。

    ★★ 口径（2026-12-02 定，不改）：
      - 掌握度**按任务聚合**，不按知识点、更不按卡：`mastery_task = Σ(den·mastery)/Σden`。
        den 与 eff 都可加，所以这个加权是精确的；用 `effective_samples`
        代替 den 会偏 0.04（实测）。
      - **不产出「卡级掌握度」**：系统没有这个口径，造一个出来
        会让「这张卡学生掌握得怎样」变成一个无法与画布对账的数字。
      - 卡相关题的正确率是**题**的口径（`QuestionStat.p_avg` 按作答人次加权），
        与掌握度并列展示，不合成一个分数。

    ★ 只读：本端点不写 `KnowledgeMastery`，也不触发重算。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        entry = _entry(org_id, pk)

        from apps.analytics.models import KnowledgeMastery
        from apps.knowledge.models import KnowledgeNode

        node_rows = list(
            KnowledgeEntryNode.objects.filter(entry=entry)
            .values("node_id", "node__name", "node__task_id", "node__task__name")
        )
        node_ids = [r["node_id"] for r in node_rows]
        task_ids = sorted({r["node__task_id"] for r in node_rows if r["node__task_id"]})

        tasks: list[dict[str, Any]] = []
        if task_ids:
            # 一个任务下的**全部**知识点都参与聚合（不是只算卡挂的那几个）：
            # 掌握度是任务口径，只取挂点会让同一个任务在不同卡上算出不同值。
            task_node_ids: dict[int, list[int]] = {}
            for r in KnowledgeNode.objects.filter(
                task_id__in=task_ids, org_id=org_id, deleted_at__isnull=True,
            ).values("id", "task_id"):
                task_node_ids.setdefault(r["task_id"], []).append(r["id"])

            rows = list(
                KnowledgeMastery.objects.for_org(org_id)
                .filter(knowledge_node_id__in=[n for v in task_node_ids.values() for n in v])
                .values("knowledge_node_id", "mastery", "effective_samples",
                        "evidence_weight", "student_id")
            )
            for tid in task_ids:
                nids = set(task_node_ids.get(tid, []))
                num = den = 0.0
                students: set[int] = set()
                for r in rows:
                    if r["knowledge_node_id"] not in nids:
                        continue
                    d = float(r["evidence_weight"] or 0)
                    if d <= 0:
                        # ★ 缺 den 的旧行退回 eff 并计数——界面要提示"重算"，
                        #   不能拿两种口径的数混在一起还显示一个精确百分比。
                        d = float(r["effective_samples"] or 0)
                    m = float(r["mastery"] or 0)
                    num += d * m
                    den += d
                    if d > 0:
                        students.add(r["student_id"])
                tasks.append({
                    "task_id": tid,
                    "task_name": next(
                        (r["node__task__name"] for r in node_rows
                         if r["node__task_id"] == tid and r["node__task__name"]),
                        "",
                    ),
                    "mastery_task": round(num / den, 4) if den else None,
                    "evidence_weight": round(den, 2),
                    "students": len(students),
                    "node_count": len(nids),
                })

        # ── 引用本卡的题：按 QuestionStat.p_avg（通过率）加权 ──
        from apps.analytics.models import QuestionStat
        from apps.knowledge.models import QuestionEntryRef

        q_ids = list(
            QuestionEntryRef.objects.filter(entry=entry, is_current=True)
            .values_list("question_id", flat=True).distinct()
        )
        #: 绑知识点 = 覆盖该点下全部卡，所以「卡被题引用」只反映**显式绑卡**。
        #  这句话必须回给前端：老师看见 0 道题时会以为卡没用，实际是绑了知识点。
        explicit_q = len(q_ids)
        answered = 0
        correct = 0.0
        for r in QuestionStat.objects.filter(
            org_id=org_id, question_id__in=q_ids,
        ).values("total_n", "p_avg"):
            n = int(r["total_n"] or 0)
            if n <= 0 or r["p_avg"] is None:
                continue
            answered += n
            correct += n * float(r["p_avg"])

        return ok({
            "entry_id": entry.pk,
            "nodes": [
                {"node_id": r["node_id"], "name": r["node__name"] or ""}
                for r in node_rows
            ],
            "tasks": tasks,
            "question_accuracy": {
                "explicit_questions": explicit_q,
                "answered": answered,
                "correct_rate": round(correct / answered, 4) if answered else None,
            },
            "basis": {
                "mastery": "按任务聚合 mastery_task=Σ(den·mastery)/Σden",
                "question": "引用本卡的题，通过率按作答人次加权（QuestionStat.p_avg）",
                "no_entry_level_mastery": "系统不产出卡级掌握度",
            },
        })
