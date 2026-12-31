"""题夹 / 选中题一键导出 Word（`.docx`）。

复用 `apps/paper/render_docx.py` 的中文字体与段落排版约定，支持 3 种一线教学刚需模式：
- `student`    学生作答版（仅题干、选项、配图与作答空行，无答案解析）
- `teacher`    教师讲评版（每题下方附标准答案与解析）
- `answer_end` 答案集中附文末（前半部给学生印，末页附参考答案与解析）
"""

from __future__ import annotations

import io
from typing import Iterable

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt

from apps.media.storage import get_backend
from apps.paper.render_docx import BODY_FONT, TITLE_FONT, _set_run_font
from apps.questionbank.models import Question, QuestionType

_TYPE_LABEL = {
    QuestionType.SINGLE_CHOICE: "单选题",
    QuestionType.MULTIPLE_CHOICE: "多选题",
    QuestionType.TRUE_FALSE: "判断题",
    QuestionType.FILL_BLANK: "填空题",
    QuestionType.SHORT_ANSWER: "简答题",
    QuestionType.CALCULATION: "计算题",
    QuestionType.ANALYSIS: "分析题",
    QuestionType.DRAWING: "识图/作图题",
    QuestionType.ESSAY: "论述题",
}


def _add_p(doc: Document, text: str, *, size: float = 10.5, bold: bool = False,
           align=None, space_after: float = 4.0, font: str = BODY_FONT):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.45
    if align is not None:
        p.alignment = align
    r = p.add_run(text)
    _set_run_font(r, name=font, size_pt=size, bold=bold)
    return p


def _insert_figures(doc: Document, q: Question) -> None:
    backend = get_backend()
    imgs = list(
        q.images.filter(deleted_at__isnull=True)
        .select_related("asset")
        .order_by("seq_in_question", "id")
    )
    for img in imgs:
        asset = img.asset
        if not asset or not asset.oss_key:
            continue
        try:
            raw = backend.get(asset.oss_key)
        except Exception:
            continue
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(4)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run()
        try:
            run.add_picture(io.BytesIO(raw), width=Mm(86))
        except Exception:
            continue


def render_questions_docx(
    questions: Iterable[Question],
    *,
    title: str = "知否练习题集",
    mode: str = "student",
) -> bytes:
    """将一组题目渲染为可编辑 `.docx` 字节流。"""
    q_list = list(questions)
    doc = Document()

    for sec in doc.sections:
        sec.page_width = Mm(210)
        sec.page_height = Mm(297)
        sec.top_margin = Mm(20)
        sec.bottom_margin = Mm(20)
        sec.left_margin = Mm(22)
        sec.right_margin = Mm(22)

    _add_p(
        doc,
        title,
        size=16,
        bold=True,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=6,
        font=TITLE_FONT,
    )
    mode_txt = {
        "student": "学生练习版",
        "teacher": "教师讲评版（含答案与解析）",
        "answer_end": "练习与文末参考答案版",
    }.get(mode, "练习版")
    _add_p(
        doc,
        f"共 {len(q_list)} 题 · {mode_txt}",
        size=9.5,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        space_after=10,
    )

    answer_rows: list[tuple[int, str, str]] = []

    for idx, q in enumerate(q_list, start=1):
        t_lbl = _TYPE_LABEL.get(q.type, q.type)
        stem = (q.stem_text or "").strip()
        _add_p(doc, f"{idx}. 【{t_lbl}】{stem}", size=10.5, bold=False, space_after=3)

        _insert_figures(doc, q)

        opts = list(q.options.all().order_by("sort_order", "id"))
        if opts:
            max_len = max((len(o.content_text or "") for o in opts), default=0)
            if max_len <= 18 and len(opts) == 4:
                _add_p(
                    doc,
                    f"    A. {opts[0].content_text}        B. {opts[1].content_text}",
                    size=10,
                    space_after=2,
                )
                _add_p(
                    doc,
                    f"    C. {opts[2].content_text}        D. {opts[3].content_text}",
                    size=10,
                    space_after=4,
                )
            else:
                for o in opts:
                    _add_p(
                        doc,
                        f"    {o.label}. {o.content_text}",
                        size=10,
                        space_after=2,
                    )

        subs = q.sub_questions or []
        for s in subs:
            sno = s.get("no", "")
            sstem = str(s.get("stem_text") or "").strip()
            _add_p(doc, f"    ({sno}) {sstem}", size=10, space_after=2)

        ans_txt = (q.answer_text or "").strip() or "（略）"
        exp_txt = (q.explanation_text or "").strip()
        answer_rows.append((idx, ans_txt, exp_txt))

        if mode == "teacher":
            _add_p(doc, f"    【答案】{ans_txt}", size=9.5, bold=True, space_after=2)
            if exp_txt:
                _add_p(doc, f"    【解析】{exp_txt}", size=9.5, space_after=6)
        elif mode == "student" and q.type in (
            QuestionType.SHORT_ANSWER,
            QuestionType.CALCULATION,
            QuestionType.ANALYSIS,
            QuestionType.DRAWING,
            QuestionType.ESSAY,
        ):
            _add_p(doc, "", size=10, space_after=28)

    if mode == "answer_end" and answer_rows:
        doc.add_page_break()
        _add_p(
            doc,
            f"{title} · 参考答案与解析",
            size=14,
            bold=True,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            space_after=8,
            font=TITLE_FONT,
        )
        for idx, ans_txt, exp_txt in answer_rows:
            _add_p(doc, f"{idx}. 答案：{ans_txt}", size=10, bold=True, space_after=2)
            if exp_txt:
                _add_p(doc, f"   解析：{exp_txt}", size=9.5, space_after=5)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
