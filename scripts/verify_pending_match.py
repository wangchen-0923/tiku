"""待匹配知识卡验收（2026-12-01）。

★ 目标：老师上传资料时课程树里没有合适的知识点，**也能入库**；
  等知识点建好后自动或手动挂上，不让「没有点」卡死整条链路。

守七件事：

  P1 无知识点候选可入库：进 `pending` 桶，不判失败；条目 `needs_match=True`
  P2 `?unmatched=1` 能查到它，并带候选知识点
  P3 `auto-match` 预演（dry_run）不写库；正式跑只挂有把握的
  P4 新建同名知识点 → 建点接口自动认领这张卡（`auto_matched_entries`）
  P5 手动挂点：跨课程 400 并点名冲突课程；本课程 200 且待匹配解除
  P6 `allow_unmatched=false` 回到旧口径：无点候选进 `failed`
  P7 提示词与 schema 已带「资料体检 / 校准备注」（不调模型，查配置）

构造数据全部在**必定回滚**的事务里自建。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"
os.environ.pop("ZF_DB_ENGINE", None)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.ai.models import AIPromptTemplate, PromptTemplateStatus  # noqa: E402
from apps.common.constants import AssetKind  # noqa: E402
from apps.knowledge.import_service import (  # noqa: E402
    OUTPUT_SCHEMA,
    _normalize_candidate,
    _dedupe_audit,
)
from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    KnowledgeDocument,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
    Task,
)
from apps.media.models import Asset  # noqa: E402
from apps.org.models import Org  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def data_of(resp):
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        return {}
    return (body.get("data") or {}) if isinstance(body, dict) else {}


def main() -> int:
    with transaction.atomic():
        org = Org.objects.create(name="待匹配验收机构", short_name="待匹配")
        course = Course.objects.create(
            org=org, name="待匹配验收课程", code="PM-COURSE", kind="CUSTOM",
        )
        chapter = Chapter.objects.create(
            org=org, course=course, subject=course.code, seq=1, name="第一章")
        task = Task.objects.create(
            org=org, course=course, chapter=chapter,
            seq=1, name="任务一", code="PM-TASK")
        other_course = Course.objects.create(
            org=org, name="另一门课", code="PM-OTHER", kind="CUSTOM",
        )
        oc_ch = Chapter.objects.create(
            org=org, course=other_course, subject=other_course.code,
            seq=1, name="别课第一章")
        oc_task = Task.objects.create(
            org=org, course=other_course, chapter=oc_ch,
            seq=1, name="别课任务", code="PM-OTHER-T")
        teacher = User.objects.create(
            username="pending-teacher", org=org,
            real_name="待匹配验收教师", role=Role.TEACHER,
        )
        course.created_by = teacher
        course.save(update_fields=["created_by"])
        other_course.created_by = teacher
        other_course.save(update_fields=["created_by"])

        asset = Asset.objects.create(
            org=org, kind=AssetKind.KNOWLEDGE_ATTACH,
            oss_key=f"pm/{org.pk}/doc.txt", mime="text/plain",
            byte_size=1, sha256="4" * 64,
        )
        doc = KnowledgeDocument.objects.create(
            org=org, course=course, asset=asset, title="待匹配资料",
            source_filename="pm.txt", full_text="配合制分为基孔制与基轴制。",
            created_by=teacher,
        )

        cli = APIClient()
        cli.force_authenticate(user=teacher)

        print("\n【P1 · 无知识点候选可入库】")
        title = "待匹配：配合制的定义"
        r = cli.post(
            f"/api/v1/knowledge/documents/{doc.pk}/commit/",
            {
                "batch_ref": "pm-batch-1",
                "candidates": [{
                    "candidate_seq": 1,
                    "section_no": 1,
                    "title": title,
                    "content": "配合制分为基孔制与基轴制，优先采用基孔制。",
                    "entry_type": "CONCEPT",
                    "source_ref": "第一章",
                    "suggested_node_ids": [],
                }],
            },
            format="json",
        )
        d = data_of(r)
        check("P1 入库 200", r.status_code == 200, f"status={r.status_code}")
        check("P1 记为新 1 条", d.get("created") == 1, str(d.get("created")))
        check("P1 失败 0 条", d.get("failed") == 0, str(d.get("failed")))
        check("P1 pending_count=1", d.get("pending_count") == 1,
              str(d.get("pending_count")))
        entry_id = (d.get("created_entry_ids") or [None])[0]
        check("P1 有 entry_id", bool(entry_id), str(d.get("created_entry_ids")))
        entry = KnowledgeEntry.objects.get(pk=entry_id)
        check("P1 条目真的没有知识点",
              KnowledgeEntryNode.objects.filter(entry=entry).count() == 0)
        check("P1 条目有归属课程", entry.course_id == course.pk,
              str(entry.course_id))

        print("\n【P2 · 待匹配列表带候选】")
        r = cli.get(
            "/api/v1/knowledge/entries/",
            {"unmatched": 1, "course_id": course.pk},
        )
        d = data_of(r)
        ids = [x.get("id") for x in (d.get("items") or [])]
        check("P2 列表含这张卡", entry_id in ids, str(ids))
        row = next((x for x in d.get("items") or [] if x.get("id") == entry_id), {})
        check("P2 needs_match=True", row.get("needs_match") is True,
              str(row.get("needs_match")))
        check("P2 带 suggestions 字段", isinstance(row.get("suggestions"), list),
              str(type(row.get("suggestions"))))

        print("\n【P3 · 自动匹配预演不写库】")
        r = cli.post(
            "/api/v1/knowledge/entries/auto-match/",
            {"course_id": course.pk, "dry_run": True}, format="json",
        )
        d = data_of(r)
        check("P3 预演 200", r.status_code == 200, f"status={r.status_code}")
        check("P3 预演命中 0（无同名点）", d.get("matched_count") == 0,
              str(d.get("matched_count")))
        check("P3 预演没写库",
              KnowledgeEntryNode.objects.filter(entry=entry).count() == 0)

        print("\n【P4 · 新建同名知识点自动认领】")
        r = cli.post(
            "/api/v1/knowledge/nodes/",
            {"task_id": task.pk, "name": "配合制的定义", "seq_in_task": 1},
            format="json",
        )
        d = data_of(r)
        node_id = d.get("id")
        check("P4 建点 201", r.status_code == 201, f"status={r.status_code}")
        check("P4 自动认领 1 张", d.get("auto_matched_entries") == 1,
              str(d.get("auto_matched_entries")))
        check("P4 卡已挂到这个点",
              list(KnowledgeEntryNode.objects.filter(
                  entry=entry).values_list("node_id", flat=True)) == [node_id],
              str(node_id))

        print("\n【P5 · 手动挂点：跨课程拒绝、本课程通过】")
        # 再造一张待匹配卡（内容与任何点名都不匹配）
        r = cli.post(
            f"/api/v1/knowledge/documents/{doc.pk}/commit/",
            {
                "batch_ref": "pm-batch-2",
                "candidates": [{
                    "candidate_seq": 2,
                    "section_no": 1,
                    "title": "一段无关的补充说明",
                    "content": "这是一段与知识点名称无关的补充说明文字。",
                    "entry_type": "CONCEPT",
                    "source_ref": "第一章",
                    "suggested_node_ids": [],
                }],
            },
            format="json",
        )
        d2 = data_of(r)
        entry2 = (d2.get("created_entry_ids") or [None])[0]
        check("P5 第二张卡入库", bool(entry2), str(d2.get("created_entry_ids")))

        oc_node = KnowledgeNode.objects.create(
            org=org, course=other_course, subject=other_course.code,
            task=oc_task, name="别课知识点", code="PM-OTHER-K1",
            level=4, path="PM",
        )
        r = cli.post(
            f"/api/v1/knowledge/entries/{entry2}/match/",
            {"node_ids": [oc_node.pk]}, format="json",
        )
        body = r.json() if r.status_code >= 400 else {}
        check("P5 跨课程 400", r.status_code == 400, f"status={r.status_code}")
        check("P5 点名冲突课程",
              (body.get("data") or {}).get("conflict_course_ids")
              == [other_course.pk],
              str(body.get("data")))

        own_node = KnowledgeNode.objects.create(
            org=org, course=course, subject=course.code, task=task,
            name="本课知识点", code="PM-K1", level=4, path="PM",
        )
        r = cli.post(
            f"/api/v1/knowledge/entries/{entry2}/match/",
            {"node_ids": [own_node.pk]}, format="json",
        )
        check("P5 本课程 200", r.status_code == 200, f"status={r.status_code}")
        check("P5 needs_match 解除", data_of(r).get("needs_match") is False,
              str(data_of(r).get("needs_match")))

        print("\n【P6 · allow_unmatched=false 回到旧口径】")
        r = cli.post(
            f"/api/v1/knowledge/documents/{doc.pk}/commit/",
            {
                "batch_ref": "pm-batch-3",
                "allow_unmatched": False,
                "candidates": [{
                    "candidate_seq": 3,
                    "section_no": 1,
                    "title": "严格模式下不应入库",
                    "content": "严格模式下没有知识点的候选必须失败。",
                    "entry_type": "CONCEPT",
                    "suggested_node_ids": [],
                }],
            },
            format="json",
        )
        d3 = data_of(r)
        check("P6 失败 1 条", d3.get("failed") == 1, str(d3.get("failed")))
        check("P6 没有新建", d3.get("created") == 0, str(d3.get("created")))

        print("\n【P7 · 体检与校准备注已进配置】")
        props = OUTPUT_SCHEMA["properties"]
        check("P7 schema 有 audit", "audit" in props, str(list(props)))
        entry_props = props["entries"]["items"]["properties"]
        check("P7 schema 有 calibration_notes",
              "calibration_notes" in entry_props, str(list(entry_props)))
        tpl = (
            AIPromptTemplate.objects
            .filter(
                key="jxzc.secondary_vocational.parse_kb_document",
                status=PromptTemplateStatus.ACTIVE,
            )
            .order_by("-version").first()
        )
        check("P7 生效模板存在", tpl is not None)
        check(
            "P7 模板含体检说明",
            bool(tpl) and "资料体检" in (tpl.system_prompt or ""),
            "模板里没有「资料体检」段落",
        )
        # 校准备注：候选层原样带出（不静默丢）
        from apps.knowledge.import_service import Section

        cand, reason = _normalize_candidate(
            {
                "title": "校准验收",
                "content": "原文缺单位，已按 GB/T 1800.1 补。",
                "entry_type": "CONCEPT",
                "calibration_notes": ["原文未给单位，按 GB/T 1800.1 补 mm"],
            },
            section=Section(index=1, heading_path="", text="原文", chars=2),
            filename="t.txt", valid_node_ids={own_node.pk},
        )
        check("P7 校准备注原样带出",
              bool(cand) and cand.get("calibration_notes") == ["原文未给单位，按 GB/T 1800.1 补 mm"],
              str(cand.get("calibration_notes") if cand else reason))
        # 体检去重（同一块同一问题报两遍 → 只留一条）
        deduped = _dedupe_audit([
            {"section_no": 1, "severity": "HIGH", "quote": "q", "issue": "i"},
            {"section_no": 1, "severity": "HIGH", "quote": "q", "issue": "i"},
            {"section_no": 2, "severity": "LOW", "quote": "x", "issue": "y"},
        ])
        check("P7 体检去重且按严重度排序",
              len(deduped) == 2 and deduped[0]["severity"] == "HIGH",
              str(deduped))

        transaction.set_rollback(True)

    print("\n=== PASS", PASS, "/ FAIL", FAIL, "===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
