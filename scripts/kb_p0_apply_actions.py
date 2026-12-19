"""P0 段动作执行：通过真实 HTTP `/documents/{id}/apply/` 分批产草稿卡/重构候选。

与 `kb_p0_segment_actions.py` 分开：判定动作是第一步，先抽检动作准确率；
只有抽检通过后才调用这里（每个 NEW 会再调模型写卡，每个 UPDATE 会调模型
产重构候选，都是真钱）。脚本只选 `applied_at IS NULL` 的 NEW/UPDATE，
每批显式传 `segment_ids`（最多 limit 段），失败即停，不自动重试付费调用。

用法：
    python scripts/kb_p0_apply_actions.py --doc-id 322 --task-code JXJC-C01-T01 --run
    python scripts/kb_p0_apply_actions.py --doc-id 322 --run   # 整份资料
缺省只打印待执行段，不调接口。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from apps.knowledge.models import KnowledgeDocument, KnowledgeDocumentSegment, Task  # noqa: E402
from apps.knowledge.segments import segment_task_map, segments_of  # noqa: E402

BASE = "http://127.0.0.1:8001"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http(method: str, path: str, body: dict | None = None, token: str = "") -> tuple[int, dict]:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    try:
        with OPENER.open(req, timeout=600) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"message": raw[:500]}


def _login() -> str:
    from devcreds import admin_pass, admin_user

    password = admin_pass or os.environ.get("PASS", "")
    if not password:
        raise SystemExit("未找到本机开发管理员口令（scripts/.devcreds.local）")
    code, data = _http("POST", "/api/v1/auth/login/", {
        "username": admin_user, "password": password,
    })
    token = ((data.get("data") or {}).get("access_token") if isinstance(data, dict) else None)
    if code != 200 or not token:
        raise SystemExit(f"管理员登录失败 HTTP {code}: {str(data)[:300]}")
    return token


def _pending(doc: KnowledgeDocument, task: Task | None) -> list[int]:
    segs = segments_of(doc)
    if task is not None:
        mapping = segment_task_map(doc, segments=segs)
        segs = [s for s in segs if mapping.get(s.pk) == task.pk]
    return [
        s.pk for s in segs
        if s.action in ("NEW", "UPDATE") and s.applied_at is None
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--doc-id", type=int, required=True)
    ap.add_argument("--task-code", default="")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--out", default=str(ROOT / "artifacts" / "p0_segment_actions" / "apply_runs.jsonl"))
    args = ap.parse_args()
    if not (1 <= args.limit <= 20):
        raise SystemExit("--limit 必须在 1..20（服务端硬上限）")
    logging.getLogger("apps").setLevel(logging.WARNING)

    doc = KnowledgeDocument.objects.filter(pk=args.doc_id, deleted_at__isnull=True).first()
    if doc is None:
        raise SystemExit(f"资料 #{args.doc_id} 不存在")
    task = None
    if args.task_code:
        task = Task.objects.filter(
            code=args.task_code, course_id=doc.course_id, deleted_at__isnull=True,
        ).first()
        if task is None:
            raise SystemExit(f"任务 {args.task_code} 不属于资料 #{doc.pk} 的课程")
    pending = _pending(doc, task)
    print(
        f"doc#{doc.pk} {doc.title} · task={args.task_code or '整份资料'} · "
        f"待执行 NEW/UPDATE {len(pending)} 段 · mode={'RUN' if args.run else 'DRY-RUN'}",
        flush=True,
    )
    if not args.run or not pending:
        return 0
    token = _login()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    totals = {"created": 0, "rewrites": 0, "skipped": 0, "failed": 0, "batches": 0}
    while True:
        pending = _pending(doc, task)
        if not pending:
            break
        ids = pending[:args.limit]
        started = time.monotonic()
        print(f"  POST apply segment_ids={ids} …", flush=True)
        code, body = _http(
            "POST", f"/api/v1/knowledge/documents/{doc.pk}/apply/",
            {"segment_ids": ids, "limit": args.limit}, token,
        )
        data = body.get("data") if isinstance(body, dict) else None
        elapsed = round(time.monotonic() - started, 2)
        if code != 200 or not isinstance(data, dict):
            print(f"HTTP {code}: {str(body)[:500]}", flush=True)
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": datetime.now(dt_timezone.utc).isoformat(),
                    "document_id": doc.pk, "task_code": args.task_code or None,
                    "segment_ids": ids, "http": code, "error_body": body,
                    "elapsed_s": elapsed,
                }, ensure_ascii=False) + "\n")
            return 1
        for key in ("created", "rewrites", "skipped", "failed"):
            totals[key] += len(data.get(key) or [])
        totals["batches"] += 1
        rec = {
            "ts": datetime.now(dt_timezone.utc).isoformat(),
            "document_id": doc.pk, "task_code": args.task_code or None,
            "segment_ids": ids, "http": code, "elapsed_s": elapsed,
            **data,
        }
        with out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(
            f"    {elapsed}s · created={len(data.get('created') or [])} "
            f"rewrites={len(data.get('rewrites') or [])} "
            f"skipped={len(data.get('skipped') or [])} "
            f"failed={len(data.get('failed') or [])} · remaining={data.get('remaining')}",
            flush=True,
        )
        for item in data.get("failed") or []:
            print(f"    ! 段 {item.get('ordinal')} {item.get('action')}: {item.get('reason')}", flush=True)
        if data.get("failed"):
            print("有失败段，已停止自动续批；查清后重跑只处理仍未 applied 的段。", flush=True)
            print("TOTALS", totals, flush=True)
            return 2
        if not any(data.get(k) for k in ("created", "rewrites", "skipped")):
            print("本批无任何落地产物，停止避免重复扣费。", flush=True)
            return 2
    print("TOTALS", totals, flush=True)
    from django.db.models import Count
    from apps.knowledge.models import KnowledgeDocumentSegment as S
    print(
        "DB doc remaining NEW/UPDATE", S.objects.filter(
            document_id=doc.pk, action__in=["NEW", "UPDATE"], applied_at__isnull=True,
        ).count(),
        "| status/action counts",
        list(S.objects.filter(document_id=doc.pk).values("action", "status")
             .annotate(n=Count("id"), applied=Count("id", filter=django.db.models.Q(applied_at__isnull=False)))),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
