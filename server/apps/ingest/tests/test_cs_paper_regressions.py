"""计算机学科试卷（#19382）8 项核心缺陷回归测试。"""

from __future__ import annotations

from apps.ingest import mechanical_tex
from apps.ingest.layout_engine import collect_page_anchors
from apps.ingest.pipeline import _clean_exam_noise, _infer_qtype
from apps.ingest.vision_parser import (
    _format_ocr_code_and_text_block,
    _is_spurious_table_heading_item,
    _strip_redundant_caption_code,
    _strip_redundant_md_table,
)


def test_clean_exam_noise_preserves_python_fence_indentation_and_emphasis_dot():
    raw = (
        "下列操作[.不属于.]解决方案的是（ ）\n"
        "```python\n"
        "for i in range(3):\n"
        "    for j in range(2):\n"
        "        print('*', end='')\n"
        "```"
    )
    cleaned = _clean_exam_noise(raw, is_stem=True)
    assert "[.不属于.]" in cleaned
    assert "        print('*', end='')" in cleaned
    assert "    for j in range(2):" in cleaned


def test_strip_redundant_md_table_removes_table_and_caption_keeps_stem():
    stem = (
        "某图书馆管理系统中有一张图书信息表 books：\n"
        "第 40 题表 books 数据表部分记录\n"
        "| 书号 | 书名 | 价格 |\n"
        "| :--- | :--- | :--- |\n"
        "| TP31 | 数据库原理 | 45 |\n"
        "则查询语句正确的是（ ）"
    )
    out = _strip_redundant_md_table(stem)
    assert "| 书号 |" not in out
    assert "第 40 题表" not in out
    assert "某图书馆管理系统中有一张图书信息表 books：" in out
    assert "则查询语句正确的是（ ）" in out


def test_strip_redundant_caption_code_removes_duplicated_code_keeps_question():
    stem = (
        "某网页的 HTML 与 CSS 样式代码如第 30 题图所示。下列关于显示效果的描述，[.不正确.]的是（ ）\n"
        "外部 CSS(style.css)代码：\n"
        "p { font-weight: bold; }\n"
        "<html><body><p>高考加油</p></body></html>"
    )
    out = _strip_redundant_caption_code(stem)
    assert "如第 30 题图所示" in out
    assert "外部 CSS" not in out
    assert "<html>" not in out


def test_collect_page_anchors_merges_split_table_caption_and_detects_buildings_tables():
    lines = [
        (1469, 3316, 1760, 3386, "第40题表"),
        (1724, 3318, 2385, 3384, "books数据表部分记录"),
        (1637, 3564, 2213, 3637, "buildings数据表结构"),
        (1778, 474, 2228, 552, "buildings数据表"),
        (451, 2984, 3294, 3057, "40.某图书馆管理系统中有一张图书信息表"),
    ]
    anc = collect_page_anchors(lines, 3800, 5378)
    caps_text = [c["text"] for c in anc["table_caps"]]
    assert any("第40题表" in t and "books数据表部分记录" in t for t in caps_text)
    assert "buildings数据表结构" in caps_text
    assert "buildings数据表" in caps_text
    # 题干行不能被误判为表名
    assert not any("40.某图书馆" in t for t in caps_text)


def test_spurious_table_heading_item_filtered():
    assert _is_spurious_table_heading_item({"seq": 79, "stem_text": "buildings数据表结构", "options": []}, {79: 1333}) is False
    assert _is_spurious_table_heading_item({"seq": 79, "stem_text": "buildings数据表结构", "options": []}, {76: 100, 77: 200}) is True
    assert _is_spurious_table_heading_item({"seq": 80, "stem_text": "（二）SQLite环境下的buildings数据表结构及表内容如下", "options": []}, {79: 1333}) is True


def test_infer_qtype_protects_substantive_choice_from_inherited_judge_section():
    opts = [
        {"label": "A", "content_text": "name"},
        {"label": "B", "content_text": "city"},
        {"label": "C", "content_text": "year"},
        {"label": "D", "content_text": "counts"},
    ]
    qt, _reason = _infer_qtype(
        "为了使程序能够正确输出统计结果，横线①处应该填入的代码是（ ）",
        opts,
        "",
        "三、是非选择题（本大题共25小题，每小题1分，共25分）",
        type_hint="SINGLE_CHOICE",
    )
    assert qt == "SINGLE_CHOICE"


