"""证据定位的不可变快照（span 优先、旧块兜底）。"""
from __future__ import annotations

from typing import Any


def snapshot_locator(*, span: Any = None, block: Any = None) -> dict[str, Any]:
    """在写入 QuestionEvidenceRef 时冻结定位和可读原文。空快照表示无定位。"""
    if span is not None:
        doc = span.document
        raw = doc.normalized_text or ""
        text = raw[span.start:span.end] if 0 <= span.start <= span.end <= len(raw) else ""
        return {
            "locator_type": "span", "span_id": span.pk,
            "document_id": doc.pk, "document_title": doc.title,
            "heading_path": span.heading_path or "",
            "start": span.start, "end": span.end, "text": text,
            "char_count": len(text), "span_quote": span.quote or "",
            "span_verify_state": span.verify_state,
        }
    if block is not None:
        doc = block.document
        return {
            "locator_type": "block", "block_id": block.pk,
            "document_id": doc.pk, "document_title": doc.title,
            "heading_path": block.heading_path or "", "text": block.text or "",
            "seq": block.seq, "page_no": block.page_no,
            "revision": block.revision, "occurrence": block.occurrence,
            "char_count": block.char_count, "sha256": block.sha256,
            "stable_key": block.stable_key,
            "start_offset": block.start_offset, "end_offset": block.end_offset,
            "lifecycle": block.lifecycle, "error_msg": block.error_msg,
        }
    return {}
