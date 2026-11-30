"""参考答案文件（答案册）的解析与匹配 · 用例。

★★ 这一组守的是「不会报错的那几种错」：

| 守什么 | 错了会怎样 |
|---|---|
| 大题分段（段身份 + 题号） | 判断题挂上选择题的答案，徽标还写着「答案文件」 |
| 卷面答案不被覆盖（冲突） | 数据被改了，界面只说「已匹配 20/20」 |
| 册子缺号 / 多号 | 静默错位一位，之后每题都错 |
| 扫描版拒绝 | 老师以为传成功了，切完发现全没答案 |
| 顺序对齐的标记 | 猜出来的答案与认出来的答案长得一样 |

★ 每个用例都能红：改掉对应分支（例如把冲突分支改成「册子赢」）就会失败。
★ 造数全部自建（内存存储 + 自建 PDF/Word），不读任何存量文件、不依赖活库行数。
"""

from __future__ import annotations

import io

import pytest

from apps.accounts.models import Role, User
from apps.ingest import answerkey, filekeys
from apps.ingest.models import IngestBatch, IngestItem
from apps.ingest.pipeline import start_batch
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db


# ══════════════════════════════════════════════════════════════
#  造数
# ══════════════════════════════════════════════════════════════


def _item(seq: int, qtype: str, orig_no: int, section: str,
          *, kind: str = "single") -> dict:
    return {
        "seq": seq, "stem_text": f"第{seq}题", "qtype": qtype, "options": [],
        "answer": None, "answer_raw": "", "group_title": section,
        "printed_seq": orig_no, "warnings": ["ANSWER_MISSING: 未识别到答案"],
        "kind": kind,
    }


def _booklet_choice_fill() -> list[str]:
    """大题重置编号的答案册：选择题 1–10、填空 1–5、判断 1–5。"""
    lines = ["XX学校 2025 学年期末试卷 参考答案", "一、选择题（每题2分）"]
    for i, letter in enumerate("ACADBCCDBC", 1):
        lines.append(f"{i}. {letter}")
    lines += ["二、填空题（每空1分）", "1. 3.5mm", "2. 45钢",
              "3、正火、回火", "4. 0.02", "5. 铸铁",
              "三、判断题", "1-5 √××√√"]
    return lines


def _paper_items() -> list[dict]:
    """与上面那份册子对应的切题结果（20 道，题号按大题重置）。"""
    items: list[dict] = []
    for i in range(1, 11):
        items.append(_item(i, "SINGLE_CHOICE", i, "一、选择题"))
    for i in range(1, 6):
        items.append(_item(10 + i, "FILL_BLANK", i, "二、填空题"))
    for i in range(1, 6):
        items.append(_item(15 + i, "TRUE_FALSE", i, "三、判断题"))
    return items


@pytest.fixture
def world():
    org = Org.objects.create(name="柳市职校", type=OrgType.SCHOOL)
    user = User.objects.create_user(
        username="t_answerkey", password="x", org=org,
        role=Role.TEACHER, real_name="答案册老师",
    )
    return {"org": org, "user": user}


@pytest.fixture
def memory_storage():
    from apps.media.storage import MemoryStorage, set_backend

    set_backend(MemoryStorage())
    yield
    set_backend(None)


def _docx(lines: list[str]) -> bytes:
    import docx

    doc = docx.Document()
    for line in lines:
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _paper_docx() -> bytes:
    """造一份两题、有文本层的试卷。

    ★ 刻意**不用 PDF**：`PDF_MIN_CHARS=80` 是整份文档的字符数判据，两题
      小卷子只有 75 字，会被判成扫描件送进 OCR —— 用例的结果就取决于
      OCR 那一次识别的运气，而不是要测的匹配逻辑。docx 走纯文本提取，
      与匹配无关的变量全部消掉。
    """
    return _docx([
        "一、选择题",
        "1. 带传动的传动比等于主动轮转速与从动轮转速之比。",
        "A. 正确",
        "B. 错误",
        "2. 渐开线齿轮的标准压力角为 20 度。",
        "A. 正确",
        "B. 错误",
    ])


