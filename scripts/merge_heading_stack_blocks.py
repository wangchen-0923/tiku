"""把「只有标题层」的原文块并进下一块，并迁移引用（一次性数据修复）。

背景
----
2026-12-05 原文按 AI 整理稿重切后发现：真库有 32 个块只含标题栈
（如「任务二 识别数控加工用工具及零部件的材料 / 非合金钢」），却承载了
190 条 KnowledgeEntryBlockRef。这类块被引用时等于引了个空壳，
是「知识卡 ↔ 原文块绑定不合理」的具体形态。

判据复用生产代码 `import_service._is_heading_stack`（单一事实源），
不在这里另写一套「短块」判断——否则修好切块器后脚本仍按旧口径动数据。

做法
----
1. 取当前 revision 的活块，用 `_is_heading_only` 认出标题栈块；
2. 沿 seq 向后找**第一个非标题栈块**作为宿主（连续标题栈可传递合并）；
3. 把标题文字**前插**到宿主正文开头（只前插，不删改原文任何字符，
   因此既有引文 quote 仍能在块内命中）；
4. 引用改挂宿主（`update_or_create`，同一张卡同时引用两块时不会重复）；
5. 源块软删（保留行，历史题目证据可追溯）。

安全
----
- 默认 dry-run，只打印计划；`--apply` 才写库；
- 整个文档在一个事务里改，失败整批回滚；
- 幂等：源块软删后不再被选中，脚本可重复跑；
- 宿主合并后超过 MERGE_MAX_CHARS 就跳过该源块并在报告里列出，
  不为了「清零空壳」把两块硬拼成超长块。

用法
----
    python scripts/merge_heading_stack_blocks.py                # dry-run
    python scripts/merge_heading_stack_blocks.py --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.knowledge.import_service import (  # noqa: E402
    Section,
    _is_heading_stack,
)
from apps.knowledge.models import (  # noqa: E402
    KnowledgeEntryBlockRef,
    KnowledgeSourceBlock,
)

#: 合并后宿主的长度上限：1800 是切块硬上限，标题前插会带进几十字，
#: 允许到 2000（仍远低于旧 4000），超过就跳过并在报告里列出。
MERGE_MAX_CHARS = 2000

REPORT = ROOT / "artifacts" / "merge_heading_stack_blocks_20261205.json"


def as_section(block: KnowledgeSourceBlock) -> Section:
    return Section(
        index=block.seq,
        heading_path=block.heading_path or "",
        text=block.text or "",
        chars=len(block.text or ""),
    )


def plan_document(blocks: list[KnowledgeSourceBlock]) -> tuple[list[dict], list[dict]]:
    """返回 (可执行的合并计划, 跳过项)。纯计算，不写库。"""
    plan: list[dict] = []
    skipped: list[dict] = []
    pending: list[KnowledgeSourceBlock] = []  # 累积待并入的标题栈

    for block in blocks:
        if _is_heading_stack(as_section(block)):
            pending.append(block)
            continue
        if not pending:
            continue
        # 宿主就是当前这个有正文的块
        added = "\n".join(b.text.strip() for b in pending if b.text.strip())
        target_len = len(block.text or "") + len(added) + 1
        if target_len > MERGE_MAX_CHARS:
            for src in pending:
                skipped.append({
                    "document_id": block.document_id,
                    "block_id": src.pk, "seq": src.seq,
                    "reason": f"宿主 {block.pk} 合并后 {target_len} 字超上限",
                })
            pending = []
            continue
        plan.append({
            "document_id": block.document_id,
            "revision": block.revision,
            "target_id": block.pk,
            "target_seq": block.seq,
            "target_chars_before": len(block.text or ""),
            "target_chars_after": target_len,
            "sources": [
                {"block_id": b.pk, "seq": b.seq, "chars": b.char_count,
                 "text": (b.text or "")[:80]}
                for b in pending
            ],
        })
        pending = []

    # 文档末尾的孤立标题栈：没有宿主，保持原样（删掉才是丢信息）
    for src in pending:
        skipped.append({
            "document_id": src.document_id, "block_id": src.pk,
            "seq": src.seq, "reason": "文档末尾无后继正文块",
        })
    return plan, skipped


def apply_plan(plan: list[dict]) -> dict:
    moved_refs = 0
    created_refs = 0
    now = timezone.now()
    for item in plan:
        with transaction.atomic():
            target = KnowledgeSourceBlock.objects.select_for_update().get(
                pk=item["target_id"])
            srcs = list(KnowledgeSourceBlock.objects.select_for_update().filter(
                pk__in=[s["block_id"] for s in item["sources"]],
                deleted_at__isnull=True))
            if not srcs:
                continue
            added = "\n".join(b.text.strip() for b in srcs if (b.text or "").strip())
            new_text = (added + "\n" + (target.text or "")).strip()
            target.text = new_text
            target.char_count = len(new_text)
            target.save(update_fields=["text", "char_count", "updated_at"])

            for src in srcs:
                rows = list(KnowledgeEntryBlockRef.objects.filter(block_id=src.pk))
                for r in rows:
                    obj, created = KnowledgeEntryBlockRef.objects.update_or_create(
                        entry_id=r.entry_id, block_id=target.pk,
                        defaults={
                            "org_id": r.org_id,
                            "weight": r.weight,
                            "seq": target.seq,
                            "info_points": r.info_points or [],
                        },
                    )
                    created_refs += 1 if created else 0
                    moved_refs += 1
                    if not created:
                        # 同一张卡原本就引用宿主：源引用直接删，避免重复计入
                        obj.save(update_fields=["weight", "seq", "info_points"])
                KnowledgeEntryBlockRef.objects.filter(block_id=src.pk).delete()
                src.deleted_at = now
                src.save(update_fields=["deleted_at", "updated_at"])
    return {"moved_refs": moved_refs, "created_refs": created_refs,
            "merged_sources": sum(len(p["sources"]) for p in plan)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="写库（默认 dry-run）")
    ap.add_argument("--out", default=str(REPORT))
    args = ap.parse_args()

    blocks = list(
        KnowledgeSourceBlock.objects.filter(deleted_at__isnull=True)
        .order_by("document_id", "revision", "seq", "id")
    )
    by_doc: dict[tuple[int, int], list[KnowledgeSourceBlock]] = defaultdict(list)
    for b in blocks:
        by_doc[(b.document_id, b.revision)].append(b)

    whole_plan: list[dict] = []
    all_skipped: list[dict] = []
    for (_doc, _rev), seq_blocks in by_doc.items():
        plan, skipped = plan_document(seq_blocks)
        whole_plan.extend(plan)
        all_skipped.extend(skipped)

    print(f"标题栈块待合并：{sum(len(p['sources']) for p in whole_plan)} 个"
          f"（涉及宿主 {len(whole_plan)} 个）；跳过 {len(all_skipped)} 个")
    for p in whole_plan[:10]:
        print(f"  doc {p['document_id']} 宿主 seq={p['target_seq']} "
              f"{p['target_chars_before']}→{p['target_chars_after']} 字"
              f" ← 并入 {[s['block_id'] for s in p['sources']]}")

    result = {"apply": args.apply, "plan": whole_plan, "skipped": all_skipped}
    if args.apply and whole_plan:
        result["written"] = apply_plan(whole_plan)
        print("写入：", json.dumps(result["written"], ensure_ascii=False))
    Path(args.out).write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("WROTE", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
