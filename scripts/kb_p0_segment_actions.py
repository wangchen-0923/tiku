"""P0 段动作点火：按任务分批、可断点续跑地让模型判定每段 NEW/UPDATE/SKIP。

这里不另写一套模型调用：
    `KnowledgeLibraryService.parse_document_candidates(segment_ids=...)`
仍走 `parse_kb_document` 的唯一网关（脱敏、路由、计量、schema 校验都在里面）。
本脚本只负责：
  1. 把段按教材任务分组（归一版教材按章标题 + 任务中文序号映射）；
  2. 只取仍为 PENDING 的段，每 `--chunk-size` 段落一次库；
  3. 每块写一行 JSONL 证据，中断后重跑自动跳过已判定段；
  4. 不自动 apply（apply 会再次调模型产卡/重构候选，必须人工看动作质量后再跑）。

用法：
    python scripts/kb_p0_segment_actions.py                 # 只打印计划，不调模型
    python scripts/kb_p0_segment_actions.py --run --doc-id 322 --task-code JXJC-C01-T01
    python scripts/kb_p0_segment_actions.py --run            # 所有仍有 PENDING 的资料

★ 先单任务、抽检、再放量。脚本默认 dry-run，防止手滑把 1222 段全送模型。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import traceback
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.db import close_old_connections, connection  # noqa: E402

from apps.common.exceptions import ValidationFailed  # noqa: E402
from apps.knowledge.library_service import KnowledgeLibraryService  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeDocumentSegment,
    KnowledgeNode,
    Task,
)
from apps.knowledge.segments import segment_task_map, segments_of  # noqa: E402


def _pending(segs: list[KnowledgeDocumentSegment]) -> list[KnowledgeDocumentSegment]:
    return [
        s for s in segs
        if s.status == "PENDING" or s.action == "PENDING"
    ]


def _task_nodes(doc: KnowledgeDocument, task: Task) -> list[int]:
    """任务范围的知识点，给模型做候选池种子。

    仅在该资料没有挂机构/文档级知识点时使用；已有挂点时沿用原口径。
    """
    linked = list(
        KnowledgeDocumentNode.objects.filter(document_id=doc.pk)
        .values_list("node_id", flat=True)
    )
    if linked:
        return linked
    return list(
        KnowledgeNode.objects.for_org(doc.org_id)
        .filter(task_id=task.pk, deleted_at__isnull=True)
        .order_by("id")
        .values_list("id", flat=True)
    )


def _groups(doc: KnowledgeDocument, segments: list[KnowledgeDocumentSegment]):
    """返回 [(task_or_none, segments)]。

    归一版教材的 heading_path 可确定地按章节名 + 任务中文序号映射到 Task。
    不具备该结构的旧资料退回整份资料（不按名字猜）。
    """
    try:
        mapping = segment_task_map(doc, segments=segments)
    except ValidationFailed as exc:
        # 旧/短资料没有统一章节标题；退回整份资料。调用方打印原因，
        # 不用它假装"按任务"。
        return [(None, segments, f"整份资料（{exc.detail}）")]
    tasks = {
        t.pk: t for t in Task.objects.filter(
            course_id=doc.course_id, deleted_at__isnull=True,
        ).select_related("chapter")
    }
    by_task: dict[int, list[KnowledgeDocumentSegment]] = {}
    for seg in segments:
        tid = mapping.get(seg.pk)
        if tid is not None:
            by_task.setdefault(tid, []).append(seg)
    out = []
    for tid, tsegs in by_task.items():
        task = tasks.get(tid)
        if task is None:
            raise ValidationFailed(detail=f"段任务映射到了不存在的任务 {tid}")
        out.append((task, tsegs, task.code or f"task#{task.pk}"))
    # 不在映射里的段不能静默丢掉：单列一组，退整份资料，以免 1222 永远缺尾。
    mapped = {s.pk for _t, xs, _l in out for s in xs}
    unmapped = [s for s in segments if s.pk not in mapped]
    if unmapped:
        raise ValidationFailed(detail=(
            f"有 {len(unmapped)} 段未能映射到任务（ordinal "
            f"{[s.ordinal for s in unmapped[:8]]}），拒绝静默跳过"
        ))
    return out


def build_plan(*, doc_id: int | None, task_code: str) -> list[dict]:
    plan: list[dict] = []
    qs = KnowledgeDocument.objects.filter(deleted_at__isnull=True).order_by("id")
    if doc_id is not None:
        qs = qs.filter(pk=doc_id)
    for doc in qs:
        segs = segments_of(doc)
        if not segs:
            continue
        for task, tsegs, label in _groups(doc, segs):
            if task_code and (
                task is None or (task.code or "") != task_code
            ):
                continue
            pending = _pending(tsegs)
            if not pending:
                continue
            hints = _task_nodes(doc, task) if task is not None else None
            plan.append({
                "doc": doc,
                "task": task,
                "label": label,
                "segments": pending,
                "hints": hints,
            })
    return plan


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="真正调模型；缺省只打印计划")
    ap.add_argument("--doc-id", type=int, default=None)
    ap.add_argument("--task-code", default="", help="例如 JXJC-C01-T01")
    ap.add_argument("--chunk-size", type=int, default=8)
    ap.add_argument("--max-chunks", type=int, default=0, help="0=不限")
    ap.add_argument("--operator-id", type=int, default=1)
    ap.add_argument(
        "--out", default=str(ROOT / "artifacts" / "p0_segment_actions" / "runs.jsonl"),
    )
    args = ap.parse_args()
    if args.chunk_size < 1 or args.chunk_size > 40:
        raise SystemExit("--chunk-size 必须在 1..40（服务端单批硬上限=40）")

    params = connection.get_connection_params()
    print(
        f"DB={params.get('host')}:{params.get('port')}/{params.get('dbname')} "
        f"mode={'RUN' if args.run else 'DRY-RUN'}",
        flush=True,
    )
    logging.getLogger("apps").setLevel(logging.WARNING)

    plan = build_plan(doc_id=args.doc_id, task_code=args.task_code)
    total_pending = sum(len(x["segments"]) for x in plan)
    print(
        f"待判定 {total_pending} 段，{len(plan)} 个批次；"
        f"chunk_size={args.chunk_size}",
        flush=True,
    )
    for x in plan[:8]:
        doc = x["doc"]
        print(
            f"  doc#{doc.pk} {x['label']} · PENDING {len(x['segments'])} · "
            f"ordinal {x['segments'][0].ordinal}..{x['segments'][-1].ordinal} · "
            f"hints={len(x['hints'] or [])}",
            flush=True,
        )
    if len(plan) > 8:
        print(f"  … 其余 {len(plan) - 8} 个批次", flush=True)
    if not args.run:
        print("DRY-RUN：未调模型、未写库。加 --run 才执行。", flush=True)
        return 0
    if not plan:
        print("没有 PENDING 段。", flush=True)
        return 0

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    chunks_done = 0
    failed_chunks = 0

    for group in plan:
        doc: KnowledgeDocument = group["doc"]
        task: Task | None = group["task"]
        pending: list[KnowledgeDocumentSegment] = group["segments"]
        hints = group["hints"]
        chunks = [
            pending[i:i + args.chunk_size]
            for i in range(0, len(pending), args.chunk_size)
        ]
        print(
            f"\n== doc#{doc.pk} {doc.title} · {group['label']} · "
            f"{len(pending)} 段 / {len(chunks)} 批 ==",
            flush=True,
        )
        for idx, chunk in enumerate(chunks, 1):
            if args.max_chunks and chunks_done >= args.max_chunks:
                print("达到 --max-chunks，停止。", flush=True)
                _summary()
                return 0
            close_old_connections()
            ids = [s.pk for s in chunk]
            ordinals = [s.ordinal for s in chunk]
            batch_ref = (
                f"p0-doc{doc.pk}-"
                f"{task.code if task else 'all'}-"
                f"o{ordinals[0]:04d}-o{ordinals[-1]:04d}"
            )
            rec = {
                "ts": datetime.now(dt_timezone.utc).isoformat(),
                "document_id": doc.pk,
                "task_id": task.pk if task else None,
                "task_code": task.code if task else None,
                "batch_ref": batch_ref,
                "segment_ids": ids,
                "ordinals": ordinals,
                "node_hints": list(hints or []),
            }
            started = time.monotonic()
            print(
                f"  [{idx}/{len(chunks)}] ord {ordinals[0]}..{ordinals[-1]} "
                f"({len(ids)} 段) → 调模型…",
                flush=True,
            )
            try:
                data = KnowledgeLibraryService.parse_document_candidates(
                    org_id=doc.org_id,
                    document_id=doc.pk,
                    operator_id=args.operator_id,
                    node_hints=hints,
                    batch_ref=batch_ref,
                    segment_ids=ids,
                )
                actions = {
                    int(a["section_no"]): a.get("action")
                    for a in (data.get("section_actions") or [])
                }
                errors = [
                    {
                        "section_no": e.get("section_no"),
                        "code": e.get("code"),
                        "detail": (e.get("detail") or "")[:160],
                    }
                    for e in (data.get("errors") or [])
                ]
                ai = data.get("ai") or {}
                rec.update({
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "parse_status": data.get("parse_status"),
                    "actions": {str(k): actions[k] for k in sorted(actions)},
                    "errors": errors,
                    "candidates": len(data.get("candidates") or []),
                    "match_review": data.get("match_review"),
                    "cost_yuan_total": ai.get("cost_yuan_total"),
                    "status_counts": ai.get("status_counts"),
                })
                # 回读这些段，以数据库为事实源写证据（不信内存返回）。
                rows = list(
                    KnowledgeDocumentSegment.objects.filter(pk__in=ids)
                    .order_by("ordinal")
                    .values("id", "ordinal", "status", "action", "candidate_count",
                            "matched_entry_id", "applied_at")
                )
                rec["rows"] = [
                    {**r, "applied_at": r["applied_at"].isoformat() if r["applied_at"] else None}
                    for r in rows
                ]
                chunks_done += 1
                if errors:
                    failed_chunks += 1
                counts: dict[str, int] = {}
                for r in rows:
                    k = f"{r['status']}/{r['action']}"
                    counts[k] = counts.get(k, 0) + 1
                rec["counts"] = counts
                with out_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                print(
                    f"    {rec['elapsed_s']}s · {counts} · "
                    f"candidates={rec['candidates']} · errors={len(errors)} · "
                    f"calls={len(ai.get('calls') or [])}",
                    flush=True,
                )
                for e in errors:
                    print(f"    ! 段 {e['section_no']} {e['code']}: {e['detail']}", flush=True)
                if errors and len(errors) == len(ids):
                    # 整块全失败通常是 Key/余额/网关问题：继续只会把同样的错放大 150 倍。
                    print("整块模型调用失败，停止；修好后重跑会自动从 PENDING 段续跑。", flush=True)
                    rec["stopped"] = "all_calls_failed"
                    _summary()
                    return 2
            except Exception as exc:  # noqa: BLE001
                failed_chunks += 1
                rec.update({
                    "elapsed_s": round(time.monotonic() - started, 2),
                    "fatal": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc()[-1500:],
                })
                with out_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                print(f"    FATAL {type(exc).__name__}: {exc}", flush=True)
                traceback.print_exc()
                _summary()
                return 2
            finally:
                close_old_connections()

    _summary()
    return 1 if failed_chunks else 0


def _summary() -> None:
    from django.db.models import Count, Sum
    from apps.knowledge.models import KnowledgeDocumentSegment as S
    print("\n=== P0 段判定水位线（DB 实测）===", flush=True)
    print("status", list(S.objects.values("status").annotate(n=Count("id"))), flush=True)
    print("action", list(S.objects.values("action").annotate(n=Count("id"))), flush=True)
    print("applied", S.objects.filter(applied_at__isnull=False).count(), flush=True)
    print("candidate_count sum", S.objects.aggregate(x=Sum("candidate_count"))["x"], flush=True)
    print("PENDING", S.objects.filter(action="PENDING").count(), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
