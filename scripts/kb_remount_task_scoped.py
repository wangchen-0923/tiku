# -*- coding: utf-8 -*-
"""B3-P3 · 按任务限域重挂知识卡引用（修正 rebind 的全库匹配错绑）。

    python scripts/kb_remount_task_scoped.py --course JXJC --stage check
    python scripts/kb_remount_task_scoped.py --course JXJC --stage apply

为什么要这一步（方案 §6.1 步骤 4 / §7.3）：
  `rebind_entries_after_reextract()` 的 `_match` 在**整份资料的新块范围**里按相似度
  取 top3，不限任务。实测 JXJC 升版后 446 条引用跨任务：把 C03-T02（连接件）的
  「凸缘联轴器」卡绑到 C01-T02（材料）的块上。方案判据是「置信 ≥0.60 **且** 块属
  同任务才自动写」，本脚本就是补上「同任务」这道闸。

块 → 任务映射用 **(项目序号, 任务序号)**，不用名称：
  - 库内任务名形如「A——B」，教材标题形如「任务一A」，名称匹配实测 656 条假阳性；
  - 块 `heading_path` 会缺段、把活动名当任务段，且 C04 有两个同名前缀任务无法消歧；
  - 序号映射已实证：5/5 与 6/6 个项目、各项目任务数全等。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ["ZF_DB_PORT"] = "15433"  # ★ 显式覆盖，不靠 setdefault

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument, KnowledgeEntryBlockRef, KnowledgeSourceBlock,
)

sys.path.insert(0, str(ROOT / "scripts"))
from kb_reextract_revised import BOOKS, block_task_map  # noqa: E402

SNAP = ROOT / "tmp" / "revise" / "snapshot"

MIN_WEIGHT = 0.70   # 低于此不写（实测 0.70 以下大量错配）
AUTO_WEIGHT = 0.85  # ≥此自动放行；0.70–0.85 只登记进抽样清单，不写库


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _bigrams(s: str) -> set[str]:
    s = _norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else set()


def score(entry_title: str, block_text: str) -> float:
    """条目标题的 bigram 被块文本覆盖的比例。

    ★ 不用系统 `_fallback` 的 SequenceMatcher（阈值 0.18）：实测限域后 top1 最高仅 0.41、
      238/324 条无候选——条目 content 是 30–80 字的概括性知识卡，不是原文摘录，
      对几百字的块做整体相似度天然低分。
    ★ 不用 title+content 的 bigram：通用词（「的」「传动」「安装」）会把分数拉高，
      实测 0.55–0.70 区间里「螺母移动速度公式」被挂到「滚珠丝杠结构」块上。
    ★ 只用标题（核心概念），并按实测分层定阈值：
      ≥0.80 抽样全部正确；0.70–0.80 已出现「内循环的定义」→ 螺旋传动总述块的错配。
    """
    a, b = _bigrams(entry_title), _bigrams(block_text)
    if not a or not b:
        return 0.0
    return round(len(a & b) / len(a), 4)


def load_entry_task(course_id: int) -> dict[int, tuple]:
    """条目 → (章.seq, 任务.seq)；多条目挂多节点时取序最小者（实测 3109/3125 挂 1 个）。"""
    with connection.cursor() as c:
        c.execute("""select en.entry_id, ch.seq, t.seq
                     from knowledge_entry_node en
                     join knowledge_node n on n.id=en.knowledge_node_id
                     join task t on t.id=n.task_id
                     join chapter ch on ch.id=t.chapter_id
                     where n.course_id=%s and n.deleted_at is null and t.deleted_at is null""",
                  [course_id])
        rows = c.fetchall()
    out: dict[int, tuple] = {}
    for eid, cs, ts in rows:
        cur = out.get(eid)
        if cur is None or (cs, ts) < cur:
            out[eid] = (cs, ts)
    return out


def plan(course: str) -> dict:
    cfg = BOOKS[course]
    doc = KnowledgeDocument.objects.get(pk=cfg["doc_id"])
    rev = doc.current_revision
    mapping, cross, noowner = block_task_map(course, doc, rev)
    entry_task = load_entry_task(cfg["course_id"])

    blocks = {b.pk: b for b in KnowledgeSourceBlock.objects.filter(
        document=doc, revision=rev, deleted_at__isnull=True)}
    by_task: dict[tuple, list] = defaultdict(list)
    for bid, owner in mapping.items():
        if owner[1] is not None:
            by_task[owner].append(blocks[bid])

    with connection.cursor() as c:
        c.execute("""select r.id, r.entry_id, r.block_id, r.weight, r.seq
                     from knowledge_entry_block_ref r
                     join knowledge_source_block b on b.id=r.block_id
                     where b.document_id=%s and b.revision=%s and b.deleted_at is null
                     order by r.id""", [doc.pk, rev])
        refs = c.fetchall()
        c.execute("""select id, title, content from knowledge_entry
                     where course_id=%s and deleted_at is null""", [cfg["course_id"]])
        entries = {r[0]: (r[1] or "", r[2] or "") for r in c.fetchall()}

    keep, drop = [], []
    bound_entries = set()
    for rid, eid, bid, w, seq in refs:
        et = entry_task.get(eid)
        owner = mapping.get(bid)
        bound_entries.add(eid)
        if owner is None or owner[1] is None:
            # 项目级/前言块：不属任何任务，保留现状不判
            keep.append(dict(ref_id=rid, entry_id=eid, block_id=bid, weight=float(w)))
            continue
        if et is None:
            drop.append(dict(ref_id=rid, entry_id=eid, block_id=bid,
                             reason="条目未挂节点，任务无法解析"))
            continue
        if owner == et:
            keep.append(dict(ref_id=rid, entry_id=eid, block_id=bid, weight=float(w)))
        else:
            drop.append(dict(ref_id=rid, entry_id=eid, block_id=bid,
                             reason=f"跨任务：块{owner} ≠ 条目{et}"))

    # 受影响条目 + 从未绑定的条目 → 同任务内重找
    need = {d["entry_id"] for d in drop} | (set(entries) - bound_entries)
    remount = []
    for eid in sorted(need):
        et = entry_task.get(eid)
        if et is None:
            remount.append(dict(entry_id=eid, block_id=None, weight=0.0, seq=0,
                                task=list(et) if et else None, auto=False,
                                note="条目未挂节点"))
            continue
        title, content = entries.get(eid, ("", ""))
        cands = []
        for b in by_task.get(et, []):
            s = score(title, b.text)
            if s >= MIN_WEIGHT:
                cands.append((s, b.pk, b.seq))
        cands.sort(key=lambda x: -x[0])
        if cands:
            s, bid, bseq = cands[0]
            remount.append(dict(entry_id=eid, block_id=bid, weight=s, seq=bseq,
                                task=list(et), auto=s >= AUTO_WEIGHT, title=title))
        else:
            remount.append(dict(entry_id=eid, block_id=None, weight=0.0, seq=0,
                                task=list(et), auto=False, title=title,
                                note="同任务内无 ≥0.70 候选"))

    # 写库后覆盖：keep 的条目 + 自动放行重挂成功的条目
    bound_after = {k["entry_id"] for k in keep}
    bound_after |= {r["entry_id"] for r in remount if r["block_id"] and r["auto"]}
    total = len(entries)
    return dict(
        course=course, document_id=doc.pk, revision=rev,
        blocks=len(blocks), blocks_no_task=len(noowner), blocks_cross_task=len(cross),
        refs=len(refs), keep=len(keep), drop=len(drop),
        drop_entries=len({d["entry_id"] for d in drop}),
        drop_blocks=len({d["block_id"] for d in drop}),
        need_remount=len(need),
        remount_auto=sum(1 for r in remount if r["block_id"] and r["auto"]),
        remount_sample=sum(1 for r in remount if r["block_id"] and not r["auto"]),
        remount_miss=sum(1 for r in remount if not r["block_id"]),
        entries_total=total, entries_bound_before=len(bound_entries),
        coverage_before=round(len(bound_entries) / max(1, total) * 100, 1),
        entries_bound_after=len(bound_after),
        coverage_after=round(len(bound_after) / max(1, total) * 100, 1),
        drop_detail=drop, remount_detail=remount, keep_detail=keep,
    )


def apply_plan(course: str, p: dict) -> dict:
    cfg = BOOKS[course]
    doc = KnowledgeDocument.objects.get(pk=cfg["doc_id"])
    SNAP.mkdir(parents=True, exist_ok=True)
    with connection.cursor() as c:
        c.execute("""select id, entry_id, block_id, weight, seq, info_points, org_id
                     from knowledge_entry_block_ref
                     where block_id in (select id from knowledge_source_block where document_id=%s)
                     order by id""", [doc.pk])
        before = c.fetchall()
    sp = SNAP / f"{course}-重挂前快照-rev{doc.current_revision}.json"
    sp.write_text(json.dumps(dict(course=course, refs=before), ensure_ascii=False,
                             indent=1, default=str), encoding="utf-8")

    drop_ids = [d["ref_id"] for d in p["drop_detail"]]
    written = 0
    with transaction.atomic():
        if drop_ids:
            KnowledgeEntryBlockRef.objects.filter(id__in=drop_ids).delete()
        for r in p["remount_detail"]:
            if not r["block_id"] or not r["auto"]:
                continue  # ★ 只写自动放行的；0.45–0.60 只登记
            KnowledgeEntryBlockRef.objects.get_or_create(
                entry_id=r["entry_id"], block_id=r["block_id"],
                defaults=dict(org_id=doc.org_id, weight=r["weight"], seq=r["seq"]),
            )
            written += 1
    return dict(snapshot=str(sp), refs_before=len(before), dropped=len(drop_ids),
                written=written)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True, choices=list(BOOKS))
    ap.add_argument("--stage", required=True, choices=["check", "apply"])
    args = ap.parse_args()
    p = plan(args.course)
    brief = {k: v for k, v in p.items()
             if k not in ("drop_detail", "remount_detail", "keep_detail")}
    print(json.dumps(brief, ensure_ascii=False, indent=1))
    print("\n── 跨任务引用前 12 条 ──")
    for d in p["drop_detail"][:12]:
        print(f"  ref={d['ref_id']} entry={d['entry_id']} block={d['block_id']} {d['reason']}")
    print("\n── 重挂样本 12 条 ──")
    for r in p["remount_detail"][:12]:
        mark = "AUTO" if r["auto"] else ("SAMPLE" if r["block_id"] else "MISS")
        print(f"  [{mark:<6}] entry={r['entry_id']} block={r['block_id']} "
              f"w={r['weight']} task={r['task']} {r.get('note','')}")
    if args.stage == "apply":
        r = apply_plan(args.course, p)
        print("\n[写库]", json.dumps(r, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
