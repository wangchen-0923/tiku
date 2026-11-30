"""验收：解析链路（G3 · X-INGEST-EXPLAIN-CHAIN）。

    <py3.12> scripts/verify_ingest_explain_pipeline.py

**真库 + 假 provider**：不打真模型（不花钱、可重复），但链路是真的
（`start_batch` → `IngestItem` → `apply_batch` 全走生产代码）。

★★ 为什么必须验这条链路（2026-11-02 · G3）：
   修前 explain 只在 `apply_batch` 里跑，条件是
   `explain_missing and "explain" in ai_scope and not raw.explanation`。
   所以「勾了生成解析，识别后题里没有解析」是**设计使然**，
   而老师在页面上的理解是「我勾了它却没做」。
   现在：识别阶段生成 → 入库只兜底。这个脚本守的就是这个顺序。

判据：
  X01 识别阶段（判据 1）：勾 explain 上传 → `IngestItem.explanation` 非空
  X02 同时给答案（判据 4）：答案空 → AI 答案写进 `answer` 且标来源 AI
  X03 已有答案逐字不改（判据 5）：只多解析，答案一个字节都不动
  X04 入库不再调 explain（判据 2）：mock 调用计数为 0
  X05 入库兜底可见：`parse_log.apply.explain_fallback` 说明补了几道
  X06 依据不足（判据 3）：`insufficient_evidence` → 有可读告警、不计入已生成
  X07 矛盾拦截（判据 7）：解析说选 B、答案是 A → 两条都不写
  X08 来源可查（判据 6）：采纳后 `answer_source=AI`、`ai_applied` 有留痕
  X09 结构：唯一生成入口（`explain_text` 存在且 `generate_explanation` 调它）
  X10 前端：新增两档解析告警有人话文案
"""

from __future__ import annotations

import io
import json
import os
import sys

