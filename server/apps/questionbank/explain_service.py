"""AI 生成题目解析（`gen_explanation`）。

## 为什么单独一层

解析是**老师看到的最强「AI 有用」信号**，也是最容易出错的地方：
模型会编出一段听起来合理、但与题目答案无关的话。所以这一层刻意做三件事：

1. **依据写进提示词**：题干、选项、正确答案、所属知识点、知识库条目。
   ★ 知识库条目同时进 `kb_entry_ids`（写 `ai_call_log`），
     让「这次解析有没有依据」事后可查。
2. **模型必须自评**：输出 schema 要求 `confidence` 与
   `insufficient_evidence`。自述依据不足 → **不落库**，原样回给老师看。
3. **落库前清洗**：解析是富文本，写入前走 `sanitize_html`
   （模型可能输出带标签的内容，而这是要渲染给老师看的）。

## 与「AI 生题」的区别（不要混）

| | AI 生题 | AI 生成解析 |
| --- | --- | --- |
| 依据 | **必须**先检索知识库，不够就拒绝（L1 闸门） | 题目本身（题干+答案）就是依据；知识库是加分项 |
| 失败语义 | 拒绝生成是**正确行为** | 拒绝生成会让老师以为功能坏了 |
| 产物 | DRAFT 题目（要审核） | 直接是某个已有题的解析（可覆盖，可回溯） |

所以解析**不走** `invoke_with_kb_gate`：没有知识库条目时它照样应该能生成，
只是把 `grounded=False` 如实告诉老师 —— 而不是假装有依据。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import (
    STATUS_SUCCESS,
    AIOrchestrator,
    AIResult,
    CallContext,
)
from apps.ai.selectors import PromptTemplateSelector
from apps.audit.models import AuditAction
from apps.audit.services import audit_log
from apps.common.config import get_config
from apps.common.exceptions import ErrorCode, ZfError
from apps.common.sanitize import sanitize_html
from apps.paper.textutil import html_to_text

logger = logging.getLogger(__name__)

#: 本功能的 AI 任务名（`AITask` 里已有这个值，不要自造字符串）
TASK = AITask.GEN_EXPLANATION

#: 提示词模板 key。★ 模板中心没有这一行时**回落内置提示词**，
#: 但仍把 key 记进 `ai_call_log` —— 「这次用的哪版提示词」必须可复现。
PROMPT_KEY = "gen_explanation.v1"

#: 单次送进模型的题干上限（字符）。超出的部分**截断并告知**，
#: 不静默截断（老师要知道 AI 只看到了半道题）。
MAX_STEM_CHARS = 4000

#: 低于此置信度的解析**不自动落库**，只回给老师确认
MIN_APPLY_CONFIDENCE = 0.60

#: 知识库条目在提示词里的截断长度（标题 + 正文）
MAX_KB_ENTRY_CHARS = 1200

#: 输出结构。★ 三个字段缺一不可：
#:   `explanation` 是产物；`confidence` 与 `insufficient_evidence`
#:   是**自评**，用来决定「要不要直接落库」与「是否需要人工核对」。
#:
#: ★★ 2026-11-02（G3）：新增可选 `answer`。
#:   为什么不做成 required：`gen_explanation.v1` 模板与既有的 JSON 调用方
#:   都按 `["explanation","confidence"]` 校验，加进 required 会让**所有现存
#:   调用一次性结构不合法**（表现是整批 `SCHEMA_INVALID`，而模型输出是对的）。
#:   改成「可选 + 提示词要求」：要答案的场景在 prompt 里点名，不要的场景
#:   模型不返回也不影响校验。
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["explanation", "confidence"],
    "properties": {
        "explanation": {
            "type": "string",
            "description": "面向学生的解析：为什么选这个答案、其他选项错在哪",
        },
        "answer": {
            "type": "string",
            "description": (
                "这道题的答案。题目已给出答案时**原样回填，一个字都不许改**；"
                "没有答案时给出你的判断（选择题写字母如 A / AC，判断题写"
                "「对」或「错」，填空题写填空内容）。"),
        },
        "key_points": {
            "type": "array",
            "items": {"type": "string"},
            "description": "解析涉及的关键知识点，2–4 条",
        },
        "citations": {
            "type": "array",
            "items": {"type": "integer"},
            "description": "引用的知识库条目 id（必须来自给定条目，没有就空数组）",
        },
        "insufficient_evidence": {
            "type": "boolean",
            "description": "题干信息不足以推导答案时为 true",
        },
        "confidence": {
            "type": "number",
            "description": "0–1，对这条解析正确性的估计",
        },
    },
}

DEFAULT_SYSTEM_PROMPT = (
    "你是职业院校（中职/高职）专业课的教研助手，任务是给已入库的客观题写解析。"
    "只依据给定的题干、选项、正确答案与知识库条目作答，不要引入题外事实。"
    "解析要面向学生：先说为什么这个答案对，再逐条说其他选项错在哪。"
    "排版要求：严禁使用 **加粗**、### 标题、- 列表等 Markdown 符号；"
    "请使用纯文本自然段与中文标签分段（如【考查要点】【逐项分析】【解题步骤】【结论】），"
    "公式与物理量使用标准 KaTeX（$...$），JSON 字符串中的 LaTeX 反斜杠必须双写（如 \\\\frac、\\\\times、\\\\text、\\\\Omega）。"
    "若题干信息不足以判断，把 insufficient_evidence 置为 true，不要猜。"
    # ★ G3：一次请求同时产出答案与解析，不许为答案再发一次请求
    #   （两倍成本、两倍延迟，且两次的结论可能自相矛盾）。
    "同时给出 answer 字段：题目已给出答案时原样回填，一个字都不许改；"
    "没有答案时给出你的判断（选择题写字母、判断题写「对/错」、填空题写内容）。"
    "解析里如果提到正确选项，必须与 answer 一致。"
    "只输出 JSON，不要输出任何解释性文字。"
)


_MATH_SPLIT_RE = re.compile(r"(\$\$[\s\S]*?\$\$|\$[^$\n]+\$)")

_CTRL_F_RE = re.compile(r"\x0c(?=(?:rac|orall|lat|rown))")
_CTRL_T_RE = re.compile(r"\t(?=(?:imes|ext|heta|au|an|o(?![a-zA-Z])|riangle|ilde|op|iny|hick))")
_CTRL_B_RE = re.compile(r"\x08(?=(?:eta|ar|egin|ig|inom|ot|ullet|oldsymbol|oxed))")
_CTRL_R_RE = re.compile(r"\r(?!\n)(?=(?:ho|ight|angle|m(?![a-zA-Z])|ound))")


def repair_broken_latex(text: str) -> str:
    """修复大模型 JSON 输出中单反斜杠导致的 LaTeX 控制字符破损（\\x0c/\\t/\\x08/\\r）。"""
    src = str(text or "")
    if not src:
        return ""
    s = _CTRL_F_RE.sub(r"\\f", src)
    s = _CTRL_T_RE.sub(r"\\t", s)
    s = _CTRL_B_RE.sub(r"\\b", s)
    s = _CTRL_R_RE.sub(r"\\r", s)

    parts = _MATH_SPLIT_RE.split(s)
    fixed: list[str] = []
    for idx, seg in enumerate(parts):
        if idx % 2 == 1:
            # 数学块内部：还原残留控制字符及常见丢失反斜杠的命令
            m = seg.replace("\x0c", r"\f").replace("\t", r"\t").replace("\x08", r"\b").replace("\r", r"\r")
            m = re.sub(r"(?<![\\a-zA-Z])rac\{", r"\\frac{", m)
            m = re.sub(r"(?<![\\a-zA-Z])imes(?![a-zA-Z])", r"\\times", m)
            m = re.sub(r"(?<![\\a-zA-Z])ext\{", r"\\text{", m)
            fixed.append(m)
        else:
            # 数学块外部：去掉孤立不可见控制字符
            fixed.append(seg.replace("\x0c", "").replace("\x08", ""))
    return "".join(fixed)


def clean_explanation_markdown(text: str) -> str:
    """清除解析文本中的 Markdown 语法符号（** / ### / - 列表），修复破损公式并保留 $...$ 与换行。"""
    src = repair_broken_latex(str(text or "")).strip()
    if not src:
        return ""
    parts = _MATH_SPLIT_RE.split(src)
    cleaned: list[str] = []
    for idx, seg in enumerate(parts):
        if idx % 2 == 1:
            cleaned.append(seg)
            continue
        s = seg
        # 去掉成对 **...** 加粗
        s = re.sub(r"\*\*([^*\n]+?)\*\*", r"\1", s)
        # 去掉残留孤立 **
        s = s.replace("**", "")
        # 去掉行首 Markdown 标题 # / ## / ###
        s = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", s)
        # 行首 `- ` / `* ` 无序列表统一转为 `· `
        s = re.sub(r"(?m)^\s*[-*]\s+", "· ", s)
        # 去掉反引号包裹（保留内部文字）
        s = re.sub(r"`([^`\n]+)`", r"\1", s)
        cleaned.append(s)
    out = "".join(cleaned)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()

