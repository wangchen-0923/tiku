"""知识卡出处区间（`KnowledgeEntrySourceSpan`）的服务层。

★ 方案 51 §2.3：原文块退场后，「这句话出自教材哪一段」由区间 + 逐字摘录承担。

三个不变量（改这个文件前先读）：
1. 区间锚在 `KnowledgeDocument.normalized_text`（整理稿）上，左闭右开；
2. `quote` 必须能在 `normalized_text[start:end]` 里逐字命中（NFKC + 去空白），
   命中不了就**拒绝写入**，不写 `UNRESOLVED` 蒙混（迁移存量除外）；
3. 一张卡最多一个 `primary=True`；设置出处是「替换式」，不是追加。
"""

from __future__ import annotations

import unicodedata
from typing import Any, Iterable

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditAction, AuditLog
from apps.knowledge.models import (
    KnowledgeDocument,
    KnowledgeEntry,
    KnowledgeEntrySourceSpan,
    KnowledgeSpanVerifyState,
)
from apps.knowledge.services import QUOTE_FOUND, verify_quote


class SpanError(ValueError):
    """出处校验失败。带上可读原因，供 HTTP 400 直接回给前端。"""


def _normalized_with_map(text: str) -> tuple[str, list[int]]:
    """返回 (去空白并 NFKC 的串, 每个字符对应的原文下标)。

    ★ 只去空白、不做大小写与标点归一：区间要能回到原文，
      归一得越狠，回填的 `[start,end)` 越容易偏。引文比对另走 `verify_quote`。
    """
    out: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(text or ""):
        for c in unicodedata.normalize("NFKC", ch):
            if c.isspace():
                continue
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def locate_text(document: KnowledgeDocument, text: str) -> tuple[int, int] | None:
    """把一段文本定位回 `normalized_text` 的 `[start, end)`；定位不到返回 None。"""
    hay, pos = _normalized_with_map(document.normalized_text or "")
    needle, _ = _normalized_with_map(text or "")
    if not needle:
        return None
    at = hay.find(needle)
    if at < 0:
        return None
    start = pos[at]
    end = pos[at + len(needle) - 1] + 1
    return start, end


def _assert_quote_in_range(document: KnowledgeDocument, start: int, end: int,
                           quote: str) -> None:
    body = (document.normalized_text or "")[start:end]
    if not body:
        raise SpanError(f"区间 [{start},{end}) 超出正文或为空")
    state = verify_quote(quote, body)
    if state != QUOTE_FOUND:
        raise SpanError("摘录在前述区间内找不到（可能不是原文，或区间错位）")


def set_spans(
    entry: KnowledgeEntry, spans: Iterable[dict[str, Any]], *,
    user_id: int | None = None,
    bump_version: bool = True,
) -> list[KnowledgeEntrySourceSpan]:
    """替换式设置出处。`spans` 每项：
    `{document_id, start, end, heading_path, quote, primary}`。

    ★ 全量替换（先删后建）而不是增量：出处的语义是「这张卡出自这几段」，
      增量会让旧区间悄悄留下，最后没人知道哪条才是当前依据。
    """
    items = list(spans or [])
    if not items:
        raise SpanError("至少需要 1 条出处")
    doc_ids = {int(x["document_id"]) for x in items}
    docs = {
        d.pk: d for d in KnowledgeDocument.objects.filter(
            pk__in=doc_ids, org_id=entry.org_id, deleted_at__isnull=True)
    }
    missing = doc_ids - set(docs)
    if missing:
        raise SpanError(f"资料不存在或不属于本机构：{sorted(missing)}")

    primaries = [x for x in items if x.get("primary")]
    if len(primaries) > 1:
        raise SpanError("最多只能有一条主出处（primary=True）")

    prepared: list[dict[str, Any]] = []
    for x in items:
        doc = docs[int(x["document_id"])]
        start, end = int(x["start"]), int(x["end"])
        if start < 0 or end <= start or end > len(doc.normalized_text or ""):
            raise SpanError(f"区间 [{start},{end}) 非法")
        quote = (x.get("quote") or "").strip()
        _assert_quote_in_range(doc, start, end, quote)
        prepared.append({
            "document": doc, "start": start, "end": end,
            "heading_path": (x.get("heading_path") or "")[:500],
            "quote": quote, "primary": bool(x.get("primary")),
        })

    now = timezone.now()
    with transaction.atomic():
        KnowledgeEntrySourceSpan.objects.filter(entry=entry).delete()
        rows = [
            KnowledgeEntrySourceSpan.objects.create(
                org_id=entry.org_id, entry=entry, document=p["document"],
                start=p["start"], end=p["end"], heading_path=p["heading_path"],
                quote=p["quote"], primary=p["primary"],
                verify_state=KnowledgeSpanVerifyState.EXACT,
                method="char_offset", verified_at=now,
            )
            for p in prepared
        ]
        AuditLog.objects.create(
            org_id=entry.org_id, user_id=user_id,
            action=AuditAction.KNOWLEDGE_ENTRY_SPAN_SET.value,
            target_type="knowledge_entry", target_id=entry.pk,
            after={"spans": [
                {"document_id": r.document_id, "start": r.start, "end": r.end}
                for r in rows
            ]},
            reason="设置知识卡出处",
        )
        # ★ P1/P2：改出处就是改卡的依据，必须留下版本且正文/出处一起冻结。
        #   rewrite accept 自己会在同事务里创建升版快照，传 bump_version=False
        #   避免升两次；普通 POST /entries/{id}/spans 默认升一版。
        if bump_version:
            from apps.knowledge.services import KnowledgeEntryService

            KnowledgeEntryService.snapshot_version(
                entry, change_note="设置知识卡出处", operator_id=user_id,
            )
    return rows


