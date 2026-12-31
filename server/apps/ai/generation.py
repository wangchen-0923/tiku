"""AI 生题（`generate_question`）：知识点 + 知识库依据 → DRAFT 题目。

★★ 这个模块补的是整个链路里**唯一缺的那一段**。

    U28b 时 `apps/ai/views.py:_enqueue_generation` 只回一个受理凭据
    （`wired: False`），因为缺「AI 输出 → `Question` 结构」的映射。
    缺这一段时如果硬建一个 task，会得到**假成功**：
    队列里有消息、`/api/v1/tasks/{id}/` 返回 SUCCESS、界面显示「已完成」，
    而题库里一道题都没有。这比明确返回「未接线」更难查。

## 四条不可让步的约束

1. **入口仍走 `invoke_with_kb_gate`，但数量门禁已取消（D7）。**
   `check_kb_gate()` 恒放行；0 条或少于阈值只给 `kb_warning` 软提示，
   不再拒绝生成。条目改六段结构后，条数不再是质量信号：1 条完备条目
   优于 4 条把同一段拆开、标题带序号的旧条目。
   ★ 有条目时仍强制引证（P1-A）；0 条时无从引证，改由 warning 明示风险，
   不允许靠「静默失败」变相恢复门禁。

2. **落库恒 `status=DRAFT` + `source_type=AI_GENERATED`。**
   这是「DRAFT 不可组卷」保证的落点：AI 生成的题必须经老师审核才能进试卷。
   ★ 本模块**不接受** `status` 参数 —— 少一个参数，就少一处被人传成
     `APPROVED` 的可能。

3. **查重命中算失败项，不吞。**
   AI 极容易生成与题库已有题高度相似的题。`create_question` 的精确查重
   （题干哈希）命中时会抛 `QUESTION_DUPLICATE`。这里把它记成一条失败项
   并给出重复的题目 id —— 老师需要知道「我要 5 道、只成了 3 道、2 道和已有题重复」，
   而不是一个笼统的「部分失败」。

4. **每道题必须申报依据（引证契约，P1）。**
   注入 ≠ 依据：把 6 条条目塞进 payload，系统**无法区分**「模型用了条目」
   和「模型无视条目编了一道」。于是 `adopted_count` 全 0、`weight` 全 1.00，
   知识库在数据上完全看不出被用过。

   契约的做法是让模型逐题申报「我用了哪几条」（`cited_entry_ids`）
   和「哪句原文支撑它」（`evidence_quote`），由**服务端**校验：
     · 申报的 id 必须是本次**注入过**的 id（越界过滤掉，不静默接受）；
     · quote 必须在所引条目的**完整正文**里子串命中（用截断前的正文比对，
       否则落在第 1501 字之后的证据会被误判成编造）。

   ★ 校验用的是 `restored_data()` 之后的内容（本次调用的 payload 是脱敏的，
     模型回抄的 quote 里带 token；不还原就永远匹配不上）。

## 为什么一次调用生成 N 道，而不是调 N 次

   逐道调用要把 system prompt + 知识库条目重复送 N 遍（生题的 payload
   主要是知识库正文，单次可能上千字）。count=5 时 token 成本约为一次调用的
   3–4 倍，而模型在多题一次生成时反而更容易保持难度一致。

   代价是「一次失败全失败」—— 但 AI 调用整体失败本来就没有「部分生成」
   这回事（超时/限流/结构不合法都是整次调用级的）。

## 为什么不传幂等键（与 `explain_service` 的差异，已同步那边注释）

   幂等键格式固定为 `<task>:<business_id>:<prompt_version>`，生题**没有**
   「题目 id」这个业务对象可用。而老师对生题的预期是「不满意就再点一次，
   换一批候选」—— 加幂等键会让第二次点击拿回**一模一样的题**，
   表现为「重新生成按钮坏了」。

   防浪费改由两件事承担：`count` 上限 10、以及调用方传 `max_cost_yuan`。

★ 不做的事：不猜难度（模型给的 difficulty 只作初值，老师可改）；
  不自动关联知识点以外的章节；不做配图（`has_figure=False`，
  需要图的题由老师在编辑页补，见定稿 B-04 的配图门禁）。
"""

from __future__ import annotations

import logging
import unicodedata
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
from apps.common import task_runs
from apps.common.config import get_config
from apps.common.constants import (
    QuestionSourceType,
    QuestionType,
    SUB_QUESTION_HOST_TYPES,
)
from apps.common.exceptions import ErrorCode, ZfError

logger = logging.getLogger(__name__)

#: 本功能的 AI 任务名（`AITask` 里有这个值，不自造字符串）
TASK = AITask.GENERATE_QUESTION

#: 提示词模板 key。★ 模板中心没有这一行时**回落内置提示词**，
#: 但仍把 key 记进 `ai_call_log` —— 「这次用的哪版提示词」必须可复现。
PROMPT_KEY = "generate_question.v1"

#: 知识库条目在提示词里的截断长度（标题 + 正文）
MAX_KB_ENTRY_CHARS = 1500
#: ★ P2 引文口径：模型必须能看到教材原文块，才能逐字引用它。
#:   每条最多注入 2 块、每块 800 字，避免把生题输入撑爆；
#:   服务端复核用的是完整块（见 `_verify_quote_p2`），截断只影响模型可见范围。
MAX_SOURCE_BLOCKS_PER_ENTRY = 2
MAX_SOURCE_BLOCK_CHARS = 800

#: 题干上限（字符）。超过的**整题判失败**，不静默截断 ——
#: 截断的题干会变成一道语义残缺的题，比没有更糟。
MAX_STEM_CHARS = 2000

#: 难度默认值（1–5 的中位）。模型没给时用它。
DEFAULT_DIFFICULTY = 3.0

# ══════════════════════════════════════════════════════════════
#  figure_spec（B5）：模型声明「这道题需要什么图」
# ══════════════════════════════════════════════════════════════
#
# ★★ 为什么必须有这个字段，而不是继续「AI 不碰图」：
#
#    改之前 system prompt 第 2 条写的是「不允许出现『如图所示』而实际没有图」。
#    这条规则的实际效果不是「题都自洽」，而是**模型干脆不出需要图的题** ——
#    机械制图、机构简图、零件图这些课的题，几乎全部要配图才能成立。
#    于是 AI 生成在这个专业方向上等于不可用。
#
# ★ 但 AI **不生成图**（24 号文档 §4.2 / 25 号 §五-7）。它只能声明需求，
#   图由老师从图库选（F1 底图 / F3 图族）。所以这个字段是**待办事项**，
#   不是图片内容 —— 别哪天顺着它加一个「AI 画图」。
#
# ★★ 落点为什么是 `source_ref.figure_spec` 而不是新建字段：
#    它是**本次生题的元信息**，跟着这次 AI 调用走，不该占据题目表的一列；
#    且它是「可选、可缺、老题没有」的形态，加字段要迁移 + 所有读路径判空。
#    代价：想按「哪些题还缺配图」查询时得走 JSON 键查找
#    （`source_ref__figure_spec__needed=True`，PG jsonb / SQLite 都支持）。
#    这一点在 P3 做「配图待办」列表时再评估要不要提列。

#: `figure_spec.kind` 的两档，与 `QuestionImage.attach_point` 的前缀一一对应：
#:   `STEM`      → `attach_point="STEM"`（题干配 1 张图）
#:   `OPTION`    → `attach_point="OPTION_A~D"`（四个选项各一张，即 F3 图族）
FIGURE_KIND_STEM = "STEM"
FIGURE_KIND_OPTION = "OPTION"

#: `figure_spec.source`：这份需求从哪来。
#:   `MODEL`      模型自己声明的（可以据此引导老师配图）
#:   `UNDECLARED` 题干命中了提图关键词，但模型没声明要什么图
#:                → 不猜，如实告诉老师「这题提到图但没说清要什么」
FIGURE_SOURCE_MODEL = "MODEL"
FIGURE_SOURCE_UNDECLARED = "UNDECLARED"

#: 「这道图怎么画」的描述上限。★ 截断而不是拒题：描述是给老师看的提示，
#: 不参与任何门禁，缺一半也照样有用。
MAX_FIGURE_DESC_CHARS = 300

#: 图上要标注的符号个数上限（A/B/C/D、φ、σ 这类）。
MAX_FIGURE_LABELS = 8

#: `subject_shape`（图上画的是什么零件/机构）的长度上限。
#: ★ 这一维是**图族匹配的键**（`FigureFamily.subject_shape` 同族必须一致），
#: 所以它比 description 重要得多：没有它，P3 的「按需求找族」无从做起。
MAX_SUBJECT_SHAPE_CHARS = 60

#: `figure_spec.kind` 的中文说法 → 枚举值。
#: ★ schema 里给了 enum，但模型用中文答同一件事是可预期的（它的世界是中文）。
#:   与 `_COGNITIVE_ALIASES` 同性质：只收**同义**，不收需要猜的近义。
_KIND_ALIASES = {
    "题干": FIGURE_KIND_STEM, "题干图": FIGURE_KIND_STEM,
    "配图": FIGURE_KIND_STEM, "图片": FIGURE_KIND_STEM,
    "选项": FIGURE_KIND_OPTION, "选项图": FIGURE_KIND_OPTION,
    "图片选项": FIGURE_KIND_OPTION,
}

#: `figure_type` 的中文说法 → 枚举值。
#: ★ 「结构图→装配图」这类**需要判断**的不收：填错会让图库按错误条件筛出
#:   一批无关的图，比留空更费老师的时间（留空至少是「你自己看一眼」）。
_FIGURE_TYPE_ALIASES = {
    "装配图": "ASSEMBLY", "装配": "ASSEMBLY",
    "零件图": "PART", "零件": "PART",
    "机构简图": "KINEMATIC", "机构运动简图": "KINEMATIC", "机构图": "KINEMATIC",
    "剖视图": "SECTION", "剖视": "SECTION",
    "公差标注": "TOLERANCE", "公差": "TOLERANCE",
    "工艺流程图": "PROCESS", "工艺图": "PROCESS", "工序图": "PROCESS",
    "三视图": "THREE_VIEW", "投影图": "THREE_VIEW",
    "仪器读数": "INSTRUMENT", "量具读数": "INSTRUMENT", "仪器": "INSTRUMENT",
    "原理/电路图": "SCHEMATIC", "原理图": "SCHEMATIC", "电路图": "SCHEMATIC",
    "图表曲线": "CHART", "图表": "CHART", "曲线图": "CHART",
    "通用配图": "OTHER", "其他": "OTHER", "配图": "OTHER",
}

#: `view_kind` 的中文说法 → 枚举值。★ 「轴测」常被写成「立体图」。
_VIEW_KIND_ALIASES = {
    "主视": "FRONT", "主视图": "FRONT", "正视图": "FRONT", "正面": "FRONT",
    "俯视": "TOP", "俯视图": "TOP", "顶视": "TOP",
    "左视": "LEFT", "左视图": "LEFT", "侧视": "LEFT", "侧视图": "LEFT",
    "剖视": "SECTION", "剖视图": "SECTION",
    "轴测": "AXONO", "轴测图": "AXONO", "立体图": "AXONO", "等轴测": "AXONO",
}

#: 提示词里「已有题目」的条数与单条截断长度。
#: ★ 不是越多越好：模型看到 30 条既有题会开始**改写**它们（换个说法交上来），
#:   查重照样命中，等于白花一次调用。8 条足够让它识别问法。
EXISTING_QUESTION_LIMIT = 8
EXISTING_QUESTION_CHARS = 80

#: `evidence_quote` 的落库上限。★ 提示词要求 ≤80 字，这里给到 200 是
#: 给「模型贴了一整段」留余量而不是留后门：超过就截断，quote 只是证据摘要，
#: 不是正文副本（正文在 `knowledge_entry.content`，不在这里再存一遍）。
MAX_QUOTE_CHARS = 200

#: 引证校验的四种结论。★ 存进 `source_ref.citation_state`，
#: 是「这道题的依据是否成立」的唯一机器可读口径。
#:
#:   `SUPPORTED`   quote 在所引条目的完整正文里子串命中
#:   `UNSUPPORTED` 申报了条目，但 quote 在正文里找不到（可能是合理转述，
#:                 也可能是编造）→ 不丢题，`confidence × 0.7` 并记 warning
#:   `UNVERIFIED`  申报了条目但没给 quote（或 quote 只剩标点）→ 无从校验
#:   `MISSING`     一条都没申报。★ 只有它是「按幻觉处理」：
#:                 `ai.require_citation` 开着时直接判这道题失败。
CITATION_SUPPORTED = "SUPPORTED"
CITATION_UNSUPPORTED = "UNSUPPORTED"
CITATION_UNVERIFIED = "UNVERIFIED"
CITATION_MISSING = "MISSING"
#: ★ 2026-12-06（方案 49 §B5.5）：近失配但引文落在块的**污染带**内。
#:   语义是「这条依据可能没错，是块有问题」——**不降权**，转成块修订任务。
#:   与 `UNSUPPORTED` 分开存，是为了让"模型编造"与"块脏"两件事在审计里可区分。
CITATION_BLOCK_SUSPECT = "BLOCK_SUSPECT"
#: 引文可判为同义转述（相似度 0.60–0.90）。★ 不降权的极限在这里：
#: 0.80 的引文因子，比"编造"（0）与"近失配"（0.95）之间的定位更精确。
CITATION_PARAPHRASE = "PARAPHRASE"

#: 判断题的「真/假」说法。★ 生成（`_normalize_answer`）与反查（`_answer_equal`）
#: **共用同一张表**：两处各写一份的话，一处认「√」另一处不认，
#: 表现是「答案反查把判断题全标成不一致」。
_TRUE_WORDS = frozenset({"true", "t", "1", "正确", "对", "是", "√", "yes", "y"})
_FALSE_WORDS = frozenset({"false", "f", "0", "错误", "错", "否", "×", "no", "n"})


def _figure_enum_values() -> tuple[list[str], list[str]]:
    """取图库的两个枚举，供 `figure_spec` 的 schema 与归一化共用。

    ★ 不在这里写死一份字面量：图库加一种视图（比如再加「斜视」）时，
      schema 里的 enum 若不同步，模型就永远填不出新值 ——
      而它不报错，只是「模型从来不给这个值」。
    ★ 函数内 import：`apps.figure.models` 只在 Django 起来后可用，
      而本模块可能被工具脚本单独 import（验收脚本就是这么干的）。
    """
    from apps.figure.models import FigureType, ViewKind

    return list(FigureType.values), list(ViewKind.values)


