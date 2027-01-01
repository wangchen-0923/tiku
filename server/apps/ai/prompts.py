"""提示词模板：加载 / 渲染 / 版本选择。

★★ 为什么必须先有这一层

  在它之前 `ai_prompt_template` 表是**死的**：

    · `AIRequest.prompt_template_key` 只被写进 `ai_call_log`，
      从来没有代码去表里取模板；
    · 编排器用的是写死的一句通用系统提示词 + `json.dumps(payload)`；
    · `AICallLog.prompt_version` 字段存在，但**恒为空**。

  于是「把模板灌进表里」这件事没有任何效果，改了什么也没人知道。
  灌 11 条基线数据 ≠ 接上了；接上才有意义。

★ 三条约定（改之前先读）

  1. **版本只增不改**：`AICallLog` 记了 `prompt_version`，
     原地改模板会让历史日志无法复现当时的效果。
     改内容 = 新建一个 version，把旧的置为 `ARCHIVED`。
  2. **机构模板优先，但不遮蔽平台默认**：机构只配了 DRAFT 时，
     仍然回退到平台 ACTIVE 模板——而不是报「没有模板」。
  3. **缺变量不抛错**：一条模板里写错一个占位符，
     不该让整条业务链路 500。保留原样并返回 `missing` 列表，
     由调用方记日志。校验场景（seed / 判据脚本）才用 `strict=True`。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Mapping

from django.core.cache import cache
from django.db.models import Q

from apps.ai.major_profiles import (
    DEFAULT_CONTEXT,
    GENERAL_GLOSSARY,
    CourseContext,
    course_context_for_request,
)

logger = logging.getLogger(__name__)


#: 模板 key 前缀（06 文档 8.x 的命名空间）。
KEY_PREFIX = "jxzc.secondary_vocational."

#: 需要提示词的场景：`routing.ALL_TASKS` **减去** `embed_text`。
#:
#: ★ 向量化是纯数值计算，没有提示词可写 —— 这是唯一一个「有任务无提示词」
#:   的例外，也是 `len(PROMPT_SCENES) == len(ALL_TASKS) - 1` 这条判据的由来。
#:   ★ 不要在这里写死条数：写死过一次（「12 个场景」），
#:   加第 13 个场景时那条断言必然红，而它守的并不是被测行为。
#:   顺序刻意与「命题 → 组卷 → 批改 → 分析」的业务动线一致，
#:   便于人工审阅模板时按流程比对。
PROMPT_SCENES: tuple[str, ...] = (
    "ocr_question",           # 识别题目（试卷/图片 → 结构化题目）
    "extract_figures",        # 配图识别（定位并描述插图）
    "verify_figure_binding",  # 配图归属校验（这张图属于哪道题）
    "tag_question",           # 知识点打标
    "polish_stem",            # 题干润色
    # ★ 紧跟润色：同样对题干下手，但目的不同 —— 润色是「说得更规范」，
    #   这一条是「说得更像真题」（按真实统考卷样本的句式改写）。
    #   合成一个场景会让运营调「真题感」时把「规范用词」一起改掉。
    "polish_stem_style",      # 按真题风格改写题干（A3）
    # ★ 紧跟润色：两者都是「对一段题干文本下手」，但边界相反 ——
    #   润色允许改写风格，校对只允许改「不是原意」的字（P1-1）。
    "proofread_ocr",          # OCR 校对（写出「哪几个字错了、该改成什么」）
    # ★ 紧跟校对：同样作用在「已经识别出来的文字」上，但目的相反 ——
    #   校对是「别改原意」，这一条是「重新判断这块文字属于哪些字段」。
    "resegment_question",     # 单题重切（老师在核对页重框一块后重判）
    # ★ 紧跟重切：同一件事的**视觉**版本（2026-11-10 需求 4）。
    #   重切读的是行表，公式在到模型之前就被拍平了；这一条把框内图像
    #   一起发过去，目标是把公式/上下偏差写成 TeX。两条并存而不是合并，
    #   因为「没配视觉模型」时应明确失败，不许悄悄退回文本口径。
    "resegment_vision",       # 单题增强识别（图像 + 行表 → 带 TeX 的字段）
    "ingest_page_vision",     # 整页试卷视觉识别（页图 → 题目 + 坐标框）
    # ★ 紧随其后：同样「把录入的东西弄干净」，但只碰**写法**不碰内容
    #   （2026-11-10 需求 2）。
    "format_fields",          # 选项/答案格式规范
    "calibrate_difficulty",   # 难度校准
    "design_distractors",     # 生成干扰项
    "gen_explanation",        # 生成解析
    # ★ 紧跟解析：这一条要同时处理「空解析」与「已有解析」两种输入
    #   （`payload.mode` = CREATE / OPTIMIZE）。OPTIMIZE 下必须保留原结论，
    #   与「从零写一段」是两种行为，共用模板会把补推理做成重写。
    "optimize_explanation",   # 解析生成 / 优化（A4）
    "generate_question",      # AI 生题
    # ★ 紧跟生题：它只对刚生成出来的那批题有意义（P1-B 答案反查）。
    "verify_answer",          # 答案反查校验（不含答案再解一遍）
    "kb_cite",                # 知识库引证
    # ★ 2026-12-05：切块前的原文整理。必须先于 parse_kb_document：
    #   原始抽取文本的页眉页脚/断行不清理，切块边界会碎在句子中间。
    "normalize_kb_source",    # 资料原文整理
    "parse_kb_document",      # 文档拆条归类
    "reforge_kb_entry",       # 知识卡正文重构（产候选）
    # ★ 2026-12-07（方案 51 §五 第 ③ 环）：复核「段落 → 卡」的匹配是否成立。
    #   紧跟在 reforge 之后：先判"该更新哪张卡"，才谈得上按它产候选。
    "match_kb_entry",         # 段落与知识卡匹配复核
    # ★ 2026-12-06（方案 49 §B3）：知识库治理三场景。顺序即业务动线：
    #   切块边界（决定块粒度）→ 语义回挂（卡↔块）→ 修订（治脏块）。
    "split_kb_boundary",      # 切块边界语义确认
    "mount_kb_block",         # 知识卡语义回挂
    "revise_kb_source",       # 资料原文修订
    # ★ 动线的最后一环（批改 → 分析）：前 11 个场景都发生在
    #   「学生交卷之前」，只有它发生在**批改之后**，读的是学生写了什么。
    "judge_error_tag",        # 错因判定
    # ★ 紧随错因判定：同样发生在**批改之后**，同样读学生写了什么，
    #   但判的是「等价」而非「为什么错」——填空规则判分落在模糊存疑
    #   区间时，由它补一次语义等价判定（P0-1）。
    "fill_blank_equiv",       # 填空等价判定
    # ★ P1：主观题逐评分点建议分（建议，不落分）
    "subjective_score_suggest",
    # ★ P0.5：同样在批改之后，但输入是**精确裁切的学生卷面图**。
    #   它只做转录线索，不判分、不改状态。
    "grading_crop_transcribe",  # 卷面题块转录（视觉）
    # ★ 方案 64：智能组卷辅助
    "plan_paper_blueprint",     # 组卷蓝图规划
    "audit_paper_semantics",    # 试卷语义审校
    "generate_variant_question",  # 组卷变式题生成
    "explain_paper_design",     # 试卷命题说明
)

#: 缓存 TTL（秒）。★ 模板改动最迟这么久生效；
#: seed 命令与后台改模板会主动 `invalidate()`，不必等它过期。
CACHE_TTL = 60

#: `{{ 变量 }}` 占位符。允许点号取嵌套值：`{{ stem.text }}`。
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*\}\}")

#: 渲染之后的**残留占位符**扫描。
#:
#: ★ 为什么需要它：`_VAR_RE` 只认 ASCII 标识符。运营在后台写了
#:   `{{题干}}` 这种中文变量名时，正则**匹配不上、也不报错**，
#:   占位符原样留在提示词里被模型当成普通文本——症状只是"输出变差"。
#:   二次扫描把这类也记进 `missing`，让它在日志里现形。
_LEFTOVER_RE = re.compile(r"\{\{\s*([^{}\n]{1,60}?)\s*\}\}")

#: 任何模板都可用的内置变量。
#: ★ 只放**非 PII** 的元信息：任务名、学段、课程/专业、专业例句等。
BUILTIN_VARS: tuple[str, ...] = (
    "task", "grade_band", "subject", "org_name",
    "course_name", "course_code", "major_name", "major_domain",
    "glossary", "major_trap_examples", "major_misconception_examples",
    "major_equiv_examples", "major_term_examples", "major_topic_example",
)


class TemplateNotFound(LookupError):
    """没有可用模板（平台与机构都没有 ACTIVE 的）。

    ★ 由调用方决定是回退默认提示词还是直接失败 ——
      「没有模板」本身不是错误，是**尚未配置**的常态。
    """


class TemplateRenderError(ValueError):
    """模板渲染失败（strict 模式下的缺变量 / 语法问题）。"""


@dataclass(frozen=True)
class RenderedPrompt:
    """渲染结果。"""

    system_prompt: str
    user_prompt: str
    template_key: str
    version: int
    #: 模板里引用了、但上下文里没有的变量名（去重保序）
    missing: tuple[str, ...] = ()
    #: `org` = 用了机构自己的模板；`platform` = 用的平台默认
    source: str = "platform"

    @property
    def ok(self) -> bool:
        return bool(self.system_prompt) and bool(self.user_prompt)


# ══════════════════════════════════════════════════════════════
#  加载
# ══════════════════════════════════════════════════════════════


def scene_key(task: str) -> str:
    """任务 → 模板 key。"""
    return f"{KEY_PREFIX}{task}"


def _cache_key(org_id: int | None, key: str) -> str:
    return f"ai:pv:{org_id or 0}:{key}"


def load_template(key: str, *, org_id: int | None = None):
    """取一条生效中的模板。机构优先，其次平台默认。

    返回 `AIPromptTemplate` 或 `None`（不抛异常，方便调用方回退）。
    需要「必须有」的场景请用 :func:`require_template`。
    """
    from apps.ai.models import AIPromptTemplate, PromptTemplateStatus

    ck = _cache_key(org_id, key)
    cached = cache.get(ck)
    if cached is not None:
        # 缓存里存的是 pk 哨兵：`0` 表示「查过，确实没有」
        if cached == 0:
            return None
        row = AIPromptTemplate.objects.filter(pk=cached).first()
        if row is not None:
            return row
        # 模板被删了，缓存失效重查
        cache.delete(ck)

    qs = AIPromptTemplate.objects.filter(
        key=key, status=PromptTemplateStatus.ACTIVE
    )
    if org_id:
        # ★ 同一 key 下机构与平台各最多一条 ACTIVE（DB 唯一约束保证）。
        #   先机构后平台，用 Python 挑，避免 order_by 里塞 CASE 依赖后端特性。
        org_row = qs.filter(org_id=org_id).first()
        if org_row is not None:
            cache.set(ck, org_row.pk, CACHE_TTL)
            return org_row
    platform_row = qs.filter(org__isnull=True).first()
    cache.set(ck, platform_row.pk if platform_row else 0, CACHE_TTL)
    return platform_row


def require_template(key: str, *, org_id: int | None = None):
    """必须有模板，否则抛 :class:`TemplateNotFound`。"""
    row = load_template(key, org_id=org_id)
    if row is None:
        raise TemplateNotFound(f"没有生效中的提示词模板：{key}（org={org_id}）")
    return row


def invalidate(key: str | None = None, *, org_id: int | None = None) -> None:
    """清缓存。改模板 / seed 之后必须调。

    `key=None` 时清除该机构 + 平台的全部模板缓存。
    """
    if key is not None:
        cache.delete(_cache_key(org_id, key))
        return
    for scene in PROMPT_SCENES:
        cache.delete(_cache_key(org_id, scene_key(scene)))
        cache.delete(_cache_key(None, scene_key(scene)))


# ══════════════════════════════════════════════════════════════
#  渲染
# ══════════════════════════════════════════════════════════════


def _resolve(path: str, ctx: Mapping[str, Any]) -> Any:
    """按点号取值，取不到返回 `_MISSING`。"""
    cur: Any = ctx
    for part in path.split("."):
        if isinstance(cur, Mapping) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover
        return "<missing>"


_MISSING = _Missing()


def _stringify(value: Any) -> str:
    """把变量值转成提示词里该有的样子。

    ★ 容器类型走 JSON 而不是 Python repr：
      `repr` 出来的是单引号、`None`、`True`，
      模型会把它们当成自然语言的一部分，输出质量明显变差。
    """
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list, tuple)):
        import json

        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return ""
    return str(value)


def render(
    text: str,
    ctx: Mapping[str, Any],
    *,
    strict: bool = False,
) -> tuple[str, tuple[str, ...]]:
    """替换 `{{var}}`。返回 (渲染后文本, 缺失变量名)。

    `strict=True` 时缺变量直接抛 :class:`TemplateRenderError`——
    只给 seed / 判据脚本用，**不要**用在线上调用链上。
    """
    missing: list[str] = []

    def _sub(m: re.Match[str]) -> str:
        name = m.group(1)
        val = _resolve(name, ctx)
        if val is _MISSING:
            if name not in missing:
                missing.append(name)
            return m.group(0)      # 原样保留，便于排障时一眼看出漏了什么
        return _stringify(val)

    out = _VAR_RE.sub(_sub, text or "")

    # ★ 二次扫描：把语法上不认的占位符（中文变量名、嵌套表达式等）
    #   也记进 missing。它们没被替换，等于模型收到了一句带花括号的怪话。
    for m in _LEFTOVER_RE.finditer(out):
        name = m.group(1)
        if name not in missing:
            missing.append(name)

    if strict and missing:
        raise TemplateRenderError(f"模板缺少变量：{', '.join(missing)}")
    return out, tuple(missing)


def build_context(
    *,
    task: str,
    payload_data: Mapping[str, Any] | None = None,
    output_schema: Mapping[str, Any] | None = None,
    glossary: Mapping[str, Any] | None = None,
    few_shot: list[Any] | None = None,
    extra: Mapping[str, Any] | None = None,
    course_context: CourseContext | None = None,
) -> dict[str, Any]:
    """组装渲染上下文。

    ★ payload 里的键**平铺在顶层**，这样模板可以直接写 `{{stem}}`，
      不必写成 `{{payload.stem}}`。同时保留 `payload` / `schema` /
      `glossary` / `few_shot` 几个固定键给模板用。

    ★ 专业变量（`major_name` / `major_*_examples` 等）先以**通用中职专业课**
      默认值铺底（避免模板缺变量），再被 `course_context` 覆盖。模板里的
      专业例句占位符因此永远有值，且不会把机械术语带给非机械课程。
    """
    ctx: dict[str, Any] = dict(payload_data or {})
    ctx.update({
        "task": task,
        "payload": dict(payload_data or {}),
        "schema": dict(output_schema or {}),
        "glossary": dict(glossary or {}),
        "few_shot": list(few_shot or []),
    })
    cc_vars = (course_context or DEFAULT_CONTEXT).prompt_vars()
    for key, value in cc_vars.items():
        if key == "glossary":
            # 调用方显式给的 glossary 优先；没给才用专业档案的术语表
            if not ctx.get("glossary"):
                ctx["glossary"] = dict(value or {})
            continue
        if value not in ("", None):
            ctx[key] = value
        else:
            ctx.setdefault(key, value)
    if extra:
        ctx.update(extra)
    return ctx


def render_template(template, ctx: Mapping[str, Any], *, strict: bool = False) -> RenderedPrompt:
    """渲染一条模板对象。"""
    sys_out, miss_s = render(template.system_prompt, ctx, strict=strict)
    usr_out, miss_u = render(template.user_prompt, ctx, strict=strict)
    missing = tuple(dict.fromkeys((*miss_s, *miss_u)))
    return RenderedPrompt(
        system_prompt=sys_out,
        user_prompt=usr_out,
        template_key=template.key,
        version=int(template.version or 1),
        missing=missing,
        source="org" if template.org_id else "platform",
    )


def resolve_render_glossary(template, course_context: CourseContext) -> dict[str, Any]:
    """本次渲染用哪份术语表。

    ★ 规则（单一事实源）：
      · 能识别出课程/专业上下文 → **用该专业档案的术语表**（含通用兜底），
        这就是「提示词随选中课程专业自动调整」的落点；
      · 完全没有上下文（`fallback`）→ 退回模板自带的 `glossary`；
      · 模板自带的若是基线通用表（`GENERAL_GLOSSARY`），与专业档案一致，
        不会把机械术语带给其它专业。
    """
    tpl_glossary = dict(getattr(template, "glossary", None) or {})
    if course_context.source != "fallback":
        return dict(course_context.profile.glossary)
    if tpl_glossary:
        return tpl_glossary
    return dict(GENERAL_GLOSSARY)


def render_for_request(req, *, org_id: int | None = None, org_name: str = "") -> RenderedPrompt | None:
    """给一个 `AIRequest` 渲染它的模板。没有模板时返回 `None`。

    ★ 不抛异常：调用方（编排器）在拿不到模板时会回退到最小提示词，
      这是允许的状态，但要能被日志发现。

    ★ 2027-01-01：课程/专业上下文（`subject` / `course_code` / `course_name`）
      从 `AIRequest.payload` 解析，注入 `major_*` 变量并按专业替换术语表。
    """
    template = load_template(req.prompt_template_key, org_id=org_id)
    if template is None:
        return None
    course_ctx = course_context_for_request(req, org_id=org_id)
    ctx = build_context(
        task=req.task,
        payload_data=getattr(req.payload, "data", {}) or {},
        output_schema=req.output_schema or template.output_schema or {},
        glossary=resolve_render_glossary(template, course_ctx),
        few_shot=template.few_shot or [],
        course_context=course_ctx,
        extra={
            "org_name": org_name,
            "grade_band": template.grade_band,
            # ★ 不再用 template.subject 覆盖 payload.subject：
            #   模板行的 subject 平台级恒为空串，会把课程名抹成空。
            "subject": (course_ctx.prompt_vars().get("subject")
                        or template.subject or ""),
        },
    )
    rendered = render_template(template, ctx)
    if rendered.missing:
        # ★ 不抛错，但一定要留痕：模板笔误在线上表现为「模型没拿到关键输入」，
        #   最终症状是输出质量下降，事后从结果根本反推不出来。
        logger.warning(
            "提示词模板缺变量 key=%s v=%s 缺失=%s",
            rendered.template_key, rendered.version, rendered.missing,
        )
    return rendered


def render_system_prompt(
    text: str, req, *, org_id: int | None = None,
) -> str:
    """给「调用方显式传入 `ctx.system_prompt`」的路径补上专业变量替换。

    ★ 背景：业务层常用 `PromptTemplateSelector.get_active()` 取出模板的
      `system_prompt` 直接塞进 `CallContext.system_prompt`——这条路**不走**
      `render_for_request`。模板里的 `{{major_*}}` 若只由 `render_for_request`
      替换，就会原样漏给模型。这里用同一份上下文与渲染器兜住。

    ★ 无占位符时原样返回（零开销）；缺变量照常原样保留并记 warning。
    """
    if not text or "{{" not in text:
        return text
    course_ctx = course_context_for_request(req, org_id=org_id)
    ctx = build_context(
        task=req.task,
        payload_data=getattr(req.payload, "data", {}) or {},
        output_schema=req.output_schema or {},
        glossary=course_ctx.profile.glossary,
        course_context=course_ctx,
    )
    out, missing = render(text, ctx)
    if missing:
        logger.warning(
            "系统提示词缺变量 task=%s 缺失=%s", req.task, missing,
        )
    return out
