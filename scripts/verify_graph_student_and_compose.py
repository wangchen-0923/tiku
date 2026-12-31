"""验收：学生个人知识图谱只读端点（鉴权、跨生隔离、草稿卡隔离、前置溯源）+ 薄弱前置链一键组巩固卷。

在必定回滚的事务内执行（需 PG 15433；若数据库离线则显式 SKIP）。
"""

from __future__ import annotations

import os
import socket
import sys
from decimal import Decimal
from pathlib import Path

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
        print("[SKIP] PostgreSQL 127.0.0.1:15433 未启动，跳过验证")
        return 0

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    os.environ["ZF_DB_PORT"] = "15433"
    os.environ["ZF_CACHE"] = "locmem"
    import django
    django.setup()

    from django.db import connection, transaction
    from rest_framework.test import APIClient
    from apps.accounts.models import Role, User
    from apps.analytics.models import KnowledgeMastery
    from apps.common.constants import KnowledgeEntryStatus, QuestionStatus, QuestionType
    from apps.knowledge.models import (
        Chapter,
        Course,
        KnowledgeEdge,
        KnowledgeEntry,
        KnowledgeEntryNode,
        KnowledgeNode,
        KnowledgeRelation,
        Task,
    )
    from apps.org.models import Classroom, ClassroomStudent, Org
    from apps.practice.tokens import issue_student_token
    from apps.questionbank.models import Question, QuestionKnowledge

    cfg = connection.settings_dict
    print(f"DB: {cfg.get('HOST')}:{cfg.get('PORT')}/{cfg.get('NAME')}")

    with transaction.atomic():
        sid = transaction.savepoint()
        org = Org.objects.create(name="学生图谱测试校", short_name="生图校")
        teacher = User.objects.create_user(
            username="sg_teacher", password="p", org=org, role=Role.TEACHER
        )
        s1 = User.objects.create_user(
            username="sg_s1", password="p", org=org, role=Role.STUDENT
        )
        s2 = User.objects.create_user(
            username="sg_s2", password="p", org=org, role=Role.STUDENT
        )
        cls = Classroom.objects.create(org=org, name="机电2班", owner=teacher)
        ClassroomStudent.objects.create(org=org, classroom=cls, student=s1, student_no="01", name="张一")
        ClassroomStudent.objects.create(org=org, classroom=cls, student=s2, student_no="02", name="李二")

        course = Course.objects.create(
            org=org, code="SGP1", name="学生图谱测试课", created_by=teacher, kind="PERSONAL"
        )
        ch = Chapter.objects.create(org=org, course=course, seq=1, name="项目一", code="SGP1-C01", created_by=teacher)
        task = Task.objects.create(org=org, course=course, chapter=ch, seq=1, name="任务一", code="SGP1-C01-T01", created_by=teacher)
        n1 = KnowledgeNode.objects.create(org=org, course=course, task=task, name="基础点A", code="SGP1-C01-T01-K01", created_by=teacher)
        n2 = KnowledgeNode.objects.create(org=org, course=course, task=task, name="进阶点B", code="SGP1-C01-T01-K02", created_by=teacher)
        n3 = KnowledgeNode.objects.create(org=org, course=course, task=task, name="综合点C", code="SGP1-C01-T01-K03", created_by=teacher)

        KnowledgeEdge.objects.create(org=org, from_node=n1, to_node=n2, relation=KnowledgeRelation.PREREQUISITE)
        KnowledgeEdge.objects.create(org=org, from_node=n2, to_node=n3, relation=KnowledgeRelation.PREREQUISITE)

        # S1: A=0.40 (WEAK), B=0.65 (LEARNING), C=0.85 (MASTERED)
        KnowledgeMastery.objects.create(org=org, student=s1, knowledge_node=n1, mastery=Decimal("0.400"), confidence=Decimal("0.900"), evidence_weight=Decimal("4.00"))
        KnowledgeMastery.objects.create(org=org, student=s1, knowledge_node=n2, mastery=Decimal("0.650"), confidence=Decimal("0.900"), evidence_weight=Decimal("4.00"))
        KnowledgeMastery.objects.create(org=org, student=s1, knowledge_node=n3, mastery=Decimal("0.850"), confidence=Decimal("0.900"), evidence_weight=Decimal("4.00"))
        # S2: 全部 0.95
        KnowledgeMastery.objects.create(org=org, student=s2, knowledge_node=n1, mastery=Decimal("0.950"), confidence=Decimal("0.900"), evidence_weight=Decimal("4.00"))

        # 知识卡：1 张 ACTIVE + 1 张 DRAFT
        e_active = KnowledgeEntry.objects.create(
            org=org, course=course, title="权威定义卡", content="带传动依靠摩擦力工作。",
            status=KnowledgeEntryStatus.ACTIVE, created_by=teacher
        )
        e_draft = KnowledgeEntry.objects.create(
            org=org, course=course, title="内部草稿卡", content="不应泄露的草稿",
            status=KnowledgeEntryStatus.DRAFT, created_by=teacher
        )
        KnowledgeEntryNode.objects.create(org=org, entry=e_active, node=n3)
        KnowledgeEntryNode.objects.create(org=org, entry=e_draft, node=n3)

        # 题目：用于教师一键组巩固卷
        for idx, nd in enumerate([n1, n2, n3], 1):
            q = Question.objects.create(
                org=org, course=course, task=task, type=QuestionType.SINGLE_CHOICE,
                stem_text=f"巩固测试题 {idx}", status=QuestionStatus.APPROVED,
                difficulty_manual=2, difficulty_effective=Decimal("2.00"),
                difficulty_source="MANUAL", created_by=teacher,
            )
            QuestionKnowledge.objects.create(org=org, question=q, knowledge_node=nd)

        anon_client = APIClient()
        # 1. 未带 token 均 401
        r_no1 = anon_client.get("/api/v1/p/graph/courses/")
        r_no2 = anon_client.get(f"/api/v1/p/graph/courses/{course.id}/")
        r_no3 = anon_client.get(f"/api/v1/p/graph/nodes/{n3.id}/trace-weak/")
        check("未带学生令牌访问图谱端点均返回 401", r_no1.status_code == 401 and r_no2.status_code == 401 and r_no3.status_code == 401)

        s1_token = issue_student_token(
            org_id=org.id, classroom_id=cls.id, student_identity_id=s1.id, student_no="01"
        )
        stu_client = APIClient()
        stu_client.credentials(HTTP_X_STUDENT_TOKEN=s1_token)

        # 2. 学生课程列表与个人图谱（含跨生隔离检验）
        rc = stu_client.get("/api/v1/p/graph/courses/")
        check("学生获取可读课程列表 200", rc.status_code == 200, str(rc.content))
        c_items = rc.json()["data"]["items"]
        hit = next((x for x in c_items if x["id"] == course.id), None)
        check("课程列表包含测试课及本人三档计数", hit is not None and hit["weak_count"] == 1 and hit["learning_count"] == 1 and hit["mastered_count"] == 1)

        rg = stu_client.get(f"/api/v1/p/graph/courses/{course.id}/?student_id={s2.id}")
        check("学生获取个人课程图谱 200", rg.status_code == 200)
        gdata = rg.json()["data"]
        node_map = {n["id"]: n for n in gdata["nodes"]}
        check(
            "跨生隔离：传入他人 student_id 仍返回 S1 本人掌握度",
            abs(node_map[n1.id]["mastery"] - 0.4) < 0.01 and node_map[n1.id]["mastery_level"] == "WEAK",
            str(node_map.get(n1.id)),
        )
        check("学生端图谱节点不暴露教师备课字段 question_count", "question_count" not in node_map[n1.id])

        # 3. 学生前置溯源 + ACTIVE 卡过滤
        rt = stu_client.get(f"/api/v1/p/graph/nodes/{n3.id}/trace-weak/")
        check("学生前置溯源返回 200", rt.status_code == 200)
        tdata = rt.json()["data"]
        check("前置溯源覆盖 A/B/C 三点", set(tdata["node_ids"]) == {n1.id, n2.id, n3.id} and len(tdata["edge_ids"]) == 2)
        check("ordered_chain 末位为目标节点 C", len(tdata["ordered_chain"]) == 3 and tdata["ordered_chain"][-1]["id"] == n3.id)
        card_titles = [c["title"] for c in tdata["cards"]]
        check("仅返回 ACTIVE 知识卡且绝不泄露 DRAFT 卡", card_titles == ["权威定义卡"], str(card_titles))

        # 4. 教师薄弱前置链一键组巩固卷
        t_client = APIClient()
        t_client.force_authenticate(user=teacher)
        rp = t_client.post(
            "/api/v1/papers/",
            {
                "course_id": course.id,
                "title": "薄弱前置巩固卷-验证",
                "purpose": "PRACTICE",
                "compose_mode": "RULE",
                "compose_config": {
                    "knowledge_nodes": tdata["node_ids"],
                    "kp_max": 0,
                    "sections": [
                        {"type": "SINGLE_CHOICE", "title": "单选题", "count": 3, "score_each": 5, "difficulty_range": [1, 5]}
                    ],
                },
            },
            format="json",
        )
        check("创建薄弱巩固卷 201", rp.status_code in (200, 201), str(rp.content))
        paper_id = rp.json()["data"]["id"]
        rcmp = t_client.post(f"/api/v1/papers/{paper_id}/compose/", {"allow_partial": True}, format="json")
        check("规则抽题成功 200", rcmp.status_code == 200, str(rcmp.content))
        cdata = rcmp.json()["data"]
        check("巩固卷抽出 3 道前置链题目", cdata["item_count"] == 3, str(cdata))

        transaction.savepoint_rollback(sid)

    print(f"\n结果: PASS={PASS}, FAIL={FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