#: 解析里「指名答案」的句式。★ 只认「唯一候选」：
#: `A 选项错误` 这类不带「选/答案/应为」的句子不匹配 ——
#: 漏检只是少拦一道，误伤一次老师就不敢用了。
_CLAIM_RE = re.compile(
    r"(?:应选|故选|选|答案为|答案是|答案|应为|正确选项是|正确选项为)"
    r"\s*[:：]?\s*([A-Ha-h])(?![A-Za-z])"
)
_OPTION_CORRECT_RE = re.compile(
    r"选项\s*([A-Ha-h])\s*(?:正确|符合题意|为正确答案)"
)


def extract_claimed_choice_answer(explanation: str) -> str:
    """提取解析末尾明确指向的唯一单选字母（未找到唯一结论返回空串）。"""
    text = str(explanation or "").strip()
    if not text:
        return ""
    # 优先从最后一段总结句提取
    last_para = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    tail = last_para[-1] if last_para else text
    for scope in (tail, text):
        hits = {m.upper() for m in _CLAIM_RE.findall(scope)}
        hits.update(m.upper() for m in _OPTION_CORRECT_RE.findall(scope))
        if len(hits) == 1:
            return next(iter(hits))
    return ""

#: 答案形态是字母串（单选/多选）才算「可与解析比对」。
_ANSWER_LETTERS_RE = re.compile(r"^[A-Ha-h]{1,8}$")


