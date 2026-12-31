import uuid

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import AssetKind, QuestionType
from apps.exam.models import ExamItem, ExamPaper, ExamType
from apps.ingest.models import IngestBatch, IngestBatchStatus, IngestItem, IngestItemStatus
from apps.ingest.pipeline import apply_batch
from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task
from apps.media.models import Asset
from apps.org.models import Org, OrgType
from apps.paper.layout import plan_layout
from apps.questionbank.models import Question


@pytest.mark.django_db
def test_figure_layout_flows_ingest_to_question_and_exam():
    org = Org.objects.create(name="配图排列测试机构", type=OrgType.SCHOOL)
    user = User.objects.create_user(
        username=f"fl_teacher_{uuid.uuid4().hex[:6]}",
        password="pw",
        org=org,
        role=Role.ORG_ADMIN,
    )
    course = Course.objects.create(org=org, name="机械制图", code=f"C-{uuid.uuid4().hex[:4]}")
    chapter = Chapter.objects.create(org=org, course=course, name="第一章", seq=1)
    task = Task.objects.create(org=org, course=course, chapter=chapter, name="任务1", seq=1)
    node = KnowledgeNode.objects.create(org=org, course=course, task=task, name="剖视图", code="N01")
    asset = Asset.objects.create(
        org=org,
        kind=AssetKind.QUESTION_FIGURE,
        oss_key=f"zf/{org.id}/test/{uuid.uuid4().hex}.png",
        mime="image/png",
        byte_size=512,
    )
    batch = IngestBatch.objects.create(
        org=org,
        course=course,
        course_ids=[course.id],
        file_keys=[asset.id],
        source_type="WORD",
        status=IngestBatchStatus.REVIEWING,
        created_by=user,
        detected_count=1,
        exam_meta={
            "enabled": True,
            "year": 2025,
            "exam_type": ExamType.PROVINCE,
            "region": "浙江",
            "title": "2025配图排列测试卷",
            "mode": "BOTH",
        },
    )
    IngestItem.objects.create(
        org=org,
        batch=batch,
        seq=1,
        status=IngestItemStatus.CONFIRMED,
        raw_segment={
            "kind": "single",
            "qtype": QuestionType.SINGLE_CHOICE,
            "stem_text": "如图所示零件主视图，下列剖面表达正确的是（ ）。",
            "options": [
                {"label": "A", "content_text": "全剖"},
                {"label": "B", "content_text": "半剖"},
                {"label": "C", "content_text": "局部剖"},
                {"label": "D", "content_text": "阶梯剖"},
            ],
            "answer": {"value": "A"},
            "node_id": node.id,
            "difficulty": 2,
            "figure_layout": "right",
        },
    )

    res = apply_batch(org_id=org.id, user=user, batch_id=batch.id)
    assert res["exam_backup"] is not None
    q = Question.objects.filter(org_id=org.id).order_by("-id").first()
    assert q is not None
    assert q.figure_layout == "right"

    ei = ExamItem.objects.get(paper_id=res["exam_backup"]["paper_id"], seq=1)
    assert ei.figure_layout == "right"

    client = APIClient()
    client.force_authenticate(user=user)
    resp_ok = client.patch(
        f"/api/v1/exams/items/{ei.id}/",
        {"figure_layout": "grid2"},
        format="json",
    )
    assert resp_ok.status_code == 200
    assert resp_ok.data["data"]["figure_layout"] == "grid2"

    resp_bad = client.patch(
        f"/api/v1/exams/items/{ei.id}/",
        {"figure_layout": "invalid_pos"},
        format="json",
    )
    assert resp_bad.status_code == 400


def test_paper_layout_right_and_grid2_geometry():
    sections = [
        {
            "order": 1,
            "title": "一、选择题",
            "type": "SINGLE_CHOICE",
            "seqs": [1, 2],
            "types": {1: "SINGLE_CHOICE", 2: "SINGLE_CHOICE"},
            "stems": {
                1: "如图为某传动机构简图，求传动比。",
                2: "观察下面两个视图，判断装配关系。",
            },
            "scores": {1: 3, 2: 3},
            "opt_texts_by_seq": {
                1: ["A. 2", "B. 3", "C. 4", "D. 5"],
                2: ["A. 间隙", "B. 过渡", "C. 过盈", "D. 任意"],
            },
            "figure_layouts_by_seq": {
                1: "right",
                2: "grid2",
            },
            "figures_by_seq": {
                1: [{"image_id": 1, "asset_id": 1, "attach_point": "STEM", "width_px": 200, "height_px": 120}],
                2: [
                    {"image_id": 2, "asset_id": 2, "attach_point": "STEM", "width_px": 200, "height_px": 120},
                    {"image_id": 3, "asset_id": 3, "attach_point": "STEM", "width_px": 200, "height_px": 120},
                ],
            },
        }
    ]
    layout = plan_layout(title="配图几何测试卷", sections=sections, config={})
    blocks = layout.pages[0].blocks

    # 第 1 题 right：题干与配图在同一起始 y_mm，且图在题干右侧
    q1_stem = next(b for b in blocks if b.kind == "q_stems" and b.seq == 1)
    q1_fig = next(b for b in blocks if b.kind == "figure" and b.seq == 1)
    assert q1_fig.y_mm == q1_stem.y_mm
    assert q1_fig.x_mm > q1_stem.col_x_mm + q1_stem.col_width_mm

    # 第 2 题 grid2：两张图同一 y_mm 左右并排
    q2_figs = [b for b in blocks if b.kind == "figure" and b.seq == 2]
    assert len(q2_figs) == 2
    assert q2_figs[0].y_mm == q2_figs[1].y_mm
    assert q2_figs[1].x_mm > q2_figs[0].x_mm
