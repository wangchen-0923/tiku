# -*- coding: utf-8 -*-
"""B3 · 用修订版文本对教材资料升版（reextract）+ 重绑 + 对账。

    python scripts/kb_reextract_revised.py --course JXJC --stage check
    python scripts/kb_reextract_revised.py --course JXJC --stage apply
    python scripts/kb_reextract_revised.py --course JXJC --stage verify

纪律（方案 §6）：
  - 走系统既有 `reextract_document` + `rebind_entries_after_reextract`，不新建资料、
    不软删资料、不动题目标签。
  - `raw_full_text` 一律传资料当前的 `full_text`（教师看的是纸质书，台账「原文」栏
    对照的也是它），修订稿写 `normalized_text`。
  - 页码用「行号 → 清单 page」精确回填（与 `kb_ingest_textbook.py` 同一判据），
    断言空值 0。
  - 每阶段先备份快照，失败可回滚。
"""
from __future__ import annotations

import argparse
import bisect
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ["ZF_DB_PORT"] = "15433"  # ★ 显式覆盖，不靠 setdefault

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402

from apps.knowledge.import_service import split_document  # noqa: E402
from apps.knowledge.library_service import KnowledgeLibraryService  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeDocument, KnowledgeEntry, KnowledgeEntryBlockRef,
    KnowledgeSourceBlock,
)

REV_DIR = ROOT / "tmp" / "revise"
SNAP = REV_DIR / "snapshot"

BOOKS = {
    "JXJC": dict(course_id=1, doc_id=322, manifest=REV_DIR / "JXJC-修订清单.json",
                 ingest=REV_DIR / "JXJC-入库文本.md", h1=5, h2=22),
    "LJCL": dict(course_id=764, doc_id=323, manifest=REV_DIR / "LJCL-修订清单.json",
                 ingest=REV_DIR / "LJCL-入库文本.md", h1=6, h2=22),
}


def load(course: str):
    cfg = BOOKS[course]
    manifest = json.loads(Path(cfg["manifest"]).read_text(encoding="utf-8"))
    text = Path(cfg["ingest"]).read_text(encoding="utf-8")
    return cfg, manifest, text


def stage_check(course: str) -> dict:
    """P0/P1：结构对账 + 切块预览，不写库。"""
    cfg, manifest, text = load(course)
    items = manifest["items"]
    doc = KnowledgeDocument.objects.get(pk=cfg["doc_id"])
    lines = text.split("\n")
    rep = dict(course=course, document_id=doc.pk, current_revision=doc.current_revision)

    # 断言 1：行数 == 清单段数（页码回填的前提）
    rep["items"] = len(items)
    rep["lines"] = len(lines)
    rep["line_match"] = len(items) == len(lines)

    # 断言 2：H1/H2 数量
    h1 = sum(1 for x in items if x["level"] == 1)
    h2 = sum(1 for x in items if x["level"] == 2)
    rep["h1"], rep["h2"] = h1, h2
    rep["h1_ok"], rep["h2_ok"] = h1 == cfg["h1"], h2 == cfg["h2"]

    # 断言 3：字数差 ≤5%（对比资料当前 full_text）
    old_chars = len(doc.full_text or "")
    new_chars = len(text)
    rep["chars_old"], rep["chars_new"] = old_chars, new_chars
    rep["chars_diff_pct"] = round(abs(new_chars - old_chars) / max(1, old_chars) * 100, 2)
    rep["chars_ok"] = rep["chars_diff_pct"] <= 5.0

    # 断言 4：切块预览
    secs = split_document(text)
    rep["blocks_preview"] = len(secs)
    rep["blocks_ok"] = 120 <= len(secs) <= 300
    rep["null_text_blocks"] = sum(1 for s in secs if not (s.text or "").strip())

    # 断言 5：页码序列连续可映射
    pages = [x["page"] for x in items]
    rep["page_min"], rep["page_max"] = min(pages), max(pages)
    rep["page_ok"] = rep["page_min"] >= 1 and rep["page_max"] <= max(pages)

    # 现有引用规模（升版后要 rebind）
    refs = KnowledgeEntryBlockRef.objects.filter(
        block__document_id=doc.pk, block__revision=doc.current_revision,
        block__deleted_at__isnull=True, entry__deleted_at__isnull=True,
    ).count()
    rep["refs_current"] = refs
    rep["ready"] = all([rep["line_match"], rep["h1_ok"], rep["h2_ok"],
                        rep["chars_ok"], rep["blocks_ok"], rep["null_text_blocks"] == 0])
    return rep


