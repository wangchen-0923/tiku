# -*- coding: utf-8 -*-
"""第八批界面核验 · 造数（幂等，可重复运行）。

★ 为什么单独写一个：这一批要验的五个页面分属四条业务线
  （侧栏 / 导入首页 / 任务中心 / 答题卡设计器 / 班级收交），
  现有的 `prepare_*_demo.py` 各自只覆盖一条，且都假定真库（PG）里已有
  班级 257 / 学生 625 / 试卷 404。

★ 只做新增，全部用固定标记 `B8DEMO` 识别；重复运行不会造第二套。
  清理用 `--clean`（按标记精确删，不按名字模糊匹配）。

运行（本次环境没有 PG，用 sqlite 快照）::

    ZF_DB_ENGINE=sqlite python scripts/prepare_batch8_ui_demo.py
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import timedelta
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.utils import timezone  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.common import task_runs as TR  # noqa: E402
from apps.common.models import TaskKind, TaskRun, TaskRunStatus  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
from apps.org.models import Classroom, ClassroomStudent  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402
from devcreds import admin_user, require_admin_pass  # noqa: E402

ORG_ID = 1
ADMIN_ID = 301
MARK = "B8DEMO"
CLASS_NAME = f"{MARK} 演示班"
ASSIGN_TITLE = f"{MARK} 收交演示作业"
BATCH_FILE = f"{MARK}-卷面.docx"

STUDENT_NAMES = [
    "陈一鸣", "林晓雯", "黄子豪", "吴思琪", "郑宇轩", "何雨桐",
    "罗梓涵", "宋佳怡", "唐浩然", "许欣怡", "冯俊杰", "邓雅婷",
]


def admin() -> User:
    u = User.objects.get(pk=ADMIN_ID)
    u.set_password(require_admin_pass("prepare_batch 演示造数"))
    u.save(update_fields=["password"])
    return u


def ensure_classroom(owner: User) -> Classroom:
    c = Classroom.objects.filter(org_id=ORG_ID, name=CLASS_NAME).first()
    if c:
        return c
    return Classroom.objects.create(
        org_id=ORG_ID, owner=owner, name=CLASS_NAME,
        grade="2024级", academic_year="2024-2025",
        grade_band="SECONDARY_VOCATIONAL",
    )


def ensure_roster(owner: User, c: Classroom) -> list[ClassroomStudent]:
    rows: list[ClassroomStudent] = []
    for i, name in enumerate(STUDENT_NAMES, start=1):
        no = f"2026{i:04d}"
        stu = User.objects.filter(org_id=ORG_ID, username=f"{MARK.lower()}_{no}").first()
        if stu is None:
            stu = User.objects.create_user(
                username=f"{MARK.lower()}_{no}", password="Zf@123456",
                role=Role.STUDENT, org_id=ORG_ID, real_name=name,
            )
        row = ClassroomStudent.objects.filter(
            org_id=ORG_ID, classroom=c, student_no=no,
        ).first()
        if row is None:
            row = ClassroomStudent.objects.create(
                org_id=ORG_ID, classroom=c, student=stu,
                student_no=no, name=name, seat_no=str(i),
            )
        rows.append(row)
    return rows


def ensure_paper(owner: User) -> Paper:
    p = Paper.objects.filter(org_id=ORG_ID, title=f"{MARK} 演示卷").first()
    if p:
        return p
    p = Paper.objects.create(
        org_id=ORG_ID, created_by=owner, title=f"{MARK} 演示卷",
        subject="机械基础", grade_band="SECONDARY_VOCATIONAL",
        purpose="ASSIGNMENT", total_score=Decimal("100"),
        item_count=5, status="FINALIZED",
        finalized_at=timezone.now(),
    )
    qs = list(
        Question.objects.filter(org_id=ORG_ID, created_by_id=ADMIN_ID)[:5]
    )
    if not qs:
        raise RuntimeError("题库为空，造不出试卷 —— 先确认快照里有题")
    for i, q in enumerate(qs, start=1):
        PaperItem.objects.create(
            org_id=ORG_ID, paper=p, question=q, order=i,
            score=Decimal("20"),
        )
    return p


def ensure_assignment(owner: User, c: Classroom, paper: Paper) -> Assignment:
    a = Assignment.objects.filter(org_id=ORG_ID, title=ASSIGN_TITLE).first()
    if a:
        return a
    now = timezone.now()
    a = Assignment.objects.create(
        org_id=ORG_ID, paper=paper, classroom=c, title=ASSIGN_TITLE,
        created_by=owner, status="PUBLISHED", published_at=now,
        start_at=now - timedelta(days=2), end_at=now + timedelta(days=5),
        publish_token=uuid.uuid4().hex,
    )
    return a


def ensure_assignment_students(a: Assignment, roster: list[ClassroomStudent]) -> None:
    """前 5 人已交、接下来 3 人未交、其余不登记（UNKNOWN）。"""
    for i, row in enumerate(roster):
        if AssignmentStudent.objects.filter(assignment=a, student=row.student).exists():
            continue
        hand_in = "HANDED" if i < 5 else ("MISSING" if i < 8 else "UNKNOWN")
        AssignmentStudent.objects.create(
            org_id=ORG_ID, assignment=a, student=row.student,
            student_no=row.student_no, student_name=row.name,
            hand_in=hand_in,
            hand_in_source="TEACHER" if hand_in != "UNKNOWN" else "",
            hand_in_at=timezone.now() if hand_in != "UNKNOWN" else None,
            hand_in_by_id=ADMIN_ID if hand_in != "UNKNOWN" else None,
        )


def ensure_task_runs(owner: User) -> None:
    """任务中心要看的四种状态各造一条（已有同标记的不重复造）。"""
    if TaskRun.all_objects.filter(org_id=ORG_ID, biz_type=f"{MARK.lower()}_probe").exists():
        return
    specs = [
        (TaskRunStatus.SUCCESS, 3, 0),
        (TaskRunStatus.SUCCESS, 3, 0),
        (TaskRunStatus.SUCCESS, 3, 0),
        (TaskRunStatus.PARTIAL, 3, 1),
        (TaskRunStatus.FAILED, 0, 3),
    ]
    for status, done, failed in specs:
        run = TR.create_run(
            org_id=ORG_ID, kind=TaskKind.AUTO_GRADE, created_by_id=owner.id,
            biz_type=f"{MARK.lower()}_probe", biz_id=1, total=3,
        )
        TR.start(run.id)
        for _ in range(done):
            TR.bump(run.id)
        for _ in range(failed):
            TR.bump(run.id, ok=False)
        if status == TaskRunStatus.FAILED:
            TR.fail(run.id, error="演示：试卷已被删除")
        else:
            TR.finish(run.id, status=status)
    # 一条还在跑的：默认视图必须看得到它
    TR.create_run(
        org_id=ORG_ID, kind=TaskKind.AUTO_GRADE, created_by_id=owner.id,
        biz_type=f"{MARK.lower()}_probe", biz_id=1, total=3,
    )


def ensure_batch(owner: User) -> IngestBatch:
    b = IngestBatch.objects.filter(
        org_id=ORG_ID, created_by_id=owner.id, file_keys__icontains=BATCH_FILE,
    ).first()
    if b:
        return b
    b = IngestBatch.objects.create(
        org_id=ORG_ID, created_by=owner, source_type="DOCX",
        file_keys=[BATCH_FILE], purpose="BANK", status="REVIEWING",
        detected_count=6, confirmed_count=2,
    )
    for seq in range(1, 7):
        IngestItem.objects.create(
            org_id=ORG_ID, batch=b, seq=seq,
            raw_segment={"kind": "question", "text": f"{MARK} 第 {seq} 题"},
            status="CONFIRMED" if seq <= 2 else "PENDING",
        )
    return b


def clean() -> None:
    runs = TaskRun.all_objects.filter(org_id=ORG_ID, biz_type=f"{MARK.lower()}_probe")
    n = runs.count()
    if n:
        runs._raw_delete("default")
    print(f"删任务 {n} 条")

    for b in IngestBatch.objects.filter(org_id=ORG_ID, file_keys__icontains=BATCH_FILE):
        IngestItem.objects.filter(batch=b).delete()
        b.delete()
    a = Assignment.objects.filter(org_id=ORG_ID, title=ASSIGN_TITLE).first()
    if a:
        AssignmentStudent.objects.filter(assignment=a).delete()
        a.delete()
    p = Paper.objects.filter(org_id=ORG_ID, title=f"{MARK} 演示卷").first()
    if p:
        PaperItem.objects.filter(paper=p).delete()
        p.delete()
    c = Classroom.objects.filter(org_id=ORG_ID, name=CLASS_NAME).first()
    if c:
        ClassroomStudent.objects.filter(classroom=c).delete()
        c.delete()
    for u in User.objects.filter(username__startswith=f"{MARK.lower()}_"):
        u.hard_delete()
    print("清理完成")


def main() -> None:
    if "--clean" in sys.argv:
        clean()
        return
    owner = admin()
    c = ensure_classroom(owner)
    roster = ensure_roster(owner, c)
    paper = ensure_paper(owner)
    a = ensure_assignment(owner, c, paper)
    ensure_assignment_students(a, roster)
    ensure_task_runs(owner)
    b = ensure_batch(owner)
    print(f"班级 #{c.id} {c.name}（名册 {len(roster)} 人）")
    print(f"作业 #{a.id} {a.title}（{a.status}）")
    print(f"试卷 #{paper.id}；导入批次 #{b.id}")
    print(f"账号：{admin_user} / （口令见 scripts/.devcreds.local）")


if __name__ == "__main__":
    main()
