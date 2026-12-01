"""资料按课程隔离验收（2026-12-01）。

★ 背景：上传接口此前**不收课程**、列表**不按课程过滤**，全库资料
  `course_id` 全为 null，页面只能把各课资料混在一起看。本轮改为：

    · `POST /documents/` 的 `course_id` **必填**（缺了 400，不默认第一门课）
    · 列表 `?course_id=` 收窄，`?unassigned=1` 看存量未归类
    · `PATCH /documents/{id}/` 改课程；已挂点必须都属于目标课程

本脚本守七件事：

  D1 缺 course_id → 400，且**不建资料**
  D2 课程不属于本机构 → 404（不是静默空列表）
  D3 带课程上传 → 201，`course_id / course_name` 落库并回传
  D4 列表按课程收窄：A 有、B 无
  D5 `unassigned=1` 能看到存量未归类
  D6 已挂 A 的点却改到 B → 400，且 `conflict_course_ids` 点名 A
  D6b 挂别的课的知识点 → 400（资料与点必须同课程）
  D7 摘点后改到 B → 200；另一个教师改本课 → 403

构造数据全部在**必定回滚**的事务里自建（记 id、不碰既有行）。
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

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeNode,
    Task,
)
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
    except Exception:  # noqa: BLE001 —— 非 JSON 响应不炸脚本
        return {}
    return (body.get("data") or {}) if isinstance(body, dict) else {}


def upload(cli, *, title: str, course_id=None, text: str = "第一段正文。\n"):
    payload = {
        "file": SimpleUploadedFile(
            f"{title}.txt", text.encode("utf-8"), content_type="text/plain"),
        "title": title,
        "visibility": "ORG",
    }
    if course_id is not None:
        payload["course_id"] = course_id
    return cli.post(
        "/api/v1/knowledge/documents/", payload, format="multipart")


def main() -> int:
    with transaction.atomic():
        org = Org.objects.create(name="课程隔离验收机构", short_name="课隔")
        other_org = Org.objects.create(name="课程隔离验收他校", short_name="他校")

        teacher = User.objects.create(
            username="course-scope-teacher", org=org,
            real_name="课程隔离验收教师", role=Role.TEACHER,
        )
        other_teacher = User.objects.create(
            username="course-scope-other", org=org,
            real_name="同校另一教师", role=Role.TEACHER,
        )

        def make_course(name: str, code: str, owner, o=org):
            return Course.objects.create(
                org=o, name=name, code=code, kind="CUSTOM", created_by=owner,
            )

        course_a = make_course("隔离验收课程A", "SCOPE-A", teacher)
        course_b = make_course("隔离验收课程B", "SCOPE-B", teacher)
        foreign = make_course("他校课程", "SCOPE-X", None, o=other_org)

        chapter = Chapter.objects.create(
            org=org, course=course_a, subject=course_a.code, seq=1, name="第一章")
        task = Task.objects.create(
            org=org, course=course_a, chapter=chapter,
            seq=1, name="任务一", code="SCOPE-TASK")
        node_a = KnowledgeNode.objects.create(
            org=org, course=course_a, subject=course_a.code, task=task,
            name="A 课知识点", code="SCOPE-A-K1", level=4, path="SCOPE",
        )
        chapter_b = Chapter.objects.create(
            org=org, course=course_b, subject=course_b.code, seq=1, name="B 第一章")
        task_b = Task.objects.create(
            org=org, course=course_b, chapter=chapter_b,
            seq=1, name="B 任务一", code="SCOPE-TASK-B")
        node_b = KnowledgeNode.objects.create(
            org=org, course=course_b, subject=course_b.code, task=task_b,
            name="B 课知识点", code="SCOPE-B-K1", level=4, path="SCOPE",
        )

        cli = APIClient()
        cli.force_authenticate(user=teacher)

        print("\n【D1 · 缺 course_id → 400，且不建资料】")
        before = KnowledgeDocument.objects.filter(org=org).count()
        r = upload(cli, title="无课程资料")
        after = KnowledgeDocument.objects.filter(org=org).count()
        check("D1 400", r.status_code == 400, f"status={r.status_code}")
        check("D1 文案点明 course_id",
              "course_id" in str(getattr(r, "data", "")),
              str(getattr(r, "data", ""))[:120])
        check("D1 没有落库", before == after, f"{before} -> {after}")

        print("\n【D2 · 他校课程 → 404】")
        r = upload(cli, title="跨机构课程资料", course_id=foreign.pk)
        check("D2 404", r.status_code == 404, f"status={r.status_code}")

        print("\n【D3 · 带课程上传 → 落库并回传课程】")
        r = upload(cli, title="A课资料", course_id=course_a.pk)
        d = data_of(r)
        doc_id = d.get("id")
        check("D3 201", r.status_code == 201, f"status={r.status_code}")
        check("D3 course_id 已写", d.get("course_id") == course_a.pk,
              str(d.get("course_id")))
        check("D3 course_name 回传", d.get("course_name") == course_a.name,
              str(d.get("course_name")))
        if doc_id:
            check("D3 库里 course_id 一致",
                  KnowledgeDocument.objects.get(pk=doc_id).course_id == course_a.pk)

        print("\n【D4 · 列表按课程收窄】")
        r = cli.get("/api/v1/knowledge/documents/", {"course_id": course_a.pk})
        ids_a = [x.get("id") for x in (data_of(r).get("items") or [])]
        check("D4 A 课列表包含本次资料", doc_id in ids_a, str(ids_a))
        r = cli.get("/api/v1/knowledge/documents/", {"course_id": course_b.pk})
        ids_b = [x.get("id") for x in (data_of(r).get("items") or [])]
        check("D4 B 课列表不含它", doc_id not in ids_b, str(ids_b))

        print("\n【D5 · 未归类桶】")
        orphan = KnowledgeDocument.objects.create(
            org=org, course=None, asset_id=KnowledgeDocument.objects.get(
                pk=doc_id).asset_id,
            title="存量未归类资料", parse_status="PENDING", created_by=teacher,
        )
        r = cli.get("/api/v1/knowledge/documents/", {"unassigned": 1})
        ids_un = [x.get("id") for x in (data_of(r).get("items") or [])]
        check("D5 未归类列表含它", orphan.pk in ids_un, str(ids_un))
        r = cli.get("/api/v1/knowledge/documents/", {"course_id": course_a.pk})
        ids_a2 = [x.get("id") for x in (data_of(r).get("items") or [])]
        check("D5 按课程过滤时不含未归类", orphan.pk not in ids_a2, str(ids_a2))

        print("\n【D6 · 已挂 A 的点 → 不能改到 B】")
        KnowledgeDocumentNode.objects.create(
            org=org, document_id=doc_id, node=node_a, source="TEACHER")
        r = cli.patch(f"/api/v1/knowledge/documents/{doc_id}/",
                      {"course_id": course_b.pk}, format="json")
        body = r.json() if r.status_code >= 400 else {}
        check("D6 400", r.status_code == 400, f"status={r.status_code}")
        check("D6 点名冲突课程",
              (body.get("data") or {}).get("conflict_course_ids") == [course_a.pk],
              str(body.get("data")))

        print("\n【D6b · 不能挂别的课的知识点】")
        r = cli.put(f"/api/v1/knowledge/documents/{doc_id}/nodes/",
                    {"node_ids": [node_b.pk]}, format="json")
        b2 = r.json() if r.status_code >= 400 else {}
        check("D6b 400", r.status_code == 400, f"status={r.status_code}")
        check("D6b 点名冲突课程",
              (b2.get("data") or {}).get("conflict_course_ids") == [course_b.pk],
              str(b2.get("data")))

        print("\n【D7 · 摘点后可改课；别人不能改】")
        KnowledgeDocumentNode.objects.filter(document_id=doc_id).delete()
        r = cli.patch(f"/api/v1/knowledge/documents/{doc_id}/",
                      {"course_id": course_b.pk}, format="json")
        check("D7 200", r.status_code == 200, f"status={r.status_code}")
        check("D7 课程已改", data_of(r).get("course_id") == course_b.pk,
              str(data_of(r).get("course_id")))

        r = cli.patch(f"/api/v1/knowledge/documents/{doc_id}/",
                      {"course_id": foreign.pk}, format="json")
        check("D7 跨机构课程 404", r.status_code == 404, f"status={r.status_code}")

        cli2 = APIClient()
        cli2.force_authenticate(user=other_teacher)
        r = cli2.patch(f"/api/v1/knowledge/documents/{doc_id}/",
                       {"course_id": course_a.pk}, format="json")
        check("D7 非创建者改课程 403", r.status_code == 403, f"status={r.status_code}")

        print("\n【D8 · 详情带课程】")
        r = cli.get(f"/api/v1/knowledge/documents/{doc_id}/")
        check("D8 详情 course_name 正确",
              data_of(r).get("course_name") == course_b.name,
              str(data_of(r).get("course_name")))

        transaction.set_rollback(True)

    print("\n=== PASS", PASS, "/ FAIL", FAIL, "===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
