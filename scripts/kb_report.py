"""B3/B4 报告：资料、块、卡覆盖率、待人工清单。只读。

    python scripts/kb_report.py
"""
from __future__ import annotations
import csv, os, sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
import django  # noqa: E402
django.setup()

from django.db.models import Count  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeDocument, KnowledgeEntry, KnowledgeEntryBlockRef,
    KnowledgeEntryNode, KnowledgeSourceBlock,
)

DOCS = {1: 322, 764: 323}


def main() -> None:
    lines = ["# 两本教材 · 入库与回挂报告", "",
             "> 由 `scripts/kb_report.py` 生成，数字全部来自库内实测。", ""]
    out_csv = ROOT / "docs/教材/两本教材-待人工处置清单.csv"
    rows = []
    for code, doc_id in (("JXJC", 322), ("LJCL", 323)):
        course = Course.objects.filter(code=code).exclude(status="ARCHIVED").order_by("id").first()
        doc = KnowledgeDocument.objects.get(pk=doc_id)
        blocks = list(KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True).order_by("seq"))
        entries = KnowledgeEntry.objects.filter(course=course, deleted_at__isnull=True)
        bound = set(KnowledgeEntryBlockRef.objects.filter(
            entry__course=course).values_list("entry_id", flat=True))
        weights = list(KnowledgeEntryBlockRef.objects.filter(
            entry__course=course).values_list("weight", flat=True))
        per_task = Counter()
        pages = Counter()
        for b in blocks:
            parts = [p.strip() for p in (b.heading_path or "").split(" / ") if p.strip()]
            per_task[parts[1] if len(parts) > 1 else parts[0] if parts else "(无)"] += 1
            pages[b.page_no] += 1
        n_all, n_bound = entries.count(), len(bound)
        lines += [f"## {code}（课程 id={course.pk}，资料 id={doc.pk}）", "",
                  f"- 资料：{doc.title} · {doc.char_count} 字 · {doc.page_count or 0} 页 · "
                  f"`{doc.parse_status}` · revision {doc.current_revision}",
                  f"- 原文块：**{len(blocks)}** 块；页码空值 "
                  f"{sum(1 for b in blocks if b.page_no is None)}；页范围 "
                  f"{min((b.page_no or 0) for b in blocks)}–{max((b.page_no or 0) for b in blocks)}",
                  f"- 知识卡：{n_all} 张；已挂原文块 **{n_bound}** 张（{n_bound / n_all:.1%}）",
                  f"- 引用置信度：≥0.60 {sum(1 for w in weights if w >= 0.6)} · "
                  f"0.50–0.60 {sum(1 for w in weights if 0.5 <= w < 0.6)} · "
                  f"0.45–0.50 {sum(1 for w in weights if w < 0.5)}",
                  "",
                  "| 任务 | 块数 |", "|---|---:|"]
        for k, v in sorted(per_task.items()):
            lines.append(f"| {k} | {v} |")
        lines.append("")

        unbound = entries.exclude(id__in=bound).order_by("id")
        node_of = {}
        for link in KnowledgeEntryNode.objects.filter(entry__in=unbound).values(
                "entry_id", "node__code", "node__name", "node__task__code"):
            node_of.setdefault(link["entry_id"], link)
        for e in unbound:
            link = node_of.get(e.id, {})
            rows.append({
                "课程": code, "卡id": e.id, "标题": e.title,
                "知识点": f"{link.get('node__code','')} {link.get('node__name','')}".strip(),
                "任务": link.get("node__task__code", ""),
                "正文": e.content, "处置建议": "人工指定原文块 / 或确认教材该节无文字依据",
            })

    with out_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["课程", "卡id", "标题", "知识点", "任务", "正文", "处置建议"])
        w.writeheader()
        w.writerows(rows)
    lines += ["## 待人工处置", "",
              f"- 共 **{len(rows)}** 张卡未自动绑定（清单：`docs/教材/两本教材-待人工处置清单.csv`）",
              "- 归因：卡片是**AI 概括**而非逐句摘录，块内找不到足够重合的句子；"
              "低于 0.45 硬绑会把「同任务另一节」说成出处，比不绑更坏。", ""]
    p = ROOT / "docs/教材/两本教材-入库与回挂报告.md"
    p.write_text("\n".join(lines), encoding="utf-8")
    print("写入", p, "未绑定", len(rows))


if __name__ == "__main__":
    main()
