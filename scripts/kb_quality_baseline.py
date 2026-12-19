"""P3 教材质量量表只读基线（不写库）。

度量 1/2/3/4/5；第6项岗课赛证/思政需要外部标准清单，当前无数据 → N/A。
规则来源 docs/tech/55 §五。学习目标为启发式文本检查，仅作基线，不是最终判定。
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")
import django  # noqa: E402
django.setup()
logging.disable(logging.CRITICAL)

from apps.knowledge.models import (
    KnowledgeDocument, KnowledgeDocumentSegment, KnowledgeEntry, KnowledgeEntryNode,
    KnowledgeNode, Task,
)
from apps.knowledge.segments import segment_task_map, segments_of

VAGUE = ("了解", "熟悉", "掌握")
OBSERVABLE = ("识别", "分析", "选择", "计算", "测量", "使用", "选用", "制定", "判断",
              "说明", "描述", "比较", "解释", "绘制", "拆装", "检测", "确定", "写出",
              "列出", "阐述", "区分", "阅读", "表述", "能")
norm = lambda s: re.sub(r"[\s\W_]+", "", s or "").lower()


def main() -> int:
    report = {}
    goal_segs = list(KnowledgeDocumentSegment.objects.filter(heading_path__endswith="任务目标"))
    items = []
    for s in goal_segs:
        items += [x.strip() for x in re.split(r"(?m)(?:^|\n)\s*\d+[.、．]\s*", s.text) if x.strip()]
    vague = [p for p in items if p.startswith(VAGUE)]
    no_verb = [p for p in items if not any(v in p for v in OBSERVABLE)]
    report["1_objectives"] = {
        "segments": len(goal_segs), "items": len(items), "vague_start": len(vague),
        "vague_ratio": round(len(vague) / max(len(items), 1), 4), "vague_ratio_lt_30pct": len(vague) / max(len(items), 1) < .30,
        "items_without_observable_verb": len(no_verb), "all_items_observable": not no_verb,
    }
    mapped = total = 0
    for doc_id in (322, 323):
        doc = KnowledgeDocument.objects.filter(pk=doc_id, deleted_at__isnull=True).first()
        if doc is None:
            continue
        segs = segments_of(doc)
        m = segment_task_map(doc, segments=segs)
        total += len(segs)
        mapped += sum(1 for s in segs if s.pk in m)
    report["2_segment_task_mapping"] = {"mapped": mapped, "total": total, "rate": round(mapped / max(total, 1), 4)}
    from collections import Counter
    created: Counter[int] = Counter()
    for s in KnowledgeDocumentSegment.objects.filter(applied_at__isnull=False):
        if (s.applied_result or {}).get("kind") == "created":
            created[s.pk] += 1
    report["3_granularity"] = {"created_segments": len(created), "exactly_one_card": sum(v == 1 for v in created.values()),
                               "max_cards_per_segment": max(created.values(), default=0)}

    groups: dict[tuple[int, str], set[str]] = defaultdict(set)
    for nid, title in KnowledgeEntryNode.objects.filter(
        entry__org_id=1, entry__status__in=["ACTIVE", "DRAFT"], entry__deleted_at__isnull=True,
    ).values_list("node_id", "entry__title"):
        if norm(title):
            groups[(nid, norm(title))].add(title)
    dups = [(k[0], sorted(v)) for k, v in groups.items() if len(v) > 1]
    report["4_title_uniqueness"] = {"normalized_duplicate_groups": len(dups), "examples": dups[:5]}

    tasks = []
    for t in Task.objects.filter(org_id=1, deleted_at__isnull=True):
        nids = set(KnowledgeNode.objects.filter(org_id=1, task_id=t.pk, deleted_at__isnull=True).values_list("id", flat=True))
        links = KnowledgeEntryNode.objects.filter(
            node_id__in=nids, entry__org_id=1, entry__status="ACTIVE", entry__deleted_at__isnull=True,
        )
        covered = set(links.values_list("node_id", flat=True))
        cards = links.values("entry_id").distinct().count()
        tasks.append({"code": t.code, "course_id": t.course_id, "cards": cards, "nodes": len(nids),
                      "covered_nodes": len(covered), "ok": cards >= 3 and covered == nids})
    report["5_task_coverage"] = {"tasks": len(tasks), "pass": sum(t["ok"] for t in tasks),
                                 "card_lt_3": sum(t["cards"] < 3 for t in tasks),
                                 "uncovered_nodes": [t for t in tasks if t["covered_nodes"] != t["nodes"]]}
    report["6_standard_mapping"] = {"status": "N/A", "reason": "未提供岗课赛证/思政标准清单，不能伪造覆盖率"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
