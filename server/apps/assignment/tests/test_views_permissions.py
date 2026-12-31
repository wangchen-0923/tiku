"""发布任务与学生端 · 接口权限与安全矩阵测试。"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.assignment.models import AssignmentStudent
from apps.assignment.services import AssignmentService
from apps.common.constants import PaperStatus, QuestionStatus, QuestionType
from apps.org.models import Classroom, ClassroomStudent, Org, OrgType
from apps.paper.models import Paper, PaperItem
from apps.questionbank.models import Question, QuestionOption
from apps.questionbank.services import QuestionBankService

pytestmark = pytest.mark.django_db


def _setup_actors():
    org = Org.objects.create(name="权限测试校", type=OrgType.SCHOOL)
    admin = User.objects.create(
        username="v_assign_admin", org=org, role=Role.ORG_ADMIN, real_name="校管"
    )
    t1 = User.objects.create(
        username="v_assign_t1", org=org, role=Role.TEACHER, real_name="教师甲"
    )
    t2 = User.objects.create(
        username="v_assign_t2", org=org, role=Role.TEACHER, real_name="教师乙"
    )
    c1 = Classroom.objects.create(
        org=org, name="甲班", academic_year="2026-2027", owner=t1
    )
    c2 = Classroom.objects.create(
        org=org, name="乙班", academic_year="2026-2027", owner=t2
    )
    ClassroomStudent.objects.create(
        org=org, classroom=c1, student_no="20260901", name="张同学"
    )
    bank = QuestionBankService.require_private_bank(org.id)
    q = Question.objects.create(
        org=org,
        bank=bank,
        type=QuestionType.SINGLE_CHOICE,
        stem_text="测试题",
        stem_html="<p>测试题</p>",
        answer={"value": "A"},
        status=QuestionStatus.APPROVED,
        created_by=t1,
    )
    for j, lbl in enumerate(("A", "B", "C", "D")):
        QuestionOption.objects.create(
            org=org, question=q, label=lbl, content_text=f"选项{lbl}", sort_order=j
        )
    paper = Paper.objects.create(
        org=org, title="甲试卷", status=PaperStatus.FINALIZED, created_by=t1
    )
    PaperItem.objects.create(
        org=org,
        paper=paper,
        question=q,
        seq=1,
        score=5,
        snapshot_json={"type": QuestionType.SINGLE_CHOICE, "stem_text": "测试题"},
    )
    return org, admin, t1, t2, c1, c2, paper


def _client(user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def test_teacher_isolation_and_org_admin_readonly_on_assignments():
    org, admin, t1, t2, c1, c2, paper = _setup_actors()
    now = timezone.now()
    a_draft = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=paper.id,
        classroom_id=c1.id,
        title="甲的草稿",
        start_at=now,
        end_at=now + timedelta(hours=2),
        shuffle_questions=True,
        created_by_id=t1.id,
    )
    a_pub = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=paper.id,
        classroom_id=c1.id,
        title="甲的已发布",
        start_at=now,
        end_at=now + timedelta(hours=2),
        shuffle_questions=True,
        created_by_id=t1.id,
    )
    AssignmentService.publish(org_id=org.id, assignment_id=a_pub.id, operator_id=t1.id)
    sid = AssignmentStudent.objects.for_org(org.id).filter(assignment=a_pub).first().student_id

    c_t1 = _client(t1)
    c_t2 = _client(t2)
    c_adm = _client(admin)

    # 创建者 list/detail can_edit 均为 True
    r_list_t1 = c_t1.get("/api/v1/assignments/")
    assert r_list_t1.status_code == 200
    assert all(x["can_edit"] is True for x in r_list_t1.json()["data"]["items"])

    r_det_t1 = c_t1.get(f"/api/v1/assignments/{a_pub.id}/")
    assert r_det_t1.status_code == 200
    assert r_det_t1.json()["data"]["can_edit"] is True

    # 教师乙不能借教师甲的试卷建作业
    r_borrow = c_t2.post(
        "/api/v1/assignments/",
        data=json.dumps({
            "paper_id": paper.id,
            "classroom_id": c2.id,
            "title": "盗用试卷",
            "start_at": now.isoformat(),
            "end_at": (now + timedelta(hours=1)).isoformat(),
        }),
        content_type="application/json",
    )
    assert r_borrow.status_code == 403

    # 教师乙访问教师甲全部单条读/写接口均 403
    read_urls = [
        f"/api/v1/assignments/{a_pub.id}/",
        f"/api/v1/assignments/{a_pub.id}/students/",
        f"/api/v1/assignments/{a_pub.id}/students/{sid}/",
        f"/api/v1/assignments/{a_pub.id}/scan-cards/",
        f"/api/v1/assignments/{a_pub.id}/hand-in/",
        f"/api/v1/assignments/{a_pub.id}/progress/",
    ]
    for url in read_urls:
        assert c_t2.get(url).status_code == 403, f"T2 read {url} should be 403"
        # ORG_ADMIN 对他人作业只读放行 200
        assert c_adm.get(url).status_code == 200, f"Admin read {url} should be 200"

    assert c_adm.get(f"/api/v1/assignments/{a_pub.id}/").json()["data"]["can_edit"] is False

    # 写接口对教师乙与 ORG_ADMIN 均 403
    write_calls = [
        ("patch", f"/api/v1/assignments/{a_pub.id}/", {"allow_late": True}),
        ("post", f"/api/v1/assignments/{a_draft.id}/bind-sheet/", {"template_id": 1}),
        ("post", f"/api/v1/assignments/{a_draft.id}/publish/", {}),
        ("post", f"/api/v1/assignments/{a_pub.id}/close/", {}),
        ("post", f"/api/v1/assignments/{a_pub.id}/archive/", {}),
        ("post", f"/api/v1/assignments/{a_pub.id}/mark-absent/", {"student_ids": [sid]}),
        ("post", f"/api/v1/assignments/{a_pub.id}/hand-in/", {"student_ids": [sid], "status": "HANDED"}),
        ("post", f"/api/v1/assignments/{a_pub.id}/mark-reviewed/", {"reviewed": True}),
        ("delete", f"/api/v1/assignments/{a_draft.id}/delete/", None),
    ]
    for method, url, payload in write_calls:
        kw = {"data": json.dumps(payload), "content_type": "application/json"} if payload is not None else {}
        assert getattr(c_t2, method)(url, **kw).status_code == 403, f"T2 {method} {url} should be 403"
        assert getattr(c_adm, method)(url, **kw).status_code == 403, f"Admin {method} {url} should be 403"


def test_student_bind_requires_name_and_submit_enforces_window():
    org, _, t1, _, c1, _, paper = _setup_actors()
    now = timezone.now()
    a = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=paper.id,
        classroom_id=c1.id,
        title="双因子与时间窗",
        start_at=now - timedelta(minutes=10),
        end_at=now + timedelta(minutes=20),
        shuffle_questions=True,
        allow_late=False,
        created_by_id=t1.id,
    )
    AssignmentService.publish(org_id=org.id, assignment_id=a.id, operator_id=t1.id)
    sc = APIClient()

    # 只传学号、不传姓名 → 必须被双因子拦截
    r_no_name = sc.post(
        f"/api/v1/s/{a.publish_token}/bind/",
        data=json.dumps({"student_no": "20260901"}),
        content_type="application/json",
    )
    assert r_no_name.status_code == 200
    assert r_no_name.json()["code"] == "SCAN.STUDENT_NO_UNMATCHED"

    # 正确双因子绑定
    r_ok = sc.post(
        f"/api/v1/s/{a.publish_token}/bind/",
        data=json.dumps({"student_no": "20260901", "name": "张同学"}),
        content_type="application/json",
    )
    assert r_ok.status_code == 200 and r_ok.json()["code"] == "OK"
    sess = r_ok.json()["data"]["session_token"]

    # 把截止时间改到 120 秒前（超过 60s 宽限且 allow_late=False）
    a.end_at = timezone.now() - timedelta(seconds=120)
    a.save(update_fields=["end_at"])
    r_expired = sc.post(
        f"/api/v1/s/{a.publish_token}/submit/",
        data=json.dumps({"answers": [{"sheet_seq": 1, "labels": ["A"]}], "final": True}),
        content_type="application/json",
        HTTP_X_SESSION_TOKEN=sess,
    )
    assert r_expired.status_code == 409
    assert r_expired.json()["code"] == "ASSIGNMENT.WINDOW_CLOSED"

    # 开启 allow_late=True 后可补交
    a.allow_late = True
    a.save(update_fields=["allow_late"])
    r_late = sc.post(
        f"/api/v1/s/{a.publish_token}/submit/",
        data=json.dumps({"answers": [{"sheet_seq": 1, "labels": ["A"]}], "final": True}),
        content_type="application/json",
        HTTP_X_SESSION_TOKEN=sess,
    )
    assert r_late.status_code == 200
    assert r_late.json()["code"] == "OK"


def test_stage2_list_progress_figure_proxy_subjective_and_result_visibility():
    from apps.common.constants import HandInStatus, ScoreState
    from apps.grading.models import ScoreResult
    from apps.media.models import Asset, AssetKind
    from apps.media.services import MediaService
    from apps.response.models import Response, StudentTotalScore

    org, _, t1, _, c1, _, paper = _setup_actors()
    bank = paper.items.first().question.bank

    # 上传两张资产：a_allowed 挂在试卷快照图里，a_other 是未授权资产
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\xf8\xcf\xc0"
        b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    a_allowed = MediaService.upload_directly(
        org_id=org.id,
        kind=AssetKind.QUESTION_FIGURE,
        filename="fig1.png",
        data=png_bytes,
        mime="image/png",
        created_by_id=t1.id,
    )
    a_other = MediaService.upload_directly(
        org_id=org.id,
        kind=AssetKind.QUESTION_FIGURE,
        filename="secret.png",
        data=png_bytes,
        mime="image/png",
        created_by_id=t1.id,
    )
    # 造一道独立主观题，附带题干配图
    q_subj = Question.objects.create(
        org=org,
        bank=bank,
        type=QuestionType.SHORT_ANSWER,
        stem_text="简述车刀几何角度。",
        stem_html="<p>简述车刀几何角度。</p>",
        answer={"text": "前角、后角、主偏角"},
        explanation_text="解析：按主剖面定义。",
        status=QuestionStatus.APPROVED,
        created_by=t1,
    )
    PaperItem.objects.create(
        org=org,
        paper=paper,
        question=q_subj,
        seq=2,
        score=10,
        snapshot_json={
            "type": QuestionType.SHORT_ANSWER,
            "stem_text": q_subj.stem_text,
            "answer": q_subj.answer,
            "explanation_text": q_subj.explanation_text,
            "images": [{"asset_id": a_allowed.id, "attach_point": "STEM"}],
        },
    )

    now = timezone.now()
    a = AssignmentService.create_assignment(
        org_id=org.id,
        paper_id=paper.id,
        classroom_id=c1.id,
        title="阶段2能力测试",
        start_at=now - timedelta(minutes=10),
        end_at=now + timedelta(hours=1),
        shuffle_questions=False,
        shuffle_options=True,
        score_visibility="NONE",
        answer_visibility="NEVER",
        created_by_id=t1.id,
    )
    AssignmentService.publish(org_id=org.id, assignment_id=a.id, operator_id=t1.id)
    stu_row = AssignmentStudent.objects.for_org(org.id).filter(assignment=a).first()

    # 1) 列表附带 handed_count / total_students
    c_t1 = _client(t1)
    r_list = c_t1.get("/api/v1/assignments/")
    assert r_list.status_code == 200
    item0 = next(x for x in r_list.json()["data"]["items"] if x["id"] == a.id)
    assert item0["total_students"] == 1
    assert item0["handed_count"] == 0

    # 2) 学生端绑定 + 题图代理白名单
    sc = APIClient()
    r_bind = sc.post(
        f"/api/v1/s/{a.publish_token}/bind/",
        data=json.dumps({"student_no": "20260901", "name": "张同学"}),
        content_type="application/json",
    )
    sess = r_bind.json()["data"]["session_token"]

    assert sc.get(f"/api/v1/s/{a.publish_token}/figures/{a_allowed.id}/").status_code == 401
    r_fig_ok = sc.get(
        f"/api/v1/s/{a.publish_token}/figures/{a_allowed.id}/",
        HTTP_X_SESSION_TOKEN=sess,
    )
    assert r_fig_ok.status_code == 200
    assert r_fig_ok.content == png_bytes
    assert sc.get(
        f"/api/v1/s/{a.publish_token}/figures/{a_other.id}/",
        HTTP_X_SESSION_TOKEN=sess,
    ).status_code == 404

    # 3) 独立主观题草稿 + 正式提交落 answer_json["text"]
    r_draft = sc.post(
        f"/api/v1/s/{a.publish_token}/submit/",
        data=json.dumps({"answers": [{"sheet_seq": 2, "text": "草稿前角"}], "final": False}),
        content_type="application/json",
        HTTP_X_SESSION_TOKEN=sess,
    )
    assert r_draft.status_code == 200
    r_paper = sc.get(f"/api/v1/s/{a.publish_token}/paper/", HTTP_X_SESSION_TOKEN=sess)
    assert r_paper.json()["data"]["items"][1]["draft"]["text"] == "草稿前角"

    r_sub = sc.post(
        f"/api/v1/s/{a.publish_token}/submit/",
        data=json.dumps({
            "answers": [
                {"sheet_seq": 1, "labels": ["A"]},
                {"sheet_seq": 2, "text": "前角与后角"},
            ],
            "final": True,
        }),
        content_type="application/json",
        HTTP_X_SESSION_TOKEN=sess,
    )
    assert r_sub.status_code == 200 and r_sub.json()["data"]["saved"] == 2
    subj_resp = Response.objects.for_org(org.id).filter(
        assignment=a, student_id=stu_row.student_id, paper_item__seq=2, superseded_by__isnull=True
    ).first()
    assert subj_resp is not None
    assert subj_resp.answer_json["text"] == "前角与后角"

    # 4) 列表 handed_count 变为 1
    r_list2 = c_t1.get("/api/v1/assignments/")
    item0_after = next(x for x in r_list2.json()["data"]["items"] if x["id"] == a.id)
    assert item0_after["handed_count"] == 1

    # 5) StudentResultView 可见性裁剪矩阵
    # NONE + NEVER：不给 summary 也不给 items
    r_res1 = sc.get(f"/api/v1/s/{a.publish_token}/result/", HTTP_X_SESSION_TOKEN=sess)
    assert r_res1.status_code == 200
    d1 = r_res1.json()["data"]
    assert d1["show_score"] is False and d1["show_answer"] is False
    assert d1["summary"] is None and d1["items"] == []

    # DETAIL + AFTER_SUBMIT（未批改完时给答案但 score=None）
    a.score_visibility = "DETAIL"
    a.answer_visibility = "AFTER_SUBMIT"
    a.save(update_fields=["score_visibility", "answer_visibility"])
    r_res2 = sc.get(f"/api/v1/s/{a.publish_token}/result/", HTTP_X_SESSION_TOKEN=sess)
    d2 = r_res2.json()["data"]
    assert d2["show_score_detail"] is True and d2["show_answer"] is True
    assert d2["summary"]["pending_grade"] is True
    assert d2["items"][1]["answer_text"] == "前角、后角、主偏角"
    assert d2["items"][1]["explanation_text"] == "解析：按主剖面定义。"

    # 批改完后出总分与逐题得分
    for pi in PaperItem.objects.for_org(org.id).filter(paper=paper):
        ScoreResult.objects.create(
            org=org,
            assignment=a,
            student_id=stu_row.student_id,
            paper_item=pi,
            score=pi.score,
            max_score=pi.score,
            is_correct=True,
            state=ScoreState.TEACHER_CONFIRMED,
        )
    StudentTotalScore.objects.create(
        org=org,
        assignment=a,
        student_id=stu_row.student_id,
        total_score=15,
        objective_score=5,
        subjective_score=10,
        correct_count=2,
        graded_at=timezone.now(),
    )
    r_res3 = sc.get(f"/api/v1/s/{a.publish_token}/result/", HTTP_X_SESSION_TOKEN=sess)
    d3 = r_res3.json()["data"]
    assert d3["graded_done"] is True
    assert d3["summary"]["total_score"] == "15.00"
    assert d3["items"][1]["score"] == "10.00"