def _figure_spec_schema() -> dict[str, Any]:
    """`figure_spec` 的 JSON Schema 片段（B5）。"""
    figure_types, view_kinds = _figure_enum_values()
    return {
        "type": "object",
        "description": (
            "这道题需不需要配图。不需要图就整条省略，或给 {\"needed\": false}。"
            "★★ 需要图时**必须**声明：系统不生成图，图要由老师从图库选，"
            "你不声明，这道题就永远配不上图，也就永远进不了卷子。"
        ),
        "properties": {
            "needed": {
                "type": "boolean",
                "description": "是否需要配图",
            },
            "kind": {
                "type": "string",
                "enum": [FIGURE_KIND_STEM, FIGURE_KIND_OPTION],
                "description": (
                    "STEM=题干配一张图（看图答问）；"
                    "OPTION=四个选项各是一张图（找出正确的那张画法）"
                ),
            },
            "figure_type": {
                "type": "string",
                "enum": figure_types,
                "description": "图的种类，用于到图库检索",
            },
            "view_kind": {
                "type": "string",
                "enum": view_kinds,
                "description": (
                    "视图方向。★ kind=OPTION 时四张图必须同一种视图，"
                    "否则选项之间不可比"
                ),
            },
            "subject_shape": {
                "type": "string",
                "description": (
                    "图上画的是什么零件/机构，如「四杆机构」「阶梯轴」「支架」。"
                    "★ 这是到图库里找同族图的唯一线索，务必写具体"
                ),
            },
            "description": {
                "type": "string",
                "description": "这张图要画成什么样：标什么、剖哪里、缺什么线",
            },
            "labels": {
                "type": "array",
                "items": {"type": "string"},
                "description": "图上要标注的字母或符号，如 [\"A\",\"B\",\"φ20\"]",
            },
        },
    }


#: 输出结构。★ `questions` 是数组：一次调用出 N 道。
#:   每题 `stem` / `answer` 必填；`options` 按题型给（问答类为空数组）。
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["questions"],
    "properties": {
        "questions": {
            "type": "array",
            "description": "生成出来的题目，数量应等于要求的值",
            "items": {
                "type": "object",
                # ★★ 整题化（2026-11-07）：`answer` 从 required 里**移出**。
                #   分析/计算/识图题的父题答案是各小问**派生**的，模型再给一份
                #   就会被服务层拒（`带小问的题不要再传 answer`）。
                #   留在 required 里，等于逼模型产出一份必然被拒的答案。
                #   「没有小问就必须有答案」的判据移到 `_normalize`（单题失败，
                #   不让一道题的脏字段把整批 10 道一起判成 SCHEMA_INVALID）。
                "required": ["stem"],
                "properties": {
                    "stem": {
                        "type": "string",
                        "description": "题干纯文本，不含题号与选项",
                    },
                    "options": {
                        "type": "array",
                        "description": (
                            "选项。单选题 4 个；多选题 4–6 个；"
                            "判断题可留空（由系统补「正确/错误」）；"
                            "填空、简答等无选项题型给空数组"
                        ),
                        "items": {
                            "type": "object",
                            "required": ["label", "content"],
                            "properties": {
                                "label": {"type": "string"},
                                "content": {"type": "string"},
                            },
                        },
                    },
                    "answer": {
                        "type": "object",
                        "description": (
                            "选择题：{\"value\": \"A\"} 或 {\"value\": [\"A\",\"C\"]}；"
                            "判断题：{\"value\": true}；"
                            "填空题：{\"blanks\": [{\"accepted\": [\"答案\"]}]}。"
                            "★ 给了 sub_questions 就**不要**给这个字段："
                            "父题答案由各小问派生"
                        ),
                    },
                    # ── 整题的小问（2026-11-07）──
                    #
                    # ★ 与小问相关的三条约束**不进** `items.required`：
                    #   只有分析/计算/识图三种题型才该有小问，把它设成必填
                    #   会让选择题也被迫编出「小问」。
                    #   真正的强制在 payload 的 `sub_question_rule` 与
                    #   `_normalize_sub_questions()`。
                    "sub_questions": {
                        "type": "array",
                        "description": (
                            "整题的小问（**仅**分析题/计算题/识图题使用）。"
                            "每问各自有题型、配分与答案，父题不再单独给答案。"
                            "题面材料写在 stem 里，小问只写「问什么」"
                        ),
                        "items": {
                            "type": "object",
                            "required": ["qtype", "stem", "score"],
                            "properties": {
                                "qtype": {
                                    "type": "string",
                                    "enum": [
                                        "SINGLE_CHOICE", "MULTIPLE_CHOICE",
                                        "TRUE_FALSE", "FILL_BLANK",
                                        "SHORT_ANSWER", "CALCULATION",
                                        "DRAWING", "ANALYSIS",
                                    ],
                                    "description": (
                                        "这一问的题型。判断题=TRUE_FALSE、"
                                        "单选=SINGLE_CHOICE、多选=MULTIPLE_CHOICE、"
                                        "填空=FILL_BLANK、简答=SHORT_ANSWER、"
                                        "计算=CALCULATION、作图=DRAWING、"
                                        "分析=ANALYSIS"
                                    ),
                                },
                                "stem": {
                                    "type": "string",
                                    "description": "小问题干（问什么），不含序号",
                                },
                                "score": {
                                    "type": "number",
                                    "description": "这一问的配分，各问之和应等于该题总分",
                                },
                                "options": {
                                    "type": "array",
                                    "description": (
                                        "仅当这一问是选择题时给：单选 4 个、"
                                        "多选 4–6 个；其他题型给空数组"
                                    ),
                                    "items": {
                                        "type": "object",
                                        "required": ["label", "content"],
                                        "properties": {
                                            "label": {"type": "string"},
                                            "content": {"type": "string"},
                                        },
                                    },
                                },
                                "answer": {
                                    "type": "object",
                                    "description": (
                                        "这一问的答案，形状同上面的 answer，"
                                        "按 qtype 给："
                                        "{\"value\": \"A\"} / {\"value\": true} / "
                                        "{\"blanks\": [{\"accepted\": [\"答案\"]}]} / "
                                        "{\"text\": \"参考答案\"}"
                                    ),
                                },
                            },
                        },
                    },
                    "explanation": {
                        "type": "string",
                        "description": "面向学生的解析：正确答案的依据，其他选项错在哪",
                    },
                    "difficulty": {
                        "type": "number",
                        "description": "1–5，3 为中等",
                    },
                    "cognitive_level": {
                        "type": "string",
                        "enum": ["REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE"],
                        "description": (
                            "这道题考什么思维动作："
                            "识记=记得住、理解=讲得清、应用=做得出、分析=说得通。"
                            "与难度是两回事：识记题也可以很难"
                        ),
                    },
                    # ── 配图声明（B5）──
                    #
                    # ★ 与引证同理**不进** `items.required`：不给 figure_spec
                    #   在绝大多数题上都是正确输出（不需要图）。把它设成必填，
                    #   会让模型为了凑字段给每道题都编一张图。
                    #   真正的约束在 `_normalize_figure_spec` 与 system prompt。
                    "figure_spec": _figure_spec_schema(),
                    # ── 引证契约（P1-A）──
                    #
                    # ★★ 刻意**不进** `items.required`：沿用本文件既有分工 ——
                    #   Schema 拦「整体结构不对」，`_normalize` 拦「某题字段脏」。
                    #   缺字段让整次调用 SCHEMA_INVALID，会把「模型漏申报一道题」
                    #   放大成「这一批 10 道全没了」。
                    "cited_entry_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": (
                            "这道题的依据来自 kb_entries 里的哪几条"
                            "（填 entry_id，至少一条）"
                        ),
                    },
                    "evidence_quote": {
                        "type": "string",
                        "description": (
                            "连续照抄的支撑性原文，≤80 字：有 source_blocks 时"
                            "必须来自 source_blocks[].text；仅无块存量条目"
                            "才允许用 content_text"
                        ),
                    },
                    "confidence": {
                        "type": "number",
                        "description": "0–1，对这道题可用性的估计",
                    },
                },
            },
        },
    },
}

DEFAULT_SYSTEM_PROMPT = (
    "你是职业院校（中职/高职）专业课的命题教师，任务是依据给定的知识点"
    "与知识库条目出题。\n"
    "严格遵守以下规则：\n"
    "1. 只依据给定的知识库条目出题，不要引入条目之外的事实、数据或案例。\n"
    "2. 需要配图才能成立的题（三视图、机构简图、零件图、装配图等）**照常出**，\n"
    "   但必须做两件事：题干里用「如图」指代那张图；同时在 figure_spec 里\n"
    "   声明需要什么图（kind 选 STEM 或 OPTION，写清 subject_shape 和 description）。\n"
    "   不需要图的题就不要提「如图」「下图」——提了却配不上图，这道题会被拦在组卷之外。\n"
    "   ★ kind=OPTION 表示四个选项各是一张图：此时 options 的 content 写\n"
    "   每张图「该怎么画/错在哪」的一句话说明（配图时会被替换掉），\n"
    "   正确选项只有一张，其余三张是画法有缺陷的干扰图。\n"
    "3. 选择题的干扰项必须似是而非，不能出现「以上都对」这类送分项。\n"
    "4. 解析要说明正确答案的依据，并指出其他选项错在哪。\n"
    "5. 输出题目数量必须等于要求的值；出不满就少给，不要用重复题凑数。\n"
    "6. 输入里的 existing_questions 是题库已有的题。不要换个说法重出，\n"
    "   也不要只改数值、改人名就当成新题——那算重复。\n"
    "7. 每道题都要申报依据：cited_entry_ids 填 kb_entries 里真正支撑这道题的\n"
    "   entry_id（至少一条），evidence_quote 连续照抄一句原文（≤80 字，不改写、不拼接）：\n"
    "   条目有 source_blocks 时必须来自 source_blocks[].text；\n"
    "   仅无块存量条目才允许用 content_text。服务端按原文块复核，命中不了判 UNSUPPORTED。\n"
    "   只能引用 kb_entries 里出现过的 entry_id，凭印象编造 id 或原文会被服务端拒绝。\n"
    "   不要输出 block_id：命中块由服务端校验后自动附上。\n"
    "8. 分析题 / 计算题 / 识图题按**整题**出：材料与设备参数写进 stem，\n"
    "   具体问什么拆成 2–6 个小问放 sub_questions（各自有 qtype、score、answer）。\n"
    "   给了 sub_questions 之后**不要**再给顶层 answer —— 父题答案由各小问派生。\n"
    "   各问配分之和应等于该题总分；作图小问的答案可以是空对象（答案是图）。\n"
    "只输出 JSON，不要输出任何解释性文字。"
)


#: 整题指令：**随 payload 下发**，不写进 system prompt。
#:
#: ★ 为什么不写进 system prompt：生效提示词存在库里
#:   （`ai_scene_prompt_templates`，`_resolve_prompt` 取），代码里的
#:   `DEFAULT_SYSTEM_PROMPT` 只是没有模板行时的兜底。把整题规则只写在
#:   兜底里，线上那条（库里的）模板一句话都不会提到小问 ——
#:   而现象只是「AI 生成的题永远不带小问」，没有任何报错。
#: ★ 也不行 `sanitize()`：这段是常量中文，没有 PII；硬塞进去还要在
#:   `TEXT_KEYS` 白名单里登记，漏登记就是「新键明文出站」（V-82）。
SUB_QUESTION_RULE = (
    "这道题的题型是 {qtype}，按**整题**出：材料/参数写进 stem，"
    "把要问的东西拆成 2–6 个小问放进 sub_questions。"
    "每个小问都要有 qtype（SINGLE_CHOICE / MULTIPLE_CHOICE / TRUE_FALSE / "
    "FILL_BLANK / SHORT_ANSWER / CALCULATION / DRAWING / ANALYSIS 之一）、"
    "stem、score 与 answer。选择题小问要给 options（单选 4 个、多选 4–6 个）。"
    "给了 sub_questions 就不要再给顶层 answer；各问 score 之和等于整题总分。"
)


# ══════════════════════════════════════════════════════════════
#  提示词与依据
# ══════════════════════════════════════════════════════════════


def _resolve_prompt(
    org_id: int, grade_band: str, *,
    task: str = TASK,
    default_key: str = PROMPT_KEY,
    fallback: str = DEFAULT_SYSTEM_PROMPT,
) -> tuple[str, str, int | None]:
    """取生效模板；没有模板行时回落内置提示词。

    返回 `(prompt_template_key, system_prompt, prompt_version)`。

    ★ 反查（`verify_answer`）复用这个入口而不是自己查表：两个任务各写一份
      「取模板 + 兜底 + 版本记录」的逻辑，迟早会出现一处记版本、一处不记。
    ★ key 回退时必须用**该任务自己的** key（`default_key`），不能一律
      `generate_question.v1` —— 否则反查的成本与日志会被算进生题里。

    ★ 回退时 `version` 必须是 `None` 而不是 `0`/`1` —— 写入
      `ai_call_log.prompt_version` 后，`NULL` 的语义是「这次没取到模板」，
      而 `1` 的语义是「用了一版模板」。混成同一个值，事后就无法区分
      「模板缺失」与「模板内容有问题」。
    """
    tpl = PromptTemplateSelector.get_active(
        org_id, task=task, grade_band=grade_band or "")
    if tpl is None:
        return default_key, fallback, None
    body = (getattr(tpl, "system_prompt", "") or "").strip()
    if not body:
        body = (getattr(tpl, "content", "") or "").strip()
    return (
        getattr(tpl, "key", "") or default_key,
        body or fallback,
        getattr(tpl, "version", None),
    )


