"""把「卡 ↔ 原文块」迁移成「卡 ↔ 出处区间」（方案 51 S2，一次性数据修复）。

判据与做法
----------
- 现状：1 852 条 `KnowledgeEntryBlockRef` 覆盖 1 826 张卡（1 800 张 1 块、26 张 2 块、
  跨资料 0）；抽样 200 条，块文本归一后回查 `normalized_text` **200/200 精确命中**。
- 所以这是一次**确定性迁移**，不调模型：块文本 → 区间 `[start,end)` + 首 200 字摘录。
- 定位失败两级兜底：首 60 字定起点、尾 60 字定终点（`ANCHORED`）；
  仍失败落 `UNRESOLVED` 并进清单（不静默）。
- 每卡按 `weight` 取最大者为 `primary`（同权重取 seq 小者）。

安全
----
- 默认 dry-run；
- `--only-missing`（默认开）：已有出处的卡跳过，重复跑不会覆盖人工补的出处；
- 整个迁移按卡一个事务，失败一张不影响其他卡；
- 摘要写 `artifacts/entry_spans_backfill_20261206.json`。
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

from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeEntryBlockRef,
    KnowledgeEntrySourceSpan,
    KnowledgeSpanVerifyState,
)
from apps.knowledge.spans import (  # noqa: E402
    SpanError,
    _assert_quote_in_range,
    _normalized_with_map,
    locate_text,
)

REPORT = ROOT / "artifacts" / "entry_spans_backfill_20261206.json"
QUOTE_CHARS = 200


def locate_anchored(document: KnowledgeDocument, text: str) -> tuple[int, int] | None:
    """首 60 字定起点、尾 60 字定终点。任何一步失败返回 None。"""
    norm, pos = _normalized_with_map(document.normalized_text or "")
    needle, _ = _normalized_with_map(text or "")
    if len(needle) < 80:
        return None
    head, tail = needle[:60], needle[-60:]
    h = norm.find(head)
    t = norm.find(tail, h + 1) if h >= 0 else -1
    if h < 0 or t < 0:
        return None
    return pos[h], pos[t + len(tail) - 1] + 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="写库（默认 dry-run）")
    ap.add_argument("--only-missing", action="store_true", default=True)
    ap.add_argument("--include-existing", action="store_true",
                    help="连已有出处的卡一起重算（覆盖）")
    ap.add_argument("--out", default=str(REPORT))
    args = ap.parse_args()

    refs = list(
        KnowledgeEntryBlockRef.objects.select_related("block__document")
        .order_by("entry_id", "-weight", "seq", "id")
    )
    by_entry: dict[int, list[KnowledgeEntryBlockRef]] = defaultdict(list)
    for r in refs:
        by_entry[r.entry_id].append(r)

    existing = set(
        KnowledgeEntrySourceSpan.objects.values_list("entry_id", flat=True).distinct()
    )
    todo = [
        eid for eid in by_entry
        if (not args.only_missing) or args.include_existing or eid not in existing
    ]

    stats = {"entries_total": len(by_entry), "entries_todo": len(todo),
             "skipped_existing": len(by_entry) - len(todo)}
    ok = anchored = unresolved = failed = 0
    unresolved_items: list[dict] = []
    anchored_items: list[dict] = []

    for eid in todo:
        rows = by_entry[eid]
        prepared = []
        for r in rows:
            block = r.block
            doc = block.document
            if doc is None or doc.deleted_at is not None:
                prepared.append({"state": KnowledgeSpanVerifyState.UNRESOLVED,
                                 "block_id": block.pk, "document_id": None,
                                 "reason": "资料缺失或已删除"})
                continue
            text = block.text or ""
            hit = locate_text(doc, text)
            method, state = "char_offset", KnowledgeSpanVerifyState.EXACT
            if hit is None:
                hit = locate_anchored(doc, text)
                method, state = "anchor_text", KnowledgeSpanVerifyState.ANCHORED
            if hit is None:
                prepared.append({"state": KnowledgeSpanVerifyState.UNRESOLVED,
                                 "block_id": block.pk, "document_id": doc.pk,
                                 "reason": "文本无法定位"})
                continue
            start, end = hit
            quote = (doc.normalized_text or "")[start:end][:QUOTE_CHARS]
            try:
                _assert_quote_in_range(doc, start, end, quote)
            except SpanError as exc:
                prepared.append({"state": KnowledgeSpanVerifyState.UNRESOLVED,
                                 "block_id": block.pk, "document_id": doc.pk,
                                 "reason": str(exc)})
                continue
            prepared.append({
                "state": state, "method": method,
                "block_id": block.pk, "document_id": doc.pk,
                "start": start, "end": end,
                "heading_path": (block.heading_path or "")[:500],
                "quote": quote,
            })

        usable = [p for p in prepared if p["state"] != KnowledgeSpanVerifyState.UNRESOLVED]
        if not usable:
            unresolved += 1
            unresolved_items.append({"entry_id": eid,
                                     "reasons": [p.get("reason") for p in prepared]})
            continue
        usable[0]["primary"] = True
        for p in usable[1:]:
            p["primary"] = False

        if args.apply:
            try:
                with transaction.atomic():
                    KnowledgeEntrySourceSpan.objects.filter(entry_id=eid).delete()
                    now = timezone.now()
                    KnowledgeEntrySourceSpan.objects.bulk_create([
                        KnowledgeEntrySourceSpan(
                            org_id=rows[0].org_id, entry_id=eid,
                            document_id=p["document_id"],
                            start=p["start"], end=p["end"],
                            heading_path=p["heading_path"], quote=p["quote"],
                            primary=p["primary"], verify_state=p["state"],
                            method=p["method"], verified_at=now,
                        ) for p in usable
                    ])
            except Exception as exc:  # noqa: BLE001
                failed += 1
                unresolved_items.append({"entry_id": eid, "reasons": [str(exc)[:200]]})
                continue

        if any(p["state"] == KnowledgeSpanVerifyState.ANCHORED for p in usable):
            anchored += 1
            anchored_items.append({"entry_id": eid,
                                   "states": [p["state"] for p in usable]})
        else:
            ok += 1

    report = {
        "applied": args.apply,
        "stats": {**stats, "entries_exact": ok, "entries_anchored": anchored,
                  "entries_unresolved": unresolved, "entries_failed": failed,
                  "spans_written": ok + anchored if args.apply else 0},
        "anchored": anchored_items[:50],
        "unresolved": unresolved_items[:200],
    }
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(json.dumps(report["stats"], ensure_ascii=False))
    print("WROTE", args.out)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
