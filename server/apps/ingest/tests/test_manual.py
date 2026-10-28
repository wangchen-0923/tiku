"""框选识别（P0-3）：吸附判据、逐项识别、整题识别。

★★ 这个文件守的是「框选和自动切题给出同一个答案」。

   框选的价值是**确定性**：老师亲眼看着框，切错了当场知道。
   一旦识别层自己发明一套规则（另写题号正则、另写选项拆分），
   同一条题干走两条路会得到两个结果，而两个页面各显示一次 ——
   谁也说不清哪个对，最后是老师不信任任何一个。

   所以下面每条断言都对应「复用既有 patterns 的那条口径」，
   而不是"我觉得应该是这样"。
"""

from __future__ import annotations

import pytest

from apps.accounts.models import Role, User
from apps.ingest import manual
from apps.ingest.models import IngestBatch, IngestPage
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db


def ln(text: str, x0: float, y0: float, x1: float, y1: float) -> dict:
    return {"text": text, "bbox": [x0, y0, x1, y1], "y": y0}


# ══════════════════════════════════════════════════════════════
#  一、吸附判据
# ══════════════════════════════════════════════════════════════

LINES = [
    ln("12. 带传动的传动比 i = d1/d2。", 100, 100, 900, 130),
    ln("A. 20  B. 30  C. 40  D. 50", 100, 140, 900, 170),
    ln("13. 渐开线齿轮压力角为 20 度。", 100, 200, 900, 230),
]


def test_lines_in_selects_by_center_and_overlap():
    """纵向看行中心、横向看重叠率：两段字都框住才算选中。"""
    got = manual.lines_in(LINES, [95, 95, 905, 175])
    assert [x["text"].startswith(("12.", "A.")) for x in got] == [True, True]


def test_lines_in_ignores_line_touched_only_at_top_edge():
    """框上边只蹭到下一行两个字 → 不算（否则每题都多带半行）。"""
    # 只覆盖第 2 行的上边缘 5px，行中心 155 在框外
    got = manual.lines_in(LINES, [95, 95, 905, 145])
    assert len(got) == 1
    assert got[0]["text"].startswith("12.")


def test_lines_in_excludes_other_column():
    """双栏：框住左栏时，右栏的行横向不重叠 → 不该被选中。"""
    two_col = [
        ln("左栏第一行", 100, 100, 400, 130),
        ln("右栏第一行", 600, 100, 900, 130),
    ]
    got = manual.lines_in(two_col, [90, 90, 420, 140])
    assert [x["text"] for x in got] == ["左栏第一行"]


def test_snap_rect_returns_union_of_selected_lines():
    """吸附结果 = 选中行的并集，前端据此重画框（可见反馈）。"""
    snapped = manual.snap_rect(LINES, [120, 96, 500, 135])
    assert snapped == [100.0, 100.0, 900.0, 130.0]


def test_snap_rect_keeps_original_when_nothing_selected():
    """框在空白处：原样返回，不凭空放大/缩小。"""
    assert manual.snap_rect(LINES, [10, 800, 60, 850]) == [10.0, 800.0, 60.0, 850.0]


# ══════════════════════════════════════════════════════════════
#  二、逐项识别
# ══════════════════════════════════════════════════════════════


def test_recognize_stem_strips_printed_seq():
    """题号剥下来单独存 `printed_seq`，题干里不留编号。"""
    r = manual.recognize(lines=LINES, rect=[95, 95, 905, 135],
                         field=manual.FIELD_STEM)
    assert r["printed_seq"] == 12
    assert "12." not in r["value"]
    assert r["value"].startswith("带传动")


def test_recognize_stem_keeps_decimal_not_mistaken_for_seq():
    """`12.5mm` 不是题号 —— 这是题号正则最容易误伤的地方。"""
    lines = [ln("12.5mm 是该轴的直径。", 100, 100, 900, 130)]
    r = manual.recognize(lines=lines, rect=[95, 95, 905, 135],
                         field=manual.FIELD_STEM)
    assert r["printed_seq"] is None
    assert r["value"] == "12.5mm 是该轴的直径。"


def test_recognize_options_keeps_original_labels():
    """卷面有字母就原样保留，不改写成 ABCD（卷面可能用 ①②③ 或大 A）。"""
    r = manual.recognize(lines=LINES, rect=[95, 135, 905, 175],
                         field=manual.FIELD_OPTIONS)
    labels = [o["label"] for o in r["options"]]
    assert labels == ["A", "B", "C", "D"]
    assert r["options"][0]["text"] == "20"


