"""存量资料：AI 整理原文 → 重切块 → 重绑知识卡（2026-12-05）。

默认 dry-run：只调 AI 整理并报告切块数/长度，不写库。
`--apply` 才：
  1) 备份旧块与 BlockRef 到 artifacts；
  2) 新 revision 重建原文块；
  3) 按文本匹配把知识卡 BlockRef 从旧块迁到新块。

用法：
    python scripts/rebuild_source_blocks.py --all
    python scripts/rebuild_source_blocks.py --doc 322,323 --apply
    python scripts/rebuild_source_blocks.py --doc 322 --apply --force

★ 幂等：normalize_status=DONE 且未 --force 的资料会跳过；重跑只处理剩余。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")
os.environ.setdefault("ZF_DB_HOST", "127.0.0.1")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_DB_NAME", "zhifou")
os.environ.setdefault("ZF_DB_USER", "zhifou")
os.environ.setdefault("ZF_DB_PASSWORD", "zhifou")
os.environ.setdefault("ZF_DB_ENGINE", "postgres")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django

django.setup()

from apps.knowledge.library_service import KnowledgeLibraryService  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeEntryBlockRef,
    KnowledgeSourceBlock,
)
from apps.knowledge.source_normalizer import normalize_text  # noqa: E402

ORG_ID = 1
USER_ID = 1
OUT_DIR = Path("D:/tiku/artifacts")


def backup_document(doc: KnowledgeDocument) -> Path:
    blocks = list(
        KnowledgeSourceBlock._base_manager
        .filter(document_id=doc.pk)
        .values("id", "seq", "revision", "text", "char_count", "deleted_at")
    )
    refs = list(
        KnowledgeEntryBlockRef.objects.for_org(ORG_ID)
        .filter(block__document_id=doc.pk)
        .values("id", "entry_id", "block_id", "weight", "seq")
    )
    path = OUT_DIR / f"source_blocks_backup_{doc.pk}_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({
        "document": {
            "id": doc.pk, "title": doc.title,
            "current_revision": doc.current_revision,
            "full_text_sha256": doc.full_text_sha256,
        },
        "blocks": blocks,
        "refs": refs,
    }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", help="逗号分隔的资料 id")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--out",
                    default="D:/tiku/artifacts/source_blocks_rebuild_20261205.json")
    ap.add_argument("--dump-dir",
                    default="D:/tiku/artifacts/normalized_docs")
    ap.add_argument(
        "--use-normalized", action="store_true",
        help="复用 --dump-dir 里已生成的 doc_<id>.md，不重新调用模型",
    )
    args = ap.parse_args()

    if not args.all and not args.doc:
        ap.error("必须给 --doc 或 --all")
    qs = KnowledgeDocument.objects.for_org(ORG_ID).filter(deleted_at__isnull=True)
    if args.doc:
        ids = [int(x) for x in args.doc.split(",") if x.strip()]
        qs = qs.filter(pk__in=ids)
    docs = list(qs.order_by("id"))

    report = []
    for doc in docs:
        if (
            not args.force
            and doc.normalize_status == "DONE"
            and (doc.normalized_text or "").strip()
        ):
            print(f"[{doc.pk}] SKIP 已整理（normalize_status=DONE）")
            report.append({"document_id": doc.pk, "status": "skipped"})
            continue
        raw = doc.full_text or ""
        if not raw.strip():
            print(f"[{doc.pk}] SKIP 无抽取全文")
            report.append({"document_id": doc.pk, "status": "empty"})
            continue

        print(f"\n[{doc.pk}] {doc.title} · {len(raw)} 字 · rev {doc.current_revision}")
        if args.use_normalized:
            dump = Path(args.dump_dir) / f"doc_{doc.pk}.md"
            if not dump.exists():
                print(f"  SKIP 没有已生成整理稿：{dump}")
                report.append({
                    "document_id": doc.pk, "status": "missing_normalized",
                })
                continue
            cleaned = dump.read_text(encoding="utf-8")
            normalized = {
                "text": cleaned, "parts": 0, "warnings": [],
                "changes": ["复用已审阅整理稿"],
            }
        else:
            try:
                normalized = normalize_text(
                    org_id=ORG_ID, text=raw, title=doc.title,
                    operator_id=USER_ID, business_id=doc.pk,
                )
            except Exception as exc:  # noqa: BLE001
                print("  FAIL", exc)
                report.append({
                    "document_id": doc.pk, "status": "ai_failed",
                    "error": str(exc)[:300],
                })
                continue

        cleaned = normalized["text"]
        dump_dir = Path(args.dump_dir)
        dump_dir.mkdir(parents=True, exist_ok=True)
        dump = dump_dir / f"doc_{doc.pk}.md"
        dump.write_text(cleaned, encoding="utf-8")
        print(f"  整理：{normalized['parts']} 片 → {len(cleaned)} 字"
              f"（原 {len(raw)}） warnings={len(normalized['warnings'])}"
              f" → {dump}")
        item = {
            "document_id": doc.pk,
            "title": doc.title,
            "status": "dry_run" if not args.apply else "applied",
            "raw_chars": len(raw),
            "cleaned_chars": len(cleaned),
            "parts": normalized["parts"],
            "changes": normalized["changes"][:20],
            "warnings": normalized["warnings"][:20],
        }
        if not args.apply:
            print("  DRY-RUN 未写库")
            report.append(item)
            continue

        backup = backup_document(doc)
        old_rev = doc.current_revision
        try:
            rebuilt = KnowledgeLibraryService.reextract_document(
                org_id=ORG_ID, document_id=doc.pk, full_text=cleaned,
                raw_full_text=raw, normalized=True,
            )
            rebind = KnowledgeLibraryService.rebind_entries_after_reextract(
                org_id=ORG_ID, document_id=doc.pk,
                from_revision=old_rev, to_revision=old_rev + 1,
                dry_run=False,
            )
        except Exception as exc:  # noqa: BLE001
            print("  APPLY FAIL", exc)
            item["status"] = "apply_failed"
            item["error"] = str(exc)[:300]
            report.append(item)
            continue

        item.update({
            "backup": str(backup),
            "new_revision": rebuilt.get("revision"),
            "block_count": rebuilt.get("block_count"),
            "rebind": rebind,
        })
        print(f"  APPLIED rev {old_rev}→{old_rev + 1}，"
              f"{rebuilt.get('block_count')} 块；"
              f"重绑 {rebind['rebound']}/{rebind['entries']} 卡，"
              f"未匹配 {len(rebind['unmapped'])}")
        report.append(item)

    Path(args.out).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(f"\nWROTE {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
