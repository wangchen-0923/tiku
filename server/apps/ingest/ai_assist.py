"""导入时的 AI 辅助（**只有老师勾选才调用**）。

★★ 为什么单独一层：

    旧实现把 `ai_scope` 写进 `parse_log` 就结束了 —— 页面勾了「生成答案 /
    推荐知识点 / 推荐难度」，后端一个都没执行（2026-10-17 进度记录里
    明确写着「AI 执行未接」）。本模块把五个勾选项逐项落到真实调用：

      · `assist`     切题三级兜底：把行流交给 AI 重新切题（仅 Level1/2 失败时）
      · `explain`    入库时给缺解析的题生成解析（`apply_batch` 调用既有能力）
      · `answer`     给无答案的客观题建议答案（标「AI 建议」）
      · `node`       按题干给候选知识点（写 `node_id`，老师可改）
      · `difficulty` 按题干建议 1–5 难度（写 `difficulty`，老师可改）

    ★ 未勾选项**绝不发起调用**；AI 失败也不阻断导入，只在题目告警里
      写明「AI 建议不可用」。
    ★ 所有 AI 产物都带 `AI_SUGGESTED_*` 告警，校对页高亮，必须人工确认。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from apps.ai.models import AITask

logger = logging.getLogger(__name__)

#: 允许的 AI 范围（与 `ingest.serializers.IngestUploadSerializer` 一致）
ALL_SCOPES = frozenset({"assist", "explain", "answer", "node", "difficulty"})

#: 客观题题型（可让 AI 建议答案）
_OBJECTIVE = frozenset({"SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE"})

SEGMENT_PROMPT_KEY = "ingest.segment.v1"
ANSWER_PROMPT_KEY = "ingest.answer.v1"
NODE_PROMPT_KEY = "ingest.node.v1"
DIFFICULTY_PROMPT_KEY = "ingest.difficulty.v1"

SEGMENT_SYSTEM = (
    "你是职业院校试卷的结构化助手。给定按阅读顺序排列的文本行，"
    "按题号切分出题目，返回 JSON。只依据给定行，不要编造题目。"
    "题干必须保留原文；选项用 A/B/C/D；判断题答案写「对」或「错」。"
    "没有选项的题 options 返回空数组。"
    # ★★ 2026-11-02（G1）：这两个字段是本轮补的，别删。
    #   `group_title` 丢了 → 判断题只能靠选项数猜，整段变单选；
    #   `line_start` 丢了 → 配图绑定与标题回填都没有锚点（source_line=-1）。
    "每题还要给两个字段：group_title 照抄该题所属的大题标题原文"
    "（如「二、判断题（每题1分）」，没有大题标题就填空串）；"
    "line_start 是该题题干首行在输入里的 line_no（整数）。"
    "只输出 JSON。"
)

ANSWER_SYSTEM = (
    "你是职业院校专业课的阅卷助手。只依据题干与选项给出一个最可能的答案，"
    "不要解释太多。单选题返回单个字母（A/B/C/D），多选题返回字母串（如 AC），"
    "判断题返回「对」或「错」。若信息不足，confidence 填 0.2 以下。"
    "只输出 JSON。"
)

NODE_SYSTEM = (
    "你是职业院校教研助手。根据题干与选项，从给定知识点候选里选**一个**"
    "最匹配的 node_id。只能返回候选列表里出现过的 id；没有匹配就返回 0。"
    "只输出 JSON。"
)

DIFFICULTY_SYSTEM = (
    "你是职业院校教研助手。按 1（很易）到 5（很难）给题目估一个难度。"
    "只依据题干与选项，不要臆测学生水平。只输出 JSON。"
)

SEGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["questions"],
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["stem"],
                "properties": {
                    "seq": {"type": "integer"},
                    "stem": {"type": "string"},
                    "type": {"type": "string"},
                    # ★ 所属大题标题原文（没有就空串）。题型判据第一顺位。
                    "group_title": {"type": "string"},
                    # ★ 题干首行的 line_no（1-based），配图与标题回填的锚点。
                    "line_start": {"type": "integer"},
                    "options": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["label", "content"],
                            "properties": {
                                "label": {"type": "string"},
                                "content": {"type": "string"},
                            },
                        },
                    },
                    "answer": {"type": "string"},
                    "page": {"type": "integer"},
                },
            },
        }
    },
}

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["answer", "confidence"],
    "properties": {
        "answer": {"type": "string"},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
}

NODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["node_id", "confidence"],
    "properties": {
        "node_id": {"type": "integer"},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
}

DIFFICULTY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["difficulty", "confidence"],
    "properties": {
        "difficulty": {"type": "integer"},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
}


def _clamp01(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, f))


@dataclass(frozen=True)
class ScenePrompt:
    """一次调用该用哪份系统提示词（P6）。

    `system_prompt` 为空串是**有意义**的：它表示「交给编排器去模板中心取」，
    这时 `AICallLog.prompt_version` 才会被写上版本号。
    非空表示「模板中心没有可用模板，用硬编码兜底」——
    这类调用的 `prompt_version` 是 NULL，事后能按它挑出来。
    """

    system_prompt: str
    source: str                     # "template" / "fallback"
    version: int | None = None
    #: 走兜底时的原因（`no_template` / `missing_vars:lines,page` / `error:...`）
    fallback_reason: str = ""


def load_scene_prompt(
    *,
    prompt_key: str,
    org_id: int,
    task: str,
    fallback_system: str,
    payload: dict[str, Any],
    schema: dict[str, Any],
) -> ScenePrompt:
    """取本场景生效中的模板；**没有就明确回退，并说清为什么**。

    ★★ 为什么必须有这个函数（P6 之前这里是坏的）：

      改造前 `_call()` 把 `SEGMENT_SYSTEM` 这类硬编码常量塞进
      `CallContext.system_prompt`，而编排器的 `_build_prompts()` 第一条规则是
      「`ctx.system_prompt` 非空 → 调用方显式指定，直接尊重」。
      于是**模板中心从未被调用过**：`ingest.*` 模板即使灌进表里也不生效，
      `AICallLog.prompt_version` 恒为 NULL（实测库里 `ingest.*` 模板 0 条，
      这段路从来没跑过）。切题训练页要「训练提示词」，前提是提示词真的在被用。

    ★★ 为什么「渲染缺变量」也要回退（而不是照用）：

      模板里写了 `{{lines}}`，而这个场景的 payload 里叫 `payload_lines`，
      渲染器**不会报错**，它把 `{{lines}}` 原样留在提示词里交给模型。
      症状只是「输出变差」—— 从结果根本反推不出来。
      宁可回退到硬编码兜底（已知能用），也不能拿一条变量对不上的模板去跑。

    ★ 体检口径必须与编排器一致：同样用 `build_context` 把 payload 平铺，
      否则「我这边通过、编排器那边缺失」。
    """
    try:
        from apps.ai import prompts as prompt_center

        row = prompt_center.load_template(prompt_key, org_id=org_id)
    except Exception as exc:  # noqa: BLE001 - 模板中心故障不该中断导入
        logger.warning("加载提示词模板失败 key=%s：%s", prompt_key, exc)
        return ScenePrompt(fallback_system, "fallback",
                           fallback_reason=f"error:{type(exc).__name__}")

    if row is None:
        return ScenePrompt(fallback_system, "fallback",
                          fallback_reason="no_template")

    try:
        # ★ 与编排器同源解析专业上下文（命中专业档案时用该专业术语表），
        #   否则体检用通用表、实跑用专业表，两边对「缺不缺变量」会得出不同结论。
        course_ctx = prompt_center.course_context_for_payload(
            payload, subject=row.subject, org_id=org_id,
        )
        ctx = prompt_center.build_context(
            task=task,
            payload_data=payload,
            output_schema=schema or (row.output_schema or {}),
            glossary=prompt_center.resolve_render_glossary(row, course_ctx),
            few_shot=row.few_shot or [],
            course_context=course_ctx,
            # ★ `org_name` 传空串：与编排器的 `render_for_request(org_name="")`
            #   保持一致。体检用有值、实跑用空值，会让 `{{org_name}}`
            #   在两边一个算命中、一个算缺失。
            extra={"org_name": "", "grade_band": row.grade_band,
                   "subject": course_ctx.prompt_vars().get("subject") or row.subject},
        )
        rendered = prompt_center.render_template(row, ctx)
    except Exception as exc:  # noqa: BLE001
        logger.warning("渲染提示词模板失败 key=%s：%s", prompt_key, exc)
        return ScenePrompt(fallback_system, "fallback",
                          fallback_reason=f"render_error:{type(exc).__name__}")

    if not rendered.ok:
        return ScenePrompt(
            fallback_system, "fallback",
            fallback_reason="empty_template_prompt")
    if rendered.missing:
        logger.warning(
            "提示词模板缺变量，本次回退硬编码 key=%s v=%s 缺失=%s",
            rendered.template_key, rendered.version, rendered.missing,
        )
        return ScenePrompt(
            fallback_system, "fallback",
            fallback_reason="missing_vars:" + ",".join(rendered.missing))

    # ★ 走到这里：模板可用。返回**空串**，让编排器自己走模板中心 ——
    #   这样 user_prompt 也用模板里写的那段（而不是默认的 JSON 拼接），
    #   `prompt_version` 才会被记进 `ai_call_log`。
    return ScenePrompt("", "template", version=int(rendered.version or 1))


def _call(
    *,
    org_id: int,
    teacher_id: int | None,
    task: str,
    prompt_key: str,
    payload: dict[str, Any],
    schema: dict[str, Any],
    system_prompt: str,
    business_id: int | None = None,
    images: list[str] | None = None,
) -> dict[str, Any]:
    """走 AI 编排层唯一入口；**不抛异常**，失败原样返回。

    ★ `system_prompt` 现在是**兜底值**：模板中心有可用模板时不用它
      （见 `load_scene_prompt`）。返回值里带 `prompt_source` / `prompt_version`，
      训练页与验收脚本据此区分「用了模板」与「用了兜底」。

    ★★ `images`（2026-11-10 需求 4）：base64 原串或 data URL，交给
      `sanitize(images=...)` 挂到 `SanitizedPayload.images` 上，由
      `openai_compat._user_content()` 组装成 `image_url` parts。
      **只有任务本身是视觉任务时才会真的被厂商看见** —— 传了图却走
      纯文本任务，图会被静默丢掉（厂商只收到文字）。所以调用方必须
      自己保证 `task` 与 `images` 一致，这里不做二次判断（判断写在
      任务登记表里：`routing.VISION_TASKS`）。
    """
    try:
        from apps.ai.base import AIRequest
        from apps.ai.masking import sanitize
        from apps.ai.orchestrator import AIOrchestrator, CallContext

        clean, mapping, field_names = sanitize(
            payload, org_id=org_id, persist_mapping=False,
            images=list(images or []) or None)
        # ★ 守卫的位置必须在 sanitize **之后**、调用**之前**：名字被吃掉的
        #   那种失败「成功」得和正常结果一模一样（见 `_candidates_lost_names`）。
        masked = _candidates_lost_names(
            clean.data if hasattr(clean, "data") else clean)
        # ★ 体检放在 sanitize **之后**：编排器渲染模板用的是脱敏后的 payload，
        #   两边用不同的数据判变量是否齐全会得出不同结论。
        # ★★ 传 `clean.data`（**dict**）而不是 `clean`（SanitizedPayload）：
        #   `build_context` 里是 `dict(payload_data or {})`，
        #   传 SanitizedPayload 会 `TypeError: not iterable` —— 落进
        #   `except` 后整条回退硬编码提示词（`prompt_fallback=render_error:TypeError`）。
        #   它**不报错、只是不生效**：模板中心里改这些场景永远看不到效果。
        #   2026-11-10 修（此前所有 ingest 场景都命中这条）。
        sp = load_scene_prompt(
            prompt_key=prompt_key, org_id=org_id, task=task,
            fallback_system=system_prompt,
            payload=clean.data if hasattr(clean, "data") else clean,
            schema=schema,
        )
        req = AIRequest(
            task=task,
            prompt_template_key=prompt_key,
            payload=clean,
            org_id=org_id,
            teacher_id=teacher_id,
            output_schema=schema,
            options={"temperature": 0.1},
        )
        ctx = CallContext(
            org_id=org_id,
            teacher_id=teacher_id,
            business_type="ingest",
            business_id=business_id,
            system_prompt=sp.system_prompt,
            mapping=mapping,
            field_names=field_names,
        )
        result = AIOrchestrator.invoke(req, ctx=ctx)
        # ★ 以**实际**用上的版本为准，不用体检时的结论：
        #   体检说「模板可用」而编排器那一刻没取到（缓存、并发改模板、异常），
        #   它就会静默回退最小提示词且 version=NULL。
        #   这种不一致必须留痕 —— 否则事后看 `prompt_source=template`
        #   会以为用的是 v3，实际用的是通用兜底。
        actual_version = getattr(ctx, "prompt_version", None)
        if sp.source == "template" and actual_version is None:
            logger.warning(
                "提示词模板体检通过但主编排器未用上 key=%s（本次 prompt_version 为空）",
                prompt_key,
            )
        prompt_version = (actual_version if actual_version is not None
                          else sp.version)
        if not result.ok:
            return {
                "ok": False,
                "status": result.status,
                "error": result.error_message or result.status,
                "call_log_id": result.call_log_id,
                "prompt_source": sp.source,
                "prompt_version": prompt_version,
                "prompt_fallback": sp.fallback_reason,
                "candidates_masked": masked,
            }
        data = result.restored_data(mapping) or result.data or {}
        return {
            "ok": True,
            "data": data,
            "status": result.status,
            "call_log_id": result.call_log_id,
            "provider": result.provider,
            "model": result.model,
            "cost_yuan": float(result.cost_yuan or 0),
            "prompt_source": sp.source,
            "prompt_version": prompt_version,
            "prompt_fallback": sp.fallback_reason,
            "candidates_masked": masked,
        }
    except Exception as exc:  # noqa: BLE001 - AI 是增强，不阻断导入
        logger.warning("导入 AI 调用失败 task=%s：%s", task, exc)
        return {"ok": False, "status": "FAILED",
                "error": f"{type(exc).__name__}: {exc}",
                "prompt_source": "fallback", "prompt_version": None,
                "prompt_fallback": f"error:{type(exc).__name__}"}


# ══════════════════════════════════════════════════════════════
#  1) 辅助识别（切题兜底）
# ══════════════════════════════════════════════════════════════


def build_vision_fn(
    *,
    org_id: int,
    teacher_id: int | None,
    lines: list[str],
    page_of: list[int],
):
    """构造 `segment_questions(vision_fn=...)` 的回调。

    ★ 只在 `assist` 勾选时由 `start_batch` 注入；未勾选传 `None`。
    """
    def _vision(_prompt_payload: str = "") -> list[dict[str, Any]]:
        numbered = [
            {"line_no": i + 1, "page": page_of[i] if i < len(page_of) else 1,
             "text": line}
            for i, line in enumerate(lines) if line.strip()
        ]
        # 太长的卷子分次调用会破坏题号连续性，这里只截到 400 行
        # （400 行 ≈ 100+ 道题，超出时常规切题通常已经成功）
        res = _call(
            org_id=org_id,
            teacher_id=teacher_id,
            task=AITask.OCR_QUESTION,
            prompt_key=SEGMENT_PROMPT_KEY,
            payload={"lines": numbered[:400], "truncated": len(numbered) > 400},
            schema=SEGMENT_SCHEMA,
            system_prompt=SEGMENT_SYSTEM,
        )
        if not res.get("ok"):
            return []
        raw = (res.get("data") or {}).get("questions") or []
        out: list[dict[str, Any]] = []
        for i, q in enumerate(raw, 1):
            if not isinstance(q, dict):
                continue
            stem = str(q.get("stem") or "").strip()
            if not stem:
                continue
            opts = []
            for o in (q.get("options") or []):
                if isinstance(o, dict) and o.get("label"):
                    opts.append({
                        "label": str(o["label"]).upper(),
                        "content": str(o.get("content") or ""),
                    })
            out.append({
                "seq": int(q.get("seq") or i),
                "stem": stem,
                "type": str(q.get("type") or ""),
                "group_title": str(q.get("group_title") or ""),
                "line_start": q.get("line_start"),
                "options": opts,
                "answer": str(q.get("answer") or ""),
                "page": int(q.get("page") or 1),
            })
        return out

    return _vision


# ══════════════════════════════════════════════════════════════
#  2) 逐题 AI 建议：答案 / 知识点 / 难度
# ══════════════════════════════════════════════════════════════


def _item_payload(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "stem_text": (item.get("stem_text") or "")[:4000],
        "question_type": item.get("qtype") or "",
        "options": [
            {"label": o.get("label"),
             "content_text": o.get("content_text") or o.get("content")}
            for o in (item.get("options") or [])
        ],
    }


def _mark(item: dict[str, Any], key: str, value: Any, *,
          confidence: float, meta: dict[str, Any]) -> None:
    sug = dict(item.get("ai_suggestions") or {})
    sug[key] = {
        "value": value,
        "confidence": round(confidence, 3),
        "method": meta.get("method") or "",
        "model": meta.get("model") or "",
        "call_log_id": meta.get("call_log_id"),
    }
    item["ai_suggestions"] = sug


#: 难度兜底值。`Question.difficulty` 是 1–5，3 落在「中」档
#: （`suggested_difficulty_band`：<=2.4 易 / <=3.6 中 / 其余 难）。
#: ★ 兜底必须同时记 `difficulty_source=DEFAULT`，否则教研统计会把
#:   「系统兜的 3」当成「老师标定的 3」。
DEFAULT_DIFFICULTY = 3


def _warn(item: dict[str, Any], code: str, detail: str = "") -> None:
    """写一条告警。

    ★ 格式固定为 `CODE: 诊断信息`，**中文文案一律在前端**
      （`web/src/constants/ingestWarnings.ts`）。后端写中文会出现两个问题：
      ① 同一句提示在三个地方各写一遍，改一处漏两处；
      ② 界面上直接看到 `AI_ANSWER_UNAVAILABLE` 这种内部代码（2026-10-31 验收）。
    ★ `detail` 只放诊断信息（`provider=echo` / `confidence=0.32`），
      它进 tooltip 与日志，不进主文案。
    """
    text = f"{code}: {detail}" if detail else code
    ws = list(item.get("warnings") or [])
    if text not in ws:
        ws.append(text)
    item["warnings"] = ws


def _candidates_lost_names(data: Any) -> bool:
    """脱敏后的候选里，知识点名是不是被整列抹掉了。

    ★★ 这条守卫的由来（2026-11-16）：候选键名曾写成裸 `name`，正好命中
      `PROHIBITED_KEY_FRAGMENTS` 的 `name` 词根 → 每个名字被换成
      `person_ref: "S93f96…"`。模型于是只能靠编号猜，**推荐照常返回、
      confidence 照常 0.8**，界面看不出来，日志里也没有一句异常。
      代价是「知识点推荐偏差大」，查了很久才发现是脱敏吃掉的。

    ★ 判据口径：只有当 `nodes` **存在且非空**、且**每一条**都读不到
      `node_name` 时才判为丢失。部分为空属于数据问题（知识库有空名节点），
      不该把整次调用废掉。
    """
    if not isinstance(data, dict):
        return False
    nodes = data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return False
    for n in nodes:
        if isinstance(n, dict) and str(n.get("node_name") or "").strip():
            return False
    return True


def _is_echo(res: dict[str, Any]) -> bool:
    """这次调用是不是落到了 echo 回声桩。

    ★ 回声桩**按 schema 的 required 填占位值**（`answer=""` / `node_id=0` /
      `difficulty=0` / `confidence=0`），阈值判定必然全灭，最后被压成
      「AI 未给出」——和「AI 给了但没把握」长得一模一样。
      它是「没配真模型」，必须单独报，否则老师以为是自己操作错了。
    """
    return str(res.get("provider") or "") == "echo"


def _fail(
    dimension: str, res: dict[str, Any], *, fallback: str = ""
) -> tuple[bool, str, str]:
    """把一次失败调用翻成 `(False, code, detail)`。

    ★ 分级的意义在于**可分辨**：编排层挂了 / 返回不可用 / 返回了但格式不对，
      三者的处置完全不同（配 key / 重试 / 改 prompt），压成一句就永远查不出。
    """
    status = str(res.get("status") or "")
    err = str(res.get("error") or res.get("reject_reason") or fallback or "").strip()
    if status == "SCHEMA_INVALID":
        return False, f"AI_{dimension}_BAD_PAYLOAD", f"schema_invalid: {err}"[:200]
    return False, f"AI_{dimension}_UNAVAILABLE", f"status={status} {err}".strip()[:200]



def _suggest_answer(
    *, org_id: int, teacher_id: int | None, item: dict[str, Any]
) -> tuple[bool, str, str]:
    """给客观题建议答案。返回 `(是否写入, 告警码, 诊断信息)`。

    ★ 三个返回位缺一不可：`code` 为空表示「无需告警的跳过」（非客观题）；
      诊断信息进 tooltip 与 `parse_log.ai.errors`，不进主文案。
    """
    if item.get("qtype") not in _OBJECTIVE:
        return False, "", "not objective: qtype=%s" % (item.get("qtype") or "-")
    res = _call(
        org_id=org_id, teacher_id=teacher_id,
        task=AITask.OCR_QUESTION, prompt_key=ANSWER_PROMPT_KEY,
        payload=_item_payload(item), schema=ANSWER_SCHEMA,
        system_prompt=ANSWER_SYSTEM,
    )
    if not res.get("ok"):
        return _fail("ANSWER", res)
    if _is_echo(res):
        return False, "AI_ANSWER_UNAVAILABLE", "provider=echo: no real model configured"
    data = res.get("data") or {}
    if "answer" not in data:
        return False, "AI_ANSWER_BAD_PAYLOAD", (
            f"missing key answer; got={sorted(data) or 'none'}"[:200])
    raw = str(data.get("answer") or "").strip()
    conf = _clamp01(data.get("confidence"))
    if not raw:
        return False, "AI_ANSWER_BAD_PAYLOAD", "answer 为空"
    # 懒导入避免与 pipeline 形成模块级循环
    from apps.ingest.pipeline import _parse_answer

    answer, _warns = _parse_answer(str(item.get("qtype") or ""), raw)
    if answer is None:
        return False, "AI_ANSWER_BAD_PAYLOAD", f"unparsable answer: {raw}"[:120]
    conflict = bool((item.get("answer_file") or {}).get("conflict"))
    if conflict:
        # ★★ 冲突题（卷面与答案册各有一个值、老师还没选）：
        #   AI 的答案**只进建议**，绝不写 `answer`（口径③：卷面值不被动）。
        #   写进去就等于「三个来源里 AI 赢了」，而界面上看不出是谁改的。
        _mark(item, "answer", raw, confidence=conf, meta=res)
        return False, "", (
            f"conflict: 卷面「{(item['answer_file']['conflict'] or {}).get('paper')}」"
            f"/答案册「{(item['answer_file']['conflict'] or {}).get('file')}」待人工选，"
            f"AI 建议 {raw} 仅供参考"
        )
    if conf < 0.5:
        # ★ 不写 `answer` 字段：写了就会被当成「已填」，入库时不再拦，
        #   等于把猜测值当答案。但建议值进 `ai_suggestions`，老师看得见。
        _mark(item, "answer", raw, confidence=conf, meta=res)
        return False, "AI_ANSWER_LOW_CONFIDENCE", f"answer={raw} confidence={conf:.2f}"
    item["answer"] = answer
    item["answer_raw"] = raw
    # ★ 来源必须跟着写：否则「AI 填的」会被界面当成卷面自带，
    #   老师复核时无从判断这个值要不要信。
    item["answer_source"] = "AI"
    _mark(item, "answer", raw, confidence=conf, meta=res)
    _warn(item, "AI_SUGGESTED_ANSWER", f"answer={raw} confidence={conf:.2f}")
    return True, "", ""


#: 单次 prompt 里候选的**安全阀**（不是配额）。
#:
#: ★★ 2026-11-16 改口径：原来是「硬上限 200 条」，那会造成两种静默丢题：
#:   ① 单科目 262 条（机械基础）→ 按 id 取前 200，**挤掉 62 条**，
#:      其中 60 条是「项目五 机械传动」（V带、打滑、链传动、齿轮传动…）——
#:      「带传动」那道题的正确答案**根本不在候选里**，模型只能从别的章节
#:      挑一个「看着像」的，界面照样显示「已推荐」。
#:   ② 多科目按 `ceil(200/n)` 分桶，科目一多每门只剩 100 条，同样整章出局。
#:
#: ★ 所以现在的口径是：**范围内装得下就全给**（262 条 prompt 只是长一点），
#:   装不下才按「科目 × 章节」轮转取样（每章至少 1 条），
#:   用 `NODE_CANDIDATE_CEILING` 兜住 prompt 体积的极端情况。
#:   200 → 400 是量出来的：最大单科 262 条，两科合计 465 条。
NODE_CANDIDATE_CEILING = 400


def _candidate_groups(rows: list) -> list[list]:
    """按「科目 × 章节」分组；章为空的节点退到「科目 × 任务」。

    ★ 为什么要分组而不是直接截断：截断的单位决定了**谁会整章消失**。
      `order_by("id")[:N]` 的截断点是 id 边界，而 id 顺序与本册章节顺序
      没有关系（知识库是分批导入的），于是被挤掉的总是「最后导入的那本书的
      后半部分」。

    ★ 章为空的节点单独成组（按任务）：知识库里确实存在章未归位的节点，
      把它们并进一个「无章」大组会让这一组排队排到天荒地老。
    """
    buckets: dict[tuple, list] = {}
    for n in rows:
        task = getattr(n, "task", None)
        chapter = getattr(task, "chapter", None)
        ch_id = getattr(chapter, "id", None)
        key = ((int(n.course_id or 0), "ch", int(ch_id)) if ch_id
               else (int(n.course_id or 0), "task",
                     int(getattr(task, "id", 0) or 0)))
        buckets.setdefault(key, []).append(n)
    return [list(v) for v in buckets.values()]


def _candidate_rows(qs, course_ids: list[int]):
    """取候选节点，返回 `(rows, effective_ids)`。

    ★★ 三条硬要求（每一条都对应一次实测事故）：

      1. **装得下就全给**：候选里没有正确答案时，模型无法「不匹配」——
         它会从剩下的里挑一个最像的，而且 `confidence` 照样给 0.8。
         界面看不出任何异常（V-160）。
      2. **装不下时按章轮转**（`_candidate_groups`）：保证每章都有名额，
         而不是「id 靠后的章节整章出局」。
      3. **顺序确定**：同一份卷子两次推荐必须看到同样的候选顺序，
         否则模型输出会在「两个都像」的题上漂移，老师以为是模型不稳定。

    ★ 「不选科目 = 全部科目」时先问库里有哪些课有节点——只取 `course_id`，
      别把 465 行都读进内存。

    ★ 显式给了 `course_ids` 时按**给定**的课取，即使某门课没有节点
      （那门课会得到 `AI_NODE_NO_CANDIDATE`，而不是被静默跳过）。
    """
    ids = [int(x) for x in course_ids if x]
    if not ids:
        ids = sorted({
            int(c) for c in qs.values_list("course_id", flat=True) if c
        })
    if not ids:
        return [], []
    # ★ `task__chapter` 一起 select_related：分组要读章名/id，
    #   否则 465 行会打成 465 次单行查询（N+1）。
    rows = list(
        qs.filter(course_id__in=ids)
        .select_related("task", "task__chapter")
        .order_by("course_id", "id")
    )
    if len(rows) <= NODE_CANDIDATE_CEILING:
        return sorted(rows, key=lambda n: n.id), ids

    queues = _candidate_groups(rows)
    group_count = len(queues)
    picked: list = []
    while queues and len(picked) < NODE_CANDIDATE_CEILING:
        rest: list[list] = []
        for q in queues:
            if len(picked) >= NODE_CANDIDATE_CEILING:
                break
            picked.append(q.pop(0))
            if q:
                rest.append(q)
        queues = rest
    picked.sort(key=lambda n: n.id)
    logger.info(
        "知识点候选超安全阀：范围内 %d 条 → 按章轮转取 %d 条（章节组 %d 个）",
        len(rows), len(picked), group_count,
    )
    return picked, ids


def _suggest_node(
    *, org_id: int, teacher_id: int | None, item: dict[str, Any],
    course_id: int | None = None,
    #: 多科目范围（`[]` = 全部科目）。★ 与 `course_id` 并存是**有意的**：
    #: 前者是新契约，后者是第七轮的单值入参（`verify_ingest_round7` 与
    #: 若干内部调用仍在用）。两个都给时 `course_ids` 优先。
    course_ids: list[int] | None = None,
) -> tuple[bool, str, str]:
    """按题干推荐知识点（从候选里选一个）。

    ★★ 候选范围由 `course_ids` / `course_id` 决定（第七轮起）：
      不给就是**全校所有绑了任务的节点**—— 于是「机械基础」的题会被推荐到
      「零件测量」的节点上，老师点了就挂错，而界面上只是「AI 推荐了知识点」。
      核对界面的下拉是按科目分的，两边不同源这件事本身就是 bug。

    ★ 存量批次没有课程范围时退回全校：那是旧行为，不是"新行为"，
      但也不能假装按科目筛过了。
    """
    from apps.knowledge.models import KnowledgeNode

    scope = [int(x) for x in (course_ids or []) if x]
    if not scope and course_id:
        scope = [int(course_id)]

    qs = KnowledgeNode.objects.for_org(org_id).filter(task__isnull=False)
    if scope:
        # ★ 用节点自己的 `course` 直连，**不要**走 `task__chapter__course_id`：
        #   后者要求「任务挂了章」，而知识库里确实存在章为空的节点
        #   （先建任务后归章、或平台模板课程）。走那条路会把这些节点
        #   静默排除掉 —— 表现是「这门课明明有 60 个知识点，AI 只认得 44 个」。
        qs = qs.filter(course_id__in=scope)
    rows, effective_ids = _candidate_rows(qs, scope)
    if not rows:
        # ★ 与「AI 没把握」区分开：这条的修法是「先去知识库录知识点」，
        #   和模型无关，报成 UNAVAILABLE 会把老师引到错的方向。
        if effective_ids:
            # ★ 单科目沿用 `course_id=` 的写法（`verify_ingest_round7` 的 K03
            #   就靠这个子串定位是哪门课空）；多科目才写列表形态。
            label = (f"course_id={effective_ids[0]}" if len(effective_ids) == 1
                     else f"course_ids={effective_ids}")
            return (False, "AI_NODE_NO_CANDIDATE",
                    f"candidates=0: {label} 下没有绑任务的节点")
        return False, "AI_NODE_NO_CANDIDATE", "candidates=0: no knowledge node bound to task"
    candidates = [
        # ★★ 键名必须是 `node_name`，**不能**写裸 `name`（2026-11-16 实测）。
        #   `apps.ai.masking.field_rules.PROHIBITED_KEY_FRAGMENTS` 里有 `name`
        #   词根，白名单 `ALLOWED_KEY_FRAGMENTS` 放行的是 `node_name` /
        #   `task_name` / `chapter_name` 这类**具体**键名，裸 `name` 不在其中。
        #   于是「极限偏差与公差」在模型眼里变成了
        #   `"person_ref": "S93f9612819"` —— 模型只能靠编号和任务名盲选，
        #   而界面用的是本地行对象里的真名字，看不出来任何异常。
        #   实测一条真实调用（批次 10032 的「上极限尺寸…」）复现。
        #   ★ 防回退判据：`verify_ingest_node_scope.py` N05。
        {"node_id": n.id, "code": n.code, "node_name": n.name,
         "task_name": getattr(n.task, "name", "") or ""}
        for n in rows
    ]
    payload = _item_payload(item)
    payload["nodes"] = candidates
    res = _call(
        org_id=org_id, teacher_id=teacher_id,
        task=AITask.TAG_QUESTION, prompt_key=NODE_PROMPT_KEY,
        payload=payload, schema=NODE_SCHEMA,
        system_prompt=NODE_SYSTEM,
    )
    if not res.get("ok"):
        return _fail("NODE", res)
    if res.get("candidates_masked"):
        # ★ 不静默降级：这种情况下模型是在**盲选**（只有编号和任务名可看），
        #   它照样会返回一个 id 和一个 0.8 的置信度。宁可明确报失败，
        #   也不要往题目上写一个「看起来像推荐」的错误节点。
        return False, "AI_NODE_NAMES_MASKED", (
            "nodes[*].node_name 脱敏后全部为空：检查 masking 白名单"[:200])
    if _is_echo(res):
        return False, "AI_NODE_UNAVAILABLE", "provider=echo: no real model configured"
    data = res.get("data") or {}
    if "node_id" not in data:
        return False, "AI_NODE_BAD_PAYLOAD", (
            f"missing key node_id; got={sorted(data) or 'none'}"[:200])
    try:
        nid = int(data.get("node_id") or 0)
    except (TypeError, ValueError):
        return False, "AI_NODE_BAD_PAYLOAD", f"node_id not int: {data.get('node_id')!r}"
    conf = _clamp01(data.get("confidence"))
    if nid == 0:
        # ★★ 0 不是「格式错误」：`NODE_SYSTEM` 明确要求「没有匹配就返回 0」，
        #   模型照做了。修前这里判成 `AI_NODE_BAD_PAYLOAD`，界面显示红字
        #   「AI 返回格式异常」—— 老师只会反复重试（以为模型抽风），而真相是
        #   「这个科目的候选里没有这道题的知识点」，该做的是**确认科目**。
        #   实测批次 10033：27 题里 19 题走到这里，模型置信度 0.95。
        return False, "AI_NODE_NO_MATCH", (
            f"model says no match; courses={effective_ids or 'ALL'} "
            f"confidence={conf:.2f}"[:200])
    if nid < 0:
        return False, "AI_NODE_BAD_PAYLOAD", f"node_id={nid} negative"
    by_id = {n["node_id"]: n for n in candidates}
    if nid not in by_id:
        # ★ 典型成因：模型从 prompt 里记了一个不在候选中的 id；或 prompt 版本
        #   与 schema 不一致。写进去会挂到别的知识点上，且不报错。
        return False, "AI_NODE_BAD_PAYLOAD", f"node_id={nid} not in candidates({len(candidates)})"
    if conf < 0.4:
        _mark(item, "node", nid, confidence=conf, meta=res)
        return False, "AI_NODE_LOW_CONFIDENCE", (
            f"node={by_id[nid]['code']} confidence={conf:.2f}")
    item["node_id"] = nid
    _mark(item, "node", nid, confidence=conf, meta=res)
    n = by_id[nid]
    # ★★ 这里的键名必须与上面的候选构造**同一个**（`node_name`）。
    #   2026-11-16 实测踩过：候选改成 `node_name` 后漏改这一行，
    #   `n['name']` 抛 `KeyError` —— 而 `item["node_id"] = nid` 在它**之前**
    #   已经写进去了，于是表现成「返回失败、数据却变了」：
    #   `run_bulk_ai` 记 `node_fail`，`raw_segment.node_id` 却是新值，
    #   还少了 `AI_SUGGESTED_NODE` 告警（老师看不到「AI 建议」）。
    #   ★ 判据：`verify_ingest_node_scope.py` **N11**。
    _warn(item, "AI_SUGGESTED_NODE",
          f"{n['code']} {n['node_name']} confidence={conf:.2f}")
    return True, "", ""


def _suggest_difficulty(
    *, org_id: int, teacher_id: int | None, item: dict[str, Any]
) -> tuple[bool, str, str]:
    """按题干推荐 1–5 难度。"""
    res = _call(
        org_id=org_id, teacher_id=teacher_id,
        task=AITask.CALIBRATE_DIFFICULTY,
        prompt_key=DIFFICULTY_PROMPT_KEY,
        payload=_item_payload(item), schema=DIFFICULTY_SCHEMA,
        system_prompt=DIFFICULTY_SYSTEM,
    )
    if not res.get("ok"):
        return _fail("DIFFICULTY", res)
    if _is_echo(res):
        return False, "AI_DIFFICULTY_UNAVAILABLE", "provider=echo: no real model configured"
    data = res.get("data") or {}
    if "difficulty" not in data:
        return False, "AI_DIFFICULTY_BAD_PAYLOAD", (
            f"missing key difficulty; got={sorted(data) or 'none'}"[:200])
    try:
        level = int(data.get("difficulty") or 0)
    except (TypeError, ValueError):
        return False, "AI_DIFFICULTY_BAD_PAYLOAD", (
            f"difficulty not int: {data.get('difficulty')!r}")
    conf = _clamp01(data.get("confidence"))
    if not 1 <= level <= 5:
        return False, "AI_DIFFICULTY_BAD_PAYLOAD", f"difficulty={level} 不在 1–5"
    if conf < 0.4:
        _mark(item, "difficulty", level, confidence=conf, meta=res)
        return False, "AI_DIFFICULTY_LOW_CONFIDENCE", (
            f"difficulty={level} confidence={conf:.2f}")
    item["difficulty"] = level
    _mark(item, "difficulty", level, confidence=conf, meta=res)
    _warn(item, "AI_SUGGESTED_DIFFICULTY", f"{level} confidence={conf:.2f}")
    return True, "", ""


def _needs_ai_answer(item: dict[str, Any]) -> bool:
    """这道题还该不该让 AI 出答案建议。

    ★★ 判据从「有没有答案」升级成「答案是谁给的」：
      · `ANSWER_FILE`（答案册，人工确认过的输入）→ **不问 AI**。
        答案册的答案不需要 AI 再来置喙，问了就一定会出现
        「界面上一道题两个答案」。
      · 卷面自带（`PAPER`）且与答案册**冲突**（老师还没选）→ **要问**，
        但 `_suggest_answer()` 只把建议写进 `ai_suggestions`、不写 `answer`。
      · 其余按老口径：答案为空才问。
    """
    if str(item.get("answer_source") or "") == "ANSWER_FILE":
        return False
    if (item.get("answer_file") or {}).get("conflict"):
        # ★ 冲突题即使卷面有值也要问 —— 它正是「需要第三个意见」的场合。
        return True
    return item.get("answer") is None


def enrich_items(
    *,
    org_id: int,
    teacher_id: int | None,
    raw_items: list[dict[str, Any]],
    scope: list[str],
    course_id: int | None = None,
    #: 多科目范围（`[]` = 全部科目）。★ 后台任务从批次上取，见
    #: `IngestBatch.scope_course_ids` —— 请求体早就没了。
    course_ids: list[int] | None = None,
) -> dict[str, Any]:
    """按勾选项逐题执行 AI 建议，**原地**写入 raw_item。

    ★ `scope` 只含 answer/node/difficulty（assist 在切题阶段已执行，
      explain 在 apply 阶段执行）。
    ★ 没有任何勾选项时直接返回，不发起调用。
    """
    wanted = [s for s in scope if s in {"answer", "node", "difficulty"}]
    summary: dict[str, Any] = {
        "scope": wanted,
        "items": 0,
        "answer": {"attempted": 0, "written": 0, "skipped": 0},
        "node": {"attempted": 0, "written": 0, "skipped": 0},
        "difficulty": {"attempted": 0, "written": 0, "skipped": 0,
                       "defaulted": 0},
        # ★ 按失败码计数：这是「AI 挂了」和「AI 说没把握」不再长得一样的
        #   数据基础 —— 界面能直接说「8 道没匹配到知识点，1 道把握不大」。
        "codes": {},
        "errors": [],
    }
    if not wanted:
        return summary

    def _note(code: str, detail: str) -> None:
        if not code:
            return
        summary["codes"][code] = summary["codes"].get(code, 0) + 1
        summary["errors"].append(f"{code}:{detail}"[:200])

    for item in raw_items:
        if (item.get("kind") or "single") == "group":
            continue
        summary["items"] += 1
        if "answer" in wanted and _needs_ai_answer(item):
            summary["answer"]["attempted"] += 1
            ok, code, detail = _suggest_answer(
                org_id=org_id, teacher_id=teacher_id, item=item)
            summary["answer"]["written" if ok else "skipped"] += 1
            if not ok:
                if code:
                    _warn(item, code, detail)
                _note(code, detail)
        if "node" in wanted and not item.get("node_id"):
            summary["node"]["attempted"] += 1
            ok, code, detail = _suggest_node(
                org_id=org_id, teacher_id=teacher_id, item=item,
                course_id=course_id, course_ids=course_ids)
            summary["node"]["written" if ok else "skipped"] += 1
            if not ok:
                if code:
                    _warn(item, code, detail)
                _note(code, detail)
        if "difficulty" in wanted and item.get("difficulty") is None:
            summary["difficulty"]["attempted"] += 1
            ok, code, detail = _suggest_difficulty(
                org_id=org_id, teacher_id=teacher_id, item=item)
            if ok:
                summary["difficulty"]["written"] += 1
            else:
                summary["difficulty"]["skipped"] += 1
                if code:
                    _warn(item, code, detail)
                _note(code, detail)
                # ★★ 兜底成「中等」而不是留空。
                #   留空的话 `apply_batch` 会以「未设置难度」把**整道题**拒掉，
                #   老师看到的是「入库失败 N 道」，真因却是「AI 没判出难度」——
                #   这就是「不报错的错」的典型长相。
                #   ★ 必须同时标 `difficulty_source=DEFAULT`：让教研统计能分清
                #     「老师选的 3」和「系统兜的 3」。冒充 MANUAL 等于造假。
                item["difficulty"] = DEFAULT_DIFFICULTY
                item["difficulty_source"] = "DEFAULT"
                summary["difficulty"]["defaulted"] += 1
    return summary
