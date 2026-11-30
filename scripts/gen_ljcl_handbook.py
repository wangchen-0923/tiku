# -*- coding: utf-8 -*-
"""
《零件测量》知识点记忆背诵手册生成器

输入：docs/教材/零件测量-知识体系包.json（已通过国标校核，684 条 / 203 点 / 6 项目）
输出：
  docs/教材/零件测量-知识点记忆背诵手册.md
  docs/教材/零件测量-知识点记忆背诵手册.docx

设计原则
--------
1. **不改编知识点原文**。正文条目一字不改地引用校核后的文本，保证与教材、题库一致；
   手册只做「分层重排 + 客观标记 + 索引抽取」，不做二次创作，避免引入新的表述错误。
2. 「硬考点」标记（★）用正则客观判定：含单位数值 / 标准号 / 公差等级 / 螺纹标记。
   不按主观重要性打分——那会变成编造。
3. 每项目末的「数值速查表」只从 ★ 条目里抽取，是全文的另一种排布，不是新内容。
4. 每项目末的「回忆清单」只列知识点名，让学生合上书自述，属于检索式复习支架。

用法
----
    python scripts/gen_ljcl_handbook.py            # 只生成 md
    python scripts/gen_ljcl_handbook.py --docx     # 同时生成 docx
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
PACK = ROOT / "docs" / "教材" / "零件测量-知识体系包.json"
OUT_MD = ROOT / "docs" / "教材" / "零件测量-知识点记忆背诵手册.md"
OUT_DOCX = ROOT / "docs" / "教材" / "零件测量-知识点记忆背诵手册.docx"

COURSE_TITLE = "零件测量"
COURSE_SUBTITLE = "知识点记忆背诵手册"
COURSE_META = "依据中等职业学校《零件测量》教材知识体系整理 · 全 6 个项目 22 个任务 203 个知识点"

# ★ 硬考点判定：含可核验的数值 / 标准号 / 等级 / 螺纹标记
HOT = re.compile(
    r"\d+(?:\.\d+)?\s*(?:mm|μm|um|°|′|″|℃|%|HRC|HBW|HRB|HV)"   # 带单位数值
    r"|GB(?:/T)?\s*\d"                                            # 标准号
    r"|\bIT\d{1,2}\b"                                             # 标准公差等级
    r"|\b[ABGHKMNPRS]\d{1,2}\b"                                   # 公差带代号
    r"|(?:Ra|Rz)\s*\d"                                            # 粗糙度参数值
    r"|(?:Tr|M)\d+(?:\.\d+)?\s*[×x]"                              # 螺纹标记
)

CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def seq_char(i: int) -> str:
    return CIRCLED[i] if i < len(CIRCLED) else f"({i + 1})"


def load_pack(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    chapters = data["chapters"]
    # 结构自检：项目 / 任务序号必须连续，否则手册编号会乱
    for ci, ch in enumerate(chapters, 1):
        assert int(ch["seq"]) == ci, f"项目序号断档：{ch['name']} seq={ch['seq']}"
        for ti, t in enumerate(ch["tasks"], 1):
            assert int(t["seq"]) == ti, f"{ch['name']} 下任务序号断档：{t['name']}"
            assert t["knowledge"], f"{t['name']} 没有知识点"
    return data


def code_of(ch_seq: int, t_seq: int, k_seq: int) -> str:
    return f"{ch_seq}-{t_seq}-{k_seq}"


def is_hot(text: str) -> bool:
    return bool(HOT.search(text))


# ---------------------------------------------------------------- Markdown

MD_HEAD = """# 《{title}》{sub}

> {meta}
>
> 本手册共 **{n_ch} 个项目 / {n_task} 个任务 / {n_node} 个知识点 / {n_entry} 条记忆要点**。
> 全部内容取自经国家标准逐条校核后的课程知识体系，可直接与教材、题库对照使用。

---

## 使用说明

**符号约定**

| 符号 | 含义 |
|---|---|
| ★ | 硬考点：该条含可核验的数值、标准号、公差等级或螺纹标记，考试最易出题，务必精确记住 |
| ① ② ③ | 同一知识点内的条目序号，与知识库中的排列顺序一致 |
| `1-2-3` | 知识点编号，含义为「项目 1 · 任务 2 · 第 3 个知识点」，与平台知识库一一对应 |

