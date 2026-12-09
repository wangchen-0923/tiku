"""知识卡重构候选：生成 / 采纳 / 驳回 / 发布（方案 51 §2.5）。

★★ 四条硬约束（本文件是唯一实现处，禁止在视图里另写一套）：

1. **版本乐观锁**：采纳时 `entry.current_version_no` 必须仍等于 `base_version_no`，
   否则候选置 `STALE` 并报 409 —— 防的是「别人刚改完，你又把旧候选盖上去」；
2. **同版唯一**：`(entry, base_version_no)` 最多一条 `PENDING`，
   重跑 AI 覆盖候选内容而不是堆行；
3. **幂等**：同一候选第二次采纳 → `ALREADY_DECIDED`，绝不写第二版；
4. **单事务**：版本快照（含 `source_spans`）→ 改 entry → 标候选 → 写审计，
   四件事要么全成要么全不成。
"""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditAction, AuditLog
from apps.knowledge.models import (
    KnowledgeEntry,
    KnowledgeEntryRewrite,
    KnowledgeEntryVersion,
    KnowledgeRewriteStatus,
    KnowledgeSpanVerifyState,
)
from apps.knowledge.spans import SpanError, set_spans


class _Stale(Exception):
    """内部信号：把「过期」带出事务，事务外再落库。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class RewriteError(Exception):
    """带机器码的业务错误；视图层按 `code` 映射 HTTP 状态。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _span_snapshot(rows) -> list[dict[str, Any]]:
    return [
        {
            "document_id": s.document_id, "start": s.start, "end": s.end,
            "heading_path": s.heading_path, "quote": s.quote,
            "primary": s.primary,
        }
        for s in rows
    ]


