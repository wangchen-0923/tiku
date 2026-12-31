"""验收：课程知识图谱 API（节点统计、边维护、成环拒绝、薄弱前置追溯、班级掌握度聚合）。

在必定回滚的事务内执行（需 PG 15433；若数据库离线则显式 SKIP）。
"""

from __future__ import annotations

import os
import socket
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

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
        print("[SKIP] PostgreSQL 127.0.0.1:15433 未启动，跳过知识图谱真库验证")
        return 0

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    os.environ["ZF_DB_PORT"] = "15433"
    os.environ["ZF_CACHE"] = "locmem"
    import django
    django.setup()

    from django.db import transaction
    from rest_framework.test import APIClient
    from apps.accounts.models import Role, User
    from apps.analytics.models import KnowledgeMastery
    from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task
    from apps.org.models import Classroom, ClassroomStudent, Org

    with transaction.atomic():
        sid = transaction.savepoint()
        org = Org.objects.create(name="图谱测试学校", short_name="图谱校")
        teacher = User.objects.create_user(
            username="graph_teacher", password="p", org=org, role=Role.TEACHER
        )
        other_teacher = User.objects.create_user(
            username="graph_other", password="p", org=org, role=Role.TEACHER
        )
        student = User.objects.create_user(
            username="graph_stu", password="p", org=org, role=Role.STUDENT
        )
        cls = Classroom.objects.create(org=org, name="测试1班", owner=teacher)
        ClassroomStudent.objects.create(org=org, classroom=cls, student=student, student_no="01", name="甲")

        course = Course.objects.create(
            org=org, code="GPH1", name="图谱测试课", created_by=teacher, kind="PERSONAL"
        )
        ch = Chapter.objects.create(org=org, course=course, seq=1, name="项目一", code="GPH1-C01", created_by=teacher)
        task = Task.objects.create(org=org, course=course, chapter=ch, seq=1, name="任务一", code="GPH1-C01-T01", created_by=teacher)
        n1 = KnowledgeNode.objects.create(org=org, course=course, task=task, name="前置点A", code="GPH1-C01-T01-K01", created_by=teacher)
        n2 = KnowledgeNode.objects.create(org=org, course=course, task=task, name="核心点B", code="GPH1-C01-T01-K02", created_by=teacher)
        n3 = KnowledgeNode.objects.create(org=org, course=course, task=task, name="衍生点C", code="GPH1-C01-T01-K03", created_by=teacher)

        KnowledgeMastery.objects.create(
            org=org, student=student, knowledge_node=n1,
            mastery=Decimal("0.450"), confidence=Decimal("0.800"), evidence_weight=Decimal("4.00")
        )
        KnowledgeMastery.objects.create(
            org=org, student=student, knowledge_node=n2,
            mastery=Decimal("0.850"), confidence=Decimal("0.800"), evidence_weight=Decimal("5.00")
        )

        client = APIClient()
        client.force_authenticate(user=teacher)

        # 1. 新建前置边 n1 -> n2, n2 -> n3，并建关联边 n1 <-> n3
        r1 = client.post("/api/v1/knowledge/edges/", {"from_node_id": n1.id, "to_node_id": n2.id, "relation": "PREREQUISITE"}, format="json")
        r2 = client.post("/api/v1/knowledge/edges/", {"from_node_id": n2.id, "to_node_id": n3.id, "relation": "PREREQUISITE"}, format="json")
        r3 = client.post("/api/v1/knowledge/edges/", {"from_node_id": n1.id, "to_node_id": n3.id, "relation": "RELATED"}, format="json")
        check("新建前置与关联边返回 200", r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200)

        # 2. 成环检测 n3 -> n1 应被拒绝
        r_cyc = client.post("/api/v1/knowledge/edges/", {"from_node_id": n3.id, "to_node_id": n1.id, "relation": "PREREQUISITE"}, format="json")
        check("成环前置边被拒绝 (400)", r_cyc.status_code == 400)

        # 3. 查图谱 + 班级掌握度
        rg = client.get(f"/api/v1/knowledge/courses/{course.id}/graph/?classroom_id={cls.id}")
        check("获取课程图谱 200", rg.status_code == 200)
        gdata = rg.json()["data"]
        check("图谱返回 3 节点 3 边", len(gdata["nodes"]) == 3 and len(gdata["edges"]) == 3)
        n1_row = next(x for x in gdata["nodes"] if x["id"] == n1.id)
        n2_row = next(x for x in gdata["nodes"] if x["id"] == n2.id)
        check("掌握度热力映射正确 (WEAK / MASTERED)",
              n1_row["mastery_level"] == "WEAK" and n2_row["mastery_level"] == "MASTERED")

        # 4. 薄弱前置追溯 n3 -> [n1, n2, n3]
        rt = client.get(f"/api/v1/knowledge/nodes/{n3.id}/trace-weak/?classroom_id={cls.id}")
        check("前置溯源返回 3 个节点与 2 条前置边",
              rt.status_code == 200 and len(rt.json()["data"]["node_ids"]) == 3 and len(rt.json()["data"]["edge_ids"]) == 2)

        # 5. 非创建者不可写别人课程的边
        other_client = APIClient()
        other_client.force_authenticate(user=other_teacher)
        ro = other_client.post("/api/v1/knowledge/edges/", {"from_node_id": n1.id, "to_node_id": n3.id, "relation": "RELATED"}, format="json")
        check("他人课程建边被拒绝 (403)", ro.status_code == 403)

        # 6. 删除边
        edge_id = r3.json()["data"]["id"]
        rd = client.delete(f"/api/v1/knowledge/edges/{edge_id}/")
        check("删除边返回 200", rd.status_code == 200)

        transaction.savepoint_rollback(sid)

    print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
