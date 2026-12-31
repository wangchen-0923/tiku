"""回归测试：批次 #19379 五项识别与展示缺陷修复验证。"""

from __future__ import annotations

import os
from unittest.mock import patch

import numpy as np
import pytest

from apps.ingest import layout_engine, pipeline, vision_parser


class TestGarbledTextAndAnchors:
    def test_is_garbled_text_detects_corrupted_ocr_layer(self) -> None:
        garbled = (
            "ppfteotrpftpp{mffiS\"$$gX\"r$0,kh i{ P :\" :* I aI I :: ; "
            "E$B+HFF$=3EI$F;:F;gEuiug$B FEE *IrsHsi3sgr$u$fi $ tr t.H 'f'= H H"
        )
        assert layout_engine.is_garbled_text(garbled) is True

        normal_cn = "13. 某企业向A公司销售商品，按价目表计算的销售价格为5万元，增值税税率为13%。"
        assert layout_engine.is_garbled_text(normal_cn) is False

        normal_en = (
            "Please carefully read the following accounting questions and select the correct answer "
            "for each transaction listed in the balance sheet."
        )
        assert layout_engine.is_garbled_text(normal_en) is False

    def test_collect_page_anchors_does_not_clear_seq_y_on_midpage_section(self) -> None:
        lines = [
            (180, 180, 1300, 220, "51. 某企业全年需要A材料3000千克，单位采购成本为40元。"),
            (180, 710, 1180, 750, "54. 某企业近三年相关财务数据如下表所示："),
            (1180, 852, 1298, 883, "单位：万元"),
            (191, 1641, 911, 1676, "三、是非选择题（本大题共30小题，每小题1分，共30分）"),
            (192, 1784, 1359, 1822, "55. 数字人民币属于法定货币。( )"),
            (576, 1958, 975, 1993, "财会类试卷 第 9 页（共 12 页）"),
        ]
        anc = layout_engine.collect_page_anchors(lines, 1539, 2118)
        assert 51 in anc["seq_y"]
        assert 54 in anc["seq_y"]
        assert 55 in anc["seq_y"]
        assert len(anc["section_headers"]) == 1
        assert anc["section_headers"][0]["y0"] == 1641
        assert len(anc["table_units"]) == 1
        assert anc["footer_y"] == 1958


class TestCrossPageOptionsAndAccountingFormat:
    def test_normalize_keeps_empty_stem_continuation_options(self) -> None:
        qs = vision_parser.normalize_vision_questions(
            [
                {
                    "seq": 5,
                    "qtype": "SINGLE_CHOICE",
                    "stem_text": "",
                    "continues_prev": True,
                    "options": [
                        {"label": "C", "content_text": "原始凭证不得涂改"},
                        {"label": "D", "content_text": "作废时不得撕毁"},
                    ],
                }
            ],
            page_no=2,
        )
        assert len(qs) == 1
        assert qs[0]["continues_prev"] is True
        assert [o["label"] for o in qs[0]["options"]] == ["C", "D"]

    def test_implicit_top_cd_merges_into_previous_question(self) -> None:
        p1 = {
            "seq": 5,
            "page": 1,
            "group_title": "一、单项选择题",
            "qtype": "SINGLE_CHOICE",
            "stem_text": "关于原始凭证的填制，下列说法中正确的是",
            "options": [
                {"label": "A", "content_text": "可画线修改"},
                {"label": "B", "content_text": "分字后面可写整"},
            ],
            "continues_prev": False,
        }
        p2 = {
            "seq": 5,
            "page": 2,
            "group_title": "一、单项选择题",
            "qtype": "SINGLE_CHOICE",
            "stem_text": "(题干延续上一页)",
            "options": [
                {"label": "C", "content_text": "不得涂改"},
                {"label": "D", "content_text": "不可撕毁"},
            ],
            "continues_prev": False,
        }
        assert vision_parser._should_merge_as_continuation(p2, p1, is_first_on_page=True) is True
        merged_opts = vision_parser._merge_options(p1["options"], p2["options"])
        assert [o["label"] for o in merged_opts] == ["A", "B", "C", "D"]
        assert vision_parser._is_continuation_placeholder(p2["stem_text"]) is True

        # 铁闸：明确为下一题号 (seq=21 > prev.seq=20) 时绝不误并进上一题
        p20 = {"seq": 20, "options": [{"label": "A", "content_text": "1"}, {"label": "B", "content_text": "2"}]}
        p21_cont = {"seq": 21, "continues_prev": True, "stem_text": "材料对应的进项税额", "options": [{"label": "A", "content_text": "3600"}]}
        assert vision_parser._should_merge_as_continuation(p21_cont, p20, is_first_on_page=True) is False

    def test_format_accounting_entry_preserves_debit_credit_indentation(self) -> None:
        raw_opt = (
            "借：应收账款 56 500 "
            "贷：主营业务收入 50 000\n"
            "应交税费——应交增值税(销项税额) 6 500"
        )
        cleaned = pipeline._clean_exam_noise(raw_opt)
        lines = cleaned.splitlines()
        assert len(lines) == 3
        assert lines[0] == "借：应收账款 56 500"
        assert lines[1] == "\u3000\u3000贷：主营业务收入 50 000"
        assert lines[2] == "\u3000\u3000\u3000\u3000应交税费——应交增值税(销项税额) 6 500"


