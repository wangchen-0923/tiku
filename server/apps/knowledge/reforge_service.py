"""依据出处重构知识卡正文（`reforge_kb_entry`），只产候选。

链路：卡 + 出处摘录 → 模型 → 候选（`KnowledgeEntryRewrite`）→ 老师采纳（`RewriteService`）。
★ 这里**不写卡**：正文、类型、标题一律进候选，采纳才升版（方案 51 §2.5）。
"""

from __future__ import annotations

from typing import Any

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.orchestrator import AIOrchestrator, CallContext
from apps.ai.prompts import scene_key
from apps.common.constants import KnowledgeEntryType
from apps.knowledge.models import KnowledgeEntry, KnowledgeEntryNode
from apps.knowledge.rewrite_service import RewriteError, RewriteService
from apps.knowledge.spans import card_evidence_map

TASK = "reforge_kb_entry"
MAX_SIBLINGS = 30


def _sibling_titles(entry: KnowledgeEntry) -> list[str]:
    node_ids = list(
        KnowledgeEntryNode.objects.filter(entry_id=entry.pk)
        .values_list("node_id", flat=True)
    )
    if not node_ids:
        return []
    titles = (
        KnowledgeEntry.objects.filter(
            entry_links__node_id__in=node_ids, status="ACTIVE",
            deleted_at__isnull=True,
        )
        .exclude(pk=entry.pk)
        .values_list("title", flat=True)
        .distinct()[:MAX_SIBLINGS]
    )
    return [t for t in titles if t]


def reforge_entry(
    entry: KnowledgeEntry, *, org_id: int, operator_id: int | None,
    source_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """调模型生成候选。返回 `{rewrite_id, warnings, span_index}`。

    ★★ `source_override`（2026-12-07，方案 51 §五 第 ④ 环）：用**指定的原文段落**
      当依据，而不是卡的历史出处。场景是「新资料里有一段讲的就是这张老卡，
      用新表述更新老卡」——此时拿旧出处去重构，等于把新原文丢掉了，
      产出还是旧内容换个说法。

      `source_override` 每项：`{document_id, start, end, heading_path, quote, primary}`，
      由 `segment_apply._apply_update()` 从段落直接给出。
    """
    spans = (
        list(source_override)
        if source_override
        else card_evidence_map(org_id, [entry.pk]).get(entry.pk, [])
    )
    if not spans:
        raise RewriteError("INVALID", "这张卡没有出处，无法依据原文重构")

    node_names = "、".join(
        KnowledgeEntryNode.objects.filter(entry_id=entry.pk)
        .values_list("node__name", flat=True)[:8]
    ) or "（未挂知识点）"

    payload_raw = {
        "title": entry.title or "",
        "entry_type": entry.entry_type,
        "node_names": node_names,
        "content": (entry.content or "")[:3000],
        "sibling_titles": "\n".join(_sibling_titles(entry)) or "（无）",
        "source_quotes": "\n".join(
            f"[{i}] {' '.join((s['quote'] or '').split())}"
            for i, s in enumerate(spans)
        ),
        "entry_type_options": " / ".join(KnowledgeEntryType.values),
    }
    payload, mapping, fnames = sanitize(
        payload_raw, org_id=org_id, persist_mapping=False,
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type="knowledge_reforge",
        business_id=entry.pk,
        mapping=mapping,
        field_names=fnames,
    )
    result = AIOrchestrator.invoke(
        AIRequest(
            task=TASK,
            prompt_template_key=scene_key(TASK),
            payload=payload,
            org_id=org_id,
            teacher_id=operator_id,
            timeout_override=120,
            options={"temperature": 0.2},
        ),
        ctx=ctx,
    )
    if not result.ok:
        raise RewriteError(
            "MODEL_FAILED",
            f"模型调用失败：{result.status} {result.error_message or ''}".strip(),
        )
    data = result.restored_data(mapping) or {}
    title = str(data.get("title") or "").strip()
    # ★ 实测 deepseek 会把正文写在 `body` 键（schema 要求 content）。
    #   这是可识别的等价键，收下并记一条提醒；除此之外不再猜别的键名。
    content = str(data.get("content") or data.get("body") or "").strip()
    used_body_key = bool(content) and not bool(str(data.get("content") or "").strip())
    entry_type = str(data.get("entry_type") or "").strip()
    # ★ 模型偶尔把 warnings 写成整段字符串：按字符迭代会变成 60 条单字提醒，
    #   界面看起来像乱码。字符串就整条收下，不拆。
    raw_warn = data.get("warnings")
    if isinstance(raw_warn, str):
        warnings = [raw_warn.strip()] if raw_warn.strip() else []
    elif isinstance(raw_warn, list):
        warnings = [str(x).strip() for x in raw_warn if str(x).strip()]
    else:
        warnings = []
    if used_body_key:
        warnings.append("模型使用了 body 键返回正文（已按 content 处理）")
    if not content:
        raise RewriteError("INVALID", "模型返回空正文，未生成候选")
    if entry_type not in KnowledgeEntryType.values:
        # 不静默回落到 CONCEPT：类型非法说明输出不可信，宁可失败也不写坏类型
        raise RewriteError("INVALID", f"模型返回了非法类型：{entry_type!r}")
    try:
        span_index = int(data.get("span_index") or 0)
    except (TypeError, ValueError):
        span_index = 0
    if span_index < 0 or span_index >= len(spans):
        span_index = 0

    # 候选出处 = 现有全部出处，主出处改成模型指认的那条（不丢追溯）
    cand_spans = [
        {
            "document_id": s["document_id"], "start": s["start"], "end": s["end"],
            "heading_path": s["heading_path"], "quote": s["quote"],
            "primary": i == span_index,
        }
        for i, s in enumerate(spans)
    ]
    rw = RewriteService.create_candidate(
        entry,
        title=title or entry.title,
        content=content,
        entry_type=entry_type,
        spans=cand_spans,
        warnings=warnings,
        document_id=spans[span_index]["document_id"],
        prompt_version=ctx.prompt_version or 0,
    )
    return {
        "rewrite_id": rw.pk, "warnings": warnings,
        "span_index": span_index, "content_chars": len(content),
    }