def _kb_payload(org_id: int, entry_ids: list[int]) -> list[dict[str, Any]]:
    """按**闸门给定的 id** 取知识库条目正文。

    ★★ 为什么不用 `KnowledgeEntrySelector.by_node()` 重新检索一遍：

      视图层的 `KnowledgeGateService.check` 已经检索过一次并把
      `entry_ids` 写进了响应（老师能看到「命中了哪几条」）。
      如果这里换一套检索，就会出现「视图放行了、task 却拒绝」
      或者「老师看到的是 A 条，实际依据的是 B 条」——
      两处口径分叉，事后无法对账。

      所以这里的唯一输入是 `entry_ids`：闸门判过什么，就用什么。
    """
    from apps.knowledge.models import KnowledgeEntry

    if not entry_ids:
        return []
    rows = (
        KnowledgeEntry.objects.for_org(org_id)
        .filter(pk__in=entry_ids)
        .values("id", "title", "content")
    )
    by_id = {r["id"]: r for r in rows}
    # ★ 与服务端引文复核同一份可见性口径（ACTIVE/FLAGGED、未软删、同 org）。
    #   没有它，提示词要求「引用教材原文块」就是一句空话：模型只看得到
    #   AI 改写后的 content_text，写出的引文会被 P2 复核判 UNSUPPORTED。
    block_map = _block_evidence(org_id, entry_ids)
    # ★ 方案 51：块退场的过渡期，同时给「出处摘录」（来自 span）。
    #   模型能看到逐字原文，块表删掉后这一路仍然成立。
    from apps.knowledge.spans import card_evidence_map

    span_map = card_evidence_map(org_id, entry_ids)
    out: list[dict[str, Any]] = []
    # ★ 按闸门给的顺序（已按 weight 降序），不按数据库返回顺序：
    #   强依据排在前面，模型对前文更敏感。
    for eid in entry_ids:
        r = by_id.get(eid)
        if r is None:
            # 闸门刚查过、这里查不到：条目在两次查询之间被归档/删了。
            # 跳过并记日志，不因此让整次生成失败。
            logger.info("生题的知识库条目已不可用 id=%s org=%s", eid, org_id)
            continue
        out.append({
            "entry_id": r["id"],
            "title": (r["title"] or "")[:200],
            "content_text": (r["content"] or "")[:MAX_KB_ENTRY_CHARS],
            "source_blocks": [
                {"block_id": b["block_id"],
                 "text": (b["text"] or "")[:MAX_SOURCE_BLOCK_CHARS]}
                for b in block_map.get(eid, [])[:MAX_SOURCE_BLOCKS_PER_ENTRY]
            ],
            "source_quotes": [
                (s.get("quote") or "")[:MAX_SOURCE_BLOCK_CHARS]
                for s in span_map.get(eid, [])[:MAX_SOURCE_BLOCKS_PER_ENTRY]
            ],
        })
    return out


def _load_related_graph_entries(
    org_id: int,
    node_ids: list[int],
    exclude_entry_ids: list[int],
    limit: int = 2,
) -> list[dict[str, Any]]:
    """轻量 GraphRAG：取目标知识点 1 跳 RELATED 图谱关联点下的最多 limit 条 ACTIVE 卡。

    ★ 仅作拓展对比参考（不进 citation 必引池），没有关联边时返回空列表。
    """
    from django.db.models import Q
    from apps.knowledge.models import KnowledgeEdge, KnowledgeEntry, KnowledgeEntryNode

    if not node_ids:
        return []
    edges = (
        KnowledgeEdge.objects.for_org(org_id)
        .filter(relation="RELATED")
        .filter(Q(from_node_id__in=node_ids) | Q(to_node_id__in=node_ids))
        .values_list("from_node_id", "to_node_id")
    )
    target_set = set(int(x) for x in node_ids)
    rel_node_ids: set[int] = set()
    for fn, tn in edges:
        if fn not in target_set:
            rel_node_ids.add(int(fn))
        if tn not in target_set:
            rel_node_ids.add(int(tn))
    if not rel_node_ids:
        return []

    links = (
        KnowledgeEntryNode.objects.filter(
            org_id=org_id,
            node_id__in=rel_node_ids,
            entry__status="ACTIVE",
            entry__deleted_at__isnull=True,
        )
        .exclude(entry_id__in=exclude_entry_ids)
        .select_related("entry", "node")
        .order_by("-weight", "id")[:limit]
    )
    return [
        {
            "node_name": lk.node.name,
            "title": (lk.entry.title or "")[:200],
            "content_text": (lk.entry.content or "")[:600],
        }
        for lk in links
    ]


def _existing_questions(org_id: int, node_ids: list[int]) -> list[dict[str, Any]]:
    """取同知识点下**已有题目**的题干，作为「避免重复」的实参。

    ★ 为什么必须放在**生成前**：
      `create_question(check_duplicate=True)` 是**落库时**的拦截 ——
      那时钱已经花完、token 已经烧掉，只换来一条「重复了」的失败项。
      把既有题干喂给模型，是在它落笔前就告诉它"这些问法已经有了"，
      成本差一个数量级，而且老师能真的拿到 5 道不重复的题。

    ★ 只要题干和题型，不要答案、不要选项：
      答案不影响「问法是否重复」的判定，带上只会多烧 token。
      题干按 `EXISTING_QUESTION_CHARS` 截断——判重看的是前 80 字里的
      设问方式，不是末尾的数值。

    ★ 包含 DRAFT：老师自己刚建还没提交的题，同样不希望 AI 重复。
    """
    from apps.questionbank.models import Question

    if not node_ids:
        return []

    rows = (
        Question.objects.for_org(org_id)
        .filter(knowledge_links__knowledge_node_id__in=list(node_ids))
        .order_by("-id")
        .values_list("stem_text", "type")
        .distinct()[:EXISTING_QUESTION_LIMIT]
    )
    out: list[dict[str, Any]] = []
    for stem, qtype in rows:
        text = " ".join((stem or "").split())
        if not text:
            # 空题干在库里是数据问题，但不该让模型看到一条空字符串
            continue
        out.append({
            "type": qtype,
            "stem": text[:EXISTING_QUESTION_CHARS],
        })
    return out


# ══════════════════════════════════════════════════════════════
#  引证契约（P1-A）：申报 → 过滤 → 比对
# ══════════════════════════════════════════════════════════════


def _org_for_config(org_id: int):
    """取机构对象，供 `get_config(org=...)` 用（机构级开关落在 `org.ai_config`）。

    ★ 只带 `org_id` 时 `get_config` 取不到机构级配置（`CallContext.org`
      恒返回 None），所以这里显式查一次。一次生成只差一次主键查询。
    """
    from apps.org.models import Org

    return Org.objects.filter(pk=org_id).first()


def _ai_flag(org_id: int, key: str, *, default: bool = True) -> bool:
    """读一个 AI 行为开关。

    ★ 读配置失败**不吞**：记 exception 并按 `default` 走。
      配置坏了不该让老师连题都生成不出来，但必须在日志里现形 ——
      静默按默认值跑，事后没人知道「为什么这次没做反查」。
    """
    try:
        return bool(get_config(key, org=_org_for_config(org_id)))
    except Exception:  # noqa: BLE001
        logger.exception("读取配置 %s 失败 org=%s，按默认 %s", key, org_id, default)
        return default


def require_citation(org_id: int) -> bool:
    """本机构是否强制申报依据。

    ★ 走 `get_config` 而不是读 `settings`：机构级开关落在 `org.ai_config`，
      学校可以临时关掉（小模型频繁不申报时，宁可先拿到题）。
    ★ 关掉**不是**「允许无依据」：每题仍记 `citation_state=MISSING`，
      指标上照样能算出「有多少题没有依据」。静默放行才是要避免的。
    """
    return _ai_flag(org_id, "ai.require_citation", default=True)


def _as_int_list(v: Any) -> list[int]:
    """把模型给的 `cited_entry_ids` 压成 int 列表。

    ★ 宽容三类实测形态：`[3, 5]`、`["3", "5"]`、`"3"`（单值没包数组）。
      不是「模型答错」，是格式随意；判成失败会让 cited 非空率假性偏低。
    ★ 非数字项**丢弃**而不是抛错：模型偶尔会写 `["条目1", 3]`，
      整题判废比丢掉那个词更亏 —— 但它必须在 `dropped` 里留痕，不静默吞。
    """
    if v is None:
        return []
    items = v if isinstance(v, (list, tuple, set)) else [v]
    out: list[int] = []
    for it in items:
        if isinstance(it, bool):
            continue
        if isinstance(it, int):
            out.append(it)
            continue
        s = str(it).strip()
        if s.isdigit():
            out.append(int(s))
    # 去重且保序：模型常把同一条引用写两遍
    return list(dict.fromkeys(out))


def _norm_for_match(s: str) -> str:
    """比对用的归一化：全角转半角、转小写、去掉空白与标点符号。

    ★ 为什么必须归一化再比：模型「照抄」时几乎一定会在标点/全半角/
      大小写上走样（`σ=F/A` 与 `σ＝F／A`、`0.5mm` 与 `0.5 mm`）。
      按原样子串比对会把**真引用**判成编造，误伤率极高。

    ★ 但**不**做同义词、不排序、不做模糊匹配：那样「匹配上」就不再是
      「原文里有这句话」的证据，引证契约会退化成一句空话。
    """
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).lower()
    return "".join(
        ch for ch in s
        if not ch.isspace() and unicodedata.category(ch)[0] not in ("P", "S")
    )


def _entry_contents(org_id: int, entry_ids: list[int]) -> dict[int, str]:
    """取条目的**完整正文**，专供 quote 比对。

    ★★ 不能用 `_kb_payload()` 里那份：那是给模型看的，按
      `MAX_KB_ENTRY_CHARS` 截断过。用截断后的正文比对，等于把
      「引用落在第 1501 字之后的合法证据」判成编造 —— 而这个错误
      只有老师看到「依据不成立」才会暴露，排查成本极高。
    """
    from apps.knowledge.models import KnowledgeEntry

    if not entry_ids:
        return {}
    rows = (
        KnowledgeEntry.objects.for_org(org_id)
        .filter(pk__in=entry_ids)
        .values("id", "content")
    )
    return {r["id"]: (r["content"] or "") for r in rows}


def _verify_quote(
    quote: str, cited: list[int], contents: dict[int, str],
) -> tuple[str, int | None]:
    """quote 是否在所引条目的完整正文里？返回 `(状态, 命中条目 id)`。

    ★ R65：校验逻辑已抽到 `knowledge.services.verify_quote` 纯函数，
      这里是薄封装 —— 保持 generation 侧的状态常量与"命中条目 id"语义。
    ★ P2：原文块校验走 `_verify_quote_p2`；本函数保留为**存量回退**——
      没有 BlockRef 的老条目仍按正文校验，不因 P2 上线把老题判成编造。
    """
    from apps.knowledge.services import QUOTE_FOUND, verify_quote

    if not quote or not _norm_for_match(quote):
        return CITATION_UNVERIFIED, None
    for eid in cited:
        state = verify_quote(quote, contents.get(eid, ""))
        if state == QUOTE_FOUND:
            return CITATION_SUPPORTED, eid
    # 有引文但所有候选正文都不含 → 编造；verify_quote 返回的 NOT_FOUND 即此。
    return CITATION_UNSUPPORTED, None


def _block_evidence(
    org_id: int, entry_ids: list[int],
) -> dict[int, list[dict[str, Any]]]:
    """取所引条目绑定的原文块（P2：引文改校验教材原文）。

    返回 `{entry_id: [{block_id, text}, ...]}`。只取 ACTIVE/FLAGGED、
    未软删、同机构的块——与 `EvidenceService.collect` 的可见性口径一致。
    """
    from apps.knowledge.models import KnowledgeEntryBlockRef

    if not entry_ids:
        return {}
    rows = (
        KnowledgeEntryBlockRef.objects.filter(
            entry_id__in=entry_ids,
            entry__org_id=org_id,
            block__org_id=org_id,
            block__lifecycle__in=["ACTIVE", "FLAGGED"],
            block__deleted_at__isnull=True,
            block__document__deleted_at__isnull=True,
            entry__deleted_at__isnull=True,
        )
        .values("entry_id", "block_id", "block__text")
    )
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(r["entry_id"], []).append({
            "block_id": r["block_id"],
            "text": r["block__text"] or "",
        })
    return out


def _citation_evidences_for_entry(
    entry_id: int, quote: str, *, span_map: dict[int, list[dict]],
    block_map: dict[int, list[dict]],
) -> list[dict[str, Any]]:
    """给一条被引用卡生成 QuestionEvidenceRef 入参：有出处区间就不再写块证据。

    返回值直接交 EntryVersionService.add_reference。span-only 是新 P1 口径；
    没有 span 的历史卡才退回旧块；验证规则仍用同一个纯函数 verify_quote。
    """
    from apps.knowledge.services import QUOTE_FOUND, verify_quote

    spans = span_map.get(int(entry_id)) or []
    if spans:
        out: list[dict[str, Any]] = []
        for sp in spans:
            found = verify_quote(quote, sp.get("quote") or "") == QUOTE_FOUND
            out.append({
                "span_id": int(sp["span_id"]),
                "evidence_quote": quote,
                "verify_state": "QUOTE_FOUND" if found else "QUOTE_NOT_FOUND",
                "verify_method": "quote_in_span" if found else "quote_not_found",
            })
        return out
    blocks: list[dict[str, Any]] = []
    for blk in block_map.get(int(entry_id), []):
        found = verify_quote(quote, blk.get("text") or "") == QUOTE_FOUND
        blocks.append({
            "block_id": blk["block_id"],
            "evidence_quote": quote,
            "verify_state": "QUOTE_FOUND" if found else "QUOTE_NOT_FOUND",
            "verify_method": "quote_in_source_block" if found else "quote_not_found",
        })
    return blocks


def _flag_suspect_blocks(org_id: int, flags: list[dict], operator_id: int | None) -> None:
    """把「疑似块错字」写成 `KnowledgeBlockFlag`（同块同因只保留一条）。

    ★ 为什么用 flag 表而不是直接改块分级：块分级是**重建时算出来的**，
      生成时改它会与下次重建打架。flag 是"证据"，累积到阈值再由体检流程改状态。
    ★ 幂等：`(block, reason)` 已存在时只更新 `flagged_at`，不重复插
      —— 否则模型每生成一次就多一条，界面会被噪声淹没。
    """
    from django.utils import timezone

    from apps.knowledge.models import KnowledgeBlockFlag, KnowledgeSourceBlock

    for f in flags:
        bid = f.get("block_id")
        if not bid:
            continue
        block = KnowledgeSourceBlock.objects.for_org(org_id).filter(pk=bid).first()
        if block is None:
            continue
        KnowledgeBlockFlag.objects.update_or_create(
            block=block, reason=f.get("reason") or "AUTO_QUOTE_MISMATCH",
            defaults={
                "org_id": org_id,
                "flagged_at": timezone.now(),
                "flagged_by_id": operator_id or None,
            },
        )


