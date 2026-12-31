"""验收：方案 A 导入工具 `import_course_pack.py` 的合并、容错、质检与入库契约。

说明：
- 离线部分（JSON 清洗、分章合并、自动编码、counts 计算、check_knowledge_pack 质检）无需数据库，必定执行；
- 若本地 PostgreSQL 15433 在线，额外在必定回滚的事务内验证入库、v1 版本快照与图谱成环拒收；
  若数据库离线，则显式 SKIP 数据库部分并说明原因。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

from import_course_pack import (  # noqa: E402
    clean_json_text,
    export_review_markdown,
    import_pack_to_db,
    merge_folder_to_pack,
    run_pack_check,
)

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}  {detail}")


def main() -> int:
    print("== 1. 离线容错合并与质检验证 ==")
    cleaned = clean_json_text("以下是结果：\n```json\n{\"a\": 1, \"b\": [1, 2,],}\n```\n请查收")
    check("clean_json_text 剥离围栏与尾逗号", json.loads(cleaned) == {"a": 1, "b": [1, 2]})

    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "course.json").write_text(json.dumps({
            "course": {
                "name": "测试课程",
                "code": "CSKC",
                "grade_band": "SECONDARY_VOCATIONAL",
                "level": "SECONDARY",
                "style_config": {"context_required": True},
            },
            "chapters": [{"seq": 1, "name": "项目一 基础"}],
        }, ensure_ascii=False), encoding="utf-8")

        # 刻意带 markdown 围栏与尾逗号
        ch1 = """```json
        {
          "chapter_seq": 1,
          "chapter_name": "项目一 基础",
          "tasks": [
            {
              "seq": 1,
              "name": "认识基本概念",
              "knowledge": [
                {
                  "seq": 1,
                  "name": "概念一",
                  "entries": [
                    {"content": "这是概念一的完整第一条独立陈述句。", "entry_type": "CONCEPT", "source_ref": "教材 P1"},
                    {"content": "这是概念一的完整第二条独立陈述句。", "entry_type": "CONCEPT", "source_ref": "教材 P2"}
                  ]
                },
                {
                  "seq": 2,
                  "name": "概念二",
                  "entries": [
                    "这是概念二的完整第一条独立陈述句。",
                    "这是概念二的完整第二条独立陈述句。"
                  ]
                },
                {
                  "seq": 3,
                  "name": "概念三",
                  "entries": [
                    "这是概念三的完整第一条独立陈述句。",
                    "这是概念三的完整第二条独立陈述句。"
                  ]
                }
              ]
            }
          ],
          "edges": [
            {"from": "概念一", "to": "概念二", "relation": "PREREQUISITE"},
            {"from": "概念二", "to": "概念一", "relation": "PREREQUISITE"},
            {"from": "概念二", "to": "概念三", "relation": "RELATED"},
          ]
        }
        ```"""
        (d / "01_项目一.json").write_text(ch1, encoding="utf-8")

        pack, edges = merge_folder_to_pack(d)
        check("自动生成章/任务/知识点编码",
              pack["chapters"][0]["tasks"][0]["knowledge"][2]["code"] == "CSKC-C01-T01-K03")
        check("自动重算 counts",
              pack["meta"]["counts"] == {"parts": 0, "chapters": 1, "tasks": 1, "knowledge_nodes": 3, "knowledge_entries": 6})
        check("收集图谱边", len(edges) == 3)

        out_pack = d / "CSKC-知识体系包.json"
        out_pack.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
        rc = run_pack_check(out_pack, course_code="CSKC", strict=True)
        check("check_knowledge_pack --strict 全通过", rc == 0)

        rev = d / "review.md"
        export_review_markdown(pack, rev)
        check("导出终审清单成功", rev.exists() and "CSKC-C01-T01-K01" in rev.read_text(encoding="utf-8"))

        print("\n== 2. 数据库事务回滚验证 ==")
        import socket
        sock = socket.socket()
        sock.settimeout(1.5)
        db_up = False
        try:
            sock.connect(("127.0.0.1", 15433))
            db_up = True
        except OSError:
            db_up = False
        finally:
            sock.close()

        if not db_up:
            print("  [SKIP] PostgreSQL 127.0.0.1:15433 未启动，跳过真实入库事务验证")
        else:
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
            os.environ["ZF_DB_PORT"] = "15433"
            os.environ["ZF_CACHE"] = "locmem"
            import django
            django.setup()
            from django.db import transaction
            from apps.knowledge.models import Course, KnowledgeEntry, KnowledgeEdge

            with transaction.atomic():
                sid = transaction.savepoint()
                stats = import_pack_to_db(pack, org_id=1, major_code=None, owner_id=None, kind="PUBLIC")
                check("DB 写入课程/章/任务/节点/条目/版本",
                      stats["course"] == 1 and stats["node"] == 3 and stats["entry"] == 6 and stats["version"] == 6)
                check("DB 自动拒收成环前置边", stats["edge_ok"] == 2 and stats["edge_skipped"] == 1)
                c = Course.objects.filter(org_id=1, code="CSKC").first()
                check("课程 kind=PUBLIC 落库", c is not None and c.kind == "PUBLIC")
                e = KnowledgeEntry.objects.filter(course=c).first()
                check("知识卡带 v1 版本快照", e is not None and e.current_version_no == 1)
                check("KnowledgeEdge 写入 2 条",
                      KnowledgeEdge.objects.filter(from_node__course=c).count() == 2)
                transaction.savepoint_rollback(sid)

    print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
