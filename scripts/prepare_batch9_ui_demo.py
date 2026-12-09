# -*- coding: utf-8 -*-
"""第九批界面核验 · 造数（幂等，可重复运行）。

本批要验两条线，都要「一屏能看出差别」的数据：

  A. 图库按人筛选 —— 同一门课下要有**两位教师**各自上传的图，
     外加一张「未标注归属」的历史图。否则下拉里只有一项，
     看不出「按人收窄」到底发生了什么。

  B. 批改术语 —— 批改工作台要同时出现四种学生态：
     已批改 / 待人工批改（还有主观题没录分）/ 待自动批改 / 未交卷。
     只有这四种同时在，状态条才会同时出现「已批改 N 人」与
     「待批改 N 人」，名单里才会出现「待录分 N 题」——
     「学生维度跟人、题目维度跟题」才验得到。

★ 图库那几张图会真的写进本地对象存储（`<server>/.zf-storage`），
  否则卡片全是碎图，截图看不出是「图库」还是「加载失败」。

★ 只做新增，全部用固定标记 `B9DEMO` 识别；`--clean` 按标记精确删。

运行（本次环境没有 PG，用 sqlite 快照）::

    ZF_DB_ENGINE=sqlite python scripts/prepare_batch9_ui_demo.py
    ZF_DB_ENGINE=sqlite python scripts/prepare_batch9_ui_demo.py --clean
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
from apps.figure.models import (  # noqa: E402
    FigureAsset,
    FigureType,
    LifecycleStatus,
    ViewKind,
)
from apps.grading.models import ScoreResult  # noqa: E402
from apps.knowledge.models import Course  # noqa: E402
from apps.media.models import Asset, AssetKind  # noqa: E402
from apps.org.models import Classroom, ClassroomStudent  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402
from apps.response.models import Response, StudentTotalScore  # noqa: E402
from devcreds import admin_user, require_admin_pass  # noqa: E402

ORG_ID = 1
ADMIN_ID = 301
MARK = "B9DEMO"

COURSE_NAME = f"{MARK} 图库演示课"
CLASS_NAME = f"{MARK} 批改演示班"
PAPER_TITLE = f"{MARK} 批改演示卷"
ASSIGN_TITLE = f"{MARK} 批改演示作业"

STUDENTS = [
    ("20269001", "沈一诺"),   # 全批完 → 已批改
    ("20269002", "陆嘉禾"),   # 客观批完、主观没录 → 待人工批改
    ("20269003", "程思远"),   # 一道没批 → 待自动批改
    ("20269004", "叶清和"),   # 没交卷
]


def admin() -> User:
    u = User.objects.get(pk=ADMIN_ID)
    u.set_password(require_admin_pass("prepare_batch 演示造数"))
    u.save(update_fields=["password"])
    return u


def ensure_teacher() -> User:
    """图库的第二位上传人（教师账号，非管理员）。"""
    u = User.objects.filter(org_id=ORG_ID, username=f"{MARK.lower()}_t1").first()
    if u is None:
        u = User.objects.create_user(
            username=f"{MARK.lower()}_t1", password="Zf@123456",
            role=Role.TEACHER, org_id=ORG_ID, real_name="苏敏",
        )
    return u


def ensure_course(owner: User) -> Course:
    c = Course.objects.filter(org_id=ORG_ID, name=COURSE_NAME).first()
    if c:
        return c
    return Course.objects.create(
        org_id=ORG_ID, name=COURSE_NAME, code=f"{MARK}-C1", created_by=owner,
    )


def _png(path_label: str, color: tuple[int, int, int], key: str) -> tuple[int, int, bytes]:
    """画一张 480×360 的「示意图」（矩形 + 圆 + 斜线 + ASCII 标号）。

    ★ 不写中文：PIL 默认字体没有中文字形，会渲染成方块，
      截图里看着像乱码 —— 那是字体问题，不是界面问题，不该混进验收图。
    """
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (480, 360), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rectangle([40, 90, 440, 280], outline=color, width=4)
    d.line([40, 90, 440, 280], fill=color, width=2)
    d.line([40, 280, 440, 90], fill=color, width=2)
    d.ellipse([190, 140, 290, 240], outline=(60, 70, 90), width=3)
    d.text((48, 40), f"B9 DEMO  {path_label}", fill=(20, 24, 32))
    d.text((48, 320), "schematic / not a real drawing", fill=(120, 126, 138))

    from io import BytesIO

    buf = BytesIO()
    img.save(buf, format="PNG")
    return 480, 360, buf.getvalue()


FIGURES = [
    # (标题, 归属, 状态, 图型)
    ("阶梯轴 · 主视图", "admin", LifecycleStatus.ACTIVE, FigureType.PART),
    ("齿轮啮合 · 轴测", "admin", LifecycleStatus.ACTIVE, FigureType.ASSEMBLY),
    ("轴承座 · 剖视", "teacher", LifecycleStatus.ACTIVE, FigureType.PART),
    ("凸轮机构 · 未标注归属", None, LifecycleStatus.ACTIVE, FigureType.KINEMATIC),
    ("连杆 · 草稿", "admin", LifecycleStatus.DRAFT, FigureType.PART),
]


def ensure_figures(owner: User, teacher: User, course: Course) -> list[FigureAsset]:
    from apps.media.storage import get_backend

    storage = get_backend()
    out: list[FigureAsset] = []
    for idx, (title, who, status, ftype) in enumerate(FIGURES, start=1):
        full = f"{MARK} {title}"
        existing = FigureAsset.objects.filter(org_id=ORG_ID, title=full).first()
        if existing:
            out.append(existing)
            continue
        key = f"zf/{ORG_ID}/{AssetKind.QUESTION_FIGURE}/2026/12/{MARK.lower()}-{idx}.png"
        width, height, data = _png(str(idx), (54, 94, 160), key)
        if not storage.exists(key):
            storage.put(key, data, mime="image/png")
        asset = Asset.objects.filter(org_id=ORG_ID, oss_key=key).first()
        if asset is None:
            asset = Asset.objects.create(
                org_id=ORG_ID, kind=AssetKind.QUESTION_FIGURE, oss_key=key,
                mime="image/png", byte_size=len(data), width=width, height=height,
            )
        fig = FigureAsset.objects.create(
            org_id=ORG_ID, course=course, file=asset, title=full,
            figure_type=ftype, view_kind=ViewKind.FRONT,
            subject_shape="简单支架", complexity=1,
            status=status,
            created_by=None if who is None else (owner if who == "admin" else teacher),
        )
        out.append(fig)
    return out


def ensure_classroom(owner: User) -> Classroom:
    c = Classroom.objects.filter(org_id=ORG_ID, name=CLASS_NAME).first()
    if c:
        return c
    return Classroom.objects.create(
        org_id=ORG_ID, owner=owner, name=CLASS_NAME,
        grade="2024级", academic_year="2024-2025",
        grade_band="SECONDARY_VOCATIONAL",
    )


def ensure_roster(c: Classroom) -> list[ClassroomStudent]:
    rows: list[ClassroomStudent] = []
    for i, (no, name) in enumerate(STUDENTS, start=1):
        stu = User.objects.filter(org_id=ORG_ID, username=f"{MARK.lower()}_{no}").first()
        if stu is None:
            stu = User.objects.create_user(
                username=f"{MARK.lower()}_{no}", password="Zf@123456",
                role=Role.STUDENT, org_id=ORG_ID, real_name=name,
            )
        row = ClassroomStudent.objects.filter(
            org_id=ORG_ID, classroom=c, student_no=no).first()
        if row is None:
            row = ClassroomStudent.objects.create(
                org_id=ORG_ID, classroom=c, student=stu,
                student_no=no, name=name, seat_no=str(i),
            )
        rows.append(row)
    return rows


def ensure_paper(owner: User) -> Paper:
    p = Paper.objects.filter(org_id=ORG_ID, title=PAPER_TITLE).first()
    if p is None:
        p = Paper.objects.create(
            org_id=ORG_ID, created_by=owner, title=PAPER_TITLE,
            subject="机械基础", grade_band="SECONDARY_VOCATIONAL",
            purpose="ASSIGNMENT", total_score=Decimal("100"),
            item_count=4, status="FINALIZED", finalized_at=timezone.now(),
        )
    # ★★ 题目补齐要**单独判**，不能「拿到 paper 就 return」：
    #   上一次跑到一半失败（`order` 字段写错那次）留下了一张空卷，
    #   第二次运行会认领它并直接返回 —— 于是卷子 0 道题、作答 0 条、
    #   所有人都被算成「已批改」，而脚本一路打印成功。
    #   那种「造数看起来成功、界面全是 0」正是最难查的一类。
    if not PaperItem.objects.filter(paper=p).exists():
        # 2 道客观（可自动判）+ 2 道填空（线上卷里算人工）：
        # 这个配比才能造出「客观批完、主观没录」的 PENDING_MANUAL 学生。
        picks = (
            list(Question.objects.filter(org_id=ORG_ID, type="SINGLE_CHOICE")[:2])
            + list(Question.objects.filter(org_id=ORG_ID, type="FILL_BLANK")[:2])
        )
        if len(picks) < 4:
            raise RuntimeError("题库题量不足，造不出演示卷")
        for i, q in enumerate(picks, start=1):
            PaperItem.objects.create(
                org_id=ORG_ID, paper=p, question=q, seq=i, score=Decimal("25"),
            )
        p.item_count = len(picks)
        p.save(update_fields=["item_count"])

    # ★★ 后两题必须是**人工题**（`SHORT_ANSWER`）。原来用填空，
    #   而填空属于 `AUTO_GRADABLE_TYPES`（线上卷能机判），于是「客观批完、
    #   主观没录」的学生会被算成 `PENDING_AUTO`，名单里「待录分」永远是「—」，
    #   本批要验的「题目维度跟题」根本出不来。
    #   改题面而不是改判据：判据是业务定稿，造数要迁就它。
    manual_items = list(
        PaperItem.objects.filter(paper=p).order_by("seq")[2:]
    )
    if manual_items and all(
        it.question.type != "SHORT_ANSWER" for it in manual_items
    ):
        for it in manual_items:
            q = Question.objects.create(
                org_id=ORG_ID, created_by=owner, type="SHORT_ANSWER",
                stem_text=f"{MARK} 简答题（用于演示「待录分」口径）："
                          f"说明该机构的受力与运动关系。",
                answer_text="参考：略", answer_count=0,
                status="APPROVED", source_type="MANUAL",
            )
            it.question = q
            it.save(update_fields=["question"])
    return p


def ensure_assignment(owner: User, c: Classroom, paper: Paper) -> Assignment:
    a = Assignment.objects.filter(org_id=ORG_ID, title=ASSIGN_TITLE).first()
    if a:
        return a
    now = timezone.now()
    return Assignment.objects.create(
        org_id=ORG_ID, paper=paper, classroom=c, title=ASSIGN_TITLE,
        created_by=owner, status="PUBLISHED", published_at=now,
        start_at=now - timedelta(days=2), end_at=now + timedelta(days=5),
        publish_token=uuid.uuid4().hex,
    )


def ensure_submissions(a: Assignment, roster: list[ClassroomStudent]) -> None:
    """按人造成四种批改态。

    | 人 | 作答 | 评分 | grading_state |
    |---|---|---|---|
    | 1 | 4 题 | 4 题 | DONE（已批改） |
    | 2 | 4 题 | 2 道客观 | PENDING_MANUAL（待人工批改） |
    | 3 | 4 题 | 无 | PENDING_AUTO（待自动批改） |
    | 4 | 无 | 无 | NOT_SUBMITTED（未交卷） |
    """
    now = timezone.now()
    items = list(PaperItem.objects.filter(paper=a.paper).order_by("seq"))
    auto_items = [it for it in items if it.question.type == "SINGLE_CHOICE"]

    for idx, row in enumerate(roster):
        if idx == 3:            # 第 4 人：不登记、不交卷
            continue
        stu = AssignmentStudent.objects.filter(
            assignment=a, student=row.student).first()
        if stu is None:
            stu = AssignmentStudent.objects.create(
                org_id=ORG_ID, assignment=a, student=row.student,
                student_no=row.student_no, student_name=row.name,
            )
        stu.status = "SUBMITTED"
        stu.submitted_at = now
        stu.entered_at = now
        stu.save(update_fields=["status", "submitted_at", "entered_at"])

        if Response.objects.filter(assignment=a, student=row.student).exists():
            continue
        responses: dict[int, Response] = {}
        for it in items:
            responses[it.id] = Response.objects.create(
                org_id=ORG_ID, assignment=a, student=row.student,
                paper_item=it, source="ONLINE",
                answer_raw="A" if it.question.type == "SINGLE_CHOICE" else "40",
                answer_normalized="A" if it.question.type == "SINGLE_CHOICE" else "40",
                answer_json={}, answered_at=now,
            )

        # 第 1 人全批；第 2 人只批客观；第 3 人一道不批
        if idx in (0, 1):
            for it in auto_items:
                ScoreResult.objects.create(
                    org_id=ORG_ID, assignment=a, student=row.student,
                    paper_item=it, response=responses[it.id],
                    score=it.score, max_score=it.score, is_correct=True,
                    method="AUTO_EXACT", state="AUTO_GRADED",
                    graded_at=now, graded_by=None,
                )
        if idx == 0:
            for it in items:
                if it in auto_items:
                    continue
                ScoreResult.objects.create(
                    org_id=ORG_ID, assignment=a, student=row.student,
                    paper_item=it, response=responses[it.id],
                    score=it.score, max_score=it.score, is_correct=True,
                    method="MANUAL", state="MANUAL_ENTERED",
                    graded_at=now, graded_by=admin(),
                )

        total = ScoreResult.objects.filter(
            assignment=a, student=row.student).aggregate(
            s=__import__("django.db.models", fromlist=["Sum"]).Sum("score"))["s"]
        if total is not None:
            StudentTotalScore.objects.update_or_create(
                org_id=ORG_ID, assignment=a, student=row.student,
                defaults={
                    "total_score": total,
                    "objective_score": total if idx != 0 else total,
                    "subjective_score": Decimal("0"),
                    "correct_count": ScoreResult.objects.filter(
                        assignment=a, student=row.student, is_correct=True).count(),
                    "wrong_count": 0, "blank_count": 0, "graded_at": now,
                },
            )


def clean() -> None:
    from apps.media.storage import get_backend

    storage = get_backend()
    for key in Asset.objects.filter(
        org_id=ORG_ID, oss_key__contains=MARK.lower()
    ).values_list("oss_key", flat=True):
        storage.delete(key)
    Assignment.objects.filter(org_id=ORG_ID, title=ASSIGN_TITLE).delete()
    Paper.objects.filter(org_id=ORG_ID, title=PAPER_TITLE).delete()
    Course.objects.filter(org_id=ORG_ID, name=COURSE_NAME).delete()
    Classroom.objects.filter(org_id=ORG_ID, name=CLASS_NAME).delete()
    FaceFilter = FigureAsset.objects.filter(org_id=ORG_ID, title__startswith=MARK)
    asset_ids = list(FaceFilter.values_list("file_id", flat=True))
    FaceFilter.delete()
    for u in User.objects.filter(org_id=ORG_ID, username__startswith=MARK.lower()):
        u.delete()
    for a in Asset.objects.filter(id__in=asset_ids):
        a.delete()
    print(f"[{MARK}] 已清理演示数据")


def main() -> None:
    if "--clean" in sys.argv:
        clean()
        return

    owner = admin()
    teacher = ensure_teacher()
    course = ensure_course(owner)
    figs = ensure_figures(owner, teacher, course)

    classroom = ensure_classroom(owner)
    roster = ensure_roster(classroom)
    paper = ensure_paper(owner)
    assignment = ensure_assignment(owner, classroom, paper)
    ensure_submissions(assignment, roster)

    print(f"[{MARK}] 课程 {course.id} / 图片 {len(figs)} 张（admin {owner.real_name}、"
          f"教师 {teacher.real_name}、无归属 1 张）")
    print(f"[{MARK}] 班级 {classroom.id} / 试卷 {paper.id} / 作业 {assignment.id}")
    print(f"[{MARK}] 学生 {len(roster)} 人（已批改 / 待人工批改 / 待自动批改 / 未交卷）")


if __name__ == "__main__":
    main()