def _best_block_for(cited: list[int], block_map: dict[int, list[dict]]) -> dict | None:
    """取被引条目里**最长**的那个块，用于四档归因。

    ★ 为什么取最长：同一条目可能绑多块（长块被切开时全绑）。归因关心的是
      「这句话在这条依据的原文里到底有多像」，长块覆盖的字更多，
      对近失配的判定更宽松（少冤枉模型）。
    """
    best = None
    for eid in cited or []:
        for blk in block_map.get(eid, []):
            if best is None or len(blk.get("text") or "") > len(best.get("text") or ""):
                best = blk
    return best


def _fact_anchors(stem: str) -> list[str]:
    """从题干提取**事实锚点**（牌号/标准号/公差等级/材料硬度）。

    ★ 与「题设参数」区分开：`φ40 mm`、`40.018 mm` 是题目自设条件，
      不要求出处（要求了等于禁止出计算题）；牌号/标准号/等级才是事实声明。
    """
    import re as _re
    pat = _re.compile(
        r"(?:HT\d{3}|QT\d{3}|Q\d{3}[A-Z]?|\d{2}Cr[A-Za-z]*|GCr\d{2}|"
        r"IT\d{1,2}|HRC\d{1,2}|HBW\d{1,3}|GB/?T?\s*\d{3,5})"
    )
    return list(dict.fromkeys(pat.findall(stem or "")))


def _block_quality(org_id: int, block_map: dict[int, list[dict]]) -> dict[int, dict]:
    """取被引块的 `quality_grade / quality_defects / quality_anchors`。

    ★ 一次查完：生成一次最多 10 条依据 × 若干块，逐块查会变成 N+1。
    """
    from apps.knowledge.models import KnowledgeSourceBlock

    ids = {b["block_id"] for bs in block_map.values() for b in bs}
    if not ids:
        return {}
    rows = (
        KnowledgeSourceBlock.objects.for_org(org_id)
        .filter(pk__in=ids)
        .values("id", "seq", "quality_grade", "quality_defects", "quality_anchors")
    )
    return {
        r["id"]: {
            "grade": r["quality_grade"] or "A",
            "defects": r["quality_defects"] or [],
            "anchors": r["quality_anchors"] or [],
            "seq": r["seq"],
        }
        for r in rows
    }


def _verify_quote_p2(
    quote: str,
    cited: list[int],
    block_map: dict[int, list[dict[str, Any]]],
    fallback_contents: dict[int, str],
) -> tuple[str, int | None, int | None, str]:
    """引文校验（P2）：优先教材原文块，命中返回块 id。

    返回 `(状态, 命中条目 id, 命中块 id, 校验方式)`。

    ★ 判据（方案 4.2）：`evidence_quote` 必须是**原文块 text 子串**
      （NFKC + 去标点）。校验原文块失败但条目正文命中 → 仍是 SUPPORTED
      但记 `entry_text_fallback`，避免存量无块条目的题被误判为编造。
    两条路径都失败 → UNSUPPORTED（模型自报引文无出处，触发降权）。
    """
    from apps.knowledge.services import QUOTE_FOUND, verify_quote

    if not quote or not _norm_for_match(quote):
        return CITATION_UNVERIFIED, None, None, ""
    for eid in cited:
        for blk in block_map.get(eid, []):
            if verify_quote(quote, blk["text"]) == QUOTE_FOUND:
                return CITATION_SUPPORTED, eid, blk["block_id"], "quote_in_source_block"
    # ★ 检查修复：正文回退只对「确实无 BlockRef 的存量条目」生效。
    #   有原文块的新条目若引文只在 AI 改写后的 content、不在教材原文块里，
    #   必须判 UNSUPPORTED —— 否则 R65「引文须为原文块子串」被绕过，
    #   连 P2-C 的 answer_unsupported 复核旗子也不会触发。
    for eid in cited:
        if block_map.get(eid):
            continue  # 有块条目不走正文回退，引文必须在原文块里找到
        if verify_quote(quote, fallback_contents.get(eid, "")) == QUOTE_FOUND:
            return CITATION_SUPPORTED, eid, None, "entry_text_fallback"
    return CITATION_UNSUPPORTED, None, None, "quote_not_found"


def _empty_citation_stats() -> dict[str, int]:
    """`citation` 统计的空壳。★ 所有返回分支都带上它，避免前端拿到
    有时有、有时没有的键（少一个键的表现是「界面不显示引证一栏」）。"""
    return {
        "cited": 0, "supported": 0,
        "unsupported": 0, "unverified": 0,
        "missing": 0, "dropped_ids": 0,
        # ★ 2026-12-06：新增两档，缺键会让前端「引证一栏」整块不显示
        "block_suspect": 0, "paraphrase": 0,
    }


# ══════════════════════════════════════════════════════════════
#  输出归一化（AI 的自由形态 → 落库的严格形态）
# ══════════════════════════════════════════════════════════════


class _InvalidQuestion(Exception):
    """单题不可用（缺题干、答案越界等）。由调用方记成失败项。

    `code` 是给机器读的原因码（写进失败项的 `reason`）：
    `CITATION_MISSING` 与 `INVALID` 的处理含义完全不同 ——
    前者是「模型没按契约申报」，后者是「这道题本身不成立」。
    只给一句中文错误信息，事后无法按原因分类统计。
    """

    def __init__(self, message: str, code: str = "INVALID") -> None:
        super().__init__(message)
        self.code = code


def _as_text(v: Any) -> str:
    """把模型给的东西压成纯文本。

    ★ 走 `html_to_text` 而不是 `str()`：模型经常在题干里塞 `<p>`、
      `&nbsp;`。直接入库会让 `stem_text` 里带着标签，而
      `stem_hash` 又是按纯文本算的 —— 查重就永远命不中同一道题。
    """
    if v is None:
        return ""
    if not isinstance(v, str):
        v = str(v)
    if "<" in v and ">" in v:
        from apps.paper.textutil import html_to_text

        v = html_to_text(v)
    return " ".join(v.split()).strip()


def _clamp_difficulty(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return DEFAULT_DIFFICULTY
    return max(1.0, min(5.0, round(f, 2)))


def _clamp01(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, f))


#: 模型写中文件的常见说法 → 枚举值。
#: ★ 只收「同义」不收「近义」：把「了解」映射到识记是对的，
#:   把「掌握」「理解」混在一起就会让统计失去意义。
_COGNITIVE_ALIASES = {
    "识记": "REMEMBER", "记忆": "REMEMBER", "了解": "REMEMBER",
    "知道": "REMEMBER",
    "理解": "UNDERSTAND", "领会": "UNDERSTAND", "说明": "UNDERSTAND",
    "应用": "APPLY", "运用": "APPLY", "计算": "APPLY", "操作": "APPLY",
    "分析": "ANALYZE", "比较": "ANALYZE", "判断": "ANALYZE",
    "综合": "ANALYZE",
}


def _clamp_cognitive(v: Any) -> str | None:
    """模型给的认知层级 → 4 档之一；认不出就 `None`。

    ★ 不猜：模型偶尔会写「评价」「创造」（Bloom 六档的词汇），
      或者写一句「中等偏上」这种话。猜一个最接近的档填进去，
      会让教研统计里混进系统编的数——那比空着更糟。
      `None` 在库里是「未标注」，报表能如实显示「还有多少题没标」。
    """
    from apps.common.constants import CognitiveLevel

    if v is None:
        return None
    raw = str(v).strip()
    if not raw:
        return None
    if raw.upper() in CognitiveLevel.values:
        return raw.upper()
    return _COGNITIVE_ALIASES.get(raw)


def _normalize_figure_spec(
    raw: Any, *, question_type: str,
) -> dict[str, Any] | None:
    """把模型声明的「这道题需要什么图」压成落库形态。

    返回 `None` 表示「这道题不需要图」，此时**不留任何痕迹** ——
    绝大多数题都属于这一类，给它们每道都记一个
    `{"needed": false}` 只会让 `source_ref` 变胖、让「有配图需求」这个
    查询条件永远为真。

    ★★ 三条不能违背的规则：

    1. **不猜。** `kind` / `figure_type` / `view_kind` 认不出就留空并记进
       `dropped`，绝不「最接近的那个顶上去」。填错比空着更有害：
       空着是「老师自己看一眼」，填错是「图库按 wrong 条件筛出一批无关的图」。
    2. **不因为 spec 有问题就废掉整道题。** 它只是附加信息，题目本身
       仍然可能是一道好题。非法值降到 `dropped` 里留痕，题照常落库。
    3. **`needed=False` 与「给出了图片描述」是矛盾的**，按不需要图处理
       （模型明确的否定优先），但记一条 warning —— 这种自相矛盾往往是
       「模型其实想出配图题，但把 needed 写反了」的信号。

    ★ `subject_shape` 单独截断而不是整个 spec 丢掉：它是图族匹配的键
      （`FigureFamily.subject_shape`），P3 要拿它去找族。
    """
    if not isinstance(raw, dict):
        return None

    declared_needed = raw.get("needed")
    # ★ 先查中文别名再转大写：模型给「选项图」与给 "option" 是同一件事，
    #   而 `.upper()` 对中文不起作用，顺序反了中文就永远匹配不上。
    kind = _as_text(raw.get("kind"))
    kind = _KIND_ALIASES.get(kind, kind.upper())
    desc = _as_text(raw.get("description"))[:MAX_FIGURE_DESC_CHARS]
    shape = _as_text(raw.get("subject_shape"))[:MAX_SUBJECT_SHAPE_CHARS]
    figure_type = _as_text(raw.get("figure_type"))
    figure_type = _FIGURE_TYPE_ALIASES.get(figure_type, figure_type.upper())
    view_kind = _as_text(raw.get("view_kind"))
    view_kind = _VIEW_KIND_ALIASES.get(view_kind, view_kind.upper())

    # ★ 判定「空壳」必须看**全部五个**维度，不能只看 kind/desc/shape：
    #   `{"needed": true, "figure_type": "三视图"}` 是模型给的**有效**声明
    #   （图库正是按 figure_type 检索的），漏掉它会把这类声明当空壳丢掉 ——
    #   而丢掉之后 `_undeclared_figure_spec` 会接管，结果看起来像
    #   「模型只是提了图、没说明要什么」，把一条精确需求降级成了一条模糊提示。
    if declared_needed is False:
        if kind or desc or shape or figure_type or view_kind:
            logger.warning(
                "生题 figure_spec 声明不需要图却给出了图的描述"
                "（按不需要图处理）kind=%r desc=%r", kind, desc[:40])
        return None

    if not (kind or desc or shape or figure_type or view_kind):
        # `{"needed": true}` 这种空壳不落库：它会让前端显示「需配图」，
        # 而老师打开后看不到任何线索。
        return None

    figure_types, view_kinds = _figure_enum_values()
    dropped: list[str] = []
    conflict = ""

    if kind and kind not in (FIGURE_KIND_STEM, FIGURE_KIND_OPTION):
        dropped.append(f"kind={kind}")
        kind = ""

    if figure_type and figure_type not in figure_types:
        dropped.append(f"figure_type={figure_type}")
        figure_type = ""

    if view_kind and view_kind not in view_kinds:
        dropped.append(f"view_kind={view_kind}")
        view_kind = ""

    # ★ 选项图只能落在选择题上：`buildOptionSet()` 恒出 4 张图绑
    #   `OPTION_A~D`，而填空/简答题根本没有选项行。题型是老师指定的，
    #   不能因为模型声明了就改题型 —— 只把不成立的那部分降级。
    if kind == FIGURE_KIND_OPTION and question_type not in (
        QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE,
    ):
        conflict = f"选项图只能用于选择题，本次题型是 {question_type}"
        kind = ""

    labels: list[str] = []
    raw_labels = raw.get("labels")
    if isinstance(raw_labels, list):
        for x in raw_labels:
            # ★ 模型偶尔把标注写成 `{"text":"A","x":0.3}` 这种对象。
            #   `str(dict)` 会把它变成一长串 Python 字面量塞进 `labels`，
            #   而 `labels` 是要显示给老师看的「图上标什么」—— 宁可丢掉。
            if isinstance(x, (dict, list, tuple)):
                continue
            t = _as_text(x)[:8]
            if t and t not in labels:
                labels.append(t)
            if len(labels) >= MAX_FIGURE_LABELS:
                break

    if dropped or conflict:
        logger.warning(
            "生题 figure_spec 有不可识别的内容（已降级，题照常落库）"
            "dropped=%s conflict=%r", dropped, conflict)

    return {
        "needed": True,
        "source": FIGURE_SOURCE_MODEL,
        "kind": kind,
        "figure_type": figure_type,
        "view_kind": view_kind,
        "subject_shape": shape,
        "description": desc,
        "labels": labels,
        **({"dropped": dropped} if dropped else {}),
        **({"conflict": conflict} if conflict else {}),
    }


def _undeclared_figure_spec(stem: str) -> dict[str, Any] | None:
    """题干提到图、但模型没声明要什么图 → 如实留痕。

    ★★ 为什么这一步必须存在：`Question.referenced_figure_missing` 与
      `QuestionQuerySet.usable_for_paper()` 都靠**题干关键词**判「提了图但没配图」。
      于是这种题落库后会被**永久拦在组卷之外**，而拦住它的那一刻
      没有任何地方告诉老师「它是缺图，不是审批没过」。
      这里补的就是那句提示。

    ★ 但**不猜需要什么图**：`kind` 留空、`description` 留空，
      只写一句「模型没说明」。猜一个 `STEM` 会让老师按错误的方向去图库找，
      比明确说「不知道」更费时间。
    """
    from apps.questionbank.models import FIGURE_MENTION_KEYWORDS

    text = stem or ""
    hits = [k for k in FIGURE_MENTION_KEYWORDS if k in text]
    if not hits:
        return None
    logger.info("生题题干提到图但未声明 figure_spec hits=%s", hits)
    return {
        "needed": True,
        "source": FIGURE_SOURCE_UNDECLARED,
        "kind": "",
        "figure_type": "",
        "view_kind": "",
        "subject_shape": "",
        "description": "",
        "labels": [],
        "mention_keywords": hits,
    }


