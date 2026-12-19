"""条目版本与题目引用（知识体系升级 · 决策 D3/D4/D6）。

═══════════════════════════════════════════════════════════════════
 一句话
═══════════════════════════════════════════════════════════════════

  条目编辑生成不可变版本（v2+），题目经 `QuestionEntryRef` 指向具体版本
  和具体段落。条目改版不会改写已有题目 —— 题目依据锁在旧版本快照里。

═══════════════════════════════════════════════════════════════════
 三条必须记死的边界
═══════════════════════════════════════════════════════════════════

  1. **版本不可变**：`KnowledgeEntryVersion` 写入后不提供任何修改入口；
     历史版本页只读，要改就从它派生一个新版本。
  2. **题目引用锁版本**：`QuestionEntryRef.entry_version` 指向创建时的版本，
     不跟随条目最新内容（决策 D6）。
  3. **存量题不补引用**（决策 C3）：历史题从未申报过条目级引用，
     凭空生成等于造假；追溯显示「历史题未记录」。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError

from apps.knowledge.models import (
    KnowledgeEntry,
    KnowledgeEntryVersion,
    QuestionEntryRef,
    QuestionEvidenceRef,
)


class EntryVersionService:
    """版本历史读取 + 题目条目引用写入。"""

    @staticmethod
    def version_history(org_id: int, entry_id: int) -> list[dict[str, Any]]:
        """条目的版本列表（新→旧），带引用数。"""
        versions = (
            KnowledgeEntryVersion.objects.filter(
                entry_id=entry_id, entry__org_id=org_id,
            )
            .select_related("created_by")
            .order_by("-version_no")
        )
        out = []
        for v in versions:
            out.append({
                "id": v.pk,
                "version_no": v.version_no,
                "title": v.title,
                # ★ 2026-12-01：`structure` 已删。版本正文看 `content_snapshot`
                #   （不可变快照的唯一事实源），列表里直接给出，前端不必再拼。
                "content": v.content_snapshot,
                "change_note": v.change_note,
                "created_at": v.created_at.isoformat() if v.created_at else None,
                "created_by": (
                    getattr(v.created_by, "username", None) if v.created_by else None
                ),
                "ref_count": v.question_refs.count(),
            })
        return out

    @staticmethod
    def read_current(org_id: int, entry_id: int) -> dict[str, Any]:
        """读条目当前内容。

        ★ 2026-12-01 起只有**单段正文**一条口径（`structure` 已删）：
          返回 `content` 与版本号，不再有 `structure` 字段。
        """
        entry = KnowledgeEntry.objects.filter(
            pk=entry_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if entry is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="条目不存在")
        return {
            "id": entry.pk,
            "title": entry.title,
            "current_version_no": getattr(entry, "current_version_no", 0),
            "content": entry.content,
        }

    @staticmethod
    def reference_trace(org_id: int, entry_id: int) -> list[dict[str, Any]]:
        """引用追溯：哪些题引用了这个条目的哪个版本/段落。

        ★ 存量题无 `QuestionEntryRef` 时返回空列表，前端显示
          「引用明细未记录（历史题）」，不编造。
        """
        refs = (
            QuestionEntryRef.objects.filter(
                entry_version__entry_id=entry_id,
                entry_version__entry__org_id=org_id,
            )
            .select_related("question", "entry_version")
            .order_by("question_id", "id")
        )
        return [
            {
                "id": r.pk,
                "question_id": r.question_id,
                "question_title": getattr(r.question, "stem_text", "")[:60],
                "version_no": r.entry_version.version_no,
                "source": r.source,
            }
            for r in refs
        ]

    @staticmethod
    @transaction.atomic
    def add_reference(
        *, org_id: int, question_id: int, entry_version_id: int,
        node_id: int | None = None,
        weight: Decimal | float = Decimal("1.0"), source: str = "AI",
        evidences: list[dict[str, Any]] | None = None,
        mark_current: bool = True,
    ) -> dict[str, Any]:
        """为一道题登记条目级引用（锁定版本）。

        ★ 2026-12-01：`section` / `section_index` 参数已删（单段知识卡）。
        ★ 幂等：同一 (question, version) 重复登记返回已有记录，
          不新建、不报错（AI 重试场景常见）。
        ★ 校验版本属于本机构，防止跨机构引用。

        ★★ v6.1a 扩展（P0 加法，不破坏旧调用）：
          - `mark_current=True`（默认）时，同事务先置同一 (question, entry) 的
            旧 ref `is_current=False`、再建新 ref True（R56 顺序不可颠倒，
            否则撞 `uq_current_ref` 唯一键）。
          - `evidences` 传入时逐条写 `QuestionEvidenceRef`（R30 子表），
            由调用方给出 `{block_id, evidence_quote, verify_state, ...}`。
          - `entry` 冗余字段由 `QuestionEntryRef.save()` 从版本派生（R69）。
        """
        from apps.questionbank.models import Question

        question_row = Question.objects.for_org(org_id).filter(
            pk=question_id, deleted_at__isnull=True,
        ).first()
        if question_row is None or question_row.org_id != org_id:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在或不属于本机构")
        version = KnowledgeEntryVersion.objects.filter(
            pk=entry_version_id, entry__org_id=org_id,
        ).first()
        if version is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="条目版本不存在")

        with transaction.atomic():
            # ★ 检查修复：原实现「先翻旧为 False，再 get_or_create(含 is_current)」
            #   在重复登记同一四元组时会把自己也翻成 False，而 get_or_create 命中
            #   已存在对象不应用 defaults → is_current 永远停在 False（R56 失真）。
            #   新顺序：先建/取（新建时为 False，绕开 uq_current_ref 唯一约束），
            #   再翻其他旧 ref 为 False，最后显式把自己的 is_current 置为 mark_current。
            obj, created = QuestionEntryRef.objects.get_or_create(
                question_id=question_id,
                entry_version_id=entry_version_id,
                defaults={
                    "node_id": node_id,
                    "weight": Decimal(str(weight)),
                    "source": source,
                    "entry_id": version.entry_id,
                    "is_current": False,
                },
            )
            if mark_current:
                QuestionEntryRef.objects.filter(
                    question_id=question_id,
                    entry_id=version.entry_id,
                    is_current=True,
                ).exclude(pk=obj.pk).update(is_current=False)
                if not obj.is_current:
                    QuestionEntryRef.objects.filter(pk=obj.pk).update(
                        is_current=True)
                    obj.refresh_from_db(fields=["is_current"])
            evidence_ids: list[int] = []
            from apps.knowledge.evidence_locator import snapshot_locator
            from apps.knowledge.models import KnowledgeEntrySourceSpan, KnowledgeSourceBlock

            for ev in evidences or []:
                # ★ 2026-12-06（方案 51 §S6）：证据的定位键优先 `span_id`
                #   （卡级出处区间），`block_id` 只作存量兜底。
                #   两者都没有 → 跳过（没有定位就没有证据，不写一条空壳行）。
                span_id = ev.get("span_id")
                block_id = ev.get("block_id")
                if not span_id and not block_id:
                    continue
                # ★★ P2-B：evidence 幂等 + verified_at 落值。
                #   原实现无条件 `create`：同一 (question_ref, block) 重复
                #   add_reference 会追加重复证据行（模型无 DB 唯一约束）；
                #   且 verified_at 恒为 NULL，trace 永远读不到校验时间。
                #   同一道题对同一块只应有一条证据——按 (question_ref, block)
                #   update_or_create，重复调用更新引文/状态/时间而非追加。
                lookup: dict[str, Any] = {"question_ref": obj}
                span_obj = block_obj = None
                if span_id:
                    lookup["span_id"] = int(span_id)
                    span_obj = KnowledgeEntrySourceSpan.objects.filter(
                        pk=int(span_id)).select_related("document").first()
                    if span_obj is None or span_obj.entry_id != version.entry_id or span_obj.org_id != org_id:
                        raise ZfError(
                            ErrorCode.COMMON_VALIDATION_ERROR,
                            detail="出处区间不存在或不属于被引用的知识卡",
                        )
                else:
                    lookup["block_id"] = int(block_id)
                    block_obj = KnowledgeSourceBlock._base_manager.filter(
                        pk=int(block_id)).select_related("document").first()
                    from apps.knowledge.models import KnowledgeEntryBlockRef

                    if block_obj is None or not KnowledgeEntryBlockRef.objects.filter(
                        entry_id=version.entry_id, block_id=block_obj.pk,
                    ).exists():
                        raise ZfError(
                            ErrorCode.COMMON_VALIDATION_ERROR,
                            detail="原文块不存在或不属于被引用的知识卡",
                        )
                verify_state = str(ev.get("verify_state") or "UNVERIFIED")
                evidence, _ = QuestionEvidenceRef.objects.update_or_create(
                    **lookup,
                    defaults={
                        # ★ 显式带 org：`save()` 的派生是兜底，不是主路径
                        "org_id": org_id,
                        "evidence_quote": str(ev.get("evidence_quote") or ""),
                        "verify_state": verify_state,
                        "verify_method": str(ev.get("verify_method") or ""),
                        # UNVERIFIED 不是“已验证”：不能写当前时间冒充。只有
                        # QUOTE_FOUND/QUOTE_NOT_FOUND 这种实际做过核对的才记时间。
                        "verified_at": timezone.now() if verify_state != "UNVERIFIED" else None,
                        # ★ P1/P2：冻结写入当下的原文和定位；之后 set_spans 删旧 span
                        #   （FK SET_NULL）也不会丢历史依据。空 dict = 旧行待下一次写入补。
                        "locator_snapshot": snapshot_locator(span=span_obj, block=block_obj),
                    },
                )
                evidence_ids.append(evidence.pk)

        return {
            "id": obj.pk, "created": created,
            "question_id": question_id,
            "entry_version_id": entry_version_id,
            "version_no": version.version_no,
            "is_current": bool(obj.is_current),
            "evidence_ids": evidence_ids,
        }

    @staticmethod
    def latest_version_of(entry_id: int) -> KnowledgeEntryVersion | None:
        """取条目最新版本（AI 生题登记引用时用）。"""
        return (
            KnowledgeEntryVersion.objects.filter(entry_id=entry_id)
            .order_by("-version_no").first()
        )