def _resolve_prompt(org_id: int, grade_band: str) -> tuple[str, str]:
    """取生效模板；没有模板行时回落内置提示词。

    返回 `(prompt_template_key, system_prompt)`。
    """
    tpl = PromptTemplateSelector.get_active(
        org_id, task=TASK, grade_band=grade_band or "")
    if tpl is None:
        return PROMPT_KEY, DEFAULT_SYSTEM_PROMPT
    # ★ 模板正文在 `content`（模板中心统一字段）；空的就当没有
    body = (getattr(tpl, "content", "") or "").strip()
    return (getattr(tpl, "key", "") or PROMPT_KEY,
            body or DEFAULT_SYSTEM_PROMPT)


def _kb_entries(
    org_id: int, node_ids: list[int],
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """取该题知识点下**可引用**的知识库条目（最多 `ai.kb_top_k` 条）。

    ★★ P2-D：返回 `(条目列表, 原文块图)`。条目保留旧三键，并补
      `source_blocks`（模型据此逐字引用教材原文；服务端复核仍用完整块图）。
      原文块图按 entry_id 聚合，供 `base` 携带、落库时写 QuestionEvidenceRef。
      没有 BlockRef 的存量条目 → 块图为空，解析按条目正文生成。
    """
    from apps.knowledge.selectors import KnowledgeEntrySelector
    from apps.knowledge.services import EvidenceService

    top_k = int(get_config("ai.kb_top_k") or 6)

    # P2-D：原文块证据图。复用 EvidenceService.collect 的可见性口径
    #   （两层过滤 + org 收窄），不在这里另写一套过滤逻辑（单一事实源）。
    #   ★ 先取块图再拼 kb_entries：模型需要看到 source_blocks 才能按
    #     引文单一口径逐字引用教材原文，否则只能从 content_text 编引文。
    block_map: dict[int, list[dict[str, Any]]] = {}
    entries_by_node: dict[int, list[Any]] = {}
    for nid in node_ids:
        entries_by_node[nid] = list(
            KnowledgeEntrySelector.by_node(org_id, nid)[:top_k]
        )
    entry_ids: set[int] = {
        e.id for rows in entries_by_node.values() for e in rows
    }
    if entry_ids:
        class _Ctx:
            pass
        ctx = _Ctx()
        ctx.org_id = org_id
        ctx.user = None
        ctx.can_read = True
        try:
            for ev in EvidenceService.collect(ctx, node_ids):
                block_map.setdefault(ev["entry_id"], []).append({
                    "block_id": ev["block_id"],
                    "span_id": ev.get("span_id"),
                    "text": (ev.get("text") or "")[:MAX_KB_ENTRY_CHARS],
                    "page_no": ev.get("page_no"),
                })
        except Exception:  # noqa: BLE001
            # 证据取数失败不阻断解析生成（与生题链路同口径：证据是增强）。
            logger.exception("P2-D 解析取原文块失败 org=%s nodes=%s", org_id, node_ids)

    out: list[dict[str, Any]] = []
    for nid in node_ids:
        if len(out) >= top_k:
            break
        for e in entries_by_node.get(nid, []):
            if len(out) >= top_k:
                break
            evs = block_map.get(e.id, [])
            out.append({
                "entry_id": e.id,
                "title": (e.title or "")[:200],
                "content_text": (e.content or "")[:MAX_KB_ENTRY_CHARS],
                # ★ 块与出处区间分开给：块的 `text` 是切块后的整段，
                #   区间给的是卡的主出处摘录（`EvidenceService.collect`
                #   的卡级兜底）。模型看到两个键都能逐字引用，
                #   而"这条依据来自块还是区间"在排障时是两件事。
                "source_blocks": [b for b in evs if b.get("block_id")],
                "source_quotes": [
                    (b.get("text") or "")[:MAX_KB_ENTRY_CHARS]
                    for b in evs if b.get("text")
                ][:3],
            })
    return out, block_map


def _clamp01(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, f))