def _figure_brief(spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """`figure_spec` → 给界面看的一句摘要（写进生题返回的 `created[]`）。

    ★ 界面**不该**自己去拼这句中文：`kind` 的含义（OPTION = 4 张同族图）
      是后端契约，前端拼一份就多一处会分叉的口径。
    """
    if not spec:
        return None
    kind = spec.get("kind") or ""
    if kind == FIGURE_KIND_OPTION:
        text = "需配 4 张同族图"
    elif kind == FIGURE_KIND_STEM:
        text = "需配 1 张题干图"
    elif spec.get("source") == FIGURE_SOURCE_UNDECLARED:
        text = "题干提到图，但没说明要配什么图"
    else:
        text = "需要配图"
    return {
        "kind": kind,
        "text": text,
        "subject_shape": spec.get("subject_shape") or "",
        "description": spec.get("description") or "",
    }


def _empty_figure_stats() -> dict[str, int]:
    """`figure_needed` 统计的空壳。★ 所有返回分支都带上它 ——
    少一个键的表现是前端把「没有这道统计」读成 `undefined` 后直接不显示，
    于是「这批题里有 3 道要配图」永远到不了老师眼前。"""
    return {"stem": 0, "option": 0, "undeclared": 0, "unknown": 0}


def _normalize_options(raw: Any, question_type: str) -> list[dict[str, str]]:
    """选项归一化。

    ★ 三类容错，都是实测会遇到的形式：
      · `label` 给了小写 `a` → 统一大写（`create_question` 要求依次 A/B/C/D）
      · 直接给了字符串数组 `["甲","乙"]` → 按顺序补 label
      · 判断题给了 `["正确","错误"]` 但 label 是 `对/错` → 用规范值覆盖
    """
    items: list[Any] = raw if isinstance(raw, list) else []
    out: list[dict[str, str]] = []
    for i, it in enumerate(items):
        if isinstance(it, str):
            out.append({"label": chr(ord("A") + i), "content": _as_text(it)})
            continue
        if not isinstance(it, dict):
            continue
        label = _as_text(it.get("label")).upper()[:5]
        if not label:
            label = chr(ord("A") + i)
        content = _as_text(it.get("content") or it.get("text") or it.get("value"))
        if content:
            out.append({"label": label, "content": content})

    if question_type == QuestionType.TRUE_FALSE:
        # ★ 判断题的选项由系统统一生成，不采信模型的措辞。
        #   理由：`TRUE_FALSE_CONTENTS` 是卷面基准标签，学生端按它渲染
        #   可点选项（见 `constants.canonical_true_false_options`）。
        #   模型给「对/错」「√/×」会让同一份卷子上出现两套写法。
        from apps.common.constants import canonical_true_false_options

        return canonical_true_false_options()
    return out


def _normalize_answer(raw: Any, question_type: str) -> dict[str, Any]:
    """答案归一化。

    ★★ 这是最容易炸的一步，也是**必须宽容**的一步：

      模型输出 `{"value": "A"}` 是理想情况，实测会遇到：
        · `{"value": "a"}`          小写
        · `{"value": ["A","B"]}`    多选
        · `"A"`                      直接把答案给成字符串
        · `{"answer": "A"}`         键名换了一
        · `{"value": true}`         判断题布尔
        · `{"value": "正确"}`        判断题给成中文

      任何一种都**不是**「模型答错了」，而是格式随意。判成失败会让
      生题的成功率莫名其妙地低，而老师看到的错误信息毫无帮助。
    """
    # ① 剥掉可能的包层
    if isinstance(raw, dict) and "answer" in raw and "value" not in raw \
            and "blanks" not in raw:
        raw = raw["answer"]

    if question_type == QuestionType.TRUE_FALSE:
        v = raw.get("value") if isinstance(raw, dict) else raw
        if isinstance(v, bool):
            return {"value": v}
        s = _as_text(v).lower()
        if s in _TRUE_WORDS:
            return {"value": True}
        if s in _FALSE_WORDS:
            return {"value": False}
        raise _InvalidQuestion(f"判断题答案无法识别：{v!r}")

    if question_type in (QuestionType.SINGLE_CHOICE,
                         QuestionType.MULTIPLE_CHOICE):
        v = raw.get("value") if isinstance(raw, dict) else raw
        values = [v] if isinstance(v, str) else list(v or [])
        labels = [str(x).strip().upper() for x in values if str(x).strip()]
        if not labels:
            raise _InvalidQuestion("选择题答案为空")
        if question_type == QuestionType.SINGLE_CHOICE:
            if len(labels) != 1:
                raise _InvalidQuestion(
                    f"单选题给了 {len(labels)} 个答案：{labels}")
            return {"value": labels[0]}
        # 多选去重且保序
        return {"value": list(dict.fromkeys(labels))}

    # 填空 / 简答 / 分析 / 计算 / 作图 / 论述
    if question_type == QuestionType.FILL_BLANK:
        blanks = raw.get("blanks") if isinstance(raw, dict) else None
        if not isinstance(blanks, list) or not blanks:
            raise _InvalidQuestion("填空题答案缺少 blanks 数组")
        ok_blanks: list[dict[str, Any]] = []
        for b in blanks:
            if not isinstance(b, dict):
                continue
            acc = b.get("accepted")
            if isinstance(acc, str):
                acc = [acc]
            acc = [_as_text(x) for x in (acc or []) if _as_text(x)]
            if acc:
                ok_blanks.append({"accepted": acc})
        if not ok_blanks:
            raise _InvalidQuestion("填空题每个空的可接受答案都为空")
        return {"blanks": ok_blanks}

    # 主观题：答案存参考答案文本
    text = _as_text(raw.get("value") if isinstance(raw, dict) else raw)
    if not text and isinstance(raw, dict):
        # ★ 模型也常给 `{"text": ...}`（schema 里两种写法都出现过）。
        #   只读 `value` 会让一份写法合规的答案被判成「缺少参考答案」。
        text = _as_text(raw.get("text"))
    if not text:
        raise _InvalidQuestion("主观题缺少参考答案")
    # ★★ 键名必须是 `text`，不是 `value`（2026-11-07）。
    #   `answer_text_of()` 对主观题只读 `a.get("text")` —— 落成 `{"value":…}`
    #   时答案 JSON 有内容、`answer_text` 是空串：详情页「参考答案」空白、
    #   试卷与答案导出印不出答案、阅卷页右栏也空白，**全程不报错**。
    return {"text": text}


def _normalize(
    raw: Any, *, question_type: str,
    injected_ids: set[int] | None = None,
    require_cite: bool = False,
) -> dict[str, Any]:
    """把模型输出的**一道题**变成 `create_question` 的入参。

    抛 `_InvalidQuestion` 表示这道题不可用（记成失败项，不影响其他题）。

    `injected_ids` —— 本次**注入过**的条目 id。引用的唯一合法集合：
      越界的 id 被过滤（记进 `citation["dropped"]` 留痕），不静默接受。
      传 `None` 表示「调用方不校验引证」（只出现在直接调 `_normalize`
      做形态测试的场景），此时不做过滤。
    `require_cite` —— 过滤后一条不剩时是否判这道题失败。
    """
    if not isinstance(raw, dict):
        raise _InvalidQuestion("模型输出的题目不是对象")

    stem = _as_text(raw.get("stem"))
    if len(stem) < 5:
        raise _InvalidQuestion(f"题干过短（{len(stem)} 字）")
    if len(stem) > MAX_STEM_CHARS:
        raise _InvalidQuestion(
            f"题干过长（{len(stem)} 字 > {MAX_STEM_CHARS}），"
            f"截断会产生语义残缺的题")

    options = _normalize_options(raw.get("options"), question_type)
    # ★★ 整题（2026-11-07）：先判小问，再决定要不要答案。
    #   分析/计算/识图题带小问时，顶层 `answer` 由各小问派生 ——
    #   模型多给的那份**丢掉**（不是静默降级：它不携带额外信息，
    #   父题答案 100% 由小问决定，清掉它不丢任何内容），但要留日志，
    #   因为「模型不听话」这件事该在日志里看得见。
    subs = _normalize_sub_questions(raw.get("sub_questions"), question_type)
    if subs and raw.get("answer"):
        logger.warning(
            "生题：题型 %s 已给 %d 个小问，顶层 answer 已忽略（由小问派生）",
            question_type, len(subs),
        )
    if subs:
        answer = {}
    else:
        answer = _normalize_answer(raw.get("answer"), question_type)

    # ★ 选择题答案必须落在选项里 —— 在本地先判，
    #   错误信息比 `create_question` 抛上来的更贴题（带题号）。
    if question_type in (QuestionType.SINGLE_CHOICE,
                         QuestionType.MULTIPLE_CHOICE):
        labels = {o["label"] for o in options}
        v = answer.get("value")
        want = [v] if isinstance(v, str) else list(v or [])
        missing = [x for x in want if x not in labels]
        if missing:
            raise _InvalidQuestion(
                f"答案 {missing} 不在选项 {sorted(labels)} 里")

    # ── 配图声明（B5）──
    #
    # ★★ 这一步是 B5 的**全部意义所在**：schema 里加了 `figure_spec`
    #    而 `_normalize` 不读它，模型给了也白给 —— 而「白给」不报错，
    #    表现只是「AI 好像从来不需要配图」。这一节就是那个接住的手。
    #
    # ★ `_undeclared_figure_spec` 只在模型**没声明**时兜底：题干提了
    #   「如图」，而 `usable_for_paper()` 正是靠这几个关键词把这题拦在
    #   组卷之外。不在这里留痕，老师只会看到「这题进不了组卷池」，
    #   永远猜不到原因是缺图。
    figure_spec = _normalize_figure_spec(
        raw.get("figure_spec"), question_type=question_type)
    if figure_spec is None:
        figure_spec = _undeclared_figure_spec(stem)

    # ── 引证：申报 → 过滤越界 → 缺省判失败 ──
    declared = _as_int_list(raw.get("cited_entry_ids"))
    if injected_ids is None:
        cited, dropped = declared, []
    else:
        cited = [i for i in declared if i in injected_ids]
        dropped = [i for i in declared if i not in injected_ids]
    if dropped:
        # ★ 记 warning 而不是静默：越界 id 说明模型在「凭印象编 id」，
        #   这是引证契约要抓的行为本身，不该只体现在一个计数上。
        logger.warning(
            "生题引用了未注入的条目 id=%s（已过滤，剩余 %s）", dropped, cited)
    if require_cite and not cited:
        raise _InvalidQuestion(
            "未申报有效依据（cited_entry_ids 为空或全部不在注入范围内）",
            code="CITATION_MISSING",
        )

    return {
        "stem_text": stem,
        "answer": answer,
        "options": options,
        "explanation": _as_text(raw.get("explanation")),
        "difficulty": _clamp_difficulty(raw.get("difficulty")),
        "cognitive_level": _clamp_cognitive(raw.get("cognitive_level")),
        "confidence": _clamp01(raw.get("confidence")),
        "citation": {
            "entry_ids": cited,
            "dropped": dropped,
            "quote": _as_text(raw.get("evidence_quote"))[:MAX_QUOTE_CHARS],
        },
        # ★ 恒有键，值是 `None` 或字典 —— 不写成「有需求才带这个键」：
        #   两个分支的形状不同，调用方少一次 `in` 判断，也少一处会漏判的地方。
        "figure_spec": figure_spec,
        #: 整题的小问（独立题为空列表）。★ 恒有键，理由同上。
        "sub_questions": subs,
    }


def _normalize_sub_questions(
    raw: Any, question_type: str,
) -> list[dict[str, Any]]:
    """模型输出的整题小问 → `create_question(sub_questions=…)` 的形状。

    ★★ 这一步是「AI 生题支持新分析题」的**全部意义所在**：
      schema 里加了 `sub_questions`、prompt 里要了，但这里不读，
      模型给了也白给 —— 而「白给」不报错，表现只是
      「AI 生成的分析题永远是一条题干 + 一段答案」，与新题库结构对不上。

    契约：
      · 题型不在宿主题型集合（分析/计算/识图）时给了小问 → **报错**。
        丢掉等于把「一题多问」压成「一问」：题干里的「(1)(2)(3)」还在，
        分值与答案却少了几问，而且不会有任何提示。
      · 序号在这里**按顺序重排**（1..N）：序号是挂点键（`SUB_n`），
        模型写重复或跳号会让两问抢同一个配图挂点。
      · 答案形状交给 `_normalize_answer()`（它已经宽容 7 种脏格式），
        作图题允许空（答案是图，不是文字）。
    """
    from apps.common.constants import (
        SUB_QUESTION_HOST_TYPES,
        SUB_QUESTION_TYPES,
        QuestionType,
    )

    if not raw:
        return []
    if not isinstance(raw, list):
        raise _InvalidQuestion("sub_questions 不是数组")
    if question_type not in SUB_QUESTION_HOST_TYPES:
        raise _InvalidQuestion(
            f"{question_type} 不该带小问（整题只允许 "
            f"{sorted(str(v) for v in SUB_QUESTION_HOST_TYPES)}）")

    out: list[dict[str, Any]] = []
    for idx, s in enumerate(raw, 1):
        if not isinstance(s, dict):
            raise _InvalidQuestion(f"第 {idx} 个小问不是对象")
        qtype = _as_text(s.get("qtype") or s.get("type")).upper()
        if qtype not in SUB_QUESTION_TYPES:
            raise _InvalidQuestion(
                f"第 {idx} 个小问的题型 {qtype!r} 不在允许集合")
        stem = _as_text(s.get("stem") or s.get("stem_text"))
        if not stem:
            raise _InvalidQuestion(f"第 {idx} 个小问缺少题干")
        try:
            score = float(s.get("score"))
        except (TypeError, ValueError):
            raise _InvalidQuestion(
                f"第 {idx} 个小问的配分不是数字") from None
        if score <= 0:
            raise _InvalidQuestion(f"第 {idx} 个小问的配分必须大于 0")

        options = _normalize_options(s.get("options"), qtype)
        ans_raw = s.get("answer")
        if qtype == QuestionType.DRAWING and not ans_raw:
            answer: dict[str, Any] = {}
        else:
            answer = _normalize_answer(ans_raw, qtype)

        out.append({
            "no": idx,
            "qtype": qtype,
            "stem_text": stem,
            "score": score,
            "options": options,
            "answer": answer,
        })
    return out


# ══════════════════════════════════════════════════════════════
#  答案反查（P1-B · solve-then-verify）
# ══════════════════════════════════════════════════════════════
#
# ★★ 这是整条生成链路里**唯一客观可判定**的质量信号：
#    「模型独立作答」与「出题时给的答案」是否一致 —— 一致/不一致是二值的，
#    不像 LLM-as-judge 的分数那样有解释空间。
#
# ★ 但它只能抓**矛盾**，不能证明「一致就一定对」：两次都错成一样是存在的
#   （同源偏差）。所以结论写成「待复核」，不写「答案错误」。
#
# ★ 反查**只做客观题**（单选/多选/判断）：
#   填空题有多个空、每个空又有多个可接受写法，二值比对会把「同义答案」
#   判成矛盾，误标率高于收益 —— 那类题交给老师，比给一个假信号好。

#: 反查的提示词 key。★ 与 `prompt_baseline.VERIFY_ANSWER` 同场景。
VERIFY_PROMPT_KEY = "verify_answer.v1"

#: 取不到模板时的兜底提示词（与基线同口径，只是没有分节排版）。
DEFAULT_VERIFY_PROMPT = (
    "你在独立作答：输入只有题干和选项，没有答案。\n"
    "1. 只依据题干与选项作答，信息不足时 answer 给空串、confident 给 false。\n"
    "2. 单选填一个字母；多选填逗号分隔的字母；判断题填「正确」或「错误」。\n"
    "3. reason 写清依据；凭感觉视为没有依据。\n"
    "只输出 JSON，不要输出任何解释性文字。"
)

ANSWER_CONFIRMED = "CONFIRMED"
ANSWER_SUSPECT = "SUSPECT"
ANSWER_SKIPPED = "SKIPPED"

#: ★ P2-C：答案无依据标记（方案 4.2 R12）。判据**客观可判**——
#:   模型自报引文经 `_verify_quote_p2` 校验失败（UNSUPPORTED/MISSING），
#:   即"这道题的答案在知识库里找不到出处"。
#:   只做 answer_unsupported，不做 conflict（"答案与教材矛盾"要模型判断，
#:   仍带自证色彩，推下期）。
ANSWER_UNSUPPORTED = "UNSUPPORTED"

#: 可反查的题型（客观、二值可判）。
VERIFYABLE_TYPES = frozenset({
    QuestionType.SINGLE_CHOICE,
    QuestionType.MULTIPLE_CHOICE,
    QuestionType.TRUE_FALSE,
})

VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["answers"],
    "properties": {
        "answers": {
            "type": "array",
            "description": "逐题作答，题号必须与输入一一对应",
            "items": {
                "type": "object",
                "required": ["index", "answer"],
                "properties": {
                    "index": {"type": "integer"},
                    "answer": {
                        "type": "string",
                        "description": (
                            "单选 `A`；多选 `A,C`；判断题 `正确`/`错误`；"
                            "无法作答给空字符串"
                        ),
                    },
                    "reason": {"type": "string"},
                    "confident": {"type": "boolean"},
                },
            },
        },
    },
}


