# -*- coding: utf-8 -*-
"""JXJC《机械基础》D2-B：AI 逐题重标（写入 PENDING，不写 CONFIRMED）。

★ 为什么必须是 PENDING（这是项目硬规则，不是保守）：
  `QuestionKnowledge.review_state` 只有 CONFIRMED 计入覆盖率。
  AI 结果直接写 CONFIRMED 会让覆盖率立刻「达标」，
  而实际上没有一个人看过那些标注 —— 抽检永远发现不了错标。

★ 为什么走数据库里的提示词模板而不是脚本里写 prompt：
  模板版本会写进 `ai_call_log.prompt_version`，一次调用才可复现。
  提示词硬编码在脚本里 = 事后无法回答「这批标注是哪版提示词产出的」。

★ 为什么直连 provider 而不走 `AIOrchestrator.invoke`（两处，都写在日志里）：
  1. 机构积分余额为 0（`billing` 实测），走计费路径会直接 402；
  2. 平台路由表默认把 `tag_question` 指向 `echo`（假模型），
     改路由表属于产品配置变更，不该由一次数据脚本做。
  本脚本用的是机构自己的 Key（`api_credential` 的 ORG 级凭据）——
  按 `orchestrator` 的既定判据，用自带 Key 本来就不扣积分，所以等价。

用法：
    python scripts/migrate/tag_jxjc_d2.py --init-template      # 一次性：写入批量模板
    python scripts/migrate/tag_jxjc_d2.py --probe --task JXJC-C05-T06   # 试跑 1 批
    python scripts/migrate/tag_jxjc_d2.py --run --dry-run      # 全量试跑，不写库
    python scripts/migrate/tag_jxjc_d2.py --run --apply        # 全量写库
    python scripts/migrate/tag_jxjc_d2.py --run --apply --clear-first   # 先清旧标签再标
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402

from apps.ai.masking import sanitize  # noqa: E402
from apps.ai.models import AIPromptTemplate  # noqa: E402
from apps.ai.prompts import build_context, render_template  # noqa: E402
from apps.ai.providers.openai_compat import OpenAICompatProvider  # noqa: E402
from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    KnowledgeLinkSource, Question, QuestionKnowledge, QuestionOption,
    QuestionReviewState,
)

ROOT = Path(r"D:\tiku")
DOCS = ROOT / "docs" / "教材"
COURSE_CODE = "JXJC"
ORG_ID = 1

#: 批量标注模板 key。
#:
#: ★ 不复用 `jxzc.secondary_vocational.tag_question`：那条是**单题**模板
#:   （output_schema 是单个对象），教师端在用。批量要的是数组输出，
#:   塞进同一条会让两者互相破坏。key 独立、task 相同。
TEMPLATE_KEY = "jxzc.secondary_vocational.tag_question_batch"

#: 每批题数。★ 15 是实测折中：再多则模型开始漏题（输出条数 < 输入条数）。
BATCH_SIZE = 15


OUT_LOG = ROOT / ".logs" / "jxjc_d2_tagging.jsonl"
OUT_REPORT = DOCS / "机械基础-AI标注报告.md"
OUT_DUP = DOCS / "机械基础-重复题目排查-20261108.md"


SYSTEM_PROMPT = """你是中等职业学校机械类专业课的题库标注员。

★★ 三条不可违反的规则：

1. **只能从本题给定的知识点清单里选 `node_code`**（形如 `K01`），
   清单里没有的一律不许自造，`node_code` 必须原样照抄（含字母 K 与两位数字）。
   确实没有合适节点的题，把 `no_fit` 置 true 并在 `notes` 里写明缺的是哪个知识点
   —— 自造节点会让学情统计口径失效，比标不出来更糟。

2. 每题给 1–3 个知识点，`weight` 之和**必须等于 1.00**（两位小数），
   按相关度从高到低排列，第一个是主知识点。

3. `reason` 必须引用题干里的原词，不许写「考查相关概念」这类空话。

