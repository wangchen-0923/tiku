"""题干按真题风格改写（A3）与解析优化（A4）。

★★ 为什么单独一层，而不是接进 `ai_assist`

  `ai_assist` 是**切题时**的批量建议（答案/知识点/难度），失败不阻断导入；
  这里是**校对时**的单题创作，产出必须走「建议态 + 人工采纳」，
  而且保护性判据比 ai_assist 严得多。两者的失败语义、落库位置都不同，
  塞在一起会让「切题失败」和「改写失败」长得一样。

★★ 三条硬约束

  1. **不覆盖原文**：一律返回建议，采纳由老师点。`apply_*` 是唯一的写入口。
  2. **数字/单位/公式/术语序列不许变**（A3/A4 共用同一套判据）：
     题干是命题规范的 ground truth，改一个数字这道题就是另一道题了。
     判据是「序列是否变了」，不是「有没有出现」——`45 钢`→`46 钢` 必须拒。
  3. **来源可查**：改了哪几处、依据哪些知识库条目、有没有联网，
     全部写进 `raw_segment.ai_suggestions`，面板上要能看见。
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from apps.ai.models import AITask

logger = logging.getLogger(__name__)

#: 真题风格样本的默认条数。★ 太多会把「风格」淹成「抄题」，
#: 太少（1 条）则退化成「照着这一条改写」。
STYLE_SAMPLE_LIMIT = 6

#: 字数增量上限（相对原文）。超过就拒：那是重写，不是优化。
LENGTH_GROWTH_MAX = 0.4

#: 解析「按来源生成」时可以引用的知识库条目上限
KB_ENTRY_LIMIT = 5

PROMPT_KEY_STEM_STYLE = "jxzc.secondary_vocational.polish_stem_style"
PROMPT_KEY_EXPLAIN = "jxzc.secondary_vocational.optimize_explanation"

STEM_STYLE_SYSTEM = (
    "你是职业院校（中职）专业课的命题老师。给你一道题的题干，以及若干"
    "**真实统考卷**的题干样本，请把这道题干改写成同样的命题风格。\n"
    "要求：\n"
    "1. 保留原题考查的知识点与难度，不许换考点、不许加提示。\n"
    "2. 数字、单位、公式、专业术语必须**原样保留**，一个都不许改。\n"
    "3. 可以调整语序、增删无关的修饰，让句式与真题一致。\n"
    "4. 只输出改写后的题干文本，不要解释。"
)

EXPLAIN_SYSTEM = (
    "你是职业院校（中职）专业课的教研老师。根据题目、答案、以及给定的"
    "知识库依据，写一段解析。\n"
    "要求：\n"
    "1. 只依据给定材料，不许编造事实或引用没有给出的资料。\n"
    "2. 题目已有解析时：保留原结论与原意，只补足推理步骤，不删关键结论。\n"
    "3. 数字、单位、公式必须原样保留。\n"
    "4. 只输出解析正文。"
)

#: 数字 + 单位（含常见的机械/电工单位）。用于「序列不许变」判据。
_NUMBER_RE = re.compile(
    r"\d+(?:\.\d+)?\s*"
    r"(?:mm|cm|dm|km|m|μm|kg|g|mg|t|N|kN|MPa|GPa|Pa|kW|W|V|A|mA|"
    r"Ω|Hz|kHz|r/min|rpm|min|s|h|℃|°|%|HRC|HB|HBS|HV)?"
)

#: 公式/符号片段（希腊字母、运算符号、上下标）。出现次数变了就拒。
_SYMBOL_RE = re.compile(r"[σστφΔαβγθλμπωΩ≤≥≈≠±×÷√∑∫²³°′″]")

#: 保护性判据的失败码（前端 `ingestWarnings` 里有对应文案）
CODE_NUMBER_CHANGED = "AI_REWRITE_NUMBER_CHANGED"
CODE_SYMBOL_CHANGED = "AI_REWRITE_SYMBOL_CHANGED"
CODE_TOO_LONG = "AI_REWRITE_TOO_LONG"
CODE_EMPTY = "AI_REWRITE_EMPTY"
CODE_UNAVAILABLE = "AI_REWRITE_UNAVAILABLE"
CODE_BAD_PAYLOAD = "AI_REWRITE_BAD_PAYLOAD"
#: P0（2026-11-10）：AI 把公式的 TeX 写坏了 —— **拒写**。
#:
#: ★ 这是本项目里少数几个「硬拦」之一，与 `AI_REWRITE_NUMBER_CHANGED` 那种
#:   降级成提醒的**不是一类事**：数字变了可能只是格式规范，而 `$` 不配对
#:   或 `\varphi` 漂在 `$` 外面，存进去必然在导出时印成字面反斜杠，
#:   且老师在预览里看不出异常（`render-service` 是 `throwOnError:false`）。
CODE_TEX_INVALID = "AI_REWRITE_TEX_INVALID"
#: 原文本来就有同样的语法问题（老师手写的半截公式）→ 放行 + 提醒。
#: 用「新引入才拦」的判据，老师不会卡在一个他改不掉的地方。
CODE_TEX_PREEXISTING = "AI_REWRITE_TEX_PREEXISTING"
CODE_NO_KB = "AI_EXPLAIN_NO_KB"
CODE_WEB_UNAVAILABLE = "AI_EXPLAIN_WEB_UNAVAILABLE"
#: G3 新增两档：低置信、解析与答案矛盾。前者「给了但没把握」，
#: 后者「不能用」—— 压成同一条文案会让老师分不清要不要手改。
CODE_EXPLAIN_LOW_CONFIDENCE = "AI_EXPLAIN_LOW_CONFIDENCE"
CODE_EXPLAIN_CONTRADICTS = "AI_EXPLAIN_CONTRADICTS_ANSWER"
CODE_EXPLAIN_SKIPPED = "AI_EXPLAIN_SKIPPED"
#: ★ A1：已有答案时不许覆盖（与建议端 `已有答案，未覆盖` 同一口径）
CODE_ANSWER_EXISTS = "AI_ANSWER_EXISTS"
#: ★ A1：答案与解析都已存在。★ 不复用 `CODE_EXPLAIN_SKIPPED` ——
#:   那个码的界面文案是「已有解析，未覆盖」，而这里的实情是**两样都有**。
#:   一个码两种含义的表现是：老师只看到「已有解析」，以为答案被改了。
CODE_BOTH_EXIST = "AI_ANSWER_EXPLAIN_EXIST"


def protected_sequences(text: str) -> tuple[list[str], list[str]]:
    """抽出 `(数字序列, 符号序列)`，用于「改了就算错」的比较。"""
    numbers = [m.group(0).replace(" ", "") for m in _NUMBER_RE.finditer(text or "")]
    symbols = _SYMBOL_RE.findall(text or "")
    return numbers, symbols


#: 选项正文的键名。★★ 两套形状（V-78）：核对页用 `content_text`，
#: 识别通道给 `text`。合并时**按现有形状写回**，不新增第二套 ——
#: 混用的表现是「选项显示成空白」，而接口 200、不报错。
_OPT_TEXT_KEYS = ("content_text", "text")


def _opt_body(o: Any) -> str:
    """取一条选项的正文（两种键名都认）。"""
    if not isinstance(o, dict):
        return ""
    for k in _OPT_TEXT_KEYS:
        if o.get(k) is not None:
            return str(o.get(k) or "")
    return ""


def options_text(options: Any) -> str:
    """选项列表 → `A. 正文` 逐行文本（**只用于比对与展示**）。

    ★ 不改结构：采纳时走 `merge_option_texts()` 按字母合并，
      不是把这行文本再解析回选项（多行选项会被拆错且不报错）。
    """
    rows: list[str] = []
    for o in options or []:
        if not isinstance(o, dict):
            continue
        label = str(o.get("label") or "").strip().upper()
        body = _opt_body(o).strip()
        if not label and not body:
            continue
        rows.append(f"{label}. {body}".rstrip())
    return "\n".join(rows)


def merge_option_texts(
    current: Any, incoming: Any,
) -> list[dict[str, Any]] | None:
    """把格式规范后的选项按**字母逐条**合并进现有行。返回新列表 / None。

    ★★ 为什么不是整块覆盖：选项行里除正文外还有 `content_html`、
      `is_correct`、图片挂载等键，入库路径（`_validate_options`）要读它们。
      整块替换会让这些键消失 —— 入库时表现为「这题的选项没了图片」，
      而校对页当时看着一切正常。
    ★ 多出来的字母**忽略**（AI 幻觉），少给的字母**保持原样**：
      两个方向都不能静默改题目的选项集合。
    """
    if not isinstance(current, list):
        return None
    by_label: dict[str, str] = {}
    for o in incoming or []:
        if not isinstance(o, dict):
            continue
        lb = str(o.get("label") or "").strip().upper()
        body = str(o.get("text") or o.get("content_text") or "").strip()
        if lb and body:
            by_label[lb] = body
    if not by_label:
        return None

    out: list[dict[str, Any]] = []
    for o in current:
        if not isinstance(o, dict):
            out.append(o)
            continue
        row = dict(o)
        body = by_label.get(str(row.get("label") or "").strip().upper())
        if body is not None:
            key = "content_text" if "content_text" in row else "text"
            row[key] = body
        out.append(row)
    return out


def check_rewrite(before: str, after: str) -> str | None:
    """保护性判据。返回失败码；通过返回 None。

    ★★ 这是**唯一**的判据实现：`polish_stem` / `optimize_explanation` /
      两个 `apply_*` 全部调它。复制一份必然分叉 —— 而分叉的表现是
      「生成时拦住了，采纳时没拦住」，比不拦更糟。
    """
    if not (after or "").strip():
        return CODE_EMPTY
    nums_a, syms_a = protected_sequences(before)
    nums_b, syms_b = protected_sequences(after)
    if nums_a != nums_b:
        return CODE_NUMBER_CHANGED
    if syms_a != syms_b:
        return CODE_SYMBOL_CHANGED
    limit = len(before) * (1 + LENGTH_GROWTH_MAX) + 10
    if len(after) > limit:
        return CODE_TOO_LONG
    return None


def _call(
    *, org_id: int, teacher_id: int | None, task: str, prompt_key: str,
    payload: dict[str, Any], system_prompt: str, business_id: int | None,
) -> dict[str, Any]:
    """走编排层唯一入口（与 `ai_assist._call` 同构，理由见那里的注释）。"""
    try:
        from apps.ai.base import AIRequest
        from apps.ai.masking import sanitize
        from apps.ai.orchestrator import AIOrchestrator, CallContext

        clean, mapping, field_names = sanitize(
            payload, org_id=org_id, persist_mapping=False)
        req = AIRequest(
            task=task,
            prompt_template_key=prompt_key,
            payload=clean,
            org_id=org_id,
            teacher_id=teacher_id,
            output_schema={
                "type": "object",
                "required": ["text"],
                "properties": {"text": {"type": "string"}},
            },
            options={"temperature": 0.3},
        )
        ctx = CallContext(
            org_id=org_id,
            teacher_id=teacher_id,
            business_type="ingest",
            business_id=business_id,
            system_prompt=system_prompt,
            mapping=mapping,
            field_names=field_names,
        )
        res = AIOrchestrator.invoke(req, ctx=ctx)
        if not res.ok:
            schema_bad = str(res.status) == "SCHEMA_INVALID"
            return {
                "ok": False,
                "code": CODE_BAD_PAYLOAD if schema_bad else CODE_UNAVAILABLE,
                "status": res.status,
                "detail": (res.error_message or str(res.status))[:200],
                "call_log_id": res.call_log_id,
            }
        data = res.restored_data(mapping) or res.data or {}
        text = str((data or {}).get("text") or "").strip()
        if not text:
            return {"ok": False, "code": CODE_BAD_PAYLOAD,
                    "status": res.status, "detail": "返回 text 为空",
                    "call_log_id": res.call_log_id}
        return {"ok": True, "text": text, "call_log_id": res.call_log_id,
                "provider": res.provider, "model": res.model,
                "cost_yuan": float(res.cost_yuan or 0)}
    except Exception as exc:  # noqa: BLE001
        logger.warning("导入 AI 改写失败 task=%s：%s", task, exc)
        return {"ok": False, "code": CODE_UNAVAILABLE, "status": "FAILED",
                "detail": f"{type(exc).__name__}: {exc}"[:200],
                "call_log_id": None}


# ══════════════════════════════════════════════════════════════
#  A3 · 题干按真题风格改写
# ══════════════════════════════════════════════════════════════


def style_samples(
    *, org_id: int, course_id: int | None, qtype: str, node_id: int | None,
    limit: int = STYLE_SAMPLE_LIMIT,
) -> tuple[list[dict[str, Any]], str]:
    """取真题题干样本。返回 `(samples, source_kind)`。

    `source_kind` 只有两种：`EXAM`（真的来自 `exam_item`）/ `GENERAL`。

    ★★ 为什么必须区分（A3 的硬要求）：
      库里没有真题样本时，只能按「通用风格」改写 —— 这时界面要**明说是通用**。
      拿自编题冒充「真题风格」，等于把「AI 编的」标成「历年真题的语气」，
      老师会据此判断难度与信度。宁可降级并说明。

    ★ 取样先按知识点就近（`ExamItemNode`），再按题型，最后不限 ——
      三条逐级放宽，每次放宽都在 `source_kind` 里留痕（`detail` 里给理由）。
    """
    from apps.exam.models import ExamItem, ExamItemNode

    base = ExamItem.objects.filter(
        paper__org_id=org_id, stem_text__isnull=False,
    ).exclude(stem_text="")
    if course_id:
        base = base.filter(paper__course_id=course_id)

    picked: list[ExamItem] = []
    if node_id:
        ids = list(
            ExamItemNode.objects.filter(knowledge_node_id=node_id)
            .values_list("item_id", flat=True)[:limit])
        if ids:
            picked = list(base.filter(id__in=ids)[:limit])
    if not picked and qtype:
        picked = list(base.filter(question_type=qtype)[:limit])
    if not picked:
        picked = list(base[:limit])

    samples = [
        {"stem": (it.stem_text or "")[:600],
         "qtype": it.question_type or "",
         "paper": it.paper.title if it.paper_id else ""}
        for it in picked
    ]
    return samples, ("EXAM" if samples else "GENERAL")


def polish_stem(
    *, org_id: int, teacher_id: int | None, item, course_id: int | None = None,
    sub_no: int | None = None,
) -> dict[str, Any]:
    """生成「按真题风格优化后的题干」建议。**不写库**。"""
    raw = _field_view(item, sub_no)
    before = str(raw.get("stem_text") or "").strip()
    if not before:
        return {"ok": False, "code": CODE_EMPTY, "detail": "题干为空"}

    samples, source_kind = style_samples(
        org_id=org_id, course_id=course_id,
        qtype=str(raw.get("qtype") or ""), node_id=raw.get("node_id"),
    )
    payload = {
        "stem_text": before[:4000],
        "question_type": raw.get("qtype") or "",
        "options": [
            {"label": o.get("label"),
             "content_text": o.get("content_text") or ""}
            for o in (raw.get("options") or [])
        ],
        "style_samples": samples,
        "style_source": source_kind,
    }
    res = _call(
        org_id=org_id, teacher_id=teacher_id,
        task=AITask.POLISH_STEM_STYLE,
        prompt_key=PROMPT_KEY_STEM_STYLE, payload=payload,
        system_prompt=STEM_STYLE_SYSTEM, business_id=item.id,
    )
    if not res["ok"]:
        return res

    after = res["text"]
    blocked = check_rewrite(before, after)
    source_ref = {
        "style_source": source_kind,       # EXAM / GENERAL（界面必须标出来）
        "sample_count": len(samples),
        "sample_papers": sorted({s["paper"] for s in samples if s["paper"]}),
        "call_log_id": res.get("call_log_id"),
        "model": res.get("model") or "",
        "blocked": blocked or "",
    }
    return {
        "ok": blocked is None,
        "code": blocked or "",
        "before": before,
        "after": after,
        "source_ref": source_ref,
        # ★ 被拦时也要把 after 带回去：老师能看见 AI 想改成什么，
        #   而「改了数字」这类问题他可以自己判断要不要手改。
        "detail": ("改写改动了数字/符号序列，已拦下" if blocked == CODE_NUMBER_CHANGED
                   else "改写改动了公式符号，已拦下" if blocked == CODE_SYMBOL_CHANGED
                   else "改写后字数增长过多，已拦下" if blocked == CODE_TOO_LONG
                   else ""),
    }


# ══════════════════════════════════════════════════════════════
#  A4 · 解析优化（空 / 非空两种行为）
# ══════════════════════════════════════════════════════════════


def optimize_explanation(
    *, org_id: int, teacher_id: int | None, item, use_web: bool = False,
    sub_no: int | None = None,
) -> dict[str, Any]:
    """生成/优化解析。**不写库**。

    空解析 → 依据「答案 + 知识点关联的知识库条目（+ 联网）」生成；
    有解析 → 同依据优化，保留原意、只补推理。

    ★ `use_web` 默认 False。**能力没接通时必须显式报错**，
      不许「假装查过」—— 关掉联网却写着「据网络资料」是最坏的一种谎言。
    """
    raw = _field_view(item, sub_no)
    stem = str(raw.get("stem_text") or "").strip()
    if not stem:
        return {"ok": False, "code": CODE_EMPTY, "detail": "题干为空"}

    if use_web:
        # ★ 当前部署没有接联网检索。这里显式失败，而不是静默降级成「不联网」——
        #   静默降级会让老师以为「已经查过网了」，而解析里的每条依据都不可信。
        return {
            "ok": False, "code": CODE_WEB_UNAVAILABLE,
            "detail": "这台服务器没有配置联网检索，请关闭「允许联网」后重试",
        }

    node_ids = [int(raw["node_id"])] if raw.get("node_id") else []
    course_id = _course_id_of(item)
    kb, kb_scope = _kb_entries(org_id, node_ids, course_id)
    existing = str(raw.get("explanation") or "").strip()
    mode = "OPTIMIZE" if existing else "CREATE"

    # ★★ G3（2026-11-02）：「生成」只剩一个入口。
    #   原来 CREATE 走的也是 `optimize_explanation` 自己那份 `{text}` schema，
    #   于是全仓有**两份生成实现**（题库侧 `gen_explanation.v1` 带引用/自评，
    #   导入侧只有一个 text 字段）。两份必然分叉，而分叉的表现是
    #   「题库里生成的解析有知识库引用、导入生成的不带」—— 界面上看不出。
    #
    #   ★ 为什么 OPTIMIZE 不一起改：判据不同。优化要求「保留原结论、
    #     数字序列不许变」（`check_rewrite`）；生成要求「按依据写出新解析、
    #     同时给答案」。把两者塞进同一个函数，就会出现「优化时模型给了新
    #     答案」这种越权。
    if mode == "CREATE":
        return generate_explanation_for_item(
            org_id=org_id, teacher_id=teacher_id, item=item)

    payload = {
        "mode": mode,
        "question_type": raw.get("qtype") or "",
        "stem_text": stem[:4000],
        "options": [
            {"label": o.get("label"), "content_text": o.get("content_text") or ""}
            for o in (raw.get("options") or [])
        ],
        "answer_text": _answer_text(raw),
        "existing_explanation": existing[:4000],
        "kb_entries": kb,
        "web_search": False,
    }
    res = _call(
        org_id=org_id, teacher_id=teacher_id,
        task=AITask.OPTIMIZE_EXPLANATION,
        prompt_key=PROMPT_KEY_EXPLAIN, payload=payload,
        system_prompt=EXPLAIN_SYSTEM, business_id=item.id,
    )
    if not res["ok"]:
        return res

    after = res["text"]
    # ★ 有解析时：关键数字序列不许变（补推理可以，改结论不行）
    blocked = check_rewrite(existing, after) if existing else None
    source_ref = {
        "mode": mode,
        "kb_entry_ids": [e["entry_id"] for e in kb],
        "kb_titles": [e["title"] for e in kb],
        # ★ 依据强度：NODE 级 / COURSE 级兜底 / 无依据。界面必须显示。
        "kb_scope": kb_scope,
        "web_search": False,
        "call_log_id": res.get("call_log_id"),
        "model": res.get("model") or "",
        "blocked": blocked or "",
    }
    if mode == "CREATE" and not kb:
        # 空解析 + 没有知识库依据 → 产物仍然给，但**标注依据不足**，
        # 让老师知道这段解析完全来自模型。
        source_ref["kb_entry_ids"] = []
    return {
        "ok": blocked is None,
        "code": blocked or "",
        "before": existing,
        "after": after,
        "source_ref": source_ref,
        "detail": ("优化改动了关键数值，已拦下" if blocked == CODE_NUMBER_CHANGED
                   else "优化改动了公式符号，已拦下" if blocked == CODE_SYMBOL_CHANGED
                   else "优化后字数增长过多，已拦下" if blocked == CODE_TOO_LONG
                   else ""),
    }


def _field_view(item, sub_no: int | None) -> dict[str, Any]:
    """AI 改写的「字段视图」：`sub_no` 为空 = 题本身，否则 = 第 N 个小问。

    ★★ 为什么不另写一套小问 AI 逻辑：
      建议端的空值判定、`check_rewrite` 数字/符号序列保护、知识库依据、
      计费与审计台账全都在下面这几个函数里。复制一份，将来改口径漏一边
      就是「单题拦住了、小问没拦住」——而两者都不报错。
      这里只把**取原文的对象**换掉，其余一行不改。

    ★ 题级上下文（node_id / node_name / course …）保留：小问自己没有
      知识点，检索知识库条目要靠父题挂的那个知识点。
    ★ 小问的解析键是 `explanation_text`（与 stem_text/answer_text 成套），
      兼容早期形状 `explanation`；对外统一叫 `explanation`。
    """
    from apps.common.exceptions import ErrorCode, ZfError

    raw = dict(item.raw_segment or {})
    if sub_no is None:
        return raw
    subs = raw.get("sub_questions") or []
    n = len(subs) if isinstance(subs, list) else 0
    if not isinstance(subs, list) or not (1 <= sub_no <= n):
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"第 {sub_no} 个小问不存在（这道整题共 {n} 问）",
        )
    sub = subs[sub_no - 1] if isinstance(subs[sub_no - 1], dict) else {}
    view = dict(raw)
    view["stem_text"] = sub.get("stem_text") or ""
    view["qtype"] = sub.get("qtype") or ""
    view["options"] = sub.get("options") or []
    view["answer"] = sub.get("answer") if isinstance(
        sub.get("answer"), dict) else {}
    view["explanation"] = (sub.get("explanation_text")
                           or sub.get("explanation") or "")
    # ★ 父题的 answer_raw 是整题派生的空串，不能让小问「已有答案」判定读到
    view.pop("answer_raw", None)
    return view


def _answer_text(raw: dict[str, Any]) -> str:
    """把答案 JSON 摊成一行文本给模型看（保留原写法）。"""
    if raw.get("answer_raw"):
        return str(raw["answer_raw"])[:500]
    a = raw.get("answer")
    if isinstance(a, dict):
        if "text" in a:
            return str(a["text"])[:500]
        if "value" in a:
            v = a["value"]
            return ("".join(v) if isinstance(v, list) else str(v))[:500]
        if "blanks" in a:
            return "；".join(
                "/".join(b.get("accepted") or []) for b in a["blanks"] or []
            )[:500]
    return ""


def _kb_entries(
    org_id: int, node_ids: list[int], course_id: int | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """该题知识点关联的知识库条目（解析的依据）。返回 `(entries, scope)`。

    `scope`：`NODE`（按知识点挂的）/ `COURSE`（只按课程兜底）/ `NONE`。
    ★ 界面必须显示这个口径：`COURSE` 级召回比 `NODE` 级弱得多，
      老师据此决定要不要自己补一句依据（A4）。
    """
    try:
        from apps.knowledge.models import KnowledgeEntry, KnowledgeEntryNode
    except Exception:  # noqa: BLE001
        return [], "NONE"

    def _rows(qs) -> list[dict[str, Any]]:
        return [
            {
                "entry_id": e.id,
                "title": e.title or "",
                # ★ 字段是 `content`（不是 `content_text`）。
                #   写错名字不会报错 —— `getattr(e, "content_text", "")`
                #   会静默返回空串，模型拿到一堆空依据还能写出「有依据」的解析。
                "content": (e.content or "")[:800],
            }
            for e in qs[:KB_ENTRY_LIMIT]
        ]

    if node_ids:
        entry_ids = list(
            KnowledgeEntryNode.objects.filter(node_id__in=node_ids)
            .values_list("entry_id", flat=True)
        )
        if entry_ids:
            rows = _rows(
                KnowledgeEntry.objects.for_org(org_id).filter(id__in=entry_ids)
                .order_by("-updated_at"))
            if rows:
                return rows, "NODE"

    if course_id:
        rows = _rows(
            KnowledgeEntry.objects.for_org(org_id)
            .filter(course_id=course_id).order_by("-updated_at"))
        if rows:
            return rows, "COURSE"
    return [], "NONE"


def _course_id_of(item) -> int | None:
    """从校对项已选的知识点反查课程。

    ★ 复用 `pipeline._course_id_of_item`（**不复制一份**）：课程反查是
      「图进哪个图库 / 样本按哪门课取」的共同前提，两处各写一次必然分叉。
    """
    from apps.ingest.pipeline import _course_id_of_item

    return _course_id_of_item(item)


# ══════════════════════════════════════════════════════════════
#  G3 · 导入前生成解析（同时给答案）
# ══════════════════════════════════════════════════════════════


def _blocked_to_code(blocked: str, *, has_kb: bool) -> tuple[str, str]:
    """`explain_text` 的 `blocked_reason` → `(告警码, 人话说明)`。

    ★ 每一档的**修法不同**，不许压成一条：
      · 依据不足 → 先去挂知识点 / 录知识库
      · 低置信   → 建议保留，请老师核对
      · 空解析   → 模型没给内容，重试
    """
    if blocked == "INSUFFICIENT_EVIDENCE":
        return (CODE_NO_KB if not has_kb else CODE_EXPLAIN_LOW_CONFIDENCE,
                "AI 认为题干信息不足以推导答案" if has_kb
                else "这题没挂知识点，补不了依据")
    if blocked == "LOW_CONFIDENCE":
        return CODE_EXPLAIN_LOW_CONFIDENCE, "解析把握不大，请核对"
    return CODE_BAD_PAYLOAD, "AI 返回的解析为空"


def _status_to_code(status: str) -> tuple[str, str]:
    """编排层失败状态 → `(告警码, 说明)`（与 `pipeline._explain_failure` 同口径）。"""
    s = (status or "").upper()
    if s in ("SCHEMA_INVALID", "BAD_PAYLOAD"):
        return CODE_BAD_PAYLOAD, "AI 返回格式异常"
    return CODE_UNAVAILABLE, f"AI 未接通（{status or 'FAILED'}）"


def generate_explanation_for_item(
    *, org_id: int, teacher_id: int | None, item,
) -> dict[str, Any]:
    """给**导入中的题**生成解析，同时拿答案。一次请求两件事。

    ★★ 为什么必须走 `explain_service.explain_text`（唯一生成入口）：
      导入前只有 `IngestItem`，没有 `Question`；而 `explain_text` 正是
      「纯文本入参」的那一层。这里**只做参数搬运与落位**，不写提示词、
      不写 schema —— 复制一份生成必然与题库侧分叉。

    ★ 落位口径（判据 4/5/6）：
      · 原解析为空 → 写进 `raw_segment.explanation` + `explanation_source=AI`
      · 原解析非空 → **一个字都不动**，返回 `AI_EXPLAIN_SKIPPED`
      · 原答案为空 → 写进 `raw_segment.answer/answer_raw` + `answer_source=AI`
        + 告警「AI 答案，请核对」
      · 原答案非空 → **逐字不改**，只在建议里标「检测到已有答案，未覆盖」

    ★ 不直接算「成功」：`explain_text` 失败不抛异常，正常返回
      `status != SUCCESS` 或 `blocked_reason`。按 status 分支，
      否则就是「计数在动、字段为空」。
    """
    from apps.ingest.pipeline import _parse_answer
    from apps.questionbank.explain_service import explain_text

    raw = dict(item.raw_segment or {})
    stem = str(raw.get("stem_text") or "").strip()
    if not stem:
        return {"ok": False, "code": CODE_EMPTY, "detail": "题干为空"}

    existing_explanation = str(raw.get("explanation") or "").strip()
    existing_answer = _answer_text(raw).strip()

    node_ids = [int(raw["node_id"])] if raw.get("node_id") else []
    node_names = ([str(raw["node_name"])] if raw.get("node_name") else [])

    opts = [
        {"label": o.get("label"),
         "content_text": o.get("content_text") or o.get("content") or ""}
        for o in (raw.get("options") or [])
    ]

    try:
        res = explain_text(
            org_id=org_id, stem=stem, options=opts,
            answer=existing_answer,
            node_ids=node_ids, node_names=node_names,
            question_type=str(raw.get("qtype") or ""),
            operator_id=teacher_id,
            business_type="ingest", business_id=item.id,
            want_answer=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("导入生成解析失败 item=%s：%s", item.id, exc)
        return {"ok": False, "code": CODE_UNAVAILABLE,
                "detail": f"{type(exc).__name__}: {exc}"[:200]}

    status = str(res.get("status") or "")
    if status != "SUCCESS":
        code, detail = _status_to_code(status)
        return {"ok": False, "code": code, "detail": detail,
                "call_log_id": res.get("call_log_id")}

    blocked = str(res.get("blocked_reason") or "")
    if blocked == "ANSWER_CONFLICT":
        # ★ 判据 7：两条都不写进去。答案是 A、解析说「故选 B」，
        #   写进去就是一道「看起来正常但对不上」的题。
        return {"ok": False, "code": CODE_EXPLAIN_CONTRADICTS,
                "detail": res.get("answer_conflict") or "解析与答案矛盾",
                "call_log_id": res.get("call_log_id")}
    if blocked:
        code, detail = _blocked_to_code(
            blocked, has_kb=bool(res.get("kb_entry_ids")))
        return {"ok": False, "code": code, "detail": detail,
                "call_log_id": res.get("call_log_id")}

    explanation = str(res.get("explanation") or "").strip()
    ai_answer = str(res.get("answer") or "").strip()
    # ★ 与 `suggest_answer` 同一口径：按**实际召回的条目**算强度，
    #   不是按「挂没挂知识点」。挂了但 0 条 = NONE（全部来自模型）。
    _kb_ids = [x for x in (res.get("kb_entry_ids") or []) if x]
    source_ref = {
        "kb_entry_ids": _kb_ids,
        "kb_titles": res.get("kb_titles") or [],
        "kb_scope": "NODE" if (node_ids and _kb_ids) else (
            "COURSE" if _kb_ids else "NONE"),
        "web_search": False,
        "call_log_id": res.get("call_log_id"),
        "model": res.get("model") or "",
        "confidence": res.get("confidence"),
        "grounded": bool(res.get("grounded")),
        "blocked": "",
    }

    sug = dict(raw.get("ai_suggestions") or {})
    wrote_explanation = False
    wrote_answer = False

    if not existing_explanation:
        raw["explanation"] = explanation
        raw["explanation_source"] = "AI"
        wrote_explanation = True
        sug["explanation"] = {
            "before": "", "after": explanation,
            "source_ref": source_ref, "blocked": "",
        }

    if ai_answer and not existing_answer:
        parsed, warns = _parse_answer(str(raw.get("qtype") or ""), ai_answer)
        if parsed is not None:
            raw["answer"] = parsed
            raw["answer_raw"] = ai_answer
            raw["answer_source"] = "AI"
            wrote_answer = True
            _warn(raw, "AI_SUGGESTED_ANSWER",
                  f"answer={ai_answer} confidence="
                  f"{float(res.get('confidence') or 0):.2f}")
            sug["answer"] = {
                "before": "", "after": ai_answer,
                "source_ref": source_ref, "blocked": "",
                "low_confidence": float(res.get("confidence") or 0) < 0.8,
            }
        else:
            # 模型给的答案形态解析不出来（比如选择题回了「A 选项」）
            # → 不写，也不静默：记一条可读告警
            for w in warns:
                if w and w != "ANSWER_MISSING":
                    _warn(raw, w, ai_answer[:60])
    elif ai_answer and existing_answer:
        # ★ 判据 5：已有答案逐字不改，只标「未覆盖」
        sug["answer"] = {
            "before": existing_answer, "after": "",
            "source_ref": source_ref,
            "blocked": "已有答案，未覆盖",
        }

    if not wrote_explanation and not wrote_answer:
        return {"ok": False, "code": CODE_EXPLAIN_SKIPPED,
                "detail": "已有解析与答案，未覆盖",
                "call_log_id": res.get("call_log_id")}

    raw["ai_suggestions"] = sug
    item.raw_segment = raw
    item.save(update_fields=["raw_segment"])
    return {
        "ok": True, "code": "",
        "before": existing_explanation, "after": explanation,
        "answer": ai_answer,
        "answer_filled": wrote_answer,
        "explanation_filled": wrote_explanation,
        "source_ref": source_ref,
        "call_log_id": res.get("call_log_id"),
        "detail": "",
    }


def _warn(raw: dict[str, Any], code: str, detail: str) -> None:
    """写一条人可读告警（`CODE: 诊断信息`，去重）。"""
    line = f"{code}: {detail}" if detail else code
    warns = list(raw.get("warnings") or [])
    if not any(str(w).split(":")[0].strip() == code for w in warns):
        warns.append(line)
    raw["warnings"] = warns


def explain_items(
    *, org_id: int, teacher_id: int | None, items,
) -> dict[str, Any]:
    """批量为导入中的题生成解析（识别阶段）。

    ★ 逐题跑、逐题记结果：**单题失败不中断整批**。一份 40 题的卷子里
      有两三道「题干信息不足」，不该让剩下 38 道都不生成。
    ★ 计数按 `code` 分档，不合并成一个 `failed` —— 老师要知道
      是「余额没了」（充值）还是「没挂知识点」（去挂）还是「模型挂了」。
    """
    done = 0
    skipped = 0
    codes: dict[str, int] = {}
    answer_filled = 0
    for it in items:
        try:
            res = generate_explanation_for_item(
                org_id=org_id, teacher_id=teacher_id, item=it)
        except Exception as exc:  # noqa: BLE001
            logger.warning("导入生成解析异常 item=%s: %s", it.id, exc)
            codes[CODE_UNAVAILABLE] = codes.get(CODE_UNAVAILABLE, 0) + 1
            continue
        if res.get("ok"):
            done += 1
            if res.get("answer_filled"):
                answer_filled += 1
            continue
        if res.get("code") == CODE_EXPLAIN_SKIPPED:
            skipped += 1
            continue
        code = str(res.get("code") or CODE_UNAVAILABLE)
        codes[code] = codes.get(code, 0) + 1
        # ★ 告警落到题上：老师在校对页要能看见「这题为什么没有解析」
        raw = dict(it.raw_segment or {})
        detail = str(res.get("detail") or "")[:200]
        if code == CODE_EXPLAIN_CONTRADICTS:
            _warn(raw, "AI_EXPLAIN_CONTRADICTS_ANSWER", detail)
        elif code == CODE_NO_KB:
            _warn(raw, "AI_EXPLAIN_NO_KB", detail)
        elif code == CODE_EXPLAIN_LOW_CONFIDENCE:
            _warn(raw, "AI_EXPLAIN_LOW_CONFIDENCE", detail)
        else:
            _warn(raw, "AI_EXPLAIN_UNAVAILABLE", detail)
        it.raw_segment = raw
        it.save(update_fields=["raw_segment"])
    return {
        "checked": True,
        "total": len(items),
        "done": done,
        "skipped": skipped,
        "answer_filled": answer_filled,
        "codes": codes,
    }


# ══════════════════════════════════════════════════════════════
#  采纳（唯一写入口）
# ══════════════════════════════════════════════════════════════


def suggest_answer(
    *, org_id: int, teacher_id: int | None, item,
    sub_no: int | None = None,
) -> dict[str, Any]:
    """A1（2026-11-03）· **一次请求**同时产出答案与解析的**建议**。

    ## 为什么是「一次请求」

    「AI 生成答案」与「AI 生成解析」问的是同一件事（这道题为什么选它），
    模型也是同一次调用里一起给的（`explain_text(want_answer=True)`）。
    拆成两次请求：
      · 成本与延迟翻倍；
      · 更要命的是**两次结果可能自相矛盾** —— 第一次说选 A，
        第二次的解析写「故选 B」。分开生成时没有任何一道闸门能发现它，
        因为两边各自看自己那一份都是自洽的。

    ## 为什么**不写库**（与 `generate_explanation_for_item` 的分工）

    `generate_explanation_for_item` 是**上传后自动补全**那条路（G3），
    它直接写 `raw_segment` —— 那是「老师勾了 AI、等它填」的语义。

    本函数是**老师在校对页点按钮**，语义是「给我看看、我来定」。
    ★ 直接写库会让「命题规范的 ground truth」变成「AI 写过的东西」，
      而且改错了在界面上看不出来（字段里多了一个值，没有 before 可比对）。
    所以这里只返回 `before/after`，落库只走 `apply_suggestion()`。

    ## 落位口径（与 `generate_explanation_for_item` **逐条对齐**）

      · 原答案为空 → 给建议，低置信要显式标出来；
      · 原答案非空 → `after=""` + `blocked="已有答案，未覆盖"`（逐字不改）；
      · 答案与解析**自相矛盾** → 整条 `ok=false`、两条都不给
        （写进去就是一道「看起来正常但对不上」的题）。
    """
    from apps.ingest.pipeline import _parse_answer
    from apps.questionbank.explain_service import explain_text

    raw = _field_view(item, sub_no)
    stem = str(raw.get("stem_text") or "").strip()
    if not stem:
        return {"ok": False, "code": CODE_EMPTY, "detail": "题干为空",
                "answer": None, "explanation": None, "source_ref": {}}

    existing_explanation = str(raw.get("explanation") or "").strip()
    existing_answer = _answer_text(raw).strip()

    node_ids = [int(raw["node_id"])] if raw.get("node_id") else []
    node_names = [str(raw["node_name"])] if raw.get("node_name") else []
    opts = [
        {"label": o.get("label"),
         "content_text": o.get("content_text") or o.get("content") or ""}
        for o in (raw.get("options") or [])
    ]

    try:
        res = explain_text(
            org_id=org_id, stem=stem, options=opts,
            answer=existing_answer,
            node_ids=node_ids, node_names=node_names,
            question_type=str(raw.get("qtype") or ""),
            operator_id=teacher_id,
            business_type="ingest", business_id=item.id,
            want_answer=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("AI 生成答案失败 item=%s：%s", item.id, exc)
        return {"ok": False, "code": CODE_UNAVAILABLE,
                "detail": f"{type(exc).__name__}: {exc}"[:200],
                "answer": None, "explanation": None, "source_ref": {}}

    # ★★ 依据强度必须按**实际用上的条目**算，不能按「题挂没挂知识点」算。
    #   挂了知识点但一条知识库都没召回时，`node_ids` 非空照样写 NODE ——
    #   界面就会说「依据：该知识点的知识库条目 0 条」，看着像有依据。
    #   这是「静默降级」族：条件不满足时给了一个看起来正常的结论。
    kb_ids = [x for x in (res.get("kb_entry_ids") or []) if x]
    kb_scope = "NODE" if (node_ids and kb_ids) else (
        "COURSE" if kb_ids else "NONE")
    source_ref = {
        "kb_entry_ids": kb_ids,
        "kb_titles": res.get("kb_titles") or [],
        "kb_scope": kb_scope,
        "web_search": False,
        "call_log_id": res.get("call_log_id"),
        "model": res.get("model") or "",
        "confidence": res.get("confidence"),
        "grounded": bool(res.get("grounded")),
        "blocked": "",
    }

    status = str(res.get("status") or "")
    if status != "SUCCESS":
        code, detail = _status_to_code(status)
        return {"ok": False, "code": code, "detail": detail,
                "source_ref": source_ref, "answer": None,
                "explanation": None}

    blocked = str(res.get("blocked_reason") or "")
    if blocked == "ANSWER_CONFLICT":
        # ★ 矛盾：两条都不给。给任何一条都是「看起来正常但对不上」。
        return {
            "ok": False, "code": CODE_EXPLAIN_CONTRADICTS,
            "detail": res.get("answer_conflict") or "答案与解析自相矛盾",
            "source_ref": source_ref, "answer": None, "explanation": None,
        }
    if blocked:
        code, detail = _blocked_to_code(
            blocked, has_kb=bool(res.get("kb_entry_ids")))
        return {"ok": False, "code": code, "detail": detail,
                "source_ref": source_ref, "answer": None,
                "explanation": None}

    ai_answer = str(res.get("answer") or "").strip()
    explanation = str(res.get("explanation") or "").strip()
    conf = float(res.get("confidence") or 0)
    low = conf < 0.8

    # ── 答案建议 ──
    if existing_answer:
        # ★ 判据：原答案非空 → **一个字都不许改**
        answer_sug = {
            "before": existing_answer, "after": "",
            "blocked": "已有答案，未覆盖", "low_confidence": False,
        }
    elif ai_answer:
        parsed, warns = _parse_answer(str(raw.get("qtype") or ""), ai_answer)
        if parsed is None:
            # 模型给的答案形态解析不出来（选择题回了「A 选项」这种）
            # → 不给建议，也不静默：把解析不出来的原因说清楚。
            return {
                "ok": False, "code": CODE_BAD_PAYLOAD,
                "detail": "；".join(w for w in warns if w) or "答案形态无法解析",
                "source_ref": source_ref, "answer": {"before": "", "after": "",
                                                     "blocked": "", "low_confidence": low},
                "explanation": None,
            }
        answer_sug = {"before": "", "after": ai_answer, "blocked": "",
                      "low_confidence": low}
    else:
        answer_sug = {"before": "", "after": "",
                      "blocked": "模型没有给出答案", "low_confidence": False}

    # ── 解析建议 ──
    if existing_explanation:
        explanation_sug = {"before": existing_explanation, "after": "",
                           "blocked": "已有解析，未覆盖", "low_confidence": False}
    elif explanation:
        explanation_sug = {"before": "", "after": explanation, "blocked": "",
                           "low_confidence": low}
    else:
        explanation_sug = {"before": "", "after": "",
                           "blocked": "模型没有给出解析", "low_confidence": False}

    if not answer_sug["after"] and not explanation_sug["after"]:
        # ★★ 两样都有 → 用**专属**码，不复用 `AI_EXPLAIN_SKIPPED`
        #   （那个码的文案只提解析，会让老师以为答案被改了）。
        return {"ok": False, "code": CODE_BOTH_EXIST,
                "detail": "答案与解析都已存在，未覆盖",
                "source_ref": source_ref,
                "answer": answer_sug, "explanation": explanation_sug}

    return {
        "ok": True, "code": "", "detail": "",
        "answer": answer_sug, "explanation": explanation_sug,
        "source_ref": source_ref,
        # ★ 供界面直接说「依据 N 条知识库 / 用了联网 / 真题样本」
        "answer_filled": bool(answer_sug["after"]),
        "explanation_filled": bool(explanation_sug["after"]),
    }


def apply_suggestion(
    *, item, kind: str, text: str, user, source_ref: dict[str, Any] | None = None,
    sub_no: int | None = None, options: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """把建议写进 `raw_segment`。**只在这里写**。

    ★ 采纳时**再跑一次** `check_rewrite`：不相信前端回传的文本
      （它可能被手工编辑过）。两道闸门用同一个函数，见 `check_rewrite`。
    ★ 采纳后状态标 `EDITED`：AI 改过的题同样不许被「重框」静默覆盖
      （与 V-101 的手动切题口径一致）。
    ★ `sub_no` 给定时写的是**第 N 个小问**，不是父题：
      `view` 负责提供被改写的原文（判据口径与单题完全一致），
      `raw` 才是真正写回的对象。改完必须走 `derive_multi_answer()`
      重派生父题答案 —— 否则「小问答案变了、列表还显示旧答案」，
      而且不抛异常。

    ★★ 2026-11-10 需求 2 的两处新增：

      · `kind="options"`：把「格式规范后的选项」按**字母逐条合并**进现有
        选项行。不新增、不删除、不重排 —— AI 少给一个字母就保持原样，
        多给一个字母就忽略并留痕。选项不是纯文本字段，整块覆盖会让
        「图片选项」「正确项标记」这些键一起消失，而入库路径还要读它们。
      · `kind="answer"` 在**已有答案**时放行：但只当 `source_ref.format_only`
        为真（= 这条建议是格式规范，不是重新作答）。这是原来那条
        「已有答案一个字都不许改」的唯一例外 —— 用户明确要求格式可以优化，
        而采纳永远是老师点的，且有异常提醒。
    """
    from apps.ingest.models import IngestItemStatus
    from apps.ingest.pipeline import derive_multi_answer

    raw = dict(item.raw_segment or {})
    view = _field_view(item, sub_no)   # 同时校验 sub_no 是否越界
    subs: list[dict[str, Any]] = []
    target = raw
    if sub_no is not None:
        subs = list(raw.get("sub_questions") or [])
        target = dict(subs[sub_no - 1] or {})

    if kind == "stem":
        before = str(view.get("stem_text") or "")
        blocked = check_rewrite(before, text)
        if blocked:
            return {"ok": False, "code": blocked}
        target["stem_text"] = text
    elif kind == "explanation":
        from apps.questionbank.explain_service import clean_explanation_markdown

        text = clean_explanation_markdown(text)
        before = str(view.get("explanation") or "")
        blocked = check_rewrite(before, text) if before else (
            CODE_EMPTY if not text.strip() else None)
        if blocked:
            return {"ok": False, "code": blocked}
        if sub_no is not None:
            target["explanation_text"] = text
        else:
            target["explanation"] = text
    elif kind == "options":
        before = options_text(view.get("options") or [])
        merged = merge_option_texts(view.get("options") or [], options or [])
        if merged is None:
            return {"ok": False, "code": CODE_BAD_PAYLOAD}
        target["options"] = merged
        got = options_text(merged)
        # ★ 不跑 `check_rewrite`：它守的是「改写不许动数值」，而格式化
        #   恰恰在动写法（`80 mm` 与 `80mm` 的符号序列本来就不同）。
        #   异常已经由建议端逐条列进 `warnings`，这里不让它二次拦人。
        text = got
    elif kind == "answer":
        # ★★ A1：答案不走 `check_rewrite`。
        #   那条闸门是「数字/符号序列不许变」，管的是**改写**；
        #   而答案为空时是**填空**，拿原文（空串）去比会直接判成
        #   「数字变了」——一条都没填进去，界面还显示「已拦截」。
        before = _answer_text(view).strip()
        format_only = bool((source_ref or {}).get("format_only"))
        if before and not format_only:
            # ★ 与建议端同一口径：已有答案**不许重新作答**。
            #   例外只有格式规范（`format_only`），见函数头注释。
            return {"ok": False, "code": CODE_ANSWER_EXISTS}
        from apps.ingest.pipeline import _parse_answer

        parsed, _warns = _parse_answer(str(view.get("qtype") or ""), text)
        if parsed is None:
            return {"ok": False, "code": CODE_BAD_PAYLOAD}
        target["answer"] = parsed
        target["answer_raw"] = text
        # ★ 已有答案后，立即清理顶层残留的 ANSWER_MISSING 告警，避免「填了还提示未填写」
        if raw.get("warnings"):
            raw["warnings"] = [
                w for w in raw["warnings"]
                if not str(w).startswith("ANSWER_MISSING")
            ]
        # ★ 格式规范不改「答案是谁给的」：原来标着 `ANSWER_FILE` 的，
        #   规范完还是那份答案册来的。只有从无到有才算 AI 给的。
        if not format_only:
            target["answer_source"] = "AI"
        if sub_no is not None:
            # 让 derive_multi_answer() 按新答案重算，别留旧的展示文本
            target.pop("answer_text", None)
        if not format_only:
            _warn(raw, "AI_SUGGESTED_ANSWER", f"answer={text}")
    else:
        return {"ok": False, "code": "AI_APPLY_UNKNOWN_FIELD"}

    # ── P0 公式语法闸门（2026-11-10）──
    #
    # ★★ 为什么在写入口拦、在预览端只提醒：
    #   预览端看到坏 TeX 还能让老师改；一旦存进 `raw_segment`，它会被
    #   `export._figure_payload` 一路带到 PDF，印出字面反斜杠，而
    #   `render-service` 是 `throwOnError:false` —— **不会报错**。
    #
    # ★ 只拦「AI 新引入的」：原文本来就有同样的问题时放行 + 提醒。
    #   判据用「判据码序列是否变化」而不是「有没有问题」—— 否则老师手写的
    #   半截公式会让每一条建议都采纳不了，而他改了也没用（AI 改不动那个）。
    from apps.ingest import formula_gate

    bad = formula_gate.check(text)
    if bad:
        before_codes = [it["code"] for it in formula_gate.check(before)]
        if [it["code"] for it in bad] != before_codes:
            return {"ok": False, "code": CODE_TEX_INVALID,
                    "detail": bad[0]["detail"]}
        _warn(raw, CODE_TEX_PREEXISTING, bad[0]["detail"])

    if sub_no is not None:
        subs[sub_no - 1] = target
        subs, derived = derive_multi_answer(subs)
        raw["sub_questions"] = subs
        raw["answer"] = derived
        raw["answer_raw"] = ""

    ledger = dict(raw.get("ai_applied") or {})
    key = f"{kind}:sub{sub_no}" if sub_no is not None else kind
    ledger[key] = {
        "before": before[:4000],
        "after": text[:4000],
        "by": getattr(user, "id", None),
        "sub_no": sub_no,
        "source_ref": source_ref or {},
    }
    raw["ai_applied"] = ledger
    item.raw_segment = raw
    if item.status == IngestItemStatus.PENDING:
        item.status = IngestItemStatus.EDITED
    item.reviewed_by = user
    item.save(update_fields=["raw_segment", "status", "reviewed_by"])
    return {"ok": True, "code": "", "raw_segment": raw}


# ══════════════════════════════════════════════════════════════
#  需求 2（2026-11-10）· 选项 / 答案的格式规范
# ══════════════════════════════════════════════════════════════

PROMPT_KEY_FORMAT = "jxzc.secondary_vocational.format_fields"

#: 格式规范的异常提醒码（**只提醒，不拦采纳**）。
#:
#: ★★ 与 `AI_REWRITE_*` 分开的根本原因：那一族的文案是「未采纳」
#:   —— 它对应的是**硬拦**。同一个码在两处出现会让老师看到
#:   「改动了数值，未采纳」，而这次它其实**采纳了**。
CODE_FORMAT_NUMBER = "FORMAT_NUMBER_CHANGED"
CODE_FORMAT_SYMBOL = "FORMAT_SYMBOL_CHANGED"
CODE_FORMAT_OPTIONS_LOST = "FORMAT_OPTIONS_LOST"
CODE_FORMAT_ANSWER = "FORMAT_ANSWER_CHANGED"


def format_fields(
    *, org_id: int, teacher_id: int | None, item, course_id: int | None = None,
    sub_no: int | None = None,
) -> dict[str, Any]:
    """选项与答案的**格式**规范建议（不写库、不强制阻拦）。

    返回 `{ok, code, detail, options:{before,after,items}, answer:{before,after},
    warnings:[...], source_ref}`。

    ## 与 `polish_stem_style` / `proofread_ocr` 的分工

      · `polish_stem_style` 改的是**句式**（内容可能动），本函数一个字都不改；
      · `proofread_ocr` 改的是**错字**（末/未），本函数不动字的对错，
        只统一写法（标点、空格、单位、公式的 TeX 写法）。

    ## ★★ 为什么异常只提醒、不拦

      判据（`check_rewrite`）是「数字/符号**序列**变了就当改写」。而格式
      规范化必然在动这些符号：`80mm` → `80 mm`、`φ` → `$\\varphi$`、
      `AB` → `A、B`。拿它当闸门，格式规范永远无法被采纳，老师只会觉得
      「AI 点了没反应」。

      所以这里改成：**照常给建议，把「可能改错的地方」逐条列出来**，
      由老师在弹窗里看差异、点采纳。拦截权保留在唯一的写入口
      （`apply_suggestion`），它只拦「答案解析不出来」这类**存不进去**的情况。
    """
    from apps.ingest import ai_assist
    from apps.ai.prompt_baseline import FORMAT_FIELDS

    view = _field_view(item, sub_no)
    raw_opts = view.get("options") or []
    before_opts = options_text(raw_opts)
    before_answer = _answer_text(view).strip()
    if not before_opts and not before_answer:
        return {"ok": False, "code": CODE_EMPTY,
                "detail": "没有选项与答案可供规范", "warnings": []}

    payload = {
        # ★ 模板里有 `{{course_name}}`：不给这个键，模板体检会判「变量缺失」
        #   并整条回退到硬编码兜底。校对页这一层拿不到课程名（要反查知识点
        #   才到课程），所以给空串 —— 模板里已写明「为空时按本课程理解」。
        "course_name": "",
        "qtype": str(view.get("qtype") or ""),
        "options": [
            {"label": str(o.get("label") or ""), "text": _opt_body(o)}
            for o in raw_opts if isinstance(o, dict)
        ],
        "answer": before_answer,
    }
    res = ai_assist._call(  # noqa: SLF001 - 与其它 ingest 场景共用同一条包装
        org_id=org_id,
        teacher_id=teacher_id,
        task=AITask.FORMAT_FIELDS.value,
        prompt_key=PROMPT_KEY_FORMAT,
        payload=payload,
        schema=FORMAT_FIELDS["output_schema"],
        system_prompt=FORMAT_FIELDS["system_prompt"],
        business_id=getattr(item, "id", None),
    )
    if not res.get("ok"):
        return {
            "ok": False, "code": CODE_UNAVAILABLE,
            "detail": str(res.get("error") or res.get("status") or "")[:200],
            "warnings": [],
        }

    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    after_items = [
        {"label": str(o.get("label") or "").strip().upper(),
         "text": str(o.get("text") or "").strip()}
        for o in (data.get("options") or []) if isinstance(o, dict)
    ]
    after_items = [o for o in after_items if o["label"] and o["text"]]
    after_opts = "\n".join(
        f"{o['label']}. {o['text']}" for o in after_items)
    after_answer = str(data.get("answer") or "").strip()

    warnings: list[str] = []
    # ★ 模型自己说的「哪没改、为什么」原样带回去（它是唯一知道的人）
    for w in (data.get("warnings") or []):
        text = str(w or "").strip()
        if text:
            warnings.append(f"FORMAT_MODEL_NOTE: {text[:160]}")

    blocked = check_rewrite(before_opts, after_opts) if after_opts else None
    if blocked == CODE_NUMBER_CHANGED:
        warnings.append(f"{CODE_FORMAT_NUMBER}: 选项里的数值写法变了，请核对")
    elif blocked == CODE_SYMBOL_CHANGED:
        warnings.append(f"{CODE_FORMAT_SYMBOL}: 选项里的公式符号变了，请核对")
    if after_items and len(after_items) < len([o for o in raw_opts
                                               if isinstance(o, dict)]):
        warnings.append(
            f"{CODE_FORMAT_OPTIONS_LOST}: "
            f"AI 只回了 {len(after_items)} 个选项，其余保持原样")
    if before_answer and after_answer and before_answer != after_answer:
        warnings.append(f"{CODE_FORMAT_ANSWER}: 答案写法已变化，请核对是否同一个答案")

    return {
        "ok": True,
        "code": "",
        "detail": "",
        "options": {
            "before": before_opts,
            "after": after_opts,
            "items": after_items,
        },
        "answer": {"before": before_answer, "after": after_answer},
        "warnings": warnings,
        "source_ref": {
            "call_log_id": res.get("call_log_id"),
            "model": res.get("model") or "",
            "prompt_source": res.get("prompt_source"),
            # ★ 标记「这条建议是格式规范」：写入口据它放行「已有答案」的采纳。
            "format_only": True,
        },
    }


# ══════════════════════════════════════════════════════════════
#  5.3（2026-11-10）· 三合一：「AI 优化」一次编排三段建议
# ══════════════════════════════════════════════════════════════

#: 计费单元（**不是字段**）。见 `optimize_item` 的 docstring。
UNIT_STEM = "stem"
UNIT_ANSWER_PAIR = "answer_pair"
UNIT_EXPLAIN = "explanation"
#: ★ 需求 2：选项 + 答案的格式规范（一次调用覆盖两段，所以是一个单元）
UNIT_FORMAT = "format_fields"

#: 段名（= `apply_suggestion(kind=…)` 的取值域，一个不多一个不少）
SEG_STEM = "stem"
SEG_ANSWER = "answer"
SEG_EXPLAIN = "explanation"
#: ★ 需求 2（2026-11-10）：选项段的 `kind="options"`。
#:   前端按固定顺序渲染，位置在「题干」之后、「答案」之前 ——
#:   与卷面上的阅读顺序一致，老师逐段比对时不会来回跳。
SEG_OPTIONS = "options"

#: 单元 → 预检用的动作名（`bulk._TASK_OF` 的键）。
#: ★ 只有这一张表：组合端点自己不许再算一遍单价。
_UNIT_ACTION: dict[str, str] = {
    UNIT_STEM: "stem_style",
    UNIT_ANSWER_PAIR: "answer_gen",
    UNIT_EXPLAIN: "explanation",
    UNIT_FORMAT: "field_format",
}


def _new_segment(field: str, before: str = "") -> dict[str, Any]:
    """一段建议的初始形状：`SKIPPED` = 「还没轮到 / 不该跑」。

    ★ 不给 `None`：前端按固定顺序 `v-for` 渲染三段，缺一段就会出现
      「弹窗只有两段，而没人知道第三段去哪了」——静默缺项是最难发现的一类。
    """
    return {
        "field": field,
        "status": "SKIPPED",     # SUGGESTED / BLOCKED / SAME / FAILED / SKIPPED
        "before": before,
        "after": "",
        "code": "",
        "detail": "",
        "source_ref": {},
        "low_confidence": False,
        "skip_reason": "",
        # ★ 需求 2：异常**提醒**（`["CODE: 说明", ...]`）。★ 不是 `skip_reason`：
        #   那一位表示「这段没跑」，而这一段跑了、只是有几处要老师看一眼。
        #   两者混用会让「有提醒」看起来像「没结果」。
        "warnings": [],
        # ★ 选项段专用：结构化的 `[{label, text}]`，采纳时按字母合并。
        #   文本 `after` 只用于比对与展示 —— 从拼好的文本再解析回选项，
        #   多行选项会被拆错且不报错。
        "after_options": [],
    }


def _fill_rewrite_segment(seg: dict[str, Any], res: dict[str, Any]) -> None:
    """把 `polish_stem` / `optimize_explanation` 的返回填进一段。"""
    seg["before"] = str(res.get("before") or seg["before"] or "")
    seg["after"] = str(res.get("after") or "")
    seg["source_ref"] = res.get("source_ref") or {}
    seg["code"] = str(res.get("code") or "")
    seg["detail"] = str(res.get("detail") or "")
    if not seg["after"]:
        # 没有 after：要么这一次没跑成、要么模型认为没必要改。
        # 两种都不能采纳，但**原因不同**，界面上要分开说。
        seg["status"] = "FAILED" if not res.get("ok") else "SAME"
        seg["skip_reason"] = seg["detail"] or "模型没有给出可替换的内容"
        return
    if not res.get("ok"):
        # ★ 被保护性判据拦下时 `after` 仍要带回去：老师要能看见
        #   「AI 想把 45 钢改成 46 钢」，只回一句「已拦截」等于让他猜。
        seg["status"] = "BLOCKED"
        seg["detail"] = seg["detail"] or "改动被拦下，不能直接采纳"
        return
    seg["status"] = (
        "SAME" if seg["after"].strip() == (seg["before"] or "").strip()
        else "SUGGESTED")


def _fill_format_segments(
    segs: dict[str, dict[str, Any]], res: dict[str, Any], *,
    need_options: bool, need_answer_format: bool,
) -> None:
    """把 `format_fields()` 的返回填进「选项」「答案（格式）」两段。

    ★★ 与 `_fill_rewrite_segment` 的关键差别：**没有 BLOCKED 这个状态**。
      格式规范必然在动「数字/符号的写法」，拿 `check_rewrite` 当闸门会让它
      永远采纳不了。异常改成 `warnings`，状态照常 `SUGGESTED`。
    """
    opts = res.get("options") or {}
    ans = res.get("answer") or {}
    src = res.get("source_ref") or {}
    warnings = list(res.get("warnings") or [])
    ok = bool(res.get("ok"))
    code = str(res.get("code") or "")
    detail = str(res.get("detail") or "")

    def fill(seg: dict[str, Any], before: str, after: str) -> None:
        seg["before"] = before
        seg["after"] = after
        seg["source_ref"] = src
        seg["code"] = "" if ok else code
        seg["detail"] = "" if ok else detail
        seg["warnings"] = warnings
        if not ok:
            seg["status"] = "FAILED"
            seg["skip_reason"] = detail or "格式规范没跑成"
            return
        # ★ 跑成了就把「已有答案，只做格式规范」那句清掉：它本来是
        #   「这一段没跑」的说明，留着会让界面在**有建议**的段上
        #   同时显示一条「未覆盖」，两种口径打架。
        seg["skip_reason"] = ""
        seg["status"] = (
            "SUGGESTED" if after.strip() != before.strip() else "SAME")

    if need_options:
        seg = segs[SEG_OPTIONS]
        fill(seg, str(opts.get("before") or seg["before"] or ""),
             str(opts.get("after") or ""))
        # ★ 结构化结果只在这一段有效；`SAME` 时也留着 —— 老师可能想
        #   「看着没变，但采纳一次把空格统一了」，界面按 status 决定给不给按钮。
        seg["after_options"] = list(opts.get("items") or [])

    if need_answer_format:
        seg = segs[SEG_ANSWER]
        fill(seg, str(ans.get("before") or seg["before"] or ""),
             str(ans.get("after") or ""))


def _fill_answer_pair(
    segs: dict[str, dict[str, Any]], res: dict[str, Any], *,
    need_answer: bool, need_explain_gen: bool,
) -> None:
    """把 `suggest_answer()` 的两份建议填进「答案」「解析」两段。

    ★ 只填**本次要的那一段**：解析非空时那段归 `optimize_explanation`，
      被这里填成「已有解析，未覆盖」会让老师以为 U3 也没跑。
    """
    ans = res.get("answer") or {}
    exp = res.get("explanation") or {}
    code = str(res.get("code") or "")
    detail = str(res.get("detail") or "")
    src = res.get("source_ref") or {}

    targets: list[tuple[dict[str, Any], dict[str, Any], bool, str]] = []
    if need_answer:
        targets.append((segs[SEG_ANSWER], ans, True, "答案"))
    if need_explain_gen:
        targets.append((segs[SEG_EXPLAIN], exp, False, "解析"))
    for seg, part, is_answer, what in targets:
        seg["before"] = str(part.get("before") or seg["before"] or "")
        seg["after"] = str(part.get("after") or "")
        seg["source_ref"] = src
        seg["low_confidence"] = bool(part.get("low_confidence"))
        seg["code"] = code
        seg["detail"] = detail
        if seg["after"]:
            seg["status"] = "SUGGESTED"
        elif part.get("blocked"):
            # 建议端明确说不覆盖（已有答案/已有解析）—— 不是失败
            seg["status"] = "BLOCKED"
            seg["skip_reason"] = str(part["blocked"])
        elif is_answer and str(seg["before"] or "").strip():
            seg["status"] = "BLOCKED"
            seg["skip_reason"] = "已有答案，未覆盖"
        else:
            seg["status"] = "FAILED"
            seg["skip_reason"] = detail or f"模型没有给出{what}"


def optimize_item(
    *, org_id: int, teacher_id: int | None, item,
    sub_no: int | None = None, use_web: bool = False,
) -> dict[str, Any]:
    """5.3 · 一次编排三段建议：题干改写 / 答案 / 解析。**不写库**。

    ## 四段从哪来（同一件事不许问两遍）

      · 题干 —— `polish_stem()`（按真题风格改写；题干为空则跳过）
      · 答案 + 解析 —— `suggest_answer()`：**一次调用**同时给两份。
        拆成两次会让「答案说 A、解析说选 B」这类矛盾无法被发现
        （见 `suggest_answer` 的 docstring），成本还翻倍。
      · 解析优化 —— `optimize_explanation()`，**只在解析非空时**跑。
      · 选项 + 答案格式 —— `format_fields()`（2026-11-10 需求 2）：
        **一次调用**同时规范选项与答案的写法（标点/空格/单位/公式 TeX），
        一个字都不改写内容。

    ## ★★ 所以计费单元最多 3 个

      U1 题干 / U2「答案+解析」/ U3 解析优化 / U4 格式规范。
      U2 与 U3 对「解析」**互斥**（空→生成、非空→优化），同一字段不会被
      扣两次。答案与解析**都非空**时 U2 一次都不发 —— 它只会回「已有答案，
      未覆盖」，纯白花钱。U4 与 U2 对「答案」也互斥：
      答案为空时 U2 生成、非空时 U4 只规范写法。

    ## 答案段的语义：缺则生成、有则**只规范写法**

      `suggest_answer()` 仍然不覆盖已有答案（生成语义），但 2026-11-10 起
      U4 会给「格式规范」建议 —— 它带 `source_ref.format_only`，
      写入口据这个标记放行。判分依据不变：字母集合、数值都不许动，
      动了就在 `warnings` 里逐条提醒，由老师决定要不要采纳。

    ## 主观题不生成答案

      答案本身就是一段文字的题型（`pipeline.TEXT_ANSWER_QTYPES`）跳过答案段，
      并在 `skip_reason` 里说人话，**不许静默缺一段**。
      `FILL_BLANK` 不在这一族：填空有可机判的标准答案，AI 生成后仍要过
      `_parse_answer()` 的 blanks 校验。

    ## 余额：逐单元预检、逐单元扣、不足即止

      预检复用 `bulk.precheck_balance()`（那里是唯一一份估算实现），
      本函数只决定「先跑哪个单元」。**执行顺序 = 弹窗呈现顺序**：
      没跑成的那段永远排在列表末尾，老师不用推理「为什么中间空了一块」。
    """
    from apps.ingest import bulk
    from apps.ingest.pipeline import TEXT_ANSWER_QTYPES

    view = _field_view(item, sub_no)      # 同时校验 sub_no 是否越界
    qtype = str(view.get("qtype") or "")
    stem = str(view.get("stem_text") or "").strip()
    existing_answer = _answer_text(view).strip()
    existing_explanation = str(view.get("explanation") or "").strip()
    subjective = qtype in TEXT_ANSWER_QTYPES

    options = [o for o in (view.get("options") or []) if isinstance(o, dict)]
    options_before = options_text(options)

    segs: dict[str, dict[str, Any]] = {
        SEG_STEM: _new_segment(SEG_STEM, stem),
        SEG_OPTIONS: _new_segment(SEG_OPTIONS, options_before),
        SEG_ANSWER: _new_segment(SEG_ANSWER, existing_answer),
        SEG_EXPLAIN: _new_segment(SEG_EXPLAIN, existing_explanation),
    }

    need_answer = not subjective and not existing_answer
    need_explain_gen = not existing_explanation
    need_explain_opt = bool(existing_explanation)
    # ★ 需求 2：选项为空（纯图片选项题）时 U4 只剩答案那半，
    #   而答案为空时那一半也没意义 —— 两个都空就整段跳过，别为空气花钱。
    need_options = bool(options_before)
    need_answer_format = (not subjective) and bool(existing_answer)
    need_format = need_options or need_answer_format

    # ── 先按「数据现状」把不该跑的段说清楚（这些与钱无关）──
    if not stem:
        segs[SEG_STEM]["skip_reason"] = "题干为空，无法改写"
    if subjective:
        segs[SEG_ANSWER]["skip_reason"] = "该题型不生成答案（参考答案请人工填写）"
    elif existing_answer:
        # ★ 不再是「未覆盖」的死结论：U4 会来填一条格式建议。
        #   先写着，U4 真跑成了会被覆盖状态；没跑成时这句话就是实话。
        segs[SEG_ANSWER]["skip_reason"] = "已有答案，只做格式规范"
    if not need_options:
        segs[SEG_OPTIONS]["skip_reason"] = (
            "没有文字选项（纯图片选项或无选项），无需规范写法")

    units: list[str] = []
    if stem:
        units.append(UNIT_STEM)
    if need_answer or need_explain_gen:
        units.append(UNIT_ANSWER_PAIR)
    if need_explain_opt:
        units.append(UNIT_EXPLAIN)
    if need_format:
        units.append(UNIT_FORMAT)

    def fields_of(unit: str) -> tuple[str, ...]:
        """这个单元负责哪几段（余额不足时按它标 SKIPPED）。"""
        if unit == UNIT_STEM:
            return (SEG_STEM,)
        if unit == UNIT_ANSWER_PAIR:
            return (((SEG_ANSWER,) if need_answer else ())
                    + ((SEG_EXPLAIN,) if need_explain_gen else ()))
        if unit == UNIT_FORMAT:
            return (((SEG_OPTIONS,) if need_options else ())
                    + ((SEG_ANSWER,) if need_answer_format else ()))
        return (SEG_EXPLAIN,)

    def skip_unit(unit: str, reason: str) -> None:
        for f in fields_of(unit):
            seg = segs[f]
            if seg["status"] == "SUGGESTED":
                continue          # 已经拿到建议的不许被「没跑」覆盖
            seg["status"] = "SKIPPED"
            seg["skip_reason"] = reason

    # ── 逐单元：预检 → 执行（不足即止）──
    unit_rows: list[dict[str, Any]] = []
    stopped = ""
    last_pre: dict[str, Any] = {}
    for idx, unit in enumerate(units):
        action = _UNIT_ACTION[unit]
        pre: dict[str, Any] = {
            "ok": True, "need_yuan": "0", "balance_yuan": "0",
            "uses_own_key": False, "provider": "", "unknown": True,
        }
        # teacher 为空 = 系统调用（脚本/后台），没有个人账户可查，不拦。
        if teacher_id:
            pre = bulk.precheck_balance(
                org_id=org_id, teacher_id=int(teacher_id),
                actions=[action], item_count=1)
        last_pre = pre
        row: dict[str, Any] = {
            "unit": unit, "action": action,
            "need_yuan": str(pre.get("need_yuan") or "0"),
            "ok": bool(pre.get("ok")),
            "uses_own_key": bool(pre.get("uses_own_key")),
            "unknown": bool(pre.get("unknown")),
        }
        if not pre.get("ok"):
            row["missing_yuan"] = _money_gap(
                pre.get("need_yuan"), pre.get("balance_yuan"))
            unit_rows.append(row)
            stopped = unit
            reason = (f"余额不足，缺 {row['missing_yuan']} 元"
                      f"（本次需要 {row['need_yuan']} 元）")
            for u in units[idx:]:
                skip_unit(u, reason)
            break
        unit_rows.append(row)

        if unit == UNIT_STEM:
            _fill_rewrite_segment(segs[SEG_STEM], polish_stem(
                org_id=org_id, teacher_id=teacher_id, item=item,
                course_id=_course_id_of(item), sub_no=sub_no))
        elif unit == UNIT_ANSWER_PAIR:
            _fill_answer_pair(
                segs,
                suggest_answer(org_id=org_id, teacher_id=teacher_id,
                               item=item, sub_no=sub_no),
                need_answer=need_answer,
                need_explain_gen=need_explain_gen)
        elif unit == UNIT_FORMAT:
            _fill_format_segments(
                segs,
                format_fields(org_id=org_id, teacher_id=teacher_id,
                              item=item, sub_no=sub_no),
                need_options=need_options,
                need_answer_format=need_answer_format)
        else:
            _fill_rewrite_segment(segs[SEG_EXPLAIN], optimize_explanation(
                org_id=org_id, teacher_id=teacher_id, item=item,
                use_web=use_web, sub_no=sub_no))

    # ── 汇总预检（前端要能一次说清「三段共需多少、余额多少、缺在哪」）──
    total_need = Decimal("0")
    for r in unit_rows:
        try:
            total_need += Decimal(str(r["need_yuan"]))
        except InvalidOperation:
            pass
    precheck = {
        "need_yuan": f"{total_need:.4f}",
        "balance_yuan": str(last_pre.get("balance_yuan") or "0"),
        "uses_own_key": any(r["uses_own_key"] for r in unit_rows),
        "provider": str(last_pre.get("provider") or ""),
        "unknown": all(r["unknown"] for r in unit_rows) if unit_rows else True,
        "units": unit_rows,
    }

    return {
        "ok": any(s["status"] == "SUGGESTED" for s in segs.values()),
        # ★ 顺序 = 卷面阅读顺序（题干 → 选项 → 答案 → 解析）
        "segments": [segs[SEG_STEM], segs[SEG_OPTIONS],
                     segs[SEG_ANSWER], segs[SEG_EXPLAIN]],
        "precheck": precheck,
        "stopped_unit": stopped,
        "sub_no": sub_no,
    }


def _money_gap(need: Any, balance: Any) -> str:
    """「还差多少钱」（元，4 位小数）。算不出来时给 `0`，界面上不显示缺口。"""
    try:
        gap = Decimal(str(need or "0")) - Decimal(str(balance or "0"))
    except InvalidOperation:
        return "0.0000"
    return f"{max(gap, Decimal('0')):.4f}"