def _detect_answer_conflict(answer: str, explanation: str) -> str:
    """解析里「唯一指名的字母」与给定答案不一致 → 返回冲突说明；否则空串。

    ★★ 为什么必须拦（G3 判据 7）：
      一次请求同时产出 answer 与 explanation，两者可能自相矛盾
      （答案写 A、解析写「故选 B」）。两条都落库，老师看到的是一道
      「答案与解析对不上」的题，而它看起来完全正常。
    ★ 只认**唯一候选**：解析里出现两个以上不同字母（逐条分析各选项）
      就无法判定，不拦 —— 误伤会让整批解析都进不了建议态。
    ★ 只在给定答案**是字母串**时比对：判断题的「对/错」、填空题的
      文字答案与字母无从对应。
    """
    a = (answer or "").strip()
    if not a or not _ANSWER_LETTERS_RE.match(a):
        return ""
    claimed = {m.group(1).upper() for m in _CLAIM_RE.finditer(explanation or "")}
    if len(claimed) != 1:
        return ""
    mine = claimed.pop()
    if mine == a.upper()[:1] and len(a) == 1:
        return ""
    # 多选题答案 `AC` 里含解析指名的那个字母 → 不算冲突
    if len(a) > 1 and mine in a.upper():
        return ""
    return f"解析说 {mine}，答案是 {a}"