def test_format_ocr_code_and_text_block_preserves_python_indent():
    lines = [
        (490, 4150, 1038, 4223, "（一）Python程序"),
        (484, 4499, 1400, 4580, "def count_cities(buildings):"),
        (640, 4619, 957, 4694, "cities="),
        (632, 4845, 1701, 4934, "for name,city,year in buildings:"),
        (782, 4967, 1292, 5048, "if city in cities:"),
    ]
    formatted = _format_ocr_code_and_text_block(lines, 4010)
    assert "```python" in formatted
    assert "    cities = []" in formatted
    assert "    for name,city,year in buildings:" in formatted
    assert "        if city in cities:" in formatted


def test_normalize_mechanical_tex_preserves_code_fence_indentation():
    raw = (
        "运行下列Python程序代码：\n"
        "```python\n"
        "for i in range(4):\n"
        "    for j in range(i + 1, 4):\n"
        "        print('*', end='')\n"
        "```"
    )
    out = mechanical_tex.normalize_mechanical_tex(raw)
    assert "    for j in range(i + 1, 4):" in out
    assert "        print('*', end='')" in out


def test_ensure_code_option_fence_wraps_q23_options_and_skips_accounting():
    from apps.ingest.vision_parser import _ensure_code_option_fence

    q23_opt_b = "i=0\nwhile i < 10:\n    print(i)\n    i-=1"
    fenced = _ensure_code_option_fence(q23_opt_b)
    assert fenced.startswith("```python\n")
    assert "    print(i)" in fenced
    assert fenced.endswith("\n```")

    acct = "借：应收账款 56 500\n贷：主营业务收入 50 000"
    assert _ensure_code_option_fence(acct) == acct

    cn_text = "第一行中文选项说明\n第二行中文选项说明"
    assert _ensure_code_option_fence(cn_text) == cn_text


def test_crop_page_rect_png_uses_ingest_page_asset_for_split_landscape(monkeypatch):
    import io
    from types import SimpleNamespace
    from PIL import Image
    from apps.ingest import pages as pages_mod

    # 构造一张 400x400 的拆页页图：上半纯白，[50,120,250,220] 为红色区块
    im = Image.new("RGB", (400, 400), (255, 255, 255))
    for x in range(50, 250):
        for y in range(120, 220):
            im.putpixel((x, y), (220, 30, 30))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    page_png = buf.getvalue()

    class _FakeQS:
        def __init__(self, first_obj, cnt):
            self._first = first_obj
            self._cnt = cnt

        def first(self):
            return self._first

        def count(self):
            return self._cnt

    fake_page = SimpleNamespace(asset_id=999, width=400, height=400)
    monkeypatch.setattr(
        "apps.ingest.models.IngestPage.objects",
        SimpleNamespace(filter=lambda **kw: _FakeQS(fake_page, 12)),
    )
    monkeypatch.setattr(pages_mod, "paper_pdf_bytes", lambda batch, purpose="": None)
    monkeypatch.setattr(
        "apps.media.services.MediaService.read_bytes",
        staticmethod(lambda org_id, asset_id: page_png),
    )

    batch = SimpleNamespace(id=1, org_id=1)
    out_bytes, w, h = pages_mod._crop_page_rect_png(batch, 2, [50, 120, 250, 220])
    assert (w, h) == (200, 100)
    cropped_im = Image.open(io.BytesIO(out_bytes))
    assert cropped_im.getpixel((10, 10)) == (220, 30, 30)


def test_ingest_item_patch_serializer_accepts_1x1_2x2_1x4_option_layout():
    from apps.ingest.serializers import IngestItemPatchSerializer

    for layout in ("", "1x1", "2x2", "1x4"):
        s = IngestItemPatchSerializer(data={"option_layout": layout})
        assert s.is_valid(), s.errors
    bad = IngestItemPatchSerializer(data={"option_layout": "3x3"})
    assert not bad.is_valid()



