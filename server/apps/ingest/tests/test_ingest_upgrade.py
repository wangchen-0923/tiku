"""导入板块升级（健康预检 · 一键收尾 · 纠偏 4 件套 · 题夹衔接 · VLM 视觉 · 原生 docx XML · Excel 模板）测试。"""

from __future__ import annotations

import io

import openpyxl
import pytest
from docx import Document
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import FigureReviewStatus, QuestionStatus, QuestionType
from apps.ingest import clean_gate, docx_xml, extract, item_ops, vision_parser
from apps.ingest.models import IngestBatch, IngestBatchStatus, IngestItem, IngestItemStatus, IngestSourceType
from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task
from apps.media.models import Asset, AssetKind
from apps.media.storage import MemoryStorage, build_key, set_backend
from apps.org.models import Org, OrgType
from apps.questionbank.models import Question, QuestionCollection, QuestionImage

pytestmark = pytest.mark.django_db

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _setup_env():
    org = Org.objects.create(name="测试职教学校", type=OrgType.SCHOOL)
    user = User.objects.create_user(
        username="ingest_teacher", password="x", role=Role.TEACHER, org=org,
    )
    course = Course.objects.create(
        org=org, code="ING_COURSE", name="机械基础", created_by=user,
    )
    chap = Chapter.objects.create(org=org, course=course, code="C1", name="公差配合", seq=1)
    task = Task.objects.create(org=org, course=course, chapter=chap, code="T1", name="尺寸公差", seq=1)
    node = KnowledgeNode.objects.create(
        org=org, course=course, task=task, code="K1", name="基孔制配合",
    )
    return org, user, course, node


