"""横版双栏中缝切分、跨栏选项合并与多选/不定项题型推断回归测试。"""

from __future__ import annotations

import numpy as np


def test_find_a3_split_x_centers_wide_blank_seam():
    """纯白宽中缝（0.42~0.58 全白）应切在正中 0.50 附近，不卡在左边界 0.44。"""
    from apps.ingest.layout_engine import find_a3_split_x

    w, h = 3000, 2100
    bgr = np.full((h, w, 3), 255, dtype=np.uint8)
    # 左右两栏各画文字墨迹，中间留 0.44w ~ 0.56w 宽白中缝
    bgr[200:1800, 150:int(w * 0.43)] = 40
    bgr[200:1800, int(w * 0.57):2850] = 40

    sx = find_a3_split_x(bgr)
    assert abs(sx - w * 0.5) < w * 0.02, f"期望中缝在 {w*0.5} 附近，实际 {sx}"


def test_infer_section_type_ignores_calc_precision_note():
    """多选题大题标题后附带「涉及计算的，计算过程请保留四位小数」时仍应判为 MULTIPLE_CHOICE。"""
    from apps.ingest.patterns import infer_section_type_detail

    title = (
        "二、多项选择题（本大题共 24 小题，每小题 2 分，共 48 分）\n"
        "在每小题列出的四个备选答案中，至少有两个是符合题目要求的。"
        "错涂、多涂、少涂或未涂均无分。涉及计算的，计算过程请保留四位小数，计算结果保留两位小数。"
    )
    detail = infer_section_type_detail(title)
    assert detail is not None
    assert detail["qtype"] == "MULTIPLE_CHOICE"


def test_infer_qtype_business_analysis_with_four_options():
    """业务分析题附带「四个备选答案中，可能有一个或多个…」且带 4 个选项时应判为 MULTIPLE_CHOICE。"""
    from apps.ingest.pipeline import _infer_qtype

    grp = (
        "四、业务分析题（本大题共6小题，每小题2分，共12分）\n"
        "在每小题列出的四个备选答案中，可能有一个或多个是符合题目要求的。错涂、多涂、少涂或未涂均无分。"
    )
    qtype, warn = _infer_qtype(
        stem="根据资料(1)，M设备的入账价值为 ( )",
        options=[
            {"label": "A", "content_text": "600 000元"},
            {"label": "B", "content_text": "678 000元"},
            {"label": "C", "content_text": "650 000元"},
            {"label": "D", "content_text": "656 500元"},
        ],
        answer="",
        group_title=grp,
    )
    assert qtype == "MULTIPLE_CHOICE"
    assert warn == ""


def test_merge_cross_page_questions_preserves_cd_options_and_strips_placeholder():
    """左栏 A/B + 右栏 continues_prev 带 C/D 及占位符时，合并后保留完整 A/B/C/D 且不污染题干。"""
    from apps.ingest.vision_parser import merge_cross_page_questions

    p1 = [{
        "seq": 5,
        "stem_text": "关于原始凭证的填制，下列说法中正确的是",
        "options": [
            {"label": "A", "content_text": "选项A"},
            {"label": "B", "content_text": "选项B"},
        ],
        "continues_prev": False,
    }]
    p2 = [{
        "seq": 1,
        "stem_text": "(题干延续上一页)",
        "options": [
            {"label": "C", "content_text": "选项C"},
            {"label": "D", "content_text": "选项D"},
        ],
        "continues_prev": True,
    }]
    merged = merge_cross_page_questions([p1, p2])
    assert len(merged) == 1
    assert merged[0]["stem_text"] == "关于原始凭证的填制，下列说法中正确的是"
    assert [o["label"] for o in merged[0]["options"]] == ["A", "B", "C", "D"]