class TestSharedMaterialPropagationAndTableBinding:
    def test_extract_and_propagate_shared_materials(self) -> None:
        merged = [
            {
                "seq": 85,
                "group_title": (
                    "四、业务分析题（本大题共6小题，每小题2分，共12分）\n"
                    "（一）某企业为增值税一般纳税人，发生固定资产业务如下。\n"
                    "(1)2024年2月购入M设备。\n(2)2026年3月转让M设备。"
                ),
                "stem_text": "根据资料(1)，M设备的入账价值为( )",
                "options": [{"label": "A", "content_text": "600 000元"}],
            },
            {
                "seq": 86,
                "group_title": (
                    "四、业务分析题（本大题共6小题，每小题2分，共12分）\n"
                    "（一）某企业为增值税一般纳税人，发生固定资产业务如下。\n"
                    "(1)2024年2月购入M设备。\n(2)2026年3月转让M设备。"
                ),
                "stem_text": "根据资料(1)，下列关于M设备的折旧处理正确的是( )",
                "options": [{"label": "A", "content_text": "17 506.67元"}],
            },
            {
                "seq": 88,
                "group_title": "四、业务分析题（本大题共6小题，每小题2分，共12分）",
                "stem_text": (
                    "(二)甲企业采用赊销方式销售A产品，全年预计销售量为18 000件。\n"
                    "88. 根据资料，下列计算结果正确的是( )"
                ),
                "options": [{"label": "A", "content_text": "20天"}],
            },
            {
                "seq": 89,
                "group_title": "四、业务分析题（本大题共6小题，每小题2分，共12分）",
                "stem_text": "根据资料，下列计算结果正确的是( )",
                "options": [{"label": "A", "content_text": "5 000件"}],
            },
        ]
        vision_parser._extract_and_propagate_shared_materials(merged)
        assert merged[0]["group_title"] == "四、业务分析题（本大题共6小题，每小题2分，共12分）"
        assert merged[0]["shared_material"]["start"] == 85
        assert merged[0]["shared_material"]["end"] == 86
        assert "(2)2026年3月转让M设备" in merged[0]["shared_material"]["text"]
        assert merged[1]["shared_material"]["text"] == merged[0]["shared_material"]["text"]

        assert merged[2]["stem_text"] == "根据资料，下列计算结果正确的是( )"
        assert "(二)甲企业采用赊销方式销售A产品" in merged[2]["shared_material"]["text"]
        assert merged[2]["shared_material"]["start"] == 88
        assert merged[2]["shared_material"]["end"] == 89
        assert merged[3]["shared_material"]["text"] == merged[2]["shared_material"]["text"]

        norm = pipeline.normalize_item(merged[2])
        assert norm["shared_material"]["text"] == merged[2]["shared_material"]["text"]

    def test_single_choice_title_with_multi_hint_in_parens_stays_single_choice(self) -> None:
        from apps.ingest import patterns

        title = (
            "一、单项选择题（本大题共15小题，每小题2分，共30分。"
            "在每小题列出的四个备选项中只有一个是符合题目要求的，请将其代码填写在题后的括号内。"
            "错选、多选或未选均无分。）"
        )
        assert patterns.infer_section_type(title) == "SINGLE_CHOICE"

    def test_backfill_case_background_from_ocr_for_comprehensive_section(self) -> None:
        lines = [
            (114, 179, 886, 210, "五、综合运用题（本大题共2小题，每小题10分，共20分）"),
            (174, 234, 1451, 265, "案例背景：中职电商专业毕业生小王，对电商创业具有浓厚的兴趣。毕业后，他开设网上店铺，为温"),
            (112, 288, 1453, 321, "州传统美食开拓线上市场。作为电商新手，小王从规划商品组合、设计促销手段及线上店铺装修等方面入"),
            (115, 345, 364, 376, "手，进行店铺推广。"),
            (112, 400, 1030, 432, "43．在店铺创建初期，小王需要规划商品组合策略，设计店铺促销方式。"),
            (109, 678, 1147, 710, "44．为了做好店铺初期宣传，小王通过设置有效的商品基本信息来传递商品形象。"),
            (603, 2188, 967, 2218, "《电子商务》第4页共4页"),
        ]
        anc = layout_engine.collect_page_anchors(lines, 1657, 2342)
        assert len(anc["section_headers"]) == 1
        assert len(anc["material_headers"]) == 1
        assert 43 in anc["seq_y"] and 44 in anc["seq_y"]

        valid_pages = [{"page_no": 4, "height": 2342, "anchors": anc}]
        merged = [
            {
                "seq": 43,
                "page": 4,
                "group_title": "五、综合运用题（本大题共2小题，每小题10分，共20分）",
                "stem_text": "在店铺创建初期，小王需要规划商品组合策略，设计店铺促销方式。",
                "y_range": [170, 290],
            },
            {
                "seq": 44,
                "page": 4,
                "group_title": "五、综合运用题（本大题共2小题，每小题10分，共20分）",
                "stem_text": "为了做好店铺初期宣传，小王通过设置有效的商品基本信息来传递商品形象。",
                "y_range": [290, 400],
            },
        ]
        vision_parser._backfill_shared_materials_from_ocr(valid_pages, merged)
        vision_parser._extract_and_propagate_shared_materials(merged)
        assert merged[0]["shared_material"]["start"] == 43
        assert merged[0]["shared_material"]["end"] == 44
        assert "案例背景：中职电商专业毕业生小王" in merged[0]["shared_material"]["text"]
        assert "进行店铺推广。" in merged[0]["shared_material"]["text"]
        assert merged[1]["shared_material"]["text"] == merged[0]["shared_material"]["text"]
