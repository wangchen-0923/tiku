# -*- coding: utf-8 -*-
"""B2 · 按修订版页数重算考纲权重 + 出知识体系 v2 包。

    python scripts/kb_build_knowledge_v2.py --stage check
    python scripts/kb_build_knowledge_v2.py --stage apply

口径（沿用 `kb_set_exam_weight.py`，只换块来源）：
  1. 任务页范围 = 该任务名下块的 `max(page_no)-min(page_no)+1`（页码已在 B3 全部回填）。
  2. 任务权重 = 任务页数 ÷ 全课程任务平均页数，夹到 [0.20, 9.99]，两位小数。
  3. 任务内各点均分同一权重；只改 `exam_weight`，不动编码 / seq / 节点结构。
  4. 块 → 任务用 `(项目序号, 任务序号)`（见 `kb_reextract_revised.block_task_map`），
     不用任务名匹配——C04 有两个同名前缀任务，按名匹配会让它们共用页范围。

★ 与旧脚本的差别：旧脚本读 `tmp/{code}_block_task_map.json`（升版前的块 seq），
  升版后 seq 已变，故此处从库内现算。
"""
from __future__ import annotations

import argparse
import bisect
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ["ZF_DB_PORT"] = "15433"

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    Chapter, Course, KnowledgeDocument, KnowledgeEntry, KnowledgeNode, KnowledgeSourceBlock, Task,
)

sys.path.insert(0, str(ROOT / "scripts"))
from kb_reextract_revised import BOOKS, block_task_map  # noqa: E402

OUT_DIR = ROOT / "docs" / "教材" / "知识体系"


def compute(course: str) -> dict:
    cfg = BOOKS[course]
    co = Course.objects.get(pk=cfg["course_id"])
    doc = KnowledgeDocument.objects.get(pk=cfg["doc_id"])
    rev = doc.current_revision
    mapping, cross, noowner = block_task_map(course, doc, rev)

    # ★ 页范围按「块覆盖的行区间」取，不用块的 page_no：
    #   page_no 只记块的**起始页**（实测 LJCL-C03-T07 的 seq=181 长 1027 字、跨 81–84 页，
    #   page_no 却只有 81），用 min/max(page_no) 会把 4 页的任务算成 1 页、权重夹到下限 0.20。
    manifest = json.loads(Path(cfg["manifest"]).read_text(encoding="utf-8"))
    items = manifest["items"]
    text = Path(cfg["ingest"]).read_text(encoding="utf-8")
    line_starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(i + 1)
    assert len(line_starts) == len(items), "行数与清单段数不一致"

    with connection.cursor() as c:
        c.execute("""select ch.seq, t.seq, t.id, t.code, t.name
                     from task t join chapter ch on ch.id=t.chapter_id
                     where t.course_id=%s and t.deleted_at is null
                     order by ch.seq, t.seq""", [co.pk])
        tasks = c.fetchall()
    tmap = {(r[0], r[1]): (r[2], r[3], r[4]) for r in tasks}

    blocks = {b.pk: b for b in KnowledgeSourceBlock.objects.filter(
        document=doc, revision=rev, deleted_at__isnull=True)}
    pages_by_task: dict[tuple, list[int]] = defaultdict(list)
    for bid, owner in mapping.items():
        if owner[1] is None:
            continue
        b = blocks.get(bid)
        if b is None:
            continue
        i0 = max(0, min(bisect.bisect_right(line_starts, b.start_offset) - 1, len(items) - 1))
        i1 = max(0, min(bisect.bisect_right(line_starts, max(b.start_offset, b.end_offset - 1)) - 1,
                        len(items) - 1))
        pages_by_task[owner].extend(items[i]["page"] for i in range(i0, i1 + 1))

    span = {k: (min(v), max(v)) for k, v in pages_by_task.items() if v}
    sizes = {k: hi - lo + 1 for k, (lo, hi) in span.items()}
    avg = sum(sizes.values()) / max(1, len(sizes))

    rows = []
    for key in sorted(tmap):
        tid, tcode, tname = tmap[key]
        pages = sizes.get(key, avg)
        w = max(0.20, min(9.99, round(pages / avg, 2)))
        n = KnowledgeNode.objects.filter(task_id=tid, deleted_at__isnull=True).count()
        rows.append(dict(key=list(key), task_id=tid, code=tcode, name=tname,
                         page_span=list(span.get(key, [0, 0])), pages=pages,
                         weight=w, nodes=n,
                         nodes_over_k26=n > 14))
    return dict(course=course, course_id=co.pk, course_name=co.name,
                document_id=doc.pk, revision=rev,
                blocks=len(blocks), blocks_no_task=len(noowner),
                blocks_cross_task=len(cross),
                tasks=len(tasks), tasks_with_pages=len(sizes),
                avg_pages=round(avg, 2), rows=rows)