def _empty_answer_stats() -> dict[str, int]:
    """`answer_check` 统计的空壳（所有返回分支都带上同一个形状）。"""
    return {
        "checked": 0, "confirmed": 0, "suspect": 0, "skipped": 0,
        # ★ P2-C：答案无依据计数（引文校验失败，客观可判）。
        "unsupported": 0,
    }


def _empty_exam_learning() -> dict[str, Any]:
    return {
        "used": False,
        "exemplar_ids": [],
        "exemplar_count": 0,
        "spec_used": False,
        "tier_hits": [],
        "anti_copy_rejected": 0,
    }


def empty_receipts() -> dict[str, Any]:
    """生题的四组回执空壳：`citation` / `answer_verify` / `figure_needed` / `exam_learning`。

    ★★ 公开给 `views.py`（同步路径）与 `tasks.py`（异步路径）共用。
    在这之前，异步路径透传了 `citation` / `answer_verify`，同步路径**漏了** ——
    于是「有 3 道答案待复核」只在异步时显示得出来，同步时前端读到
    `undefined` 后一律按 0 处理，功能看起来是好的（题目确实落库了）。

    ★ 这个函数的唯一价值就是「两处别分叉」：以后再加一个回执组，
      只改这里 + 各路径的 `summary` 产出，不用再想起第三个调用点。
    """
    return {
        "citation": _empty_citation_stats(),
        "answer_verify": _empty_answer_stats(),
        "figure_needed": _empty_figure_stats(),
        "exam_learning": _empty_exam_learning(),
    }


def _answer_equal(
    expected: dict[str, Any], given: str, question_type: str,
) -> bool | None:
    """模型独立作答与既定答案是否一致。`None` = 无法判定（按 SKIPPED 计）。"""
    got = _as_text(given)
    if not got:
        return None

    if question_type == QuestionType.TRUE_FALSE:
        s = got.lower()
        if s in _TRUE_WORDS:
            got_v: Any = True
        elif s in _FALSE_WORDS:
            got_v = False
        else:
            return None
        return got_v is expected.get("value")

    if question_type == QuestionType.SINGLE_CHOICE:
        want = str(expected.get("value") or "").strip().upper()
        # 模型可能写「A. 升角小于…」→ 取首字母
        head = got.strip().upper()[:1]
        return bool(want) and head == want

    if question_type == QuestionType.MULTIPLE_CHOICE:
        import re as _re

        got_set = {
            x.strip().upper()[:1]
            for x in _re.split(r"[,，、;；\s]+", got) if x.strip()
        }
        want_set = {
            str(x).strip().upper()[:1]
            for x in (expected.get("value") or []) if str(x).strip()
        }
        return bool(want_set) and got_set == want_set

    return None


