"""P5 · 存量知识卡回填原文块依据（`KnowledgeEntryBlockRef`）。

    # 只出报告，不写库（默认）
    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 ZF_CACHE=locmem \
      <py3.12> scripts/backfill_entry_blocks.py

    # 真正写库（只写 READY 那一档）
    ... scripts/backfill_entry_blocks.py --apply

    # 只看某一门课 / 放宽或收紧阈值
    ... scripts/backfill_entry_blocks.py --course 764 --min-score 0.6

## 为什么需要它

P4 之前，「资料 → 知识卡」这条链根本走不通，3055 条存量卡**没有一条**
绑过原文块。P4/P4.5/P4.6 解决的是「新资料能走完链路」，
存量卡仍然只能靠正文回退——`EvidenceService.collect()` 对它们是空的，
题目引文校验证明不了「引文在教材原文里」。

## 口径（宁可少绑，不可错绑）

- 只有当这门课**真的有资料**时才尝试；没有资料的课记 `NO_SOURCE`，
  这是内容缺口（要老师上传教材），不是脚本失败。
- 打分 = 正文重合度 × 0.65 + 标题/路径重合 × 0.35。
- **多义不绑**：第一名与第二名差距 < `--margin` 记 `AMBIGUOUS`。
- 低于 `--min-score` 记 `LOW`。
- 已经有 BlockRef 的条目默认跳过（`--rebind` 才重算）。
- 只写 `READY` 一档，且逐条独立事务——一条失败不影响其余。

★ 报告按「课程 × 结论」分组打印，并在最后给出**每门课缺哪些资料**的提示：
  回填率低的第一原因通常是「这门课没传过教材」，而不是匹配算法不行。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeEntry,
    KnowledgeEntryBlockRef,
    KnowledgeEntryNode,
    KnowledgeSourceBlock,
)

PUNCT_RE = re.compile(r"[\s\-—_·、,，。.;；:：!！?？\"'“”‘’()（）\[\]【】《》<>/\\|]+")


def norm(text: str) -> str:
    return PUNCT_RE.sub("", str(text or ""))


def bigrams(text: str) -> set[str]:
    t = norm(text)
    if len(t) < 2:
        return set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def overlap(a: set[str], b: set[str]) -> float:
    """交集占**较小一方**的比例（块可能很长，用 Jaccard 会系统性偏低）。"""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def leaf(path: str) -> str:
    parts = [p.strip() for p in str(path or "").split(" / ") if p.strip()]
    return parts[-1] if parts else ""


def build_doc_index() -> dict[int, list[dict]]:
    """课程 → 该课程下可用于回填的资料（含当前 revision 的块）。

    ★ 资料本身 `course_id` 为空（上传链路不写课程），课程归属取自
      「资料挂了哪些知识点」。一份资料可能挂多个课程的点，全部算上。
    """
    docs = list(
        KnowledgeDocument.objects.filter(deleted_at__isnull=True)
        .order_by("id")
    )
    links = list(
        KnowledgeDocumentNode.objects.values("document_id", "node__course_id")
    )
    doc_courses: dict[int, set[int]] = defaultdict(set)
    for row in links:
        if row["node__course_id"]:
            doc_courses[row["document_id"]].add(row["node__course_id"])

    index: dict[int, list[dict]] = defaultdict(list)
    for doc in docs:
        blocks = list(
            KnowledgeSourceBlock.objects.filter(
                document_id=doc.id,
                revision=doc.current_revision,
                deleted_at__isnull=True,
            ).order_by("seq")
        )
        if not blocks:
            continue
        item = {
            "document": doc,
            "blocks": [
                {
                    "block": b,
                    "text_grams": bigrams(b.text),
                    "head": norm(leaf(b.heading_path)),
                    "full_head": norm(b.heading_path),
                }
                for b in blocks
            ],
        }
        for course_id in doc_courses.get(doc.id) or set():
            index[course_id].append(item)
    return index


def score_block(entry: KnowledgeEntry, entry_grams: set[str], cand: dict) -> float:
    content = overlap(entry_grams, cand["text_grams"])
    title = norm(entry.title)
    head = 0.0
    if title and cand["head"]:
        if title == cand["head"]:
            head = 1.0
        elif cand["head"] in title or title in cand["head"]:
            head = 0.85
        elif bigrams(title) & bigrams(cand["head"]):
            head = 0.5
    return round(content * 0.65 + head * 0.35, 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库（默认只出报告）")
    ap.add_argument("--course", type=int, default=0, help="只处理某门课")
    ap.add_argument("--min-score", type=float, default=0.55)
    ap.add_argument("--margin", type=float, default=0.08)
    ap.add_argument("--rebind", action="store_true", help="已有绑定也重算")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少条（调试用）")
    args = ap.parse_args()

    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"), params.get("dbname"))
    print(f"模式 {'APPLY（会写库）' if args.apply else 'DRY-RUN（不写库）'}"
          f" · min_score={args.min_score} margin={args.margin}")

    index = build_doc_index()
    print("有资料的课程：", {cid: len(v) for cid, v in index.items()} or "（无）")

    entries = KnowledgeEntry.objects.filter(deleted_at__isnull=True)
    if args.course:
        entries = entries.filter(course_id=args.course)
    entries = entries.order_by("id")

    bound_ids = set(
        KnowledgeEntryBlockRef.objects.values_list("entry_id", flat=True)
    )
    node_courses: dict[int, set[int]] = defaultdict(set)
    for row in KnowledgeEntryNode.objects.values("entry_id", "node__course_id"):
        if row["node__course_id"]:
            node_courses[row["entry_id"]].add(row["node__course_id"])

    buckets: dict[str, list[dict]] = defaultdict(list)
    by_course: Counter = Counter()
    processed = 0
    written = 0

    for entry in entries.iterator(chunk_size=200):
        processed += 1
        if args.limit and processed > args.limit:
            break
        if entry.id in bound_ids and not args.rebind:
            buckets["ALREADY"].append({"entry": entry})
            by_course[(entry.course_id, "ALREADY")] += 1
            continue
        courses = set(node_courses.get(entry.id) or set())
        if not courses:
            courses = {entry.course_id} if entry.course_id else set()
        docs = [d for cid in courses for d in index.get(cid, [])]
        if not docs:
            buckets["NO_SOURCE"].append({"entry": entry})
            by_course[(entry.course_id, "NO_SOURCE")] += 1
            continue

        entry_grams = bigrams(entry.content)
        scored: list[tuple[float, dict]] = []
        for doc in docs:
            for cand in doc["blocks"]:
                scored.append((score_block(entry, entry_grams, cand), cand))
        scored.sort(key=lambda x: -x[0])
        top = scored[0] if scored else (0.0, None)
        second = scored[1][0] if len(scored) > 1 else 0.0

        if top[0] < args.min_score:
            buckets["LOW"].append({"entry": entry, "score": top[0]})
            by_course[(entry.course_id, "LOW")] += 1
            continue
        if top[0] - second < args.margin:
            buckets["AMBIGUOUS"].append({
                "entry": entry, "score": top[0], "second": second,
            })
            by_course[(entry.course_id, "AMBIGUOUS")] += 1
            continue

        block = top[1]["block"]
        buckets["READY"].append({
            "entry": entry, "score": top[0], "second": second,
            "block": block,
        })
        by_course[(entry.course_id, "READY")] += 1
        if args.apply:
            try:
                with transaction.atomic():
                    KnowledgeEntryBlockRef.objects.get_or_create(
                        entry=entry, block=block,
                        defaults={
                            "org_id": entry.org_id,
                            "weight": round(top[0], 2),
                            "seq": block.seq,
                            "info_points": [],
                        },
                    )
                written += 1
            except Exception as exc:  # noqa: BLE001
                buckets["WRITE_FAILED"].append({"entry": entry, "error": str(exc)[:120]})

    total = sum(len(v) for v in buckets.values())
    print(f"\n共扫描 {processed} 条（在读 {total}）：")
    for key in ("READY", "AMBIGUOUS", "LOW", "NO_SOURCE", "ALREADY", "WRITE_FAILED"):
        print(f"  {key:<12} {len(buckets[key])}")

    print("\n按课程 × 结论：")
    for (cid, key), n in sorted(by_course.items(), key=lambda x: (x[0][0] or 0, x[0][1])):
        print(f"  课程 {cid if cid else '（空）':<8} {key:<12} {n}")

    print("\nREADY 样例（前 8 条）：")
    for row in buckets["READY"][:8]:
        e, b = row["entry"], row["block"]
        print(f"  - {e.id} [{row['score']:.2f}/{row['second']:.2f}] "
              f"{(e.title or e.content[:16])[:28]!r} → 块 {b.document_id}#{b.seq} "
              f"{(b.heading_path or '')[-24:]!r}")

    print("\nAMBIGUOUS 样例（前 5 条，多义不绑）：")
    for row in buckets["AMBIGUOUS"][:5]:
        e = row["entry"]
        print(f"  - {e.id} [{row['score']:.2f}/{row['second']:.2f}] "
              f"{(e.title or e.content[:16])[:36]!r}")

    if not args.apply:
        print("\n[DRY-RUN] 未写库。确认无误后加 --apply 执行。")
    else:
        print(f"\n[APPLY] 新写入 BlockRef {written} 条。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
