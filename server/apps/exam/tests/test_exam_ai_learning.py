"""真题库与导题同步备份、AI 学习标杆、规范反推与防抄袭闭环测试。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.ai.generation import generate_questions
from apps.ai.masking import sanitize
from apps.ai.orchestrator import AIResult, STATUS_SUCCESS
from apps.common.constants import AssetKind, QuestionType
from apps.exam.models import ExamItem, ExamPaper, ExamType
from apps.exam.selectors import ExamLearningSelector
from apps.exam.services import ExamItemService, ExamPaperService, ExamSpecService
from apps.ingest import pipeline
from apps.ingest.models import IngestBatch, IngestBatchStatus, IngestItem, IngestItemStatus
from apps.knowledge.models import Chapter, Course, KnowledgeEntry, KnowledgeEntryNode, KnowledgeNode, Task
from apps.media.models import Asset
from apps.org.models import Org, OrgType
from apps.questionbank.models import Question

pytestmark = pytest.mark.django_db


@pytest.fixture
def env():
    org = Org.objects.create(name="测试职校", type=OrgType.SCHOOL)
    teacher = User.objects.create_user(
        username="exam-ai-t1", password="x", org=org,
        real_name="张老师", role=Role.TEACHER,
    )
    course = Course.objects.create(org=org, name="机械制造", code="JXZZ")
    chapter = Chapter.objects.create(org=org, course=course, name="第一章", seq=1)
    task = Task.objects.create(org=org, course=course, chapter=chapter, name="任务1", seq=1)
    node1 = KnowledgeNode.objects.create(
        org=org, course=course, task=task, code="N1", name="公差配合",
    )
    node2 = KnowledgeNode.objects.create(
        org=org, course=course, task=task, code="N2", name="表面粗糙度",
    )
    entry = KnowledgeEntry.objects.create(
        org=org, title="基孔制定义",
        content="基孔制是指基本偏差为一定的孔的公差带，与不同基本偏差的轴的公差带形成各种配合的一种制度。",
        entry_type="CONCEPT", status="APPROVED", created_by=teacher,
    )
    KnowledgeEntryNode.objects.create(org=org, entry=entry, node=node1)
    client = APIClient()
    client.force_authenticate(user=teacher)
    return {
        "org": org, "teacher": teacher, "course": course, "entry": entry,
        "task": task, "node1": node1, "node2": node2, "client": client,
    }


def _make_batch(env, *, mode="BOTH", title="2025年机械制造真题"):
    org = env["org"]
    teacher = env["teacher"]
    import uuid
    asset = Asset.objects.create(
        org=org, kind=AssetKind.QUESTION_FIGURE,
        oss_key=f"zf/{org.id}/doc/{uuid.uuid4().hex}.docx",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        byte_size=1234,
    )
    batch = IngestBatch.objects.create(
        org=org, course=env["course"], course_ids=[env["course"].id],
        file_keys=[asset.id], source_type="WORD", status=IngestBatchStatus.REVIEWING,
        created_by=teacher,
        exam_meta={
            "enabled": True, "year": 2025, "exam_type": ExamType.GAOKAO,
            "region": "浙江", "title": title, "mode": mode,
        },
    )
    it = IngestItem.objects.create(
        org=org, batch=batch, seq=1, status=IngestItemStatus.CONFIRMED,
        raw_segment={
            "kind": "single",
            "qtype": QuestionType.SINGLE_CHOICE,
            "stem_text": "下列配合中，属于基孔制间隙配合的是（ ）。",
            "options": [
                {"label": "A", "content_text": "H7/g6"},
                {"label": "B", "content_text": "H7/k6"},
                {"label": "C", "content_text": "H7/s6"},
                {"label": "D", "content_text": "G7/h6"},
            ],
            "answer": {"value": "A"},
            "explanation": "H7为基准孔，g6上偏差为负，形成间隙配合。",
            "node_id": env["node1"].id,
            "difficulty": 3,
        },
    )
    return batch, it


def test_ingest_both_sync_backup_and_idempotent(env):
    batch, it = _make_batch(env, mode="BOTH")
    res = pipeline.apply_batch(
        org_id=env["org"].id, user=env["teacher"], batch_id=batch.id,
        explain_missing=False,
    )
    assert res["created"] == 1
    assert res["mode"] == "BOTH"
    assert res["exam_backup"] is not None
    assert res["exam_backup"]["created"] is True
    assert res["exam_backup"]["item_count"] == 1

    paper_id = res["exam_backup"]["paper_id"]
    paper = ExamPaper.objects.get(pk=paper_id)
    assert paper.verified is True
    assert paper.source_batch_id == batch.id
    ex_item = paper.items.first()
    assert ex_item is not None
    assert ex_item.options[0] == {"label": "A", "text": "H7/g6"}
    assert ex_item.answer_text == "A"

    # 快照隔离：改题库 Question 题干不影响真题库原貌
    it.refresh_from_db()
    q = Question.objects.get(pk=it.question_id)
    q.stem_text = "已被题库老师改写过的题干"
    q.save(update_fields=["stem_text"])
    ex_item.refresh_from_db()
    assert "基孔制间隙配合" in ex_item.stem_text

    # 再次调用补录端点必须幂等不重建
    resp = env["client"].post(f"/api/v1/ingest/batches/{batch.id}/backup-exam/", {}, format="json")
    assert resp.status_code == 200
    assert resp.json()["data"]["already_backed_up"] is True
    assert ExamPaper.objects.filter(source_batch_id=batch.id).count() == 1


def test_ingest_exam_only_skips_question_bank(env):
    batch, _ = _make_batch(env, mode="EXAM_ONLY", title="2024仅真题")
    before_q = Question.objects.count()
    res = pipeline.apply_batch(
        org_id=env["org"].id, user=env["teacher"], batch_id=batch.id,
        explain_missing=False,
    )
    assert res["mode"] == "EXAM_ONLY"
    assert res["created"] == 0
    assert Question.objects.count() == before_q
    assert res["exam_backup"]["created"] is True
    assert ExamPaper.objects.filter(pk=res["exam_backup"]["paper_id"], verified=True).exists()


def test_exemplar_derive_and_4tier_recall(env):
    p = ExamPaperService.create(
        org_id=env["org"].id, course_id=env["course"].id,
        title="2025省统考", exam_type=ExamType.PROVINCE, year=2025, item_count=2,
    )
    ex1 = ExamItemService.create(
        org_id=env["org"].id, paper_id=p.id, seq=1,
        question_type=QuestionType.SINGLE_CHOICE,
        stem_text="在数控车床加工阶梯轴时，若要求孔轴形成过渡配合，应选用哪组代号？",
        options=[{"label": "A", "text": "H7/k6"}, {"label": "B", "text": "H7/f7"}, {"label": "C", "text": "H7/p6"}, {"label": "D", "text": "H8/d9"}],
        answer_text="A", cognitive_level="APPLY", node_ids=[env["node1"].id],
        is_exemplar=True, exemplar_note="结合车床加工情境设问",
    )
    ExamItemService.create(
        org_id=env["org"].id, paper_id=p.id, seq=2,
        question_type=QuestionType.TRUE_FALSE,
        stem_text="表面粗糙度数值越大，零件表面越光滑。",
        answer_text="错", cognitive_level="UNDERSTAND", node_ids=[env["node2"].id],
        is_exemplar=False,
    )
    ExamPaperService.set_verified(org_id=env["org"].id, paper_id=p.id, verified=True)

    # /exams/exemplars/ 筛选
    resp = env["client"].get(f"/api/v1/exams/exemplars/?course_id={env['course'].id}")
    assert resp.status_code == 200
    items = resp.json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["id"] == ex1.id
    assert items[0]["exemplar_note"] == "结合车床加工情境设问"

    # 反推规范
    d_resp = env["client"].post(
        f"/api/v1/exams/specs/{env['course'].id}/derive/", {"apply": True}, format="json",
    )
    assert d_resp.status_code == 200
    d_data = d_resp.json()["data"]
    assert d_data["applied"] is True
    assert d_data["stats"]["item_count"] == 2
    assert d_data["stats"]["exemplar_count"] == 1

    # 4 级召回：T1 命中 node1 + SINGLE_CHOICE 标杆；node2 + SINGLE_CHOICE 降级 T2 命中 ex1
    t1 = ExamLearningSelector.pick_exemplars(
        org_id=env["org"].id, course_id=env["course"].id,
        node_ids=[env["node1"].id], question_type=QuestionType.SINGLE_CHOICE, limit=3,
    )
    assert t1[0]["id"] == ex1.id and t1[0]["tier"] == "T1"

    t2 = ExamLearningSelector.pick_exemplars(
        org_id=env["org"].id, course_id=env["course"].id,
        node_ids=[env["node2"].id], question_type=QuestionType.SINGLE_CHOICE, limit=3,
    )
    assert t2[0]["id"] == ex1.id and t2[0]["tier"] == "T2"


def test_masking_and_ai_generation_anti_copy(env):
    p = ExamPaperService.create(
        org_id=env["org"].id, course_id=env["course"].id,
        title="2025真题", exam_type=ExamType.GAOKAO, year=2025, item_count=1,
    )
    ex = ExamItemService.create(
        org_id=env["org"].id, paper_id=p.id, seq=1,
        question_type=QuestionType.SINGLE_CHOICE,
        stem_text="某车间一台数控机床主轴孔与轴承配合采用基孔制间隙配合，下列代号正确的是（ ）。",
        options=[{"label": "A", "text": "H7/g6"}, {"label": "B", "text": "H7/s6"}, {"label": "C", "text": "H7/k6"}, {"label": "D", "text": "F8/h7"}],
        answer_text="A", cognitive_level="APPLY", node_ids=[env["node1"].id],
        is_exemplar=True, exemplar_note="主轴装配场景",
    )
    ExamPaperService.set_verified(org_id=env["org"].id, paper_id=p.id, verified=True)

    # 验证 TEXT_KEYS 脱敏白名单不丢数字规格
    sanitized, _, _ = sanitize(
        {
            "exam_exemplars": [{"stem_text": "GB/T 1800 公差等级 IT7，张三老师出题"}],
            "exam_spec": {"stem": {"max_chars": 120}},
        },
        org_id=env["org"].id, persist_mapping=False,
    )
    assert "GB/T 1800" in sanitized.data["exam_exemplars"][0]["stem_text"]

    # 模拟 AI 返回两道题：第一道照抄真题（应被防抄袭门禁拦截），第二道原创（应落库带溯源）
    fake_ai = AIResult(
        status=STATUS_SUCCESS,
        data={
            "questions": [
                {
                    "stem": "某车间一台数控机床主轴孔与轴承配合采用基孔制间隙配合，下列代号正确的是（ ）。",
                    "options": [{"label": "A", "content": "H7/g6"}, {"label": "B", "content": "H7/s6"}, {"label": "C", "content": "H7/k6"}, {"label": "D", "content": "F8/h7"}],
                    "answer": {"value": "A"},
                    "explanation": "解析1",
                    "difficulty": 3.0,
                    "confidence": 0.85,
                    "cited_entry_ids": [env["entry"].id],
                    "evidence_quote": "基孔制是指基本偏差为一定的孔的公差带",
                },
                {
                    "stem": "某减速器箱体轴承座孔加工为基准孔H7，若要保证工作时轴与孔之间具有稳定间隙且便于拆装，应选用的轴公差带为（ ）。",
                    "options": [{"label": "A", "content": "f7"}, {"label": "B", "content": "m6"}, {"label": "C", "content": "r6"}, {"label": "D", "content": "n6"}],
                    "answer": {"value": "A"},
                    "explanation": "H7为基准孔，f7基本偏差为负值且在IT7级，形成稳定间隙配合。",
                    "difficulty": 3.0,
                    "confidence": 0.85,
                    "cited_entry_ids": [env["entry"].id],
                    "evidence_quote": "基孔制是指基本偏差为一定的孔的公差带",
                },
            ]
        },
        provider="mock", model="mock-v1", call_log_id=None, cost_yuan=0.0, latency_ms=10,
    )

    with patch("apps.ai.generation.AIOrchestrator.invoke_with_kb_gate", return_value=fake_ai):
        summary = generate_questions(
            org_id=env["org"].id,
            operator_id=env["teacher"].id,
            node_ids=[env["node1"].id],
            question_type=QuestionType.SINGLE_CHOICE,
            count=2,
            use_exam_learning=True,
        )

    assert summary["exam_learning"]["used"] is True
    assert ex.id in summary["exam_learning"]["exemplar_ids"]
    assert summary["exam_learning"]["anti_copy_rejected"] == 1
    assert summary["created_count"] == 1
    assert summary["failed_count"] == 1
    assert "相似度过高" in summary["failed"][0]["error"]

    created_q = Question.objects.get(pk=summary["created"][0]["question_id"])
    assert created_q.source_ref["exam_learning"]["used"] is True
    assert ex.id in created_q.source_ref["exam_learning"]["exemplar_ids"]
