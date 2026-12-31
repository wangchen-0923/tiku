"""V5 后端融合测试：机械公式清洗 · 物理版面/几何切分 · 分割线微调 · 魔术橡皮擦 · 截图粘贴上传。"""

from __future__ import annotations

import base64
import io

import cv2
import numpy as np
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import QuestionType
from apps.ingest import layout_engine, mechanical_tex, vision_parser
from apps.ingest.models import IngestBatch, IngestBatchStatus, IngestItem, IngestSourceType
from apps.media.models import Asset, AssetKind
from apps.media.storage import MemoryStorage, build_key, set_backend
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db


def _client(user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def _data(res):
    p = res.json()
    return p["data"] if isinstance(p, dict) and "data" in p else p


def _make_png_bytes(width: int = 240, height: int = 120, *, draw_fn=None) -> bytes:
    img = np.full((height, width, 3), 255, dtype=np.uint8)
    if draw_fn is not None:
        draw_fn(img)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def test_mechanical_tex_json_escape_and_gb_rules():
    """测试：JSON 反斜杠防吞字 + 穿圆 \\phi + 公差 0 位对齐 + 质量分数 + 公差三格框 + 禁用 \\sqrt 粗糙度。"""
    raw_json = r'{"stem": "孔径 $\varphi 20^{0}_{-0.021}$，长 $80\text{mm}$，粗糙度 $\sqrt{Ra 3.2}$，公差 $◎ \phi 0.03 B$"}'
    parsed = mechanical_tex.safe_json_loads(raw_json)
    norm = mechanical_tex.normalize_mechanical_tex(parsed["stem"])

    assert r"\varphi" not in norm
    assert r"\phi 20^{\phantom{-}0}_{-0.021}" in norm
    assert "80 mm" in norm and r"$80\text{mm}$" not in norm
    assert "Ra 3.2" in norm and r"\sqrt" not in norm
    assert r"\begin{array}{|c|c|c|}" in norm and r"\text{◎}" in norm

    # 下偏差为 0 时补 \phantom{+}0；质量分数 \omega_C -> w_{\mathrm{C}}
    s2 = mechanical_tex.normalize_mechanical_tex(
        r"尺寸 $\phi 80^{+0.06}_{0}\text{mm}$，含碳量 $\omega_C$ 为 0.6%，角度 $α=15^°$，$0.8 \mu m$"
    )
    assert r"\phi 80^{+0.06}_{\phantom{+}0}" in s2
    assert r"w_{\mathrm{C}}" in s2
    assert r"\alpha =15^{\circ}" in s2
    assert r"\mu\mathrm{m}" in s2


def test_layout_engine_scan_cleanup_table_dedup_and_anchors():
    """测试：扫描横黑线擦除、答题卡判别、表格包含去重、行首无空格选项字母锚点、1x4 与 2x2 切图。"""
    # 1. 横折黑线擦除
    def _draw_line(im):
        cv2.line(im, (0, 60), (239, 60), (10, 10, 10), 2)
        cv2.rectangle(im, (30, 20), (80, 45), (0, 0, 0), 2)

    raw_bgr = cv2.imdecode(np.frombuffer(_make_png_bytes(240, 120, draw_fn=_draw_line), np.uint8), cv2.IMREAD_COLOR)
    cleaned = layout_engine.bleach_scan(raw_bgr)
    assert (cleaned[60, :, 0] > 230).all()

    # 2. 答题卡识别
    assert layout_engine.is_answer_sheet_page("请在各题目的答题区域内作答，超出黑色矩形边框限定区域的答案无效")
    assert not layout_engine.is_answer_sheet_page("2022年浙江机械类试题卷 第一页")

    # 3. 表格嵌套包含去重（保留外层合并大框）
    deduped = layout_engine.dedup_layout_boxes([
        {"cls": layout_engine.CLS_TABLE, "conf": 0.95, "box": (100, 100, 300, 250)},
        {"cls": layout_engine.CLS_TABLE, "conf": 0.92, "box": (100, 100, 520, 255)},
    ])
    assert len(deduped) == 1 and deduped[0]["box"] == (100, 100, 520, 255)

    # 4. 温州 Q26 行首无空格选项锚点识别
    anc = layout_engine.collect_page_anchors(
        [
            (40, 100, 260, 125, "A.内径百分表校正尺寸为60"),
            (320, 100, 520, 125, "B.万能角度尺读数为9°18'"),
            (40, 260, 260, 285, "C.游标卡尺读数为11.94mm"),
            (320, 260, 520, 285, "D.内测千分尺读数为12.050mm"),
        ],
        width=600,
        height=400,
    )
    assert {lb["label"] for lb in anc["letter_boxes"]} == {"A", "B", "C", "D"}

    # 5. slice_by_dividers 1x4 与 2x2 切分及非法入参校验
    def _draw_4_blocks(im):
        for cx in (40, 120, 200, 280):
            cv2.rectangle(im, (cx - 20, 20), (cx + 20, 80), (0, 0, 0), -1)

    src_1x4 = _make_png_bytes(320, 100, draw_fn=_draw_4_blocks)
    sliced = layout_engine.slice_by_dividers(src_1x4, layout="1x4", x_splits=[0.25, 0.5, 0.75], strip_labels=False)
    assert set(sliced.keys()) == {"A", "B", "C", "D"}
    for lbl, b in sliced.items():
        im = Image.open(io.BytesIO(b))
        assert im.width > 20 and im.height > 20, lbl

    with pytest.raises(ValueError):
        layout_engine.slice_by_dividers(src_1x4, layout="1x4", x_splits=[0.5, 0.25, 0.75])

    # 6. erase_image_regions 擦除左上角杂质
    def _draw_dirty(im):
        cv2.rectangle(im, (5, 5), (25, 25), (0, 0, 0), -1)
        cv2.rectangle(im, (80, 40), (140, 90), (0, 0, 0), 2)

    dirty = _make_png_bytes(200, 120, draw_fn=_draw_dirty)
    erased = layout_engine.erase_image_regions(dirty, rects=[[0.0, 0.0, 0.16, 0.28]])
    erased_bgr = cv2.imdecode(np.frombuffer(erased, np.uint8), cv2.IMREAD_COLOR)
    assert (erased_bgr[10:20, 10:20] == 255).all()
    with pytest.raises(ValueError):
        layout_engine.erase_image_regions(dirty)


def test_figure_edit_apis_split_dividers_erase_and_upload():
    """测试：分割线切分、魔术橡皮擦（含撤销）、截图粘贴/上传 3 个后端 API 及权限隔离。"""
    store = MemoryStorage()
    set_backend(store)
    try:
        org = Org.objects.create(name="职教测试校", type=OrgType.SCHOOL)
        other_org = Org.objects.create(name="其他校", type=OrgType.SCHOOL)
        user = User.objects.create_user(username="t_v5", password="x", role=Role.TEACHER, org=org)
        other_user = User.objects.create_user(username="t_other", password="x", role=Role.TEACHER, org=other_org)

        def _draw_src(im):
            for cx in (40, 120, 200, 280):
                cv2.rectangle(im, (cx - 18, 15), (cx + 18, 75), (0, 0, 0), -1)
            cv2.rectangle(im, (5, 5), (15, 15), (0, 0, 0), -1)

        src_bytes = _make_png_bytes(320, 100, draw_fn=_draw_src)
        oss_key = build_key(org_id=org.id, kind=AssetKind.QUESTION_FIGURE, ext="png")
        store.put(oss_key, src_bytes)
        src_asset = Asset.objects.create(
            org=org, kind=AssetKind.QUESTION_FIGURE, mime="image/png",
            byte_size=len(src_bytes), sha256="c" * 64, oss_key=oss_key, ref_count=1,
        )

        batch = IngestBatch.objects.create(
            org=org, created_by=user, source_type=IngestSourceType.PDF,
            status=IngestBatchStatus.REVIEWING, detected_count=1,
        )
        item = IngestItem.objects.create(
            org=org, batch=batch, seq=1,
            raw_segment={
                "qtype": QuestionType.SINGLE_CHOICE,
                "stem_text": "下列视图正确的是",
                "options": [{"label": "A", "content_text": ""}, {"label": "B", "content_text": ""}, {"label": "C", "content_text": ""}, {"label": "D", "content_text": ""}],
                "figures": [{"asset_id": src_asset.id, "attach_point": "STEM", "page": 1, "bbox_px": [0, 0, 320, 100]}],
            },
        )

        cli = _client(user)

        # 1. split-dividers (预览模式 attach=False)
        res_prev = cli.post(
            f"/api/v1/ingest/items/{item.id}/figures/split-dividers/",
            {"source_index": 0, "layout": "1x4", "x_splits": [0.25, 0.5, 0.75], "attach": False},
            format="json",
        )
        assert res_prev.status_code == 200
        d_prev = _data(res_prev)
        assert d_prev["attached"] is False and len(d_prev["figures"]) == 4

        # 2. split-dividers (正式切分并绑定 OPTION_A~D)
        res_split = cli.post(
            f"/api/v1/ingest/items/{item.id}/figures/split-dividers/",
            {"source_index": 0, "layout": "1x4", "x_splits": [0.25, 0.5, 0.75], "attach": True},
            format="json",
        )
        assert res_split.status_code == 200
        item.refresh_from_db()
        aps = [f["attach_point"] for f in item.raw_segment["figures"]]
        assert {"OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"}.issubset(set(aps))

        # 非法分割线返回 400
        res_bad = cli.post(
            f"/api/v1/ingest/items/{item.id}/figures/split-dividers/",
            {"source_index": 0, "layout": "1x4", "x_splits": [0.8, 0.5, 0.9]},
            format="json",
        )
        assert res_bad.status_code == 400

        # 3. erase 涂抹擦除 + revert 撤回
        res_erase = cli.post(
            f"/api/v1/ingest/items/{item.id}/figures/0/erase/",
            {"strokes": [{"points": [[0.03, 0.08], [0.05, 0.1]], "radius": 0.05}]},
            format="json",
        )
        assert res_erase.status_code == 200
        d_erase = _data(res_erase)
        assert d_erase["asset_id"] != src_asset.id and d_erase["prev_asset_id"] == src_asset.id

        res_rev = cli.post(
            f"/api/v1/ingest/items/{item.id}/figures/0/erase/",
            {"revert": True},
            format="json",
        )
        assert res_rev.status_code == 200
        assert _data(res_rev)["asset_id"] == src_asset.id

        # 4. figures/upload 支持 base64 data_url 与 multipart 文件上传
        b64 = base64.b64encode(_make_png_bytes(64, 64)).decode("ascii")
        res_up_b64 = cli.post(
            f"/api/v1/ingest/items/{item.id}/figures/upload/",
            {"attach_point": "OPTION_A", "data_url": f"data:image/png;base64,{b64}", "replace_by_attach_point": True},
            format="json",
        )
        assert res_up_b64.status_code == 200
        assert _data(res_up_b64)["attach_point"] == "OPTION_A"

        uf = SimpleUploadedFile("clip.png", _make_png_bytes(48, 48), content_type="image/png")
        res_up_mp = cli.post(
            f"/api/v1/ingest/items/{item.id}/figures/upload/",
            {"attach_point": "STEM", "file": uf, "replace_by_attach_point": "true"},
        )
        assert res_up_mp.status_code == 200

        # 5. 跨机构隔离 404
        res_cross = _client(other_user).post(
            f"/api/v1/ingest/items/{item.id}/figures/0/erase/",
            {"rects": [[0, 0, 0.2, 0.2]]},
            format="json",
        )
        assert res_cross.status_code == 404
    finally:
        set_backend(None)


def test_vision_parser_normalizes_mechanical_tex():
    """测试：vision_parser.normalize_vision_questions 自动触发机械公式规范化。"""
    qs = vision_parser.normalize_vision_questions(
        [{"seq": 31, "qtype": "TRUE_FALSE", "stem": r"尺寸 $φ20^{0}_{-0.021}$ 粗糙度 $\sqrt{Ra 1.6}$"}],
        page_no=1,
    )
    assert len(qs) == 1
    assert r"\phi 20^{\phantom{-}0}_{-0.021}" in qs[0]["stem_text"]
    assert "Ra 1.6" in qs[0]["stem_text"]


def test_bailian_catalog_and_qwen3_disable_thinking():
    """测试：百炼目录包含 qwen3.8-flash，且协议层自动关闭 qwen3 思考模式。"""
    from apps.ai.providers import catalog
    from apps.ai.providers.openai_compat import OpenAICompatProvider

    spec = catalog.vendor_spec("bailian")
    assert "qwen3.8-flash" in spec.models
    assert spec.default_model == "qwen3.8-flash"

    captured = {}

    def _fake_transport(payload, *, url, headers, timeout):
        captured["payload"] = payload
        return {"choices": [{"message": {"content": '{"questions": []}'}}]}

    prov = OpenAICompatProvider(
        base_url=spec.default_base_url,
        api_key="sk-test-12345678",
        transport=_fake_transport,
    )
    prov._invoke(
        model="qwen3.8-flash",
        system_prompt="sys",
        user_prompt="usr",
        images=[],
        output_schema=None,
        timeout=30,
    )
    assert captured["payload"]["enable_thinking"] is False


@pytest.mark.django_db
def test_vision_engine_failure_does_not_fallback_silently(monkeypatch):
    """测试：engine=VISION 失败时必须显式报错，禁止静默降级回本地规则。"""
    from apps.common.exceptions import ValidationFailed
    from apps.ingest import pipeline
    from apps.ingest.models import IngestBatch, IngestSourceType

    org = Org.objects.create(name="OrgNoFallback")
    user = User.objects.create_user(username="u_nofb", password="p", org=org, role="TEACHER")
    batch = IngestBatch.objects.create(
        org=org, created_by=user, source_type=IngestSourceType.PDF, engine="VISION"
    )
    monkeypatch.setattr(
        pipeline,
        "extract_lines",
        lambda *a, **kw: {"lines": ["1. 测试题干"], "pages": 1, "meta": {"kind": "PDF", "page_of": [1], "ocr": False}},
    )
    monkeypatch.setattr(
        pipeline,
        "_segment_with_vision",
        lambda **kw: {"items": [], "warnings": [], "errors": ["缺少视觉模板"]},
    )

    with pytest.raises(ValidationFailed, match="AI 视觉识别失败"):
        pipeline.start_batch(
            batch=batch,
            filename="demo.pdf",
            data=b"%PDF-1.4\n",
            org_id=org.id,
            user=user,
            engine="VISION",
        )


@pytest.mark.django_db
def test_collect_page_anchors_skips_header_notice_numbers():
    from apps.ingest.layout_engine import collect_page_anchors

    lines = [
        (80, 100, 900, 130, "考生注意："),
        (80, 140, 900, 170, "1. 答题前请仔细阅读电子阅卷要求。"),
        (80, 180, 900, 210, "2. 答题时请用 2B 铅笔填涂。"),
        (80, 360, 500, 395, "一、单项选择题（本大题共 20 小题）"),
        (80, 420, 600, 455, "1. 下列视图中表达正确的是"),
        (80, 650, 600, 685, "2. 如图所示的零件图"),
    ]
    res = collect_page_anchors(lines, width=1654, height=2339)
    assert res["seq_y"][1] == 420
    assert res["seq_y"][2] == 650


def test_extract_clean_candidates_picks_bottom_1x4_letter_row():
    import numpy as np

    from apps.ingest.layout_engine import extract_clean_candidates

    crop = np.full((400, 1200, 3), 255, dtype=np.uint8)
    ocr_info = {
        "text_boxes": [],
        "letter_boxes": [
            # 上方图内剖切符号 A B C D
            {"label": "A", "box": (200, 110, 220, 135)},
            {"label": "B", "box": (380, 110, 400, 135)},
            {"label": "C", "box": (560, 110, 580, 135)},
            {"label": "D", "box": (740, 110, 760, 135)},
            # 下方真正 1x4 选项行 A B C D
            {"label": "A", "box": (150, 320, 170, 345)},
            {"label": "B", "box": (420, 320, 440, 345)},
            {"label": "C", "box": (690, 320, 710, 345)},
            {"label": "D", "box": (960, 320, 980, 345)},
        ],
    }
    _cands, anchors = extract_clean_candidates(
        crop, layout=[], ocr_info=ocr_info, y0_px=0, y1_px=400, claimed_boxes=[]
    )
    assert anchors["A"][1] == 320
    assert anchors["D"][1] == 320


def test_mechanical_tex_boxed_gdt_and_phi_alignment():
    from apps.ingest.mechanical_tex import normalize_mechanical_tex

    out = normalize_mechanical_tex(r"形位公差为 $\boxed{◎ \phi 0.015 C}$")
    assert r"\begin{array}{|c|c|c|}" in out
    assert r"\phi 0.015" in out


def test_normalize_item_skips_option_content_missing_when_option_figure_present():
    from apps.ingest.pipeline import normalize_item

    res = normalize_item(
        {
            "seq": 1,
            "qtype": "SINGLE_CHOICE",
            "stem_text": "选择正确的主视图。",
            "options": [
                {"label": "A", "content_text": ""},
                {"label": "B", "content_text": ""},
                {"label": "C", "content_text": ""},
                {"label": "D", "content_text": ""},
            ],
            "figures": [
                {"attach_point": "OPTION_A", "oss_key": "k1", "filename": "a.png", "width": 100, "height": 80},
                {"attach_point": "OPTION_B", "oss_key": "k2", "filename": "b.png", "width": 100, "height": 80},
                {"attach_point": "OPTION_C", "oss_key": "k3", "filename": "c.png", "width": 100, "height": 80},
                {"attach_point": "OPTION_D", "oss_key": "k4", "filename": "d.png", "width": 100, "height": 80},
            ],
        }
    )
    warnings = res.get("warnings") or []
    assert not any(str(w).startswith("OPTION_CONTENT_MISSING") for w in warnings)


@pytest.mark.django_db
def test_option_layout_patch_persists_via_serializer_and_update_item():
    from apps.ingest import pipeline
    from apps.ingest.models import IngestBatch, IngestItem, IngestSourceType
    from apps.ingest.serializers import IngestItemPatchSerializer

    org = Org.objects.create(name="OrgLayout")
    user = User.objects.create_user(username="u_layout", password="p", org=org, role="TEACHER")
    batch = IngestBatch.objects.create(org=org, created_by=user, source_type=IngestSourceType.PDF)
    item = IngestItem.objects.create(
        org=org,
        batch=batch,
        seq=1,
        raw_segment={"seq": 1, "qtype": "SINGLE_CHOICE", "stem_text": "测试题干", "options": []},
    )
    ser = IngestItemPatchSerializer(data={"option_layout": "1x4"})
    assert ser.is_valid(), ser.errors
    serialized = pipeline.update_item(
        org_id=org.id, user=user, item_id=item.id, patch=dict(ser.validated_data)
    )
    item.refresh_from_db()
    assert item.raw_segment.get("option_layout") == "1x4"
    assert serialized["option_layout"] == "1x4"


def test_clean_exam_noise_preserves_fill_blank_underlines():
    from apps.ingest.pipeline import _clean_exam_noise

    assert _clean_exam_noise("（▲）16. 若各种图线重合", is_stem=True) == "若各种图线重合"
    assert (
        _clean_exam_noise("可自由配置的基本视图称为____▲____。", is_stem=True)
        == "可自由配置的基本视图称为____。"
    )
    assert (
        _clean_exam_noise("将序号填写在“ ▲ ”处", is_stem=True)
        == "将序号填写在“____”处"
    )
    assert (
        _clean_exam_noise("该零件比例为________，属于____比例。", is_stem=True)
        == "该零件比例为____，属于____比例。"
    )


@pytest.mark.django_db
def test_list_batches_puts_newer_segmented_before_older_reviewing():
    from apps.ingest import pipeline
    from apps.ingest.models import IngestBatch, IngestBatchStatus, IngestSourceType

    org = Org.objects.create(name="OrgSort")
    user = User.objects.create_user(username="u_sort", password="p", org=org, role="TEACHER")
    old_rev = IngestBatch.objects.create(
        org=org,
        created_by=user,
        source_type=IngestSourceType.PDF,
        status=IngestBatchStatus.REVIEWING,
        detected_count=10,
        parse_log={"filename": "old_reviewing.pdf"},
    )
    new_seg = IngestBatch.objects.create(
        org=org,
        created_by=user,
        source_type=IngestSourceType.PDF,
        status=IngestBatchStatus.SEGMENTED,
        detected_count=10,
        parse_log={"filename": "new_segmented.pdf"},
    )
    rows, _meta = pipeline.list_batches(
        org_id=org.id, purpose="BANK", unfinished=True, limit=20, offset=0, owner_id=user.id
    )
    ids = [r["id"] for r in rows]
    assert ids.index(new_seg.id) < ids.index(old_rev.id)
