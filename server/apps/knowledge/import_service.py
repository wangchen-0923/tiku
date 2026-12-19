"""知识库文档导入 · AI 拆条归类（需求 3 / `P1-18c`）。

★★ 本模块是 `P1-18b`（`extract.py`：字节 → 文本 + 标题层级）与
   `P1-16b`（`services.create_entry`：条目入库）之间的**流水线**：

       POST /knowledge/import/extract/   文档 → 文本     免费、不落库
       POST /knowledge/import/parse/     文本 → 候选条目 ★ 花钱、**不落库**
       POST /knowledge/import/commit/    候选条目 → 入库  ★ 老师确认之后

★★ 两根不可绕过的柱子（本模块存在的理由）：

  1. **`parse_document` 绝不写 `KnowledgeEntry`。**
     AI 拆条是**预览**：老师先看候选，改（删/合并/改挂知识点）之后再确认。
     若预览阶段就落库，一次误点会往知识库里灌几十条无主条目——
     而知识库是 AI 生题的**依据来源**（L1 闸门按 ACTIVE 条目数判），
     脏数据会直接把后续生题质量带偏，且清理成本极高。
     所以「零副作用」不是优化，是**契约**（与项目里 `dry_run 必须零副作用`
     同一口径）。本模块用**只读** ORM（`for_org()` 查知识点）实现它。

  2. **`commit_candidates` 逐条独立**（照
     `QuestionEditService.set_primary_knowledge_batch` 的既有形态）：
     一条候选非法/被 Q7 闸门拦住，**不影响其余条**。
     整批一个事务会让老师「不知道哪几条没成」，只能整批重来。

★★ 为什么 `parse` 收 `text` 而不是 `file`（**成本口径**，见 S-6）：

  「不能把整份文档的 AI 费用花在老师没看过文本之前」。
  收 `file` 的话，一次误上传（选错文件、扫描件 PDF、20MB 的旧教材）
  就会立刻触发几十次模型调用；而收 `text` 时，老师必须先调
  `/import/extract/`（**免费、不调 AI**）拿到文本、看过之后再决定要不要解析。
  ★ 附带好处：parse 变成输入的**纯函数**（同一段文本 → 同一批候选），
  这也让「parse 前后行数不变」这条断言可以被离线、确定性地验证。

★ 与 06 文档的一处**口径差异**（需要回写文档的地方，逐条记在这里）：

  · 06 文档没有 `parse_kb_document` 这个任务；它的 key 命名沿用既有机制
    （`matcher_key(subject, band, task)` → `{subject}.{band}.parse_kb_document`），
    模板从 `ai_prompt_template` 按 `PromptTemplateSelector.get_active` 取
    （机构覆盖平台、学段覆盖通用，与其它任务同一套优先级）。
    ★ 本项目的模板表是**运行期**由 `POST /api/v1/ai/prompt-templates/`
    写入的（全项目**没有**任何模板种子迁移，实测 `ai_prompt_template` 0 行），
    所以本模块在查不到模板行时回落**内置提示词**（`DEFAULT_SYSTEM_PROMPT`），
    并把 `<prompt_template_key>` 照常记进 `ai_call_log`——
    这样「这次调用用的是哪版提示词」始终可复现，而不是留空。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import AIOrchestrator, CallContext
from apps.ai.prompt_baseline import PARSE_KB_DOCUMENT
from apps.ai.selectors import PromptTemplateSelector
from apps.audit.models import AuditAction
from apps.audit.services import audit_log
from apps.common.constants import GradeBand, KnowledgeEntryType, KnowledgeSourceType
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.knowledge.models import (
    KnowledgeDocument,
    KnowledgeDocumentSegment,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeEntrySourceSpan,
    KnowledgeNode,
    KnowledgeSpanVerifyState,
)
from apps.knowledge.node_match import auto_fill_nodes, match_block_nodes
from apps.knowledge.services import (
    QUOTE_FOUND,
    KnowledgeEntryService,
    recompute_entry_visibility,
    verify_quote,
)

logger = logging.getLogger(__name__)

#: AI 任务名。★ 取值来自 `AITask`（与 `routing.ALL_TASKS` 同一处定义），
#:   不手写字符串——两套名字分叉过一次（见 `ai/models.py` 的类 docstring）。
TASK: str = AITask.PARSE_KB_DOCUMENT.value

#: 合法条目类型（8 种）。★ 真源是 `KnowledgeEntryType`，
#:   但**必须是 list**：它要进 `output_schema` 的 `enum`（JSON）。
VALID_ENTRY_TYPES: tuple[str, ...] = tuple(t.value for t in KnowledgeEntryType)

# ══════════════════════════════════════════════════════════════
#  切块参数（★ 每个都写清取值理由——它们是**成本开关**）
# ══════════════════════════════════════════════════════════════

#: 单块最大字符数。超出的块按段落继续切。
#:
#: ★ 取值理由：中文 1 字 ≈ 1 token 量级。4000 字符 ≈ 4k 输入 token，
#:   出一批候选 ≈ 1k 输出 token。按平台默认路由（text-strong，
#:   2 元/M 输入 + 6 元/M 输出）单块约 `4000/1e6*2 + 1000/1e6*6 ≈ 0.014 元`。
#:   切得再大，模型对「一条只讲一件事」的遵守度会下降（长上下文里
#:   它倾向输出一坨摘要），而拆条质量正是这个功能的全部价值。
#: 单块硬上限。★ 2026-12-05 从 4000 降到 1800：原文块首先是**引文单位**，
#: 4000 字的块会让「这句话出自哪一块」失去定位精度，也超出一次生题注入预算。
MAX_SECTION_CHARS = 1800

#: 合并小块的目标上限（字符）。★ 不是硬上限，是「同一父级下的小节尽量并成一块」。
#: 44 块 / 4271 字的资料实测：不合并平均 97 字/块，AI 每块都要单独调用一次；
#: 合并到约 1200 字/块后降到 13 块，调用次数与等待时间约降 70%，且一块仍是
#: 一个完整小节（不是跨任务硬拼）。
BLOCK_TARGET_CHARS = 1200

#: 「纯标题块」判定：正文去掉空白后就是标题本身，且长度不超过这个值。
#: 这类块没有任何可拆的知识内容，进 AI 只会得到「无可用信息」。
HEADING_ONLY_MAX_CHARS = 30

#: 「标题栈」判定：去掉首行标题后，剩余每行都短于这个值且全篇无句读，
#: 视为只有标题层（如「任务二 …材料 / 非合金钢」）。
#: ★ 真库实测：允许到 16 字才能覆盖「**铸铁**」「非合金钢」这类副标题，
#:   同时不会误伤「靠轮齿啮合传递运动和动力」这类 18 字短定义句。
HEADING_STACK_MAX_LINE = 16

#: 一次 parse 最多切出多少块（= 最多多少次 AI 调用）。
#:
#: ★★ 为什么是 40 而不是「不限」：
#:
#:   ① **限流**：用户级令牌桶是 `60 次/60 秒`（`limits.TOKEN_BUCKETS`）。
#:      同一个老师点一次「AI 解析」，若切出 80 块，后面的块会撞上
#:      他自己的限流桶 → 拿回一堆 `RATE_LIMITED`。40 < 60，留出余量。
#:   ② **成本**：40 × 0.014 元 ≈ 0.56 元/文档。超过它就该走「老师先拆文档」
#:      这条路，而不是让一次点击悄悄花掉几块钱。
#:
#: ★ 超出时**拒绝**（400 + 可照做的文案），不静默截断：
#:   静默截断会让老师以为「整份都解析了」，而实际后半份根本没进模型——
#:   这正是「有内容说成没内容」那一类错误。
#: ★ 资料域（`library_service.parse_document_candidates`）会自动按本上限
#:   分批（最多 5 批）后再逐批调用本函数；直接调 `/import/parse/` 的调用方
#:   仍需自己拆到 40 块以内。
MAX_BLOCKS = 40

#: 单个块最多接受多少条候选（模型有时把一整个表格铺成几十条）。
MAX_CANDIDATES_PER_BLOCK = 20

#: `node_hints` 最多多少个知识点（提示词长度与成本的护栏）。
MAX_NODE_HINTS = 50

#: 课程树最多展开多少个节点参与标题匹配。
#: ★ 打分成对比较（块数 × 节点数），整门课 200+ 点时单份资料也只是几万次
#:   字符串比较；封顶 600 是防「一本书挂了一门超大课程」把一次解析拖成分钟级。
MAX_NODE_POOL = 600

#: 一次 commit 最多多少条候选。★ 上限的意义与 `MAX_BLOCKS` 相同：
#:   超出说明调用方在拿这个端点当批量导入工具用，而它是「老师确认后的
#:   一次点击」——上限之外应当走导入向导分批。
MAX_COMMIT_CANDIDATES = 200

#: 标题行正则。`#` 到 `######` + 空格 + 非空文本。
#:
#: ★★ 它认的就是 `extract.py` 写进 `text` 的那套前缀
#:   （`_heading_prefix()`：`level` 1..6 → `"#" * min(level, 6) + " "`）。
#:   所以「按标题层级切条」这条需求**不需要**再传 `blocks`：
#:   `ExtractedDoc.text` 里已经带着层级，`blocks[].level` 是它的结构版。
#:
#: ★ 已知边界：正文里出现「行首 `# `」（如 Markdown 笔记里的一句
#:   `# 1 号钢`）会被当成标题。这是**刻意接受**的代价——`extract.py`
#:   只给 `.docx` 的真标题加前缀，而 `.txt` 原样保留内容；
#:   误判的后果只是「多切了一块」，不会丢内容。
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(\S.*)$")

#: 内置提示词（查不到 `ai_prompt_template` 行时使用）。
#:
#: ★ 与编排器的 `_default_system_prompt` 不同：那一句是「任何任务都能用」
#:   的最小值（只保证不空），本句是**这个任务**的业务口径。
#:   若没有它，模型会自由发挥，拆条质量与「8 种类型 + 只建议给定知识点」
#:   这两条硬要求都无从落地。
#: ★ 2026-12-04：不再自写一份口径。查库失败时的 fallback 与 baseline /
#:   DB 生效模板共用同一段文本，避免「DB 改了、兜底没改」再次分叉。
DEFAULT_SYSTEM_PROMPT = PARSE_KB_DOCUMENT["system_prompt"].strip()

#: 输出 Schema。
#:
#: ★ 只声明**顶层必需键** `entries`：编排层按 `required` 校验
#:   （`orchestrator._invoke_once` 第 ④ 步），它不递归。
#:   条目内部字段由本模块自己的 `_normalize_candidate()` 逐条兜底——
#:   两者分工不同：Schema 拦「整体没答对」，normalize 拦「某一条字段脏」。
#:   ★ 反例：把所有字段都写进 `required` 会让一条候选少个 `title`
#:   就把**整次调用**判成 `SCHEMA_INVALID`，白白丢掉其余 9 条。
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["entries"],
    "properties": {
        # ★ 2026-12-06（方案 51 §五 第③环）：**段级**卡动作。
        #   放在 entries 同级而不是每条候选里：一段的处置是一个决定，
        #   不是每条候选各有一个。缺这个键时服务端按「有候选=NEW」降级并留痕。
        "section_action": {
            "type": "string",
            "enum": ["NEW", "UPDATE", "SKIP"],
            "description": "这一段该怎么处置：新建卡 / 更新已有卡 / 跳过不建",
        },
        "matched_entry_id": {
            "type": ["integer", "string"],
            "description": (
                "section_action=UPDATE 时必填：从 existing_entries 里选出的卡 id"
                "（`[E123]` 的 123），只能填清单里出现过的 id"
            ),
        },
        "section_confidence": {
            "type": "number",
            "description": "对 section_action 的把握，0~1",
        },
        "section_reason": {
            "type": "string",
            "description": "为什么这么判，一句话（跳过必须说明是什么内容）",
        },
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["title", "content", "entry_type"],
                "properties": {
                    # ★ 优化场景用它回填定位；parse 场景 `_normalize_candidate`
                    #   不消费这个键（静默忽略是既有约定，见文档 43 第五节）。
                    "source_id": {"type": ["integer", "string"]},
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                    "entry_type": {
                        "type": "string",
                        "enum": list(VALID_ENTRY_TYPES),
                    },
                    "source_ref": {"type": "string"},
                    "suggested_node_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                    },
                    "confidence": {"type": "number"},
                    "warnings": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    # ★ 2026-12-01 校准：对原文的补全/改正，逐条说明依据。
                    "calibration_notes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "对原文做的补全/改正，逐条说明依据；没改就是空数组",
                    },
                },
            },
        },
        # ★ 2026-12-01 资料体检：原文的错误/缺失/矛盾（与 entries 同级）。
        #   ★ 别写进 entries.items：模型会把 audit 塞进每条候选里，
        #     而服务端在块级别读 restored["audit"]，必然读不到（静默空）。
        "audit": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["kind", "severity", "issue"],
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["ERROR", "MISSING", "INCONSISTENT", "OUTDATED"],
                    },
                    "severity": {
                        "type": "string",
                        "enum": ["HIGH", "MEDIUM", "LOW"],
                    },
                    "quote": {"type": "string"},
                    "issue": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
            },
            "description": "资料体检：原文的错误、缺失与前后矛盾",
        },
        # ★ 与 baseline 同一形态；服务端不消费 skipped，但允许模型
        #   说明「哪些段落被跳过」，避免它把说明硬塞进 audit。
        "skipped": {
            "type": "array",
            "items": {"type": "string"},
            "description": "被跳过的段落及原因（目录/版权/无关内容）",
        },
    },
}


#: 体检结论的严重度排序（前端按这个顺序展示，HIGH 先看）。
_AUDIT_SEVERITY_ORDER = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}


def normalize_content_for_dedupe(text: str) -> str:
    """正文归一化 —— 判「同知识点下是否已有同一张卡」的唯一口径。

    ★ 口径写死（方案 49 §B6.4）：NFKC（全半角统一）→ 去全部空白 → 去末尾标点。
    ★ **只做这一层，不做相似度**：相似但不同的卡片（「强度的定义」vs「强度指标」）
      一律视为不同卡，交给人工/AI 判断。调低阈值会误杀正常多卡。
    """
    import unicodedata

    s = unicodedata.normalize("NFKC", text or "")
    s = "".join(ch for ch in s if not ch.isspace())
    return s.rstrip("。．.；;，,、")


def _dedupe_audit(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """跨块去重 + 按严重度排序。

    ★ 同一段正文被相邻块重复切到时，模型会给出同一条问题；
      不去重会让老师看到「同一个错报了两遍」，很快就不看了。
    """
    seen: set[tuple[int, str, str]] = set()
    out: list[dict[str, Any]] = []
    for it in items:
        key = (it["section_no"], it["quote"], it["issue"])
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    out.sort(key=lambda x: (
        _AUDIT_SEVERITY_ORDER.get(x["severity"], 1), x["section_no"],
    ))
    return out[:50]


def _audit_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"HIGH": 0, "MEDIUM": 0, "LOW": 0}
    for it in items:
        sev = it.get("severity") or "MEDIUM"
        counts[sev] = counts.get(sev, 0) + 1
    return counts


# ══════════════════════════════════════════════════════════════
#  切块（★ 纯函数：不碰 ORM、不碰 request）
# ══════════════════════════════════════════════════════════════


@dataclass
class Section:
    """一个待解析的块。"""

    #: 1 基序号（进提示词，便于模型与我们双向定位）
    index: int
    #: 标题路径，如「第一章 机械基础 / 1.1 齿轮传动」；无标题时为空串
    heading_path: str
    #: 块正文（含标题行本身，去掉 `#` 前缀）
    text: str
    #: 字符数
    chars: int
    #: 页码（可选）。★ 2026-12-06：外部切块（阶段一重建）能给出**权威页码**，
    #:   比按 `page_char_counts` 累计反推准；为 None 时行为与旧版一致（反推）。
    page_no: int | None = None
    #: 在**归一化全文**中的字符区间（左闭右开）。★ 2026-12-06（方案 51 §S4）：
    #:   段落要能直接落成 `KnowledgeDocumentSegment` 与卡出处区间，
    #:   不能再靠 `text.find()` 二次定位（合并/前插后必然错位）。
    #:   0 表示未计算（外部传入 `Section` 的旧路径），此时由服务层回填。
    char_start: int = 0
    char_end: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "section_no": self.index,
            "heading_path": self.heading_path,
            "chars": self.chars,
            "page_no": self.page_no,
            "char_start": self.char_start,
            "char_end": self.char_end,
        }


def _leaf_title(heading_path: str) -> str:
    return (heading_path or "").split(" / ")[-1].strip()


#: 判「有没有正文句子」的标点：出现任一个就不算纯标题块。
_BODY_PUNCT = "。！？；，、："


def _is_heading_only(section: Section) -> bool:
    """只有标题、没有正文的块（如「任务一　认识互换性」5–18 字）。

    ★ 只认**正文恰好等于末级标题**这一种。更宽的「标题栈」（标题 + 紧跟的
      中文副标题，如「任务二 …材料 / 非合金钢」）用 `_is_heading_stack` 判，
      两者处置不同：本函数判出的直接丢（标题已在下一块 heading_path 里），
      标题栈要**前插**进下一块（副标题是原文信息，丢了就找不回）。
    """
    leaf = _leaf_title(section.heading_path)
    return (
        bool(leaf)
        and section.text.strip() == leaf
        and section.chars <= max(HEADING_ONLY_MAX_CHARS, len(leaf) + 4)
    )


def _is_heading_stack(section: Section) -> bool:
    """「标题 + 中文副标题栈」且通篇没有正文句子。

    判据四条同时成立（缺一不可，宁可漏判也不误伤正文）：
    1. 正文以末级标题开头；
    2. 去掉该标题后剩下的每行都 ≤ `HEADING_STACK_MAX_LINE` 字；
    3. 全篇没有任何句读标点（`_BODY_PUNCT`）——有标点就是句子；
    4. 剩余行含中文——纯拉丁/数字短串（如测试里的 `aaaa1`）不当标题。

    ★ 反例（必须判 False）：`1．尺寸偏差\\n某一尺寸减去…称为尺寸偏差。`
      有句号；`任务小结\\n通过本任务的学习，你学会了…` 有问号。
    """
    leaf = _leaf_title(section.heading_path)
    body = section.text.strip()
    if not leaf or not body.startswith(leaf):
        return False
    rest = body[len(leaf):].strip()
    lines = [ln.strip() for ln in rest.splitlines() if ln.strip()]
    if not lines:
        return True
    if any(ch in rest for ch in _BODY_PUNCT):
        return False
    longest = max(len(ln.strip("*_`# ")) for ln in lines)
    if longest > HEADING_STACK_MAX_LINE:
        return False
    return any("\u4e00" <= ch <= "\u9fff" for ch in rest)


def _parent_path(heading_path: str) -> str:
    return heading_path.rsplit(" / ", 1)[0] if " / " in heading_path else ""


def _combine_sections(a: Section, b: Section, path: str) -> Section:
    text = (a.text.rstrip() + "\n\n" + b.text.lstrip()).strip()
    # ★ 区间取并集：拼起来的正文在原文里是连续的一段（同父级相邻块），
    #   min/max 会连标题行一起框进去，但那仍是原文的真实区间，可定位。
    start = min(a.char_start, b.char_start) if a.char_start and b.char_start else (
        a.char_start or b.char_start
    )
    end = max(a.char_end, b.char_end)
    return Section(
        index=0, heading_path=path, text=text, chars=len(text),
        char_start=start, char_end=end,
    )


def _merge_sections(
    sections: list[Section], *, target_chars: int = BLOCK_TARGET_CHARS,
) -> list[Section]:
    """把「纯标题块」与「同一父级下的小节」合并，减少低信息块。

    三步，顺序固定：
    ① 丢掉纯标题块——它的标题已经在下一块的 `heading_path` 里，正文为空；
    ② 短父块吸收紧跟的子块（如「〇、总览」+「符号速查表」）；
    ③ 连续同父级的小节合并到 `target_chars` 以内；跨父级不合并，
       避免把「任务一」和「任务二」硬拼成一块。

    ★ 不跨父级合并是刻意约束：块的 `heading_path` 是引文定位的一部分，
      跨任务拼块会让「这句话出自哪一节」变得不可回答。
    """
    if not sections:
        return []

    kept = [s for s in sections if not _is_heading_only(s)]
    if not kept:
        return []

    # ★★ 标题栈前插（2026-12-05）：`标题 + 中文副标题` 的块既没有可引用正文，
    #   又不能丢（副标题是原文信息）。处置是把它**前插**到下一块开头——
    #   空壳块消失，文字一个不少。文档末尾的孤立标题栈追加到上一块末尾。
    absorbed: list[Section] = []
    carry: list[Section] = []
    for s in kept:
        if _is_heading_stack(s):
            carry.append(s)
            continue
        if carry:
            pre = "\n".join(x.text.strip() for x in carry if x.text.strip())
            text = f"{pre}\n{s.text}".strip() if pre else s.text
            starts = [x.char_start for x in carry if x.char_start]
            start = min(starts + [s.char_start]) if (starts or s.char_start) else 0
            s = Section(
                index=0, heading_path=s.heading_path,
                text=text, chars=len(text),
                char_start=start, char_end=max(s.char_end, *(x.char_end for x in carry)),
            )
            carry = []
        absorbed.append(s)
    if carry and absorbed:
        tail = "\n".join(x.text.strip() for x in carry if x.text.strip())
        last = absorbed[-1]
        text = f"{last.text.rstrip()}\n{tail}".strip()
        absorbed[-1] = Section(
            index=0, heading_path=last.heading_path,
            text=text, chars=len(text),
            char_start=last.char_start,
            char_end=max([last.char_end] + [x.char_end for x in carry]),
        )
    kept = absorbed if absorbed else kept

    # ★ 不做「父块吸收子块」：父块自己有正文时（如「第一章」下只有「1.1」），
    #   并成一块会丢掉「1.1」这个可引用的定位；只合并**同父级的兄弟小节**，
    #   heading_path 仍然指向它们的共同父级。
    merged: list[Section] = []
    i = 0
    while i < len(kept):
        parent = _parent_path(kept[i].heading_path)
        j = i + 1
        while j < len(kept) and _parent_path(kept[j].heading_path) == parent:
            j += 1
        group = kept[i:j]
        if (
            parent
            and len(group) > 1
            and sum(s.chars for s in group) <= target_chars
        ):
            cur = group[0]
            for nxt in group[1:]:
                cur = _combine_sections(cur, nxt, parent)
            merged.append(cur)
        else:
            merged.extend(group)
        i = j

    for idx, section in enumerate(merged, 1):
        section.index = idx
    return merged


#: ── 语义边界标记（方案 49 §B4 / 阶段一同一判据）──
#: ★ 编号必须**后接汉字**才算标记：`2.11%以下` 这类被 OCR 切断的数字尾巴
#:   不是编号，否则残片会被误判成新单元、再也回不到上一块（实测坑）。
_MARK_PATTERNS: list[tuple[str, "re.Pattern[str]"]] = [
    ("L1", re.compile(r"^\d+[.．、]\s*\S")),
    ("L2", re.compile(r"^[（(]\d+[）)]\s*\S")),
    ("L3", re.compile(r"^\d+[）)]\s*\S")),
    ("L4", re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩⑪⑫]")),
]
_MARK_NEEDS_CN = re.compile(r"^(?:\d+[.．、]|[（(]\d+[）)]|\d+[）)])[ \t]*[\u4e00-\u9fff]")
_TABLE_TITLE = re.compile(r"^(?:附?表\s*\d+(?:\s*[-—.．]\s*\d+)?)")
_CONT_TABLE = re.compile(r"^续表")
_FIG_TITLE = re.compile(r"^(?:附?图\s*\d+(?:\s*[-—.．]\s*\d+)?)")
#: 纲领类小节：正文是项目/任务级介绍，整节一块（切开只产生无引用价值的碎片）
_OUTLINE_SECTIONS = frozenset({"项目描述", "项目目标", "任务描述", "任务目标", "任务小结"})
_INLINE_SECTION = re.compile(r"^(?P<sec>项目描述|项目目标|任务描述|任务目标|任务小结)(?=[^\s])")
#: 流程小节：中文序号 + 流程动词 → 整节一块（"怎么做"不是知识点）
_FLOW_SECTION = re.compile(r"^[一二三四五六七八九十]+、")
_FLOW_VERB = re.compile(r"(?:测量|检测|步骤|准备|处理|报告|方案|器具|工具|安全|操作|实施|记录)")
_PUNCT_END = re.compile(r"[。！？；：）”\"】]$")
MIN_SECTION_CHARS = 70
#: 软上限：超过就在**下一个语义边界**再切，绝不按字数硬劈句子
MAX_SOFT_CHARS = 1400


def _mark_of(text: str) -> str | None:
    t = text.strip()
    for name, pat in _MARK_PATTERNS:
        if pat.match(t):
            if name != "L4" and not _MARK_NEEDS_CN.match(t):
                continue
            return name
    return None


def _looks_like_title(text: str) -> bool:
    t = (text or "").strip()
    return (bool(t) and len(t) <= 24 and not _PUNCT_END.search(t)
            and bool(re.search(r"[\u4e00-\u9fff]", t)))


def _chunk_text(body: str, max_chars: int) -> list[str]:
    """把一个标题组内的正文按**语义边界**切块（方案 49 §B4）。

    ★★ 与旧实现的根本差别：旧版是「段落拼到 max_chars 就 flush、超长段落
      `para[i:i+max_chars]` 硬劈」——34 个块撞 1800 上限，表格被劈成
      `表5-11外循` + `环方式 | 定义`，一句话被切成两半。
      新版只在**编号标记 / 表格标题 / 行首小节名**处切；任何情况下不劈句子。

    判据（与阶段一 `kb_rebuild_phase1.py` 同一套，验收要求逐块一致）：
      1. `1.` / `（1）` / `1）` / `①` 开启新单元，编号必须后接汉字；
      2. 表格整体不劈（表标题 + 表体 + 续表 + 紧邻图注同块）；
      3. 行首小节名（`项目描述` 这类与正文粘在一行的）开启**纲领单元**，
         其后的编号行不再切分（项目目标/任务目标是清单，切开只是碎片）；
      4. < MIN_SECTION_CHARS 的碎片并入上一块，但**带编号的永不合并**；
      5. 超过 MAX_SOFT_CHARS 只在下一个语义边界再切。
    """
    body = body.strip("\n")
    if not body.strip():
        return []

    lines = body.split("\n")
    units: list[list[str]] = []
    cur: list[str] = []
    in_table = False
    in_outline = False

    def close() -> None:
        nonlocal cur, in_outline
        if cur:
            units.append(cur)
        cur = []
        in_outline = False

    for raw in lines:
        line = raw.rstrip()
        t = line.strip()
        if not t:
            continue
        if _TABLE_TITLE.match(t):
            close()
            in_table = True
            cur = [line]
            continue
        if in_table:
            if _CONT_TABLE.match(t) or _FIG_TITLE.match(t) or "|" in t:
                cur.append(line)
                continue
            # ★ 表格里的单元格可能没写 `|`（一行一个格），也可能是被 OCR 拉平的
            #   短行。判据：短、无句末标点、不是新表标题、不是编号项 →
            #   仍视为表格内容。长句（>60 且带句末标点）才判表格结束。
            is_cell = (len(t) <= 30 and not _PUNCT_END.search(t)
                       and not _TABLE_TITLE.match(t) and _mark_of(t) is None)
            if is_cell:
                cur.append(line)
                continue
            in_table = False
            close()
        # 行首小节名：开启纲领单元（其后的编号行不再切）
        if _INLINE_SECTION.match(t):
            close()
            in_outline = True
            cur = [line]
            continue
        if in_outline:
            cur.append(line)
            continue
        if _mark_of(t):
            close()
            cur = [line]
            continue
        if not cur:
            cur = [line]
        else:
            cur.append(line)
    close()

    # 前向合并：纯标题壳（`2.轴承的结构` 只有一行、无句末标点）
    #   ★ 必须并入**下一块**：留着它就是一个"引用了空壳"的块
    #   （实测：旧库 5 个标题栈块被引用，界面显示"已溯源"但引的是标题）。
    fwd: list[list[str]] = []
    carry: list[str] | None = None
    for u in units:
        if carry is not None:
            u = carry + u
            carry = None
        if (len(u) == 1 and _looks_like_title(u[0].strip())
                and not _TABLE_TITLE.match(u[0].strip())):
            carry = u
            continue
        fwd.append(u)
    if carry:
        # ★ 组内只有一行短正文时，`carry` 前面没有可并的块 —— 必须**保留**，
        #   否则整块被丢弃（实测：`# 第 1 节\n内容 1` 这种短节会全部消失，
        #   接口说"没有可解析的内容"，而输入明明有字）。
        if fwd:
            fwd[-1].extend(carry)
        else:
            fwd.append(carry)
    units = fwd

    # 碎片合并：带编号的永不合并（否则多个知识点挤成一块）
    merged: list[list[str]] = []
    for u in units:
        n = len("\n".join(u))
        if merged and n < MIN_SECTION_CHARS:
            first = u[0].strip()
            is_fragment = (_mark_of(first) is None
                           and not _looks_like_title(first)
                           and not first.endswith(("。", "；", "！", "？", "：")))
            if is_fragment and len("\n".join(merged[-1])) + n <= MAX_SOFT_CHARS:
                merged[-1].extend(u)
                continue
        merged.append(u)

    # 单行超长（OCR 把整段拉平、没有换行）：在「句末 + 编号」处切。
    #   ★ 这是唯一允许"在一行内部切"的情形，切点仍要求是语义边界
    #     （前面是句末标点、后面是编号），不是按字数硬劈。
    #   实测：`图5-2-4…\n1.显微镜立柱倾斜…` 被拉平成 1838 字单行。
    def _split_flat_line(one: str) -> list[str]:
        if len(one) <= MAX_SOFT_CHARS:
            return [one]
        parts = re.split(
            r"(?<=[。；！？])(?=(?:\d+[.．、]|[（(]\d+[）)]|\d+[）)]|[①②③④⑤⑥⑦⑧⑨⑩⑪⑫]))",
            one,
        )
        if len(parts) <= 1:
            return [one]
        chunks, buf = [], ""
        for p_ in parts:
            if buf and len(buf) + len(p_) > MAX_SOFT_CHARS:
                chunks.append(buf)
                buf = p_
            else:
                buf = buf + p_ if buf else p_
        if buf:
            chunks.append(buf)
        return chunks

    out: list[str] = []
    for u in merged:
        if len("\n".join(u)) <= MAX_SOFT_CHARS:
            out.append("\n".join(u))
            continue
        if len(u) == 1:
            parts = _split_flat_line(u[0])
            # ★ 最后手段：整段没有任何语义边界（如一长串同字、被 OCR 拉平的
            #   无标点串）时，只能按字符硬切。这不是"偷懒"：
            #   此时不存在"被劈开的句子"，不存在比硬切更好的选择；
            #   若不切，这个块会超出单块上限，进不了提示词预算。
            fixed = []
            for p_ in parts:
                if len(p_) <= max_chars:
                    fixed.append(p_)
                else:
                    fixed.extend(p_[i:i + max_chars]
                                 for i in range(0, len(p_), max_chars))
            out.extend(fixed)
            continue
        buf: list[str] = []
        acc = 0
        for line in u:
            buf.append(line)
            acc += len(line)
            if (acc >= MAX_SOFT_CHARS
                    and (_mark_of(line) or _TABLE_TITLE.match(line.strip()))
                    and len(buf) > 1):
                out.append("\n".join(buf))
                buf, acc = [], 0
        if buf:
            out.append("\n".join(buf))
    return out


def split_document(
    text: str, *, max_section_chars: int = MAX_SECTION_CHARS
) -> list[Section]:
    """按**标题层级**把文本切成块；没有层级就按段落/长度切。

    ★ 输入是 `ExtractedDoc.text`（`.docx` 的标题行带 `#` 前缀，
      见 `extract._heading_prefix`），所以层级信息没有在这一步丢失。
    """
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # ★ 2026-12-06（方案 51 §S4）：每行的绝对偏移。段的 `char_start/char_end`
    #   必须落在**归一化全文**上，否则落库后无法与原文对齐（`text.find()`
    #   在合并/前插之后必然错位，且错位不报错）。
    line_offsets: list[int] = []
    _pos = 0
    for raw in lines:
        line_offsets.append(_pos)
        _pos += len(raw) + 1
    # ★★ 定位必须在「与 `_chunk_text` 同口径的坐标系」里做。
    #    `_chunk_text` 有两条改写与本函数不同：
    #      ① 逐行 `rstrip()`（Markdown 用行尾两个空格表示硬换行）；
    #      ② **丢弃空行**（`if not t: continue`）。
    #    所以 `chunk` 不是原串的子串，也不是「去行尾空格后的原串」的子串
    #    ——直接 `find` 必然 -1，而 -1 又会被兜底成「组起点」。
    #    实测后果：doc153 段 11~13 的区间全部指向前一段开头
    #    （`1.设计方面` 指向 `互换性给产品的设计…`），摘录校验只说「找不到」。
    #    这里建 `compact_text`（逐行 rstrip + 丢空行）与 `pos_map`
    #    （每个下标 → 原串下标），定位在 compact 上做，再映射回原文。
    compact_parts: list[str] = []
    pos_map: list[int] = []
    for i, raw in enumerate(lines):
        st = raw.rstrip()
        if not st.strip():
            continue
        base = line_offsets[i]
        compact_parts.append(st)
        pos_map.extend(range(base, base + len(st)))
        # 换行在 compact_text 里占一格，映射到本行末尾（`end` 用它 +1 收口）
        pos_map.append(base + len(st))
    compact_text = "\n".join(compact_parts)
    pos_map = pos_map[:len(compact_text)]

    groups: list[tuple[str, str, int, int]] = []
    stack: list[tuple[int, str]] = []
    cur_path = ""
    cur_lines: list[str] = []
    cur_start = -1
    cur_end = 0

    def flush() -> None:
        nonlocal cur_lines, cur_start, cur_end
        body = "\n".join(cur_lines).strip("\n")
        if body.strip():
            groups.append((cur_path, body, max(cur_start, 0), cur_end))
        cur_lines = []
        cur_start = -1
        cur_end = 0

    for i, raw in enumerate(lines):
        line = raw.rstrip()
        m = _HEADING_RE.match(line.strip())
        if m is None:
            if line.strip():
                if cur_start < 0:
                    cur_start = line_offsets[i]
                cur_end = line_offsets[i] + len(raw)
            cur_lines.append(line)
            continue
        # ── 标题行：先冲掉上一组，再按层级重算路径 ──
        flush()
        level = len(m.group(1))
        title = m.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        cur_path = " / ".join(t for _, t in stack)
        # ★ 2026-12-06：标题行**不进块正文**（只在 `heading_path` 里）。
        #   理由：块必须是正文的**精确切片**，否则 `start_offset/end_offset`
        #   无法用 `find()` 定位，阶段一的「结构守恒」断言也就无从验证。
        #   模型仍能看到层级 —— `heading_path` 作为独立字段进 payload。
        cur_lines = []
    flush()

    sections: list[Section] = []
    #: 全文查找游标：每命中一段就推进到段尾，避免同一段文案第二次出现时
    #: `find` 又回到前面（正文里重复的短语很多，比如每节都以「如图所示」开头）。
    compact_cursor = 0
    for path, body, gstart, gend in groups:
        leaf = _leaf_title(path)
        # ★ 纲领类 / 流程类小节：整节一块，不按编号切（方案 49 §B4）。
        #   判据「中文序号 + 流程动词」：`二、测量步骤` 整块；
        #   而 `活动二认识偏差、公差相关术语` 是**知识单元组**，照常按编号切
        #   （否则 6 个知识点共引一块，与 seq4 病根同型）。
        is_flow = bool(_FLOW_SECTION.match(leaf)) and bool(_FLOW_VERB.search(leaf))
        if leaf in _OUTLINE_SECTIONS or is_flow or bool(_INLINE_SECTION.match(leaf)):
            chunks = [body] if body.strip() else []
        else:
            chunks = _chunk_text(body, max_section_chars)
        # ★ 段内定位：在与 `_chunk_text` 同口径的 `compact_text` 上顺序查找。
        #   顺序游标而不是每组重置：同一句话在教材里出现多次很常见
        #   （每节都以「如图所示」开头），从头 `find` 会全部落到第一处。
        for chunk in chunks:
            if not chunk:
                continue
            at = compact_text.find(chunk, compact_cursor)
            if at < 0:
                at = compact_text.find(chunk)
            if at < 0:
                # 合并/前插后的 chunk 可能不在原文里（`\n\n` 拼接、标题前插），
                # 退回组区间：粗但不会错位到别的段。
                start, end = gstart, gstart + len(chunk)
            else:
                compact_cursor = at + len(chunk)
                start = pos_map[at]
                end = pos_map[min(at + len(chunk) - 1, len(pos_map) - 1)] + 1
            sections.append(Section(
                index=len(sections) + 1,
                heading_path=path,
                text=chunk,
                chars=len(chunk),
                char_start=start,
                char_end=end,
            ))
    # ★ 出口统一合并：上传切块与 legacy parse 用的是同一份块，
    #   否则「资料块 seq」与「parse 候选 section_no」会各按一套粒度编号。
    return _merge_sections(sections)


# ══════════════════════════════════════════════════════════════
#  提示词模板解析
# ══════════════════════════════════════════════════════════════


def _resolve_prompt(
    *, org_id: int, subject: str, grade_band: str
) -> tuple[str, str, str]:
    """取 (模板 key, 系统提示词, 来源)。

    ★ 走的正是既有机制：`matcher_key` 生成 key、
      `PromptTemplateSelector.get_active` 按「机构 > 平台、学段 > 通用」
      取生效模板（与 `ai/services.matcher_key` 的用法一致）。
    ★ 查不到行时回落内置提示词，但 **key 照常记录**——
      `ai_call_log.prompt_template_key` 留空会让这次调用无法复现
      「当时用的是哪版提示词」（见 `ai/base.py` 的 ValueError 理由）。
    """
    from apps.ai.services import matcher_key

    key = matcher_key(subject or "general", grade_band or "common", TASK)
    try:
        tpl = PromptTemplateSelector.get_active(
            org_id, task=TASK, grade_band=grade_band or ""
        )
    except Exception:  # noqa: BLE001 - 取模板失败不该让整次解析挂掉
        logger.warning("取提示词模板失败，回落内置提示词 task=%s", TASK,
                       exc_info=True)
        tpl = None
    if tpl is not None and (tpl.system_prompt or "").strip():
        # ★ 模板行存在时以它为准；key 用它自己的（可能带 subject/band 前缀）
        return tpl.key, tpl.system_prompt, "DB"
    return key, DEFAULT_SYSTEM_PROMPT, "BUILTIN"


# ══════════════════════════════════════════════════════════════
#  输入解析（node_hints）
# ══════════════════════════════════════════════════════════════


def _as_int_list(value: Any) -> list[int]:
    """把任意输入洗成 int 列表（保序去重，丢弃非整数）。"""
    if value is None:
        return []
    if not isinstance(value, (list, tuple, set)):
        value = [value]
    out: list[int] = []
    seen: set[int] = set()
    for item in value:
        try:
            n = int(item)
        except (TypeError, ValueError):
            continue
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _resolve_node_hints(
    org_id: int, node_hints: Any
) -> tuple[list[dict[str, Any]], list[int], dict[str, Any]]:
    """把 `node_hints` 解析成提示词里的知识点清单。

    返回 `(hints, dropped_ids, meta)`：

      hints   `[{node_id, node_code, node_name}]`（**键名刻意带前缀**：
              `name` 是脱敏层的**禁用词根**，用裸 `name` 会被换成
              `person_ref` token——那样模型看到的不是知识点名，是一串 token）
      dropped 不存在 / 跨机构 / 非整数的 id（★ 一律**过滤掉**，
              绝不给模型一个本机构不存在的 id 让它去猜）
      meta    `{requested, used, over_cap, subject, grade_band}`
              （供模板 key 与响应）
    """
    dropped: list[int] = []
    resolved: list[dict[str, Any]] = []

    cand: list[int] = []
    for item in (node_hints or []):
        if isinstance(item, dict):
            cand.extend(_as_int_list(item.get("node_id", item.get("id"))))
        else:
            cand.extend(_as_int_list(item))

    if cand:
        rows = {
            n.id: n
            for n in KnowledgeNode.objects.for_org(org_id).filter(id__in=cand)
        }
        for nid in cand:
            if len(resolved) >= MAX_NODE_HINTS:
                # ★ 超出上限的 id **不送给模型**（提示词体积护栏）。
                #   它们既不算「不存在」（那是另一回事），也不静默消失——
                #   在 `meta.over_cap` 里单独报数，让调用方看得见。
                break
            node = rows.get(nid)
            if node is None:
                dropped.append(nid)
                continue
            resolved.append({
                "node_id": node.id,
                "node_code": node.code or "",
                "node_name": node.name or "",
            })

    subject = ""
    grade_band = ""
    if resolved:
        first = KnowledgeNode.objects.for_org(org_id).filter(
            id=resolved[0]["node_id"]).select_related("course").first()
        if first is not None:
            subject = (getattr(first.course, "code", "") or "").lower()
            grade_band = (first.grade_band
                          or getattr(first.course, "grade_band", "") or "")

    meta = {
        "requested": len(cand),
        "used": len(resolved),
        "over_cap": max(0, len(cand) - MAX_NODE_HINTS),
        "subject": subject,
        "grade_band": grade_band or GradeBand.SECONDARY_VOCATIONAL,
    }
    return resolved, sorted(set(dropped)), meta


# ══════════════════════════════════════════════════════════════
#  候选知识点池（标题匹配的输入）
# ══════════════════════════════════════════════════════════════


def _sibling_titles(
    org_id: int, node_ids: list[int], *, limit: int = 50,
) -> str:
    """取「同一知识点下**已有**知识卡的标题」，换行拼接成一个字符串。

    ★★ 为什么必须有：`PARSE_KB_DOCUMENT` 提示词第 5 条明写
      「同一知识点下会有多张卡（见 `source_entries` / `sibling_titles`）：
      每张卡的标题必须写出这张卡独有的方面」——但后端**从来没发过这两个字段**
      （全仓 grep 只在 prompt_baseline 里命中）。模型被要求参考兄弟卡片，
      手上却没有清单，只能重复拆同一件事。

    ★ 为什么返回 `str` 而不是 `list[str]`：
      脱敏层对字符串值走 `_mask_field_value`，对**列表元素直接 return**；
      而字符串若键名不在 `TEXT_KEYS`，≥4 位数字（`GB/T 1800`、`10 000 转`）
      会被 token 成 `P1a2b3c4d5e`，标题就废了。
      故：拼成一个字符串 + 键名进 `TEXT_KEYS`（数字保留、姓名校名照扫）。
    """
    if not node_ids:
        return ""
    rows = (
        KnowledgeEntry.objects.for_org(org_id)
        .filter(deleted_at__isnull=True, entry_links__node_id__in=node_ids)
        .values_list("title", flat=True)
        .distinct()[:limit]
    )
    titles = [t.strip() for t in rows if (t or "").strip()]
    return "\n".join(titles)


def _existing_entries_text(
    org_id: int, node_ids: list[int], *, limit: int = 100,
) -> str:
    """取「同一知识点下已有卡」的 id + 标题 + 正文头，供模型判断 UPDATE。

    ★★ 与 `_sibling_titles` 的差别：那个只要标题（防重复拆卡），
      这个要 `entry_id`（判「这一段讲的就是那张卡」→ UPDATE 而不是 NEW）。
      没有 id，模型只能说"像某张卡"，说不出是哪张，动作就落不了地。

    ★ 仍然拼成**一个字符串**而不是 list：脱敏层对 list 元素直接放行、
      对 `TEXT_KEYS` 里的字符串走正文扫描——后者既能保住 `GB/T 1800`
      这类数字，又能扫出夹在正文里的人名/校名。键名 `existing_entries`
      已进 `TEXT_KEYS`。
    """
    if not node_ids:
        return ""
    # ★ 2026-12-19（P0 真跑抓到）：旧上限 12 是按整张表前 12 条截断。
    #   任务一 9 个知识点共 35 张卡，模型只看到前 12 张（到硬度定义），
    #   后面的疲劳强度/工艺性能 4 组卡全看不到。它只在 `sibling_titles`
    #   里看得到同名标题、却没有可填的卡 id，于是把「应更新」判成 NEW/SKIP
    #   （真实 22 段里至少 6 段命中此坑）。知识库两门课单任务最多 97 张卡，
    #   故把上限提到 100，并**按候选知识点优先级**逐个取、去重，而不是全局
    #   order_by(id) 的前 12 条。
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    for node_id in dict.fromkeys(node_ids):
        if len(rows) >= limit:
            break
        node_rows = (
            KnowledgeEntry.objects.for_org(org_id)
            .filter(deleted_at__isnull=True, entry_links__node_id=node_id)
            .values("id", "title", "content", "entry_type", "current_version_no")
            .distinct()
            .order_by("id")
        )
        for row in node_rows:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            rows.append(row)
            if len(rows) >= limit:
                break
    lines: list[str] = []
    for row in rows:
        body = " ".join((row["content"] or "").split())[:120]
        lines.append(
            f"[E{row['id']}] v{row['current_version_no']} {row['entry_type']}"
            f" | {row['title'] or '（无标题）'} | {body}"
        )
    return "\n".join(lines)


def _resolve_node_pool(
    org_id: int, hints: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """把「老师挂的 1 个点」扩成「它所在课程的整棵树」。

    ★★ 为什么必须扩：只给 1 个知识点时，其余块的标题再清楚也没有**选项**，
      模型只能返回空数组。真实反馈「14 块只有前 2 条带知识点」就是这么来的：
      入口只给了一个点，不是模型不会匹配。

    ★ 只扩到**同一课程**：跨课程的节点名可能相同（「公差」在机械基础与
      零件测量都有），扩到全库会把内容挂到别的课上。

    ★ 没有课程归属（老数据 / 手工建的节点）时退回 `hints` 本身——
      宁可候选少，也不能凭空给一整棵树。
    """
    if not hints:
        return [], {"courses": [], "nodes": 0, "truncated": False}

    node_ids = [h["node_id"] for h in hints]
    course_ids = [
        cid
        for cid in dict.fromkeys(
            KnowledgeNode.objects.for_org(org_id)
            .filter(id__in=node_ids, deleted_at__isnull=True)
            .values_list("course_id", flat=True)
        )
        if cid
    ]
    if not course_ids:
        return (
            [{**h, "task_id": None, "task_name": ""} for h in hints],
            {"courses": [], "nodes": len(hints), "truncated": False},
        )

    rows = list(
        KnowledgeNode.objects.for_org(org_id)
        .filter(course_id__in=course_ids, deleted_at__isnull=True)
        .select_related("task")
        .order_by("id")[:MAX_NODE_POOL]
    )
    pool = [
        {
            "node_id": n.id,
            "node_code": n.code or "",
            "node_name": n.name or "",
            "task_id": n.task_id,
            "task_name": (n.task.name if n.task else ""),
        }
        for n in rows
    ]
    return pool, {
        "courses": course_ids,
        "nodes": len(pool),
        "truncated": len(pool) >= MAX_NODE_POOL,
    }


# ══════════════════════════════════════════════════════════════
#  候选归一化
# ══════════════════════════════════════════════════════════════


#: 段级卡动作的合法取值（与 `KnowledgeSegmentAction` 同名，但这里是**模型口径**：
#: `PENDING` 不是模型能输出的值——它是我们还没解析时的初始态）。
_SECTION_ACTIONS = frozenset({"NEW", "UPDATE", "SKIP"})


def _as_float(value: Any, default: float = 0.0) -> float:
    """宽容地把模型给的数转 float（`"0.8"` / `0.8` / `None` 都要能用）。

    ★ 不用 `float(value or 0)`：`"high"` 会抛 ValueError 把整块候选搞崩。
    """
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _resolve_section_action(
    raw: dict[str, Any], *,
    allowed_entry_ids: set[int], has_entries: bool,
) -> tuple[str, int | None, str]:
    """判定这一段该「新建 / 更新 / 跳过」，并校验卡 id 的真实性。

    返回 `(action, matched_entry_id, reason)`；`reason` 记录所有降级理由
    （给老师看，不能静默）。

    ★★ 三条硬规则：
      1. `UPDATE` 的 `matched_entry_id` **必须在本段候选卡清单里**。
         模型编一个课程里真实存在但与本段无关的 id 时，界面上完全合法——
         这种错误入库后极难发现，所以在这里挡住。
      2. 判了 `UPDATE` 却没给卡 → 降为 `NEW` 并写明原因（不丢正文）。
      3. 模型没给动作（或给了非法值）→ 有候选按 `NEW`，没候选按 `SKIP`，
         并写明「模型未给出卡动作」——不能假装它判过了。
    """
    action = str(raw.get("section_action") or "").strip().upper()
    reason = str(raw.get("section_reason") or "").strip()[:200]
    raw_eid = raw.get("matched_entry_id")
    try:
        eid = int(raw_eid or 0)
    except (TypeError, ValueError):
        eid = 0

    if action not in _SECTION_ACTIONS:
        fallback = "NEW" if has_entries else "SKIP"
        note = f"模型未给出可用的卡动作（{action or '空'}），已按 {fallback} 处理"
        return fallback, None, "；".join(x for x in (reason, note) if x)

    if action == "SKIP":
        return "SKIP", None, reason

    if action == "UPDATE":
        if eid and eid in allowed_entry_ids:
            return "UPDATE", eid, reason
        note = (
            f"要更新的卡 {eid} 不在本段候选清单内，已按新建处理"
            if eid else "判为更新但未给出卡 id，已按新建处理"
        )
        return "NEW", None, "；".join(x for x in (reason, note) if x)

    return "NEW", eid or None, reason


def _normalize_candidate(
    raw: Any,
    *,
    section: Section,
    filename: str,
    valid_node_ids: set[int],
    fallback_nodes: list[dict[str, Any]] | None = None,
    allowed_entry_ids: set[int] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """把模型给的一条候选洗成「可以直接展示给老师」的形态。

    返回 `(候选, "")` 或 `(None, 丢弃原因)`。

    ★★ 为什么在这里**兜底而不抛错**：模型的输出必然是脏的
      （类型写错、id 编造、confidence 给字符串）。一条脏不该丢掉整块，
      但也不能原样放进响应让老师确认——所以「能修的修 + 记 warnings」，
      「修不了的丢进 `dropped` 并写明原因」。
    """
    if not isinstance(raw, dict):
        return None, "NOT_AN_OBJECT"

    title = str(raw.get("title") or "").strip()[:300]
    content = str(raw.get("content") or "").strip()
    if not content:
        # ★ 内容为空 = 建不出条目（`create_entry` 会 400）。
        #   在**预览**阶段就丢掉并说明，比让老师确认后再一条条失败好。
        return None, "EMPTY_CONTENT"

    warnings: list[str] = [
        str(w).strip() for w in (raw.get("warnings") or [])
        if isinstance(w, (str, int, float)) and str(w).strip()
    ][:10]
    # ★ 校准说明：模型对原文做了补全/改正时逐条记下来，老师确认时能看到
    #   「这条不是原文原样」。不做静默处理是这条链路的底线。
    calibration_notes: list[str] = [
        str(n).strip() for n in (raw.get("calibration_notes") or [])
        if isinstance(n, (str, int, float)) and str(n).strip()
    ][:3]

    # ── entry_type：非法值**回落 CONCEPT 并留痕**（不丢内容）──
    raw_type = str(raw.get("entry_type") or "").strip().upper()
    if raw_type in VALID_ENTRY_TYPES:
        entry_type = raw_type
    else:
        entry_type = KnowledgeEntryType.CONCEPT.value
        warnings.append(
            f"entry_type {raw.get('entry_type')!r} 不在 8 种类型内，"
            f"已回落 {entry_type}"
        )

    # ── suggested_node_ids：**过滤**掉不在本块候选里的 id ──
    #
    # ★ 可接受范围 = 老师挂的点 ∪ 本块按标题预筛出的点。
    #   不放开到「整门课任意节点」：模型给一个课程里真实存在、但与本块无关的
    #   id 时，界面上看起来完全合法，入库后极难发现。
    suggested = _as_int_list(raw.get("suggested_node_ids"))
    kept = [i for i in suggested if i in valid_node_ids]
    bad = [i for i in suggested if i not in valid_node_ids]
    if bad:
        warnings.append(
            "以下知识点 id 不在本块的候选范围内，已过滤："
            + "、".join(str(i) for i in bad)
        )

    match_source = "MODEL"
    if not kept:
        # ★★ 标题兜底：模型没给建议时，用确定性匹配的结果补上。
        #   只在 EXACT / STRONG（标题与知识点名对得上）时补，
        #   并且把「这是按标题推的」写进候选与 warnings ——
        #   老师看到的是「已按标题自动匹配，请核对」，不是伪装成模型判断。
        auto = [
            c for c in (fallback_nodes or [])
            if c.get("node_id") not in kept
        ][:2]
        if auto:
            kept = [int(c["node_id"]) for c in auto]
            names = "、".join(str(c.get("node_name") or "") for c in auto)
            warnings.append(
                f"模型未给出知识点，已按标题自动匹配「{names}」，请核对"
            )
            match_source = "HEADING"
        else:
            warnings.append("模型未给出可用的知识点建议，入库前请老师补选")
            match_source = "NONE"

    try:
        confidence = round(float(raw.get("confidence")), 4)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(1.0, max(0.0, confidence))

    source_ref = str(raw.get("source_ref") or "").strip()[:300]
    if not source_ref:
        source_ref = _default_source_ref(filename, section)

    # ── 要更新的卡（仅 UPDATE 段有意义）：不在候选清单里就当没给 ──
    matched_eid: int | None = None
    try:
        _eid = int(raw.get("matched_entry_id") or 0)
    except (TypeError, ValueError):
        _eid = 0
    if _eid:
        pool = allowed_entry_ids or set()
        if _eid in pool:
            matched_eid = _eid
        else:
            warnings.append(
                f"要更新的卡 {_eid} 不在本段候选清单内，已忽略该绑定"
            )

    return {
        "title": title,
        "content": content,
        "entry_type": entry_type,
        "source_ref": source_ref,
        "suggested_node_ids": kept,
        # ★ 知识点来源：MODEL（模型选的）/ HEADING（按标题兜底补的）/ NONE。
        #   前端据此显示「标题匹配」标签——老师要能一眼看出哪条不是模型判断的。
        "node_match_source": match_source,
        "confidence": confidence,
        "warnings": warnings,
        "calibration_notes": calibration_notes,
        "section_no": section.index,
        "heading_path": section.heading_path,
        # ★ 与段级动作配套：只有 `UPDATE` 段带这张卡的 id（其余为 None）。
        "matched_entry_id": matched_eid,
    }, ""


def _default_source_ref(filename: str, section: Section) -> str:
    """模型没给 `source_ref` 时的兜底引用。

    ★ 必须有兜底：`source_ref` 是「这条内容从哪来」的唯一凭证
      （`knowledge_entry.source_ref` 的 help_text：如教材页码、文档名），
      而 AI 拆条入库的条目**没有别的溯源手段**——留空就等于
      以后没人能回答「这条是不是 AI 编的」。
    """
    name = (filename or "未命名文档").strip() or "未命名文档"
    if section.heading_path:
        return f"{name} · {section.heading_path}"[:300]
    return f"{name} · 第 {section.index} 块"[:300]


# ══════════════════════════════════════════════════════════════
#  ① parse：文本 → 候选条目（★ 零副作用）
# ══════════════════════════════════════════════════════════════


def parse_document(
    *,
    org_id: int,
    text: str,
    filename: str = "",
    node_hints: Any = None,
    operator_id: int | None = None,
    batch_ref: str = "",
    sections: list[Section] | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """把一段文档文本拆成候选条目（**不写任何 `KnowledgeEntry`**）。

    逐块调用 `AIOrchestrator.invoke`（★ 唯一入口，不绕过——脱敏、限流、
    路由、校验、计量都在它里面），每块要模型输出 `OUTPUT_SCHEMA` 的 JSON。

    参数
    ----
    text        `ExtractedDoc.text`（`.docx` 的标题行带 `#` 前缀即为层级）
    filename    原始文件名（进 `source_ref` 与提示词；只作展示/溯源）
    node_hints  知识点 id 列表（或 `[{node_id}]`）。★ 会被**过滤**成本机构
                真实存在的知识点后再送给模型
    operator_id 发起人（写 `ai_call_log.user_id`）
    batch_ref   批次标识（原样回显，便于 commit 与审计对账）
    sections    已切好的块（可选）。传入时跳过 `split_document()`；
                资料域用它把 >40 块的文档按批调用，**每批保留原始 index**，
                候选的 `section_no` 才能继续和 `KnowledgeSourceBlock.seq` 对上
    progress_cb 进度回调 `(done_delta, total_in_batch)`，**每解析完一块调一次**。
                ★ 异步任务（`parse_job`）用它写 `TaskRun.done`；
                  同步路径不传，行为完全不变

    ★★ `suggested_node_ids` 的过滤判据是「**在本次 `node_hints` 里**」，
      而不是「在本机构存在」：模型不可能知道我们没告诉它的 id，
      它给出的任何 id 都只能是「猜的」。所以：

        · 传了 `node_hints` → 只在其中挑（跨机构/不存在的先被滤掉）
        · **不传** `node_hints` → 建议**必然为空**，并给该条加一条
          「请老师补选知识点」的 warning

      ★ 这是刻意的取舍：放行「恰好猜中真实 id」的关联，会把一条内容
        挂到毫不相关的知识点上，而那种错误在入库之后很难被发现
        （它看起来完全合法）。

    返回
    ----
    `{candidates, dropped, errors, ai, ...}`；`candidates` 元素形如::

        {title, content, entry_type, source_ref, suggested_node_ids,
         confidence, warnings, section_no, heading_path, index}

    ★★ 逐块独立：某一块失败（超时 / 坏 JSON / 被限流）只进 `errors`，
      其余块的候选照常返回——一份 40 块的长文档不该因为第 7 块
      模型抽风就整份作废。

    抛出
    ----
    `ValidationFailed`（400）：`text` 为空、块数超 `MAX_BLOCKS`。
    """
    raw_text = (text or "").strip()
    if not raw_text:
        raise ValidationFailed(
            detail=(
                "text 不能为空：请先用 POST /api/v1/knowledge/import/extract/ "
                "把文档抽成文本、确认内容无误后再调用本端点"
            )
        )

    if sections is None:
        sections = split_document(text)
    else:
        sections = list(sections)
    if not sections:
        raise ValidationFailed(detail="text 里没有可解析的内容（全是空白或空行）")
    if len(sections) > MAX_BLOCKS:
        raise ValidationFailed(
            detail=(
                f"文本过长：按标题/段落切出了 {len(sections)} 块，"
                f"超过单次上限 {MAX_BLOCKS} 块（{MAX_SECTION_CHARS} 字符/块）。"
                f"请拆分文档后分批解析，或先精简内容再试"
            ),
            extra={
                "blocks": len(sections),
                "max_blocks": MAX_BLOCKS,
                "max_section_chars": MAX_SECTION_CHARS,
                "text_chars": len(text or ""),
            },
        )

    hints, dropped_hints, meta = _resolve_node_hints(org_id, node_hints)
    template_key, system_prompt, prompt_source = _resolve_prompt(
        org_id=org_id,
        subject=meta["subject"],
        grade_band=meta["grade_band"],
    )
    # ★★ 候选池 = 老师挂的点所在**整门课程**的知识点。
    #   只给挂的那几个点时，其余块的标题再清楚也没有选项——
    #   真实反馈「14 块只有 2 条带知识点」的根因就在这一行。
    node_pool, pool_meta = _resolve_node_pool(org_id, hints)
    fallback_node_ids = {h["node_id"] for h in hints}

    candidates: list[dict[str, Any]] = []
    #: ★ 段级卡动作（方案 51 §五 第③环）。每段一条，含被拒原因——
    #:   「模型判了 UPDATE 但 id 编造」必须落在 `action_reason` 里让老师看见，
    #:   不能悄悄按 NEW 建卡（那会生成一张重复卡）。
    section_actions: list[dict[str, Any]] = []
    #: ★ 资料体检结论（跨块汇总）：只读、不回写原文，供老师核对时参考。
    audit_items: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    warnings: list[str] = []
    guessed_by_heading = 0
    heading_matched_candidates = 0

    for section in sections:
        # ── 标题 → 候选知识点（确定性，先于模型）──
        #
        # ★ 只把**这一块**最可能的 6 个放进 payload：整门课 200+ 个点全塞进去，
        #   标题最强的那个会被淹没，模型反而更容易挑错。
        # ★ `valid_node_ids` = 挂的点 ∪ 本块候选：既挡住「猜课程里别的点」，
        #   又不会把标题匹配出来的候选误过滤。
        block_nodes = match_block_nodes(
            heading_path=section.heading_path,
            text=section.text,
            pool=node_pool,
        )
        block_fallbacks = auto_fill_nodes(block_nodes)
        valid_node_ids = fallback_node_ids | {c["node_id"] for c in block_nodes}
        if block_nodes:
            heading_matched_candidates += 1
        # ★ 本块可「更新」的现有卡（同知识点下）。模型只能在这份清单里挑，
        #   挑清单外的 → 按 NEW 处理并留痕（不静默接受编造的 id）。
        existing_text = _existing_entries_text(
            org_id, [c["node_id"] for c in block_nodes],
        )
        allowed_entry_ids = {
            int(x) for x in re.findall(r"\[E(\d+)\]", existing_text)
        }

        # ── 脱敏（第一重强制；`persist_mapping=False`：映射只留在内存）──
        #
        # ★★ 键名不是随便起的，三条约束都在脱敏层里（apps/ai/masking）：
        #   ① 正文必须放在 `TEXT_KEYS` 里的键上（这里用 `content_text`）：
        #      否则 `_mask_field_value()` 会对它套 `\d{4,12}` 的**学号正则**，
        #      把文档里的「2024 年」「10 000 转」全换成 token；
        #      放在 `content_text` 上则只做人名/校名/电话/身份证的正文扫描。
        #   ② 知识点名必须用 `node_name`（白名单词根），不能用裸 `name`
        #      （裸 `name` 命中禁用词根，值会被换成 `person_ref` token）。
        #   ③ 不许出现 `student_name` 这类禁用键名——出站校验会直接拦。
        payload, mapping, field_names = sanitize(
            {
                "filename": filename or "",
                "batch_ref": batch_ref or "",
                "section_no": section.index,
                "section_total": len(sections),
                "heading_path": section.heading_path,
                "section_chars": section.chars,
                "content_text": section.text,
                "entry_type_options": list(VALID_ENTRY_TYPES),
                "node_hints": hints,
                # 按标题预筛的本块候选（含 match 标签，模型据此优先选）
                "node_candidates": [
                    {
                        "node_id": c["node_id"],
                        "node_code": c["node_code"],
                        "node_name": c["node_name"],
                        "match": c["match"],
                    }
                    for c in block_nodes
                ],
                # ★ 同一知识点下**已有卡片**的标题（换行分隔的单个字符串）。
                #   模型据此避开已覆盖的方面，从源头减少重复候选。
                "sibling_titles": _sibling_titles(
                    org_id, [c["node_id"] for c in block_nodes],
                ),
                # ★ 2026-12-06（方案 51 §五 第③环）：本块可能「更新」的现有卡，
                #   带 `[E{id}]` 以便模型指认具体卡；没有它，`UPDATE` 只是一个
                #   形容词，落不了地（模型会说"像某张卡"，但说不出是哪张）。
                "existing_entries": existing_text,
            },
            subject=meta["subject"] or None,
            org_id=org_id,
            persist_mapping=False,
        )

        req = AIRequest(
            task=TASK,
            prompt_template_key=template_key,
            payload=payload,
            org_id=org_id,
            teacher_id=operator_id,
            output_schema=OUTPUT_SCHEMA,
            # ★ 不传 `idempotency_key`（**刻意的**）：
            #   幂等命中时编排器返回的是**缓存里的脱敏结果**（含 token），
            #   而本次调用的 mapping 在内存里、缓存里没有——
            #   还原不出来就会把 `P1a2b3c4d5e` 这种 token 当正文交给老师确认。
            #   「同一段文本不重复计费」这件事改由**调用方**控制：
            #   preview 是老师的一次点击，前端把 parse 结果留在页面上即可。
            options={"temperature": 0.0},
        )
        ctx = CallContext(
            org_id=org_id,
            teacher_id=operator_id,
            business_type="knowledge_entry",
            business_id=None,
            system_prompt=system_prompt,
            kb_entry_ids=[],
            mapping=mapping,
            field_names=field_names,
        )
        result = AIOrchestrator.invoke(req, ctx=ctx)

        calls.append({
            "section_no": section.index,
            "call_log_id": result.call_log_id,
            "status": result.status,
            "provider": result.provider,
            "model": result.model,
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
            "cost_yuan": float(result.cost_yuan or 0.0),
            "latency_ms": result.latency_ms,
            "retries": result.retries,
            "degraded_from": list(result.degraded_from),
        })

        if not result.ok:
            # ★★ 业务分支：坏 JSON / 超时 / 限流都**不是** 500。
            #   模型返回坏 JSON 时编排层已经追加纠正提示重试过一次，
            #   到这里是 SCHEMA_INVALID——如实记进 errors，继续下一块。
            errors.append({
                "section_no": section.index,
                "code": result.status,
                "detail": (result.error_message or "")[:300],
                "call_log_id": result.call_log_id,
            })
            continue

        # ── 还原 token → 明文（★ 只在服务端、只用于展示与落库前）──
        restored = result.restored_data(mapping) or {}
        # ★ 体检结论先收：即使本块一条候选都没拆出来，问题也该让老师看到。
        for raw_issue in (restored.get("audit") or [])[:10]:
            if not isinstance(raw_issue, dict):
                continue
            issue_text = str(raw_issue.get("issue") or "").strip()
            if not issue_text:
                continue
            audit_items.append({
                "section_no": section.index,
                "heading_path": section.heading_path,
                "kind": str(raw_issue.get("kind") or "MISSING").upper(),
                "severity": str(raw_issue.get("severity") or "MEDIUM").upper(),
                "quote": str(raw_issue.get("quote") or "").strip()[:120],
                "issue": issue_text[:300],
                "suggestion": str(raw_issue.get("suggestion") or "").strip()[:300],
            })
        entries = restored.get("entries")
        if not isinstance(entries, list):
            errors.append({
                "section_no": section.index,
                "code": "SCHEMA_INVALID",
                "detail": "模型返回的 entries 不是数组",
                "call_log_id": result.call_log_id,
            })
            continue

        # ── 段级卡动作：NEW / UPDATE / SKIP（★ 在候选入库前定，不靠候选反推）──
        # ★ `has_entries` 必须传：模型没给动作时的兜底方向由它决定
        #   （有候选 → NEW，无候选 → SKIP）。漏传就是 TypeError，
        #   整条 parse 链路直接 500（实测 verify_knowledge_import_parse 打红）。
        action, matched_entry_id, action_reason = _resolve_section_action(
            restored, allowed_entry_ids=allowed_entry_ids,
            has_entries=bool(entries),
        )
        section_actions.append({
            "section_no": section.index,
            "action": action,
            "matched_entry_id": matched_entry_id,
            "reason": action_reason,
            "confidence": _as_float(restored.get("section_confidence")),
        })
        if action == "SKIP":
            # ★ 跳过段不产候选。旧实现靠 `entries` 是否为空推断跳过，
            #   结果「模型明确说这段不用建卡」和「模型漏了这段」长得一样。
            if progress_cb is not None:
                progress_cb(1, len(sections))
            continue

        if action == "UPDATE" and matched_entry_id is None:
            # 判了更新却没给卡 → 降级为 NEW 并留痕（不丢这一段的正文）
            action_reason = (action_reason + "；" if action_reason else "") + \
                "判为更新但未给出可用的卡 id，已按新建处理"
            section_actions[-1]["reason"] = action_reason
            section_actions[-1]["action"] = "NEW"

        if len(entries) > MAX_CANDIDATES_PER_BLOCK:
            warnings.append(
                f"第 {section.index} 块模型给了 {len(entries)} 条候选，"
                f"只取前 {MAX_CANDIDATES_PER_BLOCK} 条"
            )
            for extra in entries[MAX_CANDIDATES_PER_BLOCK:]:
                dropped.append({
                    "section_no": section.index,
                    "reason": "TOO_MANY_IN_BLOCK",
                    "title": str((extra or {}).get("title") or "")[:80]
                    if isinstance(extra, dict) else "",
                })
            entries = entries[:MAX_CANDIDATES_PER_BLOCK]

        for raw in entries:
            if isinstance(raw, dict) and action == "UPDATE":
                raw = {**raw, "matched_entry_id": matched_entry_id}
            cand, reason = _normalize_candidate(
                raw,
                section=section,
                filename=filename,
                valid_node_ids=valid_node_ids,
                fallback_nodes=block_fallbacks,
                allowed_entry_ids=allowed_entry_ids,
            )
            if cand is None:
                dropped.append({
                    "section_no": section.index,
                    "reason": reason,
                    "title": str((raw or {}).get("title") or "")[:80]
                    if isinstance(raw, dict) else "",
                })
                continue
            if cand.get("node_match_source") == "HEADING":
                guessed_by_heading += 1
            candidates.append(cand)

        # ★ 每块结束回调一次（P4.5 异步解析的进度源）。
        #   放在块尾而不是块首：块内失败也计一格，否则进度条永远差最后一格
        #   （与 `task_runs.bump` 把失败也计入 done 同一条口径）。
        if progress_cb is not None:
            progress_cb(1, len(sections))

    for i, cand in enumerate(candidates):
        cand["index"] = i
        # R54：parse 阶段生成候选序号（从 1 递增），随候选 JSON 原样回传。
        # commit 端据此做 (document, batch_ref, candidate_seq) 幂等。
        cand["candidate_seq"] = i + 1

    status_counts: dict[str, int] = {}
    for c in calls:
        status_counts[c["status"]] = status_counts.get(c["status"], 0) + 1

    return {
        "task": TASK,
        "batch_ref": batch_ref,
        "filename": filename,
        "prompt_template_key": template_key,
        "prompt_source": prompt_source,
        "text_chars": len(text or ""),
        "blocks_total": len(sections),
        "blocks_called": len(calls),
        "blocks": [s.as_dict() for s in sections],
        "node_hints": {
            "used": hints,
            "dropped": dropped_hints,
            "requested": meta["requested"],
            "over_cap": meta["over_cap"],
        },
        "candidates": candidates,
        # ★ 2026-12-06（方案 51 §五 第③环）：每段的卡动作。
        #   与 `candidates` 是**两层**数据：候选是"要写的正文"，
        #   动作是"这段该怎么处置"。跳过段没有候选但一定有动作，
        #   所以不能靠 candidates 反推（旧实现就是这么把 SKIP 和漏检混成一件事的）。
        "section_actions": section_actions,
        # ★ 2026-12-01：资料体检（原文错误/缺失/矛盾）。老师确认候选时可先看它，
        #   再决定是否接受带 `calibration_notes` 的补全内容。
        "material_audit": _dedupe_audit(audit_items),
        "audit_counts": _audit_counts(audit_items),
        "dropped": dropped,
        "errors": errors,
        "ai": {
            "calls": calls,
            "status_counts": status_counts,
            "cost_yuan_total": round(
                sum(c["cost_yuan"] for c in calls), 6),
            "all_ok": bool(calls) and not errors,
        },
        # ★ 知识点匹配的可观测口径：老师与排障都要能看出
        #   「候选池有多大 / 多少块的标题匹配上了 / 多少条是自动补挂的」。
        #   没有这三个数，「只有两条带知识点」只能靠翻 14 条候选自己数。
        "node_match": {
            "pool_nodes": pool_meta["nodes"],
            "pool_courses": pool_meta["courses"],
            "pool_truncated": pool_meta["truncated"],
            "blocks_with_heading_match": heading_matched_candidates,
            "candidates_filled_by_heading": guessed_by_heading,
        },
        "warnings": warnings,
        # ★★ 显式写出来：这是契约的一部分（AI 解析预览零副作用）。
        #   回归脚本会**另外**用行数与 SQL 两种方式独立验证它。
        "persisted": False,
    }


# ══════════════════════════════════════════════════════════════
#  ② commit：候选条目 → 入库（★ 逐条独立）
# ══════════════════════════════════════════════════════════════


def _upsert_entry(
    *, entry: KnowledgeEntry, content: str, node_ids: list[int],
    org_id: int, operator_id: int | None = None,
) -> KnowledgeEntry:
    """命中幂等键后的 upsert（R54/R68）——不是 skip。

    ★★ R68：改 `content` 必须在同一事务内产出新版本快照（否则引用快照
      与当前内容脱钩、审计链断）；只改 `node_ids` 不产版本（关联不是内容）。
    ★ 调用方必须在 `transaction.atomic()` 内。
    """
    from apps.knowledge.services import KnowledgeEntryService

    # ★ 命中软删行要复活：软删行仍占 uq_entry_candidate 唯一键，
    #   不复活就直接改内容会让"已删除的条目"悄悄回来却没有标记。
    if entry.deleted_at is not None:
        entry.deleted_at = None
        entry.save(update_fields=["deleted_at", "updated_at"])

    changed_content = (entry.content or "").strip() != (content or "").strip()
    if changed_content:
        entry.content = content
        entry.title = content[:40] if not entry.title else entry.title
        entry.save(update_fields=["content", "title", "updated_at"])
        KnowledgeEntryService.snapshot_version(
            entry,
            change_note="候选幂等命中：正文修正（upsert）",
            operator_id=operator_id,
        )

    # 关联：以本次 node_ids 为准（幂等修正必须能让"只改知识点"生效）。
    # ★ 例外：本次没有知识点（待匹配）时**不动**已有挂点 —— 否则「AI 重跑一次
    #   没给出点」会把老师手工挂好的点清掉，而且是静默的。
    if not node_ids:
        return entry
    current_ids = set(
        KnowledgeEntryNode.objects.filter(entry=entry).values_list("node_id", flat=True)
    )
    target_ids = set(node_ids)
    for nid in target_ids - current_ids:
        node = KnowledgeNode.objects.for_org(org_id).filter(pk=nid).first()
        if node is not None:
            KnowledgeEntryNode.objects.create(
                org_id=org_id, entry=entry, node=node, weight=1.0, source="TEACHER",
            )
    if current_ids - target_ids:
        KnowledgeEntryNode.objects.filter(
            entry=entry, node_id__in=current_ids - target_ids,
        ).delete()
    return entry


def _find_existing_entry(*, org_id: int, node_ids: list[int], norm_content: str):
    """同机构 + 知识点交集非空 + 归一化正文相同的第一张卡。

    ★ 用 Python 侧归一化比对而不是 SQL：归一化规则（NFKC/去空白/去尾标点）
      在 SQL 里表达会与 Python 不一致，不一致就会「判重漏一条」——
      而那类 bug 只表现为"偶尔重复"，极难查。
    ★ 候选集先按知识点收窄，再逐个归一化比对；同点下卡片数最多几十，
      不做全库扫描。
    """
    if not norm_content:
        return None
    candidates = (
        KnowledgeEntry.objects.for_org(org_id)
        .filter(deleted_at__isnull=True, entry_links__node_id__in=node_ids)
        .distinct()
        .only("id", "title", "content")
    )
    for cand in candidates:
        if normalize_content_for_dedupe(cand.content) == norm_content:
            return cand
    return None


def _bind_entry_source_spans(
    *,
    entry: KnowledgeEntry,
    document_id: int | None,
    current_revision: int | None,
    section_no: Any,
    heading_path: str,
    org_id: int,
) -> list[int]:
    """把知识卡绑到它的来源**知识点段**（写 `KnowledgeEntrySourceSpan`）。

    ★★ 2026-12-06（方案 51 §S4）换掉了按 `seq` 绑原文块的旧实现。原因：
      块的 `seq` 是切块算法的输出，切块参数一改（上限、标题栈合并、体检判据）
      seq 全变，卡的绑定随之指向错误的块——而且**不报错**，只是引文校验
      以后全失败。段的身份带字符区间，换切分器仍指向同一段原文。

    定位判据：`section_no` == 段的 `ordinal`，`heading_path` 作二次校验；
    区间取段的 `[char_start, char_end)`，摘录取段首 200 字。
    `EXACT` 要求摘录与区间正文逐字一致；合并块（区间里夹了标题行）会退到
    `locate_text()` 重新定位并标 `ANCHORED`；定位不到就**不写**（不写 UNRESOLVED）。

    返回写入的 span id 列表（空 = 没定位到，调用方留痕）。
    """
    if document_id is None or not isinstance(section_no, int) or section_no < 1:
        return []
    doc = KnowledgeDocument.objects.filter(
        pk=document_id, org_id=org_id, deleted_at__isnull=True,
    ).first()
    if doc is None:
        return []
    rev = current_revision if current_revision is not None else doc.current_revision
    seg = KnowledgeDocumentSegment.objects.filter(
        document=doc, revision=rev, ordinal=section_no,
    ).first()
    if seg is None:
        return []
    # heading_path 双重校验：不一致说明 parse 用的段落与库里不是同一版，
    # 宁可不绑也不张冠李戴（引文校验会因此失败，但那是可发现的错误）。
    if heading_path and (seg.heading_path or "") != heading_path:
        return []

    # ★ 摘录只取第一个自然段：合并块的块间在原文里还夹着标题行，
    #   跨块摘录在原文里不存在，`verify_quote` 会判"找不到"（实测 doc26 9/14 段）。
    from apps.knowledge.segments import excerpt_of

    quote = excerpt_of(seg.text)
    if not quote:
        return []
    start, end = int(seg.char_start), int(seg.char_end)
    state = KnowledgeSpanVerifyState.EXACT
    body = (doc.normalized_text or "")[start:end]
    if not body or verify_quote(quote, body) != QUOTE_FOUND:
        # 段的区间里夹了标题行（合并块），用摘录重新定位。
        from apps.knowledge.spans import locate_text

        loc = locate_text(doc, quote)
        if loc is None:
            return []
        start, end = loc
        state = KnowledgeSpanVerifyState.ANCHORED
    if end <= start:
        return []

    with transaction.atomic():
        # 同一份资料内替换（不是全量替换）：卡可能同时有多份资料的出处，
        # 全量删会把别的资料的依据一起抹掉。
        KnowledgeEntrySourceSpan.objects.filter(
            entry=entry, document=doc,
        ).delete()
        has_primary = KnowledgeEntrySourceSpan.objects.filter(
            entry=entry, primary=True,
        ).exists()
        span = KnowledgeEntrySourceSpan.objects.create(
            org_id=org_id, entry=entry, document=doc,
            start=start, end=end,
            heading_path=(seg.heading_path or "")[:500],
            quote=quote, primary=not has_primary,
            verify_state=state, method="char_offset",
            verified_at=timezone.now(),
        )
    recompute_entry_visibility(entry)
    from apps.knowledge.services import KnowledgeEntryService

    KnowledgeEntryService.fill_unreferenced_current_version_spans(entry)
    return [span.pk]


def commit_candidates(
    *,
    org_id: int,
    candidates: Any,
    batch_ref: str,
    operator_id: int | None = None,
    document_id: int | None = None,
    allow_unmatched: bool = False,
) -> dict[str, Any]:
    """把老师确认过的候选条目逐条入库。

    ★★ 三条设计决定（前两条与 `set_primary_knowledge_batch` 一致）：

    ① **逐条独立事务**：一条失败不影响其余（老师勾了 20 条，
       其中 1 条挂到了有题的知识点上，另外 19 条必须照常入库）。
    ② **逐条写审计**：批量不是「一次操作」，它是 N 次操作按一下按钮。
       只记一条汇总，事后就查不出「这条条目是谁导进来的」。
       ★ 用 `knowledge_entry.import` 而不是 `knowledge_entry.update`：
         审计要能区分「老师手工录入/编辑」与「文档拆条入库」。
    ③ **三桶分开**：`created` / `skipped` / `failed`。把 skipped 算成
       created 会让老师以为入库了 20 条而实际只进了 19 条。

    「skipped」的口径（★ 必须写清楚，否则它就是个没意义的桶）：
      **同一次请求里的完全重复候选**（正文 + 知识点集合都相同）只建第一条，
      第二条起进 skipped（原因 `DUPLICATE_IN_BATCH`）。
      模型确实会在一份文档的不同块里重复输出同一条内容，
      而那正是知识库里最该避免的脏数据（L1 闸门按条数判，重复会虚高）。

    与 Q7 的关系（★ 需求方口径）：
      **入库前同样过 `assert_entry_modifiable` 闸门**——
      「该候选要挂的知识点下已有题目」时拒绝该条，原因码
      `KNOWLEDGE.ENTRY_IN_USE`（HTTP 409 的同一个码），进 `failed` 桶。
      理由：知识库是 AI 生题的**依据来源**，正在练的知识点上新增依据
      会让「改动依据」这件事在没有痕迹的情况下发生；
      而拦住一条候选的代价只是老师先把它挂到别处。

    ★ 非法候选（内容为空 / 没有知识点 / 类型不在 8 种内 / 知识点不存在或
      跨机构）**在入参层面就进 `failed` 桶**，而不是抛 400 打断整批：
      `EntryCreateSerializer` 那种「整请求 400」适合单条录入，
      批量端点要的是「这一批里哪几条没成」。
    """
    if not (batch_ref or "").strip():
        raise ValidationFailed(detail="batch_ref 不能为空（用于审计与对账）")

    # ★ 2026-12-01 待匹配：没有知识点的候选也要能入库。
    #   它们的归属课程只能来自资料本身（资料上传时已强制选课程）。
    doc_course = None
    if document_id is not None:
        doc_course = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).select_related("course").first()
        doc_course = doc_course.course if doc_course else None

    items = list(candidates or [])
    if not items:
        raise ValidationFailed(detail="candidates 不能为空：没有要入库的候选条目")
    if len(items) > MAX_COMMIT_CANDIDATES:
        raise ValidationFailed(
            detail=(
                f"一次最多入库 {MAX_COMMIT_CANDIDATES} 条，"
                f"收到 {len(items)} 条；请分批提交"
            ),
            extra={"max_candidates": MAX_COMMIT_CANDIDATES,
                   "received": len(items)},
        )

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    seen: dict[tuple[str, tuple[int, ...]], int] = {}

    for index, raw in enumerate(items):
        row: dict[str, Any] = {"index": index}
        if not isinstance(raw, dict):
            failed.append({**row, "code": ErrorCode.COMMON_VALIDATION_ERROR,
                           "detail": "候选不是一个对象"})
            continue

        content = str(raw.get("content") or "").strip()
        title = str(raw.get("title") or "").strip()[:300]
        node_ids = _as_int_list(raw.get("suggested_node_ids"))
        entry_type = str(raw.get("entry_type") or "").strip().upper()
        source_ref = str(raw.get("source_ref") or "").strip()[:300]
        if not source_ref:
            source_ref = f"{batch_ref}#{index + 1}"
        row.update({
            "title": title,
            "source_ref": source_ref,
            "entry_type": entry_type,
            "suggested_node_ids": node_ids,
        })

        # ── 入参层面的校验（★ 严格：不回落默认值）──
        #
        # ★★ 为什么不在这里对 `entry_type` 做「非法就回落 CONCEPT」：
        #   `KnowledgeEntry.entry_type` 是 `CharField(choices=...)`，
        #   而 `create_entry()` **不跑** `full_clean()`——
        #   一个非法值会被**静默写进库**（这个坑在 `ai_call_log.task`
        #   上已经踩过一次，见 `ai/models.py` 的类 docstring）。
        #   预览阶段（parse）可以回落并留 warning，因为那只是建议；
        #   入库阶段必须严，因为写下去就改不动了（Q7 会锁住有题的知识点）。
        if not content:
            failed.append({**row, "code": ErrorCode.COMMON_VALIDATION_ERROR,
                           "detail": "content 不能为空"})
            continue
        if not node_ids:
            if not allow_unmatched:
                failed.append({**row, "code": ErrorCode.COMMON_VALIDATION_ERROR,
                               "detail": "必须至少关联一个知识点（suggested_node_ids）"})
                continue
            # ★ 待匹配：无点可以入库，但它必须有所属课程，否则在按课程
            #   过滤的列表里永远看不到（这份资料没课程时无法兜底，只能失败）。
            if doc_course is None:
                failed.append({**row, "code": ErrorCode.COMMON_VALIDATION_ERROR,
                               "detail": "待匹配条目需要资料已归属课程（course_id）"})
                continue
        if entry_type not in VALID_ENTRY_TYPES:
            failed.append({
                **row, "code": ErrorCode.COMMON_VALIDATION_ERROR,
                "detail": (f"entry_type {entry_type or '(空)'!r} 不在 8 种类型内："
                           f"{'、'.join(VALID_ENTRY_TYPES)}"),
            })
            continue

        # ── 批内去重：完全相同的（正文 + 知识点集合）只建第一条 ──
        key = (normalize_content_for_dedupe(content), tuple(sorted(node_ids)))
        if key in seen:
            skipped.append({
                **row, "reason": "DUPLICATE_IN_BATCH",
                "duplicate_of_index": seen[key],
            })
            continue
        seen[key] = index

        # ── 跨资料去重（方案 49 §B6.4）：同知识点下已有同一张卡 ──
        #
        # ★★ 为什么必须有这一闸：幂等三元组第一段是 `document_id`，
        #   换一份资料必然不命中 → 同一句知识会被建成第二张卡
        #   （真库已发生 1 例：2894 手录 / 8300 上传拆解，正文逐字相同）。
        # ★ 判据限「知识点交集非空」：按机构全局判重会误杀 321 组
        #   跨课程 MOUNT 副本（那是正常业务）。
        # ★★ 只在**带资料上下文**（`document_id` 非空）时启用：这闸门治的是
        #   「上传一份新资料，把库里已有的卡又建一遍」。纯 API 直接提交
        #   （无 document_id）已有批次幂等三元组兜底，再拦会误伤
        #   重跑/补录这类合法写入（实测：E2E 用例被误拦成 created=0）。
        # ★★ 重新提交**同一批**时不能走这条闸（2026-12-06）：
        #   同一 (document, batch_ref, candidate_seq) 已存在，说明这是重放，
        #   应交给下面的幂等 upsert（它会返回 created=N 表示 upsert 了几条）。
        #   否则"跨资料判重"先命中自己，created 从 2 变 0，语义从
        #   「幂等重放」变成「重复被跳过」—— 实测打红 P4-6。
        #   而"补绑"对同一份资料本身也没有意义（块早就绑过了）。
        replay = False
        _seq_pre = str(raw.get("candidate_seq") or "").strip()
        if document_id is not None and _seq_pre:
            replay = KnowledgeEntry.objects.filter(
                org_id=org_id, document_id=document_id,
                origin_batch_ref=batch_ref, origin_candidate_seq=_seq_pre,
            ).exists()
        if node_ids and document_id is not None and not replay:
            norm_content = normalize_content_for_dedupe(content)
            dup = _find_existing_entry(
                org_id=org_id, node_ids=node_ids, norm_content=norm_content,
            )
            if dup is not None:
                bound = []
                try:
                    with transaction.atomic():
                        # ★ 只跳建卡、**不丢证据**：把本次的出处区间补绑到既有卡上，
                        #   否则新资料的原文永远进不了证据池（等于白传）。
                        bound = _bind_entry_source_spans(
                            entry=dup,
                            document_id=document_id,
                            current_revision=(
                                KnowledgeDocument.objects.filter(
                                    pk=document_id, org_id=org_id,
                                ).values_list("current_revision", flat=True).first()
                                if document_id else None
                            ),
                            section_no=raw.get("section_no"),
                            heading_path=str(raw.get("heading_path") or "")[:500],
                            org_id=org_id,
                        )
                except Exception:  # noqa: BLE001 - 补绑失败不阻断去重结论
                    logger.exception("重复卡补绑失败 entry=%s", dup.pk)
                skipped.append({
                    **row, "reason": "DUPLICATE_EXISTING",
                    "existing_entry_id": dup.pk,
                    "existing_title": (dup.title or "")[:80],
                    # ★ 2026-12-06：值是**出处区间 id**（`KnowledgeEntrySourceSpan`），
                    #   不是块 id。字段随之改名——旧名 `bound_block_ids` 会让
                    #   排障的人以为块还在参与，而块正是要退场的东西。
                    "bound_span_ids": bound,
                })
                seen[(content, tuple(sorted(node_ids)))] = index
                continue


        # ── R54/R67 幂等三元组：candidate_seq 必带，缺失即 400（不代补）──
        raw_seq = raw.get("candidate_seq")
        if raw_seq is None or str(raw_seq).strip() == "":
            failed.append({
                **row, "code": ErrorCode.COMMON_VALIDATION_ERROR,
                "detail": "candidate_seq 不能为空（幂等键三元组必需，后端不代补）",
            })
            continue
        candidate_seq = str(raw_seq).strip()
        # ── P2-A：来源块定位信息（parse 的 section_no == 资料块 seq）──
        # 只从候选取，不猜：没带就不绑（存量候选 / 纯文本导入仍可入库）。
        section_no = raw.get("section_no")
        if isinstance(section_no, str) and section_no.isdigit():
            section_no = int(section_no)
        heading_path = str(raw.get("heading_path") or "")[:500]

        # P2-A：当前文档 revision 在事务外读一次即可（绑定在事务内做）。
        current_revision: int | None = None
        if document_id is not None:
            current_revision = (
                KnowledgeDocument.objects.filter(
                    pk=document_id, org_id=org_id, deleted_at__isnull=True,
                ).values_list("current_revision", flat=True).first()
            )

        try:
            with transaction.atomic():
                # ── Q7 闸门（该知识点下有题则拒）──
                KnowledgeEntryService.assert_entry_modifiable(
                    org_id=org_id, node_ids=node_ids, action="新增条目",
                )

                # ★ R54/R67：按 (document, batch_ref, candidate_seq) 查已入库条目。
                #   命中则 upsert（改正文产新版本、只改关联不产版本），不是 skip。
                _lookup = {
                    "org_id": org_id,
                    "origin_batch_ref": batch_ref,
                    "origin_candidate_seq": (
                        int(candidate_seq) if candidate_seq.isdigit() else None
                    ),
                    # ★ 不排除软删行：部分唯一约束 uq_entry_candidate 的 condition
                    #   只看 seq 非空、不看 deleted_at，软删行仍占着唯一键。
                    #   命中软删行要认真复活，否则新 INSERT 必撞约束。
                }
                if document_id is not None:
                    _lookup["document_id"] = document_id
                # ★ 必须用 with_deleted()：OrgScopedManager 默认过滤 deleted_at，
                #   而软删行仍占 uq_entry_candidate 唯一键，不查到就会撞键。
                existing = (
                    KnowledgeEntry.objects.with_deleted().filter(**_lookup).first()
                    if candidate_seq.isdigit() else None
                )

                if existing is not None:
                    entry = _upsert_entry(
                        entry=existing,
                        content=content,
                        node_ids=node_ids,
                        org_id=org_id,
                        operator_id=operator_id,
                    )
                else:
                    # ★ 三元组在 INSERT 时一次性写入（P1-⑥ 并发必需）：
                    #   分两段写会让并发撞键时留下 origin 为空的孤儿行。
                    entry = KnowledgeEntryService.create_entry(
                        org_id=org_id,
                        content=content,
                        node_ids=node_ids,
                        title=title,
                        entry_type=entry_type,
                        # ★ 来源类型：`UPLOADED_DOC`（上传文档）。
                        #   不用 `TEACHER_INPUT`（这不是老师逐字敲的，
                        #   写错会让「知识库内容从哪来」的统计失真），
                        #   也不用 `AI_GENERATED`（那是 AI **生**内容；
                        #   这里是 AI **拆**老师已有的资料）。
                        source_type=KnowledgeSourceType.UPLOADED_DOC,
                        source_ref=source_ref,
                        created_by_id=operator_id,
                        origin_batch_ref=batch_ref,
                        origin_candidate_seq=(
                            int(candidate_seq) if candidate_seq.isdigit() else None
                        ),
                        document_id=document_id,
                        # ★ 仅当本候选确实没有知识点时才放开；有点的走原判据。
                        allow_unmatched=allow_unmatched and not node_ids,
                        course=doc_course if not node_ids else None,
                    )

                # ── P2-A：写来源出处区间 + 重算可见性（两分支都要）──
                # 在事务内：绑定失败会整条回滚，不留半条证据链。
                bound = _bind_entry_source_spans(
                    entry=entry,
                    document_id=document_id,
                    current_revision=current_revision,
                    section_no=section_no,
                    heading_path=heading_path,
                    org_id=org_id,
                )
                row["span_ids"] = bound
        except IntegrityError as exc:
            # ★★ 并发幂等竞态（P1-⑥）：两个线程都查不到 existing、都去 create，
            #   后写者撞 `uq_entry_candidate`。此时 winner 尚未提交、MVCC 不可见，
            #   无法在本事务内回查。按"幂等冲突"记入 failed 桶（不是未处理异常）——
            #   最终库里只有先写者一条，语义正确。调用方如需"后写覆盖"可重试整批。
            logger.info(
                "并发幂等冲突（已按幂等处理）index=%s batch=%s seq=%s: %s",
                index, batch_ref, candidate_seq, exc,
            )
            failed.append({
                **row, "code": "IDEMPOTENT_CONFLICT",
                "detail": "并发提交同一候选，另一请求已入库；重试即可获得 upsert 语义",
            })
            continue
        except ZfError as exc:
            # ★ 业务拒绝（Q7 / 知识点不存在 / 跨机构）是**正常路径**
            #
            # ★★ 取错误码必须读 `zf_code`，不能读 `code`：
            #   `ZfError.__init__` 把码存在 `self.zf_code`，而传给
            #   `APIException.__init__(detail=..., code=...)` 的那个 `code`
            #   是 DRF 的 **ErrorDetail code**（"invalid" 之类），
            #   它**不会**变成 `self.code`。于是 `getattr(exc, "code", "")`
            #   恒为空串——错误码就丢了，前端只能看到一句中文。
            #   （实测：Q7 拦下的那条在 failed_items 里 code 为 ""。）
            failed.append({
                **row,
                "code": str(getattr(exc, "zf_code", "")
                            or getattr(exc, "code", "") or ""),
                "detail": str(getattr(exc, "detail", "") or exc)[:300],
            })
            continue
        except Exception as exc:  # noqa: BLE001 - 意外错误也要记账
            # ★ 不记的话前端会显示「成功 19 / 失败 0」而实际少了 1 条
            logger.exception("AI 拆条入库意外失败 index=%s", index)
            failed.append({**row, "code": "UNEXPECTED",
                           "detail": f"{type(exc).__name__}: {exc}"[:300]})
            continue

        # ── 逐条审计 ──
        snapshot = KnowledgeEntryService.entry_snapshot(entry)
        snapshot["batch_ref"] = batch_ref
        snapshot["candidate_index"] = index
        snapshot["ai_task"] = TASK
        audit_log.record(
            AuditAction.KNOWLEDGE_ENTRY_IMPORT.value,
            entry,
            operator_id,
            org_id=org_id,
            before=None,
            after=snapshot,
            reason=f"AI 拆条归类入库 batch_ref={batch_ref}",
        )
        created.append({
            **row,
            "entry_id": entry.id,
            "node_ids": snapshot["node_ids"],
            "status": entry.status,
            # ★ 待匹配：入库成功但没有知识点。前端把它单独提示，不算失败。
            "needs_match": not snapshot["node_ids"],
        })

    # ── R59：更新文档提交进度（与 parse_status 正交）──
    # commit_batch_count：一次成功 commit 请求 +1（成本核算）
    # commit_entry_count：本次成功入库的候选数（upsert 也算，修正不重复计）
    if document_id is not None and created:
        KnowledgeDocument.objects.filter(pk=document_id).update(
            commit_batch_count=F("commit_batch_count") + 1,
            commit_entry_count=F("commit_entry_count") + len(created),
        )

    return {
        "batch_ref": batch_ref,
        "task": TASK,
        "requested": len(items),
        "created": len(created),
        "skipped": len(skipped),
        "failed": len(failed),
        "created_items": created,
        "skipped_items": skipped,
        "failed_items": failed,
        #: ★ 待匹配：已入库但没有任何知识点（老师可稍后自动/手动挂点）。
        "pending": [c for c in created if c.get("needs_match")],
        "pending_count": sum(1 for c in created if c.get("needs_match")),
        # ★ 精确 id 列表：调用方（含回归脚本）按它清理，**不需要**按标题前缀猜
        "created_entry_ids": [c["entry_id"] for c in created],
    }
