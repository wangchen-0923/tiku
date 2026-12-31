"""模型分级路由（06 文档 4）。

★ 为什么「分级」而不是「一个模型走天下」：

    · 任务的价值差异极大：`extract_figures` 错一个配图会让整题不可用，
      而 `polish_stem` 差一点只是文字不够漂亮
    · 成本差异同样大

  所以每个任务给一个**候选列表**（从强到弱），
  按顺序尝试，前面的失败/超预算就降级到下一个。

★★ 降级必须留痕（`AIResult.degraded_from`）：
  「这次为什么用了便宜模型」必须可查，否则成本报表与质量报表对不上。
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from typing import Any

from apps.ai.providers import ModelRoute
from apps.common.config import get_config

logger = logging.getLogger(__name__)

#: ★ 部署级路由覆盖的环境变量（见 `_env_routes`）
ENV_ROUTES = "ZF_AI_ROUTES"

#: 环境变量解析缓存（键：原始字符串）。环境变量在进程内不会变，
#: 但测试会改它——所以按**原始值**缓存，值一变就重新解析。
_ENV_ROUTES_CACHE: dict[str, dict[str, list[ModelRoute]]] = {}


# ══════════════════════════════════════════════════════════════
#  能力档
# ══════════════════════════════════════════════════════════════

#: 视觉类任务（队列 p0_critical）
VISION_TASKS: frozenset[str] = frozenset({
    "ocr_question", "extract_figures", "verify_figure_binding",
    # ★ 需求 4（2026-11-10）：框选区域的**视觉**增强识别。
    #   它真的把图发给模型（`SanitizedPayload.images`），所以归这一组：
    #   走 p0_critical 队列、vision 限流桶、视觉模型的超时。
    #   ★ 与 `resegment_question`（文本行表）分开的原因见 `models.AITask`。
    "resegment_vision",
    "ingest_page_vision",
    # ★ P0.5：把答题卡的精确题块图送给模型做卷面转录。
    #   真发图（SanitizedPayload.images），必须走视觉队列/视觉模型。
    "grading_crop_transcribe",
})

#: 文本类任务（只在「新建/编辑题目」阶段使用，C5）
TEXT_TASKS: frozenset[str] = frozenset({
    "polish_stem", "gen_explanation", "design_distractors",
    "calibrate_difficulty", "tag_question", "generate_question", "kb_cite",
    # ★ P1-B 答案反查：生成后、审核前跑，输入是题目本身、输出是「我对答案的判断」。
    #   归这一组是因为它确实发生在题目编辑阶段（C5 的判据不受影响）。
    "verify_answer",
    # ★ P1-1 OCR 校对：发生在**真题框选录入**阶段（识别完 → 存之前）。
    #   它同样「只在题目编辑阶段使用」，所以归这一组是名实相符的。
    #   ★ 不是 `ocr_question` 那一组：校对读的是**已经识别出来的文本**，
    #     不看图、不上传附件，走文本模型与文本限流。
    "proofread_ocr",
    # ★ A3/A4（2026-11-01）：题干按真题风格改写、解析优化。
    #   两者都发生在**题目编辑阶段**（导入校对页），输入文本、输出文本，
    #   与润色同类，所以归这一组；不归视觉、不归检索。
    "polish_stem_style",
    "optimize_explanation",
    # ★ 第六轮第 7 项：单题重切发生在**导入核对页**（老师重框一块再让
    #   AI 判「这块是什么」），输入是已识别好的行表、输出是文本字段，
    #   与润色同类，所以归这一组；不归视觉（不重新读图）。
    "resegment_question",
    # ★ 需求 2（2026-11-10）：选项/答案的**格式规范**。
    #   输入是已识别好的文本、输出是同一份文本的规范写法 —— 不看图、
    #   不上传附件、不改写内容，所以归文本组（文本模型 + 文本限流）。
    "format_fields",
})

#: 检索类
RETRIEVAL_TASKS: frozenset[str] = frozenset({"embed_text"})

#: 知识库导入类（需求 3 / `P1-18c`）。
#:
#: ★★ 为什么单独一组，而不是塞进 `TEXT_TASKS`：
#:
#:   `TEXT_TASKS` 的定义是「只在**新建/编辑题目**阶段使用（C5）」——
#:   而文档拆条归类发生在**知识库导入**阶段：它既不读题目，
#:   也不写题目，产出的是知识库条目候选。混进 `TEXT_TASKS` 会让
#:   「哪些任务受 C5（AI 只在题目编辑阶段介入）约束」这个问题
#:   失去一个可机械判定的答案。
#:
#: ★ 它仍归 `text` 桶（`bucket_of`）与 `p1_generate` 队列：输入是文本，
#:   产出是文本，走的是同一套文本模型与限流。
KB_IMPORT_TASKS: frozenset[str] = frozenset({
    "parse_kb_document",
    # ★ 切块前的原文整理；同样发生在知识库导入阶段，走文本模型。
    "normalize_kb_source",
    # ★ 2026-12-06（方案 49 §B3）：链路优化的三个新场景。
    #   都发生在**知识库导入/治理**阶段，既不读也不写题目，
    #   所以归这里而不是 TEXT_TASKS（后者语义是「只在题目编辑阶段」）。
    "mount_kb_block",      # 知识卡语义回挂（卡 ↔ 块）
    "split_kb_boundary",   # 切块边界语义确认（合并/保持）
    "revise_kb_source",    # 原文修订（只治 B/C 级块）
    # ★ 2026-12-06（方案 51）：依据出处重构卡正文，只产候选。
    "reforge_kb_entry",
    # ★ 2026-12-07（方案 51 §五 第 ③ 环）：复核「段落 → 卡」的匹配是否成立。
    #   同属知识库导入/治理阶段，不读也不写题目。
    "match_kb_entry",
})

#: 批改后的学情判定类（U32 错因判定）。
#:
#: ★★ 为什么不塞进 `TEXT_TASKS`：那句定义是「只在**新建/编辑题目**阶段
#:   使用（C5）」，而错因判定发生在**学生交了卷、机器/老师已经给过分之后**。
#:   两者唯一的共同点是「输入输出都是文本」——把它算进 C5 的约束范围，
#:   会让「AI 在题目编辑阶段之外介入了吗」这个问题失去可机械判定的答案。
#:
#: ★ 它也**不是**生成类：不产出新内容，只对既有作答下判断。
#:   所以它的产出必须带 `tag_source=AI` 并且**不进正式统计**
#:   （见 `apps/grading/error_tags.py`）。
GRADING_TASKS: frozenset[str] = frozenset({
    "judge_error_tag",
    # ★ 填空等价判定（P0-1）：与错因判定同属「批改后」的文本判定，
    #   不塞进 C5「只在题目编辑阶段介入」的 TEXT_TASKS。
    #   2026-11-20 接通：原先这个 task 在 AITask 里有定义、却没注册进
    #   ALL_TASKS，任何以它发起的调用都会在 `routes_for` 抛 ValueError。
    "fill_blank_equiv",
    #: ★ P1：主观题逐评分点建议分（评分建议，不是判分）。
    "subjective_score_suggest",
})

PAPER_TASKS: frozenset[str] = frozenset({
    "plan_paper_blueprint",
    "audit_paper_semantics",
    "generate_variant_question",
    "explain_paper_design",
})

#: 全部任务
ALL_TASKS: frozenset[str] = (
    VISION_TASKS | TEXT_TASKS | RETRIEVAL_TASKS | KB_IMPORT_TASKS
    | GRADING_TASKS | PAPER_TASKS
)

#: 「贵」任务：限流更严、额度优先级更低
EXPENSIVE_TASKS: frozenset[str] = frozenset({
    "generate_question", "extract_figures", "ocr_question",
})

#: 引用覆盖豁免任务（设计文档 6.5 L3）：
#: 「除纯文本润色类任务外，引用覆盖率必须 > 0」。
#:
#: ★ `polish_stem` 在豁免名单里是合理的——润色不需要引证。
#:   但 `generate_question` **不在**豁免名单里：AI 生题必须有知识库依据。
CITATION_EXEMPT_TASKS: frozenset[str] = frozenset({
    "polish_stem", "calibrate_difficulty", "embed_text", "ocr_question",
    "extract_figures", "verify_figure_binding", "tag_question",
    # ★ `parse_kb_document`（P1-18c）：它引证的对象是**上传的那份文档**
    #   （`source_ref` 指回原文），不是知识库条目——按定义就没有
    #   「引用覆盖率」可算。放进豁免名单是为了让口径自洽：
    #   否则 `citation_required()` 会为它返回 True，而没有任何代码
    #   真的去校验它的引用。
    "parse_kb_document",
    # ★ 原文整理只清洗抽取文本，不引知识库条目。
    "normalize_kb_source",
    # ★ 匹配复核的输入是「段落 + 给定卡清单」，产出是 MATCH/MISMATCH，
    #   不检索也不引用知识库条目。
    "match_kb_entry",
    # ★ `judge_error_tag`（U32）：判定依据是「题目 + 标准答案 + 学生答案」，
    #   这三样都是**同一次批改里已经在手上的内容**，不需要检索知识库。
    #   放进豁免名单是为了让口径自洽：否则 `citation_required()` 会为它
    #   返回 True，而没有任何代码真的去校验它的引用。
    "judge_error_tag",
    # ★ `verify_answer`（P1-B）：输入就是**这道题自己**（题干 + 选项），
    #   要它独立作答，不需要任何知识库依据。若留在要求引用的名单里，
    #   「引用覆盖率」会把它算成一条永远为 0 的记录，凭空拉低指标。
    "verify_answer",
    # ★ `proofread_ocr`（P1-1）：判定依据是**这段文字本身**——
    #   「末」是不是「未」写错，答案在字形里，不在知识库里。
    #   ★ 它与 `polish_stem` 同族（都是纯文本加工），豁免理由也相同；
    #     留在要求引用的名单里只会凭空拉低覆盖率。
    "proofread_ocr",
    # ★ `resegment_question`（第六轮第 7 项）：输入是老师**框住的那一段文字**
    #   本身——「这块是题干还是整题」由文本形态决定，与知识库无关。
    #   不进豁免名单的话，`citation_required()` 会为它返回 True，
    #   而没有任何代码去校验它的引用，覆盖率被凭空拉低。
    "resegment_question",
    # ★ 需求 4（2026-11-10）：视觉增强识别。输入只有「框内图像 + 行表」，
    #   判定依据在像素里，与知识库无关 —— 与 `ocr_question` 同一豁免理由。
    "resegment_vision",
    "ingest_page_vision",
    # ★ 需求 2（2026-11-10）：格式规范只回答「这个写法对不对」，
    #   依据是排版规范，不是知识库条目。
    "format_fields",
    # ★ P0（2026-11-20）：填空等价判定。输入是「题干 + 标准答案 + 学生答案」，
    #   三者都在同一次批改里已经在手上，不需要检索知识库。
    "fill_blank_equiv",
    # ★ P0.5（2026-11-20）：卷面题块转录。输入就是**那块卷面图**，
    #   要它把字认出来，与知识库无关。
    "grading_crop_transcribe",
    # ★ 方案 64 智能组卷辅助（蓝图规划 / 语义审校 / 变式生成 / 命题说明）
    "plan_paper_blueprint",
    "audit_paper_semantics",
    "generate_variant_question",
    "explain_paper_design",
})


# ══════════════════════════════════════════════════════════════
#  ★ 路由表
# ══════════════════════════════════════════════════════════════

#: 任务 → 候选列表（**从强到弱**，按序降级）。
#:
#: ★ 这里的模型名是**占位**：真实模型名随厂商迭代，硬编码进代码
#:   会让升级模型变成一次代码改动。生产环境应通过
#:   `ai.routing.<task>` 配置覆盖（机构可指定自己的模型）。
#:   本表是「平台默认」，也是测试与开发的可用默认值。
DEFAULT_ROUTES: dict[str, list[ModelRoute]] = {
    # ── 视觉类：优先强模型，配图错了整题不可用 ──
    "ocr_question": [
        ModelRoute("echo", "vision-strong", 3.0, 9.0),
        ModelRoute("echo", "vision-fast", 1.0, 3.0),
    ],
    "extract_figures": [
        ModelRoute("echo", "vision-strong", 3.0, 9.0),
        ModelRoute("echo", "vision-fast", 1.0, 3.0),
    ],
    "verify_figure_binding": [
        ModelRoute("echo", "vision-strong", 3.0, 9.0),
        ModelRoute("echo", "vision-fast", 1.0, 3.0),
    ],
    # ── 文本类 ──
    "polish_stem": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    # ★ A3/A4（2026-11-01）：同样两档。占位候选与 `polish_stem` 一致，
    #   机构配了 Key 时会被 `_routes_from_credential` 换成真实厂商。
    "polish_stem_style": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "optimize_explanation": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "gen_explanation": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "design_distractors": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "calibrate_difficulty": [
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "tag_question": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    # ★ AI 生题只用强模型：生题质量直接决定老师是否继续用这个功能
    "generate_question": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    "kb_cite": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    # ★ 答案反查用强模型：它的产出是「对/错」二值判断，
    #   弱模型倾向顺着题干给答案（同源偏差），比不查更糟。
    "verify_answer": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ★★ OCR 校对**只用强模型，且不降级**：
    #
    #   它的产出是「原文字符偏移 + 改成什么」，一旦模型看错，
    #   轻则漏纠、重则把**对的字改错**（形近字校对最典型的失效模式）。
    #   而老师是「逐条点采纳」的——一条错误的建议会让他开始怀疑所有建议，
    #   之后就一路点「忽略」，这个功能等于白做。
    #
    #   ★ 宁可「这次校对不可用」（写 `AI_PROOFREAD_UNAVAILABLE`、不阻塞录入），
    #     也不要降级到快模型产出一堆看着像真的错改。
    "proofread_ocr": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ── 单题重切（第六轮第 7 项）──
    #
    # ★ 与 `proofread_ocr` 的「不降级」不同，这里**允许降级**，理由是
    #   错误**可见**：重切结果只进预览，老师要在同一屏里比对「框住的原文」
    #   与「AI 给出的题干/选项」，再决定采纳。校对那条之所以不许降级，
    #   是因为形近字改错「看着是对的」——这条不存在那个失效模式。
    #
    # ★ 但**不降到最便宜的档**：重切要把「这块是题干、这块是选项」分开，
    #   弱模型最常见的错法是把 A/B/C/D 抄进题干（`manual.recognize`
    #   里那块 `opt_lines` 扣减就是为这件事写的），题干脏了很难一眼看出。
    "resegment_question": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    # ── 视觉增强识别（2026-11-10 需求 4）──
    # ★ 只配**能看图的档**（vision-strong / vision-fast），不降到文本模型：
    #   降到文本模型等于把「增强识别」悄悄变回普通 OCR，而界面上还写着
    #   「AI 增强识别」—— 那种不一致老师永远查不出来。
    # ★ 允许降到 vision-fast：框选区域是**已经切好的**一小块，
    #   不像整页识别那样要处理版式，快档的识别率够用。
    "resegment_vision": [
        ModelRoute("echo", "vision-strong", 3.0, 9.0),
        ModelRoute("echo", "vision-fast", 1.0, 3.0),
    ],
    "ingest_page_vision": [
        ModelRoute("echo", "vision-strong", 3.0, 9.0),
        ModelRoute("echo", "vision-fast", 1.0, 3.0),
    ],
    # ── 选项/答案格式规范（2026-11-10 需求 2）──
    # ★ 允许降到快档：只做「标点/空格/单位/公式写法」的统一，
    #   不需要推理；判错也是**可见**的（老师在弹窗里逐条比对后采纳）。
    "format_fields": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    # ── 知识库导入（P1-18c）:拆条 + 归类，错一条只坏一条，允许降级 ──
    "parse_kb_document": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    # ★ 2026-12-06（方案 51）：依据出处重构卡正文。产出要直接进候选、
    #   采纳后成为教学依据，所以先强模型；失败可降一档，但类型/正文校验不过就不入库。
    "reforge_kb_entry": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    # ★ 2026-12-05：原文整理会决定后续所有块的边界，**只用强模型**。
    #   整理错一处，整份资料的证据链都会带错；不允许降级。
    # ★ 2026-12-07（方案 51 §五 第 ③ 环）：复核「这段讲的是不是这张卡」。
    #   **只用强模型、不允许降级**：判错会把段动作从 UPDATE 降成 NEW
    #   （或反过来），后果是教师的教学依据被换成另一段原文，且界面上
    #   看不出来——这种错不该由"便宜模型猜一次"来决定。
    "match_kb_entry": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    "normalize_kb_source": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ── 批改后的学情判定（U32）──
    # ★ 用强模型：判错因要读懂「学生为什么这么写」，比润色难得多。
    #   判错的代价也高——错因会直接指向老师的教学补救动作。
    "judge_error_tag": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ── 填空等价判定（P0-1）：短文本判等，强模型更稳；
    #   `routes_for` 的「默认全 echo → 改用机构 Key」分支对它同样生效。 ──
    "fill_blank_equiv": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ── P1 主观题建议分：文本为主，但允许带精确题块图（学生手写看不清时） ──
    #   ★ 配 vision 档在前：这道题的核心难点常常是「学生写了什么」，
    #     而不是「写了之后怎么判」。只给文本会丢掉手写信息。
    "subjective_score_suggest": [
        ModelRoute("echo", "vision-strong", 3.0, 9.0),
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ── P0.5 卷面题块转录：只配能看图的档，降到文本等于没看图却说看了。 ──
    "grading_crop_transcribe": [
        ModelRoute("echo", "vision-strong", 3.0, 9.0),
        ModelRoute("echo", "vision-fast", 1.0, 3.0),
    ],
    # ── 知识库治理（2026-12-06）──
    # ★ 全部走强模型：判「这句原文是否支撑这条卡」比润色难得多，
    #   判错的代价是证据链指向错处（界面还显示"已溯源"）。
    "mount_kb_block": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    "split_kb_boundary": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    "revise_kb_source": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ── 智能组卷辅助（方案 64）──
    "plan_paper_blueprint": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "audit_paper_semantics": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "generate_variant_question": [
        ModelRoute("echo", "text-strong", 2.0, 6.0),
        ModelRoute("echo", "text-fast", 0.5, 1.5),
    ],
    "explain_paper_design": [
        ModelRoute("echo", "text-fast", 0.5, 1.5),
        ModelRoute("echo", "text-strong", 2.0, 6.0),
    ],
    # ── 检索类：向量化用最便宜的 ──
    "embed_text": [
        ModelRoute("echo", "embed-small", 0.05, 0.0),
    ],
}


@dataclass
class RoutingDecision:
    """一次路由的结果。"""

    route: ModelRoute
    #: 候选列表里被跳过的（降级留痕）
    degraded_from: list[str]
    #: 被跳过的原因
    reasons: list[str]

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_from)


def _env_routes() -> dict[str, list[ModelRoute]]:
    """解析 `ZF_AI_ROUTES`（部署级路由覆盖）。

    ★★ 为什么需要它：`DEFAULT_ROUTES` 里所有候选都是 `echo`（不联网的回声
      适配器）。要让某个任务走**真实厂商**，就必须有办法在不改代码的前提下
      换掉候选列表——否则「接上真厂商」这件事需要改 `routing.py` 并重新发布。

    格式（JSON 对象，值为**候选数组**，从强到弱）：

        ZF_AI_ROUTES='{"generate_question":[{"provider":"openai_compat",
            "model":"deepseek-chat","price_in_per_m":1.0,"price_out_per_m":2.0}]}'

    · `provider` 必须是已注册的 provider 名（`openai_compat` / `echo`），
      否则 `pick_route` 会在第 2 步把它跳过并降级（不会静默用错厂商）
    · `model` 必填；`price_in_per_m` / `price_out_per_m` 缺省 0.0
      （★ 单价为 0 会让预算降级失效，生产环境必须填真实单价）
    · 未知任务名会导致整份环境变量被忽略（见下）

    优先级：`extra`（本次调用显式传入）> **环境变量** > 机构配置 > 平台默认。

    ★★ 解析失败（非法 JSON / 未知任务名 / 缺 model）时**忽略整份覆盖并
      记 error 日志**，而不是抛异常：`pick_route` 在编排层的主路径上，
      让一个环境变量拼写错误把「AI 能力整体打挂」不划算。
      平台默认（echo）会兜底，且日志里指明原因。
    """
    raw = (os.environ.get(ENV_ROUTES) or "").strip()
    if not raw:
        return {}
    cached = _ENV_ROUTES_CACHE.get(raw)
    if cached is not None:
        return cached
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("顶层必须是 JSON 对象 {task: [route, ...]}")
        out: dict[str, list[ModelRoute]] = {}
        for task, rows in parsed.items():
            if task not in ALL_TASKS:
                raise ValueError(f"未知任务 {task!r}（可选 {sorted(ALL_TASKS)}）")
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"任务 {task!r} 的候选必须是非空数组")
            routes: list[ModelRoute] = []
            for row in rows:
                routes.append(ModelRoute(
                    provider=str(row.get("provider", "echo")),
                    model=str(row["model"]),
                    price_in_per_m=float(row.get("price_in_per_m", 0.0)),
                    price_out_per_m=float(row.get("price_out_per_m", 0.0)),
                ))
            out[task] = routes
    except Exception as exc:  # noqa: BLE001 - 配置错误不拖垮编排主路径
        logger.error(
            "%s 解析失败，忽略该覆盖并回落平台默认路由：%s（原始值 %.200s）",
            ENV_ROUTES, exc, raw,
        )
        out = {}
    _ENV_ROUTES_CACHE[raw] = out
    return out


def routes_for(task: str, *, org=None, extra: dict | None = None) -> list[ModelRoute]:
    """取某任务的候选列表。

    优先级：`extra`（本次调用显式传入）> `ZF_AI_ROUTES` 环境变量
            > 机构配置 > 平台默认。

    ★ 没有走 `get_config("ai.routing.<task>")`：那要求把每个任务的
      路由表都登记进 `DEFAULTS`，而模型名会随厂商迭代频繁变化，
      登记一次改一次。机构级覆盖走 `extra`（由调用方从
      `org.ai_config["routing"][task]` 读出后传入）。
    """
    if task not in ALL_TASKS:
        raise ValueError(
            f"未知任务 {task!r}，可选 {sorted(ALL_TASKS)}"
        )
    src = None
    env_routes = _env_routes() if not (extra and task in extra) else {}
    if extra and task in extra:
        src = extra[task]
    elif task in env_routes:
        # ★ 环境变量是**部署级**覆盖：优先级高于机构配置
        #   （否则「想让这台机器调真厂商」会被机构的 echo 配置压回去）
        return list(env_routes[task])
    elif org is not None:
        cfg = getattr(org, "ai_config", None) or {}
        if isinstance(org, dict):
            cfg = org.get("ai") or org.get("ai_config") or {}
        src = (cfg.get("routing") or {}).get(task)

    if src:
        return [
            ModelRoute(
                provider=str(r.get("provider", "echo")),
                model=str(r["model"]),
                price_in_per_m=float(r.get("price_in_per_m", 0.0)),
                price_out_per_m=float(r.get("price_out_per_m", 0.0)),
            )
            for r in src
        ]
    default = list(DEFAULT_ROUTES.get(task) or [])
    # ★★ 机构配了 Key，却仍然路由到 echo —— 这是 A1「勾了 AI 却没产出」的
    #   最根本的一层（2026-11-01 实测）。
    #
    #   `DEFAULT_ROUTES` 里所有候选的 provider 都是 `echo`（见该表注释：
    #   它是「测试与开发的可用默认值」）。而 `orchestrator` 解析自带 Key 时是
    #   `creds.resolve(provider=decision.route.provider)` —— provider 是 echo，
    #   于是**永远匹配不到**用户配的 openai_compat 那行凭据，
    #   顺理成章地回落到平台凭据 → 没有平台凭据 → echo 桩。
    #   表现：系统设置里「连接正常」、导入页 AI 一项都不写入。
    #
    #   修法：默认表全是 echo、而机构确实有一把 ACTIVE 的 Key 时，
    #   用**那把 Key 的厂商与模型**替换默认路由。
    #   · 有 `ai_config.routing` 或 `ZF_AI_ROUTES` 的机构不受影响
    #     （它们在上面已经 return 了）；
    #   · 没配 Key 的机构也不受影响（`_routes_from_credential` 返回空）。
    if org is not None and default and all(
            r.provider == "echo" for r in default):
        from_cred = _routes_from_credential(task, org)
        if from_cred:
            return from_cred
    return default


def _routes_from_credential(task: str, org) -> list[ModelRoute]:
    """机构有 ACTIVE 凭据时，按该凭据给出路由（见 `routes_for` 末尾的说明）。

    ★ 价格记 0：用自带 Key 的调用 `uses_own_key=True`，本来就不计费
      （见 `orchestrator` 的 ② / ③ 步）。写一个猜测价反而会让
      「成本报表」出现不属于平台支出的数字。
    ★ 只取机构级（`scope=ORG`）那一行：路由是**机构级**决策，
      个人 Key 属于「这个人愿意自己付钱」，由 `resolve()` 在处理调用时按
      provider 再匹配一次，这里不替任何个人做决定。
    """
    org_id = getattr(org, "id", None) or (org.get("id") if isinstance(org, dict) else None)
    if not org_id:
        return []
    try:
        from apps.ai.providers import catalog
        from apps.billing.models import ApiCredential

        cred = (
            ApiCredential.objects.for_org(int(org_id))
            .filter(scope="ORG", user__isnull=True, status="ACTIVE")
            .exclude(vendor="").exclude(provider="")
            .order_by("-id")
            .first()
        )
        if cred is None:
            return []
        model = catalog.model_for(cred.vendor, cred.model)
    except Exception:  # noqa: BLE001
        # ★ 这里**不能**抛：路由失败会让所有 AI 任务报错，
        #   而「凭据表有问题」不该拖垮整个 AI 链路。降级到默认（echo）
        #   并留日志；表现是「AI 不可用」，可排查。
        logger.exception("按机构凭据生成路由失败 task=%s org=%s", task, org_id)
        return []
    return [ModelRoute(provider=cred.provider, model=model,
                       price_in_per_m=0.0, price_out_per_m=0.0)]


def pick_route(
    task: str,
    *,
    org=None,
    budget_left_yuan: float | None = None,
    est_input_tokens: int = 0,
    est_output_tokens: int = 0,
    skip: list[str] | None = None,
    candidates_override: list[ModelRoute] | None = None,
) -> RoutingDecision:
    """按候选列表挑一个可用路由（06 文档 4.2）。

    ★★ 降级逻辑：

      1. 跳过 `skip` 里的（已被判定失败/额度不足的候选）
      2. 跳过注册表里**不存在**的 provider（配置错了要能降级，
         而不是整个能力挂掉）
      3. 预算不足时**跳过贵模型**，用便宜的兜底
      4. **全部跳过时抛错**——不能「随便用一个」，那会让
         「贵任务用了便宜模型」这件事无声发生

    ★★ 成本估算必须**逐候选**做（用该候选自己的单价）：

      给 `est_input_tokens` 而不是一个共用的「预估成本」。
      共用一个数会让降级失效——预估值偏大时贵的便宜的**一起**被跳过。
      实测：给 0.001 元预算时两个候选都被拒，因为共用的估算是 0.01 元。

    ★ 抛错而不是兜底到底：全部候选都不可用时，
      正确行为是**告诉调用方这个能力暂时不可用**，
      而不是产出一个质量不明的结果。

    ★★ `candidates_override`：调用方**显式指定**候选（P1 双评用）。

      为什么必须另开一个入参，而不是「在 DEFAULT_ROUTES 里写两条」：

        `routes_for()` 返回的候选列表语义是「预算不足时换便宜档」，
        不是「依次把每个都调一遍」。双评要的是后者——同一道题、
        两个不同 model 各评一次。把它塞进候选列表只会被 `break`
        取走第一条，然后误以为「配了两条就是双评了」。

      给定时**绕过 `routes_for()`**（含 `task not in ALL_TASKS` 校验），
      任务名仍由调用方保证合法——因为限流桶与超时仍按 `task` 取。
    """
    from apps.ai.providers import registered

    skips = set(skip or [])
    known = set(registered())
    candidates = (
        list(candidates_override)
        if candidates_override
        else routes_for(task, org=org)
    )

    reasons: list[str] = []
    picked: ModelRoute | None = None
    degraded: list[str] = []

    for r in candidates:
        label = f"{r.provider}:{r.model}"
        if label in skips:
            degraded.append(label)
            reasons.append(f"{label} 已在本轮失败，跳过")
            continue
        if r.provider not in known:
            degraded.append(label)
            reasons.append(f"{label} 未注册 provider，跳过")
            continue
        if budget_left_yuan is not None:
            est = r.estimate_cost(
                est_input_tokens=est_input_tokens,
                est_output_tokens=est_output_tokens,
            )
            if est > budget_left_yuan:
                degraded.append(label)
                reasons.append(
                    f"{label} 预计 {est:.6f} 元 > "
                    f"剩余预算 {budget_left_yuan:.6f} 元，跳过"
                )
                continue
        picked = r
        break

    if picked is None:
        raise RuntimeError(
            f"任务 {task} 无可用模型候选（候选 {len(candidates)} 个）"
            + ("：" + "；".join(reasons) if reasons else "")
        )
    return RoutingDecision(
        route=picked, degraded_from=degraded, reasons=reasons
    )


def timeout_for(task: str, *, org=None) -> int:
    """任务超时（秒）。视觉类更宽松——图片上传与推理都慢。"""
    if task in VISION_TASKS:
        return int(get_config("ai.timeout_vision", org=org))
    if task in EXPENSIVE_TASKS:
        return int(get_config("ai.timeout_generate", org=org))
    return int(get_config("ai.timeout_text", org=org))


def queue_for(task: str) -> str:
    """任务归属的 Celery 队列。

    ★ 只有三个队列可用（架构约定）：
        p0_critical  视觉类（配图识别等，用户在前台等）
        p1_generate  生成类（AI 能力调用）
        p2_recompute 重算类（批量、夜间）
    """
    if task in VISION_TASKS:
        return "p0_critical"
    if task in RETRIEVAL_TASKS:
        return "p2_recompute"
    return "p1_generate"


def citation_required(task: str) -> bool:
    """该任务是否要求引用覆盖（L3 校验）。

    ★ 只在**生成/引证类**任务上要求；润色类豁免
      （设计文档 6.5 L3：「除纯文本润色类任务外，引用覆盖率必须 > 0」）。
    """
    return task not in CITATION_EXEMPT_TASKS