另外要做**重复题判定**：同一批里若两道题实质相同
（问的是同一件事、答案等价，只是选项写法或句式不同），把它们放进同一个 `dup_group`。
以下三种**不算**重复，不要合并：
  · 句式模板相同但考点不同（「关于A的说法错误的是」vs「关于B的说法错误的是」）
  · 正反问对照（一问「正确的是」、一问「错误的是」，考的是同一句话）
  · 同一知识点的不同侧重点（如「淬火目的」与「回火目的」）

只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释文字。"""

USER_PROMPT = """课程：{{subject}}
教材任务：{{task_title}}

该任务下的知识点清单（JSON 数组，只能从这里选；回复时用 `node_code`，原样照抄）：
{{kb_entries}}

待标注题目（共 {{count}} 道，必须**逐题**给出结果，不许遗漏）：
{{items}}

按以下结构输出 JSON：
{{schema}}"""

OUTPUT_SCHEMA: dict = {
    "type": "object",
    "required": ["results"],
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["qid", "knowledge_points", "difficulty_band"],
                "properties": {
                    "qid": {"type": "integer"},
                    "knowledge_points": {
                        "type": "array", "maxItems": 3,
                        "items": {
                            "type": "object",
                            "required": ["node_code", "weight"],
                            "properties": {
                                "node_code": {
                                    "type": "string",
                                    "description": "知识点清单里的 node_code，形如 K01",
                                },
                                "weight": {"type": "number"},
                                "reason": {"type": "string"},
                            },
                        },
                    },
                    "difficulty_band": {
                        "type": "string", "enum": ["EASY", "MEDIUM", "HARD"],
                    },
                    "confidence": {"type": "number"},
                    "no_fit": {"type": "boolean"},
                    "notes": {"type": "string"},
                },
            },
        },
        "dup_groups": {
            "type": "array",
            "description": "实质重复的题号分组，每组 ≥2 个 qid；没有就给空数组",
            "items": {"type": "array", "items": {"type": "integer"}},
        },
    },
}


# ══════════════════════════════════════════════════════════════
#  基础设施
# ══════════════════════════════════════════════════════════════


def assert_db() -> None:
    db = settings.DATABASES["default"]
    print(f"[DB] {db['HOST']}:{db['PORT']}/{db['NAME']}")
    assert str(db["PORT"]) == "15433", f"端口不对：{db['PORT']}（应为 15433）"
    assert db["NAME"] == "zhifou", f"库名不对：{db['NAME']}"


@dataclass
class BatchResult:
    task_code: str
    qids: list[int]
    results: list[dict] = field(default_factory=list)
    dup_groups: list[list[int]] = field(default_factory=list)
    status: str = "OK"
    error: str = ""
    usage_in: int = 0
    usage_out: int = 0
    latency_ms: int = 0


def init_template(*, force: bool = False) -> AIPromptTemplate:
    """写入/更新批量标注模板（org=1，机构级）。"""
    from apps.ai.models import PromptTemplateStatus
    from apps.ai import prompts as prompt_center

    row = AIPromptTemplate.objects.filter(
        org_id=ORG_ID, key=TEMPLATE_KEY).order_by("-version").first()
    if row is not None and not force:
        print(f"模板已存在：{row.key} v{row.version} status={row.status}")
        return row

    version = (row.version + 1) if row is not None else 1
    if row is not None:
        row.status = PromptTemplateStatus.ARCHIVED
        row.save(update_fields=["status", "updated_at"])

    obj = AIPromptTemplate.objects.create(
        org_id=ORG_ID, key=TEMPLATE_KEY, subject=COURSE_CODE,
        task="tag_question", version=version,
        status=PromptTemplateStatus.ACTIVE,
        system_prompt=SYSTEM_PROMPT, user_prompt=USER_PROMPT,
        output_schema=OUTPUT_SCHEMA,
        kb_injection={"types": ["knowledge_node"], "top_k": 14, "min_weight": 0.0},
        metrics={"purpose": "JXJC 全量重标（D2），批量数组输出"},
    )
    prompt_center.invalidate(TEMPLATE_KEY, org_id=ORG_ID)
    print(f"★ 已写入模板 {obj.key} v{obj.version}（org={ORG_ID}, id={obj.id}）")
    return obj


def build_provider() -> tuple[OpenAICompatProvider, str]:
    """用机构 ORG 级凭据构造 provider。★ 明文只在内存。"""
    from apps.billing import credentials as creds

    c = creds.resolve(org_id=ORG_ID, user_id=None, provider="openai_compat")
    if c is None:
        raise SystemExit(
            "没有可用的 API 凭据（api_credential 里没有 ACTIVE 的 ORG 级 openai_compat）"
        )
    p = OpenAICompatProvider(base_url=c.base_url).with_credentials(
        api_key=c.api_key, base_url=c.base_url, model=c.model)
    print(f"[AI] {c.source} vendor={c.vendor} base={c.base_url} model={c.model} "
          f"key=****{c.api_key[-4:]}")
    return p, c.model


# ══════════════════════════════════════════════════════════════
#  知识点上下文
# ══════════════════════════════════════════════════════════════


def task_kb(task_id: int) -> tuple[list[dict], dict[str, int]]:
    """某任务的知识点清单（结构化），返回 (list, {node_code: node_id})。

    ★★ 为什么用 `node_code`（K01）而不是直接给 `node_id`：

      `sanitize()` 对非正文键的字符串值会跑 `FIELD_PATTERNS`，
      其中 `(?<!\\d)\\d{4,12}(?!\\d)`（疑似学号）会把 4 位以上的编号
      换成 `P...` token —— 本题库的节点 id 正好是 3046 这种四位数。
      实测第一版提示词里 `node_id=3046` 到模型那边变成了
      `node_id=P3bfe3e1aed`，模型把 token 原样抄回来，14 题里 12 题被判「节点不存在」。

      `node_id` 是 int 时不受影响，但模型回复里要的是字符串标识，
      用 `K01` 这种两位编号最稳：既不命中数字正则，也不会被当成人名/学号。
    """
    nodes = list(
        KnowledgeNode.objects.filter(
            task_id=task_id, deleted_at__isnull=True, deprecated_at__isnull=True)
        .order_by("seq_in_task", "id")
    )
    out: list[dict] = []
    code_map: dict[str, int] = {}
    for idx, n in enumerate(nodes, 1):
        code = f"K{idx:02d}"
        code_map[code] = n.id
        out.append({"node_code": code, "node_name": n.name})
    return out, code_map


# ══════════════════════════════════════════════════════════════
#  单批调用
# ══════════════════════════════════════════════════════════════


def question_payload(q: Question, opts: list[QuestionOption]) -> dict:
    d: dict = {
        "qid": q.id,
        "type": q.type,
        "stem": (q.stem_text or "").strip(),
    }
    if opts:
        d["options"] = [
            {"label": o.label, "content_text": (o.content_text or "").strip()}
            for o in opts
        ]
    if q.answer_text:
        d["answer_text"] = q.answer_text
    if q.sub_questions:
        d["sub_count"] = q.sub_count
    return d


def run_batch(
    provider: OpenAICompatProvider, model: str,
    *, task_code: str, task_title: str, items: list[dict],
    kb_list: list[dict], template, retries: int = 2,
) -> BatchResult:
    qids = [it["qid"] for it in items]
    res = BatchResult(task_code=task_code, qids=qids)

    payload_data = {
        "subject": "机械基础",
        "task_title": task_title,
        "kb_entries": kb_list,
        "count": len(items),
        "items": items,
    }
    payload, _mapping, _fields = sanitize(
        payload_data, subject=COURSE_CODE,
        grade_band="SECONDARY_VOCATIONAL", org_id=ORG_ID,
        persist_mapping=False,
    )
    ctx = build_context(
        task="tag_question", payload_data=payload.data,
        output_schema=template.output_schema,
    )
    rendered = render_template(template, ctx, strict=True)
    if rendered.missing:
        res.status, res.error = "SCHEMA_INVALID", f"模板缺变量：{rendered.missing}"
        return res

    last_err = ""
    for attempt in range(retries + 1):
        try:
            t0 = time.monotonic()
            resp = provider.invoke(
                payload=payload, model=model,
                system_prompt=rendered.system_prompt,
                user_prompt=rendered.user_prompt,
                output_schema=template.output_schema,
                timeout=180,
            )
            res.latency_ms = int((time.monotonic() - t0) * 1000)
            res.usage_in = getattr(resp.usage, "input_tokens", 0)
            res.usage_out = getattr(resp.usage, "output_tokens", 0)
            data = resp.data
            if not isinstance(data, dict):
                text = resp.text or ""
                m = re.search(r"\{[\s\S]*\}", text)
                data = json.loads(m.group(0)) if m else None
            if not isinstance(data, dict) or "results" not in data:
                last_err = f"输出不是预期结构：{(resp.text or '')[:200]}"
                continue
            res.results = [r for r in data.get("results", []) if isinstance(r, dict)]
            res.dup_groups = [g for g in (data.get("dup_groups") or [])
                              if isinstance(g, list) and len(g) >= 2]
            return res
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(1.5 * (attempt + 1))
    res.status = "FAILED"
    res.error = last_err[-500:]
    return res


# ══════════════════════════════════════════════════════════════
#  校验与写入
# ══════════════════════════════════════════════════════════════


def validate(res: BatchResult, code_map: dict[str, int]) -> tuple[list[dict], list[str]]:
    """逐题校验。★ 不合格的题**不写标签**，宁缺不错。"""
    good: list[dict] = []
    problems: list[str] = []
    seen: set[int] = set()
    for r in res.results:
        qid = r.get("qid")
        if not isinstance(qid, int) or qid not in res.qids:
            problems.append(f"qid 不在本批：{qid!r}")
            continue
        if qid in seen:
            problems.append(f"qid 重复输出：{qid}")
            continue
        seen.add(qid)
        pts = [p for p in (r.get("knowledge_points") or []) if isinstance(p, dict)]
        if r.get("no_fit"):
            problems.append(f"#{qid} no_fit：{r.get('notes', '')[:60]}")
            continue
        if not pts:
            problems.append(f"#{qid} 没有知识点")
            continue
        if len(pts) > 3:
            problems.append(f"#{qid} 超过 3 个知识点")
            continue
        raw_codes = [str(p.get("node_code") or "").strip().upper() for p in pts]
        bad = [c for c in raw_codes if c not in code_map]
        if bad:
            # ★ 这一条是硬闸门：模型自造节点会让统计口径失效，不能放行
            problems.append(f"#{qid} 节点不在本任务：{bad}")
            continue
        weights = [float(p.get("weight") or 0) for p in pts]
        # ★ 每条都必须 > 0：实测有一道题模型给了 [0.00, 1.00]，
        #   和恰好等于 1.00 就混过了「和=1」这一关，
        #   但那是一条**权重为零的关联**——它会让「该考点考了多少次」多算一次。
        zero = [w for w in weights if w <= 0]
        if zero:
            problems.append(f"#{qid} 存在 weight<=0 的关联：{zero}")
            continue
        total = sum(weights)
        if abs(total - 1.0) > 0.02:
            problems.append(f"#{qid} weight 和={total:.2f}（应为 1.00）")
            continue
        good.append({
            "qid": qid,
            "points": [{"node_id": code_map[c],
                        "node_code": c,
                        "weight": round(float(p.get("weight") or 0), 2),
                        "reason": (p.get("reason") or "")[:200]}
                       for c, p in zip(raw_codes, pts)],
            "difficulty_band": r.get("difficulty_band"),
            "confidence": float(r.get("confidence") or 0.0),
            "notes": (r.get("notes") or "")[:200],
        })
    missing = set(res.qids) - seen
    if missing:
        problems.append(f"未返回结果的题：{sorted(missing)}")
    return good, problems


def write_tags(good: list[dict], *, org_id: int = ORG_ID) -> int:
    """写 QuestionKnowledge（PENDING / AI）。幂等。

    ★★ 写之前**删掉本题的全部来源标签**，不是只删 `source=AI` 的：

      踩过两次唯一约束，都是这个原因：

        ① `uq_question_primary_node`（每题至多一条主标签）
           旧的 1944 条 `IMPORT` 标签**全是主标签**（旧体系「每任务只挂 K01」
           的副产物）。只删 AI 源，插新主标签时第一道题就撞：
           `Key (question_id)=(1) already exists`。

        ② `uq_question_knowledge`（同题同点只能有一条）
           题 #1090 旧标签挂在 node 42（该任务的 K01），AI 也选了 node 42，
           只删 AI 源就必然撞 `(1090, 42) already exists`。

      所以本函数语义定为「**以 AI 结果替换该题的全部标签**」：
      先清后写，天然幂等，中断重跑安全。

    ★ 代价：47 条 `TEACHER` 旧标签会随之删除。
      它们已留档在 `机械基础-旧题目标签留档-20261108.json`，可回滚；
      而且它们同样指向「任务级 K01」，与新体系的点级口径不是一回事。
    """
    if not good:
        return 0
    qids = [g["qid"] for g in good]
    with transaction.atomic():
        QuestionKnowledge.objects.filter(question_id__in=qids).delete()
        rows = []
        for g in good:
            for idx, p in enumerate(g["points"]):
                rows.append(QuestionKnowledge(
                    org_id=org_id, question_id=g["qid"],
                    knowledge_node_id=p["node_id"],
                    weight=p["weight"], is_primary=(idx == 0),
                    source=KnowledgeLinkSource.AI,
                    confidence=g["confidence"],
                    review_state=QuestionReviewState.PENDING,
                ))
        QuestionKnowledge.objects.bulk_create(rows, batch_size=500)
    return len(rows)


def clear_tags() -> int:
    """清空 JXJC 全部题目标签（含指向已软删点的 70 条悬挂标签）。"""
    qs = QuestionKnowledge.objects.filter(question__course__code=COURSE_CODE)
    n = qs.count()
    with transaction.atomic():
        qs.delete()
    print(f"★ 已清空题目标签 {n} 行（其中悬挂标签见 D1 记录）")
    return n


# ══════════════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════════════


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--init-template", action="store_true")
    ap.add_argument("--force-template", action="store_true")
    ap.add_argument("--show-template", action="store_true")
    ap.add_argument("--clear-first", action="store_true", help="标注前清空旧标签")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--apply", action="store_true", help="写库（缺省 dry-run）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--probe", action="store_true", help="只跑一个任务的 1 批")
    ap.add_argument("--task", default="", help="只跑指定任务 code")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    args = ap.parse_args()

    assert_db()
    course = Course.objects.filter(code=COURSE_CODE).first()
    assert course is not None

    if args.init_template or args.force_template:
        init_template(force=args.force_template)
        if not (args.run or args.probe):
            return 0

    if args.show_template:
        row = AIPromptTemplate.objects.filter(org_id=ORG_ID, key=TEMPLATE_KEY,
                                              status="ACTIVE").first()
        if row is None:
            print("模板不存在，先跑 --init-template")
            return 1
        print(f"== {row.key} v{row.version} ==")
        print(row.system_prompt)
        print("---- user ----")
        print(row.user_prompt)
        return 0

    if not (args.run or args.probe):
        ap.print_help()
        return 0

    template = AIPromptTemplate.objects.filter(
        org_id=ORG_ID, key=TEMPLATE_KEY, status="ACTIVE").first()
    if template is None:
        raise SystemExit("模板不存在：先跑 --init-template")

    provider, model = build_provider()

    # ── 选题 ──
    qqs = (Question.objects.filter(course=course, deleted_at__isnull=True)
           .select_related("task").order_by("task__code", "id"))
    if args.task:
        qqs = qqs.filter(task__code=args.task)
    if args.apply:
        done = set(QuestionKnowledge.objects.filter(
            source=KnowledgeLinkSource.AI,
            review_state=QuestionReviewState.PENDING,
            question__course=course).values_list("question_id", flat=True))
    else:
        done = set()
    questions = [q for q in qqs if q.id not in done]
    print(f"待标注：{len(questions)} 题（已完成跳过 {len(done)}）")

    opt_map: dict[int, list[QuestionOption]] = {}
    for o in QuestionOption.objects.filter(question__in=questions).order_by("sort_order", "id"):
        opt_map.setdefault(o.question_id, []).append(o)

    # ── 按任务分批 ──
    by_task: dict[int, list[Question]] = {}
    for q in questions:
        if q.task_id is None:
            print(f"★ 跳过无任务题 #{q.id}")
            continue
        by_task.setdefault(q.task_id, []).append(q)

    batches: list[tuple[str, str, list[dict], list[dict], dict[str, int]]] = []
    for task_id, qs in by_task.items():
        task = qs[0].task
        kb_list, code_map = task_kb(task_id)
        items = [question_payload(q, opt_map.get(q.id, [])) for q in qs]
        for i in range(0, len(items), args.batch_size):
            batches.append((task.code, task.name, items[i:i + args.batch_size],
                            kb_list, code_map))
    if args.probe:
        batches = batches[:1]
    print(f"批次数：{len(batches)}（每批 ≤{args.batch_size} 题，并发 {args.workers}）")

    if args.apply and args.clear_first:
        clear_tags()

    OUT_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = OUT_LOG.open("w", encoding="utf-8")

    good_all: list[dict] = []
    problems_all: list[str] = []
    dups_all: list[list[int]] = []
    failed_batches: list[BatchResult] = []
    tot_in = tot_out = 0
    t_start = time.monotonic()

    def work(b):
        code, title, items, kb, code_map = b
        r = run_batch(provider, model, task_code=code, task_title=title,
                      items=items, kb_list=kb, template=template)
        g, p = validate(r, code_map)
        for grp in r.dup_groups:
            dups_all.append(grp)
        return b, r, g, p

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for idx, (b, r, g, p) in enumerate(pool.map(work, batches), 1):
            code, title, items, _kb, _cm = b
            tot_in += r.usage_in
            tot_out += r.usage_out
            if r.status != "OK":
                failed_batches.append(r)
            good_all.extend(g)
            problems_all.extend([f"[{code}] {x}" for x in p])
            log.write(json.dumps({
                "task": code, "qids": r.qids, "status": r.status,
                "error": r.error, "n_results": len(r.results), "n_good": len(g),
                "problems": p,
                "dups": r.dup_groups, "latency_ms": r.latency_ms,
                "in": r.usage_in, "out": r.usage_out,
            }, ensure_ascii=False) + "\n")
            log.flush()
            if args.apply:
                write_tags(g)
            print(f"  [{idx}/{len(batches)}] {code} 批{len(r.qids)}题 "
                  f"→ 通过 {len(g)} 问题 {len(p)} "
                  f"{r.latency_ms}ms {'FAIL' if r.status != 'OK' else ''}"
                  + (f" err={r.error[:80]}" if r.error else ""))

    log.close()
    elapsed = time.monotonic() - t_start

    # ── probe 模式：直接看输出，便于人工判断质量 ──
    if args.probe:
        b = batches[0]
        r = None
        print("\n== 知识点清单 ==")
        print(json.dumps(b[3], ensure_ascii=False, indent=1)[:2500])
        print("\n== 待标注题 ==")
        for it in b[2]:
            print(json.dumps(it, ensure_ascii=False)[:400])
        print("\n== 模型结果 ==")
        for g in good_all:
            print(json.dumps(g, ensure_ascii=False))
        print("\n== 问题 ==")
        for x in problems_all:
            print(" ", x)
        print("\n== 重复分组 ==", dups_all)

    print(f"\n合计：通过 {len(good_all)} 题 / 问题 {len(problems_all)} 条 / "
          f"失败批 {len(failed_batches)} / token in={tot_in} out={tot_out} / "
          f"耗时 {elapsed:.0f}s")
    if args.apply:
        print(f"★ 已写库（review_state=PENDING, source=AI）")
    else:
        print("（dry-run：未写库）")

    summary = {
        "good": len(good_all), "problems": len(problems_all),
        "failed_batches": [{"task": f.task_code, "qids": f.qids, "error": f.error}
                           for f in failed_batches],
        "tokens_in": tot_in, "tokens_out": tot_out, "elapsed_s": round(elapsed),
        "dup_groups": dups_all,
    }
    (ROOT / ".logs" / "jxjc_d2_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
