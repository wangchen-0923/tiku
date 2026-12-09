"""真实模型链路验收：拆条 → 引证 → 生题（2026-12-05）。

★ 目的：文档 43 第十节要求「接入真实模型后补跑一次拆条、引证、生题，
  检查 cite_states[].verify_method」。本脚本用机构级真实凭据跑一轮，
  **生成后立即物理删除 DRAFT 题**，题库与知识卡零残留。

★ 花钱边界：三段各 1 次调用；生题显式 max_cost_yuan=1.0。
  本地无凭据时直接 skip，不静默算通过。

运行：
    python scripts/verify_live_prompt_chain.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")
os.environ.setdefault("ZF_DB_HOST", "127.0.0.1")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_DB_NAME", "zhifou")
os.environ.setdefault("ZF_DB_USER", "zhifou")
os.environ.setdefault("ZF_DB_PASSWORD", "zhifou")
os.environ.setdefault("ZF_DB_ENGINE", "postgres")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django

django.setup()

from django.db import connection  # noqa: E402

from apps.ai.base import AIRequest  # noqa: E402
from apps.ai.generation import generate_questions  # noqa: E402
from apps.ai.masking import sanitize  # noqa: E402
from apps.ai.orchestrator import AIOrchestrator, CallContext  # noqa: E402
from apps.ai.prompts import scene_key  # noqa: E402
from apps.billing.credentials import resolve  # noqa: E402
from apps.common.constants import KnowledgeEntryType  # noqa: E402
from apps.knowledge.import_service import parse_document  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeEntryBlockRef,
    KnowledgeNode,
)
from apps.knowledge.services import QUOTE_FOUND, verify_quote  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402

PASS, FAIL = [], []
NODE_ID = 2644          # 尺寸公差及其计算（零件测量，12 张卡，有原文块）
ORG_ID = 1
USER_ID = 1             # admin


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'[OK]  ' if ok else '[FAIL]'} {name}"
          + (f"  —— {detail}" if detail else ""))


def main() -> int:
    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"),
          params.get("dbname") or connection.settings_dict.get("NAME"))

    cred = resolve(org_id=ORG_ID, user_id=USER_ID, provider="openai_compat")
    if cred is None:
        print("SKIP：没有可用的真实 AI 凭据（机构级/个人级均未配置）")
        return 2
    print("CRED", cred.vendor, cred.model, cred.source, cred.base_url)

    node = KnowledgeNode.objects.for_org(ORG_ID).filter(pk=NODE_ID).first()
    if node is None:
        print("SKIP：目标知识点不存在")
        return 2

    # ── 取一段真实原文块，既做拆条输入，也做引证对照 ──
    ref = (
        KnowledgeEntryBlockRef.objects
        .filter(entry__org_id=ORG_ID, entry__entry_links__node_id=NODE_ID,
                block__deleted_at__isnull=True,
                block__document__deleted_at__isnull=True)
        .select_related("block", "entry")
        .order_by("entry_id", "block__seq")
        .first()
    )
    if ref is None:
        print("SKIP：目标知识点下没有可用原文块")
        return 2
    block_text = (ref.block.text or "").strip()
    entry = ref.entry
    print("SAMPLE", entry.id, entry.entry_type, len(block_text), block_text[:60])

    # ══════════════════════════════════════════════════════
    print("\n== 1/3 拆条（parse_kb_document）==")
    text = f"# 尺寸公差\n{block_text[:1200]}"
    parsed = parse_document(
        org_id=ORG_ID,
        text=text,
        filename="live-prompt-chain.txt",
        node_hints=[NODE_ID],
        operator_id=USER_ID,
        batch_ref="live-prompt-chain-20261205",
    )
    candidates = parsed.get("candidates") or []
    print("PARSE", "candidates", len(candidates),
          "dropped", len(parsed.get("dropped") or []),
          "errors", parsed.get("errors"))
    check("拆条返回候选", bool(candidates), str(parsed.get("errors")))
    if candidates:
        c = candidates[0]
        valid = {t.value for t in KnowledgeEntryType}
        check("候选 entry_type 是后端 8 类",
              c.get("entry_type") in valid, str(c.get("entry_type")))
        check("候选不再出现旧字段 type/kp_suggestions",
              "type" not in c and "kp_suggestions" not in c,
              str(sorted(c)))
        check("候选标题不是空串（不是正文前 40 字降级）",
              bool((c.get("title") or "").strip()),
              str(c.get("title")))
        # 候选池由 parse_document 扩到「同任务节点」，不只 node_hints；
        # 断言落在「不能猜到任务外」这个真正的边界上。
        task_node_ids = set(
            KnowledgeNode.objects.for_org(ORG_ID)
            .filter(task_id=node.task_id)
            .values_list("id", flat=True)
        )
        check("suggested_node_ids 都在同任务候选内",
              set(c.get("suggested_node_ids") or []) <= task_node_ids,
              f"{c.get('suggested_node_ids')} 越界={set(c.get('suggested_node_ids') or []) - task_node_ids}")

    # ══════════════════════════════════════════════════════
    print("\n== 2/3 引证（kb_cite）==")
    kb_entry = {
        "entry_id": entry.id,
        "title": entry.title,
        "content_text": (entry.content or "")[:800],
        "source_blocks": [{"block_id": ref.block_id, "text": block_text[:800]}],
    }
    answer = block_text[:60]
    payload, mapping, fnames = sanitize(
        {"answer": answer, "kb_entries": [kb_entry]},
        org_id=ORG_ID, persist_mapping=False,
    )
    cite_res = AIOrchestrator.invoke(
        AIRequest(
            task="kb_cite",
            prompt_template_key=scene_key("kb_cite"),
            payload=payload,
            org_id=ORG_ID,
            teacher_id=USER_ID,
        ),
        ctx=CallContext(
            org_id=ORG_ID, teacher_id=USER_ID,
            business_type="live_prompt_chain", mapping=mapping,
            field_names=fnames,
        ),
    )
    print("CITE", cite_res.status, cite_res.verify_method if hasattr(cite_res, "verify_method") else "")
    check("引证调用成功", cite_res.ok, cite_res.error_message or "")
    if cite_res.ok:
        data = cite_res.restored_data(mapping) or {}
        citations = data.get("citations") or []
        check("引证返回引用", bool(citations), str(data)[:200])
        if citations:
            q = str(citations[0].get("quote") or "")
            hit = [
                b for b in kb_entry["source_blocks"]
                if verify_quote(q, b["text"]) == QUOTE_FOUND
            ]
            check("引文是原文块连续子串", bool(hit),
                  f"quote={q[:50]!r}")
            check("命中块返回 block_id",
                  citations[0].get("block_id") == ref.block_id,
                  f"got={citations[0].get('block_id')} want={ref.block_id}")

    # ══════════════════════════════════════════════════════
    print("\n== 3/3 生题（generate_question）==")
    created_ids: list[int] = []
    try:
        gen = generate_questions(
            org_id=ORG_ID, operator_id=USER_ID, node_ids=[NODE_ID],
            question_type="SINGLE_CHOICE", count=1, difficulty=3.0,
            stem_hint="围绕尺寸公差的计算出一道单选题",
            max_cost_yuan=1.0,
        )
        created = gen.get("created") or []
        created_ids = [int(x["question_id"]) for x in created
                       if x.get("question_id")]
        print("GEN", "status", gen.get("status"),
              "created", created_ids,
              "citation", gen.get("citation"),
              "failed", gen.get("failed"),
              "errors", gen.get("errors"))
        check("生题落库 1 道 DRAFT", len(created_ids) == 1,
              str(gen.get("errors"))[:200])
        if created_ids:
            q = Question._base_manager.get(pk=created_ids[0])
            src = q.source_ref or {}
            check("题目是 DRAFT", q.status == "DRAFT", q.status)
            check("引文校验方式 = quote_in_source_block",
                  src.get("citation_verify_method") == "quote_in_source_block",
                  str(src.get("citation_verify_method")))
            check("引文命中块 id 与原文块一致",
                  src.get("citation_hit_block_id") == ref.block_id,
                  f"got={src.get('citation_hit_block_id')} want={ref.block_id}")
            check("citation_state = SUPPORTED",
                  created[0].get("citation_state") == "SUPPORTED",
                  str(created[0].get("citation_state")))
    finally:
        # ★ 物理删除本次生成的 DRAFT 题；只删自己记下的 id，不按标题/时间扫。
        if created_ids:
            for q in Question._base_manager.filter(pk__in=created_ids):
                q.hard_delete()
            left = Question._base_manager.filter(pk__in=created_ids).count()
            check("生题验收后已清理（题库无残留）", left == 0, f"left={left}")

    print(f"\n{'=' * 46}\nPASS {len(PASS)} / FAIL {len(FAIL)}")
    if FAIL:
        print("失败项：")
        for name in FAIL:
            print("  -", name)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