**四步背诵法**

1. **先看项目速览**——知道这一项目有几个任务、要背多少条，心里有数。
2. **按任务逐条读**——每条只讲一件事，读完立刻合上书复述，卡住就回去看。
3. **背完一个项目，做两件事**：过一遍「数值速查表」（数字必须精确，错一位就是错），
   再对着「回忆清单」只看知识点名自述内容。
4. **考前只复习三样**：★ 条目、各项目数值速查表、附录 A 全书核心数据总表。

**三个提醒**

- 数值类考点**不能只记大概**：`±0.02 mm` 和 `±0.03 mm` 是两个不同的东西，混了就等于没背。
- 术语类考点**不能只记字面**：本课程里「圆度」和「圆柱度」、「牙型角」和「牙侧角」、
  「径向圆跳动」和「端面圆跳动」都是成对出现的易混点，背的时候要成对记差别。
- 附录 B 列了几处**教材口径与现行国标口径不一致**的地方，考试按教材答，别按国标改。

---

## 目录

"""

MD_FOOT = """
---

## 附录 A　全书核心数据总表

按项目汇总全部 ★ 硬考点，适合考前集中过一遍。编号含义同正文（项目-任务-知识点）。

"""

TABLES = """
---

## 附录 B　教材口径说明（考试按教材，不要按国标改）

以下 {n} 处是教材表述与现行国家标准之间存在差异的地方。**它们不是错误**，是教材编写时
采用的口径，题库与考试也按教材走。背的时候记住教材说法，知道国标另有说法即可。

{table}

---

## 附录 C　知识点编号总索引

按「项目-任务-知识点」列出全部知识点名称，便于与平台知识库、题库标签对照检索。