def _verify_answers(
    *,
    org_id: int,
    operator_id: int | None,
    question_type: str,
    items: list[tuple[int, dict[str, Any]]],
    grade_band: str = "",
) -> dict[int, dict[str, Any]]:
    """把这一批题**不含答案**地再问模型一遍，逐题比对。

    返回 `{index: {"state", "model_answer", "reason", "confident"}}`。

    ★★ 一次调用问整批，不按题调用：10 道题分批问 = 10 次 system prompt
      开销，而 `count` 上限本来就是 10。
    ★ 不是客观题 / 关掉开关 / 调用失败 → 返回空字典或全 `SKIPPED`，
      **不影响题目落库**。反查是附加信号，不是门禁。
    """
    if question_type not in VERIFYABLE_TYPES or not items:
        return {}

    payload, mapping, field_names = sanitize(
        {
            "questions": [
                {
                    "index": idx,
                    "type": question_type,
                    "stem": norm["stem_text"],
                    "options": [
                        # ★ 兼容两种键名：`_normalize_options` 给的是 `content`，
                        #   而判断题走 `canonical_true_false_options()` 给的是
                        #   `content_text`（系统规范值）。只读 `content` 会在
                        #   判断题上 KeyError —— 而它发生在反查里，表现为
                        #   「生成了题但反查整批炸掉」，比没有反查更难查。
                        {"label": o.get("label", ""),
                         "content": o.get("content") or o.get("content_text") or ""}
                        for o in norm["options"]
                    ],
                }
                for idx, norm in items
            ],
        },
        org_id=org_id,
        grade_band=grade_band,
        persist_mapping=False,
    )

    template_key, system_prompt, prompt_version = _resolve_prompt(
        org_id, grade_band,
        task=AITask.VERIFY_ANSWER,
        default_key=VERIFY_PROMPT_KEY,
        fallback=DEFAULT_VERIFY_PROMPT,
    )

    req = AIRequest(
        task=AITask.VERIFY_ANSWER,
        prompt_template_key=template_key,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        output_schema=VERIFY_SCHEMA,
        # ★ 温度 0：同一道题问两遍应该得到同一个答案，否则这个信号是噪声。
        options={"temperature": 0.0},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type=None,
        business_id=None,
        system_prompt=system_prompt,
        prompt_version=prompt_version,
        mapping=mapping,
        field_names=field_names,
    )

    def _all_skipped(reason: str) -> dict[int, dict[str, Any]]:
        return {
            idx: {"state": ANSWER_SKIPPED, "model_answer": "", "reason": reason}
            for idx, _ in items
        }

    try:
        # ★ 走 `invoke` 不走 `invoke_with_kb_gate`：输入就是这道题本身，
        #   没有「依据不足」这回事。闸门在这里只会误杀。
        res = AIOrchestrator.invoke(req, ctx=ctx)
    except Exception as exc:  # noqa: BLE001
        logger.exception("答案反查调用失败 org=%s", org_id)
        return _all_skipped(f"{type(exc).__name__}: {exc}"[:120])

    if res.status != STATUS_SUCCESS:
        logger.warning(
            "答案反查未成功 org=%s status=%s reason=%s",
            org_id, res.status, res.error_message or res.reject_reason,
        )
        return _all_skipped(res.error_message or res.reject_reason
                            or res.status)

    data = res.restored_data(mapping) or {}
    rows = data.get("answers")
    if not isinstance(rows, list):
        return _all_skipped("反查输出缺少 answers 数组")

    by_index: dict[int, dict[str, Any]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            idx = int(r.get("index"))
        except (TypeError, ValueError):
            continue
        by_index[idx] = r

    out: dict[int, dict[str, Any]] = {}
    for idx, norm in items:
        r = by_index.get(idx)
        if r is None:
            # ★ 漏答不能当「一致」：模型没答这道题，信息量为零。
            out[idx] = {
                "state": ANSWER_SKIPPED, "model_answer": "",
                "reason": "模型未对这道题作答",
            }
            continue
        given = _as_text(r.get("answer"))
        same = _answer_equal(norm["answer"], given, question_type)
        if same is None:
            state = ANSWER_SKIPPED
        elif same:
            state = ANSWER_CONFIRMED
        else:
            state = ANSWER_SUSPECT
        out[idx] = {
            "state": state,
            "model_answer": given[:120],
            "reason": _as_text(r.get("reason"))[:200],
            "confident": bool(r.get("confident")),
        }
    return out


# ══════════════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════════════


def generate_questions(
    *,
    org_id: int,
    operator_id: int | None,
    node_ids: list[int],
    question_type: str,
    count: int = 1,
    difficulty: float | None = None,
    stem_hint: str = "",
    chapter_id: int | None = None,
    max_cost_yuan: float | None = None,
    use_exam_learning: bool = True,
    exam_exemplar_ids: list[int] | None = None,
    run_id: int | None = None,
) -> dict[str, Any]:
    """生成 `count` 道题并落库为 DRAFT。

    参数：
        `node_ids`      —— 目标知识点（至少一个；第一个决定课程）
        `chapter_id`    —— 章节（`knowledge.Task`），可空
        `run_id`        —— 传了才推进 `TaskRun` 进度；`None` 表示纯算不记账

    返回结构见模块顶部；**不抛业务异常**（前置条件不满足时抛 `ZfError`，
    由视图转成 400/404）。

    ★★ 逐题独立落库（与批改同一语义）：5 道题里 2 道查重命中，
      另外 3 道**必须**留下。整批回滚会让老师「生成了 5 道，一道没得到」，
      而原因只是其中一道重复 —— 那 3 道有用的题被浪费了。
    """
    from apps.knowledge.selectors import KnowledgeNodeSelector
    from apps.knowledge.services import KnowledgeEntryService
    from apps.questionbank.services import QuestionService

    nodes = list(KnowledgeNodeSelector.by_ids(org_id, node_ids))
    if not nodes:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                      detail="指定的知识点不存在或不属于本机构")
    course_id = nodes[0].course_id
    grade_band = getattr(nodes[0], "grade_band", "") or ""
    want = max(1, min(int(count or 1), 10))

    # ── 依据：复用视图闸门检索出来的同一批条目 ──
    from apps.ai.services import KnowledgeGateService

    hit = KnowledgeGateService.retrieve(org_id=org_id, node_ids=list(node_ids))
    entry_ids = list(hit["entry_ids"])
    kb = _kb_payload(org_id, entry_ids)
    related_kb = _load_related_graph_entries(org_id, list(node_ids), entry_ids)
    # ★ D7：0 条不再拒绝，只留软提示。老师看到黄条后可自行判断要不要继续。
    kb_warning = AIOrchestrator.kb_gate_warning(
        task=TASK, kb_hit_count=len(entry_ids),
    )

    # ── 章节校验：不传错的 id 给外键 ──
    task_id = _validated_task_id(org_id, chapter_id)

    # ── 已有题目：喂给模型「别重复这些」（在花钱之前约束，而不是落库才拦） ──
    existing = _existing_questions(org_id, list(node_ids))

    # ── 引证契约开关：默认强制；0 条注入时无从引证，转为软提示（D7）──
    require_cite = require_citation(org_id) and bool(entry_ids)
    # ── 答案反查开关（P1-B）：默认开 ──
    verify_answers = _ai_flag(org_id, "ai.answer_verify", default=True)

    # ── 脱敏（第一重强制）：出站前把正文里的姓名/校名/电话换 token ──
    raw_payload: dict[str, Any] = {
        "question_type": question_type,
        "count": want,
        "difficulty": difficulty,
        "stem_hint": (stem_hint or "")[:500],
        "knowledge_points": [{"node_name": n.name} for n in nodes],
        "course_code": getattr(nodes[0], "subject", "") or "",
        "kb_entries": kb,
        # ★ 键名就是提示词里的 `{{existing_questions}}`：
        #   模型实际收到的是「输入：<payload JSON>」，不是一个渲染好的
        #   模板正文。名字对不上，模型就看不到这批既有题。
        "existing_questions": existing,
    }
    if related_kb:
        raw_payload["related_knowledge"] = related_kb

    exam_learning_summary = _empty_exam_learning()
    picked_exemplars: list[dict[str, Any]] = []
    if use_exam_learning and course_id:
        from apps.exam.selectors import ExamLearningSelector

        lctx = ExamLearningSelector.learning_context(
            org_id=org_id,
            course_id=course_id,
            node_ids=list(node_ids),
            question_type=question_type,
            limit=3,
            pinned_ids=exam_exemplar_ids,
        )
        picked_exemplars = list(lctx.get("exemplars") or [])
        spec_obj = lctx.get("spec") or {}
        spec_rules = spec_obj.get("rules") or {}
        if picked_exemplars:
            raw_payload["exam_exemplars"] = [
                {
                    "id": ex["id"],
                    "year": ex.get("year"),
                    "question_type": ex.get("question_type"),
                    "stem_text": str(ex.get("stem_text") or "")[:400],
                    "options": (ex.get("options") or [])[:6],
                    "answer_text": str(ex.get("answer_text") or "")[:120],
                    "exemplar_note": str(ex.get("exemplar_note") or "")[:200],
                }
                for ex in picked_exemplars
            ]
        if spec_rules:
            raw_payload["exam_spec"] = spec_rules

        if picked_exemplars or spec_rules:
            exam_learning_summary = {
                "used": True,
                "exemplar_ids": [ex["id"] for ex in picked_exemplars],
                "exemplar_count": len(picked_exemplars),
                "spec_used": bool(spec_rules),
                "tier_hits": [ex.get("tier") for ex in picked_exemplars],
                "anti_copy_rejected": 0,
            }
            raw_payload["exam_learning_rule"] = (
                "你已收到同课程/同考点的真题范例（exam_exemplars）与命题规范（exam_spec）。"
                "请学习真题的设问视角、工程/生活情境贴合度与干扰项设计规律，结合知识库依据出原创题；"
                "严禁照抄真题题干或仅替换人名/数字，知识要点与数值依据仍以 kb_entries 为准。"
            )

    payload, mapping, field_names = sanitize(
        raw_payload,
        org_id=org_id,
        grade_band=grade_band,
        persist_mapping=False,
    )

    # ★ 整题指令随 payload 下发（见 `SUB_QUESTION_RULE` 的注释：
    #   生效提示词在库里，代码里的 DEFAULT_SYSTEM_PROMPT 只是兜底）。
    #   ★★ 放在 `sanitize()` **之后**加：这段是常量中文、没有 PII，
    #   塞进去还要在 `TEXT_KEYS` 白名单登记，漏登记就是「新键明文出站」（V-82）。
    if question_type in SUB_QUESTION_HOST_TYPES:
        payload["sub_question_rule"] = SUB_QUESTION_RULE.format(
            qtype=question_type)

    template_key, system_prompt, prompt_version = _resolve_prompt(
        org_id, grade_band)

    req = AIRequest(
        task=TASK,
        prompt_template_key=template_key,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        output_schema=OUTPUT_SCHEMA,
        kb_entry_ids=entry_ids,
        max_cost_yuan=max_cost_yuan,
        options={"temperature": 0.7},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        # ★ 没有 business_id：题目还没生成出来。`ai_call_log` 的
        #   business 字段留空，事后靠 `source_ref.ai_call_log_id` 反查。
        business_type=None,
        business_id=None,
        system_prompt=system_prompt,
        prompt_version=prompt_version,
        kb_entry_ids=entry_ids,
        mapping=mapping,
        field_names=field_names,
    )

    # ★★ 必须走带闸门的入口：没有依据就不调模型（省一次注定低质的调用，
    #    更是不给模型编造的机会）。
    #
    # ★ 两层异常处理，语义不同：
    #   · `ZfError`（最典型是余额不足 402）→ **原样上抛**。
    #     前端要靠这个分支拿到「还差 x 积分」，吞掉就变成一句无用的
    #     「生成失败」，老师只能反复重试。凭据的终态由 `dispatch` 兜。
    #   · 其他任何异常（SDK 抛出未预期错误）→ 转成失败结果。
    #     不许 500 穿透：老师看到的是 500，而真正原因在 provider 里。
    try:
        result: AIResult = AIOrchestrator.invoke_with_kb_gate(req, ctx=ctx)
    except ZfError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "AI 生题调用异常 org=%s nodes=%s", org_id, node_ids)
        _bump_many(run_id, ok=0, bad=want)
        return {
            "status": "FAILED",
            "created": [], "created_count": 0,
            "failed": [{"index": 0,
                        "error": f"{type(exc).__name__}: {exc}"[:200]}],
            "failed_count": want,
            "call_log_id": None, "provider": "", "model": "",
            "prompt_template": template_key, "prompt_version": prompt_version,
            "kb_entry_ids": entry_ids, "kb_warning": kb_warning, "cost_yuan": 0.0,
            "citation": _empty_citation_stats(),
            "answer_verify": _empty_answer_stats(),
            "figure_needed": _empty_figure_stats(),
            "exam_learning": exam_learning_summary,
        }

    base: dict[str, Any] = {
        "call_log_id": result.call_log_id,
        "provider": result.provider,
        "model": result.model,
        "prompt_template": template_key,
        "prompt_version": prompt_version,
        "kb_entry_ids": entry_ids,
        "kb_warning": kb_warning,
        "cost_yuan": float(result.cost_yuan or 0.0),
        "latency_ms": result.latency_ms,
        "retries": result.retries,
        "degraded_from": list(result.degraded_from or []),
    }

    if result.status != STATUS_SUCCESS:
        # ★ 失败不吞：把编排层的结论原样带回
        #   （限流/超时/结构不合法/闸门拒绝/厂商不可用）。
        reason = result.error_message or result.reject_reason or result.status
        logger.warning(
            "AI 生题失败 org=%s nodes=%s status=%s: %s",
            org_id, node_ids, result.status, reason,
        )
        _bump_many(run_id, ok=0, bad=want)
        return {
            **base,
            "status": result.status,
            "created": [], "created_count": 0,
            "failed": [{"index": 0, "error": reason}],
            "failed_count": want,
            "reject_reason": result.reject_reason or "",
            "citation": _empty_citation_stats(),
            "answer_verify": _empty_answer_stats(),
            "figure_needed": _empty_figure_stats(),
            "exam_learning": exam_learning_summary,
        }

    data = result.restored_data(mapping) or {}
    raw_items = data.get("questions")
    if not isinstance(raw_items, list):
        raw_items = []
    # ★ 模型可能多给：截到 want。多出的不落库 —— 老师说 3 道，
    #   生成 7 道会让人以为要审核 7 道。
    raw_items = raw_items[:want]

    created: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    cite_stats = _empty_citation_stats()

    # ── ① 先全部归一化，再统一落库 ──
    #
    # ★ 为什么拆两步：quote 校验要拿「本批所有被引条目的完整正文」，
    #   一次查完比逐题查省 N-1 次查询。而且归一化失败（题干过短、
    #   答案越界、没申报依据）根本不需要查正文。
    prepared: list[tuple[int, dict[str, Any]]] = []
    injected = set(entry_ids)
    for idx, raw in enumerate(raw_items, start=1):
        # ★ 越界 id 的留痕**必须在归一化之前**统计：
        #   一旦归一化抛 `CITATION_MISSING`（过滤后一条不剩），
        #   就走不到返回值了 —— 而「模型凭印象编 id」正是最该被看见的情况。
        if isinstance(raw, dict):
            declared = _as_int_list(raw.get("cited_entry_ids"))
            cite_stats["dropped_ids"] += sum(
                1 for i in declared if i not in injected)
        try:
            norm = _normalize(
                raw, question_type=question_type,
                injected_ids=injected, require_cite=require_cite,
            )
        except _InvalidQuestion as exc:
            failed.append({
                "index": idx, "error": str(exc)[:200], "reason": exc.code,
            })
            if exc.code == "CITATION_MISSING":
                cite_stats["missing"] += 1
            _bump_many(run_id, ok=0, bad=1)
            continue
        prepared.append((idx, norm))

    # ── ② 一次取齐被引条目的完整正文 + 原文块，逐题判 quote ──
    cited_all = sorted({
        eid for _, n in prepared for eid in n["citation"]["entry_ids"]
    })
    contents = _entry_contents(org_id, cited_all)
    # P2：原文块证据图。没有 BlockRef 的存量条目这里为空，自动走正文回退。
    block_map = _block_evidence(org_id, cited_all)
    # ★ 方案 51：卡级校验优先（正文→出处摘录），旧块校验作为存量兜底。
    from apps.knowledge.spans import card_evidence_map, verify_quote_in_cards

    span_map = card_evidence_map(org_id, cited_all)
    p2_block_hits = sum(len(v) for v in block_map.values())

    # cite_states: idx → (状态, 命中条目 id, 命中块 id, 校验方式)
    cite_states: dict[int, tuple[str, int | None, int | None, str]] = {}
    # ★ 2026-12-06（方案 49 §B5.5）：引文校验从「二值」升级为「先归因、再定分」。
    #   旧行为是「UNSUPPORTED 一律 confidence×0.7」——块里有错字时，
    #   模型**照抄错字**拿满分、**纠正错字**反被判伪并降权（实测 block 3398）。
    #   新行为：按相似度分四档，只有 FABRICATED 才重罚；NEAR_MISS 落在块的
    #   污染带内时算**块的**责任，并把该块推进修订队列。
    from apps.knowledge.block_quality import (
        TIER_NEAR, TIER_PARAPHRASE, anchor_factor, confidence_of,
        consistency_factor, hit_dirty_span, tier_of,
    )
    quality_map = _block_quality(org_id, block_map)
    cite_factors: dict[int, float] = {}
    quality_flags: list[dict] = []

    for idx, norm in prepared:
        citation = norm["citation"]
        state, hit_id, verify_method = verify_quote_in_cards(
            citation["quote"], citation["entry_ids"], contents, span_map)
        hit_block_id = None
        if state != CITATION_SUPPORTED:
            # 存量无出处的卡：仍按块校验（S6 删块后这段一起删）
            state, hit_id, hit_block_id, verify_method = _verify_quote_p2(
                citation["quote"], citation["entry_ids"], block_map, contents)
        if not citation["entry_ids"]:
            state = CITATION_MISSING
            verify_method = "no_cited_entry"

        # ── 四档归因（只在"有引文但未逐字命中"时需要）──
        tier, ratio, dirty = "", 0.0, False
        if citation["quote"] and state != CITATION_SUPPORTED:
            best_blk = _best_block_for(citation["entry_ids"], block_map)
            if best_blk is not None:
                tier, ratio = tier_of(citation["quote"], best_blk["text"])
                dirty = hit_dirty_span(
                    citation["quote"], best_blk["text"],
                    (quality_map.get(best_blk["block_id"]) or {}).get("defects") or [],
                )
                if tier == TIER_NEAR and dirty:
                    # ★ 不归罪模型：判 BLOCK_SUSPECT，并给这块记一次待修订
                    state = CITATION_BLOCK_SUSPECT
                    verify_method = "block_suspect_near_miss"
                    quality_flags.append({
                        "block_id": best_blk["block_id"], "seq": best_blk.get("seq"),
                        "reason": "AUTO_QUOTE_MISMATCH", "ratio": ratio,
                    })
                elif tier == TIER_NEAR:
                    verify_method = "near_miss_minor_rewrite"
                elif tier == TIER_PARAPHRASE:
                    state = CITATION_PARAPHRASE
                    verify_method = "paraphrase"

        # ── 四因子置信度 ──
        blk_q = quality_map.get(hit_block_id) or {}
        cf = 1.0
        if state == CITATION_UNSUPPORTED:
            cf = 0.0
        elif state == CITATION_PARAPHRASE:
            cf = 0.80
        elif tier == TIER_NEAR and not dirty:
            cf = 0.95
        # 块质量因子：命中块的分级；未命中块按最差命中块算
        bf = 1.0
        if hit_block_id and blk_q:
            bf = 0.85 if dirty else (1.0 if blk_q.get("grade") == "A" else 0.95)
            if blk_q.get("grade") == "C":
                bf = 0.85   # C 级块仍可引用，只降分；不判 0（避免把存量全打成低分）
        fact = _fact_anchors(norm.get("stem_text") or "")
        af = anchor_factor(fact, blk_q.get("anchors") or [])
        sf = consistency_factor(
            norm.get("type") or "", norm.get("stem_text") or "",
            {o.get("label"): (o.get("content") or o.get("content_text") or "")
             for o in (norm.get("options") or [])},
            (norm.get("answer") or {}).get("value") or "",
        )
        norm["model_confidence"] = norm["confidence"]
        norm["confidence"] = confidence_of(
            model_confidence=norm["confidence"], citation_factor=cf,
            block=bf, anchor=af, consistency=sf)
        norm["confidence_parts"] = {
            "citation": cf, "block": bf, "anchor": af, "consistency": sf,
        }
        cite_factors[idx] = cf

        if state in (CITATION_UNSUPPORTED,):
            logger.warning(
                "生题引证未支持 org=%s index=%s cited=%s quote=%r ratio=%s",
                org_id, idx, citation["entry_ids"], citation["quote"][:40], ratio,
            )
        cite_states[idx] = (state, hit_id, hit_block_id, verify_method)

    # ── ③ 答案反查（P1-B）：不含答案再问一遍模型，逐题比对 ──
    #
    # ★ 放在落库**之前**：反查结果要写进 `source_ref`，落库后再补就要多一次
    #   UPDATE，而且中间那一瞬题目的「质量信号」是缺失的。
    # ★ 失败/关掉 → 空字典，题目照常落库（反查是附加信号，不是门禁）。
    checks: dict[int, dict[str, Any]] = {}
    if verify_answers and prepared:
        checks = _verify_answers(
            org_id=org_id, operator_id=operator_id,
            question_type=question_type, items=prepared,
            grade_band=grade_band,
        )

    answer_stats = _empty_answer_stats()
    figure_stats = _empty_figure_stats()
    from difflib import SequenceMatcher
    for idx, norm in prepared:
        if picked_exemplars:
            cand_stem = "".join(str(norm.get("stem_text") or "").split())
            copied_ex = None
            max_sim = 0.0
            for ex in picked_exemplars:
                ex_stem = "".join(str(ex.get("stem_text") or "").split())
                if not cand_stem or not ex_stem:
                    continue
                sim = SequenceMatcher(None, cand_stem, ex_stem).ratio()
                if sim >= 0.82 and sim > max_sim:
                    max_sim = sim
                    copied_ex = ex
            if copied_ex is not None:
                exam_learning_summary["anti_copy_rejected"] += 1
                failed.append({
                    "index": idx,
                    "error": f"生成题干与真题范例 #{copied_ex['id']} 相似度过高（{max_sim:.2f}），已拦截",
                })
                _bump_many(run_id, ok=0, bad=1)
                continue
        citation = norm["citation"]
        state, hit_id, hit_block_id, verify_method = cite_states[idx]
        check = checks.get(idx) or {}
        # ★★ P2-C：答案无依据（answer_unsupported）。
        #   判据是**引文校验失败**（UNSUPPORTED / MISSING）——模型自报的
        #   依据在知识库里找不到出处。不引入新 LLM 调用，不改 check 的
        #   三态（CONFIRMED/SUSPECT/SKIPPED 保持不变，既有脚本依赖它），
        #   只加一个正交标记 + 复核入口（DRAFT 状态 + 置信度降权已在上面）。
        answer_unsupported = state in (CITATION_UNSUPPORTED, CITATION_MISSING)
        # ★ 不往 check 里塞键：check 为空表示"没做反查"，若塞入标记会让
        #   `if check:` 误判为反查过、随后读 check["state"] 触发 KeyError。
        #   标记走独立的 answer_unsupported 变量，与 check 三态正交。
        # ★ 配图需求摘要：给界面用的那句中文由后端拼（见 `_figure_brief`），
        #   前端只负责显示，不自己解释 `kind`。
        figure = _figure_brief(norm["figure_spec"])

        try:
            q = QuestionService.create_question(
                org_id=org_id,
                course_id=course_id,
                question_type=question_type,
                stem_text=norm["stem_text"],
                answer=norm["answer"],
                options=norm["options"],
                # ★★ 整题：小问必须在这里传下去（2026-11-07）。
                #   `create_question` 早就支持，`_normalize` 现在也解析了，
                #   唯独这一行不传的话，模型给的小问会被**静默丢掉**：
                #   题照样落库，只是从「一题三问」变成「一段题干」。
                sub_questions=norm.get("sub_questions") or None,
                node_ids=list(node_ids),
                explanation=norm["explanation"],
                difficulty=norm["difficulty"],
                cognitive_level=norm["cognitive_level"],
                # ★ 恒 DRAFT + AI_GENERATED：本函数不接受覆盖。
                status="DRAFT",
                source_type=QuestionSourceType.AI_GENERATED,
                source_ref={
                    "ai_call_log_id": result.call_log_id,
                    "prompt_template": template_key,
                    "prompt_version": prompt_version,
                    # 注入的全部条目（成本与检索口径）
                    "kb_entry_ids": entry_ids,
                    # ★ 这道题**自报**用了哪几条 —— 两级计分只认这个，
                    #   不认上面那份注入清单（否则会把采纳平摊给无关条目）。
                    "cited_entry_ids": citation["entry_ids"],
                    "evidence_quote": citation["quote"],
                    "citation_state": state,
                    **({"exam_learning": exam_learning_summary} if exam_learning_summary["used"] else {}),
                    **({"citation_hit_entry_id": hit_id} if hit_id else {}),
                    # ★ P2：引文校验的真实来源（原文块 / 条目正文回退 / 无出处）。
                    #   有命中块才写 id，没命中不写键——避免「有 key 但空值」被
                    #   前端当成有效依据。
                    **({"citation_hit_block_id": hit_block_id}
                       if hit_block_id else {}),
                    **({"citation_verify_method": verify_method}
                       if verify_method else {}),
                    **({"cited_entry_ids_dropped": citation["dropped"]}
                       if citation["dropped"] else {}),
                    # ★ 答案反查结论（P1-B）。没有反查就不写这个键 ——
                    #   写成 `{"state": "SKIPPED"}` 会让「关掉开关」与
                    #   「反查过但模型没答」变成同一件事。
                    **({"answer_check": check} if check else {}),
                    # ★★ 配图需求（B5）。**不需要图的题不写这个键** ——
                    #   写成 `{"needed": false}` 会让「按需配图筛题」这个
                    #   查询条件恒成立（每道题都有这个键）。
                    # ★ 落 `source_ref` 而不是新建列：它是「这次生题的元信息」，
                    #   跟着 AI 调用走，不该占题目表一列（详见模块顶部注释）。
                    **({"figure_spec": norm["figure_spec"]}
                       if norm["figure_spec"] else {}),
                    "node_ids": list(node_ids),
                    "confidence": norm["confidence"],
                    # ★★ 四因子分解与模型自报值**落库**（2026-12-06，方案 49 §B5.11
                    #   验收第 9 条「置信度可解释：四因子各自落库」）。
                    #   只回给前端不落库的话，事后问「这道题为什么 0.62」
                    #   就答不上来 —— 而置信度正是优先复核的排序依据。
                    **({"confidence_parts": norm["confidence_parts"]}
                       if norm.get("confidence_parts") else {}),
                    **({"model_confidence": norm["model_confidence"]}
                       if norm.get("model_confidence") is not None else {}),
                    "index": idx,
                },
                created_by_id=operator_id,
                task_id=task_id,
                # ★ 查重开着：AI 极容易重复题库已有的题。
                check_duplicate=True,
            )
            created.append({
                "question_id": q.id,
                "stem": norm["stem_text"][:80],
                "difficulty": norm["difficulty"],
                "confidence": norm["confidence"],
                # ★ 2026-12-06：四因子分解 + 模型自报值一起回给界面，
                #   老师能看到「这次为什么是 0.62」，而不是一个无法解释的数。
                "confidence_parts": norm.get("confidence_parts") or {},
                "model_confidence": norm.get("model_confidence"),
                "has_explanation": bool(norm["explanation"]),
                # ★ 整题的小问数（2026-11-07）。界面据此显示「整题 · 3 问」，
                #   否则一条 3 问的分析题与一条单问主观题在结果列表里长得一样。
                "sub_count": len(norm.get("sub_questions") or []),
                "citation_state": state,
                # ★ 界面上「答案待复核」的那面小旗子就靠这个字段。
                #   没有反查的题不带这个键（不是 SKIPPED）。
                **({"answer_state": check["state"]} if check else {}),
                # ★ P2-C：答案无依据标记 + 复核入口。为 true 时前端应提示
                #   「依据不足，请复核」并给出复核入口（复用 DRAFT 待复核流程）。
                **({"answer_unsupported": True} if answer_unsupported else {}),
                # ★ 需不需要配图（B5）。不需要图的题**不带这个键** ——
                #   写成 `{"kind": ""}` 会让界面给每道题都挂一个空标签。
                **({"figure": figure} if figure else {}),
            })
            if check:
                answer_stats["checked"] += 1
                answer_stats[{
                    ANSWER_CONFIRMED: "confirmed",
                    ANSWER_SUSPECT: "suspect",
                    ANSWER_SKIPPED: "skipped",
                }[check["state"]]] += 1
            # ★ P2-C：无依据题计数（不管有没有反查，引文校验失败就算）。
            if answer_unsupported:
                answer_stats["unsupported"] += 1
            # ★ 统计只在**落库成功**后累加：查重命中的题没有进题库，
            #   算进「引用非空率」会把一次失败的生成算成有效引用。
            #
            # ★ 配图计数同理：一道查重命中的配图题没有进题库，
            #   算进「这批有 3 道要配图」会让老师去题库里找不存在的题。
            if figure:
                if figure["kind"] == FIGURE_KIND_OPTION:
                    figure_stats["option"] += 1
                elif figure["kind"] == FIGURE_KIND_STEM:
                    figure_stats["stem"] += 1
                elif (norm["figure_spec"] or {}).get("source") \
                        == FIGURE_SOURCE_UNDECLARED:
                    figure_stats["undeclared"] += 1
                else:
                    figure_stats["unknown"] += 1
            cite_stats["cited"] += 1
            cite_stats[{
                CITATION_SUPPORTED: "supported",
                CITATION_UNSUPPORTED: "unsupported",
                CITATION_UNVERIFIED: "unverified",
                CITATION_MISSING: "missing",
                CITATION_BLOCK_SUSPECT: "block_suspect",
                CITATION_PARAPHRASE: "paraphrase",
            }[state]] += 1
            # ── 两级计分：只有**落库成功**的题才算「引用过」 ──
            #
            # ★ 不计失败项：查重命中/落库异常的题不存在，给它记引用
            #   等于虚报知识库有用。
            # ★ 计数失败不吞成静默：记日志，但**不能**让老师丢一道好题
            #   （计数器是派生指标，题目才是产物）。
            try:
                KnowledgeEntryService.mark_cited(
                    org_id=org_id, entry_ids=citation["entry_ids"])
            except Exception:  # noqa: BLE001
                logger.exception(
                    "引用计数失败 org=%s question=%s cited=%s",
                    org_id, q.id, citation["entry_ids"])
            # ★ 2026-11-24 条目级引用（决策 D4/D6）：题目锁定生成时的
            #   条目版本快照，条目以后改版不影响这道题的依据。
            # ★ 引用登记失败只记日志、不让老师丢题 —— 与上面的计数同理，
            #   追溯是派生能力，题目才是产物。
            try:
                from apps.knowledge.entry_versions import EntryVersionService
                question_evidence_count = 0
                for entry_id in citation["entry_ids"]:
                    version = EntryVersionService.latest_version_of(int(entry_id))
                    if version is None:
                        # 存量条目若还没回填空版本，跳过而不是报错
                        continue
                    # ★ P1：有出处 span 的卡写 span-only 证据；没有 span 才回退旧块。
                    #   若仍按 block_map 写，校验走 span 的题会出现「SUPPORTED
                    #   却没有任何 span 证据 / 只挂旧块」的分叉。
                    evidences = _citation_evidences_for_entry(
                        int(entry_id), citation["quote"],
                        span_map=span_map, block_map=block_map,
                    )
                    question_evidence_count += len(evidences)
                    EntryVersionService.add_reference(
                        org_id=org_id, question_id=q.id,
                        entry_version_id=version.pk,
                        source="AI",
                        evidences=evidences,
                    )
                # ★ P2 观测：多块引用占比（不作门槛，只记日志）。
                #   真实模型引用率/多块占比是 P2 观测指标（方案第十节前注），
                #   只在此记录，不参与题目成功判定。
                if question_evidence_count > 1:
                    logger.info(
                        "P2 多块引用 org=%s question=%s evidence_count=%s",
                        org_id, q.id, question_evidence_count,
                    )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "条目级引用登记失败 org=%s question=%s cited=%s",
                    org_id, q.id, citation["entry_ids"])
            _bump_many(run_id, ok=1, bad=0)
        except ZfError as exc:
            # ★ 查重命中会走这里（`QUESTION_DUPLICATE`）。带上重复的题目 id，
            #   老师能直接去题库看是不是同一道题。
            detail = getattr(exc, "detail", "") or str(exc)
            dup_id = (getattr(exc, "extra", None) or {}).get("duplicate_id")
            failed.append({
                "index": idx,
                "error": str(detail)[:200],
                **({"duplicate_id": dup_id} if dup_id else {}),
            })
            _bump_many(run_id, ok=0, bad=1)
        except Exception as exc:  # noqa: BLE001
            # ★ 逐题独立：一道题的数据问题不该让另外四道一起丢。
            logger.exception(
                "AI 生题落库失败 org=%s index=%s", org_id, idx)
            failed.append({
                "index": idx,
                "error": f"{type(exc).__name__}: {exc}"[:200],
            })
            _bump_many(run_id, ok=0, bad=1)

    # ★ 模型给的比要求少：差额算失败，且**说清原因**。
    #   不补这一笔，`done/total` 永远到不了 100%，进度条卡在「3/5」。
    short = want - len(raw_items)
    if short > 0:
        for k in range(short):
            failed.append({
                "index": len(raw_items) + k + 1,
                "error": f"模型只返回了 {len(raw_items)} 道，少于要求的 {want} 道",
            })
        _bump_many(run_id, ok=0, bad=short)

    # ── 反哺：把「疑似块错字」落成块标记（方案 49 §B5.7）──
    if quality_flags:
        try:
            _flag_suspect_blocks(org_id, quality_flags, operator_id)
        except Exception:  # noqa: BLE001 - 反哺失败不该让整批生成作废
            logger.exception("块缺陷反哺失败 org=%s count=%s", org_id, len(quality_flags))

    return {
        **base,
        "status": "OK" if created else "FAILED",
        "created": created,
        "created_count": len(created),
        "failed": failed[:50],
        "failed_count": len(failed),
        "requested": want,
        # ★ 引证契约的可读回执：`cited` 是「申报了依据的题数」，
        #   `supported` 是「quote 真的在正文里」的题数。
        #   两者之差就是老师需要优先复核的那批（`UNSUPPORTED` 已降权）。
        "citation": cite_stats,
        # ★ 答案反查回执：`suspect > 0` 时界面必须给出「这批里有答案待复核」，
        #   否则这次反查花了钱却什么都没传到老师眼前。
        "answer_verify": answer_stats,
        # ★ 配图需求回执（B5）：这批里有几道要配图、配的是题干图还是选项图。
        #   `stem + option + undeclared + unknown` 应当等于 `created_count`。
        #   ★ `undeclared > 0` 是要**单独说一句**的：那几道题模型没说清要什么图，
        #     而且它们会被 `usable_for_paper()` 的「提到图但无图」拦住。
        "figure_needed": figure_stats,
        # ★ 2026-12-06（方案 49 §B5.7）：本次被判定「疑似块错字」的块，
        #   已自动记 flag 并推入修订队列。0 表示所有引文都能在干净区间里解释。
        "block_suspects": quality_flags[:50],
        "block_suspect_count": len(quality_flags),
        "exam_learning": exam_learning_summary,
    }


