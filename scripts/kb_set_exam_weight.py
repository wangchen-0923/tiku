"""P5 · 按课时比例回填知识点考纲权重 + 题库标签对账。

    python scripts/kb_set_exam_weight.py [--apply]

口径（可判定，写在报告里）：

  1. 字段 help_text 原文就是「学情组卷加权用；建议教研按课时比例填」。
     库里没有课时表，用**教材页数**做课时代理（页数/课时在项目式教材里近似同构），
     任务页范围取自本次入库的原文块页码（`max(page)-min(page)+1`）。
  2. 任务权重 = 该任务页数 ÷ 全课程任务平均页数；任务内各点均分同一权重。
  3. 结果夹到 [0.20, 9.99]，两位小数——两位是模型 `decimal_places=2` 的硬约束。
  4. 只改 `exam_weight`，不动 `sort_order` / `seq_in_task` / 编码。

题库标签对账（只读）：总条数、来源分布、覆盖率、无标签题数，
  用于证明「本次没有动题目标签」。
"""

from __future__ import annotations

import argparse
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

from django.db import connection, transaction  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeNode, KnowledgeSourceBlock, Task,
)

DOCS = {"JXJC": 322, "LJCL": 323}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    for code, doc_id in DOCS.items():
        course = Course.objects.filter(code=code).exclude(status="ARCHIVED").order_by("id").first()
        # ★ 页范围按**块→任务映射**算，不按任务名匹配：
        #   「拆装一级齿轮减速器——销、螺纹、键连接」与「……——轴承的分类及应用」
        #   前 8 个字完全相同，按名字匹配会让四个任务共用同一段页范围
        #   （实测四个任务都算出 28 页 / 权重 3.56）。
        map_path = ROOT / f"tmp/{code}_block_task_map.json"
        payload = json.loads(map_path.read_text(encoding="utf-8"))
        span: dict[str, list[int]] = {}
        for task_code, seqs in payload["map"].items():
            pages = list(KnowledgeSourceBlock.objects.filter(
                document_id=doc_id, revision=payload.get("revision"),
                seq__in=seqs, deleted_at__isnull=True,
            ).values_list("page_no", flat=True))
            pages = [p for p in pages if p is not None]
            if pages:
                span[task_code] = [min(pages), max(pages)]
        sizes = {k: v[1] - v[0] + 1 for k, v in span.items()}
        avg = sum(sizes.values()) / max(1, len(sizes))
        print(f"\n{code}: {len(sizes)} 个任务有页范围，平均 {avg:.1f} 页/任务")
        tasks = list(Task.objects.filter(course=course, deleted_at__isnull=True)
                     .select_related("chapter").order_by("chapter__seq", "seq"))
        w_by_task = {}
        for t in tasks:
            pages = sizes.get(t.code, avg)
            w = max(0.20, min(9.99, round(pages / avg, 2)))
            w_by_task[t.pk] = w
        rows = []
        for t in tasks:
            nodes = KnowledgeNode.objects.filter(task=t, deleted_at__isnull=True)
            rows.append((t.code, t.name[:18], w_by_task[t.pk], nodes.count()))
            if args.apply:
                with transaction.atomic():
                    nodes.update(exam_weight=w_by_task[t.pk])
        for r in rows:
            print(f"  {r[2]:>5}  {r[3]:>2} 点  {r[0]:<14} {r[1]}")
        if not args.apply:
            print("  [dry-run] 未写库")

    print("\n── 题库标签对账 ──")
    with connection.cursor() as c:
        c.execute("select count(*) from question_knowledge")
        print("question_knowledge 总数:", c.fetchone()[0])
        c.execute("select source, count(*) from question_knowledge group by 1 order by 2 desc")
        print("来源分布:", c.fetchall())
        c.execute("""select count(distinct qk.question_id) from question_knowledge qk
                     join question q on q.id=qk.question_id where q.deleted_at is null""")
        print("有标签的题:", c.fetchone()[0])
        c.execute("""select count(*) from question q where q.deleted_at is null
                     and not exists (select 1 from question_knowledge k where k.question_id=q.id)""")
        print("无标签题:", c.fetchone()[0])


if __name__ == "__main__":
    main()