def _blank_pdf() -> bytes:
    """没有文字层的 PDF（模拟扫描件）：只有一块黑矩形。"""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(60, 60, 500, 700), color=None, fill=(0, 0, 0))
    return doc.tobytes()


# ══════════════════════════════════════════════════════════════
#  一、解析：大题分段 + 题号
# ══════════════════════════════════════════════════════════════


def test_parse_section_reset_booklet():
    """大题重置编号：三段各自从 1 开始，段身份按标题语义分组。"""
    parsed = answerkey.parse_entries(_booklet_choice_fill())
    entries = parsed["entries"]
    assert len(entries) == 20
    keys = {(e["section_key"], e["orig_no"]) for e in entries}
    # ★ 三段各有 orig_no=1 —— 段身份不区分的话这三条会互相覆盖
    ones = [e for e in entries if e["orig_no"] == 1]
    assert len(ones) == 3
    assert len({e["section_key"] for e in ones}) == 3
    assert keys, "section_key 全空说明段身份没建起来"
    # 判断题的区间式答案被展开成 5 条
    judge = [e for e in entries if e["section_key"].startswith("JUDGE")]
    assert [e["text"] for e in judge] == ["√", "×", "×", "√", "√"]
    assert parsed["parse_errors"] == []


def test_parse_continuous_booklet_has_single_section():
    """连续编号册（没有大题标题）：全部落在同一个空标题段里。"""
    parsed = answerkey.parse_entries(["1. A", "2. B", "3. C"])
    assert len(parsed["entries"]) == 3
    assert {e["section_key"] for e in parsed["entries"]} == {""}


def test_parse_reports_line_number_for_bad_lines():
    """解析不出题号的行必须**带行号**进 `parse_errors`，不许丢。

    ★ 判据只对两种情况报错（见 `parse_entries` 的状态机）：
      · 第一条之前出现的裸数字行（`7 C`）—— 没有任何上一条可续；
      · 一行里出现第二个题号（`1.A 2.B`）—— 它是两条还是「步骤 1、步骤 2」，
        文本上不可区分，所以只取第一条并报错。
      条目**之后**的裸数字行按续行处理，那是主观题正文（`2.45mm` 之类）。
    """
    parsed = answerkey.parse_entries([
        "7 C", "一、选择题", "1. A", "1.A 2.B",
    ])
    reasons = {(e["line"], e["reason"]) for e in parsed["parse_errors"]}
    assert (1, "NO_SEPARATOR") in reasons
    assert (4, "MULTI_IN_LINE") in reasons


def test_parse_empty_booklet_raises_instead_of_returning_empty():
    """一条都解析不出 → 抛错，**不许**返回空列表。

    ★ 返回空列表的后果：界面显示「匹配 0/25」，老师去改答案册格式，
      而真因可能是「这其实是张扫描图」。
    """
    with pytest.raises(answerkey.AnswerKeyError) as exc:
        answerkey.parse_entries(["参考答案", "（本页无内容）"])
    assert exc.value.code == answerkey.E_EMPTY


def test_parse_does_not_treat_decimal_as_question_number():
    """`1. 3.5mm` 是**填空答案**，不是「第 1 题 + 一行脏数据」。"""
    parsed = answerkey.parse_entries(["一、填空题", "1. 3.5mm", "2. 0.02"])
    assert [e["text"] for e in parsed["entries"]] == ["3.5mm", "0.02"]
    assert parsed["parse_errors"] == []


def test_parse_split_guess_is_flagged():
    """漏了分隔符的 `2 C` 仍按新条目切，但必须记账（猜过就要能看见）。"""
    parsed = answerkey.parse_entries(["一、选择题", "1. A", "2 C"])
    assert [e["orig_no"] for e in parsed["entries"]] == [1, 2]
    assert parsed["diagnostics"]["split_guess"] == 1
    assert parsed["entries"][1]["split_guess"] is True


# ══════════════════════════════════════════════════════════════
#  二、扫描版 / 图片：整份拒绝
# ══════════════════════════════════════════════════════════════