def _validated_task_id(org_id: int, chapter_id: int | None) -> int | None:
    """`chapter_id` → `question.task_id`。

    ★ 为什么先校验：`task_id` 是外键，传一个别的机构的章节 id 会抛
      `IntegrityError`（500），而正确行为是**忽略这个参数**并记日志 ——
      章节归属只影响组卷筛选，不该让整次生成失败。
    """
    if not chapter_id:
        return None
    from apps.knowledge.models import Task

    exists = Task.objects.for_org(org_id).filter(pk=chapter_id).exists()
    if not exists:
        logger.info("生题收到不属于本机构的章节 chapter_id=%s org=%s",
                    chapter_id, org_id)
        return None
    return int(chapter_id)


def _bump_many(run_id: int | None, *, ok: int, bad: int) -> None:
    """推进进度：`ok` 记成功、`bad` 记失败。

    ★ 用 `bump(n=...)` 批量推，不循环。两者语义一致（都是 `F()` 原子自增），
      但循环 10 次就是 10 条 UPDATE —— 而 AI 是**一次调用给出 N 道**，
      本来就没有「逐条产生」的过程，没必要模拟它。
    """
    if run_id is None:
        return
    if ok > 0:
        task_runs.bump(run_id, ok=True, n=int(ok))
    if bad > 0:
        task_runs.bump(run_id, ok=False, n=int(bad))


def summarize_status(summary: dict[str, Any]) -> str:
    """由汇总判终态（与 `grading.tasks._status_of` 同一判据）。

    ★★ 三段判据，**不能只用 `failed_count > 0`**：
      · 一道都没成（模型不可用、全部查重命中）→ `FAILED`；
      · 部分成功 → `PARTIAL`；
      · 全部成功且数量够 → `SUCCESS`。

      「一道没成」报 `PARTIAL` 会让界面显示「部分成功」，
      老师去题库找那几道成功的 —— 一道都没有。
    """
    from apps.common.models import TaskRunStatus

    created = int(summary.get("created_count") or 0)
    failed = int(summary.get("failed_count") or 0)
    if created == 0:
        return TaskRunStatus.FAILED
    if failed > 0:
        return TaskRunStatus.PARTIAL
    return TaskRunStatus.SUCCESS