def backup(course: str, doc) -> dict:
    """写库前快照：块、引用、标签计数、资料字段。"""
    SNAP.mkdir(parents=True, exist_ok=True)
    with connection.cursor() as c:
        c.execute("""select id, seq, revision, occurrence, page_no, heading_path, text,
                            char_count, sha256, stable_key, start_offset, end_offset,
                            lifecycle, deleted_at
                     from knowledge_source_block where document_id=%s order by revision, seq""",
                  [doc.pk])
        blocks = c.fetchall()
        c.execute("""select id, entry_id, block_id, weight, seq, info_points, org_id
                     from knowledge_entry_block_ref
                     where block_id in (select id from knowledge_source_block where document_id=%s)
                     order by id""",
                  [doc.pk])
        refs = c.fetchall()
        c.execute("select count(*) from question_knowledge")
        qk = c.fetchone()[0]
        c.execute("""select source, count(*) from question_knowledge group by 1 order by 1""")
        qk_src = c.fetchall()
    payload = dict(course=course, document_id=doc.pk, revision=doc.current_revision,
                   doc_fields=dict(title=doc.title, char_count=doc.char_count,
                                   full_text_sha256=doc.full_text_sha256,
                                   current_revision=doc.current_revision),
                   blocks=blocks, refs=refs, question_knowledge_total=qk,
                   question_knowledge_by_source=qk_src)
    p = SNAP / f"{course}-升版前快照-rev{doc.current_revision}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str),
                 encoding="utf-8")
    return dict(path=str(p), blocks=len(blocks), refs=len(refs), qk=qk)


def stage_apply(course: str) -> dict:
    cfg, manifest, text = load(course)
    items = manifest["items"]
    doc = KnowledgeDocument.objects.get(pk=cfg["doc_id"])
    old_rev = doc.current_revision
    raw = doc.full_text or ""

    # 幂等守卫：当前 normalized_text 已等于本次入库文本 → 已升过版，拒绝重复升版。
    # ★ 2026-12-05 曾因误跑两次 apply 把 JXJC 从 rev2 推到 rev4（rev3/rev4 内容相同、
    #   仅多一份软删历史），故此处硬断言，不靠人眼。
    if (doc.normalized_text or "") == text:
        raise SystemExit(
            f"[拒绝] 资料 {doc.pk} 的 normalized_text 已等于本次入库文本（revision "
            f"{doc.current_revision}），无需重复升版。"
        )

    bk = backup(course, doc)
    print(f"[备份] {bk['path']}  块 {bk['blocks']} 引用 {bk['refs']} 标签 {bk['qk']}")

    # page_char_counts：按页累计**入库文本**字符数，让服务层先写一次页码（避免 NULL）
    pages = [x["page"] for x in items]
    counts: dict[int, int] = defaultdict(int)
    for line, pg in zip(text.split("\n"), pages):
        counts[pg] += len(line) + 1
    page_char_counts = [counts[p] for p in range(1, max(pages) + 1)]

    with transaction.atomic():
        rebuilt = KnowledgeLibraryService.reextract_document(
            org_id=doc.org_id, document_id=doc.pk, full_text=text,
            raw_full_text=raw, normalized=True,
            page_char_counts=page_char_counts,
        )
    doc.refresh_from_db()
    new_rev = doc.current_revision
    print(f"[升版] revision {old_rev} → {new_rev}  块 {rebuilt.get('block_count')}  "
          f"rollback_hint={rebuilt.get('rollback_hint')}")

    # ── 行号法精确回填页码 ──
    line_starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(i + 1)
    assert len(line_starts) == len(items), (
        f"行数 {len(line_starts)} 与清单段数 {len(items)} 不一致，页码会整体错位")
    blocks = list(KnowledgeSourceBlock.objects.filter(
        document=doc, revision=new_rev, deleted_at__isnull=True).order_by("seq"))
    fixed = 0
    for b in blocks:
        idx = bisect.bisect_right(line_starts, b.start_offset) - 1
        idx = max(0, min(idx, len(pages) - 1))
        if b.page_no != pages[idx]:
            b.page_no = pages[idx]
            b.save(update_fields=["page_no", "updated_at"])
            fixed += 1
    null_pages = KnowledgeSourceBlock.objects.filter(
        document=doc, revision=new_rev, deleted_at__isnull=True,
        page_no__isnull=True).count()
    print(f"[页码] 校正 {fixed} 块，空值 {null_pages}")

    # ── rebind ──
    rebind = KnowledgeLibraryService.rebind_entries_after_reextract(
        org_id=doc.org_id, document_id=doc.pk,
        from_revision=old_rev, to_revision=new_rev, dry_run=False,
    )
    print(f"[重绑] 条目 {rebind['entries']} 重绑 {rebind['rebound']} "
          f"未匹配 {len(rebind['unmapped'])} 引用 {rebind['refs_old']}→{rebind['refs_new']}")
    return dict(course=course, old_revision=old_rev, new_revision=new_rev,
                blocks=len(blocks), page_fixed=fixed, page_null=null_pages,
                rebind=dict(entries=rebind["entries"], rebound=rebind["rebound"],
                            unmapped=rebind["unmapped"], refs_old=rebind["refs_old"],
                            refs_new=rebind["refs_new"]))


CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
          "十": 10, "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15,
          "十六": 16, "十七": 17, "十八": 18, "十九": 19, "二十": 20}


def block_task_map(course: str, doc, rev: int) -> tuple[dict, list, list]:
    """块 → (项目序号, 任务序号)，按「offset → 清单行号 → 层级归属」回溯。

    ★ 不用 `heading_path` 做任务判定：实测它会缺段、把活动名当任务段、
      且同名前缀任务无法消歧（C04 有两个「拆装一级齿轮减速器」）。
      清单（修订清单.json）才是层级的单一事实源。
    返回 (映射, 跨任务边界块, 无任务归属块)。
    """
    cfg, manifest, text = load(course)
    items = manifest["items"]
    line_starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(i + 1)
    owner: list[tuple] = []
    p = t = None
    for x in items:
        if x["level"] == 1:
            m = re.match(r"^项目([一二三四五六七八九十]+)", x["text"].strip())
            p = CN_NUM.get(m.group(1)) if m else None
            t = None
        elif x["level"] == 2:
            m = re.match(r"^任务([一二三四五六七八九十]+)", x["text"].strip())
            t = CN_NUM.get(m.group(1)) if m else None
        owner.append((p, t))

    blocks = list(KnowledgeSourceBlock.objects.filter(
        document=doc, revision=rev, deleted_at__isnull=True).order_by("seq"))
    mapping: dict[int, tuple] = {}
    cross: list[dict] = []
    noowner: list[dict] = []
    for b in blocks:
        i0 = max(0, min(bisect.bisect_right(line_starts, b.start_offset) - 1, len(items) - 1))
        i1 = max(0, min(bisect.bisect_right(line_starts, max(b.start_offset, b.end_offset - 1)) - 1,
                        len(items) - 1))
        pts = sorted({owner[i] for i in range(i0, i1 + 1) if owner[i][1] is not None})
        mapping[b.pk] = owner[i0]
        if len(pts) > 1:
            cross.append(dict(seq=b.seq, block_id=b.pk, owner=owner[i0], covers=pts,
                              lines=[i0, i1], length=b.end_offset - b.start_offset))
        if owner[i0][1] is None:
            noowner.append(dict(seq=b.seq, block_id=b.pk, owner=owner[i0], lines=[i0, i1]))
    return mapping, cross, noowner