def apply_weights(rep: dict) -> int:
    n = 0
    with transaction.atomic():
        for r in rep["rows"]:
            n += KnowledgeNode.objects.filter(
                task_id=r["task_id"], deleted_at__isnull=True
            ).update(exam_weight=r["weight"])
    return n


def dump_pack(rep: dict) -> dict:
    """知识体系 v2 包：任务 → 知识点 → 条目数 / 块引用数。"""
    co_id = rep["course_id"]
    out_tasks = []
    with connection.cursor() as c:
        for r in rep["rows"]:
            c.execute("""select n.id, n.code, n.name, n.exam_weight, n.seq_in_task
                         from knowledge_node n where n.task_id=%s and n.deleted_at is null
                         order by n.seq_in_task, n.id""", [r["task_id"]])
            nodes = []
            for nid, ncode, nname, w, seq in c.fetchall():
                c.execute("""select count(*) from knowledge_entry_node en
                             join knowledge_entry e on e.id=en.entry_id
                             where en.knowledge_node_id=%s and e.deleted_at is null""", [nid])
                entries = c.fetchone()[0]
                c.execute("""select count(distinct e.id) from knowledge_entry_node en
                             join knowledge_entry e on e.id=en.entry_id
                             join knowledge_entry_block_ref br on br.entry_id=e.id
                             where en.knowledge_node_id=%s and e.deleted_at is null""", [nid])
                with_ref = c.fetchone()[0]
                nodes.append(dict(id=nid, code=ncode, name=nname, exam_weight=float(w),
                                  seq_in_task=seq, entries=entries, entries_with_evidence=with_ref))
            out_tasks.append(dict(chapter_seq=r["key"][0], task_seq=r["key"][1],
                                  code=r["code"], name=r["name"],
                                  page_span=r["page_span"], pages=r["pages"],
                                  weight=r["weight"], node_count=len(nodes), nodes=nodes))
    return dict(course=rep["course"], course_id=co_id, course_name=rep["course_name"],
                document_id=rep["document_id"], revision=rep["revision"],
                avg_pages=rep["avg_pages"], task_count=len(out_tasks),
                node_total=sum(t["node_count"] for t in out_tasks),
                tasks=out_tasks)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=["check", "apply"])
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    for course in BOOKS:
        rep = compute(course)
        print("=" * 72)
        print(f"{course} · {rep['course_name']} · 资料 {rep['document_id']} rev{rep['revision']}")
        print(f"  块 {rep['blocks']}（无任务 {rep['blocks_no_task']} / 跨任务 {rep['blocks_cross_task']}）"
              f" 任务 {rep['tasks']}（有页范围 {rep['tasks_with_pages']}）"
              f" 平均 {rep['avg_pages']} 页/任务")
        over = [r["code"] for r in rep["rows"] if r["nodes_over_k26"]]
        print(f"  ★超 K-26 的任务: {over or '无'}")
        print(f"  {'权重':>5} {'页':>4} {'点':>3}  任务")
        for r in rep["rows"]:
            print(f"  {r['weight']:>5} {r['pages']:>4} {r['nodes']:>3}  {r['code']:<15} {r['name'][:30]}")
        if args.stage == "apply":
            n = apply_weights(rep)
            print(f"  [写库] exam_weight 更新 {n} 个节点")
            pack = dump_pack(rep)
            p = OUT_DIR / f"{course}-知识体系-v2.json"
            p.write_text(json.dumps(pack, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"  [产物] {p}  任务 {pack['task_count']} / 节点 {pack['node_total']}")


if __name__ == "__main__":
    main()
