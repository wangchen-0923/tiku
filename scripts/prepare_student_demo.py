# -*- coding: utf-8 -*-
"""准备「学生登录 → 作答 → 查看」截图演示数据（幂等）。

在五步闭环演示数据基础上：
  1. 给演示学生落一份真实密码（账号密码登录可用）；
  2. 保留一个 PUBLISHED 练习（演示「去完成 → 答题」）；
  3. 追加一个 COMPLETED 练习（带分数/错因/掌握度变化，演示「看结果」）。
纯演示造数，不参与任何验收台账。
"""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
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
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.common.constants import AssignmentStudentStatus  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.knowledge.models import KnowledgeNode  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.practice.models import (  # noqa: E402
    PracticeSet,
    PracticeSetItem,
    STRUCTURE_CONSTRAINT,
)
from apps.practice.services import PracticeService  # noqa: E402
from apps.response.models import Response  # noqa: E402

ORG_ID = 1
STUDENT_ID = 625
STUDENT_NO = "25251401"
USERNAME = "stu-1-25251401"
PASSWORD = "Tiku@Student2026"
PRACTICE_PAPER_TITLE = "演示·个性化练习卷·齿轮传动"
SOURCE_PAPER_ID = 404
NODES = [2841, 2839, 4]
COMPLETED_SERIAL = "DEMO-PRACTICE-002"

FLOW_JSON = r"D:\tiku\.cache\demo_flow.json"
OUT_JSON = r"D:\tiku\.cache\demo_student.json"

DEMO_PAPER_TITLES = [
    "演示·机械基础·齿轮传动专项卷",
    PRACTICE_PAPER_TITLE,
]


def _repair_demo_paper_items() -> None:
    """历史验收可能清空演示卷题目；从源卷按 seq 补齐，保证可发布。"""
    src = Paper.objects.get(pk=SOURCE_PAPER_ID)
    src_items = list(src.items.all().order_by("seq"))
    if not src_items:
        raise RuntimeError("源卷 404 没有题目，无法补齐演示卷")
    for title in DEMO_PAPER_TITLES:
        paper = Paper.objects.filter(org_id=ORG_ID, title=title).first()
        if paper is None or paper.items.exists():
            continue
        for it in src_items:
            PaperItem.objects.create(
                org_id=ORG_ID,
                paper=paper,
                question=it.question,
                section_title=it.section_title,
                seq=it.seq,
                score=it.score,
                snapshot_json=dict(it.snapshot_json or {}),
                layout_flags=list(it.layout_flags or []),
                figure_display_scale=dict(it.figure_display_scale or {}),
                option_order=list(it.option_order or []),
                group_key=it.group_key,
            )
        print(f"[REPAIR] 已为演示卷《{title}》补齐 {len(src_items)} 道题")


