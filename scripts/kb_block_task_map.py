"""原文块 → 任务的映射（P3 前置，供回挂限域用）。

    python scripts/kb_block_task_map.py --course JXJC --manifest tmp/机械基础-归一清单.json

为什么要这一步：

  `KnowledgeSourceBlock` 没有 `task` 字段——它只有 `heading_path`。
  回挂在**全课程**块里找最像的一块，等于放任「任务一的卡挂到任务五的块」，
  而这类错绑比没绑更坏（证据链指向别处，界面还显示"已溯源"）。

  归一版 docx 的 H2 就是 22 个任务标题，块按 seq 升序、同一个 doc 内顺序与
  文档顺序一致，所以「第几个任务标题之后」可以直接按序定位到 `task.id`，
  不需要按名字模糊匹配（名字带"任务一"前缀与副标题，模糊匹配必错）。

产物：`{"document_id": {"task_code": [block_seq, ...]}}`
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

from apps.knowledge.models import (  # noqa: E402
    Chapter, Course, KnowledgeDocument, KnowledgeSourceBlock, Task,
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    course = Course.objects.filter(
        code=args.course, org_id=1).exclude(status="ARCHIVED").order_by("id").first()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    h2 = [it["text"] for it in manifest["items"] if it["level"] == 2]

    tasks = list(
        Task.objects.filter(course=course, deleted_at__isnull=True)
        .select_related("chapter").order_by("chapter__seq", "seq")
    )
    if len(h2) != len(tasks):
        raise SystemExit(f"H2 {len(h2)} 条与库内任务 {len(tasks)} 条不一致，拒绝按序映射")

    doc = KnowledgeDocument.objects.filter(
        course=course, deleted_at__isnull=True).order_by("-id").first()
    if doc is None:
        raise SystemExit(f"课程 {course.code} 还没有资料")

    blocks = list(KnowledgeSourceBlock.objects.filter(
        document=doc, revision=doc.current_revision, deleted_at__isnull=True,
    ).order_by("seq"))

    mapping: dict[str, list[int]] = {}
    cur = -1
    orphan: list[int] = []
    for b in blocks:
        parts = [p.strip() for p in (b.heading_path or "").split(" / ") if p.strip()]
        if len(parts) >= 2:
            idx = None
            for j in range(max(cur, 0), len(h2)):
                if h2[j] in parts[1] or parts[1] in h2[j]:
                    idx = j
                    break
            if idx is None:
                orphan.append(b.seq)
                continue
            cur = idx
        elif len(parts) == 1:
            # 项目级块（项目本身有一页正文）：它出现在该项目第一个任务之前，
            # 所以归到**下一个**任务。按名字匹配项目名不可靠（库内任务名带副标题），
            # 按顺序定位才是确定性的。
            idx = cur + 1 if cur + 1 < len(h2) else len(h2) - 1
            cur = idx
        else:
            orphan.append(b.seq)
            continue
        mapping.setdefault(tasks[cur].code, []).append(b.seq)

    coverage = sum(len(v) for v in mapping.values())
    print(f"{course.code} 资料 {doc.pk} 块 {len(blocks)} 命中映射 {coverage} 未映射 {len(orphan)}")
    for code, seqs in mapping.items():
        print(f"  {len(seqs):>3}  {code}")
    if orphan:
        print("  未映射 seq：", orphan[:20])

    payload = {
        "course": course.code, "document_id": doc.pk, "revision": doc.current_revision,
        "h2": h2, "tasks": [{"code": t.code, "id": t.pk, "name": t.name} for t in tasks],
        "map": mapping, "orphan": orphan,
    }
    out = args.out or f"tmp/{args.course}_block_task_map.json"
    Path(out).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print("写入", out)


if __name__ == "__main__":
    main()