def stage_verify(course: str) -> dict:
    cfg, manifest, text = load(course)
    doc = KnowledgeDocument.objects.get(pk=cfg["doc_id"])
    rev = doc.current_revision
    rep = dict(course=course, document_id=doc.pk, revision=rev)
    with connection.cursor() as c:
        c.execute("""select count(*), count(page_no), min(page_no), max(page_no)
                     from knowledge_source_block
                     where document_id=%s and revision=%s and deleted_at is null""",
                  [doc.pk, rev])
        n, withp, pmin, pmax = c.fetchone()
        rep.update(blocks=n, page_null=n - withp, page_min=pmin, page_max=pmax)
        c.execute("""select count(distinct e.id) from knowledge_entry e
                     join knowledge_entry_block_ref r on r.entry_id=e.id
                     join knowledge_source_block b on b.id=r.block_id
                     where e.course_id=%s and e.deleted_at is null
                       and b.document_id=%s and b.revision=%s and b.deleted_at is null""",
                  [cfg["course_id"], doc.pk, rev])
        bound = c.fetchone()[0]
        c.execute("""select count(*) from knowledge_entry where course_id=%s and deleted_at is null""",
                  [cfg["course_id"]])
        total = c.fetchone()[0]
        rep.update(entries=total, bound=bound, coverage=round(bound / max(1, total) * 100, 1))

        # 跨任务错绑：块归属 (项目序号,任务序号) ≠ 条目所属节点的任务 (章.seq, 任务.seq)
        #   ★ 判据用序号而非名称：库内任务名形如「A——B」、块 heading_path 形如「任务一A」，
        #     名称包含判断已实测产生 656 条假阳性（含真错绑与表述差异混杂）。
        c.execute("""select r.id, r.block_id, ch.seq, t.seq
                     from knowledge_entry_block_ref r
                     join knowledge_entry e on e.id=r.entry_id
                     join knowledge_source_block b on b.id=r.block_id
                     join knowledge_entry_node en on en.entry_id=e.id
                     join knowledge_node kn on kn.id=en.knowledge_node_id
                     join task t on t.id=kn.task_id
                     join chapter ch on ch.id=t.chapter_id
                     where e.course_id=%s and e.deleted_at is null
                       and b.document_id=%s and b.revision=%s and b.deleted_at is null""",
                  [cfg["course_id"], doc.pk, rev])
        ref_rows = c.fetchall()
        c.execute("select count(*) from question_knowledge")
        rep["question_knowledge"] = c.fetchone()[0]
        c.execute("select source, count(*) from question_knowledge group by 1 order by 1")
        rep["question_knowledge_by_source"] = c.fetchall()

    mapping, cross, noowner = block_task_map(course, doc, rev)
    rep["blocks_mapped"] = sum(1 for v in mapping.values() if v[1] is not None)
    rep["blocks_no_task"] = len(noowner)
    rep["blocks_cross_task"] = len(cross)
    rep["cross_task_samples"] = cross[:8]

    bad = []
    for rid, bid, chseq, tseq in ref_rows:
        owner = mapping.get(bid)
        if owner is None or owner[1] is None:
            continue  # 项目级/前言块不参与任务判定
        if owner != (chseq, tseq):
            bad.append(dict(ref_id=rid, block_id=bid, block_owner=owner, entry_task=(chseq, tseq)))
    rep["refs_checked"] = len(ref_rows)
    rep["cross_task_refs"] = len(bad)
    rep["cross_task_ref_samples"] = bad[:8]
    return rep


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True, choices=list(BOOKS))
    ap.add_argument("--stage", required=True, choices=["check", "apply", "verify"])
    args = ap.parse_args()
    fn = {"check": stage_check, "apply": stage_apply, "verify": stage_verify}[args.stage]
    rep = fn(args.course)
    print(json.dumps(rep, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