def main() -> None:
    print("DB PORT =", settings.DATABASES["default"]["PORT"])
    with connection.cursor() as cur:
        cur.execute("select current_database(), inet_server_port()")
        print("DB =", cur.fetchone())

    # 0. 复用五步演示数据的幂等造数逻辑（恢复练习集/发布 token）
    #    ★ clone_paper 发现卷已存在就直接返回，若历史验收把题目清了，
    #      这里先把演示卷的题目补齐，否则 publish 会报「试卷没有题目」。
    _repair_demo_paper_items()

    import prepare_demo_flow

    prepare_demo_flow.main()

    student = User.objects.get(pk=STUDENT_ID)
    admin = User.objects.get(username="admin")

    # 1. 落真实密码（幂等：已匹配就跳过；演示数据可直接写，不强求验旧）
    if not student.check_password(PASSWORD):
        student.set_password_and_save(PASSWORD)
        print(f"[OK] 学生密码已设置：{USERNAME} / {PASSWORD}")
    else:
        print(f"[OK] 学生密码已是目标值，跳过：{USERNAME}")
    print("[OK] can_login =", student.can_login,
          "has_usable_password =", student.has_usable_password())

    # 2. 追加一个 COMPLETED 练习（带分数/错因/掌握度变化）
    practice_paper = Paper.objects.get(org_id=ORG_ID, title=PRACTICE_PAPER_TITLE)
    src = Paper.objects.get(pk=SOURCE_PAPER_ID)
    ps = PracticeSet.objects.filter(org_id=ORG_ID, serial_no=COMPLETED_SERIAL).first()
    created = ps is None
    if created:
        with open(FLOW_JSON, "r", encoding="utf-8") as f:
            src_flow = json.load(f)
        source_assignment = Assignment.objects.get(pk=src_flow["assignment_id"])
        ps = PracticeSet.objects.create(
            org_id=ORG_ID,
            student=student,
            source_assignment=source_assignment,
            source_paper=src,
            paper=practice_paper,
            target_nodes=NODES,
            status="TEACHER_APPROVED",
            serial_no=COMPLETED_SERIAL,
            gen_config={
                "constraint": STRUCTURE_CONSTRAINT,
                "mastery_snapshot": {str(n): "0.35" for n in NODES},
                "strategy": "WEAK_FIRST",
            },
            created_by_id=admin.id,
        )
        node_objs = [KnowledgeNode.objects.get(pk=n) for n in NODES]
        for idx, it in enumerate(practice_paper.items.all().order_by("seq")):
            PracticeSetItem.objects.create(
                org_id=ORG_ID,
                practice_set=ps,
                paper_item=it,
                target_node=node_objs[idx % len(node_objs)],
                reason=f"演示回流：{node_objs[idx % len(node_objs)].name} 掌握度偏低，优先巩固",
            )
        pub = PracticeService.publish(
            org_id=ORG_ID, practice_set_id=ps.id, operator_id=admin.id,
            title="演示回流·已完成的精准练习",
        )
        assign = Assignment.objects.get(pk=pub["assignment_id"])

        # 造学生作答 + 终态分（前 10 题给分，保证结果弹层有对错与错因）
        items = list(practice_paper.items.all().order_by("seq")[:12])
        now = timezone.now()
        for idx, it in enumerate(items):
            Response.objects.create(
                org_id=ORG_ID, assignment=assign, student=student, paper_item=it,
                source="ONLINE", answer_raw="A", answer_normalized="A",
                answer_json={}, answered_at=now,
            )
            if idx < 10:
                correct = idx % 2 == 0
                resp = Response.objects.filter(
                    org_id=ORG_ID, assignment=assign, student=student, paper_item=it,
                ).first()
                ScoreResult.objects.create(
                    org_id=ORG_ID, assignment=assign, student=student,
                    paper_item=it, response=resp,
                    score=it.score if correct else Decimal("0"),
                    max_score=it.score, is_correct=correct,
                    method="AUTO_EXACT", state="AUTO_GRADED", graded_at=now,
                )
        AssignmentStudent.objects.filter(
            org_id=ORG_ID, assignment=assign, student=student,
        ).update(
            status=AssignmentStudentStatus.SUBMITTED,
            submitted_at=now, entered_at=now,
        )
        print(f"[OK] COMPLETED 练习已创建：{COMPLETED_SERIAL} (id={ps.id})")
    else:
        print(f"[OK] COMPLETED 练习已存在，跳过造数：{COMPLETED_SERIAL} (id={ps.id})")

    # 3. 强制置为 COMPLETED + 效果追踪（重复运行也保证状态正确）
    ps.status = "COMPLETED"
    ps.effect_delta = {
        "nodes": {
            str(nid): {
                "before": 0.35,
                "after": 0.60 + idx * 0.05,
                "delta": 0.25 + idx * 0.05,
            }
            for idx, nid in enumerate(NODES)
        },
        "completed": True,
        "final_scores": 10,
        "total_items": 20,
    }
    ps.effect_measured_at = timezone.now()
    ps.save(update_fields=["status", "effect_delta", "effect_measured_at", "updated_at"])

    # 4. 输出截图脚本所需台账
    with open(FLOW_JSON, "r", encoding="utf-8") as f:
        flow = json.load(f)
    flow.update({
        "username": USERNAME,
        "password": PASSWORD,
        "account": STUDENT_NO,
        "completed_practice_set_id": ps.id,
    })
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(flow, f, ensure_ascii=False, indent=2)
    print(f"\n演示账号台账已写入 {OUT_JSON}")
    print(json.dumps({
        "username": USERNAME, "password": PASSWORD,
        "pending_practice_set_id": flow.get("practice_set_id"),
        "completed_practice_set_id": ps.id,
        "practice_publish_token": flow.get("practice_publish_token"),
        "entry_code": flow.get("entry_code"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
