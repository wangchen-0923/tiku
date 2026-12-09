"""按文档 43 提示词包优化存量知识卡（试点）。

默认 **dry-run**：只生成对照报告，不写库。
`--apply` 才调用 `KnowledgeEntryService.update_entry()` 回写（会升版本、写审计）。

用法：
    python scripts/optimize_knowledge_entries.py --ids 8349,8350,...
    python scripts/optimize_knowledge_entries.py --ids ... --apply

★ 只处理命令行显式给出的 id；不按标题/时间扫库，不批量猜。
★ 回写时 `node_ids` / `block_ids` 原样带全，避免依据区丢块。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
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

from apps.ai.base import AIRequest  # noqa: E402
from apps.ai.masking import sanitize  # noqa: E402
from apps.ai.orchestrator import AIOrchestrator, CallContext  # noqa: E402
from apps.ai.prompt_baseline import PARSE_KB_DOCUMENT  # noqa: E402
from apps.ai.prompts import scene_key  # noqa: E402
from apps.common.constants import KnowledgeEntryType  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeEntry,
    KnowledgeEntryBlockRef,
    KnowledgeEntryNode,
    KnowledgeNode,
)
from apps.knowledge.services import KnowledgeEntryService  # noqa: E402

ORG_ID = 1
USER_ID = 1
VALID_TYPES = {t.value for t in KnowledgeEntryType}
OUT = Path("D:/tiku/artifacts/kb_optimize_pilot_20261205.json")
REPORT = Path("D:/tiku/artifacts/kb_optimize_pilot_20261205.md")


def load_context(entry: KnowledgeEntry) -> dict:
    node_links = list(
        KnowledgeEntryNode.objects.filter(entry=entry)
        .select_related("node")[:20]
    )
    node_ids = [x.node_id for x in node_links]
    node_candidates = [
        {
            "node_id": x.node_id,
            "node_code": x.node.code,
            "node_name": x.node.name,
            "match": "EXACT",
        }
        for x in node_links
    ]
    block_ids = list(
        KnowledgeEntryBlockRef.objects.filter(entry=entry)
        .order_by("block_id")
        .values_list("block_id", flat=True)
    )
    return {
        "node_ids": node_ids,
        "node_candidates": node_candidates,
        "node_hints": [{"node_id": x.node_id, "node_name": x.node.name}
                       for x in node_links],
        "block_ids": block_ids,
    }


def call_one(entry: KnowledgeEntry, ctx_info: dict) -> tuple[dict, dict]:
    payload, mapping, fnames = sanitize(
        {
            "source_id": entry.id,
            "title": entry.title or "",
            "content_text": entry.content or "",
            "entry_type": entry.entry_type,
            "source_ref": entry.source_ref or "",
            "heading_path": " / ".join(
                c["node_name"] for c in ctx_info["node_candidates"]
            ),
            "entry_type_options": list(VALID_TYPES),
            "node_candidates": ctx_info["node_candidates"],
            "node_hints": ctx_info["node_hints"],
        },
        org_id=ORG_ID,
        persist_mapping=False,
    )
    result = AIOrchestrator.invoke(
        AIRequest(
            task="parse_kb_document",
            prompt_template_key=scene_key("parse_kb_document"),
            payload=payload,
            org_id=ORG_ID,
            teacher_id=USER_ID,
            output_schema=PARSE_KB_DOCUMENT["output_schema"],
            options={"temperature": 0.0},
        ),
        ctx=CallContext(
            org_id=ORG_ID,
            teacher_id=USER_ID,
            business_type="kb_entry_optimize",
            business_id=entry.id,
            mapping=mapping,
            field_names=fnames,
        ),
    )
    if not result.ok:
        raise RuntimeError(
            f"AI {result.status}: {result.error_message or ''}".strip()
        )
    data = result.restored_data(mapping) or {}
    items = data.get("entries") or []
    if not items:
        raise RuntimeError("模型没有返回 entries")
    return items[0], data


def call_batch(
    entries: list[KnowledgeEntry], *, node: KnowledgeNode,
    sibling_titles: list[str],
) -> dict[int, dict]:
    """同一节点下多张卡一次送入；返回 {source_id: item}。"""
    payload, mapping, fnames = sanitize(
        {
            "heading_path": node.name,
            "entry_type_options": list(VALID_TYPES),
            "node_candidates": [{
                "node_id": node.id,
                "node_code": node.code,
                "node_name": node.name,
                "match": "EXACT",
            }],
            "node_hints": [{"node_id": node.id, "node_name": node.name}],
            "sibling_titles": sibling_titles,
            "source_entries": [
                {
                    "source_id": e.id,
                    "title": e.title or "",
                    "content_text": e.content or "",
                    "entry_type": e.entry_type,
                    "source_ref": e.source_ref or "",
                }
                for e in entries
            ],
        },
        org_id=ORG_ID,
        persist_mapping=False,
    )
    result = AIOrchestrator.invoke(
        AIRequest(
            task="parse_kb_document",
            prompt_template_key=scene_key("parse_kb_document"),
            payload=payload,
            org_id=ORG_ID,
            teacher_id=USER_ID,
            output_schema=PARSE_KB_DOCUMENT["output_schema"],
            options={"temperature": 0.0},
        ),
        ctx=CallContext(
            org_id=ORG_ID,
            teacher_id=USER_ID,
            business_type="kb_entry_optimize",
            business_id=node.id,
            mapping=mapping,
            field_names=fnames,
        ),
    )
    if not result.ok:
        raise RuntimeError(
            f"AI {result.status}: {result.error_message or ''}".strip()
        )
    data = result.restored_data(mapping) or {}
    out: dict[int, dict] = {}
    for item in data.get("entries") or []:
        try:
            sid = int(item.get("source_id"))
        except (TypeError, ValueError):
            continue
        out[sid] = item
    if not out:
        raise RuntimeError("模型没有返回带 source_id 的 entries")
    return out


def apply_from_file(path: Path) -> int:
    """按已审阅的 dry-run JSON 回写，不重新调用模型。"""
    rows = json.loads(path.read_text(encoding="utf-8"))
    ok = fail = 0
    for r in rows:
        if r.get("error") or r.get("problems"):
            print(f"[{r.get('entry_id')}] SKIP 有问题：{r.get('error') or r['problems']}")
            fail += 1
            continue
        b, a = r["before"], r["after"]
        payload = {
            "title": a["title"],
            "content": a["content"],
            "entry_type": a["entry_type"],
            "change_note": "按知识卡规则优化：标题/归类/正文",
            "node_ids": b["node_ids"],
            "block_ids": b["block_ids"],
        }
        try:
            updated = KnowledgeEntryService.update_entry(
                org_id=ORG_ID, entry_id=r["entry_id"],
                payload=payload, operator_id=USER_ID,
            )
            # 把结果写回同一份 JSON，便于复核
            r["applied"] = True
            r["version"] = updated.current_version_no
            ok += 1
            print(f"[{r['entry_id']}] APPLIED → v{updated.current_version_no}")
        except Exception as exc:  # noqa: BLE001
            r["apply_error"] = str(exc)
            fail += 1
            print(f"[{r['entry_id']}] APPLY FAIL {exc}")
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(f"\nAPPLIED {ok} / FAIL {fail}；结果已回写 {path}")
    return 0 if fail == 0 else 1


def write_outputs(results, *, applied: bool, out: Path, report: Path,
                  title: str) -> None:
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    lines = [
        f"# {title}",
        "",
        "- 时间：2026-12-05",
        f"- 模式：{'回写' if applied else 'dry-run（未写库）'}",
        f"- 卡片数：{len(results)}",
        "",
        "| id | 类型（前→后） | 标题（前→后） | 正文字数 | 问题 |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        if "error" in r:
            lines.append(f"| {r['entry_id']} | - | - | - | {r['error']} |")
            continue
        b, a = r["before"], r["after"]
        lines.append(
            f"| {r['entry_id']} | {b['entry_type']}→{a['entry_type']} "
            f"| {b['title']} → {a['title']} "
            f"| {len(b['content'] or '')}→{len(a['content'])} "
            f"| {'; '.join(r['problems']) or '—'} |"
        )
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWROTE {out}\nWROTE {report}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", help="逗号分隔的知识卡 id")
    ap.add_argument("--node", type=int, help="按知识点批量：该节点下所有 #N 卡")
    ap.add_argument("--limit", type=int, default=20, help="批量模式单次上限")
    ap.add_argument("--apply", action="store_true", help="回写（默认 dry-run）")
    ap.add_argument("--apply-from", help="按已生成的 dry-run JSON 回写")
    ap.add_argument("--out", help="JSON 输出路径")
    ap.add_argument("--report", help="Markdown 输出路径")
    args = ap.parse_args()

    if args.apply_from:
        return apply_from_file(Path(args.apply_from))

    if args.node:
        node = KnowledgeNode.objects.for_org(ORG_ID).filter(pk=args.node).first()
        if node is None:
            print("SKIP 知识点不存在:", args.node)
            return 2
        entries = list(
            KnowledgeEntry.objects.for_org(ORG_ID)
            .filter(entry_links__node=node, title__regex=r"#\d+$")
            .distinct()
            .order_by("id")[: args.limit]
        )
        if not entries:
            print(f"SKIP 节点 {node.id}「{node.name}」下没有 #N 标题卡")
            return 0
        sibling_titles = [e.title or "" for e in entries]
        # 同源重复：正文归一化后完全一致 → 先合并/归档，不能靠改名掩盖
        groups: dict[str, list[int]] = defaultdict(list)
        for e in entries:
            groups[re.sub(r"\s+", "", e.content or "")].append(e.id)
        dup_ids = {
            i for ids in groups.values() if len(ids) > 1 for i in ids
        }
        print(f"NODE {node.id}「{node.name}」#N×{len(entries)}"
              f" · 同源重复 {len(dup_ids)}")
        for e in entries:
            print(f"  - {e.id} {e.title}")
        try:
            items = call_batch(entries, node=node, sibling_titles=sibling_titles)
        except Exception as exc:  # noqa: BLE001
            print("FAIL", exc)
            return 1

        results = []
        for e in entries:
            info = load_context(e)
            item = items.get(e.id)
            if item is None:
                results.append({"entry_id": e.id, "error": "模型未返回该 source_id"})
                print(f"[{e.id}] FAIL 模型漏返回")
                continue
            new_title = str(item.get("title") or "").strip()[:200]
            new_content = str(item.get("content") or "").strip()
            new_type = str(item.get("entry_type") or "").strip()
            warnings = item.get("warnings") or []
            notes = item.get("calibration_notes") or []
            suggested = [int(x) for x in (item.get("suggested_node_ids") or [])]
            problems = []
            if not new_title:
                problems.append("标题为空")
            if not new_content:
                problems.append("正文为空")
            if new_type not in VALID_TYPES:
                problems.append(f"类型非法:{new_type}")
            if len(new_content) > 1200:
                problems.append(f"正文超 1200 字:{len(new_content)}")
            if set(suggested) - {node.id}:
                problems.append(f"建议了节点外 id:{set(suggested) - {node.id}}")
            if e.id in dup_ids:
                peers = groups[re.sub(r"\s+", "", e.content or "")]
                problems.append(f"同源重复（{peers}），先合并再改名")
            print(f"[{e.id}] {e.title} → {new_title}")
            if problems:
                print("  ★ 问题:", problems)
            results.append({
                "entry_id": e.id,
                "before": {
                    "title": e.title, "content": e.content,
                    "entry_type": e.entry_type,
                    "node_ids": info["node_ids"],
                    "block_ids": info["block_ids"],
                },
                "after": {
                    "title": new_title, "content": new_content,
                    "entry_type": new_type,
                    "suggested_node_ids": suggested,
                    "warnings": warnings,
                    "calibration_notes": notes,
                },
                "problems": problems,
            })

        out = Path(args.out or f"D:/tiku/artifacts/kb_optimize_node_{node.id}.json")
        report = Path(args.report or f"D:/tiku/artifacts/kb_optimize_node_{node.id}.md")
        write_outputs(results, applied=False, out=out, report=report,
                      title=f"知识卡节点批量优化 · {node.name}")
        if args.apply:
            return apply_from_file(out)
        return 0

    if not args.ids:
        ap.error("必须给 --ids / --node / --apply-from")

    ids = [int(x) for x in args.ids.split(",") if x.strip()]
    rows = list(
        KnowledgeEntry.objects.for_org(ORG_ID)
        .filter(pk__in=ids)
        .order_by("id")
    )
    missing = sorted(set(ids) - {e.id for e in rows})
    if missing:
        print("SKIP 不存在的 id:", missing)

    results = []
    for e in rows:
        info = load_context(e)
        print(f"\n[{e.id}] {e.entry_type} | {e.title}")
        try:
            item, raw = call_one(e, info)
        except Exception as exc:  # noqa: BLE001
            print("  FAIL", exc)
            results.append({"entry_id": e.id, "error": str(exc)})
            continue

        new_title = str(item.get("title") or "").strip()[:200]
        new_content = str(item.get("content") or "").strip()
        new_type = str(item.get("entry_type") or "").strip()
        warnings = item.get("warnings") or []
        notes = item.get("calibration_notes") or []
        suggested = [int(x) for x in (item.get("suggested_node_ids") or [])]

        problems = []
        if not new_title:
            problems.append("标题为空")
        if not new_content:
            problems.append("正文为空")
        if new_type not in VALID_TYPES:
            problems.append(f"类型非法:{new_type}")
        if len(new_content) > 1200:
            problems.append(f"正文超 1200 字:{len(new_content)}")
        if set(suggested) - set(info["node_ids"]):
            problems.append(f"建议了未挂节点:{set(suggested) - set(info['node_ids'])}")

        print(f"  → {new_type} | {new_title}")
        print(f"    正文 {len(e.content or '')} → {len(new_content)} 字"
              f" | warnings={len(warnings)} notes={len(notes)}")
        if problems:
            print("  ★ 问题:", problems)

        results.append({
            "entry_id": e.id,
            "before": {
                "title": e.title,
                "content": e.content,
                "entry_type": e.entry_type,
                "node_ids": info["node_ids"],
                "block_ids": info["block_ids"],
            },
            "after": {
                "title": new_title,
                "content": new_content,
                "entry_type": new_type,
                "suggested_node_ids": suggested,
                "warnings": warnings,
                "calibration_notes": notes,
            },
            "problems": problems,
            "raw": raw,
        })

        if args.apply and not problems:
            payload = {
                "title": new_title,
                "content": new_content,
                "entry_type": new_type,
                "change_note": "按知识卡规则优化：标题/归类/正文",
                "node_ids": info["node_ids"],
                "block_ids": info["block_ids"],
            }
            try:
                updated = KnowledgeEntryService.update_entry(
                    org_id=ORG_ID,
                    entry_id=e.id,
                    payload=payload,
                    operator_id=USER_ID,
                )
                results[-1]["applied"] = True
                results[-1]["version"] = updated.current_version_no
                print(f"  APPLIED → v{updated.current_version_no}")
            except Exception as exc:  # noqa: BLE001
                results[-1]["apply_error"] = str(exc)
                print("  APPLY FAIL", exc)

    write_outputs(results, applied=args.apply,
                  out=Path(args.out or OUT),
                  report=Path(args.report or REPORT),
                  title="知识卡优化试点（文档 43）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
