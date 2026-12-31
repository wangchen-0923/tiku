"""清理存量孤儿与已过期历史 TaskRun 记录（幂等）。

默认只读 `--dry-run`，显式传 `--apply` 才写库：
  1. 物理删除关联业务对象已不存在（`MISSING`）的孤儿 `TaskRun`；
  2. 为已被同对象后续 `SUCCESS` 覆盖的旧 `PARTIAL`/`FAILED` 回填 `acknowledged_at`；
  3. 为仍存活但 `error` 为空的异常记录（如历史 `INGEST_AI`）补齐可读中文 `error`。

用法::
    python scripts/cleanup_orphan_task_runs.py            # 仅预览
    python scripts/cleanup_orphan_task_runs.py --apply    # 执行清理
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"
os.environ.pop("ZF_DB_ENGINE", None)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.assignment.models import Assignment  # noqa: E402
from apps.common import task_runs  # noqa: E402
from apps.common.models import TaskRun, TaskRunStatus  # noqa: E402
from apps.exam.models import ExamPaper  # noqa: E402
from apps.ingest.models import IngestBatch  # noqa: E402
from apps.knowledge.models import KnowledgeDocument, KnowledgeNode  # noqa: E402
from apps.paper.models import Paper  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402


BIZ_MODELS = {
    "ingest_batch": IngestBatch,
    "assignment": Assignment,
    "paper": Paper,
    "exam_paper": ExamPaper,
    "knowledge_node": KnowledgeNode,
    "knowledge_document": KnowledgeDocument,
    "question": Question,
}


def main() -> int:
    apply = "--apply" in sys.argv
    db = settings.DATABASES["default"]
    print(f"DB: {db['HOST']}:{db['PORT']}/{db['NAME']}  mode={'APPLY' if apply else 'DRY-RUN'}")
    if connection.vendor != "postgresql":
        print("仅支持 PostgreSQL")
        return 2

    all_runs = list(TaskRun.all_objects.all().order_by("id"))
    print(f"清理前全库 TaskRun 总数: {len(all_runs)}")
    print(
        "清理前待处理（attention_q）总数:",
        TaskRun.all_objects.filter(task_runs.attention_q()).count(),
    )

    ids_by_biz: dict[str, set[int]] = {}
    for r in all_runs:
        bt = (r.biz_type or "").lower()
        if bt in BIZ_MODELS and r.biz_id is not None:
            ids_by_biz.setdefault(bt, set()).add(int(r.biz_id))

    existing: set[tuple[str, int]] = set()
    for bt, ids in ids_by_biz.items():
        model = BIZ_MODELS[bt]
        mgr = getattr(model, "all_objects", model._base_manager)
        for pk in mgr.filter(pk__in=ids).values_list("pk", flat=True):
            existing.add((bt, int(pk)))

    orphan_ids: list[int] = []
    for r in all_runs:
        bt = (r.biz_type or "").lower()
        if bt in BIZ_MODELS and r.biz_id is not None:
            if (bt, int(r.biz_id)) not in existing:
                orphan_ids.append(r.id)

    # 已被同对象后续 SUCCESS 覆盖的旧 PARTIAL/FAILED（排除待删孤儿）
    orphan_set = set(orphan_ids)
    latest_success_id: dict[tuple[int, str, str, int], int] = {}
    for r in all_runs:
        if r.id in orphan_set:
            continue
        if r.status == TaskRunStatus.SUCCESS and r.biz_type and r.biz_id is not None:
            key = (r.org_id, r.kind, r.biz_type, int(r.biz_id))
            if r.id > latest_success_id.get(key, 0):
                latest_success_id[key] = r.id

    superseded_ids: list[int] = []
    backfill_errors: list[tuple[int, str]] = []
    for r in all_runs:
        if r.id in orphan_set:
            continue
        if r.status in (TaskRunStatus.PARTIAL, TaskRunStatus.FAILED):
            if r.acknowledged_at is None and r.biz_type and r.biz_id is not None:
                key = (r.org_id, r.kind, r.biz_type, int(r.biz_id))
                if latest_success_id.get(key, 0) > r.id:
                    superseded_ids.append(r.id)
            if not (r.error or "").strip():
                summary = task_runs.summarize_error(r)
                if summary:
                    backfill_errors.append((r.id, summary))

    print(f"拟物理删除孤儿 TaskRun: {len(orphan_ids)} 条")
    print(f"拟消解已被后续成功覆盖的旧异常: {len(superseded_ids)} 条")
    print(f"拟补齐空 error 摘要的异常记录: {len(backfill_errors)} 条")

    if not apply:
        print("DRY-RUN 结束，未修改数据库。加 --apply 执行清理。")
        return 0

    if orphan_ids:
        TaskRun.all_objects.filter(id__in=orphan_ids)._raw_delete(connection.alias)
        left = TaskRun.all_objects.filter(id__in=orphan_ids).count()
        print(f"已删除孤儿 TaskRun {len(orphan_ids)} 条，残留={left}")

    if superseded_ids:
        now = timezone.now()
        n_ack = TaskRun.all_objects.filter(
            id__in=superseded_ids, acknowledged_at__isnull=True,
        ).update(acknowledged_at=now, updated_at=now)
        print(f"已自动消解历史被覆盖异常 {n_ack} 条")

    for rid, msg in backfill_errors:
        TaskRun.all_objects.filter(pk=rid).update(error=msg[:2000])
    if backfill_errors:
        print(f"已补齐可读 error 摘要 {len(backfill_errors)} 条")

    print(f"清理后全库 TaskRun 总数: {TaskRun.all_objects.count()}")
    print(
        "清理后待处理（attention_q）总数:",
        TaskRun.all_objects.filter(task_runs.attention_q()).count(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
