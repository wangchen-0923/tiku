"""QuestionStudio 后端公共工具、质检筛选与编辑同步回归测试。"""
from __future__ import annotations

from unittest.mock import patch
import uuid

import cv2
import numpy as np
import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import QuestionStatus, QuestionType
from apps.knowledge.models import Course
from apps.media.models import Asset, AssetKind
from apps.media.services import MediaService
from apps.org.models import Org, OrgType
from apps.questionbank.models import (
    Question,
    QuestionBank,
    QuestionBankKind,
    QuestionImage,
    QuestionOption,
)
from apps.questionbank.selectors import QuestionSelector
from apps.questionbank.services import QuestionEditService, QuestionService
from apps.questionbank import studio_tools

pytestmark = pytest.mark.django_db


def _org(name: str = "测试中职") -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _teacher(org: Org) -> User:
    return User.objects.create_user(
        username=f"st_{uuid.uuid4().hex[:8]}",
        password="x",
        role=Role.TEACHER,
        org=org,
    )


def _make_png(w: int = 400, h: int = 200) -> bytes:
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    cv2.rectangle(img, (20, 20), (140, 160), (0, 0, 0), 3)
    cv2.rectangle(img, (200, 20), (260, 80), (0, 0, 0), 2)
    cv2.rectangle(img, (290, 20), (350, 80), (0, 0, 0), 2)
    cv2.rectangle(img, (200, 100), (260, 160), (0, 0, 0), 2)
    cv2.rectangle(img, (290, 100), (350, 160), (0, 0, 0), 2)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf)


def test_update_question_syncs_option_images_and_sub_questions():
    org = _org("测试学校1")
    teacher = _teacher(org)
    bank = QuestionBank.objects.create(org_id=org.id, name="私有库", kind=QuestionBankKind.PRIVATE)
    course = Course.objects.create(org_id=org.id, name="机械制图")

    q = Question.objects.create(
        org_id=org.id,
        bank=bank,
        course=course,
        type=QuestionType.SINGLE_CHOICE,
        status=QuestionStatus.DRAFT,
        stem_text="如图所示，选择正确答案",
        answer={"value": "A"},
        created_by=teacher,
    )
    a1 = MediaService.upload_directly(
        org_id=org.id,
        kind=AssetKind.QUESTION_FIGURE,
        filename="opt_a.png",
        data=_make_png(120, 90),
        mime="image/png",
        created_by_id=teacher.id,
    )
    a2 = MediaService.upload_directly(
        org_id=org.id,
        kind=AssetKind.QUESTION_FIGURE,
        filename="opt_b.png",
        data=_make_png(120, 90),
        mime="image/png",
        created_by_id=teacher.id,
    )

    QuestionEditService.update_question(
        org_id=org.id,
        question_id=q.id,
        options=[
            {"label": "A", "content_text": "", "image_asset_id": a1.id},
            {"label": "B", "content_text": "", "image_asset_id": a2.id},
        ],
        sub_questions=[
            {"no": 1, "qtype": "FILL_BLANK", "stem_text": "小问1", "answer": {"blanks": [{"value": "10"}]}}
        ],
        operator_id=teacher.id,
    )

    opt_imgs = list(
        QuestionImage.objects.for_org(org.id)
        .filter(question_id=q.id, attach_point__startswith="OPTION_")
        .order_by("attach_point")
    )
    assert [(i.attach_point, i.asset_id, i.review_status) for i in opt_imgs] == [
        ("OPTION_A", a1.id, "CONFIRMED"),
        ("OPTION_B", a2.id, "CONFIRMED"),
    ]
    q.refresh_from_db()
    assert len(q.sub_questions) == 1

    QuestionEditService.update_question(
        org_id=org.id,
        question_id=q.id,
        options=[
            {"label": "A", "content_text": "", "image_asset_id": a1.id},
            {"label": "B", "content_text": "文字B", "image_asset_id": None},
        ],
        operator_id=teacher.id,
    )
    assert QuestionImage.objects.for_org(org.id).filter(question_id=q.id, attach_point="OPTION_B").count() == 0
    assert QuestionImage.objects.for_org(org.id).filter(question_id=q.id, attach_point="OPTION_A").count() == 1


