"""存量知识卡标题治理：按节点批量 dry-run / 回写（2026-12-05）。

策略（文档 43 §11.2）：
  1. 只挑标题仍以 `#N` 结尾的知识卡，按节点聚合；
  2. 同一节点一次送入（最多 20 张），带 sibling_titles，要求标题互不重复；
  3. 整节点质量门禁全过才回写；任一条有问题 → 整节点跳过，留给人工；
  4. 同源重复（正文归一化后完全相同）整节点跳过，先合并再改名；
  5. 回写保留 node_ids / block_ids，生成 v2 快照。

用法：
    python scripts/govern_knowledge_titles.py --max-nodes 5            # dry-run
    python scripts/govern_knowledge_titles.py --max-nodes 10 --apply   # 回写

★ 可重复跑：回写后标题不再匹配 `#N`，下一轮自动跳过。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\scripts")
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

from django.db import transaction  # noqa: E402
from django.db.models import Count  # noqa: E402

from apps.knowledge.models import KnowledgeEntry, KnowledgeNode  # noqa: E402
from apps.knowledge.services import KnowledgeEntryService  # noqa: E402
from optimize_knowledge_entries import (  # noqa: E402
    ORG_ID,
    USER_ID,
    VALID_TYPES,
    call_batch,
    load_context,
)

NOTE = "按知识卡规则优化：标题/归类/正文"
HASH_RE = re.compile(r"#\d+$")
NORM_RE = re.compile(r"\s+")


def norm_title(s: str) -> str:
    return NORM_RE.sub("", s or "").strip()


def node_candidates(limit: int, min_cards: int) -> list[tuple[int, int]]:
    rows = (
        KnowledgeEntry.objects.for_org(ORG_ID)
        .filter(title__regex=r"#\d+$")
        .values("entry_links__node_id")
        .annotate(n=Count("id", distinct=True))
        .filter(entry_links__node_id__isnull=False, n__gte=min_cards)
        .order_by("-n", "entry_links__node_id")
    )
    out = []
    for r in rows:
        nid = r["entry_links__node_id"]
        if nid and nid not in {x[0] for x in out}:
            out.append((nid, r["n"]))
        if len(out) >= limit:
            break
    return out


def validate_node(
    node: KnowledgeNode,
    entries: list[KnowledgeEntry],
    items: dict[int, dict],
    *,
    existing_titles: list[str],
) -> tuple[list[dict], list[str]]:
    """返回 (每条结果, 整节点问题)。有问题就不回写。"""
    occupied = {
        norm_title(t) for t in existing_titles
        if t and not HASH_RE.search(t)
    }
    seen_new: dict[str, int] = {}
    results: list[dict] = []
    node_problems: list[str] = []

    for e in entries:
        item = items.get(e.id)
        if item is None:
            node_problems.append(f"{e.id} 模型未返回")
            continue
        new_title = str(item.get("title") or "").strip()[:200]
        new_content = str(item.get("content") or "").strip()
        new_type = str(item.get("entry_type") or "").strip()
        suggested = [int(x) for x in (item.get("suggested_node_ids") or [])]
        problems: list[str] = []
        nt = norm_title(new_title)

        if not new_title:
            problems.append("标题为空")
        elif HASH_RE.search(new_title):
            problems.append("标题仍是 #N 编号")
        elif nt == norm_title(e.title):
            problems.append("标题未变化")
        if nt and nt in occupied:
            problems.append("与同节点既有标题重复")
        if nt and nt in seen_new:
            problems.append(f"与本批 {seen_new[nt]} 标题重复")
        if not new_content:
            problems.append("正文为空")
        if len(new_content) > 1200:
            problems.append(f"正文超 1200 字:{len(new_content)}")
        if new_type not in VALID_TYPES:
            problems.append(f"类型非法:{new_type}")
        if set(suggested) - {node.id}:
            problems.append(f"建议了节点外 id:{set(suggested) - {node.id}}")

        if nt:
            seen_new[nt] = e.id
        if problems:
            node_problems.extend(f"{e.id} {p}" for p in problems)

        results.append({
            "entry_id": e.id,
            "old_title": e.title,
            "new_title": new_title,
            "old_type": e.entry_type,
            "new_type": new_type,
            "old_len": len(e.content or ""),
            "new_len": len(new_content),
            "warnings": item.get("warnings") or [],
            "calibration_notes": item.get("calibration_notes") or [],
            "problems": problems,
            "new_content": new_content,
        })
    return results, node_problems


def apply_node(node: KnowledgeNode, results: list[dict]) -> list[dict]:
    """整节点原子回写；返回带 version 的结果。"""
    entries = {
        e.id: e for e in KnowledgeEntry.objects.for_org(ORG_ID)
        .filter(pk__in=[r["entry_id"] for r in results])
    }
    with transaction.atomic():
        for r in results:
            e = entries[r["entry_id"]]
            info = load_context(e)
            payload = {
                "title": r["new_title"],
                "content": r["new_content"],
                "entry_type": r["new_type"],
                "change_note": NOTE,
                "node_ids": info["node_ids"],
                "block_ids": info["block_ids"],
            }
            updated = KnowledgeEntryService.update_entry(
                org_id=ORG_ID, entry_id=e.id,
                payload=payload, operator_id=USER_ID,
            )
            r["version"] = updated.current_version_no
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="回写（默认 dry-run）")
    ap.add_argument("--max-nodes", type=int, default=10)
    ap.add_argument("--max-cards", type=int, default=200)
    ap.add_argument("--min-cards", type=int, default=2)
    ap.add_argument("--per-node", type=int, default=20)
    ap.add_argument("--sleep", type=float, default=1.0)
    ap.add_argument("--out",
                    default="D:/tiku/artifacts/kb_title_governance_20261205.jsonl")
    ap.add_argument("--report",
                    default="D:/tiku/artifacts/kb_title_governance_20261205.md")
    args = ap.parse_args()

    out = Path(args.out)
    report = Path(args.report)
    out.parent.mkdir(parents=True, exist_ok=True)

    nodes = node_candidates(args.max_nodes * 2, args.min_cards)
    print(f"候选节点 {len(nodes)} 个 · 本次上限 {args.max_nodes} 节点 / "
          f"{args.max_cards} 卡 · {'回写' if args.apply else 'dry-run'}")

    done_nodes = done_cards = 0
    summary: list[dict] = []
    with out.open("w", encoding="utf-8") as fh:
        for nid, cnt in nodes:
            if done_nodes >= args.max_nodes or done_cards >= args.max_cards:
                break
            node = KnowledgeNode.objects.for_org(ORG_ID).filter(pk=nid).first()
            if node is None:
                continue
            entries = list(
                KnowledgeEntry.objects.for_org(ORG_ID)
                .filter(entry_links__node=node, title__regex=r"#\d+$")
                .distinct().order_by("id")[: args.per_node]
            )
            if len(entries) < args.min_cards:
                continue
            all_titles = list(
                KnowledgeEntry.objects.for_org(ORG_ID)
                .filter(entry_links__node=node)
                .distinct().values_list("title", flat=True)[:80]
            )

            print(f"\n[{node.id}] {node.name} · {len(entries)} 张")
            # 同源重复：正文归一化后完全一致 → 先合并/归档
            groups: dict[str, list[int]] = defaultdict(list)
            for e in entries:
                groups[re.sub(r"\s+", "", e.content or "")].append(e.id)
            dup_groups = [ids for ids in groups.values() if len(ids) > 1]
            if dup_groups:
                rec = {
                    "node_id": node.id, "node_name": node.name,
                    "status": "skipped_duplicates",
                    "count": len(entries), "duplicates": dup_groups,
                }
                print(f"  SKIP 同源重复 {dup_groups}")
                summary.append(rec)
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                done_nodes += 1
                continue

            try:
                items = call_batch(entries, node=node, sibling_titles=all_titles)
            except Exception as exc:  # noqa: BLE001
                rec = {
                    "node_id": node.id, "node_name": node.name,
                    "status": "ai_failed", "count": len(entries),
                    "error": str(exc)[:300],
                }
                print("  FAIL", exc)
                summary.append(rec)
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                done_nodes += 1
                continue

            results, problems = validate_node(
                node, entries, items, existing_titles=all_titles,
            )
            rec = {
                "node_id": node.id, "node_name": node.name,
                "status": "dry_run",
                "count": len(entries),
                "items": results,
            }
            if problems:
                rec["status"] = "skipped_problems"
                rec["problems"] = problems
                print(f"  SKIP 质量门禁：{len(problems)} 项"
                      f"（例：{problems[:2]}）")
            elif args.apply:
                try:
                    applied = apply_node(node, results)
                    rec["items"] = applied
                    rec["status"] = "applied"
                    print(f"  APPLIED {len(applied)} 张 → v2")
                except Exception as exc:  # noqa: BLE001
                    rec["status"] = "apply_failed"
                    rec["error"] = str(exc)[:300]
                    print("  APPLY FAIL", exc)
            else:
                print(f"  OK {len(results)} 张（dry-run，未写库）")

            summary.append(rec)
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            done_nodes += 1
            done_cards += len(entries)
            time.sleep(max(0.0, args.sleep))

    # ── 汇总报告 ──
    applied = [s for s in summary if s["status"] == "applied"]
    skipped = [s for s in summary if s["status"].startswith("skipped")]
    failed = [s for s in summary if s["status"] in {"ai_failed", "apply_failed"}]
    lines = [
        "# 存量知识卡标题治理 · 批次报告",
        "",
        "- 时间：2026-12-05",
        f"- 模式：{'回写' if args.apply else 'dry-run'}",
        f"- 节点：{len(summary)}（回写 {len(applied)} / 跳过 {len(skipped)} / 失败 {len(failed)}）",
        f"- 卡片：{sum(s.get('count', 0) for s in summary)}",
        "",
        "| 节点 | 名称 | 状态 | 张数 | 说明 |",
        "|---|---|---|---|---|",
    ]
    for s in summary:
        detail = ""
        if s["status"] == "skipped_duplicates":
            detail = f"同源重复 {s.get('duplicates')}"
        elif s["status"] == "skipped_problems":
            detail = "; ".join(s.get("problems", [])[:3])
        elif s["status"] in {"ai_failed", "apply_failed"}:
            detail = s.get("error", "")
        lines.append(
            f"| {s['node_id']} | {s['node_name']} | {s['status']} "
            f"| {s.get('count', 0)} | {detail} |"
        )
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWROTE {out}\nWROTE {report}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