def test_scanned_pdf_is_rejected_before_ocr():
    """扫描版 PDF 在**读之前**就拒 —— 不能先跑几分钟 OCR 再说不行。"""
    with pytest.raises(answerkey.AnswerKeyError) as exc:
        answerkey.preflight(_blank_pdf(), "答案.pdf")
    assert exc.value.code == answerkey.E_SCANNED
    assert "扫描版" in exc.value.detail


def test_image_answer_file_is_rejected():
    with pytest.raises(answerkey.AnswerKeyError) as exc:
        answerkey.preflight(b"\x89PNG\r\n\x1a\n", "答案.png")
    assert exc.value.code == answerkey.E_UNSUPPORTED


def test_txt_answer_file_is_supported():
    lines = answerkey.read_lines("一、选择题\n1. A\n2. B\n".encode(),
                                 "答案.txt")["lines"]
    assert "1. A" in lines


# ══════════════════════════════════════════════════════════════
#  三、匹配：命中 / 缺号 / 多号 / 冲突 / 顺序
# ══════════════════════════════════════════════════════════════


def test_match_all_by_section_and_number():
    items = _paper_items()
    answerkey.assign_section_index(items)
    report = answerkey.match_items(items, answerkey.parse_entries(
        _booklet_choice_fill()))

    assert report["matched"] == 20
    assert report["missing"] == []
    assert report["unmatched_total"] == 0
    assert report["conflict_count"] == 0
    assert report["aligned_by_order"] == 0
    # 单选答案必须解析成字母 JSON（走 _parse_answer，不是自己拼字符串）
    assert items[0]["answer"] == {"value": "A"}
    assert items[0]["answer_source"] == "ANSWER_FILE"
    # 答案写进去了，就不能再留「答案未填写」的告警
    assert not any(w.startswith("ANSWER_MISSING") for w in items[0]["warnings"])


def test_match_reports_missing_item():
    """册子缺第 7 题：该题 `answer` 维持原状，并出现在 `missing` 里。"""
    items = _paper_items()
    answerkey.assign_section_index(items)
    lines = [x for x in _booklet_choice_fill() if x != "7. C"]
    report = answerkey.match_items(items, answerkey.parse_entries(lines))

    assert report["missing"] == [7]
    assert report["matched"] == 19
    assert items[6]["answer"] is None
    # 没匹配上就**什么都不许写**：不盖来源、不留 answer_file，
    # 否则界面会给一道「答案还是空的」题标上「答案文件」。
    assert "answer_source" not in items[6]
    assert "answer_file" not in items[6]
    # 原有的「未识别到答案」告警也不许被悄悄摘掉
    assert any(w.startswith("ANSWER_MISSING") for w in items[6]["warnings"])


def test_match_reports_extra_entry():
    """册子里多一条（第 11 题）：进 `unmatched`，题侧不受影响。"""
    items = _paper_items()
    answerkey.assign_section_index(items)
    lines = _booklet_choice_fill()
    lines.insert(11, "11. A")     # 插在选择题段末尾
    report = answerkey.match_items(items, answerkey.parse_entries(lines))

    assert report["unmatched_total"] == 1
    assert report["unmatched"][0]["orig_no"] == 11
    assert report["matched"] == 20


def test_match_items_refuses_read_lines_output():
    """把 `read_lines()` 的返回值直接喂给匹配 → **当场抛**。

    ★ 这两步都是 dict，混用在类型上完全合法：`entries` 恒空 → `matched` 恒 0
      → 界面显示「已匹配 0/25」，不报任何错。开发过程中真踩到了，
      所以留一条用例把守卫钉住：删掉 `if "entries" not in parsed` 这条就红。
    """
    items = _paper_items()
    answerkey.assign_section_index(items)
    read = answerkey.read_lines("一、选择题\n1. A\n".encode(), "答案.txt")
    with pytest.raises(ValueError):
        answerkey.match_items(items, read)


