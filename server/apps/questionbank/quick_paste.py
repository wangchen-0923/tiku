"""极速纯文本粘贴拆题与批量快录服务（毫秒级规则解析，零 AI 费用）。"""

from __future__ import annotations

import re
from typing import Any

from django.db import transaction

from apps.common.constants import QuestionSourceType, QuestionStatus, QuestionType
from apps.common.exceptions import ValidationFailed
from apps.questionbank.collections import QuestionCollectionService, normalize_tags
from apps.questionbank.dedup import HAMMING_NEAR_DUPLICATE, hamming, simhash
from apps.questionbank.models import Question
from apps.questionbank.services import QuestionService

_Q_START_RE = re.compile(r"^\s*(?:\(\d+\)|（\d+）|\d+\s*[.．、\)）])\s*")
_OPT_LINE_RE = re.compile(r"(?:^|\s)([A-F])\s*[.．、\)）]\s*")
_ANS_RE = re.compile(
    r"^\s*(?:【?\s*(?:参考)?答案\s*】?|Answer)\s*[:：]?\s*(.*)$", re.I
)
_EXP_RE = re.compile(
    r"^\s*(?:【?\s*(?:答案)?解析\s*】?|详解|说明)\s*[:：]?\s*(.*)$", re.I
)
_TRUE_SET = {"正确", "对", "是", "√", "t", "true", "a"}
_FALSE_SET = {"错误", "错", "否", "×", "x", "f", "false", "b"}


def _split_blocks(raw: str) -> list[str]:
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    lines = text.split("\n")
    blocks: list[list[str]] = []
    cur: list[str] = []
    has_numbered = any(_Q_START_RE.match(l) for l in lines)

    for line in lines:
        if has_numbered and _Q_START_RE.match(line) and cur:
            blocks.append(cur)
            cur = [line]
        elif not has_numbered and not line.strip() and cur:
            blocks.append(cur)
            cur = []
        else:
            if line.strip() or cur:
                cur.append(line)
    if cur:
        blocks.append(cur)
    return ["\n".join(b).strip() for b in blocks if any(x.strip() for x in b)]


def _extract_inline_options(line: str) -> list[tuple[str, str]]:
    matches = list(_OPT_LINE_RE.finditer(line))
    if not matches:
        return []
    if matches[0].start() > 2 and len(matches) < 2:
        return []
    out: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        lbl = m.group(1).upper()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(line)
        out.append((lbl, line[start:end].strip()))
    return out


def parse_single_block(block: str, seq: int) -> dict[str, Any]:
    lines = [l.rstrip() for l in block.split("\n") if l.strip()]
    stem_lines: list[str] = []
    options_map: dict[str, str] = {}
    ans_lines: list[str] = []
    exp_lines: list[str] = []
    state = "stem"

    for i, line in enumerate(lines):
        clean = _Q_START_RE.sub("", line, count=1) if i == 0 else line
        m_exp = _EXP_RE.match(clean)
        if m_exp:
            state = "exp"
            if m_exp.group(1).strip():
                exp_lines.append(m_exp.group(1).strip())
            continue
        m_ans = _ANS_RE.match(clean)
        if m_ans:
            state = "ans"
            if m_ans.group(1).strip():
                ans_lines.append(m_ans.group(1).strip())
            continue
        if state in ("stem", "opt"):
            opts = _extract_inline_options(clean)
            if opts:
                state = "opt"
                for lbl, val in opts:
                    options_map[lbl] = val
                continue
        if state == "stem":
            stem_lines.append(clean.strip())
        elif state == "opt" and options_map:
            last_key = list(options_map.keys())[-1]
            options_map[last_key] = f"{options_map[last_key]} {clean.strip()}".strip()
        elif state == "ans":
            ans_lines.append(clean.strip())
        elif state == "exp":
            exp_lines.append(clean.strip())

    stem_text = "\n".join(stem_lines).strip()
    ans_raw = " ".join(ans_lines).strip()
    exp_text = "\n".join(exp_lines).strip()
    warnings: list[str] = []

    options_list: list[dict[str, str]] = []
    answer_struct: dict[str, Any] = {}
    qtype = QuestionType.SHORT_ANSWER

    if len(options_map) >= 2:
        letters = sorted(options_map.keys())
        options_list = [{"label": k, "content_text": options_map[k]} for k in letters]
        ans_letters = list(dict.fromkeys(re.findall(r"[A-F]", ans_raw.upper())))
        if len(ans_letters) > 1:
            qtype = QuestionType.MULTIPLE_CHOICE
            answer_struct = {"value": ans_letters}
        else:
            qtype = QuestionType.SINGLE_CHOICE
            if ans_letters:
                answer_struct = {"value": ans_letters[0]}
            else:
                answer_struct = {"value": ""}
                warnings.append("未识别到正确选项，入库前请点选正确答案")
        if qtype == QuestionType.SINGLE_CHOICE and len(options_list) != 4:
            warnings.append(f"单选题当前为 {len(options_list)} 个选项，通常应为 4 个")
    elif ans_raw.lower() in _TRUE_SET or ans_raw.lower() in _FALSE_SET:
        qtype = QuestionType.TRUE_FALSE
        is_true = ans_raw.lower() in _TRUE_SET
        options_list = [
            {"label": "A", "content_text": "正确"},
            {"label": "B", "content_text": "错误"},
        ]
        answer_struct = {"value": is_true}
    elif "____" in stem_text or "___" in stem_text or "＿＿" in stem_text:
        qtype = QuestionType.FILL_BLANK
        parts = [p.strip() for p in re.split(r"[；;|、\n]+", ans_raw) if p.strip()]
        if not parts:
            parts = [""]
            warnings.append("未识别到填空答案")
        answer_struct = {"blanks": [{"accepted": [p]} for p in parts]}
    else:
        qtype = QuestionType.SHORT_ANSWER
        answer_struct = {"text": ans_raw}
        if not ans_raw:
            warnings.append("未识别到参考答案")

    if not stem_text:
        warnings.append("题干为空")

    return {
        "seq": seq,
        "question_type": qtype,
        "stem_text": stem_text,
        "options": options_list,
        "answer": answer_struct,
        "answer_raw": ans_raw,
        "explanation_text": exp_text,
        "warnings": warnings,
    }