def explain_text(
    *,
    org_id: int,
    stem: str,
    options: list[dict[str, str]] | None = None,
    answer: str = "",
    node_ids: list[int] | None = None,
    node_names: list[str] | None = None,
    question_type: str = "",
    task_name: str = "",
    grade_band: str = "",
    course_code: str = "",
    operator_id: int | None = None,
    business_type: str = "question",
    business_id: int | None = None,
    want_answer: bool = False,
) -> dict[str, Any]:
    """**纯文本入参**的解析生成核心，不读库、不落库。

    ★★ 为什么要这一层（2026-11-02 · G3）：
      `generate_explanation()` 的入参是 `question_id`，内部用
      `Question.objects.for_org().private_only()` 取题、读 `q.stem_text`、
      靠 `q.knowledge_links` 拿知识点。而**导入前只有 `IngestItem`**，
      没有 Question 可传 —— 于是「勾了生成解析，识别后题里没有解析」
      在代码层面是必然的（解析只在入库时生成）。

      不抽这一层的替代方案是「先建一道临时题再生成」，那是脏数据：
      临时题会进题库、进组卷池、还得删。

    ★ 与 `generate_explanation` 的分工：
      本函数只负责「组装依据 → 调模型 → 解析结果与自检」；
      `generate_explanation` 负责「取题 → 调本函数 → 落库 + 审计」。
      **知识库依据的取法只有一份**（`_kb_entries`），两条路径共用。

    ★ `want_answer=True` 时提示词会要求同时给 `answer`（一次请求两件事，
      不许为答案再发一次请求）。
    """
    stem = (stem or "").strip()
    if not stem:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR, detail="题干为空，无法生成解析")

    truncated = False
    if len(stem) > MAX_STEM_CHARS:
        stem = stem[:MAX_STEM_CHARS]
        truncated = True

    opts = [
        {"label": str(o.get("label") or ""),
         "content_text": str(o.get("content_text") or o.get("content") or "")[:500]}
        for o in (options or [])
    ]
    node_ids = [int(n) for n in (node_ids or []) if n is not None]
    node_names = [str(n) for n in (node_names or []) if n]
    kb, kb_block_map = _kb_entries(org_id, node_ids)

    # ★ 课程编码用于提示词按专业适配（`major_profiles`）。调用方没给时从
    #   知识点反查一次；查不到按通用中职专业课兜底，不阻断解析生成。
    if not course_code and node_ids:
        try:
            from apps.knowledge.models import KnowledgeNode

            course_code = str(
                KnowledgeNode.objects.filter(
                    id__in=node_ids[:5], org_id=org_id, course__isnull=False,
                ).values_list("course__code", flat=True).first() or ""
            )
        except Exception:  # noqa: BLE001
            course_code = ""

    # ── 脱敏（第一重强制）：出站前把正文里的姓名/校名/电话换 token ──
    payload, mapping, field_names = sanitize(
        {
            "question_type": question_type,
            "course_code": str(course_code or "")[:20],
            "stem_text": stem,
            "options": opts,
            "answer_text": (answer or "")[:500],
            "task_name": task_name,
            "knowledge_points": [{"node_name": n} for n in node_names],
            "kb_entries": kb,
            "truncated": truncated,
            "want_answer": bool(want_answer),
        },
        subject=str(course_code or "")[:20] or None,
        org_id=org_id,
        persist_mapping=False,
    )

    template_key, system_prompt = _resolve_prompt(org_id, grade_band or "")

    req = AIRequest(
        task=TASK,
        prompt_template_key=template_key,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        output_schema=OUTPUT_SCHEMA,
        # ★★ **刻意不传幂等键**（生题也不传，两处口径一致）。
        #
        #   解析与生题都是「点一次生成一次」的**可重试创作**：
        #     · 模型有随机性，老师不满意会再点一次
        #     · 幂等键是 `gen_explanation:<题>:<模板版本>`，加上它之后
        #       **10 分钟内「重新生成」永远拿回第一版**（实测 2026-10-17）
        #       —— 表现是「重新生成按钮坏了」
        #   防浪费改由「已有解析且 force=false → 直接跳过」承担：
        #   那才是真正会白花钱的场景，而且它的语义是明确的。
        #
        # ★ 历史遗留：本注释曾写「生题传幂等键、解析不传」。U28c 落地生题时
        #   复核发现生题**没有**可用的 business_id（题目还没生成出来），
        #   且同样需要「再点一次换一批」，所以生题也不传。
        #   两处一致，避免下次有人照着旧注释去给生题补幂等键。
        options={"temperature": 0.2},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type=business_type,
        business_id=business_id,
        system_prompt=system_prompt,
        kb_entry_ids=[e["entry_id"] for e in kb],
        mapping=mapping,
        field_names=field_names,
    )

    result: AIResult = AIOrchestrator.invoke(req, ctx=ctx)

    base: dict[str, Any] = {
        "call_log_id": result.call_log_id,
        "provider": result.provider,
        "model": result.model,
        "status": result.status,
        "grounded": False,
        "truncated": truncated,
        "kb_entry_ids": [e["entry_id"] for e in kb],
        "kb_titles": [e["title"] for e in kb],
        # ★ 检查修复：块图在所有返回路径都要带（含失败分支），避免下游
        #   依赖 `.get()` 兜底；此处先放，成功分支的 base.update 会覆盖同值。
        "_kb_block_map": kb_block_map,
        "tokens": {
            "input": result.usage.input_tokens,
            "output": result.usage.output_tokens,
        },
        "cost_yuan": float(result.cost_yuan or 0.0),
        "latency_ms": result.latency_ms,
        "retries": result.retries,
        "degraded_from": list(result.degraded_from or []),
    }

    if result.status != STATUS_SUCCESS:
        # ★ 失败不吞：把编排层的结论原样带回（限流/超时/结构不合法/厂商不可用）
        base["error"] = result.error_message or result.status
        base["reject_reason"] = result.reject_reason or ""
        return base

    # ★★ 必须用 `restored_data(mapping)`：出站前做过脱敏，`data` 里
    #   可能残留 `<NAME_1>` 这类 token。直接落库会让解析里出现占位符，
    #   而它看起来像「模型乱码」，排查方向完全错。
    data = result.restored_data(mapping) or result.data or {}
    explanation = clean_explanation_markdown(str(data.get("explanation") or ""))
    confidence = _clamp01(data.get("confidence"))
    insufficient = bool(data.get("insufficient_evidence"))
    cited = [c for c in (data.get("citations") or [])
             if isinstance(c, int) and c in {e["entry_id"] for e in kb}]
    ai_answer = str(data.get("answer") or "").strip()[:200]
    base.update({
        "explanation": explanation,
        "answer": ai_answer,
        "key_points": [str(x) for x in (data.get("key_points") or [])][:6],
        "citations": cited,
        "confidence": confidence,
        "insufficient_evidence": insufficient,
        "grounded": bool(cited),
        # ★ P2-D：原文块图随 base 传给落库段写 QuestionEvidenceRef。
        #   注入给模型的只是每条的 `source_blocks` 摘要；这里传的是完整块图，
        #   不进审计 after（那是展示字段）。
        "_kb_block_map": kb_block_map,
    })

    # ★ 答案与解析自相矛盾 → 整条不可用（判据 7）
    conflict = _detect_answer_conflict(answer, explanation) if want_answer else ""
    if conflict:
        base["answer_conflict"] = conflict
        base["blocked_reason"] = "ANSWER_CONFLICT"
        return base

    # ── 三道「不落库」的闸门 ──
    if not explanation:
        base["blocked_reason"] = "EMPTY_EXPLANATION"
        return base
    if insufficient:
        base["blocked_reason"] = "INSUFFICIENT_EVIDENCE"
        return base
    if confidence < MIN_APPLY_CONFIDENCE:
        base["blocked_reason"] = "LOW_CONFIDENCE"
        return base

    return base