def _client(user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def _data(res):
    p = res.json()
    return p["data"] if isinstance(p, dict) and "data" in p else p


def test_health_gate_autofill_confirm_clean_and_apply_to_collection():
    """测试：保留知识点必填下的 AI 补全、一键确认无异常、自动建同名题夹与配图直通。"""
    store = MemoryStorage()
    set_backend(store)
    try:
        org, user, course, node = _setup_env()
        cli = _client(user)

        oss_key = build_key(org_id=org.id, kind=AssetKind.QUESTION_FIGURE, ext="png")
        store.put(oss_key, _TINY_PNG)
        asset = Asset.objects.create(
            org=org,
            kind=AssetKind.QUESTION_FIGURE,
            mime="image/png",
            byte_size=len(_TINY_PNG),
            sha256="b" * 64,
            oss_key=oss_key,
            ref_count=0,
        )

        batch = IngestBatch.objects.create(
            org=org,
            created_by=user,
            source_type=IngestSourceType.PDF,
            status=IngestBatchStatus.SEGMENTED,
            course=course,
            course_ids=[course.id],
            detected_count=2,
            parse_log={"filename": "2026机械基础期中卷.pdf"},
        )
        it_ok = IngestItem.objects.create(
            org=org,
            batch=batch,
            seq=1,
            raw_segment={
                "qtype": QuestionType.SINGLE_CHOICE,
                "stem_text": "基孔制配合中，基准孔的基本偏差代号是（ ）。",
                "options": [
                    {"label": "A", "content_text": "H"},
                    {"label": "B", "content_text": "h"},
                    {"label": "C", "content_text": "F"},
                    {"label": "D", "content_text": "f"},
                ],
                "answer_raw": "A",
                "answer": {"value": "A"},
                "figures": [{"asset_id": asset.id, "attach_point": "STEM", "confirmed": True}],
            },
        )
        it_bad = IngestItem.objects.create(
            org=org,
            batch=batch,
            seq=2,
            raw_segment={
                "qtype": QuestionType.TRUE_FALSE,
                "stem_text": "表面粗糙度数值越大表示表面越光滑。",
                "options": [],
                "answer_raw": "",
                "answer": None,
            },
        )

        # 1. 补全前均缺知识点与难度
        h0 = _data(cli.get(f"/api/v1/ingest/batches/{batch.id}/health/"))
        assert h0["clean_pending_count"] == 0
        assert h0["issue_count"] == 2

        # 2. 一键补全知识点与难度
        af = _data(cli.post(f"/api/v1/ingest/batches/{batch.id}/ai-autofill/", {}, format="json"))
        assert af["filled_nodes"] == 2
        assert af["filled_difficulty"] == 2

        # 3. 一键确认无异常（第 1 题通过，第 2 题因缺答案被拦）
        cc = _data(cli.post(f"/api/v1/ingest/batches/{batch.id}/items/confirm-clean/", {}, format="json"))
        assert cc["confirmed_count"] == 1
        assert cc["confirmed_ids"] == [it_ok.id]
        assert cc["blocked_count"] == 1
        assert cc["blocked"][0]["seq"] == 2

        # 4. 分批入库并自动建同名个人题夹
        ap = cli.post(
            f"/api/v1/ingest/batches/{batch.id}/apply/",
            {
                "auto_create_collection_name": "2026机械基础期中卷",
                "default_tags": ["期中真题"],
                "auto_approve": True,
                "partial": True,
            },
            format="json",
        )
        assert ap.status_code == 200, ap.content
        ap_data = _data(ap)
        assert ap_data["created"] == 1
        assert ap_data["collection"]["name"] == "2026机械基础期中卷"

        qid = ap_data["created_items"][0]["question_id"]
        q = Question.objects.get(id=qid)
        assert q.status == QuestionStatus.APPROVED
        assert q.tags == ["期中真题"]
        assert QuestionImage.objects.filter(question=q, review_status=FigureReviewStatus.CONFIRMED).count() == 1
        assert QuestionCollection.objects.get(id=ap_data["collection"]["id"]).items.filter(question=q).exists()

        # 5. 导入报告与 CSV 导出
        rep = _data(cli.get(f"/api/v1/ingest/batches/{batch.id}/report/"))
        assert rep["summary"]["imported"] == 1
        assert rep["summary"]["pending"] == 1
        csv_res = cli.get(f"/api/v1/ingest/batches/{batch.id}/issues.csv")
        assert csv_res.status_code == 200
        assert "表面粗糙度" in csv_res.content.decode("utf-8-sig")
    finally:
        set_backend(None)


def test_item_ops_merge_split_paste_answers_and_batch_patch():
    """测试：合并到上一题、拆分单题、快贴答案串、批量改知识点。"""
    org, user, course, node = _setup_env()
    cli = _client(user)
    batch = IngestBatch.objects.create(
        org=org, created_by=user, source_type=IngestSourceType.DOCX,
        status=IngestBatchStatus.SEGMENTED, course=course, detected_count=2,
    )
    it1 = IngestItem.objects.create(
        org=org, batch=batch, seq=1,
        raw_segment={"qtype": QuestionType.SINGLE_CHOICE, "stem_text": "第一题题干前半段"},
    )
    it2 = IngestItem.objects.create(
        org=org, batch=batch, seq=2,
        raw_segment={"qtype": QuestionType.SINGLE_CHOICE, "stem_text": "被误拆的后半段", "options": [{"label": "A", "content_text": "1"}, {"label": "B", "content_text": "2"}]},
    )

    # 合并到上一题
    m_res = cli.post(f"/api/v1/ingest/items/{it2.id}/merge-prev/", {}, format="json")
    assert m_res.status_code == 200, m_res.content
    it1.refresh_from_db()
    assert "被误拆的后半段" in it1.raw_segment["stem_text"]
    assert len(it1.raw_segment["options"]) == 2
    assert batch.items.count() == 1

    # 拆分
    s_res = cli.post(
        f"/api/v1/ingest/items/{it1.id}/split/",
        {"second_stem": "第二题独立题干内容"},
        format="json",
    )
    assert s_res.status_code == 200, s_res.content
    assert batch.items.count() == 2

    # 快贴答案串
    p_res = cli.post(
        f"/api/v1/ingest/batches/{batch.id}/paste-answers/",
        {"raw_text": "1-2 AB"},
        format="json",
    )
    assert p_res.status_code == 200, p_res.content
    assert _data(p_res)["updated"] == 2

    # 批量改知识点
    ids = list(batch.items.values_list("id", flat=True))
    bp = cli.post(
        f"/api/v1/ingest/batches/{batch.id}/items/batch-patch/",
        {"item_ids": ids, "node_id": node.id, "difficulty": 4},
        format="json",
    )
    assert bp.status_code == 200
    assert _data(bp)["updated"] == 2


def test_vision_parser_merge_crop_docx_xml_and_excel_template():
    """测试：VLM 跨页合并与裁图、原生 docx XML 提取、Excel 模板下载与列映射。"""
    store = MemoryStorage()
    set_backend(store)
    try:
        org, user, _course, _node = _setup_env()
        cli = _client(user)

        # 1. VLM 归一化与跨页合并
        p1 = vision_parser.normalize_vision_questions(
            [{"seq": 1, "qtype": "SINGLE_CHOICE", "stem": "跨页题目上半段", "stem_bbox": [50, 800, 900, 960]}],
            page_no=1,
        )
        p2 = vision_parser.normalize_vision_questions(
            [{"seq": 1, "continues_prev": True, "stem": "下半段补充", "options": [{"label": "A", "content": "10"}], "answer": "A", "figure_boxes": [{"attach_point": "STEM", "bbox": [100, 100, 400, 400]}]}],
            page_no=2,
        )
        merged = vision_parser.merge_cross_page_questions([p1, p2])
        assert len(merged) == 1
        assert "上半段" in merged[0]["stem_text"] and "下半段补充" in merged[0]["stem_text"]

        # 2. 按归一化坐标裁图
        buf = io.BytesIO()
        Image.new("RGB", (200, 200), color=(255, 255, 255)).save(buf, format="PNG")
        figs = vision_parser.crop_vision_figures(
            org_id=org.id,
            page_png_bytes=buf.getvalue(),
            page_no=2,
            figure_boxes=merged[0]["figure_boxes"],
            user_id=user.id,
        )
        assert len(figs) == 1
        assert figs[0]["binding_method"] == "VISION_BOX"

        # 3. 原生 docx XML 提取
        doc = Document()
        doc.add_paragraph("1. 基准孔下偏差为 0。")
        dbuf = io.BytesIO()
        doc.save(dbuf)
        native = docx_xml.extract_docx_native(dbuf.getvalue())
        assert "基准孔下偏差为 0" in native["lines"][0]

        # 4. Excel 模板下载与自定义列映射
        tpl_res = cli.get("/api/v1/ingest/template/")
        assert tpl_res.status_code == 200
        wb = openpyxl.load_workbook(io.BytesIO(tpl_res.content))
        assert wb.active.cell(1, 2).value == "题干"
        parsed = extract._extract_xlsx(tpl_res.content)
        assert len(parsed["meta"]["items"]) == 3
    finally:
        set_backend(None)


def test_pure_image_options_health_and_replace_by_attach_point(monkeypatch):
    """测试：纯图选择题不误报缺选项、按挂载点覆盖旧图、VISION 双引擎接线与原子建行。"""
    from apps.ingest import parse_job, pipeline

    store = MemoryStorage()
    set_backend(store)
    try:
        org, user, course, node = _setup_env()
        assets = []
        for idx in range(5):
            key = build_key(org_id=org.id, kind=AssetKind.QUESTION_FIGURE, ext="png")
            store.put(key, _TINY_PNG)
            assets.append(
                Asset.objects.create(
                    org=org,
                    kind=AssetKind.QUESTION_FIGURE,
                    mime="image/png",
                    byte_size=len(_TINY_PNG),
                    sha256=f"{idx}" * 64,
                    oss_key=key,
                    ref_count=0,
                )
            )

        batch = IngestBatch.objects.create(
            org=org,
            created_by=user,
            source_type=IngestSourceType.IMAGE,
            status=IngestBatchStatus.SEGMENTED,
            course=course,
            course_ids=[course.id],
            detected_count=1,
        )
        it = IngestItem.objects.create(
            org=org,
            batch=batch,
            seq=1,
            raw_segment={
                "qtype": QuestionType.SINGLE_CHOICE,
                "stem_text": "下列四幅图中，属于主视图的是（ ）。",
                "options": [],
                "answer_raw": "B",
                "answer": {"value": "B"},
                "node_id": node.id,
                "difficulty": 2,
                "figures": [
                    {"asset_id": assets[0].id, "attach_point": "OPTION_A"},
                    {"asset_id": assets[1].id, "attach_point": "OPTION_B"},
                    {"asset_id": assets[2].id, "attach_point": "OPTION_C"},
                    {"asset_id": assets[3].id, "attach_point": "OPTION_D"},
                ],
            },
        )
        # 1. 纯图四选项健康度应为 True
        h = clean_gate.evaluate_item_health(it)
        assert h["is_clean"] is True, h

        # 2. 按挂载点原子覆盖 OPTION_B，其余 A/C/D 保持不变
        res = pipeline.attach_figures(
            org_id=org.id,
            user=user,
            item_id=it.id,
            figures=[{"asset_id": assets[4].id, "attach_point": "OPTION_B"}],
            replace_by_attach_point=True,
        )
        figs = res["item"]["figures"]
        by_pt = {f["attach_point"]: f["asset_id"] for f in figs}
        assert len(figs) == 4
        assert by_pt["OPTION_B"] == assets[4].id
        assert by_pt["OPTION_A"] == assets[0].id

        # 2b. 纯图四选项题直接确认并入库，不应被 options=[] 拒收
        it.status = IngestItemStatus.CONFIRMED
        it.save(update_fields=["status"])
        apply_res = pipeline.apply_batch(org_id=org.id, user=user, batch_id=batch.id)
        assert apply_res["failed"] == 0
        assert apply_res["created"] == 1
        it.refresh_from_db()
        assert it.question_id is not None
        q_created = it.question
        assert q_created.options.count() == 4
        assert q_created.images.filter(attach_point__startswith="OPTION_").count() == 4

        # 3. start_batch_async 原子写入 engine 与 default_tags（不调真实后台线程）
        monkeypatch.setattr(
            parse_job,
            "submit",
            lambda **kw: {"run_id": 1, "submitted": True, "error": ""},
        )
        buf = io.BytesIO()
        Image.new("RGB", (300, 400), color=(255, 255, 255)).save(buf, format="PNG")
        async_res = pipeline.start_batch_async(
            org_id=org.id,
            user=user,
            filename="scan.png",
            data=buf.getvalue(),
            engine="VISION",
            default_tags=["期中卷", "制图"],
            auto_approve=False,
        )
        b2 = IngestBatch.objects.get(pk=async_res["batch_id"])
        assert b2.engine == "VISION"
        assert b2.default_tags == ["期中卷", "制图"]
        assert b2.auto_approve is False

        # 4. start_batch(engine="VISION") 真实走 vision_parser 并回写 stem_bbox & bbox_px
        monkeypatch.setattr(
            vision_parser,
            "parse_page_with_vision",
            lambda **_kw: {
                "ok": True,
                "questions": [
                    {
                        "seq": 1,
                        "page": 1,
                        "group_title": "",
                        "qtype": QuestionType.SINGLE_CHOICE,
                        "stem_text": "视觉引擎识别出的完整题干文本。",
                        "options": [
                            {"label": "A", "content_text": "选项1"},
                            {"label": "B", "content_text": "选项2"},
                        ],
                        "answer_raw": "A",
                        "explanation": "",
                        "continues_prev": False,
                        "stem_bbox": [100, 200, 900, 400],
                        "figure_boxes": [],
                    }
                ],
                "error": "",
            },
        )
        v_out = pipeline.start_batch(
            org_id=org.id,
            user=user,
            filename="scan.png",
            data=buf.getvalue(),
            engine="VISION",
        )
        assert v_out["detected"] == 1
        db_it = IngestItem.objects.get(batch_id=v_out["batch_id"], seq=1)
        ser = pipeline.serialize_item(db_it)
        assert ser["stem_bbox"] == [100, 200, 900, 400]
        assert ser["bbox_px"] == [30.0, 80.0, 270.0, 160.0]
    finally:
        set_backend(None)


def test_v3_table_options_wide_montage_noise_and_health_tiers():
    """测试 V3：TABLE 选项图不再被强归 STEM、超宽拼图不挂 OPTION_A、噪声清洗、读图共享图与两级健康度。"""
    from apps.ingest import pipeline
    from apps.ingest.figures import bind_figures
    from apps.ingest.clean_gate import evaluate_item_health, summarize_batch_health

    # 1. 无字选项选择题里的 TABLE 4 张横排图应配成 OPTION_A..D，而非全归 STEM
    items = [
        {
            "index": 0,
            "seq": 4,
            "qtype": QuestionType.SINGLE_CHOICE,
            "stem_text": "下列视图表达正确的图形是",
            "options": [],
            "page": 1,
            "y0": 100.0,
            "y1": 280.0,
        },
        {
            "index": 1,
            "seq": 15,
            "qtype": QuestionType.SINGLE_CHOICE,
            "stem_text": "选出正确的一组图",
            "options": [],
            "page": 1,
            "y0": 300.0,
            "y1": 460.0,
        },
    ]
    figs_table = [
        {"page": 1, "kind": "TABLE", "bbox": [50.0, 150.0, 140.0, 230.0]},
        {"page": 1, "kind": "TABLE", "bbox": [160.0, 150.0, 250.0, 230.0]},
        {"page": 1, "kind": "TABLE", "bbox": [270.0, 150.0, 360.0, 230.0]},
        {"page": 1, "kind": "TABLE", "bbox": [380.0, 150.0, 470.0, 230.0]},
        # 超宽 6.59:1 拼图（带一个零星字母 A 在附近也不能抢成 OPTION_A）
        {"page": 1, "kind": "IMAGE", "bbox": [50.0, 360.0, 480.0, 425.0]},
    ]
    option_labels = [
        {"page": 1, "text": "A", "bbox": [60.0, 430.0, 72.0, 442.0]},
    ]
    bindings, _issues = bind_figures(
        figs_table, captions=[], option_labels=option_labels,
        items=items, page_heights={1: 842.0},
    )
    assert [b["attach_point"] for b in bindings[:4]] == [
        "OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D",
    ]
    assert bindings[4]["attach_point"] == "OPTIONS"
    assert bindings[4]["debug"].get("montage_candidate") is True

    # 2. 噪声清洗 & 读图共享主图
    norm = pipeline.normalize_item({
        "seq": 16,
        "qtype": QuestionType.SINGLE_CHOICE,
        "stem_text": "( ▲ )16．下列说法错误．．的是",
        "options": [{"label": "A", "content_text": "正常选项 ▲"}],
        "answer": "A",
    })
    assert norm["stem_text"] == "下列说法错误的是"
    assert norm["options"][0]["content_text"] == "正常选项"

    group_items = [
        {
            "seq": 42,
            "group_title": "五、读图分析题",
            "figures": [{"asset_id": 9001, "attach_point": "STEM"}],
        },
        {
            "seq": 43,
            "group_title": "五、读图分析题",
            "figures": [],
        },
    ]
    pipeline.attach_reading_group_shared_figures(group_items)
    assert group_items[1].get("group_shared_figure", {}).get("asset_id") == 9001

    # 3. 两级健康度（broken vs incomplete）
    org, user, course, _node = _setup_env()
    batch = IngestBatch.objects.create(
        org=org, created_by=user, source_type=IngestSourceType.PDF,
        status=IngestBatchStatus.SEGMENTED, course=course, detected_count=2,
    )
    b_broken = IngestItem.objects.create(
        org=org, batch=batch, seq=1,
        raw_segment={"qtype": QuestionType.SINGLE_CHOICE, "stem_text": "有图但缺选项题干", "options": []},
    )
    b_inc = IngestItem.objects.create(
        org=org, batch=batch, seq=2,
        raw_segment={
            "qtype": QuestionType.SINGLE_CHOICE,
            "stem_text": "完整的选择题题干文本",
            "options": [{"label": "A", "content_text": "1"}, {"label": "B", "content_text": "2"}],
        },
    )
    assert evaluate_item_health(b_broken)["severity"] == "broken"
    assert evaluate_item_health(b_inc)["severity"] == "incomplete"
    summary = summarize_batch_health(org_id=org.id, batch_id=batch.id)
    assert summary["broken_count"] == 1
    assert summary["incomplete_count"] == 1