def test_recognize_options_guesses_labels_but_warns():
    """没字母按行序补 A..，但必须告警 —— 补了不说是最坏的形态。"""
    lines = [
        ln("加大主动力", 100, 100, 900, 130),
        ln("加大阻力", 100, 140, 900, 170),
    ]
    r = manual.recognize(lines=lines, rect=[95, 95, 905, 175],
                         field=manual.FIELD_OPTIONS)
    assert [o["label"] for o in r["options"]] == ["A", "B"]
    assert any(w.startswith("OPTIONS_LABEL_GUESSED") for w in r["warnings"])


def test_recognize_single_option_reports_missing_letter():
    """逐项框 C 而框里只有 A/B → 明确说没找到 C，不是静默给个空。"""
    r = manual.recognize(lines=LINES, rect=[95, 135, 905, 175],
                         field="OPTION_C")
    assert r["options"] and r["options"][0]["label"] == "C"

    r2 = manual.recognize(lines=LINES, rect=[95, 95, 905, 135],
                          field="OPTION_C")
    assert any(w.startswith("OPTION_NOT_FOUND") for w in r2["warnings"])


def test_recognize_answer_strips_prefix():
    r = manual.recognize(
        lines=[ln("答案：B", 100, 100, 400, 130)],
        rect=[95, 95, 405, 135], field=manual.FIELD_ANSWER)
    assert r["value"] == "B"


def test_recognize_score():
    r = manual.recognize(lines=[ln("（12分）", 100, 100, 200, 130)],
                         rect=[95, 95, 205, 135], field=manual.FIELD_SCORE)
    assert r["value"] == "12"

    r2 = manual.recognize(lines=[ln("共若干", 100, 100, 200, 130)],
                          rect=[95, 95, 205, 135], field=manual.FIELD_SCORE)
    assert r2["value"] == ""
    assert any(w.startswith("SCORE_NOT_FOUND") for w in r2["warnings"])


def test_recognize_item_gives_every_field_at_once():
    """整题框一次 → 题干/选项/答案/分值全给，且都走同一套 patterns。"""
    lines = [
        ln("14. 下列尺寸标注正确的是（  ）", 100, 100, 900, 130),
        ln("A. 20  B. 30  C. 40  D. 50", 100, 140, 900, 170),
        ln("答案：A（5分）", 100, 180, 500, 210),
    ]
    r = manual.recognize(lines=lines, rect=[95, 95, 905, 215],
                         field=manual.FIELD_ITEM)
    assert r["printed_seq"] == 14
    assert [o["label"] for o in r["options"]] == ["A", "B", "C", "D"]
    assert r["answer_text"] == "A（5分）"
    assert r["score"] == "5"


def test_two_column_suspect_warns():
    """双栏被拼成一行时要报 —— 否则老师看到的是一句读不通的话。"""
    lines = [ln("左栏结尾　　　　　　右栏开头", 100, 100, 900, 130)]
    r = manual.recognize(lines=lines, rect=[95, 95, 905, 135],
                         field=manual.FIELD_STEM, page_width=1000)
    assert any(w.startswith("TWO_COLUMN_SUSPECT") for w in r["warnings"])


def test_empty_rect_warns():
    r = manual.recognize(lines=LINES, rect=[10, 800, 60, 850],
                         field=manual.FIELD_STEM)
    assert r["value"] == ""
    assert any(w.startswith("EMPTY_RECT") for w in r["warnings"])


# ══════════════════════════════════════════════════════════════
#  三、识别端点
# ══════════════════════════════════════════════════════════════


@pytest.fixture
def world():
    org = Org.objects.create(name="柳市职校", type=OrgType.SCHOOL)
    user = User.objects.create_user(
        username="t_manual_recognize", password="x", org=org,
        role=Role.TEACHER, real_name="框选老师",
    )
    batch = IngestBatch.objects.create(
        org=org, created_by=user, source_type="PDF",
    )
    IngestPage.objects.create(
        batch=batch, page_no=1, lines=LINES, width=1000, height=1400, dpi=200,
    )
    return {"org": org, "user": user, "batch": batch}


def _client(user):
    from rest_framework.test import APIClient

    c = APIClient()
    c.force_authenticate(user=user)
    return c