ROOT = r"D:\tiku"
sys.path.insert(0, ROOT + r"\server")
sys.path.insert(0, ROOT + r"\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"
os.environ.pop("ZF_DB_ENGINE", None)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from apps.ai.providers import (  # noqa: E402
    AIProvider,
    ProviderResponse,
    TokenUsage,
    register,
)
from apps.accounts.models import User  # noqa: E402
from apps.ingest import ai_rewrite, pipeline  # noqa: E402
from apps.ingest import ai_job  # noqa: E402
from apps.ingest.models import (  # noqa: E402
    IngestBatch,
    IngestItem,
    IngestItemStatus,
)
from apps.knowledge.models import KnowledgeNode, Task  # noqa: E402

FAILS: list[str] = []
PASSED = 0
TAG = "G3EXPL"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


class ScriptedProvider(AIProvider):
    """按队列返回预设 JSON；队列空时返回一条保守的成功结果。"""

    name = "fake_explain"

    def __init__(self):
        self.queue: list[dict] = []
        self.calls = 0

    def _invoke(self, *, model, system_prompt, user_prompt, images,
                output_schema, timeout, **kw) -> ProviderResponse:
        self.calls += 1
        data = self.queue.pop(0) if self.queue else {
            "explanation": "备用解析。", "answer": "A", "confidence": 0.9,
            "insufficient_evidence": False, "citations": [],
        }
        return ProviderResponse(
            text=json.dumps(data, ensure_ascii=False), data=data,
            usage=TokenUsage(input_tokens=10, output_tokens=10),
        )


fake = ScriptedProvider()
register(fake)
os.environ["ZF_AI_ROUTES"] = json.dumps({
    "gen_explanation": [{"provider": "fake_explain", "model": "fake-1"}],
})

ORG = 1


def make_xlsx(rows: list[list[str]]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def cleanup(batch_ids: list[int]) -> None:
    """按精确 id 清理（不按名字找既有实体）。"""
    if not batch_ids:
        return
    IngestItem._base_manager.filter(batch_id__in=batch_ids).delete()
    IngestBatch._base_manager.filter(id__in=batch_ids).delete()


def main() -> int:
    teacher = User._base_manager.filter(org_id=ORG).order_by("id").first()
    task = Task.objects.for_org(ORG).order_by("id").first()
    node = KnowledgeNode.objects.for_org(ORG).filter(task_id=task.id).first()
    print(f"账号={teacher.username} org={ORG} task={task.id} node={node.id}\n")

    batches: list[int] = []
    made_ids: list[int] = []

    # ★★ 异常也要清理：上一轮在 X04 抛了 TypeError，三条题就留在活库里，
    #   下一轮全部「题干重复」。`atexit` 让断言失败时也能收干净
    #   （按**精确 id** 删，不按名字扫）。
    import atexit

    from apps.questionbank.models import Question

    def _cleanup_all() -> None:
        cleanup(batches)
        if made_ids:
            Question._base_manager.filter(id__in=made_ids).delete()

    atexit.register(_cleanup_all)

    # ══════════════════════════════════════════════════════════
    print("【X01-X05 · 识别阶段生成 + 入库只兜底】")
    # ══════════════════════════════════════════════════════════
    # ★★ 题干带本次运行的随机后缀：判重是 `create_question` 的真实行为，
#   而这份脚本会反复跑。上一轮跑失败时没走到清理，三条题留在库里，
#   下一轮就全部「题干重复」而 created=0 —— 看起来像功能坏了。
    import time

    tok = f"{int(time.time()) % 1000000:06d}"
    xlsx = make_xlsx([
        ["题干", "选项", "答案", "解析"],
        [f"公差配合中，间隙配合的特征是？[{tok}-1]",
         "A. 孔大于轴 B. 轴大于孔 C. 孔轴相等 D. 无要求", "", ""],
        [f"基本偏差代号 h 表示的是？[{tok}-2]",
         "A. 上偏差 B. 下偏差 C. 基准轴 D. 基准孔", "C", ""],
        [f"表面粗糙度 Ra 越小表示？[{tok}-3]",
         "A. 越光滑 B. 越粗糙 C. 无关 D. 视材料而定", "", ""],
    ])
    fake.queue = [
        {"explanation": "间隙配合是孔的实际尺寸大于轴。故选 A。",
         "answer": "A", "confidence": 0.92, "insufficient_evidence": False,
         "key_points": ["配合类型"], "citations": []},
        {"explanation": "h 是基准轴的基本偏差代号。故选 C。",
         "answer": "C", "confidence": 0.90, "insufficient_evidence": False,
         "key_points": ["基本偏差"], "citations": []},
        {"explanation": "Ra 越小表面越光滑。故选 A。",
         "answer": "A", "confidence": 0.88, "insufficient_evidence": False,
         "key_points": ["表面粗糙度"], "citations": []},
    ]
    res = pipeline.start_batch(
        org_id=ORG, user=teacher, filename=f"{TAG}.xlsx", data=xlsx,
        ai_scope=["explain"])
    bid = res["batch_id"]
    batches.append(bid)
    # ★★ G4 之后 AI 在**后台线程**里跑：`start_batch` 返回时答案与解析
    #   通常还没写。这里必须等它收尾，否则断的是「投递那一刻的快照」。
    #   `drain()` 是等待，不是「改回同步」—— HTTP 路径里没有任何人调它。
    assert ai_job.drain(), "后台 AI 任务没有在超时内收尾"
    items = list(IngestItem.objects.filter(batch_id=bid).order_by("seq"))
    check("切出 3 道题", len(items) == 3, str(len(items)))

    raw0 = items[0].raw_segment or {}
    check("X01 识别阶段就生成了解析（无需入库）",
          bool((raw0.get("explanation") or "").strip()),
          str(raw0.get("explanation"))[:60])
    check("X01 解析来源标成 AI",
          raw0.get("explanation_source") == "AI",
          str(raw0.get("explanation_source")))
    check("X02 空答案 → 填了 AI 答案",
          (raw0.get("answer") or {}).get("value") == "A",
          str(raw0.get("answer")))
    check("X02 答案来源标成 AI", raw0.get("answer_source") == "AI",
          str(raw0.get("answer_source")))
    check("X02 带「AI 建议了答案」告警",
          any(str(w).startswith("AI_SUGGESTED_ANSWER")
              for w in (raw0.get("warnings") or [])),
          str(raw0.get("warnings")))

    raw1 = items[1].raw_segment or {}
    check("X03 已有答案逐字不改（仍是 C）",
          str(raw1.get("answer_raw") or "") == "C",
          str(raw1.get("answer_raw")))
    check("X03 没有把 AI 的答案写进 answer",
          (raw1.get("answer") or {}).get("value") == "C",
          str(raw1.get("answer")))
    check("X03 建议里标了「已有答案，未覆盖」",
          ((raw1.get("ai_suggestions") or {}).get("answer") or {})
          .get("blocked") == "已有答案，未覆盖",
          str((raw1.get("ai_suggestions") or {}).get("answer")))
    check("X03 解析仍然生成了",
          bool((raw1.get("explanation") or "").strip()),
          str(raw1.get("explanation"))[:40])

    log = (IngestBatch.objects.get(pk=bid).parse_log or {})
    check("X05 识别阶段的 explain 统计写进 parse_log",
          ((log.get("ai") or {}).get("explain") or {}).get("done") == 3,
          str((log.get("ai") or {}).get("explain")))

    # ── 入库：mock 计数必须为 0 ──
    for it in items:
        raw = dict(it.raw_segment or {})
        raw["node_id"] = node.id
        raw["difficulty"] = 3
        it.raw_segment = raw
        it.status = IngestItemStatus.CONFIRMED
        it.save(update_fields=["raw_segment", "status"])
    before_calls = fake.calls
    out = pipeline.apply_batch(
        org_id=ORG, user=teacher, batch_id=bid, explain_missing=True)
    after_calls = fake.calls
    check("X04 入库时**没有**再调 explain（计数 0）",
          after_calls - before_calls == 0,
          f"多调了 {after_calls - before_calls} 次")
    check("X04 入库成功 3 道", out.get("created") == 3,
          f"created={out.get('created')} failed={out.get('failed_items')} "
          f"skipped={out.get('skipped_items')}")
    fb = ((IngestBatch.objects.get(pk=bid).parse_log or {})
          .get("apply", {}).get("explain_fallback") or {})
    check("X05 兜底记录说「无需兜底」",
          fb.get("attempted") == 0, str(fb))

    # ══════════════════════════════════════════════════════════
    print("\n【X06 · 依据不足：有告警、不计入已生成】")
    # ══════════════════════════════════════════════════════════
    fake.queue = [
        {"explanation": "依据不足，无法确定。", "answer": "",
         "confidence": 0.4, "insufficient_evidence": True, "citations": []},
        {"explanation": "依据不足，无法确定。", "answer": "",
         "confidence": 0.4, "insufficient_evidence": True, "citations": []},
        {"explanation": "依据不足，无法确定。", "answer": "",
         "confidence": 0.4, "insufficient_evidence": True, "citations": []},
    ]
    res2 = pipeline.start_batch(
        org_id=ORG, user=teacher, filename=f"{TAG}-nokb.xlsx", data=xlsx,
        ai_scope=["explain"])
    bid2 = res2["batch_id"]
    batches.append(bid2)
    assert ai_job.drain(), "后台 AI 任务（X06）没有在超时内收尾"
    its2 = list(IngestItem.objects.filter(batch_id=bid2).order_by("seq"))
    r2 = its2[0].raw_segment or {}
    check("X06 没有写入解析", not (r2.get("explanation") or "").strip(),
          str(r2.get("explanation"))[:40])
    check("X06 有可读告警（AI_EXPLAIN_NO_KB）",
          any(str(w).startswith("AI_EXPLAIN_NO_KB")
              for w in (r2.get("warnings") or [])),
          str(r2.get("warnings")))
    meta2 = ((IngestBatch.objects.get(pk=bid2).parse_log or {})
             .get("ai", {}).get("explain") or {})
    check("X06 不计入「已生成」（done=0）", meta2.get("done") == 0, str(meta2))
    check("X06 失败按码分档", (meta2.get("codes") or {}).get(
        ai_rewrite.CODE_NO_KB) == 3, str(meta2.get("codes")))

    # ══════════════════════════════════════════════════════════
    print("\n【X07 · 答案与解析矛盾 → 两条都不写】")
    # ══════════════════════════════════════════════════════════
    its2[0].delete()
    it_one = IngestItem.objects.filter(batch_id=bid2).order_by("seq").first()
    raw_one = dict(it_one.raw_segment or {})
    raw_one.update({"stem_text": f"下列哪项是基准孔的基本偏差代号？[{tok}-4]",
                    "options": [{"label": "A", "content_text": "h"},
                                {"label": "B", "content_text": "H"}],
                    "answer_raw": "B", "answer": {"value": "B"},
                    "qtype": "SINGLE_CHOICE", "explanation": "",
                    "warnings": []})
    it_one.raw_segment = raw_one
    it_one.save(update_fields=["raw_segment"])
    fake.queue = [
        {"explanation": "基准轴用 h 表示，故选 A。", "answer": "A",
         "confidence": 0.9, "insufficient_evidence": False, "citations": []},
    ]
    r7 = ai_rewrite.generate_explanation_for_item(
        org_id=ORG, teacher_id=teacher.id, item=it_one)
    check("X07 返回矛盾码",
          r7.get("code") == ai_rewrite.CODE_EXPLAIN_CONTRADICTS, str(r7))
    r7raw = IngestItem.objects.get(pk=it_one.id).raw_segment or {}
    check("X07 解析没写进去", not (r7raw.get("explanation") or "").strip(),
          str(r7raw.get("explanation"))[:40])
    check("X07 答案仍是 B", str(r7raw.get("answer_raw") or "") == "B",
          str(r7raw.get("answer_raw")))

    # ══════════════════════════════════════════════════════════
    print("\n【X08 · 采纳后来源可查】")
    # ══════════════════════════════════════════════════════════
    it_one.refresh_from_db()
    fake.queue = [
        {"explanation": "基准孔的基本偏差代号是 H，故选 B。", "answer": "B",
         "confidence": 0.93, "insufficient_evidence": False, "citations": []},
    ]
    r8 = ai_rewrite.generate_explanation_for_item(
        org_id=ORG, teacher_id=teacher.id, item=it_one)
    check("X08 这次生成成功", r8.get("ok") is True, str(r8))
    it_one.refresh_from_db()
    check("X08 解析已落到 raw_segment",
          bool(((it_one.raw_segment or {}).get("explanation") or "").strip()),
          str((it_one.raw_segment or {}).get("explanation"))[:40])
    applied = ai_rewrite.apply_suggestion(
        item=it_one, kind="explanation",
        text=(it_one.raw_segment or {}).get("explanation") or "",
        user=teacher, source_ref={"kb_entry_ids": []})
    check("X08 采纳成功", applied.get("ok") is True, str(applied))
    it_one.refresh_from_db()
    ledger = (it_one.raw_segment or {}).get("ai_applied") or {}
    check("X08 `ai_applied` 有留痕", "explanation" in ledger, str(list(ledger)))
    check("X08 采纳后状态标 EDITED",
          it_one.status == IngestItemStatus.EDITED, str(it_one.status))

    # ══════════════════════════════════════════════════════════
    print("\n【X09 · 结构：唯一生成入口】")
    # ══════════════════════════════════════════════════════════
    from apps.questionbank import explain_service

    check("`explain_text` 存在", hasattr(explain_service, "explain_text"))
    src = (ROOT + r"\server\apps\questionbank\explain_service.py")
    with open(src, encoding="utf-8") as f:
        esrc = f.read()
    check("`generate_explanation` 内部调用 `explain_text`",
          "base = explain_text(" in esrc)
    check("`OUTPUT_SCHEMA` 里有 answer 字段",
          '"answer": {' in esrc)
    with open(ROOT + r"\server\apps\ingest\ai_rewrite.py",
              encoding="utf-8") as f:
        rsrc = f.read()
    check("`ai_rewrite` 的 CREATE 分支改调同一入口",
          "return generate_explanation_for_item(" in rsrc)
    check("`ai_rewrite` 不再自己声明 explain 的 output_schema",
          "EXPLAIN_SCHEMA" not in rsrc)

    print("\n【X10 · 前端：新增两档告警有人话】")
    with open(ROOT + r"\web\src\constants\ingestWarnings.ts",
              encoding="utf-8") as f:
        wsrc = f.read()
    for code in ("AI_EXPLAIN_LOW_CONFIDENCE", "AI_EXPLAIN_CONTRADICTS_ANSWER"):
        check(f"`{code}` 有中文文案", code in wsrc)

    # ── 清理（按精确 id） ──
    made = [c.get("question_id") for c in (out.get("created_items") or [])
            if c.get("question_id")]
    made_ids.extend(made)
    cleanup(batches)
    if made:
        Question._base_manager.filter(id__in=made).delete()

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("\n失败清单：")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
