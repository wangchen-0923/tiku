# -*- coding: utf-8 -*-
"""Web 端 JSON 建课导入接口回归（方案 A · Web 向导）。

覆盖：
  A. 离线共享服务（不写库）：
       · 分章 JSON 清洗/合并/自动编码/统计/大纲
       · 机械制图样板（2 章）26 项质检全 PASS（--strict 语义）
       · 单个已合并知识体系包可直接识别
       · 坏 JSON → K-01 FAIL 且带文件/行号；缺 course.json → K-02 FAIL
       · 重复知识点名 → K-11 FAIL 阻断
  B. 权限：
       · 未登录 401
       · 学生角色 403
       · 教师可预览（knowledge.node.manage 能力）
       · 教师 commit PUBLIC → 403
       · 未登记能力名调用 has_capability 抛 KeyError（不静默放行）
  C. 接口：
       · preview 返回统计/26 项质检/前几章大纲且不落库
       · preview 坏文件带 file/line
       · docs 返回模板与指南，且与服务端部署副本逐字一致（docs ↔ pack_docs）
       · commit 质检 FAIL → 400 且不建课
       · commit 缺 major_id / 不存在专业 → 400
       · commit（学校平台账户，PUBLIC）→ 200：课程/章/任务/知识点/知识卡（v1 版本）/图谱边
       · 同一份文件再次 commit → 幂等（created 全 0、无重复行）
       · 教师个人课（PERSONAL）可与管理员公共课同码共存
       · sync_edges=false 不写图谱边
  D. 模板/指南副本一致性：`server/apps/knowledge/pack_docs/*` == `docs/教研填报模板/*`

★ 全程自建机构/教师/管理员 fixture，在必定回滚的事务里执行，不依赖活库数据。
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1",
    "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou",
    "ZF_DB_USER": "zhifou",
    "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ.setdefault(k, v)

import django  # noqa: E402

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.common.permissions import has_capability  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    KnowledgeEdge,
    KnowledgeEntry,
    KnowledgeEntryVersion,
    KnowledgeNode,
    Task,
)
from apps.knowledge.pack_import_service import (  # noqa: E402
    PackFormatError,
    check_pack_text,
    clean_json_text,
    merge_folder_to_pack,
    pack_stats,
    prepare_pack,
    preview_payload,
)
from apps.org.models import Major, Org, OrgType  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  [FAIL] {name}  {detail}")


SAMPLE_DIR = ROOT / "docs" / "教研填报模板" / "样例-机械制图"
DOCS_DIR = ROOT / "docs" / "教研填报模板"
PACK_DOCS_DIR = ROOT / "server" / "apps" / "knowledge" / "pack_docs"

PREVIEW_URL = "/api/v1/knowledge/courses/import-pack/preview/"
COMMIT_URL = "/api/v1/knowledge/courses/import-pack/commit/"
DOCS_URL = "/api/v1/knowledge/courses/import-pack/docs/"


def sample_docs() -> dict[str, str]:
    return {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(SAMPLE_DIR.glob("*.json"))
    }


def upload_files(docs: dict[str, str]) -> list[SimpleUploadedFile]:
    return [
        SimpleUploadedFile(name, raw.encode("utf-8"), content_type="application/json")
        for name, raw in docs.items()
    ]


def data_of(resp) -> dict:
    body = resp.json()
    return body.get("data") or {}


def err_code(resp) -> str:
    return str((resp.json() or {}).get("code") or "")


# ══════════════════════════════════════════════════════════════
# A. 离线共享服务
# ══════════════════════════════════════════════════════════════
print("== A. 离线共享服务（清洗 / 合并 / 26 项质检）==")
docs = sample_docs()
check("样板文件齐备（course.json + 2 分章）",
      set(docs) == {"course.json", "01_制图基本知识与技能.json", "02_投影基础与三视图.json"},
      str(list(docs)))

check("clean_json_text 剥离围栏/尾逗号",
      json.loads(clean_json_text("结果：\n```json\n{\"a\": [1, 2,],}\n```")) == {"a": [1, 2]})

prep = prepare_pack(docs)
check("分章合并成功", prep["error"] is None and prep["pack"] is not None,
      str(prep["error"]))
pack = prep["pack"]
st = pack_stats(pack)
check("自动统计：2 章 / 4 任务 / 16 知识点 / 48 条目 / 13 图谱边",
      st == {"parts": 0, "chapters": 2, "tasks": 4, "knowledge_nodes": 16,
             "knowledge_entries": 48, "edges": 13},
      json.dumps(st, ensure_ascii=False))
check("自动生成三级编码（JXZT-C02-T02-K04）",
      pack["chapters"][1]["tasks"][1]["knowledge"][3]["code"] == "JXZT-C02-T02-K04")
rep = prep["report"]
check("26 项质检全部 PASS（0 WARN / 0 FAIL）",
      len(rep.rows) == 26 and rep.count("PASS") == 26
      and rep.count("WARN") == 0 and rep.count("FAIL") == 0,
      json.dumps(rep.to_dict(), ensure_ascii=False)[:300])

# 单个已合并知识体系包
merged = json.dumps(pack, ensure_ascii=False)
prep_single = prepare_pack({"JXZT-知识体系包.json": merged})
check("单个已合并知识体系包可直接预览",
      prep_single["error"] is None
      and prep_single["report"].count("FAIL") == 0
      and prep_single["files"][0]["role"] == "pack",
      str(prep_single["error"]))

# 坏 JSON → K-01 FAIL 带文件/行号
bad_raw = docs["02_投影基础与三视图.json"].replace('"chapter_seq": 2,', '"chapter_seq": 2,,', 1)
prep_bad = prepare_pack({"course.json": docs["course.json"],
                         "01_制图基本知识与技能.json": docs["01_制图基本知识与技能.json"],
                         "02_投影基础与三视图.json": bad_raw})
payload_bad = preview_payload(prep_bad)
item0 = payload_bad["checks"]["items"][0]
check("坏 JSON → K-01 FAIL 且带文件名/行号",
      payload_bad["can_commit"] is False
      and item0["code"] == "K-01" and item0["state"] == "FAIL"
      and item0.get("file") == "02_投影基础与三视图.json"
      and isinstance(item0.get("line"), int),
      json.dumps(item0, ensure_ascii=False))
check("坏文件在 files 列表中被标记",
      any(f["name"] == "02_投影基础与三视图.json" and f["ok"] is False
          for f in payload_bad["files"]),
      json.dumps(payload_bad["files"], ensure_ascii=False))

# 缺 course.json
prep_missing = prepare_pack({"01_制图基本知识与技能.json": docs["01_制图基本知识与技能.json"]})
check("缺 course.json → 阻断并带原因",
      prep_missing["error"] is not None
      and "course.json" in str(prep_missing["error"])
      and preview_payload({**prep_missing})["can_commit"] is False,
      str(prep_missing["error"]))

# 重复知识点名 → K-11 FAIL
dup_ch2 = docs["02_投影基础与三视图.json"].replace("三视图的形成", "图样与图线", 1)
# 仅替换 name 字段（不破坏 edges 也无妨）
prep_dup = prepare_pack({
    "course.json": docs["course.json"],
    "01_制图基本知识与技能.json": docs["01_制图基本知识与技能.json"],
    "02_投影基础与三视图.json": dup_ch2,
})
k11 = next(r for r in prep_dup["report"].rows if r["code"] == "K-11")
check("跨任务同名知识点 → K-11 FAIL",
      k11["state"] == "FAIL" and "图样与图线" in k11["detail"], json.dumps(k11, ensure_ascii=False))
check("FAIL 时 can_commit=false",
      preview_payload(prep_dup)["can_commit"] is False)

# 严格模式 WARN → FAIL
report_text = check_pack_text(merged, expected_course_code="JXZT", filename="x.json")
check("check_pack_text 单文本质检 26 项全 PASS",
      len(report_text.rows) == 26 and report_text.count("FAIL") == 0)

# 文件夹兼容（命令行沿用）
pack_folder, edges_folder = merge_folder_to_pack(SAMPLE_DIR)
check("merge_folder_to_pack 兼容命令行入口",
      pack_folder["course"]["code"] == "JXZT" and len(edges_folder) == 13)


# ══════════════════════════════════════════════════════════════
# B/C/D. 接口与权限（事务内自建 fixture，结束回滚）
# ══════════════════════════════════════════════════════════════
print("\n== B/C/D. 接口 / 权限 / 幂等入库（事务回滚）==")

tag = uuid.uuid4().hex[:8]
with transaction.atomic():
    org = Org.objects.create(name=f"ZFTEST 导入回归 {tag}", type=OrgType.SCHOOL)
    major = Major.objects.create(org=org, name="机械制造技术", code="JX01")
    admin = User.objects.create_user(
        username=f"zf_pack_admin_{tag}", password="x", org=org, role=Role.ORG_ADMIN)
    teacher = User.objects.create_user(
        username=f"zf_pack_teacher_{tag}", password="x", org=org, role=Role.TEACHER)
    student = User.objects.create_user(
        username=f"zf_pack_student_{tag}", password="x", org=org, role=Role.STUDENT)

    # 能力登记守卫
    try:
        has_capability(teacher, "not.registered.capability")
        unknown_raised = False
    except KeyError:
        unknown_raised = True
    check("未登记能力名抛 KeyError（不静默放行）", unknown_raised)
    check("教师具备 knowledge.node.manage",
          has_capability(teacher, "knowledge.node.manage") is True)
    check("学生不具备 knowledge.node.manage",
          has_capability(student, "knowledge.node.manage") is False)

    # ── 未登录 / 学生 ──
    anon = APIClient()
    r = anon.post(PREVIEW_URL, {"files": upload_files(docs)}, format="multipart")
    check("未登录 preview → 401", r.status_code == 401, f"status={r.status_code}")

    c_student = APIClient()
    c_student.force_authenticate(user=student)
    r = c_student.post(PREVIEW_URL, {"files": upload_files(docs)}, format="multipart")
    check("学生 preview → 403", r.status_code == 403, f"status={r.status_code}")

    # ── 教师预览 ──
    c_teacher = APIClient()
    c_teacher.force_authenticate(user=teacher)
    before_courses = Course.objects.filter(org=org).count()
    r = c_teacher.post(PREVIEW_URL, {"files": upload_files(docs)}, format="multipart")
    d = data_of(r)
    check("教师 preview → 200", r.status_code == 200, r.content[:200].decode("utf-8", "replace"))
    check("preview 返回统计与 26 项质检",
          d.get("can_commit") is True
          and d.get("counts", {}).get("chapters") == 2
          and d.get("counts", {}).get("edges") == 13
          and d.get("checks", {}).get("total") == 26
          and d.get("checks", {}).get("fail") == 0,
          json.dumps(d, ensure_ascii=False)[:300])
    check("preview 返回前几章目录树（2 章，任务/知识点齐）",
          len(d.get("outline", [])) == 2
          and d["outline"][0]["tasks"][0]["knowledge"][0]["code"].startswith("JXZT-C01-T01-K01"),
          json.dumps(d.get("outline", []), ensure_ascii=False)[:200])
    check("preview 不写库", Course.objects.filter(org=org).count() == before_courses)

    # preview 坏文件带 file/line
    bad_docs = dict(docs)
    bad_docs["02_投影基础与三视图.json"] = bad_raw
    r = c_teacher.post(PREVIEW_URL, {"files": upload_files(bad_docs)}, format="multipart")
    d_bad = data_of(r)
    check("preview 坏 JSON → 200 + K-01 FAIL 带文件名/行号",
          r.status_code == 200 and d_bad.get("can_commit") is False
          and d_bad["checks"]["items"][0].get("file") == "02_投影基础与三视图.json"
          and isinstance(d_bad["checks"]["items"][0].get("line"), int),
          json.dumps(d_bad.get("checks", {}), ensure_ascii=False)[:200])

    # ── docs 文档接口 ──
    r = c_teacher.get(DOCS_URL)
    d_docs = data_of(r)
    check("docs 端点返回模板与指南正文",
          r.status_code == 200
          and "分章 JSON 版" in d_docs.get("template", "")
          and "JSON 批量建课" in d_docs.get("guide", ""),
          r.content[:200].decode("utf-8", "replace"))

    # ── 教师 commit PUBLIC → 403 ──
    r = c_teacher.post(COMMIT_URL, {
        "files": upload_files(docs), "major_id": major.id, "kind": "PUBLIC",
    }, format="multipart")
    check("教师 commit PUBLIC → 403", r.status_code == 403, f"status={r.status_code}")

    # ── 管理员 commit 质检 FAIL → 400 且不落库 ──
    c_admin = APIClient()
    c_admin.force_authenticate(user=admin)
    r = c_admin.post(COMMIT_URL, {
        "files": upload_files(bad_docs), "major_id": major.id, "kind": "PUBLIC",
    }, format="multipart")
    check("commit 质检 FAIL → 400 且不建课",
          r.status_code == 400 and Course.objects.filter(org=org).count() == 0,
          f"status={r.status_code}")

    # ── major_id 校验 ──
    r = c_admin.post(COMMIT_URL, {
        "files": upload_files(docs), "kind": "PUBLIC",
    }, format="multipart")
    check("commit 缺 major_id → 400", r.status_code == 400, f"status={r.status_code}")
    r = c_admin.post(COMMIT_URL, {
        "files": upload_files(docs), "major_id": 99999999, "kind": "PUBLIC",
    }, format="multipart")
    check("commit 不存在专业 → 400", r.status_code == 400, f"status={r.status_code}")
    check("以上失败均未写入课程", Course.objects.filter(org=org).count() == 0)

    # ── 管理员 commit PUBLIC ──
    r = c_admin.post(COMMIT_URL, {
        "files": upload_files(docs), "major_id": major.id, "kind": "PUBLIC",
        "sync_edges": "true",
    }, format="multipart")
    d_commit = data_of(r)
    check("管理员 commit PUBLIC → 200", r.status_code == 200,
          r.content[:300].decode("utf-8", "replace"))
    stats1 = d_commit.get("stats", {})
    check("首次入库新增：章 2 / 任务 4 / 点 16 / 卡 48 / v1 版本 48 / 边 13",
          stats1.get("created", {}).get("chapter") == 2
          and stats1.get("created", {}).get("task") == 4
          and stats1.get("created", {}).get("node") == 16
          and stats1.get("created", {}).get("entry") == 48
          and stats1.get("created", {}).get("version") == 48
          and stats1.get("created", {}).get("edge") == 13,
          json.dumps(stats1, ensure_ascii=False)[:400])
    cid = d_commit.get("course_id")
    course = Course.objects.get(pk=cid)
    check("课程 kind=PUBLIC 且 review_status=APPROVED（公共课程库可见）",
          course.kind == "PUBLIC" and course.review_status == "APPROVED"
          and course.major_id == major.id and course.created_by_id == admin.id,
          f"kind={course.kind} review={course.review_status}")
    check("库内结构：2 章 / 4 任务 / 16 点 / 48 卡 / 48 个 v1 版本 / 13 边",
          Chapter.objects.filter(course=course).count() == 2
          and Task.objects.filter(course=course).count() == 4
          and KnowledgeNode.objects.filter(course=course).count() == 16
          and KnowledgeEntry.objects.filter(course=course).count() == 48
          and KnowledgeEntryVersion.objects.filter(entry__course=course, version_no=1).count() == 48
          and KnowledgeEdge.objects.filter(org=org, from_node__course=course).count() == 13)
    check("返回 course_id 与课程名",
          d_commit.get("course", {}).get("code") == "JXZT"
          and d_commit.get("course", {}).get("name") == "机械制图"
          and isinstance(cid, int))

    # ── 幂等：同文件再次 commit ──
    r = c_admin.post(COMMIT_URL, {
        "files": upload_files(docs), "major_id": major.id, "kind": "PUBLIC",
    }, format="multipart")
    d2 = data_of(r)
    st2 = d2.get("stats", {})
    check("重复 commit 返回同一 course_id",
          r.status_code == 200 and d2.get("course_id") == cid,
          f"status={r.status_code}, id2={d2.get('course_id')}")
    check("重复 commit created 全 0、skipped 全量",
          all(v == 0 for v in st2.get("created", {}).values())
          and st2.get("skipped", {}).get("chapter") == 2
          and st2.get("skipped", {}).get("node") == 16
          and st2.get("skipped", {}).get("entry") == 48
          and st2.get("skipped", {}).get("edge") == 13,
          json.dumps(st2, ensure_ascii=False)[:400])
    check("重复 commit 不产生任何副本",
          Course.objects.filter(org=org, code="JXZT").count() == 1
          and Chapter.objects.filter(course=course).count() == 2
          and KnowledgeNode.objects.filter(org=org, code__startswith="JXZT-").count() == 16
          and KnowledgeEntry.objects.filter(course=course).count() == 48
          and KnowledgeEdge.objects.filter(org=org, from_node__course=course).count() == 13)

    # ── 教师个人课 PERSONAL 同码共存，且 sync_edges=false 不写边 ──
    r = c_teacher.post(COMMIT_URL, {
        "files": upload_files(docs), "major_id": major.id, "kind": "PERSONAL",
        "sync_edges": "false",
    }, format="multipart")
    d_teach = data_of(r)
    check("教师 commit PERSONAL → 200", r.status_code == 200,
          r.content[:300].decode("utf-8", "replace"))
    t_course = Course.objects.filter(pk=d_teach.get("course_id")).first()
    check("个人课程与管理员公共课同码共存（唯一键含 created_by）",
          t_course is not None and t_course.created_by_id == teacher.id
          and t_course.kind == "PERSONAL" and t_course.review_status == "NONE"
          and Course.objects.filter(org=org, code="JXZT").count() == 2)
    check("sync_edges=false 不写该课的图谱边",
          KnowledgeEdge.objects.filter(org=org, from_node__course=t_course).count() == 0
          and d_teach.get("stats", {}).get("edge_ok") == 0,
          json.dumps(d_teach.get("stats", {}), ensure_ascii=False)[:200])

    # ── 非 .json 文件被拒 ──
    r = c_teacher.post(PREVIEW_URL, {
        "files": [SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")],
    }, format="multipart")
    check("上传非 .json 文件 → 400", r.status_code == 400, f"status={r.status_code}")

    transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
# D. 文档副本一致性
# ══════════════════════════════════════════════════════════════
print("\n== D. 模板/指南副本一致性 ==")
tpl_repo = (DOCS_DIR / "AI整理知识库-分章JSON提示词模板.md").read_text(encoding="utf-8")
tpl_srv = (PACK_DOCS_DIR / "prompt_template.md").read_text(encoding="utf-8")
guide_repo = (DOCS_DIR / "教研组操作指南.md").read_text(encoding="utf-8")
guide_srv = (PACK_DOCS_DIR / "operator_guide.md").read_text(encoding="utf-8")
check("服务端 prompt_template.md 与仓库模板逐字一致", tpl_repo == tpl_srv)
check("服务端 operator_guide.md 与仓库操作指南逐字一致", guide_repo == guide_srv)


print("\n" + "=" * 72)
print(f"Web JSON 建课导入回归：通过 {PASS} 项，失败 {FAIL} 项")
if FAILED:
    print("FAIL:")
    for n in FAILED:
        print("  -", n)
print("=" * 72)
sys.exit(1 if FAIL else 0)
