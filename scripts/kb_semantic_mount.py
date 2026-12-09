# -*- coding: utf-8 -*-
"""批量语义回挂：把规则判不了的卡片交给 AI，证据可反查才落库。

    python scripts/kb_semantic_mount.py --course JXJC            # 只跑，不写
    python scripts/kb_semantic_mount.py --course JXJC --apply    # 写库

判据（方案 49 §B3.1）：
  · 限域：候选块必须与卡片所属知识点**同任务**；
  · 证据反查：AI 给的 `evidence` 必须在候选块里逐字命中，否则该条不写；
  · 只写 SUPPORT（PARTIAL/NONE 只登记）；
  · 整条失败不影响其余（逐条独立，不做整批回滚）—— 与 `commit_candidates` 同一取舍。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeDocument, KnowledgeEntry, KnowledgeEntryBlockRef,
    KnowledgeEntryNode, KnowledgeSourceBlock, Task,
)
from apps.knowledge.semantic_mount import mount_entries  # noqa: E402

OUT = ROOT / "tmp" / "rebuild"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True, choices=["JXJC", "LJCL"])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help=">0 时只跑前 N 条（调试用）")
    args = ap.parse_args()

    crs = Course.objects.filter(code=args.course, org_id=1).exclude(
        status="ARCHIVED").order_by("id").first()
    doc = KnowledgeDocument.objects.filter(
        course=crs, deleted_at__isnull=True).order_by("-id").first()
    payload = json.loads((OUT / f"{args.course}-重建块.json").read_text(encoding="utf-8"))
    pblocks = {b["seq"]: b for b in payload["blocks"]}

    tasks = list(
        Task.objects.filter(course=crs, deleted_at__isnull=True)
        .select_related("chapter").order_by("chapter__seq", "seq"))
    key2tid = {(t.chapter.seq, t.seq): t.pk for t in tasks}
    tid2blocks: dict[int, list[dict]] = defaultdict(list)
    for seq, b in pblocks.items():
        tid = key2tid.get((b["project_seq"], b["task_seq"]))
        if tid:
            tid2blocks[tid].append(b)

    db_blocks = {
        b.seq: b for b in KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True)
    }

    entry_tasks: dict[int, set[int]] = defaultdict(set)
    for eid, tid in KnowledgeEntryNode.objects.filter(
        entry__course=crs, entry__deleted_at__isnull=True,
        node__task_id__isnull=False,
    ).values_list("entry_id", "node__task_id"):
        entry_tasks[eid].add(tid)

    bound = {
        r["entry_id"] for r in KnowledgeEntryBlockRef.objects.filter(
            block__document=doc, block__revision=doc.current_revision,
        ).values("entry_id")
    }

    items = []
    for e in KnowledgeEntry.objects.filter(course=crs, deleted_at__isnull=True).values(
            "id", "title", "content"):
        if e["id"] in bound:
            continue
        wanted = entry_tasks.get(e["id"]) or set()
        cands = [b for t in wanted for b in tid2blocks.get(t, [])]
        if not cands:
            continue
        # 候选按「卡片正文前 120 字」的 bigram 覆盖率降序，取前 8（送模型上限）
        def score(b):
            from apps.knowledge.services import _norm_for_quote_match
            probe = _norm_for_quote_match((e["content"] or "")[:120] or e["title"])
            nb = _norm_for_quote_match(b["text"])
            if not probe or not nb:
                return 0.0
            bg = {probe[i:i + 2] for i in range(len(probe) - 1)}
            bb = {nb[i:i + 2] for i in range(len(nb) - 1)}
            return len(bg & bb) / max(len(bg), 1)

        ordered = sorted(cands, key=score, reverse=True)[:8]
        items.append({
            "entry_id": e["id"], "title": e["title"], "content": e["content"],
            "candidates": [
                {
                    "block_id": db_blocks[b["seq"]].pk,
                    "text": b["text"],
                    "page_no": b["page_min"],
                    "heading_path": " / ".join(
                        x for x in (b["project"], b["task"], b["section"]) if x),
                }
                for b in ordered if b["seq"] in db_blocks
            ],
        })

    if args.limit:
        items = items[: args.limit]
    print(f"{args.course}：待判 {len(items)} 条（未绑定且有同任务候选块）")

    res = mount_entries(org_id=doc.org_id, items=items, operator_id=1)
    (OUT / f"{args.course}-语义回挂.json").write_text(
        json.dumps(res, ensure_ascii=False), encoding="utf-8")

    ok = res["supported"]
    err = res["errors"]
    print(f"  AI 判 SUPPORT {ok} / 报错 {err} / 共 {res['total']}")
    print(f"  调用：SUCCESS {sum(1 for c in res['calls'] if c['status']=='SUCCESS')}"
          f" / 其它 {sum(1 for c in res['calls'] if c['status']!='SUCCESS')}")

    if not args.apply:
        print("  （未写库；加 --apply 落库）")
        return 0

    written = 0
    for r in res["results"]:
        if r["verdict"] != "SUPPORT" or not r["block_ids"]:
            continue
        entry = KnowledgeEntry.objects.filter(pk=r["entry_id"]).first()
        if entry is None:
            continue
        try:
            with transaction.atomic():
                for bid in r["block_ids"]:
                    blk = db_blocks.get(
                        next((b.seq for b in db_blocks.values() if b.pk == bid), -1))
                    if blk is None:
                        continue
                    KnowledgeEntryBlockRef.objects.get_or_create(
                        entry=entry, block=blk,
                        defaults={"org_id": doc.org_id, "seq": blk.seq, "weight": 0.8},
                    )
                    written += 1
        except Exception as exc:  # noqa: BLE001
            print("  写库失败 entry=%s: %s" % (r["entry_id"], exc))
    print(f"  写库引用 {written} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
