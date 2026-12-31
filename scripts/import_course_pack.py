"""方案 A · 教研组「分章精简 JSON」合并、清洗、质检与幂等入库工具。

支持两种输入：
1. 包含 `course.json` 与若干分章 `.json`（如 `01_项目一.json`）的文件夹；
2. 已经合并好的标准知识体系包 `.json` 文件。

功能：
- 自动剥离大模型常见的 Markdown 代码围栏、前后解释文字与尾逗号；
- 自动按顺序生成唯一编码（`{CODE}-C01` / `-T01` / `-K01`）与 `meta.counts`；
- 复用 `scripts/check_knowledge_pack.py` 执行 26 项入库前质检（FAIL 则中止）；
- 默认 `--dry-run` 只校验并生成合并包，不写库；加 `--apply` 才写库；
- 写库时支持 `--kind PUBLIC|PERSONAL`（默认 PUBLIC）、自动写 `KnowledgeEntryVersion` v1 快照、
  并写入图谱边 `KnowledgeEdge`（`PREREQUISITE` 自动做无环检测）。

用法：
    python scripts/import_course_pack.py --input docs/某课程 --major-code JX01
    python scripts/import_course_pack.py --input docs/某课程 --major-code JX01 --export-review review.md
    python scripts/import_course_pack.py --input docs/某课程 --major-code JX01 --apply
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PY = sys.executable

sys.path.insert(0, str(HERE))
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")


def clean_json_text(raw: str) -> str:
    """剥离大模型输出中常见的 Markdown 代码围栏、首尾废话与尾逗号。"""
    text = raw.lstrip("\ufeff").strip()
    # 剥离 ```json ... ``` 或 ``` ... ```
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, flags=re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    else:
        # 截取最外层 { ... }
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    # 去除对象或数组末尾多余尾逗号
    text = re.sub(r",\s*([\]}])", r"\1", text)
    return text


def parse_json_file(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8-sig")
    cleaned = clean_json_text(raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"{path.name} JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}），"
            "请检查引号、括号或逗号是否完整。"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} 顶层必须是 JSON 对象（{{...}}），实际为 {type(data).__name__}")
    return data


def _normalize_entries(
    raw_entries: list[Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    """返回 (给 check_knowledge_pack 的纯文本列表, 完整结构化条目列表)。"""
    plain: list[str] = []
    structured: list[dict[str, Any]] = []
    for item in raw_entries or []:
        if isinstance(item, str):
            s = item.strip()
            if s:
                plain.append(s)
                structured.append({"content": s, "entry_type": "CONCEPT", "source_ref": ""})
        elif isinstance(item, dict):
            c = str(item.get("content") or "").strip()
            if c:
                plain.append(c)
                structured.append({
                    "title": str(item.get("title") or "").strip(),
                    "content": c,
                    "entry_type": str(item.get("entry_type") or "CONCEPT").strip() or "CONCEPT",
                    "source_ref": str(item.get("source_ref") or "").strip(),
                })
    return plain, structured


def merge_folder_to_pack(folder: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """合并文件夹下的 course.json 与分章 JSON，自动生成编码与 counts。

    返回 (标准知识体系包 dict, 图谱边列表 edges)。
    """
    course_file = folder / "course.json"
    if not course_file.exists():
        raise FileNotFoundError(f"文件夹 {folder} 缺少 course.json")

    course_doc = parse_json_file(course_file)
    course = dict(course_doc.get("course") or {})
    code = str(course.get("code") or "").strip()
    if not code:
        raise ValueError("course.json 中 course.code 不能为空")
    course.setdefault("grade_band", "SECONDARY_VOCATIONAL")
    course.setdefault("level", "SECONDARY")
    course.setdefault("style_config", {})

    # 收集所有分章文件（排除 course.json 与已合并的 *-知识体系包.json）
    chapter_files = sorted(
        p for p in folder.glob("*.json")
        if p.name != "course.json" and not p.name.endswith("-知识体系包.json")
    )
    if not chapter_files:
        raise ValueError(f"文件夹 {folder} 中未找到任何分章 .json 文件")

    # 建章骨架索引（若 course.json 给了 chapters 列表）
    skeleton_ch = {
        int(c["seq"]): c
        for c in (course_doc.get("chapters") or [])
        if isinstance(c, dict) and "seq" in c
    }

    chapters_raw: list[dict[str, Any]] = []
    all_edges: list[dict[str, Any]] = []
    for cf in chapter_files:
        ch_d = parse_json_file(cf)
        if "chapter_seq" not in ch_d and "seq" not in ch_d:
            raise ValueError(f"{cf.name} 缺少 chapter_seq 字段")
        cseq = int(ch_d.get("chapter_seq") or ch_d.get("seq"))
        skel = skeleton_ch.get(cseq, {})
        cname = str(ch_d.get("chapter_name") or ch_d.get("name") or skel.get("name") or "").strip()
        pseq = ch_d.get("part_seq", skel.get("part_seq"))
        pname = str(ch_d.get("part_name") or skel.get("part_name") or "").strip()
        chapters_raw.append({
            "seq": cseq,
            "name": cname,
            "part_seq": int(pseq) if pseq not in (None, "") else None,
            "part_name": pname,
            "tasks": ch_d.get("tasks") or [],
        })
        for e in ch_d.get("edges") or []:
            if isinstance(e, dict) and e.get("from") and e.get("to"):
                all_edges.append({
                    "from": str(e["from"]).strip(),
                    "to": str(e["to"]).strip(),
                    "relation": str(e.get("relation") or "PREREQUISITE").strip().upper(),
                })

    chapters_raw.sort(key=lambda x: x["seq"])

    parts_map: dict[int, str] = {}
    chapters_out: list[dict[str, Any]] = []
    total_tasks = 0
    total_nodes = 0
    total_entries = 0

    for ch in chapters_raw:
        cseq = ch["seq"]
        c_code = f"{code}-C{cseq:02d}"
        ch_obj: dict[str, Any] = {
            "seq": cseq,
            "name": ch["name"],
            "code": c_code,
            "tasks": [],
        }
        if ch["part_seq"] is not None:
            ch_obj["part_seq"] = ch["part_seq"]
            ch_obj["part_name"] = ch["part_name"]
            parts_map[ch["part_seq"]] = ch["part_name"]

        tasks_sorted = sorted(ch["tasks"], key=lambda t: int(t.get("seq", 0)))
        for t in tasks_sorted:
            tseq = int(t["seq"])
            t_code = f"{c_code}-T{tseq:02d}"
            total_tasks += 1
            kns_sorted = sorted(t.get("knowledge") or [], key=lambda k: int(k.get("seq", 0)))
            k_out: list[dict[str, Any]] = []
            for k in kns_sorted:
                kseq = int(k["seq"])
                k_code = f"{t_code}-K{kseq:02d}"
                total_nodes += 1
                plain_entries, struct_entries = _normalize_entries(k.get("entries") or [])
                total_entries += len(plain_entries)
                k_item: dict[str, Any] = {
                    "seq": kseq,
                    "name": str(k.get("name") or "").strip(),
                    "code": k_code,
                    "entries": plain_entries,
                    "entry_items": struct_entries,
                }
                if k.get("exam_weight") not in (None, ""):
                    k_item["exam_weight"] = float(k["exam_weight"])
                k_out.append(k_item)
            ch_obj["tasks"].append({
                "seq": tseq,
                "name": str(t.get("name") or "").strip(),
                "code": t_code,
                "knowledge": k_out,
            })
        chapters_out.append(ch_obj)

    parts_out = [
        {"seq": s, "name": parts_map[s]}
        for s in sorted(parts_map)
    ]

    pack: dict[str, Any] = {
        "meta": {
            "source_file": course.get("textbook", {}).get("name") or folder.name,
            "course_code": code,
            "stage": "COMPLETE",
            "counts": {
                "parts": len(parts_out),
                "chapters": len(chapters_out),
                "tasks": total_tasks,
                "knowledge_nodes": total_nodes,
                "knowledge_entries": total_entries,
            },
        },
        "course": course,
        "chapters": chapters_out,
    }
    if parts_out:
        pack["parts"] = parts_out
    if all_edges:
        pack["edges"] = all_edges
    return pack, all_edges


def run_pack_check(pack_path: Path, course_code: str, strict: bool = False) -> int:
    """调用 scripts/check_knowledge_pack.py 执行 26 项质检。"""
    cmd = [PY, str(HERE / "check_knowledge_pack.py"), str(pack_path), "--course-code", course_code]
    if strict:
        cmd.append("--strict")
    proc = subprocess.run(cmd, check=False)
    return proc.returncode


def export_review_markdown(pack: dict[str, Any], out_path: Path) -> None:
    """导出人类可读的终审核对清单。"""
    c = pack["course"]
    cnt = pack["meta"]["counts"]
    lines = [
        f"# 《{c['name']}》({c['code']}) 知识体系终审核对清单",
        "",
        f"- 统计：{cnt['chapters']} 章 / {cnt['tasks']} 任务 / "
        f"{cnt['knowledge_nodes']} 知识点 / {cnt['knowledge_entries']} 条知识卡",
        "",
    ]
    for ch in pack["chapters"]:
        lines.append(f"## {ch['code']} {ch['name']}")
        for t in ch.get("tasks") or []:
            lines.append(f"### {t['code']} {t['name']}")
            for k in t.get("knowledge") or []:
                lines.append(f"- **{k['code']} {k['name']}**")
                for idx, e in enumerate(k.get("entries") or [], 1):
                    lines.append(f"  {idx}. {e}")
            lines.append("")
    if pack.get("edges"):
        lines.append("## 初始知识图谱关系")
        for e in pack["edges"]:
            lines.append(f"- `{e['from']}` --[{e['relation']}]--> `{e['to']}`")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def import_pack_to_db(
    pack: dict[str, Any],
    *,
    org_id: int,
    major_code: str | None,
    owner_id: int | None,
    kind: str,
) -> dict[str, int]:
    """将标准知识体系包幂等写入 PostgreSQL（包含 v1 版本快照与图谱边）。"""
    from django.db import connection, transaction
    from apps.accounts.models import Role, User
    from apps.knowledge.models import (
        Chapter,
        Course,
        KnowledgeEdge,
        KnowledgeEntry,
        KnowledgeEntryNode,
        KnowledgeNode,
        Task,
        TaskKnowledge,
    )
    from apps.knowledge.services import KnowledgeEntryService, KnowledgeTreeService
    from apps.org.models import Major, Org

    cfg = connection.settings_dict
    print(f"DB CHECK: {cfg.get('HOST')}:{cfg.get('PORT')}/{cfg.get('NAME')} ({cfg.get('ENGINE')})")
    if "postgresql" in str(cfg.get("ENGINE")) and str(cfg.get("PORT")) != "15433":
        raise RuntimeError(f"禁止连接非 15433 端口的 PostgreSQL（当前 {cfg.get('PORT')}）")

    org = Org.objects.filter(pk=org_id).first()
    if org is None:
        raise ValueError(f"机构 id={org_id} 不存在")

    major = None
    if major_code:
        major = Major.objects.filter(org=org, code=major_code).first()
        if major is None:
            raise ValueError(f"机构 {org_id} 下找不到专业编码 {major_code!r}，中止入库（绝不静默挂空专业）")

    if owner_id is None:
        admin_user = User.objects.filter(org=org, role=Role.ORG_ADMIN).order_by("id").first()
        owner_id = admin_user.id if admin_user else None

    stats = {
        "course": 0, "chapter": 0, "task": 0, "node": 0,
        "entry": 0, "version": 0, "edge_ok": 0, "edge_skipped": 0,
    }

    with transaction.atomic():
        cd = pack["course"]
        course, _ = Course.objects.update_or_create(
            org=org,
            code=cd["code"],
            created_by_id=owner_id,
            defaults={
                "major": major,
                "name": cd["name"],
                "grade_band": cd.get("grade_band") or "SECONDARY_VOCATIONAL",
                "level": cd.get("level") or "SECONDARY",
                "textbook": cd.get("textbook") or {},
                "style_config": cd.get("style_config") or {},
                "kind": kind,
                "status": "ACTIVE",
            },
        )
        stats["course"] += 1

        node_by_name: dict[str, KnowledgeNode] = {}
        for ch_d in pack["chapters"]:
            chapter, _ = Chapter.objects.update_or_create(
                course=course,
                seq=int(ch_d["seq"]),
                defaults={
                    "org": org,
                    "name": ch_d["name"],
                    "code": ch_d["code"],
                    "subject": course.code,
                    "grade_band": course.grade_band,
                    "part_seq": ch_d.get("part_seq"),
                    "part_name": ch_d.get("part_name") or "",
                    "created_by_id": owner_id,
                    "kind": kind,
                    "status": "ACTIVE",
                },
            )
            stats["chapter"] += 1

            for t_d in ch_d.get("tasks") or []:
                task, _ = Task.objects.update_or_create(
                    course=course,
                    chapter=chapter,
                    seq=int(t_d["seq"]),
                    defaults={
                        "org": org,
                        "name": t_d["name"],
                        "code": t_d["code"],
                        "created_by_id": owner_id,
                        "kind": kind,
                        "status": "ACTIVE",
                    },
                )
                stats["task"] += 1

                for k_d in t_d.get("knowledge") or []:
                    node, _ = KnowledgeNode.objects.update_or_create(
                        org=org,
                        code=k_d["code"],
                        created_by_id=owner_id,
                        defaults={
                            "course": course,
                            "task": task,
                            "subject": course.code,
                            "grade_band": course.grade_band,
                            "name": k_d["name"],
                            "seq_in_task": k_d.get("seq"),
                            "sort_order": k_d.get("seq") or 0,
                            "exam_weight": k_d.get("exam_weight", 1.0),
                            "level": 4,
                            "kind": kind,
                            "status": "ACTIVE",
                        },
                    )
                    node_by_name[node.name] = node
                    stats["node"] += 1

                    TaskKnowledge.objects.update_or_create(
                        task=task,
                        knowledge_node=node,
                        defaults={
                            "org": org,
                            "seq_in_task": k_d.get("seq"),
                            "is_primary": True,
                        },
                    )

                    items = k_d.get("entry_items")
                    if not items:
                        _, items = _normalize_entries(k_d.get("entries") or [])

                    for ei, item in enumerate(items, 1):
                        title = item.get("title") or f"{k_d['name']}#{ei}"
                        content = item["content"]
                        existing = KnowledgeEntry.objects.filter(
                            org=org,
                            course=course,
                            entry_links__node=node,
                            title=title,
                            deleted_at__isnull=True,
                        ).first()
                        if existing is None:
                            entry = KnowledgeEntry.objects.create(
                                org=org,
                                course=course,
                                chapter=chapter,
                                title=title,
                                content=content,
                                entry_type=item.get("entry_type") or "CONCEPT",
                                source_type="TEACHER_INPUT",
                                source_ref=item.get("source_ref") or f"课程包/{k_d['code']}",
                                status="ACTIVE",
                                visibility="ORG",
                                created_by_id=owner_id,
                            )
                            KnowledgeEntryNode.objects.update_or_create(
                                entry=entry,
                                node=node,
                                defaults={"org": org, "weight": 1.0, "source": "TEACHER"},
                            )
                            KnowledgeEntryService.snapshot_version(
                                entry, change_note="初始建库导入", operator_id=owner_id,
                            )
                            stats["version"] += 1
                        else:
                            changed = existing.content != content or existing.entry_type != (item.get("entry_type") or "CONCEPT")
                            existing.chapter = chapter
                            existing.content = content
                            existing.entry_type = item.get("entry_type") or "CONCEPT"
                            if item.get("source_ref"):
                                existing.source_ref = item["source_ref"]
                            existing.status = "ACTIVE"
                            existing.save()
                            if changed or existing.current_version_no == 0:
                                KnowledgeEntryService.snapshot_version(
                                    existing, change_note="课程包更新", operator_id=owner_id,
                                )
                                stats["version"] += 1
                        stats["entry"] += 1

        # 写入图谱边
        for e in pack.get("edges") or []:
            src = node_by_name.get(e["from"])
            dst = node_by_name.get(e["to"])
            rel = e.get("relation") or "PREREQUISITE"
            if src is None or dst is None or src.id == dst.id:
                stats["edge_skipped"] += 1
                continue
            if rel == "PREREQUISITE":
                try:
                    KnowledgeTreeService.add_prerequisite(
                        org_id=org.id, node_id=dst.id, prerequisite_id=src.id,
                    )
                    stats["edge_ok"] += 1
                except Exception as exc:
                    print(f"  [WARN] 跳过成环前置边 {e['from']} -> {e['to']}: {exc}")
                    stats["edge_skipped"] += 1
            elif rel == "RELATED":
                KnowledgeEdge.objects.update_or_create(
                    from_node=src,
                    to_node=dst,
                    relation="RELATED",
                    defaults={"org": org, "weight": 1.0},
                )
                stats["edge_ok"] += 1
            else:
                stats["edge_skipped"] += 1

    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="方案 A：教研分章 JSON 合并、质检与幂等入库")
    ap.add_argument("--input", required=True, help="分章 JSON 文件夹或已合并的 JSON 文件")
    ap.add_argument("--out-pack", default="", help="合并输出的标准 JSON 路径")
    ap.add_argument("--export-review", default="", help="可选：导出终审 Markdown 清单路径")
    ap.add_argument("--strict", action="store_true", help="质检将 WARN 也视为 FAIL")
    ap.add_argument("--org-id", type=int, default=1)
    ap.add_argument("--major-code", default="", help="所属专业编码（如 JX01）")
    ap.add_argument("--owner-id", type=int, default=None)
    ap.add_argument("--kind", choices=["PUBLIC", "PERSONAL"], default="PUBLIC")
    ap.add_argument("--apply", action="store_true", help="真正写入数据库（默认仅预检）")
    args = ap.parse_args()

    inp = Path(args.input).resolve()
    if not inp.exists():
        print(f"输入路径不存在：{inp}")
        return 2

    if inp.is_dir():
        pack, _ = merge_folder_to_pack(inp)
        cc = pack["course"]["code"]
        out_pack = Path(args.out_pack) if args.out_pack else (inp / f"{cc}-知识体系包.json")
        out_pack.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已合并分章 JSON -> {out_pack}")
    else:
        pack = parse_json_file(inp)
        out_pack = inp

    cc = str((pack.get("course") or {}).get("code") or "")
    rc = run_pack_check(out_pack, course_code=cc, strict=args.strict)
    if rc != 0:
        print("质检未通过，已中止后续步骤。")
        return rc

    if args.export_review:
        rev = Path(args.export_review)
        export_review_markdown(pack, rev)
        print(f"已导出终审清单 -> {rev}")

    if not args.apply:
        print("当前为 --dry-run 预检模式，未写入数据库。确认无误后加 --apply 执行入库。")
        return 0

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    os.environ.setdefault("ZF_DB_PORT", "15433")
    os.environ.setdefault("ZF_CACHE", "locmem")
    import django
    django.setup()

    stats = import_pack_to_db(
        pack,
        org_id=args.org_id,
        major_code=args.major_code or None,
        owner_id=args.owner_id,
        kind=args.kind,
    )
    print("入库完成：", json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