class RewriteService:
    @staticmethod
    def create_candidate(
        entry: KnowledgeEntry, *,
        title: str, content: str, entry_type: str = "",
        spans: list[dict[str, Any]] | None = None,
        warnings: list[str] | None = None,
        document_id: int | None = None,
        prompt_version: int = 0,
    ) -> KnowledgeEntryRewrite:
        """写入/覆盖一条待审候选。**不改卡**。"""
        if not (content or "").strip():
            raise RewriteError("INVALID", "候选正文为空，不能生成候选")
        base = entry.current_version_no
        obj, _created = KnowledgeEntryRewrite.objects.update_or_create(
            entry=entry, base_version_no=base,
            status=KnowledgeRewriteStatus.PENDING,
            defaults={
                "org_id": entry.org_id,
                "document_id": document_id,
                "title_before": entry.title,
                "content_before": entry.content,
                "title_after": (title or entry.title)[:300],
                "content_after": content,
                "entry_type_after": entry_type or entry.entry_type,
                "spans": spans or [],
                "warnings": warnings or [],
                "prompt_version": prompt_version,
            },
        )
        return obj

    @staticmethod
    def accept(rewrite_id: int, *, org_id: int, user_id: int | None) -> dict[str, Any]:
        """采纳候选。

        ★★ STALE 的标记必须在**事务外**落库：若在同一个 `atomic` 里先写 STALE
          再抛异常，回滚会把「已过期」这个事实一起抹掉——下次点还是 PENDING，
          老师永远看不到「为什么要重新生成」。
        """
        try:
            with transaction.atomic():
                return RewriteService._accept_locked(
                    rewrite_id, org_id=org_id, user_id=user_id)
        except _Stale as sig:
            KnowledgeEntryRewrite.objects.filter(pk=rewrite_id).update(
                status=KnowledgeRewriteStatus.STALE, reason=sig.reason)
            raise RewriteError("STALE", sig.reason) from None

    @staticmethod
    def _accept_locked(rewrite_id: int, *, org_id: int, user_id: int | None) -> dict[str, Any]:
        rw = (
            KnowledgeEntryRewrite.objects.select_for_update()
            .select_related("entry")
            .filter(pk=rewrite_id, org_id=org_id)
            .first()
        )
        if rw is None:
            raise RewriteError("NOT_FOUND", "候选不存在")
        if rw.status != KnowledgeRewriteStatus.PENDING:
            raise RewriteError(
                "ALREADY_DECIDED",
                f"该候选已处理（{rw.get_status_display()}），不能重复采纳",
            )

        entry = KnowledgeEntry.objects.select_for_update().get(pk=rw.entry_id)
        if entry.current_version_no != rw.base_version_no:
            raise _Stale(
                f"卡已升到 v{entry.current_version_no}，此候选基于 "
                f"v{rw.base_version_no}，请重新生成"
            )

        # 1) 出处：候选带 spans 就替换；不带就沿用当前出处（版本快照仍要冻结）
        if rw.spans:
            try:
                set_spans(entry, rw.spans, user_id=user_id)
            except SpanError as exc:
                raise RewriteError("INVALID", str(exc)) from exc
        current_spans = list(entry.source_spans.order_by("-primary", "start"))
        if not current_spans:
            raise RewriteError(
                "INVALID", "该卡没有出处，采纳后无法追溯；请先补出处再采纳",
            )
        snaps = _span_snapshot(current_spans)

        # 2) 版本快照 + 3) 卡面更新
        new_no = entry.current_version_no + 1
        KnowledgeEntryVersion.objects.create(
            entry=entry, version_no=new_no,
            title=rw.title_after or entry.title,
            content_snapshot=rw.content_after,
            source_spans=snaps,
            change_note="采纳 AI 重构候选"[:300],
            created_by_id=user_id,
        )
        entry.title = rw.title_after or entry.title
        entry.content = rw.content_after
        if rw.entry_type_after:
            entry.entry_type = rw.entry_type_after
        entry.current_version_no = new_no
        entry.save(update_fields=[
            "title", "content", "entry_type", "current_version_no", "updated_at",
        ])

        # 4) 候选结案 + 审计
        rw.status = KnowledgeRewriteStatus.ACCEPTED
        rw.decided_by_id = user_id
        rw.decided_at = timezone.now()
        rw.save(update_fields=["status", "decided_by", "decided_at"])

        AuditLog.objects.create(
            org_id=org_id, user_id=user_id,
            action=AuditAction.KNOWLEDGE_ENTRY_REWRITE_ACCEPT.value,
            target_type="knowledge_entry", target_id=entry.pk,
            before={"version_no": rw.base_version_no,
                    "title": rw.title_before, "content": rw.content_before},
            after={"version_no": new_no, "title": entry.title,
                   "content": entry.content, "rewrite_id": rw.pk},
            reason="采纳 AI 重构候选",
        )
        return {
            "entry_id": entry.pk, "version_no": new_no,
            "rewrite_id": rw.pk, "spans": len(snaps),
        }

    @staticmethod
    @transaction.atomic
    def reject(rewrite_id: int, *, org_id: int, user_id: int | None, reason: str) -> dict:
        if not (reason or "").strip():
            raise RewriteError("INVALID", "驳回必须填写原因")
        rw = (
            KnowledgeEntryRewrite.objects.select_for_update()
            .filter(pk=rewrite_id, org_id=org_id).first()
        )
        if rw is None:
            raise RewriteError("NOT_FOUND", "候选不存在")
        if rw.status != KnowledgeRewriteStatus.PENDING:
            raise RewriteError("ALREADY_DECIDED", "该候选已处理")
        rw.status = KnowledgeRewriteStatus.REJECTED
        rw.reason = reason.strip()[:200]
        rw.decided_by_id = user_id
        rw.decided_at = timezone.now()
        rw.save(update_fields=["status", "reason", "decided_by", "decided_at"])
        AuditLog.objects.create(
            org_id=org_id, user_id=user_id,
            action=AuditAction.KNOWLEDGE_ENTRY_REWRITE_REJECT.value,
            target_type="knowledge_entry", target_id=rw.entry_id,
            after={"rewrite_id": rw.pk, "reason": rw.reason},
            reason=rw.reason,
        )
        return {"rewrite_id": rw.pk, "status": rw.status}

    @staticmethod
    def batch_accept(ids: list[int], *, org_id: int, user_id: int | None) -> dict:
        """逐条独立事务：部分成功必须逐条报，不能一句话“批量成功”。"""
        ok: list[dict] = []
        failed: list[dict] = []
        for rid in ids[:50]:
            try:
                ok.append(RewriteService.accept(rid, org_id=org_id, user_id=user_id))
            except RewriteError as exc:
                failed.append({"id": rid, "code": exc.code, "message": exc.message})
            except Exception as exc:  # noqa: BLE001 - 单条失败不能拖垮整批
                failed.append({"id": rid, "code": "ERROR", "message": str(exc)[:200]})
        return {"accepted": ok, "failed": failed}

    @staticmethod
    @transaction.atomic
    def publish_draft(entry_id: int, *, org_id: int, user_id: int | None) -> dict:
        """新卡采纳 = 发布。门禁（D2）：≥1 挂载点 + ≥1 EXACT 出处 + 正文非空。"""
        entry = KnowledgeEntry.objects.select_for_update().filter(
            pk=entry_id, org_id=org_id, deleted_at__isnull=True).first()
        if entry is None:
            raise RewriteError("NOT_FOUND", "知识卡不存在")
        if entry.status == "ACTIVE":
            raise RewriteError("ALREADY_DECIDED", "该卡已是发布状态")
        if not (entry.content or "").strip():
            raise RewriteError("INVALID", "正文为空，不能发布")
        if not entry.entry_links.exists():
            raise RewriteError("INVALID", "还没有挂到任何知识点，不能发布")
        spans = list(entry.source_spans.all())
        if not spans:
            raise RewriteError("INVALID", "没有出处，不能发布")
        bad = [s for s in spans if s.verify_state == KnowledgeSpanVerifyState.UNRESOLVED]
        if bad:
            raise RewriteError("INVALID", "存在未定位的出处，先修出处再发布")
        entry.status = "ACTIVE"
        entry.save(update_fields=["status", "updated_at"])
        AuditLog.objects.create(
            org_id=org_id, user_id=user_id,
            action=AuditAction.KNOWLEDGE_ENTRY_UPDATE.value,
            target_type="knowledge_entry", target_id=entry.pk,
            after={"status": "ACTIVE"}, reason="发布知识卡",
        )
        return {"entry_id": entry.pk, "status": "ACTIVE"}