def test_conflict_keeps_paper_answer():
    """卷面 B / 册子 C：**answer 不许被覆盖**，两边值都要留。"""
    items = _paper_items()
    items[2]["answer"] = {"value": "B"}
    items[2]["answer_raw"] = "B"
    answerkey.assign_section_index(items)
    lines = [("3. C" if x == "3. A" else x) for x in _booklet_choice_fill()]
    report = answerkey.match_items(items, answerkey.parse_entries(lines))

    assert report["conflict_count"] == 1
    assert items[2]["answer"] == {"value": "B"}, "冲突时卷面答案被覆盖了"
    info = items[2]["answer_file"]
    assert info["conflict"] == {"paper": "B", "file": "C"}
    assert items[2]["answer_source"] == "PAPER"
    assert any(w.startswith(answerkey.W_CONFLICT) for w in items[2]["warnings"])


def test_agree_is_recorded_without_touching_answer():
    """两侧一致：不改值，但记 `agree`，且不计入冲突。"""
    items = _paper_items()
    items[0]["answer"] = {"value": "A"}
    items[0]["answer_raw"] = "A"
    answerkey.assign_section_index(items)
    report = answerkey.match_items(items, answerkey.parse_entries(
        _booklet_choice_fill()))

    assert report["agree"] == 1
    assert report["conflict_count"] == 0
    assert items[0]["answer_file"]["agree"] is True


def test_order_alignment_is_marked():
    """卷面拿不到题号 → 按顺序贴，且**必须**标 `ORDER` + 逐题告警。"""
    items = [_item(i, "SINGLE_CHOICE", 0, "一、选择题") for i in range(1, 6)]
    answerkey.assign_section_index(items)
    report = answerkey.match_items(items, answerkey.parse_entries(
        ["一、选择题", "1. A", "2. B", "3. C", "4. D", "5. A"]))

    assert report["matched"] == 5
    assert report["aligned_by_order"] == 5
    assert {i["answer_file"]["aligned_by"] for i in items} == {"ORDER"}
    assert all(any(w.startswith(answerkey.W_ORDER) for w in i["warnings"])
               for i in items), "顺序对齐没有逐题告警 —— 猜出来的答案会很像认出来的"


def test_multi_item_is_not_split_but_reported():
    """整题（小问结构）：不硬塞父题 answer，也不假装匹配上了。"""
    items = [_item(1, "ANALYSIS", 21, "四、简答题", kind="multi")]
    items[0]["answer"] = {"sub": {"1": "a"}}
    items[0]["sub_questions"] = [{"no": 1, "qtype": "ANALYSIS", "answer": {}}]
    answerkey.assign_section_index(items)
    report = answerkey.match_items(items, answerkey.parse_entries(
        ["四、简答题", "21. 先粗车后精车"]))

    assert report["skipped_multi"] == [1]
    assert report["matched"] == 0
    assert report["unmatched"][0]["note"] == "MULTI_NOT_SPLIT"
    assert any(w.startswith(answerkey.W_MULTI) for w in items[0]["warnings"])


def test_group_material_is_ignored():
    """题组材料头不是题目：既不算缺号，也不吃答案。"""
    items = _paper_items()
    items.insert(0, _item(0, "", 0, "一、选择题", kind="group"))
    items[0]["seq"] = 0
    answerkey.assign_section_index(items)
    report = answerkey.match_items(items, answerkey.parse_entries(
        _booklet_choice_fill()))
    assert report["missing"] == []
    assert report["items_total"] == 20


# ══════════════════════════════════════════════════════════════
#  四、file_keys 角色结构（双读）
# ══════════════════════════════════════════════════════════════


def test_filekeys_reads_legacy_bare_ids_as_paper():
    assert filekeys.paper_asset_ids([11, 22]) == [11, 22]
    assert filekeys.answer_asset_ids([11, 22]) == []


