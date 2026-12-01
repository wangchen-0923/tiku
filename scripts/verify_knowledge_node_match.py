"""验收：AI 拆解的「标题 → 知识点」匹配（P4.6）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem <py3.12> scripts/verify_knowledge_node_match.py

背景（真实反馈）：14 块资料只挂了 1 个知识点，结果**只有前 2 条候选带知识点**，
其余 12 条全空——而原文块的标题明明写着「任务一　认识互换性 / 一、标准与标准化」，
对应的知识点就叫「标准的概念」「标准化的概念」。

覆盖：
  M1  归一化：任务前缀、中文序号、全角空格、标点
  M2  标题切片：只按 " / " 切
  M3  完全一致 → EXACT，可自动补挂
  M4  小节名是知识点名的前半段 → 前缀命中，可自动补挂
  M5  小节名包含知识点名 → STRONG，可自动补挂
  M6  跨任务节点（名字里确实含「尺寸公差」但属于别的任务）**不许**自动补挂
  M7  两个字的泛词不算匹配（「配合」不会把「基孔制配合」算成强匹配）
  M8  同一输入重复匹配结果完全一致（可复现）
  M9  真库链路：模型全部返回空建议时，按标题补挂并标注 HEADING
  M10 真库链路：模型给了候选范围外的 id → 过滤 + 仍按标题兜底
  M11 真库链路：node_match 摘要（候选池 / 命中块数 / 补挂条数）如实返回

★★ M1-M8 是纯函数，不碰库；M9-M11 在**必定回滚**的事务里跑，活库零污染。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.knowledge import node_match  # noqa: E402
from apps.knowledge import import_service  # noqa: E402
from apps.knowledge.models import KnowledgeNode  # noqa: E402

PASS = 0
FAIL = 0
ORG_ID = 1
TAG = "P46"

#: 测试用的迷你课程树（两个任务，名字刻意与真实课程同构）
POOL = [
    {"node_id": 1, "node_code": "K01", "node_name": "标准的概念",
     "task_id": 419, "task_name": "认识互换性"},
    {"node_id": 2, "node_code": "K02", "node_name": "标准化的概念",
     "task_id": 419, "task_name": "认识互换性"},
    {"node_id": 3, "node_code": "K03", "node_name": "标准化与互换性的关系",
     "task_id": 419, "task_name": "认识互换性"},
    {"node_id": 4, "node_code": "K04", "node_name": "互换性的概念",
     "task_id": 419, "task_name": "认识互换性"},
    {"node_id": 5, "node_code": "K05", "node_name": "互换性的分类",
     "task_id": 419, "task_name": "认识互换性"},
    {"node_id": 11, "node_code": "K11", "node_name": "尺寸公差及其计算",
     "task_id": 420, "task_name": "认识尺寸公差"},
    {"node_id": 12, "node_code": "K12", "node_name": "尺寸与公称尺寸",
     "task_id": 420, "task_name": "认识尺寸公差"},
    {"node_id": 13, "node_code": "K13", "node_name": "上极限偏差与下极限偏差",
     "task_id": 420, "task_name": "认识尺寸公差"},
    {"node_id": 21, "node_code": "K21", "node_name": "基孔制配合",
     "task_id": 421, "task_name": "认识配合与配合制"},
    {"node_id": 22, "node_code": "K22", "node_name": "间隙配合与极限间隙",
     "task_id": 421, "task_name": "认识配合与配合制"},
    {"node_id": 31, "node_code": "K31", "node_name": "传动轴的尺寸公差检测项目",
     "task_id": 430, "task_name": "轴套类典型零件的综合检测"},
]


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def ids(items) -> list[int]:
    return [i["node_id"] for i in items]


def pure_tests() -> None:
    print("\n【M1 · 归一化】")
    check("M1 任务前缀被剥掉",
          node_match.normalize_text("任务一　认识互换性") == "认识互换性",
          node_match.normalize_text("任务一　认识互换性"))
    check("M1 中文序号被剥掉",
          node_match.normalize_text("一、标准与标准化") == "标准与标准化",
          node_match.normalize_text("一、标准与标准化"))
    check("M1 标点与空格被剥掉",
          node_match.normalize_text("（二）尺寸 偏差") == "尺寸偏差",
          node_match.normalize_text("（二）尺寸 偏差"))

    print("\n【M2 · 标题切片】")
    segs = node_match.heading_segments("任务一　认识互换性 / 一、标准与标准化")
    check("M2 切成两段", len(segs) == 2, str(segs))
    check("M2 保留原文（不做归一化）", segs[1] == "一、标准与标准化", segs[1])

    print("\n【M3 · 完全一致】")
    got = node_match.match_block_nodes(
        heading_path="任务一　认识互换性 / 标准的概念", text="", pool=POOL)
    check("M3 命中 标准的概念", 1 in ids(got), str(ids(got)))
    check("M3 标签 EXACT",
          any(g["node_id"] == 1 and g["match"] == "EXACT" for g in got))
    auto = node_match.auto_fill_nodes(got)
    check("M3 可自动补挂", 1 in ids(auto), str(ids(auto)))

    print("\n【M4 · 小节名是知识点名的前半段】")
    got = node_match.match_block_nodes(
        heading_path="任务一　认识互换性 / 一、标准与标准化", text="", pool=POOL)
    auto_ids = ids(node_match.auto_fill_nodes(got))
    check("M4 命中 标准化*（前缀）", {2, 3} & set(auto_ids) != set(), str(auto_ids))
    check("M4 不把 互换性的概念 当作标题匹配",
          4 not in auto_ids, str(auto_ids))

    print("\n【M5 · 小节名包含知识点名】")
    got = node_match.match_block_nodes(
        heading_path="任务二　认识尺寸公差 / 二、尺寸偏差与尺寸公差",
        text="", pool=POOL)
    auto_ids = ids(node_match.auto_fill_nodes(got))
    check("M5 命中 尺寸公差及其计算", 11 in auto_ids, str(auto_ids))

    print("\n【M6 · 跨任务节点不许自动补挂】")
    check("M6 传动轴节点仍在候选里（可被模型选）",
          31 in ids(got), str(ids(got)))
    check("M6 但不在自动补挂里", 31 not in auto_ids, str(auto_ids))
    same = [g for g in got if g["node_id"] == 11]
    cross = [g for g in got if g["node_id"] == 31]
    if same and cross:
        check("M6 同任务节点分数高于跨任务",
              same[0]["score"] > cross[0]["score"],
              f"{same[0]['score']} vs {cross[0]['score']}")

    print("\n【M7 · 泛词不产生强匹配】")
    got = node_match.match_block_nodes(
        heading_path="任务三　认识基准制与配合 / 二、配合类型", text="", pool=POOL)
    auto_ids = ids(node_match.auto_fill_nodes(got))
    check("M7 没有自动补挂", auto_ids == [], str(auto_ids))
    check("M7 「基孔制配合」不算 STRONG",
          all(g["match"] != "STRONG" or g["node_id"] != 21 for g in got),
          str([(g["node_name"], g["match"]) for g in got]))

    print("\n【M8 · 可复现】")
    first = ids(node_match.match_block_nodes(
        heading_path="任务一　认识互换性 / 一、标准与标准化", text="", pool=POOL))
    second = ids(node_match.match_block_nodes(
        heading_path="任务一　认识互换性 / 一、标准与标准化", text="", pool=POOL))
    check("M8 两次结果一致", first == second, f"{first} vs {second}")

    print("\n【M8b · 空池】")
    check("M8b 空池返回空", node_match.match_block_nodes(
        heading_path="任务一　认识互换性", text="", pool=[]) == [])


def _mock_entry(section) -> dict:
    """模型只给正文、**不给知识点**（复现真实反馈的场景）。"""
    return {
        "title": f"第 {section.index} 块要点",
        "content": f"第 {section.index} 块的正文要点（{TAG}）。",
        "entry_type": "CONCEPT",
        "source_ref": f"{TAG}#{section.index}",
        "suggested_node_ids": [],
        "confidence": 0.8,
        "warnings": [],
    }


def integration_tests() -> int:
    params = connection.get_connection_params()
    print("\nDB", params.get("host"), params.get("port"), params.get("dbname"))
    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("  [FAIL] 必须在 PostgreSQL 上跑")
        return 2

    teacher = User._base_manager.filter(username=f"{TAG.lower()}_t").first()
    if teacher is None:
        teacher = User.objects.create_user(
            username=f"{TAG.lower()}_t", password="Tmp@12345678",
            real_name="P4.6 标题匹配验收教师", role=Role.TEACHER, org_id=ORG_ID,
        )
    cli = APIClient()
    cli.force_authenticate(user=teacher)

    node = (
        KnowledgeNode.objects.for_org(ORG_ID)
        .filter(course_id=764, deleted_at__isnull=True).order_by("id").first()
    )
    if node is None:
        print("  [SKIP] 课程 764 没有知识点，M9-M11 需要真实课程树")
        return 0

    text = (
        "# 任务一　认识互换性\n"
        "## 一、标准与标准化\n"
        "标准是对重复性事物和概念所做的统一规定；标准化是制定、发布及实施标准的过程。\n"
        "\n"
        "## 二、互换性\n"
        "互换性是指同一规格的一批零件中任取其一，不需修配即可装配并满足使用要求。\n"
        "\n"
        "# 任务二　认识尺寸公差\n"
        "## 一、尺寸相关术语\n"
        "公称尺寸由图样规范确定；实际尺寸是测量所得的尺寸。\n"
        "\n"
        "## 二、尺寸偏差与尺寸公差\n"
        "尺寸偏差等于某一尺寸减其公称尺寸；尺寸公差等于最大极限尺寸减最小极限尺寸。\n"
    )
    upload = SimpleUploadedFile(
        f"{TAG}_demo.txt", text.encode("utf-8"), content_type="text/plain")

    with transaction.atomic():
        r = cli.post("/api/v1/knowledge/documents/", {
            "file": upload, "title": f"{TAG} 标题匹配验收资料",
            "visibility": "ORG", "course_id": node.course_id,
        }, format="multipart")
        doc_id = (r.json().get("data") or {}).get("id")
        check("M9 上传成功", r.status_code == 201 and bool(doc_id),
              f"status={r.status_code} id={doc_id}")
        cli.put(f"/api/v1/knowledge/documents/{doc_id}/nodes/",
                {"node_ids": [node.pk]}, format="json")

        # ★ 打桩打在**编排器**而不是 `parse_document`：后者的内部
        #   （候选洗白、标题兜底、node_match 摘要）正是本脚本要验的东西，
        #   打在它上面等于把被测代码一起替换掉了。
        def fake_invoke(req, ctx=None):
            return SimpleNamespace(
                ok=True, status="OK", error_message="", call_log_id=0,
                provider="stub", model="stub",
                usage=SimpleNamespace(input_tokens=0, output_tokens=0),
                cost_yuan=0.0, latency_ms=0, retries=0, degraded_from=[],
                restored_data=lambda mapping: {
                    "entries": [{
                        "title": "桩条目",
                        "content": "桩正文（模型只给正文，不给知识点）。",
                        "entry_type": "CONCEPT",
                        "source_ref": f"{TAG} 桩",
                        "suggested_node_ids": [],
                        "confidence": 0.8,
                        "warnings": [],
                    }]
                },
            )

        with patch.object(import_service.AIOrchestrator, "invoke",
                          side_effect=fake_invoke):
            data = import_service.parse_document(
                org_id=ORG_ID, text=text, filename=f"{TAG}.txt",
                node_hints=[node.pk], operator_id=teacher.pk,
                batch_ref=f"{TAG}-b1",
            )

        cands = data.get("candidates") or []
        matched = [c for c in cands if c.get("suggested_node_ids")]
        print("\n【M9 · 模型全空 → 按标题补挂】")
        check("M9 候选非空", bool(cands), f"n={len(cands)}")
        check("M9 全部候选都有知识点",
              len(matched) == len(cands), f"{len(matched)}/{len(cands)}")
        check("M9 至少一半标为 HEADING",
              sum(1 for c in matched if c.get("node_match_source") == "HEADING")
              >= max(1, len(matched) // 2),
              str([c.get("node_match_source") for c in matched]))
        check("M9 补挂的候选带「按标题」提示",
              any("按标题自动匹配" in w
                  for c in matched for w in (c.get("warnings") or [])),
              str([c.get("warnings") for c in matched][:2]))

        print("\n【M10 · 模型给了范围外的 id】")
        def fake_invoke_oos(req, ctx=None):
            out = fake_invoke(req, ctx)
            original = out.restored_data
            out.restored_data = lambda mapping: {
                "entries": [{
                    **original(mapping)["entries"][0],
                    # 跨任务节点（本块候选范围外，但确实是本机构的点）
                    "suggested_node_ids": [2652],
                }]
            }
            return out

        with patch.object(import_service.AIOrchestrator, "invoke",
                          side_effect=fake_invoke_oos):
            data2 = import_service.parse_document(
                org_id=ORG_ID, text=text, filename=f"{TAG}.txt",
                node_hints=[node.pk], operator_id=teacher.pk,
                batch_ref=f"{TAG}-b2",
            )
        c2 = data2.get("candidates") or []
        filtered = [c for c in c2 if any("不在本块的候选范围内" in w
                                         for w in (c.get("warnings") or []))]
        check("M10 范围外 id 被过滤并留痕", bool(filtered),
              f"n={len(filtered)}")
        check("M10 过滤后仍按标题兜底",
              all(c.get("suggested_node_ids") for c in c2),
              str([c.get("suggested_node_ids") for c in c2]))

        print("\n【M11 · node_match 摘要】")
        nm = data.get("node_match") or {}
        check("M11 候选池有节点", int(nm.get("pool_nodes") or 0) > 0,
              str(nm.get("pool_nodes")))
        check("M11 有块命中标题",
              int(nm.get("blocks_with_heading_match") or 0) > 0,
              str(nm.get("blocks_with_heading_match")))
        check("M11 有候选由标题补挂",
              int(nm.get("candidates_filled_by_heading") or 0) > 0,
              str(nm.get("candidates_filled_by_heading")))

        print("\n[rollback] P4.6 造数已回滚，活库未污染")
        transaction.set_rollback(True)
    return 0


def main() -> int:
    pure_tests()
    rc = integration_tests()
    print("\n" + "=" * 60)
    print(f"P4.6 标题匹配: PASS {PASS} / FAIL {FAIL}")
    print("=" * 60)
    return 0 if (FAIL == 0 and rc == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
