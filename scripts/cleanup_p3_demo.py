"""清理 P3 截图演示数据（按登记 id、幂等、可重复跑）。

★★ 背景：`prepare_p3_demo.py` 为截图造的演示题/知识卡会**污染验收基线**：
   - `verify_knowledge_import_extract_api.py` 硬编码 entry=3182，演示卡让它变 3183；
   - `verify_question_mark.py` 从 mark-queue 取队首题，演示题（DRAFT）排第一；
   - `verify_questionbank_h5.py` 取到的题没有选项。
   这些都是造数残留，不是产品 bug。

★★ 安全约束（用户铁律）：
   - 只删 `artifacts/p3_demo.json` 里**登记的 id**，绝不按标题/前缀批量删；
   - 默认 dry-run，显式 `--apply` 才写库；
   - 逐个打印将被删的实体与关联，事务内删除，幂等可重跑；
   - 删除顺序：子表（证据/引用/块引用/版本/节点链接）→ 父（题目/条目）；
   - 连库先打印 host:port/dbname，ZF_DB_PORT 显式 15433。

用法：
    python scripts/cleanup_p3_demo.py            # 预览
    python scripts/cleanup_p3_demo.py --apply    # 执行
截图前重建：python scripts/prepare_p3_demo.py
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    KnowledgeEntry,
    KnowledgeEntryBlockRef,
    KnowledgeEntryNode,
    KnowledgeEntryVersion,
    QuestionEntryRef,
    QuestionEvidenceRef,
)
from apps.questionbank.models import Question  # noqa: E402

MANIFEST = os.path.join(ROOT, "artifacts", "p3_demo.json")


def main() -> None:
    apply = "--apply" in sys.argv
    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"), params.get("dbname"))
    if not os.path.exists(MANIFEST):
        print(f"无演示清单 {MANIFEST}，无需清理")
        return
    with open(MANIFEST, encoding="utf-8") as fh:
        ids = json.load(fh)
    qid, eid = ids.get("question_id"), ids.get("entry_id")
    print(f"清单：question={qid} entry={eid}")

    q = Question.objects.filter(pk=qid).first() if qid else None
    e = KnowledgeEntry.objects.filter(pk=eid).first() if eid else None
    if q is None and e is None:
        print("演示实体均不存在（已清理），幂等返回")
        return

    qrefs = list(QuestionEntryRef.objects.filter(question_id=qid)) if q else []
    evid = QuestionEvidenceRef.objects.filter(
        question_ref__in=qrefs).count() if qrefs else 0
    brefs = KnowledgeEntryBlockRef.objects.filter(entry_id=eid).count() if e else 0
    vers = KnowledgeEntryVersion.objects.filter(entry_id=eid).count() if e else 0
    enodes = KnowledgeEntryNode.objects.filter(entry_id=eid).count() if e else 0
    print(
        f"  题目={bool(q)} 条目={bool(e)} qrefs={len(qrefs)} evid={evid} "
        f"blockrefs={brefs} versions={vers} entry_nodes={enodes}"
    )
    if not apply:
        print("DRY-RUN：未写库；要执行请加 --apply")
        return

    with transaction.atomic():
        if qrefs:
            QuestionEvidenceRef.objects.filter(
                question_ref__in=qrefs).delete()
            QuestionEntryRef.objects.filter(pk__in=[r.pk for r in qrefs]).delete()
        if e:
            KnowledgeEntryBlockRef.objects.filter(entry_id=eid).delete()
            KnowledgeEntryNode.objects.filter(entry_id=eid).delete()
            KnowledgeEntryVersion.objects.filter(entry_id=eid).delete()
        if q:
            q.hard_delete()
        if e:
            e.hard_delete()
    print("APPLIED：演示数据已清理（幂等，可用于截图前重建）")


if __name__ == "__main__":
    main()
