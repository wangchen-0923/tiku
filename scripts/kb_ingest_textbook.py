"""教材归一版 docx → KnowledgeDocument + 原文块（P2）。

    python scripts/kb_ingest_textbook.py --course JXJC \
      --docx tmp/机械基础-归一版.docx --manifest tmp/机械基础-归一清单.json --apply

链路与 HTTP 上传完全同一条（不为脚本另开旁路）：

    extract_document() → MediaService.upload_directly(KNOWLEDGE_ATTACH)
      → KnowledgeLibraryService.create_document() → extract_and_chunk()

★ 页码不靠 `page_char_counts` 估算：docx 没有分页符，估算出来的页码只是
  「按累计字数猜的页」。这里在切块完成后，按**归一版 docx 的实际 Word 页序**
  逐块写 `page_no`（清单里每段带 page，块起点 offset → 行号 → page）。
  所以 `page_no` 的语义是「打开这份资料的第 N 页」，不是印刷页码——
  印刷页码与本版 docx 的分页并不一致（实测 22 个任务页差 -1～-17 页）。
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
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.knowledge.extract import extract_document  # noqa: E402
from apps.knowledge.library_service import KnowledgeLibraryService  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeDocument, KnowledgeSourceBlock,
)
from apps.media.services import MediaService  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True)
    ap.add_argument("--docx", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--title", default="")
    ap.add_argument("--org-id", type=int, default=1)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", default="")
    args = ap.parse_args()

    # ★ 同一 code 可能有多份（副本/归档），必须显式排掉归档并断言唯一：
    #   实测 id=1704「机械基础·我的」是 id=1 的 MOUNT 副本，已 ARCHIVED。
    qs = Course.objects.filter(
        code=args.course, org_id=args.org_id,
    ).exclude(status="ARCHIVED").order_by("id")
    if qs.count() != 1:
        raise SystemExit(
            f"课程 {args.course} 在 org={args.org_id} 命中 {qs.count()} 条，"
            "无法唯一确定归属：" + "、".join(f"{c.pk}:{c.name}" for c in qs)
        )
    course = qs.first()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    items = manifest["items"]
    data = Path(args.docx).read_bytes()
    title = args.title or f"{course.name}（教材·归一版）"

    from apps.accounts.models import User
    admin = User.objects.filter(username="admin").first()
    created_by = admin.id if admin else None

    print(f"课程 {course.code} id={course.pk} 文件 {len(data)/1024:.0f}KB 段 {len(items)}")
    if not args.apply:
        ex = extract_document(Path(args.docx).name, data)
        print(f"dry-run 抽取 {ex.char_count} 字 / 段 {ex.paragraph_count} / 图 {ex.image_count}")
        from apps.knowledge.import_service import split_document
        secs = split_document(ex.text)
        print(f"dry-run 切块 {len(secs)} 块；首块 {secs[0].heading_path[:60]}")
        return

    with transaction.atomic():
        asset = MediaService.upload_directly(
            org_id=args.org_id, kind="KNOWLEDGE_ATTACH",
            filename=Path(args.docx).name, data=data,
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            created_by_id=created_by,
        )
        kdoc = KnowledgeLibraryService.create_document(
            org_id=args.org_id, asset=asset, title=title,
            source_filename=Path(args.docx).name,
            created_by_id=created_by, visibility="ORG", course=course,
        )
    docx_extract = extract_document(Path(args.docx).name, data)
    result = KnowledgeLibraryService.extract_and_chunk(
        org_id=args.org_id, document_id=kdoc.pk, full_text=docx_extract.text,
    )
    kdoc.refresh_from_db()
    print(f"资料 id={kdoc.pk} 块 {result['block_count']} 字 {kdoc.char_count}")

    # ── 逐块写页码 ──
    full_text = kdoc.full_text or ""
    line_starts = [0]
    for i, ch in enumerate(full_text):
        if ch == "\n":
            line_starts.append(i + 1)
    pages = [it["page"] for it in items]
    assert len(line_starts) == len(items), (
        f"行数 {len(line_starts)} 与清单段数 {len(items)} 不一致——"
        "归一版 docx 与清单不是同一份文本，页码会整体错位"
    )

    blocks = list(KnowledgeSourceBlock.objects.filter(
        document=kdoc, revision=kdoc.current_revision, deleted_at__isnull=True,
    ).order_by("seq"))
    changed = 0
    per_task = defaultdict(int)
    for b in blocks:
        idx = bisect.bisect_right(line_starts, b.start_offset) - 1
        idx = max(0, min(idx, len(pages) - 1))
        page = pages[idx]
        if b.page_no != page:
            b.page_no = page
            b.save(update_fields=["page_no", "updated_at"])
            changed += 1
        path = (b.heading_path or "").split(" / ")
        key = path[1] if len(path) > 1 else (path[0] if path else "(无标题)")
        per_task[key] += 1

    null_pages = KnowledgeSourceBlock.objects.filter(
        document=kdoc, revision=kdoc.current_revision, deleted_at__isnull=True,
        page_no__isnull=True,
    ).count()

    report = {
        "course": course.code, "document_id": kdoc.pk, "title": title,
        "blocks": len(blocks), "pages_filled": changed, "page_null": null_pages,
        "page_min": min((b.page_no or 0) for b in blocks),
        "page_max": max((b.page_no or 0) for b in blocks),
        "per_task": dict(sorted(per_task.items())),
        "char_count": kdoc.char_count,
        "full_text_sha256": kdoc.full_text_sha256,
    }
    print(json.dumps({k: v for k, v in report.items() if k != "per_task"},
                     ensure_ascii=False, indent=1))
    print("每任务块数：")
    for k, v in report["per_task"].items():
        print(f"  {v:>3}  {k}")
    if args.report:
        Path(args.report).write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print("报告写入", args.report)


if __name__ == "__main__":
    main()