def test_filekeys_append_replaces_same_role():
    keys = filekeys.append([], 1, filekeys.ROLE_PAPER)
    keys = filekeys.append(keys, 2, filekeys.ROLE_ANSWER)
    keys = filekeys.append(keys, 3, filekeys.ROLE_ANSWER)   # 替换语义
    assert filekeys.paper_asset_ids(keys) == [1]
    assert filekeys.answer_asset_ids(keys) == [3]
    assert keys[0]["role"] == filekeys.ROLE_PAPER, "试卷必须排第一"


def test_filekeys_unknown_role_is_not_treated_as_paper():
    """认不出的角色不许默认成 PAPER —— 那会让答案册被当源文件去渲染页图。"""
    assert filekeys.paper_asset_ids([{"asset_id": 5, "role": "???"}]) == []


# ══════════════════════════════════════════════════════════════
#  五、端到端：start_batch 带答案册
# ══════════════════════════════════════════════════════════════


def test_start_batch_with_answer_file_injects_and_archives(
        world, memory_storage):
    """试卷 + 答案册一起导入：答案落下、报告落批次、两份文件都在 file_keys。"""
    paper = _paper_docx()
    key = _docx(["参考答案", "一、选择题", "1. A", "2. B"])
    res = start_batch(
        org_id=world["org"].id, user=world["user"],
        filename="试卷.docx", data=paper,
        answer_filename="答案.docx", answer_data=key,
    )
    batch = IngestBatch.objects.get(pk=res["batch_id"])
    assert batch.answer_match is not None
    assert batch.answer_match["matched"] == 2
    assert batch.answer_match["file"]["filename"] == "答案.docx"

    # 两份文件都归档了，且**角色可区分**（否则页图会去渲染答案册）
    assert filekeys.paper_asset_ids(batch.file_keys)
    assert filekeys.answer_asset_ids(batch.file_keys)

    got = list(IngestItem.objects.filter(batch=batch).order_by("seq")
               .values_list("raw_segment", flat=True))
    assert [g.get("answer_source") for g in got] == ["ANSWER_FILE"] * 2
    # 卷面选项是「正确/错误」，题型因此推成 TRUE_FALSE —— 册子里的 A/B
    # 由 `_answer_pair()` 落成布尔。这里断言的是**取值经过统一解析**：
    # 匹配层自己拼 `{"value": "A"}` 的话，判断/填空题的结构就会分叉。
    assert got[0]["answer"] == {"value": True}
    assert got[1]["answer"] == {"value": False}
    # 册子给了答案，「未识别到答案」的旧告警必须消失
    assert not any(w.startswith("ANSWER_MISSING") for g in got
                   for w in g.get("warnings") or [])


def test_start_batch_without_answer_file_leaves_match_null(world,
                                                           memory_storage):
    """不传答案册：`answer_match` 必须是 `None`（界面据此不渲染那一行）。"""
    res = start_batch(
        org_id=world["org"].id, user=world["user"],
        filename="试卷.docx", data=_paper_docx(),
    )
    batch = IngestBatch.objects.get(pk=res["batch_id"])
    assert batch.answer_match is None
    assert filekeys.paper_asset_ids(batch.file_keys)
    assert filekeys.answer_asset_ids(batch.file_keys) == []


def test_start_batch_with_scanned_answer_file_keeps_batch_alive(
        world, memory_storage):
    """脏册子（扫描版）不废掉切题结果：题照旧落库，报告里带 `error`。

    ★ 这条守的是「整批白跑」：答案册出问题时若抛到外层，
      `parse_job` 会把批次置 `FAILED`，老师连题都没了。
    """
    res = start_batch(
        org_id=world["org"].id, user=world["user"],
        filename="试卷.docx", data=_paper_docx(),
        answer_filename="扫描答案.pdf", answer_data=_blank_pdf(),
    )
    batch = IngestBatch.objects.get(pk=res["batch_id"])
    # 切题结果必须还在：答案册坏了不等于试卷坏了
    assert IngestItem.objects.filter(batch=batch).count() == 2
    assert batch.answer_match is not None
    assert batch.answer_match["error"]["code"] == answerkey.E_SCANNED
    assert any("ANSWER_FILE_SCANNED_PDF" in w for w in batch.warnings)
