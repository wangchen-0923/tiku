"""页级角色识别、内嵌答案提取与第 1/2 题切题起点回归测试。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.ingest import answerkey, layout_engine, page_classifier, vision_parser
from apps.ingest.serializers import IngestUploadSerializer


def test_collect_page_anchors_skips_notice_and_protects_section1():
    lines = [
        (360, 190, 1370, 239, "2025学年第二学期中职学生学业水平测试题库"),
        (212, 366, 340, 403, "答题须知："),
        (267, 413, 795, 448, "1．本题库共4页，建议做题时间90分钟."),
        (268, 460, 1526, 491, "2.答题前请务必将自己的学校、姓名、班级、答题卡号填写在答题卡上."),
        (216, 560, 668, 594, "一、选择题（每小题2分，共56分）"),
        (210, 619, 780, 655, "1．下列表述比较符合实际情况的是（▲）"),
        (208, 803, 1271, 839, "2．在平面直角坐标系中，点A的坐标为（2，1）"),
    ]
    anc = layout_engine.collect_page_anchors(lines, 1653, 2339)
    assert anc["seq_y"][1] == 619
    assert anc["seq_y"][2] == 803
    assert len(anc["section_headers"]) == 1


def test_collect_page_anchors_protects_section1_even_without_notice_keyword():
    lines = [
        (200, 320, 800, 350, "1. 本试卷共4页，满分100分"),
        (200, 370, 800, 400, "2. 请将答案写在指定区域"),
        (200, 460, 600, 495, "一、填空题"),
        (200, 520, 700, 555, "1. 已知集合 A={1,2}"),
        (200, 600, 700, 635, "2. 若 sinα=1/2"),
    ]
    anc = layout_engine.collect_page_anchors(lines, 1600, 2300)
    assert anc["seq_y"][1] == 520
    assert anc["seq_y"][2] == 600


def test_is_answer_sheet_and_key_detection_no_false_positive_on_page1():
    p1_head = "答题须知：\n1．本题库共4页。\n2.请将姓名填写在答题卡上。"
    assert layout_engine.is_answer_sheet_page(p1_head, head_text=p1_head) is False
    is_k, _ = layout_engine.is_answer_key_page(p1_head, head_text=p1_head)
    assert is_k is False

    ak_head = "2025学年学业水平测试\n高一《数学》参考答案"
    is_k2, reason2 = layout_engine.is_answer_key_page(ak_head, head_text=ak_head)
    assert is_k2 is True
    assert "参考答案" in reason2


def test_classify_pages_sequence_three_states_and_override():
    pages = [
        {"page_no": 1, "head_text": "高一数学\n答题须知\n1.填写在答题卡上", "foot_text": "第1页 共2页", "full_text": "1. 已知 A.1 B.2"},
        {"page_no": 2, "head_text": "10. 直线", "foot_text": "第2页 共2页", "full_text": "10. 直线 A.1 B.2"},
        {"page_no": 3, "head_text": "数学答题卡", "foot_text": "填涂样例 缺考标记", "full_text": "填涂样例 缺考标记"},
        {"page_no": 4, "head_text": "高一数学参考答案", "foot_text": "参考答案 第1页 共2页", "full_text": "1. D 2. C"},
        {"page_no": 5, "head_text": "解法二：由已知得", "foot_text": "参考答案 第2页 共2页", "full_text": "解法二：... ——2分"},
    ]
    res = page_classifier.classify_pages_sequence(pages)
    assert [r["role"] for r in res] == [
        page_classifier.ROLE_PAPER,
        page_classifier.ROLE_PAPER,
        page_classifier.ROLE_ANSWER_SHEET,
        page_classifier.ROLE_ANSWER_KEY,
        page_classifier.ROLE_ANSWER_KEY,
    ]
    ov = page_classifier.normalize_page_roles_override([{"page_no": 3, "role": "PAPER"}])
    res2 = page_classifier.classify_pages_sequence(pages, override=ov)
    assert res2[2]["role"] == page_classifier.ROLE_PAPER
    assert res2[2]["reason"] == "人工指定"


def test_page_roles_override_rejects_invalid_input():
    with pytest.raises(ValueError):
        page_classifier.normalize_page_roles_override([{"page_no": 0, "role": "PAPER"}])
    with pytest.raises(ValueError):
        page_classifier.normalize_page_roles_override({"1": "UNKNOWN"})

    s = IngestUploadSerializer(
        data={
            "file": SimpleUploadedFile("a.pdf", b"%PDF-1.4"),
            "page_roles": '[{"page_no": 1, "role": "BAD_ROLE"}]',
        }
    )
    assert not s.is_valid()
    assert "page_roles" in s.errors


def test_answerkey_horizontal_table_parsing():
    lines = [
        "一、选择题",
        "1 2 3 4 5",
        "D C A C B",
        "6 7 8 9 10",
        "A B B B D",
    ]
    parsed = answerkey.parse_entries(lines)
    assert len(parsed["entries"]) == 10
    assert parsed["entries"][0]["orig_no"] == 1
    assert parsed["entries"][0]["text"] == "D"
    assert parsed["entries"][9]["orig_no"] == 10
    assert parsed["entries"][9]["text"] == "D"


def test_extract_embedded_answers_with_vision_merges_cross_page():
    p5 = {"page_no": 5, "png_bytes": b"p5", "raw_text": ""}
    p6 = {"page_no": 6, "png_bytes": b"p6", "raw_text": ""}

    def _fake_parse(*, page_no, **kwargs):
        if page_no == 5:
            return {
                "ok": True,
                "continues_prev_entry": {},
                "sections": [
                    {"section_title": "一、选择题", "entries": [{"orig_no": 1, "answer": "D"}]},
                    {"section_title": "三、解答题", "entries": [{"orig_no": 37, "answer": "解法一：cosα=1/2"}]},
                ],
            }
        return {
            "ok": True,
            "continues_prev_entry": {"answer_append": "解法二：tanα=-\\sqrt{3}"},
            "sections": [],
        }

    with patch.object(vision_parser, "parse_answer_page_with_vision", side_effect=_fake_parse):
        out = vision_parser.extract_embedded_answers_with_vision([p5, p6], org_id=1)

    assert len(out["entries"]) == 2
    assert out["entries"][1]["orig_no"] == 37
    assert "解法一" in out["entries"][1]["text"]
    assert "解法二" in out["entries"][1]["text"]
    assert b"37. " in out["raw_txt"]


def test_run_hybrid_vision_pipeline_splits_answer_pages_and_attaches_printed_seq():
    import pymupdf

    doc = pymupdf.open()
    for _ in range(2):
        pg = doc.new_page(width=595, height=842)
        pg.draw_rect(pymupdf.Rect(60, 60, 260, 120), color=(0, 0, 0), fill=(0, 0, 0))
    pdf_bytes = doc.tobytes()
    doc.close()

    p1_lines = [
        (100, 120, 400, 150, "一、选择题"),
        (100, 180, 450, 210, "1. 下列正确的是（ ）"),
        (120, 220, 400, 250, "A. 1 B. 2"),
    ]
    p2_lines = [
        (100, 60, 450, 95, "高一《数学》参考答案"),
        (100, 160, 400, 190, "1. B"),
    ]
    call_idx = {"n": 0}

    class _FakeOCR:
        def __call__(self, bgr):
            call_idx["n"] += 1
            lns = p1_lines if call_idx["n"] == 1 else p2_lines
            res = [
                [[[x0, y0], [x1, y0], [x1, y1], [x0, y1]], txt, 0.99]
                for x0, y0, x1, y1, txt in lns
            ]
            return res, None

    with (
        patch.object(layout_engine, "get_ocr", return_value=_FakeOCR()),
        patch.object(layout_engine, "detect_layout", return_value=([], [])),
        patch.object(layout_engine, "bleach_scan", side_effect=lambda x: x),
        patch.object(
            vision_parser,
            "parse_page_with_vision",
            return_value={
                "ok": True,
                "questions": [
                    {
                        "seq": 1,
                        "page": 1,
                        "group_title": "一、选择题",
                        "qtype": "SINGLE_CHOICE",
                        "stem_text": "下列正确的是（ ）",
                        "options": [{"label": "A", "content_text": "1"}, {"label": "B", "content_text": "2"}],
                        "answer_raw": "",
                        "explanation": "",
                        "continues_prev": False,
                        "has_stem_figure": False,
                        "has_option_figures": False,
                        "has_table": False,
                        "y_range": [180, 280],
                        "stem_bbox": [80, 170, 920, 290],
                        "figure_boxes": [],
                    }
                ],
                "error": "",
            },
        ),
        patch.object(
            vision_parser,
            "parse_answer_page_with_vision",
            return_value={
                "ok": True,
                "continues_prev_entry": {},
                "sections": [{"section_title": "一、选择题", "entries": [{"orig_no": 1, "answer": "B"}]}],
                "error": "",
            },
        ),
    ):
        res = vision_parser.run_hybrid_vision_pipeline(org_id=1, pdf_bytes=pdf_bytes, pages_limit=2)

    assert len(res["items"]) == 1
    assert res["items"][0]["printed_seq"] == 1
    assert [r["role"] for r in res["page_roles"]] == ["PAPER", "ANSWER_KEY"]
    assert res["embedded_answer_key"]["entries"][0]["text"] == "B"


def test_start_inspect_pages_sync_electronic_and_async_scan(monkeypatch):
    import time
    import pymupdf

    # 1) 电子版 PDF：立即 DONE，无 inspect_id
    doc_e = pymupdf.open()
    pg1 = doc_e.new_page(width=595, height=842)
    pg1.insert_text((72, 100), "1. 下列正确的是（ ）\nA. 1 B. 2 C. 3 D. 4\n" + "内容占位 " * 8, fontname="china-s")
    pg2 = doc_e.new_page(width=595, height=842)
    pg2.insert_text((72, 60), "高一数学参考答案\n1. A 2. B\n" + "参考答案 " * 8, fontname="china-s")
    res_e = page_classifier.start_inspect_pages(doc_e.tobytes(), "e.pdf", org_id=1, user_id=7)
    doc_e.close()
    assert res_e["status"] == "DONE"
    assert res_e["inspect_id"] is None
    assert [p["role"] for p in res_e["pages"]] == ["PAPER", "ANSWER_KEY"]

    # 2) 扫描版 PDF：立即 SCANNING 返回缩略图，后台完成后可查到 DONE
    doc_s = pymupdf.open()
    for _ in range(2):
        pg = doc_s.new_page(width=595, height=842)
        pg.draw_rect(pymupdf.Rect(50, 50, 200, 100), color=(0, 0, 0), fill=(0, 0, 0))
    scan_bytes = doc_s.tobytes()
    doc_s.close()

    idx = {"n": 0}

    def _fake_tb(bgr):
        idx["n"] += 1
        if idx["n"] == 1:
            return "一、选择题\n1. 题目", "第1页 共1页"
        return "高一数学参考答案", "参考答案 第1页"

    monkeypatch.setattr(page_classifier, "_ocr_page_top_bottom", _fake_tb)
    res_s = page_classifier.start_inspect_pages(scan_bytes, "s.pdf", org_id=1, user_id=7)
    assert res_s["status"] == "SCANNING"
    assert res_s["inspect_id"]
    assert len(res_s["pages"]) == 2
    assert res_s["pages"][0]["thumb_data_url"].startswith("data:image/jpeg;base64,")

    st = None
    for _ in range(30):
        st = page_classifier.get_inspect_pages_status(res_s["inspect_id"], org_id=1, user_id=7)
        if st and st["status"] == "DONE":
            break
        time.sleep(0.05)
    assert st is not None and st["status"] == "DONE"
    assert [p["role"] for p in st["pages"]] == ["PAPER", "ANSWER_KEY"]
    # 越权 user_id 不可读取
    assert page_classifier.get_inspect_pages_status(res_s["inspect_id"], org_id=1, user_id=999) is None