def spans_of(entry_ids: list[int], org_id: int | None = None) -> dict[int, list[dict]]:
    """批量取出处（一次 SQL），供证据注入与前端列表。"""
    qs = KnowledgeEntrySourceSpan.objects.filter(entry_id__in=entry_ids)
    if org_id is not None:
        qs = qs.filter(org_id=org_id)
    out: dict[int, list[dict]] = {}
    for s in qs.order_by("entry_id", "-primary", "start"):
        out.setdefault(s.entry_id, []).append({
            "span_id": s.pk,
            "document_id": s.document_id,
            "document_title": s.document.title if s.document_id else "",
            "start": s.start, "end": s.end,
            "heading_path": s.heading_path,
            "quote": s.quote,
            "primary": s.primary,
            "verify_state": s.verify_state,
        })
    return out


def verify_quote_against_card(
    quote: str, body: str, spans: list[dict],
) -> tuple[str, str]:
    """题目引文校验（方案 51 §2.4）：返回 `(状态, 方式)`。

    ★ 顺序固定：先正文（AI 见到的就是它），再出处摘录（是否忠于教材）。
      两者都失败 → UNSUPPORTED，由生成链路降权/复核，不在服务层兜底。
    """
    if verify_quote(quote, body) == QUOTE_FOUND:
        return "SUPPORTED", "quote_in_card_body"
    for s in spans:
        if verify_quote(quote, s.get("quote") or "") == QUOTE_FOUND:
            return "SUPPORTED", "quote_in_span"
    return "UNSUPPORTED", "quote_not_found"


def card_evidence_map(org_id: int, entry_ids: list[int]) -> dict[int, list[dict]]:
    """生题/解析用的出处图：`{entry_id: [{span_id, quote, document_id, start, end}]}`。

    ★ 可见性口径与 `EvidenceService.collect` 一致：卡与文档都必须 ORG 可见、
      未软删、卡为 ACTIVE；少一层就会出现「注入得到、复核取不到」的分叉。
    """
    if not entry_ids:
        return {}
    rows = (
        KnowledgeEntrySourceSpan.objects.filter(
            entry_id__in=entry_ids,
            org_id=org_id,
            entry__org_id=org_id,
            entry__visibility="ORG",
            entry__status="ACTIVE",
            entry__deleted_at__isnull=True,
            document__deleted_at__isnull=True,
            document__visibility="ORG",
        )
        .values("entry_id", "id", "quote", "document_id", "start", "end",
                "heading_path", "primary")
        .order_by("entry_id", "-primary", "start")
    )
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(r["entry_id"], []).append({
            "span_id": r["id"], "quote": r["quote"] or "",
            "document_id": r["document_id"], "start": r["start"],
            "end": r["end"], "heading_path": r["heading_path"],
            "primary": r["primary"],
        })
    return out


def verify_quote_in_cards(
    quote: str, cited: list[int],
    contents: dict[int, str], span_map: dict[int, list[dict]],
) -> tuple[str, int | None, str]:
    """按卡校验引文：`(状态, 命中卡 id, 方式)`。

    ★ 先卡正文（模型看到的就是它）、再出处摘录（是否忠于教材）。
      两者都不中返回 `"UNSUPPORTED"`，由调用方决定是否回退到旧的块校验。
    """
    if not quote or not quote.strip():
        return "UNVERIFIED", None, ""
    for eid in cited:
        body = contents.get(eid) or ""
        if body and verify_quote(quote, body) == QUOTE_FOUND:
            return "SUPPORTED", eid, "quote_in_card_body"
    for eid in cited:
        for s in span_map.get(eid, []):
            if verify_quote(quote, s.get("quote") or "") == QUOTE_FOUND:
                return "SUPPORTED", eid, "quote_in_span"
    return "UNSUPPORTED", None, "quote_not_found"