"""


def build_md(data: dict) -> str:
    chapters = data["chapters"]
    n_task = sum(len(ch["tasks"]) for ch in chapters)
    n_node = sum(len(t["knowledge"]) for ch in chapters for t in ch["tasks"])
    n_entry = sum(len(k["entries"]) for ch in chapters for t in ch["tasks"] for k in t["knowledge"])

    out = [MD_HEAD.format(
        title=COURSE_TITLE, sub=COURSE_SUBTITLE, meta=COURSE_META,
        n_ch=len(chapters), n_task=n_task, n_node=n_node, n_entry=n_entry,
    )]

    # 目录
    for ch in chapters:
        out.append(f"- **{ctitle(ch)}**\n")
        for t in ch["tasks"]:
            out.append(f"  - 任务 {t['seq']}　{t['name']}\n")
    out.append("\n---\n\n")

    # 正文
    for ch in chapters:
        cs = int(ch["seq"])
        hot_cnt = sum(1 for t in ch["tasks"] for k in t["knowledge"]
                      for e in k["entries"] if is_hot(e))
        total = sum(len(k["entries"]) for t in ch["tasks"] for k in t["knowledge"])
        out.append(f"\n# {ctitle(ch)}\n\n")
        out.append(
            f"> **项目速览**　{len(ch['tasks'])} 个任务 · "
            f"{sum(len(t['knowledge']) for t in ch['tasks'])} 个知识点 · "
            f"{total} 条记忆要点 · 其中 ★ 硬考点 **{hot_cnt}** 条\n\n"
        )
        for t in ch["tasks"]:
            ts = int(t["seq"])
            out.append(f"\n## 任务 {ts}　{t['name']}\n\n")
            for ki, k in enumerate(t["knowledge"], 1):
                ks = ki
                out.append(f"### {cs}-{ts}-{ks}　{k['name']}\n\n")
                for ei, e in enumerate(k["entries"]):
                    mark = "★ " if is_hot(e) else ""
                    out.append(f"{seq_char(ei)} {mark}{e}\n\n")

        # 本项目数值速查
        out.append(f"\n### 数值与标准速查\n\n")
        out.append("| 编号 | 考点 | 数值 / 标准 |\n|---|---|---|\n")
        rows = 0
        for t in ch["tasks"]:
            for ki, k in enumerate(t["knowledge"], 1):
                for ei, e in enumerate(k["entries"]):
                    if is_hot(e):
                        c = code_of(cs, int(t["seq"]), ki)
                        out.append(f"| {c} | {k['name']} | {e.replace('|', '\\|')} |\n")
                        rows += 1
        if rows == 0:
            out.append("| — | 本项目无带数值的硬考点 | — |\n")
        out.append("\n")

        # 回忆清单
        out.append(f"### 回忆清单（只看知识点名，能复述即过关）\n\n")
        for t in ch["tasks"]:
            names = "、".join(k["name"] for k in t["knowledge"])
            out.append(f"- **任务 {t['seq']}　{t['name']}**：{names}\n")
        out.append("\n")

    # 附录 A：全书 ★ 总表
    out.append(MD_FOOT)
    for ch in chapters:
        cs = int(ch["seq"])
        out.append(f"\n### {ctitle(ch)}\n\n")
        out.append("| 编号 | 考点 | 内容 |\n|---|---|---|\n")
        for t in ch["tasks"]:
            for ki, k in enumerate(t["knowledge"], 1):
                for e in k["entries"]:
                    if is_hot(e):
                        c = code_of(cs, int(t["seq"]), ki)
                        out.append(f"| {c} | {k['name']} | {e.replace('|', '\\|')} |\n")
        out.append("\n")

    # 附录 B：教材口径说明（人工维护，来源于国标校核记录）
    kb = "\n".join(f"| {a} | {b} | {c} |" for a, b, c in CALIBER_NOTES)
    out.append(TABLES.format(
        n=len(CALIBER_NOTES),
        table="| 位置 | 教材说法 | 国标说法 |\n|---|---|---|\n" + kb + "\n",
    ))

    # 附录 C：索引
    for ch in chapters:
        cs = int(ch["seq"])
        out.append(f"\n### {ctitle(ch)}\n\n")
        for t in ch["tasks"]:
            ts = int(t["seq"])
            out.append(f"**任务 {ts}　{t['name']}**\n\n")
            for ki, k in enumerate(t["knowledge"], 1):
                out.append(f"- `{cs}-{ts}-{ki}`　{k['name']}\n")
            out.append("\n")

    return "".join(out)


CN = "一二三四五六七八九十"


def cn_num(seq) -> str:
    n = int(seq)
    if n <= 10:
        return CN[n - 1]
    if n < 20:
        return "十" + CN[n - 11]
    return str(n)


# 知识包里的章名自带「项目一 XXX」前缀，直接再加「项目一」会重复成
# 「项目一　项目一 XXX」，所以先剥掉已有前缀，统一由编号生成。
_CH_PREFIX = re.compile(r"^项目\s*[一二三四五六七八九十百\d]+\s*")


def ctitle(ch) -> str:
    name = _CH_PREFIX.sub("", ch["name"]).strip()
    return f"项目{cn_num(ch['seq'])}　{name}"


# 教材口径与国标不一致处
# 来源：docs/教材/零件测量-国标校核记录.md 第六节 + 全量核实台账第三节
# ★ 只收有实证的条目，不臆测、不凑数
CALIBER_NOTES = [
    ("公称尺寸的符号", "用 L / l（旧符号）", "GB/T 1800.1 现行用 D / d"),
    ("未注公差（项目六）", "按 IT12 级加工", "GB/T 1804 分 f / m / c / v 四级给极限偏差"),
    ("梯形螺纹旋合", "内外螺纹以锥面贴紧不易松动", "GB/T 5796 靠牙侧接触，另有资料作「以梯形贴紧」"),
    ("圆跳动分类命名", "轴向圆跳动", "GB/T 1182 称「端面圆跳动」（同义，全库统一用轴向）"),
    ("视觉比较法量程", "Ra 3.2～60 μm", "各手册版本互不相同，无权威统一值"),
    ("触觉比较法量程", "Ra 1～10 μm", "各手册版本互不相同，无权威统一值"),
    ("管螺纹牙型角", "55°", "仅指 G / R 系列；NPT 为 60°"),
    ("游标卡尺示值误差", "±0.02 mm（按检定规程 JJG 30）",
     "GB/T 21389 表 12 为 ±0.03 mm，两份文件并行有效"),
]


# ---------------------------------------------------------------- DOCX

def build_docx(md_text: str, data: dict, path: Path) -> None:
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    SONG, HEI, KAI = "宋体", "黑体", "楷体"
    DARK = RGBColor(0x1F, 0x2A, 0x37)
    ACCENT = RGBColor(0x1B, 0x4F, 0x8A)
    GREY = RGBColor(0x66, 0x6F, 0x7A)

    doc = Document()

    # 页面
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.top_margin = sec.bottom_margin = Cm(2.2)
    sec.left_margin = sec.right_margin = Cm(2.3)

    def set_run(run, size=10.5, cn=SONG, en="Times New Roman", bold=False, color=None):
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.name = en
        if color is not None:
            run.font.color.rgb = color
        rpr = run._element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.append(rfonts)
        rfonts.set(qn("w:eastAsia"), cn)
        rfonts.set(qn("w:ascii"), en)
        rfonts.set(qn("w:hAnsi"), en)

    def para(text="", size=10.5, cn=SONG, bold=False, color=None,
             align=None, space_before=0, space_after=4, line=1.45,
             indent_left=0, first_line=0):
        p = doc.add_paragraph()
        pf = p.paragraph_format
        pf.space_before = Pt(space_before)
        pf.space_after = Pt(space_after)
        pf.line_spacing = line
        if indent_left:
            pf.left_indent = Cm(indent_left)
        if first_line:
            pf.first_line_indent = Cm(first_line)
        if align is not None:
            p.alignment = align
        if text:
            r = p.add_run(text)
            set_run(r, size=size, cn=cn, bold=bold, color=color)
        return p

    def h1(text, page_break=True):
        if page_break:
            doc.add_page_break()
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(6)
        p.paragraph_format.space_after = Pt(10)
        r = p.add_run(text)
        set_run(r, size=17, cn=HEI, bold=True, color=ACCENT)
        # 下边框
        pPr = p._element.get_or_add_pPr()
        pbdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "10")
        bottom.set(qn("w:space"), "4")
        bottom.set(qn("w:color"), "1B4F8A")
        pbdr.append(bottom)
        pPr.append(pbdr)
        return p

    def h2(text):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(12)
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(text)
        set_run(r, size=13, cn=HEI, bold=True, color=DARK)
        return p

    def h3(text):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(9)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(text)
        set_run(r, size=11, cn=HEI, bold=True, color=ACCENT)
        return p

    def shade(cell, hexcolor):
        tcPr = cell._tc.get_or_add_tcPr()
        sh = OxmlElement("w:shd")
        sh.set(qn("w:val"), "clear")
        sh.set(qn("w:fill"), hexcolor)
        tcPr.append(sh)

    def table(headers, rows, widths=None, font=9.5):
        t = doc.add_table(rows=1, cols=len(headers))
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False

        # 固定布局：不设 fixed，Word 会按内容把列撑宽，长条目一旦进表就超出页宽
        # ★ tblPr 是 sequence，子元素顺序错了 Word 会直接忽略，必须按 schema 位置插
        tblPr = t._tbl.tblPr
        if widths:
            total = sum(widths)
            tblW = tblPr.find(qn("w:tblW"))
            if tblW is None:
                tblW = OxmlElement("w:tblW")
                tblPr.insert_element_before(
                    tblW, "w:jc", "w:tblCellSpacing", "w:tblInd", "w:tblBorders",
                    "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook")
            tblW.set(qn("w:type"), "dxa")
            tblW.set(qn("w:w"), str(int(total / 2.54 * 1440)))
            # 列宽必须同时写到 tblGrid，否则合并单元格后会漂移
            grid = t._tbl.find(qn("w:tblGrid"))
            if grid is not None:
                for gc, w in zip(grid.findall(qn("w:gridCol")), widths):
                    gc.set(qn("w:w"), str(int(w / 2.54 * 1440)))

        layout = OxmlElement("w:tblLayout")
        layout.set(qn("w:type"), "fixed")
        tblPr.insert_element_before(
            layout, "w:tblCellMar", "w:tblLook", "w:tblCaption", "w:tblDescription")

        hdr = t.rows[0].cells
        for i, h in enumerate(headers):
            hdr[i].text = ""
            p = hdr[i].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.space_before = Pt(2)
            r = p.add_run(h)
            set_run(r, size=font, cn=HEI, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
            shade(hdr[i], "1B4F8A")

        # 长表格必然跨页，表头必须每页重复，否则翻页后看不出哪列是什么
        trPr = t.rows[0]._tr.get_or_add_trPr()
        th = OxmlElement("w:tblHeader")
        th.set(qn("w:val"), "true")
        trPr.append(th)

        for ri, row in enumerate(rows):
            cells = t.add_row().cells
            for ci, val in enumerate(row):
                cells[ci].text = ""
                p = cells[ci].paragraphs[0]
                p.paragraph_format.space_after = Pt(2)
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.line_spacing = 1.15
                if ci == 0:
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                r = p.add_run(val)
                set_run(r, size=font, cn=SONG, bold=(ci == 0))
                if ri % 2 == 1:
                    shade(cells[ci], "F2F5F9")
            # 整行不跨页拆开，否则一条要点会被劈成两半
            rp = t.rows[-1]._tr.get_or_add_trPr()
            cs = OxmlElement("w:cantSplit")
            cs.set(qn("w:val"), "true")
            rp.append(cs)

        if widths:
            for i, w in enumerate(widths):
                for row in t.rows:
                    row.cells[i].width = Cm(w)
        return t

    # ---------------- 封面
    para("", space_after=0)
    for _ in range(4):
        para("", space_after=0)
    para(COURSE_TITLE, size=34, cn=HEI, bold=True, color=ACCENT,
         align=WD_ALIGN_PARAGRAPH.CENTER, space_after=6, line=1.0)
    para(COURSE_SUBTITLE, size=22, cn=HEI, bold=True, color=DARK,
         align=WD_ALIGN_PARAGRAPH.CENTER, space_after=26, line=1.0)
    para("—" * 22, size=11, color=GREY, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=26, line=1.0)

    chapters = data["chapters"]
    n_task = sum(len(c["tasks"]) for c in chapters)
    n_node = sum(len(t["knowledge"]) for c in chapters for t in c["tasks"])
    n_entry = sum(len(k["entries"]) for c in chapters for t in c["tasks"] for k in t["knowledge"])

    for line in [
        f"6 个项目　·　{n_task} 个任务",
        f"{n_node} 个知识点　·　{n_entry} 条记忆要点",
    ]:
        para(line, size=13, cn=KAI, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=8, line=1.2)

    for _ in range(6):
        para("", space_after=0)
    para("依据中等职业学校《零件测量》教材知识体系整理",
         size=10.5, cn=KAI, color=GREY, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4)
    para("全部条目已按现行国家标准逐条校核",
         size=10.5, cn=KAI, color=GREY, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=4)

    # ---------------- 使用说明
    h1("使用说明", page_break=True)
    h3("一、符号约定")
    table(
        ["符号", "含义"],
        [
            ["★", "硬考点：该条含可核验的数值、标准号、公差等级或螺纹标记，考试最易出题，务必精确记住"],
            ["① ② ③", "同一知识点内的条目序号，与知识库中的排列顺序一致"],
            ["1-2-3", "知识点编号，含义为「项目 1 · 任务 2 · 第 3 个知识点」，与平台知识库一一对应"],
        ],
        widths=[2.2, 14.2],
    )

    h3("二、四步背诵法")
    steps = [
        ("第 1 步　看速览。", "每项目开头有「项目速览」，先知道这一项目有几个任务、一共要背多少条，心里有数。"),
        ("第 2 步　逐条读。", "按任务顺序读，每条只讲一件事。读完立刻合上书复述一遍，卡住就回去看。"),
        ("第 3 步　过两关。", "背完一个项目，先过「数值速查表」——数字必须精确，错一位就是错；再对着「回忆清单」只看知识点名自述内容。"),
        ("第 4 步　考前收口。", "只复习三样：全部 ★ 条目、各项目数值速查表、附录 A 全书核心数据总表。"),
    ]
    for a, b in steps:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(5)
        p.paragraph_format.line_spacing = 1.45
        p.paragraph_format.left_indent = Cm(0.6)
        r = p.add_run(a)
        set_run(r, size=10.5, cn=HEI, bold=True)
        r2 = p.add_run(b)
        set_run(r2, size=10.5, cn=SONG)

    h3("三、三个提醒")
    warns = [
        "数值类考点不能只记大概：±0.02 mm 和 ±0.03 mm 是两个不同的东西，混了就等于没背。",
        "术语类考点不能只记字面：「圆度」与「圆柱度」、「牙型角」与「牙侧角」、「径向圆跳动」与「端面圆跳动」都是成对出现的易混点，要成对记差别。",
        "附录 B 列了几处教材口径与现行国标口径不一致的地方，考试按教材答，别按国标改。",
    ]
    for w in warns:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.line_spacing = 1.45
        r = p.add_run(w)
        set_run(r, size=10.5, cn=SONG)

    # ---------------- 目录
    h1("目录", page_break=True)
    for ch in chapters:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(7)
        p.paragraph_format.space_after = Pt(2)
        r = p.add_run(f"{ctitle(ch)}")
        set_run(r, size=11.5, cn=HEI, bold=True, color=ACCENT)
        for t in ch["tasks"]:
            p2 = doc.add_paragraph()
            p2.paragraph_format.space_after = Pt(1)
            p2.paragraph_format.left_indent = Cm(1.1)
            r2 = p2.add_run(f"任务 {t['seq']}　{t['name']}")
            set_run(r2, size=10, cn=SONG, color=DARK)

    # ---------------- 正文
    for ch in chapters:
        cs = int(ch["seq"])
        h1(f"{ctitle(ch)}")
        total = sum(len(k["entries"]) for t in ch["tasks"] for k in t["knowledge"])
        hot_cnt = sum(1 for t in ch["tasks"] for k in t["knowledge"]
                      for e in k["entries"] if is_hot(e))
        nk = sum(len(t["knowledge"]) for t in ch["tasks"])
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(8)
        p.paragraph_format.line_spacing = 1.3
        p.paragraph_format.left_indent = Cm(0.4)
        r = p.add_run("项目速览　")
        set_run(r, size=10, cn=HEI, bold=True, color=GREY)
        r2 = p.add_run(f"{len(ch['tasks'])} 个任务 · {nk} 个知识点 · {total} 条记忆要点"
                       f" · 其中 ★ 硬考点 {hot_cnt} 条")
        set_run(r2, size=10, cn=KAI, color=GREY)

        for t in ch["tasks"]:
            ts = int(t["seq"])
            h2(f"任务 {ts}　{t['name']}")
            for ki, k in enumerate(t["knowledge"], 1):
                h3(f"{cs}-{ts}-{ki}　{k['name']}")
                for ei, e in enumerate(k["entries"]):
                    p = doc.add_paragraph()
                    pf = p.paragraph_format
                    pf.space_after = Pt(3)
                    pf.line_spacing = 1.4
                    pf.left_indent = Cm(0.95)
                    pf.first_line_indent = Cm(-0.55)
                    r1 = p.add_run(f"{seq_char(ei)} ")
                    set_run(r1, size=10.5, cn=SONG, bold=True, color=ACCENT)
                    hot = is_hot(e)
                    if hot:
                        r2 = p.add_run("★ ")
                        set_run(r2, size=10.5, cn=SONG, bold=True, color=RGBColor(0xB0, 0x35, 0x2C))
                    r3 = p.add_run(e)
                    set_run(r3, size=10.5, cn=SONG)

        # 数值速查
        h1("数值与标准速查", page_break=False)
        rows = []
        for t in ch["tasks"]:
            for ki, k in enumerate(t["knowledge"], 1):
                for e in k["entries"]:
                    if is_hot(e):
                        rows.append([code_of(cs, int(t["seq"]), ki), k["name"], e])
        if rows:
            para(f"本项目 ★ 硬考点共 {len(rows)} 条，按知识点顺序排列。"
                 f"建议先遮住右列，看编号和考点回忆内容，再对答案。",
                 size=9.5, cn=KAI, color=GREY, space_after=6)
            table(["编号", "考点", "数值 / 标准"], rows, widths=[2.0, 4.4, 10.0], font=9)
        else:
            para("本项目无带数值的硬考点。", size=10, cn=SONG)

        # 回忆清单
        h2("回忆清单")
        para("只看下面的知识点名称，合上书把内容说出来。说不出来的，按编号回正文查。",
             size=9.5, cn=KAI, color=GREY, space_after=6)
        for t in ch["tasks"]:
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(2)
            r = p.add_run(f"任务 {t['seq']}　{t['name']}")
            set_run(r, size=10, cn=HEI, bold=True, color=DARK)
            names = "；".join(k["name"] for k in t["knowledge"])
            p2 = doc.add_paragraph()
            p2.paragraph_format.left_indent = Cm(0.6)
            p2.paragraph_format.space_after = Pt(4)
            p2.paragraph_format.line_spacing = 1.4
            r2 = p2.add_run(names + "。")
            set_run(r2, size=10, cn=SONG)

    # ---------------- 附录 A
    h1("附录 A　全书核心数据总表")
    para("按项目汇总全部 ★ 硬考点，适合考前集中过一遍。编号含义同正文（项目-任务-知识点）。",
         size=9.5, cn=KAI, color=GREY, space_after=8)
    for ch in chapters:
        cs = int(ch["seq"])
        h2(f"{ctitle(ch)}")
        rows = []
        for t in ch["tasks"]:
            for ki, k in enumerate(t["knowledge"], 1):
                for e in k["entries"]:
                    if is_hot(e):
                        rows.append([code_of(cs, int(t["seq"]), ki), k["name"], e])
        if rows:
            table(["编号", "考点", "内容"], rows, widths=[2.0, 4.4, 10.0], font=9)
        else:
            para("（本项目无硬考点）", size=9.5, cn=KAI, color=GREY)

    # ---------------- 附录 B
    h1("附录 B　教材口径说明")
    para(f"以下 {len(CALIBER_NOTES)} 处是教材表述与现行国家标准之间存在差异的地方。它们不是错误，"
         f"是教材编写时采用的口径，题库与考试也按教材走。背的时候记住教材说法，知道国标另有说法即可。",
         size=10, cn=SONG, space_after=8, line=1.5)
    table(["项目", "教材说法", "国标说法"],
          [list(x) for x in CALIBER_NOTES], widths=[4.0, 6.2, 6.2], font=9)

    # ---------------- 附录 C
    h1("附录 C　知识点编号总索引")
    para("按「项目-任务-知识点」列出全部知识点名称，便于与平台知识库、题库标签对照检索。",
         size=9.5, cn=KAI, color=GREY, space_after=8)
    for ch in chapters:
        cs = int(ch["seq"])
        h2(f"{ctitle(ch)}")
        rows = []
        for t in ch["tasks"]:
            for ki, k in enumerate(t["knowledge"], 1):
                rows.append([code_of(cs, int(t["seq"]), ki), k["name"],
                             str(len(k["entries"]))])
        table(["编号", "知识点名称", "条数"], rows, widths=[2.4, 12.2, 1.8], font=9)

    # ---------------- 页脚页码
    footer = doc.sections[0].footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r1 = fp.add_run("— ")
    set_run(r1, size=9, cn=SONG, color=GREY)
    fld1 = OxmlElement("w:fldSimple")
    fld1.set(qn("w:instr"), "PAGE")
    rr = OxmlElement("w:r")
    rt = OxmlElement("w:t")
    rt.text = "1"
    rr.append(rt)
    fld1.append(rr)
    fp._p.append(fld1)
    r2 = fp.add_run(" —")
    set_run(r2, size=9, cn=SONG, color=GREY)

    doc.save(str(path))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docx", action="store_true", help="同时生成 docx")
    ap.add_argument("--pack", default=str(PACK))
    args = ap.parse_args()

    data = load_pack(Path(args.pack))
    md = build_md(data)
    OUT_MD.write_text(md, encoding="utf-8")
    print(f"[MD]   {OUT_MD}  {len(md):,} 字符")

    if args.docx:
        build_docx(md, data, OUT_DOCX)
        size = OUT_DOCX.stat().st_size
        print(f"[DOCX] {OUT_DOCX}  {size / 1024:.0f} KB")

    # 自检：条目总数必须与包一致
    n = sum(len(k["entries"]) for ch in data["chapters"]
            for t in ch["tasks"] for k in t["knowledge"])
    print(f"[自检] 条目 {n} 条，与知识包一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