def test_smart_split_apply_and_figure_tools():
    org = _org("测试学校2")
    teacher = _teacher(org)
    bank = QuestionBank.objects.create(org_id=org.id, name="私有库", kind=QuestionBankKind.PRIVATE)
    course = Course.objects.create(org_id=org.id, name="零件测量")
    q = Question.objects.create(
        org_id=org.id,
        bank=bank,
        course=course,
        type=QuestionType.SINGLE_CHOICE,
        status=QuestionStatus.APPROVED,
        stem_text="图3-3-1所示公差带示意图为（ ）",
        answer={"value": "C"},
        created_by=teacher,
    )
    for idx, lbl in enumerate(["A", "B", "C", "D"]):
        QuestionOption.objects.create(
            org_id=org.id,
            question=q,
            label=lbl,
            content_text="见图3-2-1选项" + lbl if lbl == "A" else f"图{lbl}",
            sort_order=idx,
            is_correct=(lbl == "C"),
        )
    composite_asset = MediaService.upload_directly(
        org_id=org.id,
        kind=AssetKind.QUESTION_FIGURE,
        filename="composite.png",
        data=_make_png(400, 200),
        mime="image/png",
        created_by_id=teacher.id,
    )
    old_img = QuestionService.attach_figure(
        org_id=org.id, question_id=q.id, asset_id=composite_asset.id, attach_point="STEM"
    )
    QuestionService.confirm_figure(org_id=org.id, image_id=old_img.id, method="TEACHER", operator_id=teacher.id)

    hit_ids = list(
        QuestionSelector.list_questions(org.id, quality_issue="composite_figure").values_list("id", flat=True)
    )
    assert q.id in hit_ids

    res = studio_tools.apply_smart_split_figure(
        org_id=org.id,
        user=teacher,
        source_asset_id=composite_asset.id,
        stem_box=[10, 10, 160, 180],
        option_boxes={
            "A": [190, 10, 270, 90],
            "B": [280, 10, 360, 90],
            "C": [190, 95, 270, 175],
            "D": [280, 95, 360, 175],
        },
        strip_labels=False,
        question_id=q.id,
        source_image_id=old_img.id,
        clear_placeholder_options=True,
    )
    assert res["detached_image_id"] == old_img.id
    assert res["stem_asset"] is not None
    assert set(res["option_assets"].keys()) == {"A", "B", "C", "D"}

    assert QuestionImage.objects.for_org(org.id).filter(pk=old_img.id).count() == 0
    assert Asset.objects.for_org(org.id).filter(pk=composite_asset.id).exists()

    alive_points = set(
        QuestionImage.objects.for_org(org.id)
        .filter(question_id=q.id, review_status="CONFIRMED")
        .values_list("attach_point", flat=True)
    )
    assert alive_points == {"STEM", "OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"}
    assert all(o.content_text == "" for o in q.options.all())

    cropped = studio_tools.crop_figure(
        org_id=org.id, user=teacher, asset_id=composite_asset.id, box=[10, 10, 120, 120]
    )
    assert cropped["width"] == 110 and cropped["height"] == 110

    erased = studio_tools.erase_figure(
        org_id=org.id, user=teacher, asset_id=cropped["asset_id"], rects=[[0.05, 0.05, 0.25, 0.25]]
    )
    assert erased["asset_id"] > cropped["asset_id"]


def test_ai_solve_draft_reuses_solver_without_saving():
    org = _org("测试学校3")
    teacher = _teacher(org)
    fake_slot_ret = {
        "slot": "primary",
        "model": "mock-qwen",
        "ok": True,
        "error": "",
        "answer": "C",
        "explanation": "【解析】选项 C 符合公差带定义。",
        "claimed_answer": "C",
        "confidence": 0.95,
        "sketch_svg": "",
    }
    with patch("apps.ingest.ai_solver._invoke_slot", return_value=fake_slot_ret):
        res = studio_tools.ai_solve_question_draft(
            org_id=org.id,
            user=teacher,
            payload={
                "type": "SINGLE_CHOICE",
                "stem_text": "测试题干",
                "options": [
                    {"label": "A", "content_text": "甲"},
                    {"label": "B", "content_text": "乙"},
                    {"label": "C", "content_text": "丙"},
                    {"label": "D", "content_text": "丁"},
                ],
                "figures": [],
            },
            override_multi=False,
        )
    assert res["answer"] == {"value": "C"}
    assert "公差带" in res["explanation"]
    assert res["review"]["status"] == "SINGLE"