def generate_explanation(
    *,
    org_id: int,
    question_id: int,
    operator_id: int | None = None,
    apply: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """为某道题生成解析（题库侧入口）。

    参数：
        `apply`  —— 生成后是否**直接写入该题**（`explanation_text/html`）。
                    ★ 默认 `False`：先给老师看，确认后再落库。
        `force`  —— 该题已有解析时是否仍然重新生成（默认拒绝，避免白花 token）。

    返回结构化结果（不抛业务异常，除非前置条件不满足）。

    ★★ 2026-11-02（G3）：内部改为「读 Question 字段 → 调 `explain_text()`」。
      本函数与导入路径**共用同一份生成逻辑**，不许在这里再挂一份提示词
      或一份 schema —— 两套生成必然分叉，而分叉的表现是
      「题库里生成的解析有引用、导入生成的不带引用」，谁也看不出问题。
    """
    from apps.questionbank.models import Question

    # ★ `private_only()`：解析可以落库（`persist=True`），属于写操作，
    #   不能落在别人机构的公共题上——否则一校老师能把公共题的解析改掉。
    q = (Question.objects.for_org(org_id)
         .private_only()
         .filter(pk=question_id)
         .select_related("task")
         .first())
    if q is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

    existing = (q.explanation_text or "").strip()
    if existing and not force:
        return {
            "status": "SKIPPED",
            "reason": "该题已有解析；需要重新生成请传 force=true",
            "question_id": q.id,
            "existing_explanation": existing[:500],
            "applied": False,
        }

    stem = (q.stem_text or "").strip()
    if not stem:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR, detail="题干为空，无法生成解析")

    opts = [
        {"label": o.label, "content_text": (o.content_text or "")[:500]}
        for o in q.options.order_by("sort_order")
    ]
    node_ids = list(
        q.knowledge_links.filter(is_primary=True)
        .values_list("knowledge_node_id", flat=True))
    node_names = list(
        q.knowledge_links.filter(is_primary=True)
        .values_list("knowledge_node__name", flat=True))

    base = explain_text(
        org_id=org_id, stem=stem, options=opts,
        answer=(q.answer_text or "")[:500],
        node_ids=node_ids, node_names=node_names,
        question_type=q.type,
        task_name=getattr(q.task, "name", "") or "",
        grade_band=getattr(q, "grade_band", "") or "",
        course_code=getattr(q, "subject", "") or "",
        operator_id=operator_id,
        business_type="question", business_id=q.id,
        want_answer=False,
    )
    base["question_id"] = q.id
    base["applied"] = False

    if base.get("status") != STATUS_SUCCESS:
        return base
    # 三道闸门已在 `explain_text` 里过了；这里只看它有没有给出 blocked_reason
    if base.get("blocked_reason"):
        return base

    if not apply:
        return base

    # ── 落库：富文本先清洗，审计必写（解析是「AI 说的」，要能追溯）──
    explanation = str(base.get("explanation") or "")
    html = sanitize_html(explanation)
    text = html_to_text(html).strip()
    before = {"explanation_text": q.explanation_text}
    q.explanation_text = text
    q.explanation_html = html
    q.save(update_fields=["explanation_text", "explanation_html", "updated_at"])

    # ── P2-D：解析链路两类引用回写（QuestionEntryRef + QuestionEvidenceRef）──
    #   ★ 只在 apply=True（真落库）时写，与解析正文同一次调用，审计可对齐。
    #   ★ 引用的原文块来自 _kb_entries 的块图（EvidenceService 统一口径）；
    #     evidence_quote 留空、verify_state=UNVERIFIED —— 解析是模型生成的话，
    #     不假装它是教材原句（不编造引文）；逐字引文校验归生题链路。
    #   ★ 失败只记日志、不让老师丢解析（引用是派生能力，解析才是产物）。
    cited_ids = [int(c) for c in (base.get("citations") or [])]
    block_map = base.get("_kb_block_map") or {}
    if cited_ids:
        try:
            from apps.knowledge.entry_versions import EntryVersionService

            for entry_id in cited_ids:
                version = EntryVersionService.latest_version_of(entry_id)
                if version is None:
                    continue
                evidences = []
                for ev in block_map.get(entry_id, []):
                    if ev.get("span_id"):
                        evidences.append({
                            "span_id": ev["span_id"],
                            "evidence_quote": "",
                            "verify_state": "UNVERIFIED",
                            "verify_method": "explanation_cited_span",
                        })
                    elif ev.get("block_id"):
                        evidences.append({
                            "block_id": ev["block_id"],
                            "evidence_quote": "",
                            "verify_state": "UNVERIFIED",
                            "verify_method": "explanation_cited_block",
                        })
                EntryVersionService.add_reference(
                    org_id=org_id, question_id=q.id,
                    entry_version_id=version.pk,
                    source="AI",
                    evidences=evidences,
                )
        except Exception:  # noqa: BLE001
            logger.exception(
                "P2-D 解析引用登记失败 org=%s question=%s cited=%s",
                org_id, q.id, cited_ids,
            )

    audit_log.record_strict(
        AuditAction.QUESTION_EXPLAIN, q, operator_id, org_id=org_id,
        before=before,
        after={"explanation_text": text,
               "call_log_id": base.get("call_log_id"),
               "provider": base.get("provider"), "model": base.get("model"),
               "confidence": base.get("confidence"),
               "citations": base.get("citations") or []},
        reason="AI 生成解析",
    )
    base["applied"] = True
    return base