def test_recognize_endpoint_returns_fields(world):
    c = _client(world["user"])
    r = c.post(
        f"/api/v1/ingest/batches/{world['batch'].id}/recognize/",
        {"page": 1, "rect": [95, 95, 905, 135], "field": "STEM"},
        format="json",
    )
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["printed_seq"] == 12
    assert data["bbox"] == [100.0, 100.0, 900.0, 130.0]
    assert data["page_no"] == 1


def test_recognize_endpoint_rejects_inverted_rect(world):
    """右下角小于左上角 → 400。反着框很常见（从右往左下拖）。"""
    c = _client(world["user"])
    r = c.post(
        f"/api/v1/ingest/batches/{world['batch'].id}/recognize/",
        {"page": 1, "rect": [900, 300, 100, 100], "field": "STEM"},
        format="json",
    )
    assert r.status_code == 400, r.content


def test_recognize_endpoint_hides_other_org_batch(world):
    other_org = Org.objects.create(name="别校", type=OrgType.SCHOOL)
    other = User.objects.create_user(
        username="t_manual_recognize_2", password="x", org=other_org,
        role=Role.TEACHER, real_name="别校老师",
    )
    r = _client(other).post(
        f"/api/v1/ingest/batches/{world['batch'].id}/recognize/",
        {"page": 1, "rect": [95, 95, 905, 135], "field": "STEM"},
        format="json",
    )
    assert r.status_code == 404


# ══════════════════════════════════════════════════════════════
#  整题框选：两个「内容错了但不报错」的坑（P0-5 真机验收发现）
# ══════════════════════════════════════════════════════════════

#: 题 1 的整块（题干两行 + 选项一行）
WHOLE_ITEM = [
    {"text": "1. 带传动的传动比 i = n1/n2 = d2/d1，若 d1=100mm，",
     "bbox": [200, 325, 1500, 365], "y": 335},
    {"text": "d2=200mm，则传动比为（  ）。",
     "bbox": [200, 380, 900, 420], "y": 390},
    {"text": "A. 0.5  B. 1  C. 2  D. 4",
     "bbox": [200, 455, 900, 495], "y": 465},
]


def test_item_options_use_text_key_not_content_text():
    """★★ 选项键名必须是 `text`。

    `pipeline._resplit_options` 用的是题库口径 `{label, content_text}`，
    而真题与前端都是 `{label, text}`。少一次映射的后果：
    前端读 `o.text` 拿到 undefined → **四个选项全空，而接口 200**。
    这条坑在本项目已经踩过（方案 §18.2 记过一次），这里钉住。
    """
    r = manual.recognize(lines=WHOLE_ITEM, rect=[180, 315, 1600, 520],
                         field="ITEM")
    assert r["options"], "整题框选没拆出选项"
    first = r["options"][0]
    assert first["text"] == "0.5", first
    assert "content_text" not in first, first


def test_item_stem_excludes_option_lines():
    """★★ 整题框选时，题干**不能**把选项行也抄进去。

    抄进去不会报错，页面上「题干有内容、选项也有内容」，看着一切正常，
    实际上题干多了一行 `A. 0.5 B. 1 C. 2 D. 4` ——
    而真题题干是要原样照录、拿来算命题规范的，多一行就是脏数据。
    """
    r = manual.recognize(lines=WHOLE_ITEM, rect=[180, 315, 1600, 520],
                         field="ITEM")
    stem = r["value"]
    assert "带传动的传动比" in stem
    assert "传动比为" in stem
    assert "0.5" not in stem, f"选项被抄进题干：{stem}"
    assert "A." not in stem, f"选项标号被抄进题干：{stem}"


def test_item_keeps_option_text_out_of_stem_even_with_answer_line():
    """带「答案：」行的整块：答案进答案字段，且不污染题干。"""
    lines = [
        {"text": "2. 渐开线齿轮的标准压力角为 20 度。",
         "bbox": [200, 600, 1500, 640], "y": 610},
        {"text": "A. 正确  B. 错误",
         "bbox": [200, 680, 900, 720], "y": 690},
        {"text": "答案：A", "bbox": [200, 760, 500, 800], "y": 770},
    ]
    r = manual.recognize(lines=lines, rect=[180, 590, 1600, 790], field="ITEM")
    assert "渐开线" in r["value"]
    assert "答案" not in r["value"], r["value"]
    assert r["answer_text"] == "A", r["answer_text"]