def test_studio_http_routes_do_not_collide_with_pk():
    org = _org("测试学校4")
    teacher = _teacher(org)
    asset = MediaService.upload_directly(
        org_id=org.id,
        kind=AssetKind.QUESTION_FIGURE,
        filename="http_test.png",
        data=_make_png(200, 120),
        mime="image/png",
        created_by_id=teacher.id,
    )
    client = APIClient()
    client.force_authenticate(user=teacher)

    resp_crop = client.post(
        "/api/v1/questions/figures/crop/",
        {"asset_id": asset.id, "box": [10, 10, 80, 80], "normalized": False},
        format="json",
    )
    assert resp_crop.status_code == 200
    assert resp_crop.json()["data"]["width"] == 70

    resp_erase = client.post(
        "/api/v1/questions/figures/erase/",
        {"asset_id": asset.id, "rects": [[0.1, 0.1, 0.3, 0.3]]},
        format="json",
    )
    assert resp_erase.status_code == 200

    resp_list = client.get("/api/v1/questions/?quality_issue=composite_figure")
    assert resp_list.status_code == 200

    # 验证 only_usable=true 下质检筛查与 #题号 搜索同样生效
    bank = QuestionBank.objects.create(org_id=org.id, name="私有库H", kind=QuestionBankKind.PRIVATE)
    course = Course.objects.create(org_id=org.id, name="公差配合")
    q = Question.objects.create(
        org_id=org.id,
        bank=bank,
        course=course,
        type=QuestionType.SINGLE_CHOICE,
        status=QuestionStatus.APPROVED,
        stem_text="公差带示意图选择题",
        answer={"value": "A"},
        created_by=teacher,
    )
    QuestionOption.objects.create(org_id=org.id, question=q, label="A", content_text="图A", sort_order=0, is_correct=True)
    img = QuestionService.attach_figure(org_id=org.id, question_id=q.id, asset_id=asset.id, attach_point="STEM")
    QuestionService.confirm_figure(org_id=org.id, image_id=img.id, method="TEACHER", operator_id=teacher.id)

    resp_usable_qi = client.get("/api/v1/questions/?only_usable=true&quality_issue=composite_figure")
    assert resp_usable_qi.status_code == 200
    assert any(item["id"] == q.id for item in resp_usable_qi.json()["data"]["items"])

    resp_usable_kw = client.get(f"/api/v1/questions/?only_usable=true&keyword=%23{q.id}")
    assert resp_usable_kw.status_code == 200
    assert [item["id"] for item in resp_usable_kw.json()["data"]["items"]] == [q.id]

    # 验证 1 张 STEM + 4 张 OPTION_A~D（共 5 张图）在列表接口不被截断
    for idx, lbl in enumerate(["A", "B", "C", "D"], start=1):
        opt_img = QuestionService.attach_figure(
            org_id=org.id, question_id=q.id, asset_id=asset.id, attach_point=f"OPTION_{lbl}", seq_in_question=idx
        )
        QuestionService.confirm_figure(org_id=org.id, image_id=opt_img.id, method="TEACHER", operator_id=teacher.id)
    resp_figs = client.get(f"/api/v1/questions/?only_usable=true&keyword=%23{q.id}")
    assert resp_figs.status_code == 200
    returned_aps = {f["attach_point"] for f in resp_figs.json()["data"]["items"][0]["figures"]}
    assert returned_aps == {"STEM", "OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"}

    # 验证 option_layout 读写、非法值拦截与试卷快照传递
    resp_patch = client.patch(
        f"/api/v1/questions/{q.id}/",
        {"option_layout": "1x4", "in_place": True},
        format="json",
    )
    assert resp_patch.status_code == 200
    assert resp_patch.json()["data"]["option_layout"] == "1x4"

    resp_bad = client.patch(
        f"/api/v1/questions/{q.id}/",
        {"option_layout": "3x3", "in_place": True},
        format="json",
    )
    assert resp_bad.status_code == 400

    from apps.paper.services import PaperService

    q.refresh_from_db()
    snap = PaperService._build_snapshot(q)
    assert snap["option_layout"] == "1x4"