def preview_quick_paste(
    org_id: int,
    raw_text: str,
    *,
    course_id: int | None = None,
) -> dict[str, Any]:
    """解析纯文本并附带 SimHash 疑似重复提示（只读，不落库）。"""
    blocks = _split_blocks(raw_text)
    if not blocks:
        return {"items": [], "total": 0}

    items = [parse_single_block(b, i + 1) for i, b in enumerate(blocks[:50])]

    cand_qs = (
        Question.objects.for_org(org_id)
        .private_only()
        .exclude(simhash__isnull=True)
    )
    if course_id:
        cand_qs = cand_qs.filter(course_id=course_id)
    candidates = list(cand_qs.values_list("id", "simhash", "stem_text")[:2000])

    for it in items:
        if not it["stem_text"]:
            it["similar_id"] = None
            continue
        sh = simhash(it["stem_text"])
        hit_id = None
        hit_stem = ""
        for cid, csh, cstem in candidates:
            if csh and hamming(sh, int(csh)) <= HAMMING_NEAR_DUPLICATE:
                hit_id = cid
                hit_stem = cstem[:60]
                break
        it["similar_id"] = hit_id
        it["similar_stem"] = hit_stem
        if hit_id:
            it["warnings"].append(f"与库中 #{hit_id} 疑似重复")

    return {"items": items, "total": len(items)}


@transaction.atomic
def bulk_create_quick_paste(
    org_id: int,
    user,
    *,
    course_id: int,
    items: list[dict[str, Any]],
    auto_approve: bool = True,
    collection_id: int | None = None,
    tags: list[str] | None = None,
    difficulty: float | None = None,
) -> dict[str, Any]:
    """将预览确认后的多道题一次落库，并可选直接归入题夹 + 打标签。"""
    if not items:
        raise ValidationFailed(detail="没有可入库的题目")
    clean_tags = normalize_tags(tags)
    created_ids: list[int] = []
    failed: list[dict[str, Any]] = []

    for idx, it in enumerate(items, start=1):
        try:
            q = QuestionService.create_question(
                org_id=org_id,
                created_by_id=user.pk,
                course_id=course_id,
                question_type=it["question_type"],
                stem_text=it["stem_text"],
                options=it.get("options") or [],
                answer=it.get("answer") or {},
                explanation=it.get("explanation_text") or "",
                difficulty=difficulty,
                source_type=QuestionSourceType.ORIGINAL_HUMAN,
                status=QuestionStatus.DRAFT,
                auto_approve=auto_approve,
                tags=clean_tags,
                check_duplicate=False,
            )
            created_ids.append(q.pk)
        except Exception as exc:
            failed.append({"seq": it.get("seq", idx), "error": str(exc)})

    if collection_id and created_ids:
        QuestionCollectionService.add_questions(
            org_id, user, collection_id, created_ids
        )

    return {
        "created_count": len(created_ids),
        "question_ids": created_ids,
        "failed": failed,
    }
