"""验收：P5 存量回填的**结果结构**（只读，不改库）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 ZF_CACHE=locmem \
      <py3.12> scripts/verify_p5_backfill.py

覆盖：
  B1  BlockRef 非空（回填/入库至少写进来过）
  B2  抽样 30 条：块未软删、revision 是该资料当前版、条目未软删、org 一致
  B3  抽样 30 条：块的资料与条目的知识点同课程（防「挂到别的课的教材上」）
  B4  `EvidenceService.collect` 对有绑定的知识点能取到块（证据链不再空转）
  B5  没有指向旧 revision 软删块的残绑

★ 本脚本**只读**：不造数、不清理，断言全部是结构性对账
  （活库数据不能进「数量等于多少」这种断言）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import connection  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeEntryBlockRef,
    KnowledgeEntryNode,
    KnowledgeSourceBlock,
)
from apps.knowledge.services import EvidenceService  # noqa: E402

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def main() -> int:
    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"), params.get("dbname"))
    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("  [FAIL] 必须在 PostgreSQL 上跑")
        return 2

    total = KnowledgeEntryBlockRef.objects.count()
    print("\n【B1 · 存在绑定】")
    check("B1 BlockRef > 0", total > 0, f"total={total}")
    if not total:
        print("\n[SKIP] 库里没有绑定，B2-B5 无法抽样（先跑 backfill_entry_blocks.py）")
        return 0

    rows = list(
        KnowledgeEntryBlockRef.objects
        .select_related("block", "entry")
        .order_by("-id")[:30]
    )
    print("\n【B2 · 抽样结构】")
    bad_deleted = [r.id for r in rows if r.block.deleted_at is not None]
    check("B2 块未软删", not bad_deleted, str(bad_deleted[:5]))

    doc_ids = {r.block.document_id for r in rows}
    revisions = {
        d.id: d.current_revision
        for d in KnowledgeDocument._base_manager.filter(id__in=doc_ids)
    }
    stale = [
        r.id for r in rows
        if r.block.revision != revisions.get(r.block.document_id)
    ]
    check("B2 块是资料当前版本", not stale, str(stale[:5]))

    bad_entry = [r.id for r in rows if r.entry.deleted_at is not None]
    check("B2 条目未软删", not bad_entry, str(bad_entry[:5]))
    bad_org = [r.id for r in rows if r.org_id != r.entry.org_id]
    check("B2 机构一致", not bad_org, str(bad_org[:5]))

    print("\n【B3 · 课程一致性】")
    # 资料 → 课程（资料自身 course 为空时取它挂的知识点所属课程）
    doc_courses: dict[int, set[int]] = {}
    for row in KnowledgeDocumentNode.objects.filter(document_id__in=doc_ids):
        if row.node and row.node.course_id:
            doc_courses.setdefault(row.document_id, set()).add(row.node.course_id)
    entry_ids = [r.entry_id for r in rows]
    entry_courses: dict[int, set[int]] = {}
    for row in KnowledgeEntryNode.objects.filter(
        entry_id__in=entry_ids
    ).select_related("node"):
        if row.node and row.node.course_id:
            entry_courses.setdefault(row.entry_id, set()).add(row.node.course_id)

    cross = []
    unknown = 0
    for r in rows:
        dc = doc_courses.get(r.block.document_id) or set()
        ec = entry_courses.get(r.entry_id) or set()
        if not dc:
            unknown += 1
            continue
        if ec and not (dc & ec):
            cross.append(r.id)
    check("B3 没有跨课程误绑", not cross,
          f"cross={cross[:5]} unknown={unknown}")

    print("\n【B4 · 证据链可取到段出处或旧块】")
    node_ids = list(
        KnowledgeEntryNode.objects.filter(entry_id__in=entry_ids)
        .values_list("node_id", flat=True)[:2]
    )
    if node_ids:
        ctx = SimpleNamespace(org_id=rows[0].org_id)
        items = EvidenceService.collect(ctx, node_ids)
        check("B4 collect 有结果", bool(items), f"items={len(items)}")
        if items:
            check("B4 带 span_id/block_id 定位与正文",
                  all((i.get("span_id") or i.get("block_id")) and i.get("text") for i in items[:3]),
                  str({k: items[0].get(k) for k in ("span_id", "block_id")}))
    else:
        check("B4 collect（无知识点可抽样，跳过）", True)

    print("\n【B5 · 无旧版本残绑】")
    cur = dict(
        KnowledgeDocument._base_manager
        .filter(id__in=set(
            KnowledgeSourceBlock.objects.values_list("document_id", flat=True)))
        .values_list("id", "current_revision")
    )
    all_refs = KnowledgeEntryBlockRef.objects.select_related("block").all()
    stale_all = [
        r.id for r in all_refs
        if r.block.document_id in cur
        and r.block.revision != cur[r.block.document_id]
    ]
    check("B5 全部绑定都指向当前版本", not stale_all,
          f"stale={stale_all[:5]} total={len(stale_all)}")

    print("\n" + "=" * 60)
    print(f"P5 回填结构: PASS {PASS} / FAIL {FAIL}")
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
