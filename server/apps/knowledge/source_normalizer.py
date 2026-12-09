"""切块前的 AI 原文整理（2026-12-05）。

★★ 为什么必须有这一层

  抽取器只负责「把文件变成文本」，它不知道哪一行是页眉、哪一句被 PDF
  硬切成两行、哪个字是 OCR 形近错字。直接拿这份文本按 Markdown 标题切块，
  会出现：

    · 页眉/页码被当成正文，成为独立小块；
    · 一句话被切成两块，模型读到半句后自己补全（幻觉入口）；
    · 章节标题缺失，整章被硬切成 4000 字的大块。

  所以切块前必须让模型做一次「只清理、不改写」的整理，产出带标题层级的
  Markdown，再由 `split_document()` 切块。

★ 边界：整理失败 = 这份资料暂时不能切块，**不静默回退到原始文本**。
  回退会让「AI 整理」变成一句空话，而且切出来的坏块会进入证据链。
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import AIOrchestrator, CallContext
from apps.ai.prompts import scene_key

logger = logging.getLogger(__name__)

TASK = AITask.NORMALIZE_KB_SOURCE.value

#: 单片送给模型的上限。超过这个长度，模型容易漏段/重复；
#: 12000 字约等于一份教材的 2-3 个小节。
#: 单片上限。★ 2026-12-05 实测：12k 字的片会让模型输出被截断/返回空
#: cleaned_text（109k 教材第 2 片失败）；降到 6k 后每片输出约 4k token，
#: 稳定落在 deepseek-flash 的输出预算内。代价是调用次数约翻倍。
MAX_PART_CHARS = 6_000


def _flush(buf: list[str], out: list[str]) -> None:
    text = "\n".join(buf).strip("\n")
    if text.strip():
        out.append(text)
    buf.clear()


def split_for_normalize(
    text: str, *, max_chars: int = MAX_PART_CHARS,
) -> list[str]:
    """按标题/空行切成 ≤ max_chars 的分片，尽量不切断段落。

    ★ 与 `split_document` 不同：这里**保留 `#` 标题行**，因为模型要靠它
      判断章节层级；切块阶段才把标题转成 `heading_path`。
    """
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    parts: list[str] = []
    buf: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal size
        _flush(buf, parts)
        size = 0

    for line in lines:
        if buf and size + len(line) + 1 > max_chars:
            flush()
        buf.append(line)
        size += len(line) + 1
        # 空行是天然段落边界；到达上限后在空行处收口
        if size >= max_chars and not line.strip():
            flush()

    flush()
    return parts or [""]


def normalize_text(
    *,
    org_id: int,
    text: str,
    title: str = "",
    operator_id: int | None = None,
    business_id: int | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """把抽取原文整理成可切块的 Markdown。

    返回 `{text, parts, changes, warnings, calls}`。
    ★ 任一分片失败就抛错：不允许「坏一片先用原文顶上」。
    """
    parts = split_for_normalize(text)
    cleaned_parts: list[str] = []
    changes: list[str] = []
    warnings: list[str] = []
    calls: list[dict[str, Any]] = []

    def clean_part(part: str, part_no: int, depth: int = 0) -> str:
        """整理一片；空输出时二分重试（最多 2 层），绝不回退原文。"""
        payload, mapping, fnames = sanitize(
            {
                "title": title or "",
                "part_no": part_no,
                "part_total": len(parts),
                "content_text": part,
            },
            org_id=org_id,
            persist_mapping=False,
        )
        result = AIOrchestrator.invoke(
            AIRequest(
                task=TASK,
                prompt_template_key=scene_key(TASK),
                payload=payload,
                org_id=org_id,
                teacher_id=operator_id,
                # ★ 6k 字原文整理是长输出任务，默认文本超时（60s）不够；
                #   实测 109k 教材在第 2 片触发 read timeout。
                timeout_override=240,
                options={"temperature": 0.0},
            ),
            ctx=CallContext(
                org_id=org_id,
                teacher_id=operator_id,
                business_type="knowledge_normalize",
                business_id=business_id,
                mapping=mapping,
                field_names=fnames,
            ),
        )
        calls.append({
            "part_no": part_no,
            "status": result.status,
            "call_log_id": result.call_log_id,
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
        })
        if not result.ok:
            raise RuntimeError(
                f"原文整理第 {part_no}/{len(parts)} 片失败："
                f"{result.status} {result.error_message or ''}".strip()
            )
        data = result.restored_data(mapping) or {}
        cleaned = str(data.get("cleaned_text") or "").strip()
        if cleaned:
            changes.extend(str(x) for x in (data.get("changes") or []) if x)
            warnings.extend(str(x) for x in (data.get("warnings") or []) if x)
            return cleaned
        # ★ 空输出有两种成因：片太大被截断（二分有效）／模型当次抖动（重试有效）。
        #   ★★ 短片必须**原地重试**：`len(part) < 1200` 时二分没有意义
        #   （切完更短），但空输出仍可能是抖动 —— 原来直接抛错，
        #   实测表现为「老师上传一份 200 字的资料，偶发 EXTRACT_FAILED，
        #   再传一次就好」，而任务表只留一句「返回空 cleaned_text」。
        if len(part) < 1200:
            if depth >= 1:
                raise RuntimeError(
                    f"原文整理第 {part_no}/{len(parts)} 片返回空 cleaned_text"
                    f"（已原地重试 1 次）"
                )
            logger.warning(
                "原文整理第 %s 片为空（%s 字），原地重试一次", part_no, len(part),
            )
            return clean_part(part, part_no, depth + 1)
        # 空输出通常是片太大/模型输出被截断；二分后重试，仍空才报错。
        if depth >= 2:
            raise RuntimeError(
                f"原文整理第 {part_no}/{len(parts)} 片返回空 cleaned_text"
            )
        mid = len(part) // 2
        cut = part.rfind("\n", 0, mid)
        if cut < len(part) // 4:
            cut = mid
        left, right = part[:cut], part[cut:]
        logger.warning(
            "原文整理第 %s 片为空，二分重试（depth=%s, len=%s→%s+%s）",
            part_no, depth + 1, len(part), len(left), len(right),
        )
        return (
            clean_part(left, part_no, depth + 1).rstrip()
            + "\n\n"
            + clean_part(right, part_no, depth + 1).lstrip()
        )

    for i, part in enumerate(parts, start=1):
        if not part.strip():
            continue
        cleaned_parts.append(clean_part(part, i))
        if progress_cb:
            progress_cb(i, len(parts))

    return {
        "text": "\n\n".join(cleaned_parts).strip(),
        "parts": len(parts),
        "changes": changes[:50],
        "warnings": warnings[:50],
        "calls": calls,
    }
