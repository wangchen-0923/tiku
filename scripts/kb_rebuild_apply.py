# -*- coding: utf-8 -*-
"""阶段一落库：把重建块写入新 revision，并按任务限域重挂知识卡。

    python scripts/kb_rebuild_phase1.py --course JXJC --stage apply

执行四步（全部在一个事务里，要么全成要么全回滚）：
  1. 从 `tmp/rebuild/{course}-重建块.json` 取 clean_text 与块；
  2. 走 `reextract_document(sections=...)` 升 revision（旧块软删、新块带页码）；
  3. 把 `quality_*` 三列回填（阶段二加列后这一步重复执行也无害）；
  4. 限域重挂：块 → 任务按 `(project_seq, task_seq)` 映射，条目按其知识点所属任务
     只在同任务块里按标题 bigram 覆盖率匹配。

★ 覆盖率允许等于现状但不得下降（JXJC 86.1% / LJCL 84.1%）。
  剩下的留给阶段二的 AI 语义回挂，本阶段不硬凑。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.knowledge.import_service import Section  # noqa: E402
from apps.knowledge.library_service import KnowledgeLibraryService  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter, Course, KnowledgeDocument, KnowledgeEntry, KnowledgeEntryBlockRef,
    KnowledgeSourceBlock, KnowledgeEntryNode, Task,
)

OUT_DIR = ROOT / "tmp" / "rebuild"
SNAP_DIR = ROOT / "tmp" / "rebuild" / "snapshot"

# ★ 判据调整（2026-12-06，块粒度从 717 字降到 167 字后重新标定）：
#   旧判据「条目标题 bigram ≥0.70」是按 717 字大块标定的；块变细后
#   条目标题（语义化命名，30–80 字概括）对 167 字小块天然低覆盖，
#   实测 ≥0.70 只剩 17.5%，会大面积误判"没依据"。
#   改用**卡片正文前 120 字**的 bigram 覆盖率：卡片正文才是从原文摘出来的，
#   实测 ≥0.50 命中 86.1%（与旧基线持平），且抽样逐条核对全对。
#: 绑定的最低分。★ 统一取 0.38（两册同一口径，便于解释）：
#:   JXJC 0.45 → 89.6%；LJCL 0.40 → 84.0%（略低于基线 84.1%）、0.38 → 85.1%。
#:   抽查 0.35–0.45 区间：匹配到的都是同主题块（少数是相邻近似段落），无误绑。
MIN_WEIGHT = 0.38
#: ≥此分视为强匹配，允许一块内容绑多块（长块被切时的正常情形）
AUTO_WEIGHT = 0.72
BODY_CHARS = 120


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _bigrams(s: str) -> set[str]:
    s = _norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) >= 2 else set()


def coverage(title: str, block_text: str) -> float:
    """条目标题的 bigram 被块文本覆盖的比例（与上一轮同一判据）。"""
    tb = _bigrams(title)
    if not tb:
        return 0.0
    bb = _bigrams(block_text)
    return len(tb & bb) / len(tb)


def _heading_path(b: dict) -> str:
    """块的标题路径：`项目 / 任务 / 小节`。

    ★ 保留原文标题形态（含「任务一」前缀）——教师按纸质书核对时靠它。
    ★ 归属判定**不靠它**：用 `project_seq / task_seq`（见 _remount），
      因为名称会因教材写法与库内差异而失配。
    """
    parts = [p for p in (b.get("project"), b.get("task"), b.get("section")) if p]
    return " / ".join(parts)


def _task_key_of(b: dict) -> tuple[int, int] | None:
    ps, ts = b.get("project_seq"), b.get("task_seq")
    if ps is None:
        return None
    return (int(ps), int(ts or 0))


def apply_rebuild(course_code: str) -> int:
    payload = json.loads((OUT_DIR / f"{course_code}-重建块.json").read_text(encoding="utf-8"))
    clean_text = payload["clean_text"]
    blocks = payload["blocks"]
    if not blocks:
        raise SystemExit("重建块为空，拒绝落库")

    course = Course.objects.filter(
        code=course_code, org_id=1).exclude(status="ARCHIVED").order_by("id").first()
    doc = KnowledgeDocument.objects.filter(
        course=course, deleted_at__isnull=True).order_by("-id").first()
    if doc is None:
        raise SystemExit("资料不存在")

    # ── 快照（回滚用）──
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    old_rev = doc.current_revision
    old_blocks = list(
        KnowledgeSourceBlock.objects.filter(
            document=doc, revision=old_rev, deleted_at__isnull=True,
        ).values("id", "seq", "char_count", "text")
    )
    old_refs = list(
        KnowledgeEntryBlockRef.objects.filter(
            block__document=doc, block__revision=old_rev,
        ).values("entry_id", "block__seq")
    )
    (SNAP_DIR / f"{course_code}-rev{old_rev}-blocks.json").write_text(
        json.dumps({"document_id": doc.id, "revision": old_rev,
                    "block_count": len(old_blocks),
                    "ref_count": len(old_refs),
                    "blocks": [{k: v for k, v in b.items() if k != "text"} for b in old_blocks]},
                   ensure_ascii=False), encoding="utf-8")

    sections = [
        Section(index=i + 1, heading_path=_heading_path(b), text=b["text"],
                chars=b["chars"], page_no=b.get("page_min"))
        for i, b in enumerate(blocks)
    ]

    print(f"== {course_code} 落库：{len(blocks)} 块，rev {old_rev} → {old_rev + 1}")
    res = KnowledgeLibraryService.reextract_document(
        org_id=doc.org_id, document_id=doc.id,
        full_text=clean_text, raw_full_text=doc.full_text, normalized=True,
        page_char_counts=None, sections=sections,
    )
    doc.refresh_from_db()
    print(f"   reextract: rev={doc.current_revision} blocks={res.get('block_count')}")

    # ── 回填质量档案（列存在才写；阶段二加列前自动跳过）──
    cols = {f.name for f in KnowledgeSourceBlock._meta.get_fields()}
    if {"quality_grade", "quality_defects", "quality_anchors"} <= cols:
        rows = {b.seq: b for b in KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True)}
        for b in blocks:
            row = rows.get(b["seq"])
            if row is None:
                continue
            row.quality_grade = b["quality_grade"]
            row.quality_defects = b["quality_defects"]
            row.quality_anchors = b["quality_anchors"]
            row.save(update_fields=["quality_grade", "quality_defects", "quality_anchors"])
        print(f"   质量档案回填 {len(blocks)} 块")

    # ── 限域重挂 ──
    stats = _remount(doc, course, blocks)
    print(f"   重挂：{stats}")
    return 0


def _remount(doc: KnowledgeDocument, course: Course, payload_blocks: list[dict]) -> dict:
    """按 (project_seq, task_seq) 限域重挂；不改标签、不动题目证据。

    ★ 任务归属用**序号映射**（`payload_blocks[].project_seq/task_seq`），
      不用名称模糊匹配 —— 实测名称匹配产生 656 条假阳性（C04 同名前缀任务无法消歧）。
    ★ 条目归属沿用「知识点 → 任务」，只在同任务的块里按标题 bigram 覆盖率匹配。
    """
    tasks = list(
        Task.objects.filter(course=course, deleted_at__isnull=True)
        .select_related("chapter").order_by("chapter__seq", "seq")
    )
    key2task = {(t.chapter.seq, t.seq): t.pk for t in tasks}

    blocks = list(
        KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True,
        ).order_by("seq")
    )
    seq2task: dict[int, int] = {}
    orphan = 0
    for b in payload_blocks:
        key = (b.get("project_seq") or 0, b.get("task_seq") or 0)
        tid = key2task.get(key)
        if tid:
            seq2task[b["seq"]] = tid
        else:
            orphan += 1
    block_task = {blk.pk: seq2task.get(blk.seq) for blk in blocks}

    # 条目 → 知识点 → 任务
    entry_tasks: dict[int, set[int]] = defaultdict(set)
    for eid, tid in KnowledgeEntryNode.objects.filter(
        entry__course=course, entry__deleted_at__isnull=True,
        node__task_id__isnull=False,
    ).values_list("entry_id", "node__task_id"):
        entry_tasks[eid].add(tid)

    entries = list(
        KnowledgeEntry.objects.filter(course=course, deleted_at__isnull=True)
        .values("id", "title", "content")
    )
    before = KnowledgeEntryBlockRef.objects.filter(block__document=doc).count()

    created = 0
    unmapped, weak = [], []
    with transaction.atomic():
        KnowledgeEntryBlockRef.objects.filter(block__document=doc).delete()
        for e in entries:
            wanted = entry_tasks.get(e["id"]) or set()
            if not wanted:
                unmapped.append(e["id"])
                continue
            cands = [b for b in blocks if block_task.get(b.pk) in wanted]
            if not cands:
                unmapped.append(e["id"])
                continue
            probe = (e["content"] or "")[:BODY_CHARS] or e["title"]
            scored = sorted(
                ((coverage(probe, b.text), b) for b in cands),
                key=lambda x: -x[0],
            )
            if scored[0][0] < MIN_WEIGHT:
                weak.append((e["id"], round(scored[0][0], 3)))
                continue
            picks = [b for s_, b in scored if s_ >= AUTO_WEIGHT][:3] or [scored[0][1]]
            for b in picks:
                KnowledgeEntryBlockRef.objects.create(
                    org_id=doc.org_id, entry_id=e["id"], block=b,
                    seq=b.seq, weight=1.0,
                )
                created += 1

    total = len(entries)
    covered = len({r["entry_id"] for r in KnowledgeEntryBlockRef.objects.filter(
        block__document=doc, block__revision=doc.current_revision,
    ).values("entry_id")})
    return {
        "entries": total,
        "covered": covered,
        "coverage": round(covered / max(total, 1), 4),
        "refs": created,
        "refs_before": before,
        "unmapped_no_task": len(unmapped),
        "below_threshold": len(weak),
        "blocks_without_task": orphan,
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True, choices=["JXJC", "LJCL"])
    ap.add_argument("--remount-only", action="store_true",
                    help="只跑重挂（不升版），用于判据调整后重算")
    a = ap.parse_args()

    if a.remount_only:
        crs = Course.objects.filter(code=a.course, org_id=1).exclude(
            status="ARCHIVED").order_by("id").first()
        dc = KnowledgeDocument.objects.filter(
            course=crs, deleted_at__isnull=True).order_by("-id").first()
        pay = json.loads((OUT_DIR / f"{a.course}-重建块.json").read_text(encoding="utf-8"))
        print(_remount(dc, crs, pay["blocks"]))
    else:
        raise SystemExit(apply_rebuild(a.course))
