"""导入流水线：上传 → 切题 → 逐题校对 → 入库。

## 与「AI 生题」的分工

本模块**不生成题目**。它只做三件事：把文件读成文字、把文字切成题、
把老师确认过的题写进题库。生成的活儿在 `apps/ai/`，本模块最多调它补解析。

## 三条硬规则（对应需求方确认的口径）

1. **只入库到题库**：不生成试卷草稿。老师导完再去组卷。
2. **必须逐题确认**：`PENDING` 的题**不入库**。`apply_batch` 只处理
   `CONFIRMED` / `EDITED`，其余原样留在批次里。
3. **重复跳过并列出**：`create_question(check_duplicate=True)` 抛
   `QUESTION_DUPLICATE` 时记一条 skipped，不让整批失败。

## 为什么任务（task）要在导入时指定

`task` 是**组卷取数的最小粒度**（`usable_for_paper` 按任务+知识点筛）。
导入的题若没有 `task`，进题库后再也抽不到 —— 那是静默失效，比报错更糟。
所以批次必须带 `task_id`，且挂的知识点必须属于这个任务。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Iterable

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import AuditService
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.ingest.extract import OCR_DPI, ExtractError, extract_lines
from apps.ingest.models import (
    PURPOSE_BANK,
    PURPOSE_MANUAL,
    IngestBatch,
    IngestBatchStatus,
    IngestItem,
    IngestItemStatus,
    IngestPage,
)
from apps.ingest.pages import lines_per_page
from apps.ingest.quality import top_level_issues
from apps.ingest.segmenter import (
    S_VISION,
    assign_group_titles,
    scan_group_spans,
    segment_questions,
)

logger = logging.getLogger(__name__)

#: 选择题答案里认可的字母
_LETTERS = "ABCDEFGH"

#: 卷头/考试说明的判据。
#:
#: ★★ 真文件实测（2026-10-17 `试卷.pdf`）：`本次考试时间：60 分钟`、
#:   `满分 100 分`、`班级`、`姓名` 这些**不是题目**，但切题层会把它们
#:   当成「没有选项、没有答案的题」收进来 —— 老师在审核页看到两道假题，
#:   还得手动丢弃。这里在归一阶段就剔掉，并记进 `parse_log` 便于解释。
_META_RE = re.compile(
    r"(考试时间|答题时间|满分|总分|班级|姓名|学号|座位号|得分|"
    r"注意事项|考试须知|答题前|装订线|密封线)")
#: 判为卷头的题干上限（真题目很少这么短；超过它宁可留下让人工判断）
_META_MAX_CHARS = 60

#: 页眉/页脚的「第 N 页」与「共 M 页」。
#:
#: ★★ 为什么要单独认这一对（2026-11-02 · 2688 实测）：
#:   卷脚印的是 `机械类试题卷 第9页(共10页)`，它没有题号、也不是卷头说明，
#:   切题层于是把它并进**上一题的题干**：第 40 题的题干尾巴变成
#:   「…要求最高之处为 32H8 的内孔表面。(  ) 机械类试题卷 第9页(共10页)
#:   机械类试题卷 第10页(共10页)」。
#:   ★ 题干是命题规范的 ground truth，多一行就是脏数据 —— 与 V-79
#:     （整题框选把选项行带进题干）是同一类错误。
#:   ★ 判据不写卷名（「机械类试题卷」只在这一份卷子上有）：
#:     「第 N 页」+「共 M 页」同时出现就够。两页合印时左右半页各印一条，
#:     所以也**不能**只认页面底部那一条。
_PAGE_NO_RE = re.compile(r"第\s*\d{1,3}\s*页")
_PAGE_TOT_RE = re.compile(r"共\s*\d{1,3}\s*页")
#: 只有页码、没有「共 M 页」时，必须贴着页边才算页眉页脚。
#: （正文里也会写「第 3 页的图」，那种不能删。）
_PAGE_EDGE_RATIO = 0.06


def _is_page_furniture(line: str, bbox: Any, page_h: float | None) -> bool:
    """这一行是页眉/页脚吗（页码行）？"""
    t = (line or "").strip()
    if not t or not _PAGE_NO_RE.search(t):
        return False
    if _PAGE_TOT_RE.search(t):
        # 「第 9 页(共 10 页)」—— 页码 + 总页数，本身就是页脚的特征
        return True
    if not page_h or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return False
    try:
        y0, y1 = float(bbox[1]), float(bbox[3])
    except (TypeError, ValueError):
        return False
    return y0 >= float(page_h) * (1.0 - _PAGE_EDGE_RATIO) \
        or y1 <= float(page_h) * _PAGE_EDGE_RATIO


#: 「只有题号、没有题干」的行：`38.` / `39、`。
#:
#: ★★ 为什么不合并就会被整题吞掉（2026-11-02 · 2688 实测）：
#:   卷面上 `38.` 与 `32H8表示公称尺寸为32mm…` 被抽成**两行**
#:   （题号后有个大空格，PDF 文本层在空格处断行）。切题正则要求
#:   「题号 + 内容」同一行，于是 38 题整题消失 —— 它的题干与 `(  )`
#:   全部并进第 37 题，第 37 题因此有两个答案括号。
#:   ★ 合并方向：内容并到**题号那一行**，不是反过来。题号行的 y
#:     才是这道题的真实起点，配图归属靠它算「图在题上方还是下方」。
_BARE_SEQ_RE = re.compile(r"^\s*\d{1,2}\s*[.、．]\s*$")


def _merge_bare_seq_lines(lines: list[str]) -> list[str]:
    """把「只有题号的行」与紧随其后的内容行合并（返回同长度新列表）。

    ★ 返回**同长度**列表：被并掉的那一行置空串，而不是删除。
      行号是配图归属（`figures[].line`）、图注、选项字母的公共坐标系，
      删除会让这些记录整体错位 —— 那类错位不报错，只让图挂错题。
    ★ 空行切题层会跳过（`segmenter` 与 `_extract_group_blocks` 都有
      `if not line: continue`），所以置空是安全的。
    """
    out = list(lines)
    for i in range(len(out) - 1):
        if not _BARE_SEQ_RE.match(out[i] or ""):
            continue
        nxt = (out[i + 1] or "").strip()
        if not nxt or _BARE_SEQ_RE.match(nxt):
            continue
        out[i] = "%s %s" % (out[i].strip(), nxt)
        out[i + 1] = ""
    return out


def _prepare_lines(
    all_lines: list[str],
    page_of: list[int],
    line_y: list[float] | None,
    line_bboxes: list[list[float]] | None,
    page_heights: dict[int, float] | None,
    tables: list[dict[str, Any]] | None = None,
) -> list[str]:
    """切题前的行预处理：清页眉页脚 + 清表格数据 + 合并只有题号的行。

    ★ 只做「能把一行判定为**不是题**（或不是完整的题的起点）」的三件事，
      三件都保持行数不变，因此不需要重排 `page_of` / `line_y` / bbox。

    ★★ 表格数据必须在这里清掉（2026-11-02 · 2688 实测）：
      附表 1/2/3 是矢量画的表，表里的每个单元格都是**独立的文本行**
      且没有题号，切题层按「无题号行并入上一题」把它们全部写进第 35 题
      的题干：`…32.617mm。(  ) 附表1 梯形螺纹基本尺寸数值表 (摘自GB/T5796.
      3 2005) mm 公称直径 螺距 中径 36 3 34.500 6 33.000 …`。
      题干是命题规范的 ground truth，几十行表格数据挂上去等于这道题废了。
      ★ 表格本身**不丢**：`_pdf_tables()` 已把每张表渲染成图挂到题上
        （`images[].kind == "TABLE"`），老师看到的是「题干 + 附表附图」。
    """
    y_arr = line_y or []
    bb_arr = line_bboxes or []
    heights = page_heights or {}
    table_boxes: list[tuple[int, list[float]]] = []
    for t in tables or []:
        box = t.get("text_bbox") or t.get("bbox")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            table_boxes.append((int(t.get("page") or 0),
                                [float(v) for v in box]))
    out: list[str] = []
    for i, line in enumerate(all_lines):
        page = page_of[i] if i < len(page_of) else 1
        bbox = bb_arr[i] if i < len(bb_arr) else None
        if _is_page_furniture(line, bbox, heights.get(page)):
            out.append("")
            continue
        if _in_table(page, bbox, table_boxes):
            out.append("")
            continue
        out.append(line)
    return _merge_bare_seq_lines(out)


def _in_table(page: int, bbox: Any,
              boxes: list[tuple[int, list[float]]]) -> bool:
    """这一行是不是表格里的单元格数据（用**中心点**判，容 2pt）。"""
    if not boxes or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return False
    try:
        cx = (float(bbox[0]) + float(bbox[2])) / 2.0
        cy = (float(bbox[1]) + float(bbox[3])) / 2.0
    except (TypeError, ValueError):
        return False
    for p, box in boxes:
        if p and p != page:
            continue
        if (box[0] - 2 <= cx <= box[2] + 2
                and box[1] - 2 <= cy <= box[3] + 2):
            return True
    return False


#: 共用先决条件的声明句：`识读轴承座零件图，分析并判断第 36 题～40 题。`
#:
#: ★★ 为什么必须单独摘出来（2026-11-02 · 2688 实测）：
#:   这句话印在第 35 题之后、第 36 题之前，没有题号。切题层按
#:   「无题号行并入上一题」把它写进了**第 35 题的题干尾巴** ——
#:   于是第 35 题（一道螺纹公差判断题）的题干里出现了「识读轴承座零件图」，
#:   而那张图是 36~40 题共用的。题干是命题规范的 ground truth，
#:   这句话挂在错题上等于把两题的解题依据弄混了，且**不报任何错**。
#:   ★ 判据用「第 N 题~M 题」这个**卷面范围声明**，不是「识读」二字：
#:     有的卷子写「根据下图回答第 3~5 题」，也有的写「阅读下列材料，
#:     完成第 12 题至第 15 题」。范围声明才是「共用」的硬证据。
_MATERIAL_DECL_RE = re.compile(
    r"(?:识读|识图|读图|阅读|参见|根据|完成|回答|分析|判断)"
    r"[^。；;]{0,60}?"
    r"第\s*(\d{1,2})\s*题\s*[～~\-—－至到]\s*(\d{1,2})\s*题"
    r"[^。；;]{0,20}[。；;]",
    re.S,
)


def _split_shared_material(raw_items: list[dict[str, Any]]) -> int:
    """把「共用先决条件」那句从题干摘成独立的材料头。返回摘出的条数。

    ★ 落成 `kind=group`：题数统计本来就不数 group（`_expected_items`
      只数题），所以新增它不会改变「本批应有几题」。
    ★★ `y0` 一律置 `None`：本项只承载文字说明，**不参与配图归属**。
      给了 y0 就会把 36~40 共用的那张零件图吸到自己名下 ——
      人工判定那张图属第 36 题（见 `case_2688.json` 的 `p4#36`），
      而 `_assign_figure_ranges` 对 `y0 is None` 的项直接跳过。
    """
    added = 0
    for pos, it in enumerate(list(raw_items)):
        if it.get("kind") != "single":
            continue
        stem = it.get("stem_text") or ""
        m = _MATERIAL_DECL_RE.search(stem)
        if not m:
            continue
        try:
            lo, hi = int(m.group(1)), int(m.group(2))
        except (TypeError, ValueError):
            continue
        if hi < lo:
            lo, hi = hi, lo
        decl = m.group(0).strip()
        # ★ 只剩这句没有别的内容时不动它：那说明整题就是这条声明，
        #   摘走会让这道题变成空题干（入库直接失败）。
        rest = (stem[: m.start()] + stem[m.end():]).strip()
        if not rest:
            continue
        # ★ 按**位置**改（dict 用 list.index 会做值比较，可能命中另一条同值项）
        raw_items[pos] = {**it, "stem_text": rest}
        header = normalize_item({
            "seq": 0, "stem_text": decl, "options": [],
            "answer": None, "explanation": "",
            "group_title": it.get("group_title") or "",
            "warnings": [], "page": it.get("page"),
            "source_line": it.get("line_end"),
            "line_end": it.get("line_end"),
            # ★ 不参与全局题号：它的卷面上只有「第 36~40 题」这个范围，
            #   自己没有题号。填 35 会与真第 35 题重号（见 `printed_seq` 的用法）。
            "printed_seq": None,
            # ★★ 关键：不给 y0/bbox，见 docstring。
            "y0": None, "bbox": None,
        })
        header.update({
            "kind": "group", "group_no": 0, "qtype": "",
            "group_kind": "MATERIAL",
            "material_range": [lo, hi],
            # ★ 材料头是「一句话说明」，不是题目：把 PDF 断行并成一行再展示。
            #   不并的话卡片上会出现
            #   `识读轴承座零件图 / ,分析并判断第 / 36题 / ~ / 40题 / 。` 六行。
            "stem_text": re.sub(r"\s*\n\s*", "", decl),
            # ★ 组头没有答案，也不该被要求补答案：`normalize_item` 会给
            #   空答案的项统一加 `ANSWER_MISSING`，那对材料头是纯噪音。
            "warnings": [
                w for w in (header.get("warnings") or [])
                if not w.startswith("ANSWER_MISSING")
            ] + ["SHARED_MATERIAL: 第 %d~%d 题共用先决条件，请确认配图归属"
                 % (lo, hi)],
        })
        raw_items.append(header)
        added += 1
    return added


def _is_meta_item(it: dict[str, Any]) -> bool:
    """这条「题」其实是卷头/考试说明？"""
    stem = (it.get("stem_text") or "").strip()
    if not stem:
        return True
    if it.get("options") or it.get("answer"):
        return False
    if len(stem) > _META_MAX_CHARS:
        return False
    # 有填空位/问号的，可能是真题（如「本次考试时间____分钟」）
    if re.search(r"[_＿]{3,}|[?？]", stem):
        return False
    return bool(_META_RE.search(stem))

#: 判断题的「对/错」写法（识别端与导入端共用一套口径）
_TRUE_WORDS = {"对", "正确", "√", "✓", "t", "true", "是", "y", "yes"}
_FALSE_WORDS = {"错", "错误", "×", "x", "✗", "f", "false", "否", "n", "no"}

#: 答案**是一段文字**（没有可机判的标准答案）的题型。
#:
#: ★ 全仓唯一一份：`_parse_answer()` 用它决定答案存 `{"text": …}`，
#:   `ai_rewrite.optimize_item()` 用它决定「这一段的答案不许 AI 生成」。
#:   两处各写一份元组，就会出现「AI 生成了答案、落库时按文字答案存」这种
#:   看起来正常、实际把一段 AI 文本变成了标准答案的组合 —— 而界面上
#:   看不出它是生成的（2026-11-10 · 5.3）。
TEXT_ANSWER_QTYPES: frozenset[str] = frozenset({
    "ANALYSIS", "CALCULATION", "SHORT_ANSWER", "DRAWING", "ESSAY", "PROOF",
})

#: **只用于题型推断**的严格对错词表：去掉 `t/f/y/n/x` 这些 ASCII 单字母。
#:
#: ★★ 为什么不能直接用 `_TRUE_WORDS` 判题型（2026-11-01 实测踩到）：
#:   填空题的答案经常就是 `x` / `n` / `f` 这种**变量名**，
#:   而 `_FALSE_WORDS` 里恰好有 `x`、`n`、`f`（它们是 ×/否/no 的别名）。
#:   于是「二、填空题」下一道答案为 `x` 的题被判成判断题，
#:   然后 `_parse_answer('TRUE_FALSE','x')` 返回 `{"value": False}` ——
#:   **不报错，答案却是错的**。这比报错危险得多。
#:   `_parse_answer` 仍然认这些别名（那里题型已经定了，是互转，不是推断）。
_BOOL_STRICT = {"对", "正确", "√", "✓", "错", "错误", "×", "✗"}

#: 歧义别名：既是判断题答案（×/否/是），又是填空题里的变量名。
#:
#: ★ 2026-11-02（G1）：题型推断已改用 `_BOOL_STRICT`（更严），本表不再是
#:   判据的一部分，只留作 `_parse_answer` 侧的口径说明 —— 那里题型已经定了，
#:   是**互转**而不是**推断**，所以认全别名是对的，别顺手删。
_AMBIGUOUS_BOOL_ALIASES = {"x", "n", "y"}

#: 视觉切题模型可能在 `type` 里给英文题型码（schema 里是自由字符串，
#: 模型也可能回中文「判断题」）。这一张表把它们对齐到库里的枚举。
_QTYPE_CODES = frozenset({
    "SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE", "FILL_BLANK",
    "ANALYSIS", "CALCULATION", "SHORT_ANSWER", "DRAWING", "ESSAY", "PROOF",
})

#: 判断题的「两选项就是 对/错」形态（判据 G1-7）。
_JUDGE_OPTION_TEXTS = frozenset({
    "对", "正确", "√", "✓", "是", "错", "错误", "×", "✗", "否",
})


# ══════════════════════════════════════════════════════════════
#  题目结构归一
# ══════════════════════════════════════════════════════════════


#: 选项标记：`A.` / `A．` / `A、` / `A,`（★ 全角半角都要认）
_OPT_MARK = re.compile(r"(?<![0-9A-Za-z])([A-Ha-h])\s*[.．、,]\s*")


def _resplit_options(
    options: list[dict[str, str]],
) -> list[dict[str, str]]:
    """把「挤在一行里的多个选项」拆开。

    ★★ 为什么会挤在一起：切题层按行匹配选项，而**扫描件 OCR 与部分 PDF**
      会把 `A.加大主动力    B.加大阻力  C.减小阻力  D.多组机构错位排列`
      识别成**一行**（它们的几何位置在同一行）。切题层只取到
      `A` 一个选项、内容里带着后面三个 —— 结果是「1 个选项的选择题」，
      入库必然失败，而老师在页面上看到的是「选项框里塞了四行字」。

    ★ 判据：某选项的 content 里还出现 `B.`/`C.` 这类**严格递增**的标记。
      只认「下一个期望字母」，避免把内容里的 `A` 级钢、`B.` 引用切断。
    """
    if not options:
        return options
    joined: list[tuple[str, str]] = []
    for o in options:
        label = str(o.get("label") or "").strip().upper()
        text = str(o.get("content_text") or o.get("content") or "")
        if label and text:
            joined.append((label, text))
    if not joined:
        return options

    # ★★ 逐个选项处理，而不是只看第一个：
    #   实测 `A`、`B` 是独立行、而 `C` 的内容里藏着 `D.`（教材里 D 被挤进 C 行）。
    #   只看第一个选项的写法会漏掉这种情况（4 个变 3 个）。
    out: list[dict[str, str]] = []
    queue: list[tuple[str, str]] = list(joined)
    while queue:
        label, text = queue.pop(0)
        pending = text
        expected = chr(ord(label) + 1) if len(label) == 1 and label < "H" else ""
        hit = None
        if expected:
            # ★★ 这里**不能**要求「标记前不是字母」。
            #   OCR 会把选项之间的空格吃掉，得到 `A.HBWB.HRCC.HVD.HB`
            #   —— 标记 `B` 前面紧挨着的是内容最后一个字母 `W`，
            #   带 lookbehind 就永远切不开（实测 2026-10-17）。
            #   只认「下一个期望字母」，误切风险由「严格递增」兜住。
            #
            # ★ 同时认**全角字母**：教材排版里 `Ｄ.`（U+FF24）很常见。
            fw = chr(ord(expected) + 0xFEE0)
            hit = re.search(
                rf"[{re.escape(expected)}{re.escape(fw)}]\s*[.．、,]\s*",
                pending)
        if hit is None:
            out.append({"label": label, "content_text": pending.strip()})
            continue
        out.append({"label": label,
                    "content_text": pending[:hit.start()].strip()})
        # 剩下的内容里可能还有下一个标记（E、F…），放回队列继续拆
        queue.insert(0, (expected, pending[hit.end():]))

    # 去重（同一个 label 只保留第一次出现的），并丢掉空内容
    seen: set[str] = set()
    clean: list[dict[str, str]] = []
    for o in out:
        if o["label"] in seen or not o["content_text"]:
            continue
        seen.add(o["label"])
        clean.append(o)
    return clean


def _options_from_item(raw: dict[str, Any]) -> list[dict[str, str]]:
    """切题层的选项是 `{label, content}`；题型层要 `{label, content_text}`。

    ★★ C2（2026-11-01）：`_resplit_options` 会丢掉「内容为空」的选项
      （它对「合并成一行的 A.xx B.yy」很有效，但对**字母单独一行**
      的形态是错的）。丢掉的后果是「四个选项变三个」+ 题型被判错。
      所以这里把它补回来：源里有这个字母、拆完却没有 → 补成空内容占位，
      由 `OPTION_CONTENT_MISSING_<label>` 告警提醒老师填。
    """
    src: list[dict[str, str]] = []
    for o in raw.get("options") or []:
        label = str(o.get("label") or "").strip().upper()
        text = str(o.get("content_text") or o.get("content") or "").strip()
        if label:
            src.append({"label": label, "content_text": text})
    out = _resplit_options(src)
    got = {o["label"] for o in out}
    for o in src:
        if o["label"] not in got:
            out.append({"label": o["label"], "content_text": ""})
            got.add(o["label"])
    # 按字母序还原卷面顺序（`A、C、D` 后面补回 `B` 时要落在中间）
    out.sort(key=lambda o: o["label"])
    return out


def _resolve_type_hint(hint: str) -> str:
    """把「模型给的题型」归一成库里枚举；认不出返回空串。

    ★ 视觉切题的 schema 里 `type` 是**自由字符串**（没有 enum 约束），
      同一张卷子可能这次回 `TRUE_FALSE`、下次回「判断题」。两条都要认。
    ★ 认不出就返回空串，**不许猜成单选** —— 猜错的代价是答案解析失败。
    """
    h = (hint or "").strip()
    if not h:
        return ""
    up = h.upper().replace("-", "_").replace(" ", "_")
    if up in _QTYPE_CODES:
        return up
    from apps.ingest.patterns import infer_section_type

    return infer_section_type(h) or ""


#: 「有作图要求就细分成 DRAWING」的**来源题型**（2026-11-05 · 第六轮第 5 项）。
#:
#: ★ 只收 ANALYSIS 与 CALCULATION：这两个是混合标题
#:   （「三、分析、作图、计算题」）实际会落到的类型。
#:   SHORT_ANSWER / ESSAY / PROOF 不参与 —— 题干里出现「画出…视图」
#:   多半只是要求补一张示意图，改判作图题会把简答题的判分口径带跑。
_DRAWING_REFINABLE: frozenset[str] = frozenset({"ANALYSIS", "CALCULATION"})

#: 题干里的**计算要求**。与 `has_drawing_signal()` 同时成立时，
#: 保持标题口径（这类题的落点是算，画图只是过程），并出告警。
_CALC_SIGNAL = re.compile(r"(计算|求|校核|验算|确定.{0,6}(尺寸|参数|大小)|试算)")


def _draw_evidence(norm_stem: str) -> str:
    """把命中的作图片段截出来当证据（告警里要能看出"凭什么"）。"""
    from apps.ingest.patterns import DRAW_PATTERN

    m = DRAW_PATTERN.search(norm_stem)
    return m.group(0)[:24] if m else "作图要求"


def _infer_qtype(stem: str, options: list[dict[str, str]], answer: str,
                 group_title: str, type_hint: str = "") -> tuple[str, str]:
    """推断题型。返回 `(type, 推断理由)`；理由会写进告警。

    ★★ 判定顺序（2026-11-01 重写，D 组的 C1）：**大题标题优先于选项数**。

      卷面常识：一个大题标题下面的题都属于那个题型。以前这里是「选项数
      ≥3 就判单选」先行，于是
        · `三、分析题` 段里带小问选项的题 → 被判成单选（选项多就赢）
        · 选择题里 OCR 漏掉 A 行 → 选项数不足 → 掉进填空/兜底
      两种表现完全不同，根因却是同一条：**没让标题说话**。

      新顺序：
        1. 标题命中**主观题**（分析/计算/简答/作图/论述/证明）→ 直接采纳，
           选项数不参与（主观题偶尔给一组共用选项，那不是选择题）。
        2. 标题命中**判断题** → 采纳；判断题卷面上常常没有选项行。
           但选项行 ≥3 时要告警（`OPTIONS_IN_JUDGE_SECTION`）——
           OCR 把下一题的行并进来是常事，题型没错但这份选项是脏的。
        3. 标题命中**选择题/多选题/填空题** → 采纳为基线，再用**答案形态**
           细化（答案给了 2 个以上字母 → 多选；一个 → 单选）。
           ★ 缺选项**只告警不改题型**，见 `normalize_item` 的 `OPTIONS_MISSING`。
        4. 标题为空/未命中 → 才允许按选项数兜底（保持旧口径）。

    ★ 唯一的例外（也是实测逼出来的）：标题说「选择题」但**一个选项都没有、
      答案却是「对/错」** —— 那几乎一定是切题把判断题并进了选择题段。
      这时按判断题处理并告警，否则 `_parse_answer` 会把「对」解析成
      `ANSWER_UNPARSED`，老师看到的是「答案无法识别」而不是「题型可能错了」。

    ★★ 2026-11-02（G1）三处收紧，都是「不报错的错」：
      · `type_hint`：视觉切题（Level 3）不产 `group_title`，模型给的 `type`
        以前被 `normalize_item` **整个丢掉**。现在作为标题的备用信号。
      · 无标题兜底：判据全不命中时**改判 ANALYSIS 并出告警**，不再猜单选。
        猜单选的代价是入库 `ANSWER_UNPARSED`，猜分析题至少能入库。
      · `____` 判据提到答案形态**之前**：填空题答案是 `t` / `是` 时，
        以前会被判成判断题，然后 `_parse_answer('TRUE_FALSE','t')` 返回
        `True` —— 一道填空题的答案变成「正确」。
    """
    from apps.ingest.patterns import (
        SUBJECTIVE_TYPES,
        has_drawing_signal,
        infer_section_type,
        normalize_text,
    )

    section_type = infer_section_type(group_title or "") or ""
    if not section_type and type_hint:
        section_type = _resolve_type_hint(type_hint)
    # ★ 2026-11-05：题干只归一一次，后面「是不是作图题」「有没有算」都用它，
    #   免得两条判据各自 normalize 出不同结果（全角/空白处理差一个字就翻判）。
    norm_stem = normalize_text(stem or "")
    has_drawing = has_drawing_signal(norm_stem)
    a = (answer or "").strip().lower()
    #: 题型推断用的严格对错判据（见 `_BOOL_STRICT` 的说明）
    bool_shape = a in _BOOL_STRICT
    # ★ P1：标题可能命中的是复合词（「是非选择题」），此时 section_type 已经
    #   是 TRUE_FALSE；这里再叠一层「标题里出现过判断类词」的兜底，
    #   保证 `in_judge_section` 与 section_type 同源、不会两边打架。
    in_judge_section = (section_type == "TRUE_FALSE"
                        or "判断" in (group_title or "")
                        or "是非" in (group_title or ""))
    n_opt = len(options)
    # 答案里给了几个不同字母（多选的判据；`A、A` 这种抄写错误只算一个）
    letters = {c for c in (answer or "").upper() if c in _LETTERS}
    # 两个选项且内容就是「对/错」——这是判断题的卷面形态之一
    opt_texts = {(o.get("content_text") or o.get("content") or "").strip()
                 for o in options}
    two_options_bool = (n_opt == 2 and bool(opt_texts)
                        and opt_texts <= _JUDGE_OPTION_TEXTS)

    # ── 1) 标题：主观题 ──
    #
    # ★★ 2026-11-05（第六轮第 5 项）：主观题内部**再用题干细分一次**。
    #   以前这里 `return section_type` 一走了之，题干完全不参与。
    #   「三、分析、作图、计算题」这种混合标题只命中「分析」，
    #   于是「完成全剖左视图」「补画左视图」全被判成分析题/计算题 ——
    #   题面白纸黑字写着要画图，题型却是别的，而代码里没有任何一处告警。
    #
    # ★ 为什么不是「有作图信号就一律改 DRAWING」：
    #   「画出受力图，并计算 A、B 处的支反力」是真实卷面写法。
    #   这类题的落点是**算**，画图只是过程，判成作图题会让判分口径跑偏。
    #   所以：题干要求画图 **且** 没要求算 → DRAWING；两样都有 → 保持标题口径。
    #   ★ 两样都有时不静默：下面出 `DRAWING_SIGNAL_IGNORED` 告警，
    #     让老师能看见「这题被判成计算题，但题面也要画图」。
    if section_type in SUBJECTIVE_TYPES:
        # 备选答案不定项选择题保护（如财会「四、业务分析题…在每小题列出的四个备选答案中，可能有一个或多个…」）
        if section_type in ("ANALYSIS", "CALCULATION") and n_opt >= 3:
            gt_txt = group_title or ""
            is_choice_note = bool(re.search(r"备选答案|错涂|多涂|少涂|不定项", gt_txt))
            if is_choice_note or type_hint in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
                if (
                    re.search(r"一个或多个|至少有两个|多涂|少涂|不定项", gt_txt)
                    or type_hint == "MULTIPLE_CHOICE"
                    or len(letters) >= 2
                ):
                    return "MULTIPLE_CHOICE", ""
                return "SINGLE_CHOICE", ""
        if has_drawing and section_type in _DRAWING_REFINABLE:
            if not _CALC_SIGNAL.search(norm_stem):
                return "DRAWING", (
                    "大题「%s」下，题干要求画图（%s），按作图题处理"
                    % (group_title.strip(), _draw_evidence(norm_stem)))
            return section_type, (
                "大题「%s」下，题干既要求画图又要求计算，按标题题型处理（%s）"
                % (group_title.strip(), _draw_evidence(norm_stem)))
        return section_type, (
            "该题在大题「%s」下，按主观题处理（带 %d 个选项）"
            % (group_title.strip(), n_opt) if n_opt else ""
        )

    # ── 2) 标题：判断题 ──
    if section_type == "TRUE_FALSE":
        # 若携带 3 个以上实质性非「正确/错误」选项且视觉模型明确识别为单/多选，
        # 禁止被跨页继承的「是非选择题」标题强制覆写为判断题
        has_substantive_opts = (
            n_opt >= 3
            and sum(1 for o in options if (o.get("content_text") or o.get("content") or "").strip()) >= 3
            and not (opt_texts <= _JUDGE_OPTION_TEXTS)
        )
        if has_substantive_opts and type_hint in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
            if type_hint == "MULTIPLE_CHOICE" or len(letters) >= 2:
                return "MULTIPLE_CHOICE", "题干带实质选项且识别为多选，保留多选题型"
            return "SINGLE_CHOICE", "题干带实质选项且识别为单选，保留单选题型"
        # ★ 标题赢了也要说一句：判断题段里出现 3 个以上选项行，
        #   多半是 OCR 把下一题的行并进来了。不告警的话老师只看到
        #   「这道判断题下面挂着四个残缺选项」，不知道要不要删。
        if n_opt >= 3:
            return "TRUE_FALSE", (
                "OPTIONS_IN_JUDGE_SECTION|该题在「%s」下，但切出 %d 个选项行"
                % ((group_title or "").strip(), n_opt))
        return "TRUE_FALSE", ""

    # ── 2b) 答案形态盖过标题：`对/错` 只可能是判断题 ──
    #
    # ★★ 这条放在「标题说选择」之前，原因是**数据会被写坏**：
    #   大题标题识别漏掉时，`cur_group` 会停在「一、选择题」，
    #   后面整段判断题都顶着选择题的标题。若让标题赢，
    #   `_parse_answer('SINGLE_CHOICE', '对')` 解析不出字母 →
    #   题目以 `ANSWER_UNPARSED` 落库，老师看到「答案无法识别」，
    #   而真因是题型错了 —— 这就是「不报错的错」。
    #   判断题最多两个选项，所以 `n_opt <= 2` 是安全边界。
    if bool_shape and n_opt <= 2:
        if section_type in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
            return "TRUE_FALSE", (
                "答案是「对/错」，但大题是「%s」，按判断题处理"
                % (group_title or "").strip())
        return "TRUE_FALSE", ""
    # 同上，但答案是「两个选项就是对/错」的形态
    if two_options_bool and section_type in ("", "SINGLE_CHOICE",
                                             "MULTIPLE_CHOICE"):
        if section_type:
            return "TRUE_FALSE", (
                "两个选项就是「对/错」，但大题是「%s」，按判断题处理"
                % (group_title or "").strip())
        return "TRUE_FALSE", ""

    # ── 3) 标题：选择 / 填空 ──
    if section_type == "MULTIPLE_CHOICE":
        return "MULTIPLE_CHOICE", ""
    if section_type == "SINGLE_CHOICE":
        if len(letters) >= 2:
            return "MULTIPLE_CHOICE", (
                f"该题在单选题下，但答案有 {len(letters)} 个字母，按多选")
        return "SINGLE_CHOICE", ""
    if section_type == "FILL_BLANK":
        return "FILL_BLANK", ""

    # ── 4) 标题没说话 → 按选项数兜底（旧口径）──
    if n_opt >= 3:
        # ★ 三个以上选项 + 答案给了多个字母 = 多选。以前这条只在标题命中
        #   「多选题」时才生效，无标题的多选题全被判成单选，入库后
        #   `ANSWER_MULTI` 挂在单选题上（校验会拒）。
        if len(letters) >= 2:
            return "MULTIPLE_CHOICE", (
                f"无大题标题，答案有 {len(letters)} 个字母，按多选")
        return "SINGLE_CHOICE", ""
    if in_judge_section:
        return "TRUE_FALSE", ""
    # ★★ 填空题的空位判据**必须**排在答案形态之前：
    #   「公差值是____ 答案：t」以前会被 `looks_bool`（`t` ∈ `_TRUE_WORDS`）
    #   判成判断题，然后答案被写成 `True` —— 一道填空题的答案变成「正确」。
    if re.search(r"[_＿]{3,}", stem):
        return "FILL_BLANK", ""
    # ★ 只看**严格**对错表（对/正确/√/✓/错/错误/×/✗）。
    #   `t/f/y/n/x/是/否` 全是填空题答案里的常客（变量名、符号），
    #   无标题时不能拿来判题型。宁可显性失败（老师看得见「题型是推断的」），
    #   也不要把填空题的 `x` 静默写成「答案：错误」。
    if bool_shape:
        return "TRUE_FALSE", ""
    if n_opt == 2:
        return "SINGLE_CHOICE", "两个选项但答案不是对/错，按单选处理"
    # ★★ 判据一条都不命中 → **按分析题兜底并告警**（不再猜单选）。
    #   猜单选：`_parse_answer` 拿不到字母 → `ANSWER_UNPARSED` → 入库失败。
    #   猜分析题：文本答案原样收下，至少能入库，老师改题型即可。
    return "ANALYSIS", (
        "TYPE_UNKNOWN_AS_ANALYSIS|没有大题标题、也没有选项/空位/对错信号")



def _retype_sub_questions(item: dict[str, Any]) -> int:
    """整题里的**小问各自**按自身形态定题型。

    ★ 这是原 `kind == "child"` 分支的归处：整题化之后没有 child 了，
      但「小问含 `____` → 填空」「小问答案是对/错 → 判断」这两条判据仍然有效，
      只是作用域从「一条独立题」收窄成「一个小问」。

    ★ 绝不回写父题题型：父题只由大题标题定（`reconcile_section_types` 的
      `kind == "multi"` 分支）。这两个方向混在一处，就会出现「第 (2) 问是
      判断题，整道分析题变成判断题」—— 而卷面大题标题明明写着「分析题」。
    """
    changed = 0
    for sub in item.get("sub_questions") or []:
        if not isinstance(sub, dict):
            continue
        # 带选项的小问由形状决定（选择/判断），不按文本再猜
        if sub.get("options"):
            continue
        stem = str(sub.get("stem_text") or "")
        old = str(sub.get("qtype") or "")
        new = ""
        if re.search(r"[_＿]{3,}", stem):
            new = "FILL_BLANK"
        elif _answer_is_bool_shape(str(sub.get("answer_raw") or "")):
            new = "TRUE_FALSE"
        if not new or new == old:
            continue
        answer, raw, warns = _answer_pair(
            new, str(sub.get("answer_raw") or ""),
            list(sub.get("warnings") or []))
        sub.update({
            "qtype": new,
            "answer": answer or {},
            "answer_raw": raw,
            "warnings": warns,
        })
        changed += 1
    return changed


def reconcile_section_types(raw_items: list[dict[str, Any]]) -> int:
    """按大题标题**重算**题型，并把判据写进 `section_type_basis`。返回改动条数。

    ★★ 为什么需要单独一遍（2026-11-02 · P1）：
      切题的顺序是「先 `normalize_item()` 推断题型 → 再回填大题标题」
      （`assign_group_titles` 在 items 上跑，回填发生在归一**之前**，
      但视觉/题组通道的题是在归一**之后**才成形的）。
      于是标题后到的那一批题**不会重算题型**。批次 2688 的第 41/42 题
      挂着「三、作图、分析、计算题」，题型却是 `CALCULATION` ——
      按标题该是 `ANALYSIS`（画图题归分析题）。表现是「画图题被当计算题」，
      答案解析与组卷侧走错分支，而且**不报错**。

    ★ 只修三类**结构性**冲突，不做全量重判：
      ① 标题说是判断题，当前却是选择题 → 改 TRUE_FALSE（第 31–40 题）；
      ② 标题是主观题型且与当前不一致 → 改成标题给的（第 41/42 题）；
      ③ 题组：组头按 `group_kind`，小题按**自身形态**（`____` → 填空，
         对错答案 → 判断），不继承组头题型（第 44 题）。
      其余一律不动 —— 全量重判会推翻 `_infer_qtype` 里那些
      「答案说对错但标题说选择」的安全阀，那是另一个方向的坑。
    """
    from apps.ingest.patterns import (
        SUBJECTIVE_TYPES,
        has_drawing_signal,
        infer_section_type_detail,
    )

    changed = 0
    for it in raw_items:
        title = str(it.get("group_title") or "")
        detail = infer_section_type_detail(title) if title else None
        kind = str(it.get("kind") or "single")
        old = str(it.get("qtype") or "")
        stem = str(it.get("stem_text") or "")
        basis: dict[str, Any] = {
            "title": title[:60],
            "from": old,
            "kind": kind,
        }
        if detail is not None:
            basis.update({
                "group": detail["group"],
                "keyword": detail["keyword"],
                "hits": [h["keyword"] for h in detail["hits"]],
            })

        new = old
        reason = ""
        if kind == "multi":
            # ── 整题：父题只跟大题类型走，小问各自按自身形态（2026-11-07）──
            #
            # ★★ 这里以前是 `kind == "group"` / `kind == "child"` 两个分支，
            #   而 child 分支会把「答案是 对/错」的小题判成 TRUE_FALSE。
            #   整题化之后父题只有一条，那条规则必须**只作用在小问上**，
            #   否则第 (2) 问是判断题就把整道分析题改成判断题了。
            from apps.common.constants import SUB_QUESTION_HOST_TYPES

            host = str(it.get("group_kind") or "")
            if host not in SUB_QUESTION_HOST_TYPES:
                host = "ANALYSIS"
            new = host
            reason = f"整题按大题类型（{new}），不继承任何一个小问"
            _retype_sub_questions(it)
        elif detail is not None:
            if detail["qtype"] == "TRUE_FALSE" and old in (
                    "SINGLE_CHOICE", "MULTIPLE_CHOICE", ""):
                # ── ① 复合标题：是非选择题 / 判断选择题 ──
                new = "TRUE_FALSE"
                reason = ("大题是「%s」（命中「%s」），按判断题，不按选择题"
                          % (title[:24], detail["keyword"]))
            elif detail["qtype"] in SUBJECTIVE_TYPES and old and old != detail["qtype"]:
                # ── ② 主观题内部品种对齐（作图/画图 → 分析） ──
                #
                # ★★ 2026-11-05（第六轮第 5 项）：这条以前**无条件**采用标题，
                #   于是 `_infer_qtype` 刚按题干判出的 DRAWING 会被这里改回去
                #   —— 只改一处等于没改，而 reason 写得像"标题说了算"，看不出冲突。
                #   现在：题干明确要求画图时保留 DRAWING，并把这件事写进
                #   `section_type_basis.reason`，让「为什么没跟标题」可查。
                if old == "DRAWING" and has_drawing_signal(stem):
                    new = old
                    reason = ("标题「%s」只命中「%s」，但题干要求画图，保留作图题"
                              % (title[:24], detail["keyword"]))
                else:
                    new = detail["qtype"]
                    reason = ("大题是「%s」（命中「%s」），题型由 %s 改为 %s"
                              % (title[:24], detail["keyword"], old, new))

        if new and new != old:
            if kind == "multi":
                # ★ 整题的答案由小问派生（`_sub_answer_of`），这里**不能**
                #   走 `_answer_pair`：那会把 answer 清成 None 并挂一条
                #   「未识别到答案」，而整题的答案本来就不该在这一层。
                it["qtype"] = new
                it["answer"] = {}
                it["answer_raw"] = ""
                it["warnings"] = [
                    w for w in (it.get("warnings") or [])
                    if not w.startswith("ANSWER_MISSING")
                ]
                changed += 1
                basis["to"] = new
                basis["reason"] = reason
                if title:
                    it["section_type_basis"] = basis
                continue
            if new == "TRUE_FALSE":
                from apps.common.constants import canonical_true_false_options

                it["options"] = [
                    {"label": o["label"], "content_text": o["content_text"]}
                    for o in canonical_true_false_options()
                ]
                # 判断题的选项是 A/B 两条，旧的「缺选项」告警要撤掉，
                # 否则校对页会同时显示「按判断处理」与「未识别到选项」。
                it["warnings"] = [
                    w for w in (it.get("warnings") or [])
                    if not w.startswith(("OPTIONS_MISSING", "OPTION_LABEL_GAP",
                                         "OPTION_CONTENT_MISSING"))
                ]
            it["qtype"] = new
            # 答案解析口径跟着题型走：题型改了，旧的 answer JSON 可能不合新口径
            it["answer"], it["answer_raw"], it["warnings"] = _answer_pair(
                new, str(it.get("answer_raw") or ""),
                list(it.get("warnings") or []))
            changed += 1
            basis["to"] = new
            basis["reason"] = reason
        elif new:
            basis["to"] = new
            # ★ 题型**没变**但有一条要留痕的理由（如「标题说是分析题，
            #   题干要求画图，所以保留作图题」）—— 不留痕就等于"没发生过"，
            #   下次有人看到题型和标题不一致，会当成 bug 再来改一遍。
            if reason:
                basis["reason"] = reason
        if title:
            it["section_type_basis"] = basis
    return changed


def _answer_is_bool_shape(raw: str) -> bool:
    """答案是不是「对/错」形态（题组小题判形态用）。"""
    return (raw or "").strip().lower() in _BOOL_STRICT


def _parse_answer(qtype: str, raw_answer: str
                  ) -> tuple[dict[str, Any] | None, list[str]]:
    """把卷面上的答案字符串转成 `answer` JSON。返回 `(answer, warnings)`。"""
    raw = (raw_answer or "").strip()
    if not raw:
        return None, ["ANSWER_MISSING"]

    if qtype in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
        letters = [c.upper() for c in raw if c.upper() in _LETTERS]
        # 去重且保序（`A、A` 这种抄写错误不该变成多选）
        seen: list[str] = []
        for c in letters:
            if c not in seen:
                seen.append(c)
        if not seen:
            return None, ["ANSWER_UNPARSED"]
        if len(seen) == 1:
            return {"value": seen[0]}, []
        return {"value": seen}, ["ANSWER_MULTI"]

    if qtype == "TRUE_FALSE":
        a = raw.lower()
        # ★ 判断题答案在卷面上常见四种写法：对/错、正确/错误、√/×、A/B。
        #   A/B 是题库的规范标签（A=正确/B=错误），必须能互转。
        if a in _TRUE_WORDS or a == "a":
            return {"value": True}, []
        if a in _FALSE_WORDS or a == "b":
            return {"value": False}, []
        return None, ["ANSWER_UNPARSED"]

    # 分析/计算/简答/作图/论述：答案通常是一段文字（含公式/步骤），
    # 不做 split —— 拆开会把「0.02mm」或计算步骤切碎。
    if qtype in TEXT_ANSWER_QTYPES:
        return {"text": raw}, []

    # 填空：一段文本，可能多个空
    parts = [p.strip() for p in re.split(r"[、;；/|]", raw) if p.strip()]
    parts = parts or [raw]
    return ({"blanks": [{"index": i, "accepted": [p]}
                        for i, p in enumerate(parts, 1)]}, [])


def _answer_pair(
    qtype: str, raw_answer: str, warnings: list[str] | None = None
) -> tuple[dict[str, Any] | None, str, list[str]]:
    """把卷面答案重新解析成 `(answer, answer_raw, warnings)`。

    ★ 题组小题/独立计算题在预扫描阶段已经拿到了答案，但题型是后定的
      （ANALYSIS / CALCULATION）。这里按最终题型再解析一次，避免
      「填空的 blanks 结构套到计算题上」。
    """
    raw = str(raw_answer or "").strip()
    ans, warns = _parse_answer(qtype, raw)
    merged = list(dict.fromkeys(list(warnings or []) + list(warns or [])))
    return ans, raw, merged


def _append_type_warning(warnings: list[str], why: str) -> None:
    """把 `_infer_qtype` 的推断理由写进告警。

    `why` 有两种形态：
      · `人话`      → 记 `TYPE_INFERRED: ...`（题型是推断的，请核对）
      · `CODE|人话` → 记 `CODE: 人话`（这一条有自己的告警码与文案）

    ★ 为什么要有第二种：`TYPE_INFERRED` 的文案是「题型是推断的，请核对」，
      而「判断题段里切出 4 个选项行」「题型判不出来已按分析题处理」
      是**不同的处置**，压成同一句话老师就只看得到「请核对」，
      不知道该核对什么（前端 `ingestWarnings.ts` 是按 code 查文案的）。
    """
    if not why:
        return
    code, sep, msg = why.partition("|")
    if sep:
        warnings.append(f"{code}: {msg}")
    else:
        warnings.append(f"TYPE_INFERRED: {why}")


#: C3 · 题干最前方的题号前缀（**只剥一个**）。
#:
#: ★★ 「不许是小数」的负向断言 —— 判据是「**像小数**才挡」（2026-11-03
#:     二次修订，与 `patterns.QUESTION_PATTERN_DEFS` 同一口径，改一处必改另一处）：
#:     数字后紧跟 ASCII 单位字母 / 百分号温度号 / 空白 / 行尾 → 判为小数，不剥；
#:     数字后紧跟**汉字**（`2.45钢…`）→ 仍按题号剥。
#:
#:   第一版是简单粗暴的 `(?![0-9])`（数字后面不许再跟数字）。它确实挡住了
#:   `1.5mm 的孔`，但**也挡住了 `2.45钢的平均含碳量约为？`** ——
#:   OCR 会吃掉题号与正文之间的空格，于是「第 2 题」看起来就是 `2.45钢…`，
#:   整行不匹配 → 一份 2 题的卷子只切出 1 道题，而 `detected` 只是少了一个，
#:   没有任何地方报错。verify_ingest_import.py 的 I6 就是这么红的。
#:
#:   ★ 断言放在分隔符**之后、空白之前**：`1. 5mm` 的分隔符后是空格，
#:     `[0-9]+` 吃不到 → 照旧剥。空格是「这是题号」最可靠的信号。
#:
#: ★★ 只剥**最前方一个**：`1. 2. 3.` 开头的题干若用「正则贪心到底」会被剥空，
#:   而剥空后题干是空字符串 —— 那时老师看到的是一道没有题干的题，
#:   比不剥难查得多。所以「只匹配一次」+「剥空则不剥」两条一起上。
_NO_DECIMAL = r"(?![0-9]+\s*(?:[a-zA-Z%℃℉]|\s|$))"
STEM_SEQ_PREFIXES: tuple[str, ...] = (
    r"^\s*[(（]\s*\d{1,2}\s*[.、．]" + _NO_DECIMAL,        # （1. / (1.
    r"^\s*\d{1,2}\s*[)）]" + _NO_DECIMAL,                  # 1） / 1)
    r"^\s*\d{1,2}\s*[.、．]" + _NO_DECIMAL,                # 1. / 1、 / 1．
    r"^\s*[(（]\s*\d{1,2}\s*[)）]" + _NO_DECIMAL,          # (1) / （1）
    r"^\s*第\s*\d{1,2}\s*题\s*[.、:：]?",                  # 第1题
)


def strip_stem_seq(stem: str) -> tuple[str, str]:
    """剥掉题干最前方的一个题号前缀。返回 `(剥后题干, 被剥掉的原文)`。

    ★★ 三条边界，缺一条就会造出更难查的错：

    1. **只剥最前方一个**：`1. 2. 3.` 若贪心剥到底会得到空字符串。
    2. **剥空则不剥**：题干只有 `1.` 两个字时，剥了就是空题干 ——
       那是「切题边界错了」（把题号当成了整道题），应当报错走待确认，
       而不是留一个空题干让老师去猜这道题原来在哪。
    3. **与 `printed_seq` 不一致照剥**：题干写 `3.` 但切出来是第 5 题，
       那是卷面本身跳号/合并，剥掉没错。但要记一条 debug，
       不许因为「不一致」就偷偷跳过 —— 那样老师改完题号会发现题干
       里还留着一个旧号，而界面上没有任何提示。
    """
    text = str(stem or "")
    for pat in STEM_SEQ_PREFIXES:
        m = re.match(pat, text)
        if not m:
            continue
        rest = text[m.end():].strip()
        if not rest:
            # ★ 剥完是空的 → 不剥（见边界 2）
            return text, ""
        return rest, text[:m.end()].strip()
    return text, ""


def format_accounting_entry(text: str) -> str:
    """规范化会计分录的借/贷多行缩进格式（借顶格、贷缩进两格、贷方续行缩进四格）。"""
    s = str(text or "").strip()
    if not s:
        return ""
    if not (re.search(r"借\s*[:：]", s) and re.search(r"贷\s*[:：]", s)):
        return s

    # 若模型或 OCR 把借/贷压在同一行，先在「贷：」前拆行
    s = re.sub(r"[ \t]+(?=贷\s*[:：])", "\n", s)
    raw_lines = [ln.strip(" \t\u3000") for ln in s.splitlines() if ln.strip(" \t\u3000")]
    if len(raw_lines) < 2:
        return s

    formatted: list[str] = []
    side = "debit"
    for ln in raw_lines:
        if re.match(r"^借\s*[:：]", ln):
            side = "debit"
            ln_norm = re.sub(r"^借\s*[:：]\s*", "借：", ln)
            formatted.append(ln_norm)
        elif re.match(r"^贷\s*[:：]", ln):
            side = "credit"
            ln_norm = re.sub(r"^贷\s*[:：]\s*", "贷：", ln)
            formatted.append("\u3000\u3000" + ln_norm)
        elif side == "credit":
            formatted.append("\u3000\u3000\u3000\u3000" + ln)
        else:
            formatted.append("\u3000\u3000" + ln)
    return "\n".join(formatted)


def _clean_exam_noise(text: str, *, is_stem: bool = False) -> str:
    """清理试卷常见排版噪声（答题卡标记 ▲、前置残余题号、双叠句号等），保留填空下划线与会计分录换行缩进。"""
    s = str(text or "").strip()
    if not s:
        return ""
    if is_stem:
        # 例：( ▲ )16． / （▲）16. / ▲16、
        s = re.sub(r"^[\s(（]*[▲△■●◆][\s)）]*\d{1,3}[\s.．、．]*", "", s)
    # 带下划线的三角标记（如 ____▲____、____▲、▲____）统一规整为 ____
    s = re.sub(r"(?:_+|[＿]+)\s*[▲△]\s*(?:_+|[＿]+)?", "____", s)
    s = re.sub(r"[▲△]\s*(?:_+|[＿]+)", "____", s)
    # 括号包裹的 （▲） / (▲) 保留括号占位（如选择/判断题括号）
    s = re.sub(r"[(（]\s*[▲△]\s*[)）]", "（  ）", s)
    # 正文中独立的 ▲ / △：题干视为填空占位 ____，选项等非题干视为扫描噪声清理
    if "▲" in s or "△" in s:
        s = re.sub(r"\s*[▲△]\s*", "____" if is_stem else " ", s)
    # 全角或超长连续下划线统一归一为 4 个英文下划线 ____
    s = re.sub(r"＿{2,}|_{3,}", "____", s)
    # 汉字之间的双叠点号（如 "错误．．的是" -> "错误的是"），保留省略号……与小数点
    s = re.sub(r"([\u4e00-\u9fff])[.．]{2,}([\u4e00-\u9fff])", r"\1\2", s)
    # 仅压缩非代码块行内部的连续半角空格，严格保留 Markdown 代码围栏与行首缩进
    lines_clean: list[str] = []
    in_fence = False
    _code_indent_re = re.compile(
        r"^([ \t]{2,})((?:def|class|for|while|if|elif|else|return|print|import|from|try|except|with|SELECT|CREATE|INSERT|DELETE|<|#)\b|.)"
    )
    for ln in s.splitlines():
        stripped_ln = ln.strip()
        if stripped_ln.startswith("```"):
            in_fence = not in_fence
            lines_clean.append(ln.rstrip())
            continue
        if in_fence:
            lines_clean.append(ln.rstrip())
            continue
        m_ci = _code_indent_re.match(ln)
        if m_ci and not re.search(r"^[\s\u3000]*[\u4e00-\u9fff]{3,}", ln):
            lead = m_ci.group(1)
            body = re.sub(r"[ \t]{2,}", " ", ln[len(lead):]).rstrip()
            lines_clean.append(lead + body)
        else:
            lines_clean.append(re.sub(r"[ \t]{2,}", " ", ln).rstrip())
    s = "\n".join(lines_clean).strip()
    return format_accounting_entry(s)


def attach_reading_group_shared_figures(items: list[dict[str, Any]]) -> None:
    """同一「读图/零件图/装配图」大题下，前面题有大图而后面题无图时，标记共享参考图。"""
    active_group = ""
    shared_fig: dict[str, Any] | None = None
    for it in items:
        gtitle = str(it.get("group_title") or "").strip()
        is_reading_group = any(k in gtitle for k in ("读图", "零件图", "装配图"))
        if not is_reading_group:
            active_group = ""
            shared_fig = None
            continue
        if gtitle != active_group:
            active_group = gtitle
            shared_fig = None
        figs = it.get("figures") or []
        if figs:
            # 取非选项图优先（STEM / MATERIAL），否则取第一张图作为大题主图
            cand = next(
                (f for f in figs if str(f.get("attach_point") or "").upper() in ("STEM", "MATERIAL")),
                figs[0],
            )
            aid = cand.get("asset_id")
            if aid:
                shared_fig = {
                    "asset_id": aid,
                    "url": cand.get("url") or f"/api/v1/media/assets/{aid}/file",
                    "source_seq": it.get("seq"),
                    "group_title": gtitle,
                }
            it.pop("group_shared_figure", None)
        elif shared_fig is not None:
            it["group_shared_figure"] = dict(shared_fig)


def normalize_item(raw: dict[str, Any]) -> dict[str, Any]:
    """把切题结果归一成「校对页能直接渲染 + 入库能直接用」的形态。"""
    stem = _clean_exam_noise(str(raw.get("stem_text") or ""), is_stem=True)
    # ★★ C3（2026-11-03）：题号前缀在这里**统一**剥掉。
    #
    #   为什么放在 `normalize_item` 而不是三处切题出口各写一遍：
    #     · Level 1（正则）已经剥了（`segment_by_patterns` 用 `rest` 当题干），
    #       Level 2（版面聚类）/ Level 3（视觉）/ 手动框选三条路**都没剥** ——
    #       同一份卷子换个策略切，题干里就多一个「1.」，而老师看不出差别；
    #     · 三条出口各写一遍 = 四份实现，改一条漏三条。
    #   放在这个所有路径的共同出口上，剥号只有一处。
    #
    #   ★ 剥下来的原文存 `raw_segment`（`seq_prefix`），不丢 ——
    #     「这道题卷面上写的是第几号」是追溯题号对不上的唯一凭据。
    stem, seq_prefix = strip_stem_seq(stem)
    stem = _clean_exam_noise(stem, is_stem=True)
    options = _options_from_item(raw)
    from apps.ingest.vision_parser import _ensure_code_option_fence

    for opt in options:
        if isinstance(opt, dict) and opt.get("content_text"):
            opt["content_text"] = _ensure_code_option_fence(
                _clean_exam_noise(str(opt["content_text"]))
            )
    group_title = str(raw.get("group_title") or "")
    # ★ 视觉切题（Level 3）模型会回 `type`，但 `segment_by_vision` 之后
    #   没有任何地方读它 —— 整条信号被丢掉。这里接回来当标题的备用判据。
    qtype, why = _infer_qtype(stem, options, raw.get("answer") or "",
                              group_title, str(raw.get("qtype_hint") or ""))
    # ★★ 判断题统一补成库约定的「A=正确 / B=错误」两个选项。
    #   校对页要能直接点选，答案与选项是**同一组数据**（2026-10-18 口径）。
    #   以前这里清空 options，前端只能再单独给「对/错」按钮 —— 那正是
    #   「选项与答案未合并」的根因。
    if qtype == "TRUE_FALSE":
        from apps.common.constants import canonical_true_false_options

        options = [
            {"label": o["label"], "content_text": o["content_text"]}
            for o in canonical_true_false_options()
        ]
    answer, ans_warn = _parse_answer(qtype, str(raw.get("answer") or ""))
    warnings = list(raw.get("warnings") or []) + ans_warn
    _append_type_warning(warnings, why)

    # ★★ 两条「校对时必须补」的提示（不静默）。
    #
    #   选择题却没有选项：常见于**试卷 PDF / 扫描件** —— 选项字母印在方框里，
    #   OCR 只拿到选项文本、拿不到 A/B/C/D，切题层无从配对。这时不能瞎猜
    #   （把三行文字硬贴成 A/B/C/D 会把填空题也切坏），只能提示老师补。
    if qtype in ("SINGLE_CHOICE", "MULTIPLE_CHOICE") and len(options) < 2:
        warnings.append("OPTIONS_MISSING: 未识别到选项，请在校对页补填（A.xxx B.yyy）")
    # ★★ C2：选项字母跳号（B/C/D 而缺 A）—— OCR 漏行了。
    #   必须点名，否则老师只看到「四个选项怎么变三个了」而不知道少了哪个。
    #   判据：标签序列不等于 A、B、C… 即视为跳号。
    if qtype in ("SINGLE_CHOICE", "MULTIPLE_CHOICE") and options:
        labels = [o["label"] for o in options]
        if labels != [chr(ord("A") + i) for i in range(len(labels))]:
            warnings.append(f"OPTION_LABEL_GAP: {','.join(labels)}")
        # 字母在、内容空（C2 的「内容待补」）→ 单独一条，和跳号分开。
        # ★ 切题层已经逐个字母记过（`OPTION_CONTENT_MISSING_B`）时不重复记；
        # ★ 若该选项已绑定了 OPTION_<LABEL> 选项图（纯图选项），不误报内容缺失。
        fig_opt_labels = {
            str(f.get("attach_point") or "").upper().removeprefix("OPTION_")
            for f in (raw.get("figures") or [])
            if isinstance(f, dict) and str(f.get("attach_point") or "").upper().startswith("OPTION_")
        }
        empty = [o["label"] for o in options
                 if not (o.get("content_text") or "").strip() and o["label"] not in fig_opt_labels]
        if empty and not any(w.startswith("OPTION_CONTENT_MISSING")
                             for w in warnings):
            warnings.append(f"OPTION_CONTENT_MISSING: {','.join(empty)}")
    if answer is None:
        # ★ 丢掉 `_parse_answer` 产出的裸 `ANSWER_MISSING`：下一行会记带说明的
        #   那条，两条都留会让卡片上出现两遍「答案未填写」。
        warnings = [w for w in warnings if w != "ANSWER_MISSING"]
        warnings.append("ANSWER_MISSING: 未识别到答案，请在校对页补填")

    # 去重保序：`_parse_answer` 也会产生 `ANSWER_MISSING`，别在卡片上显示两遍
    warnings = list(dict.fromkeys(warnings))
    return {
        "seq": raw.get("seq"),
        "stem_text": stem,
        # ★ C3：被剥掉的题号原文（`1.` / `（12）`）。**不丢弃** ——
        #   老师核对「卷面上是第几题」时这是唯一凭据，丢了他只能重开 PDF。
        "seq_prefix": seq_prefix or raw.get("seq_prefix") or "",
        "qtype": qtype,
        "options": options,
        "answer_raw": str(raw.get("answer") or ""),
        "answer": answer,
        "explanation": str(raw.get("explanation") or "").strip(),
        "group_title": group_title,
        "page": raw.get("page") or 1,
        "warnings": warnings,
        # ★ 配图/来源信息：切题阶段写入，配图绑定与人工调整都靠它
        "source_line": raw.get("source_line"),
        "line_end": raw.get("line_end"),
        "printed_seq": raw.get("printed_seq"),
        # ★ 配图空间归属需要的原始坐标（Word 没有则为 None）
        "y0": raw.get("y0"),
        "bbox": raw.get("bbox"),
        "figures": list(raw.get("figures") or []),
        "kind": raw.get("kind") or "single",
        # ★★ 整题的小问（2026-11-07）。**白名单式返回**：这里不登记，
        #   小问在 `_build_group_items` 写完就会在这一步静默消失，
        #   而入库侧只会看到「一道没有小问的分析题」—— 不报错。
        "sub_questions": list(raw.get("sub_questions") or []),
        "group_no": raw.get("group_no"),
        "parent_group_no": raw.get("parent_group_no"),
        "group_seq": raw.get("group_seq") or 0,
        "group_kind": raw.get("group_kind") or "",
        # ★★ 题组小题的**位置表达**（2026-11-02）：小题在卷面上没有独立
        #   题号（`(1)(2)`），`printed_seq` 留空后必须靠这两个字段说明
        #   「第几个题组的第几小题」。白名单式返回**不登记就会静默丢弃** ——
        #   字段在 raw 里写完、到这里消失，且不报错。
        "parent_seq": raw.get("parent_seq"),
        "sub_seq": raw.get("sub_seq"),
        # ★ 共用先决条件的题号范围 `[起, 止]`（只有材料头有）
        "material_range": raw.get("material_range"),
        # ★ 业务分析/案例题同组共用文字材料（V5 视觉识别）
        "shared_material": raw.get("shared_material"),
        # ★ AI 建议单独留痕：审核页高亮，人工确认后才算数
        "ai_suggestions": dict(raw.get("ai_suggestions") or {}),
        # 下面三个由老师在校对页填（★ 2026-10-17 需求方口径：
        #   上传前**不**选知识点，难度与知识点都在逐题审核时确认）
        "node_id": raw.get("node_id"),
        "difficulty": raw.get("difficulty"),
        "review_note": "",
    }


# ══════════════════════════════════════════════════════════════
#  建批次
# ══════════════════════════════════════════════════════════════


def _group_block_pages(group_blocks: list[dict[str, Any]]) -> set[int]:
    """题组块占用的页号（组头所在页 + 各小题所在页）。

    ★★ 为什么质量门需要它（2026-11-02 · 批次 2451）：
      题组在切题**之前**就被 `_extract_group_blocks()` 摘走，
      `quality_gate` 只看 `seg["items"]`，看不到它们。
      第 44 题主体在第 4 页、第 (5)–(8) 小问续到第 5 页 —— 于是报
      `ZERO_QUESTIONS_ON_PAGE_5`，批次头写「第 5 页一题都没切出来」。
      而那两行是 `（5）读数______ （6）读数______`，页上明明有题。

      ★ 按块里的真实页号现算，不按「组头页 ±1」猜：跨几页由数据说话。
    """
    out: set[int] = set()
    for b in group_blocks or []:
        if b.get("page"):
            out.add(int(b["page"]))
        for ch in b.get("children") or []:
            if ch.get("page"):
                out.add(int(ch["page"]))
    return out


def _segment_document(
    *,
    all_lines: list[str],
    page_of: list[int],
    meta: dict[str, Any],
    pages: int,
    scope: list[str],
    org_id: int,
    user,
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> tuple[
    list[dict[str, Any]], dict[str, Any], str,
    list[dict[str, Any]], list[dict[str, Any]],
]:
    """切题主流程（题库导入路径）。

    ★ 抽成函数只为一件事：框选录入（`purpose=MANUAL`）**不该跑切题** ——
      它要的是页表与行坐标，边界由老师在画布上框。若让 MANUAL 也跑切题，
      会凭空生成一套永远不用的 `IngestItem`，然后在「导入批次」列表里挂
      25 条「待确认题」，老师会以为有一批活没干。
      算法本身**一行没改**，只是搬了个位置。

    `progress_cb(stage, done, total)`（F2 补）：本函数报的每一格都是**真事件** ——
      · `STAGE_LAYOUT`：视觉兜底那一次整卷模型调用开始了（`total=0`）；
      · `STAGE_SEGMENT`：配图上传**逐页**完成（`done=页号`、`total=页数`）。
    没有一个是按时长估的。不传时行为与改造前逐字一致。
    """
    line_y = meta.get("line_y") or []
    line_bboxes = meta.get("line_bboxes") or []
    page_heights = meta.get("page_heights") or {}
    # ★ `pages` 由调用方传进来（它同时要用来摊页表），这里**不再从 extracted 取**
    #   —— 那会让本函数偷偷依赖一个自己看不见的局部变量。
    # ★★ 先把「分析/计算/材料题：大题 + (1)(2) 小题」整块摘出来，
    #    再对剩余行切题（否则小题会被题号正则拆散/并错）
    # ★★ 页眉页脚与「只有题号的行」必须在摘题组**之前**处理掉（2026-11-02）：
    #   题组预扫描按行扫 `(1)(2)`，一条「机械类试题卷 第9页(共10页)」
    #   会被当成题组内的一行正文写进题干；`38.` 单独成行则让 38 题
    #   整题消失。两者都不报错，只污染题干。
    prepared = _prepare_lines(
        all_lines, page_of, line_y, line_bboxes, page_heights,
        tables=meta.get("tables") or [])
    (lines, page_of, kept_y, kept_bbox, kept_orig,
     group_blocks) = _extract_group_blocks(
        prepared, page_of, line_y, line_bboxes)
    # ★ AI 辅助识别：只有**勾选**时才注入视觉兜底回调；
    #   未勾选时 `vision_fn=None`，三级调度不会再调 AI。
    vision_fn = None
    if "assist" in scope:
        from apps.ingest import ai_assist

        vision_fn = ai_assist.build_vision_fn(
            org_id=org_id, teacher_id=getattr(user, "id", None),
            lines=lines, page_of=page_of)
    # ★ 切题层要「行 + 行所在页 + 行 y」，配图归属靠它算题目的真实 y 范围。
    #   ★★ Word/Excel 没有坐标：绝不能把「全 0 的 y」传给 Level2 ——
    #   那会让行距聚类把所有题并成一段（实测：空括号题号从 2 题变 1 题）。
    has_layout = bool(kept_y) and any(float(y or 0) > 0 for y in kept_y)
    # ★★ Word 转换件显式跳过 Level2（2026-11-16）：
    #   它的题号是**原始输入的字符**，没有「题号被 OCR 弄坏」这回事 ——
    #   而 L2 恰恰是为那种情况准备的兜底。实测一份 27 题的 Word 卷子，
    #   开了 L2 之后被并成 8 个大块，且因为这 8 块的 `qtype` 是空串，
    #   `quality_gate` 的逐题检查整段跳过 → 错块被判「合格」→ 27 题变 7 题。
    #   详见 `extract._extract_docx` 末尾的实测记录。
    if has_layout and meta.get("skip_layout_clustering"):
        has_layout = False
    # ★★ `expected_count` **故意不传**（2026-11-16 实测后定）。
    #   `quality_gate` 里那条 `QUESTION_COUNT_MISMATCH` 是 **blocking**
    #   （`ok=False` → 降级 L2/L3 → 一次整卷模型调用），所以「应有几题」
    #   这个估计必须**准**。而唯一能自动推的口径是「全文题号最大值」：
    #   实测批次 692（5 页 362 行，L1 切出 52 题，题号 max=43）、
    #   612（123 行 47 题，题号 max=20）—— 因为每道**大题重新编号**
    #   （一、1–10；二、1–10…），小问还会被 L1 拆成独立题，
    #   于是「max」系统性**偏小**。接上它 = 每份卷子都误报不符、
    #   每份卷子都白跑一次视觉模型。要接就接「老师填的本卷共 N 题」
    #   （准，且不填即不校验）；不接受自动推断。
    #   详见 `docs/tech/14-缺陷登记册与统一指标口径.md` V-159。
    seg = segment_questions(
        lines, lines_y=kept_y if has_layout else None,
        page_count=pages, vision_fn=vision_fn,
        # ★★ 必须传 `page_of`：切题层不知道每题在第几页，
        #   不传时 40+ 道题全记在第 1 页，质量门的「单页 0 题」会对
        #   每张多页卷子误报（实测批次 2451：4→20/3→12/1→9/2→7/5→4
        #   全有题，却报 ZERO_QUESTIONS_ON_PAGE_2..5）。
        page_of=page_of,
        # ★★ 题组块已被摘走，它们占的页要先告诉质量门（见 `_group_block_pages`）。
        occupied_pages=_group_block_pages(group_blocks),
        # ★ 视觉兜底一开始就切到「识别版面」（total=0，不编百分比，见
        #   `STAGE_LAYOUT` 的说明）。`segmenter` 只认 `"vision"` 这一个名字，
        #   翻译在这里做 —— 阶段常量只有 `pipeline` 一份。
        stage_cb=_vision_stage_cb(progress_cb))
    # ★★ 大题标题回填（2026-11-02 · G1）：Level 2/3 切题**不产** group_title，
    #   而题型判据的第一顺位就是它。实测 #1882：整卷 44 题 group_title 全空，
    #   「二、判断题」12 道因为没有标题也没有答案，全部落成单选。
    _spans = scan_group_spans(
        lines, page_of=page_of,
        lines_y=kept_y if has_layout else None)
    _filled = assign_group_titles(
        seg["items"], _spans,
        by_position=(seg.get("strategy") == S_VISION))
    if _filled:
        logger.info("回填大题标题 %s 条（切题策略 %s）",
                    _filled, seg.get("strategy"))
    raw_items = []
    for it in seg["items"]:
        idx = it.source_line
        y0 = kept_y[idx] if 0 <= idx < len(kept_y) else None
        tv_bbox = it.text_bbox
        if y0 is None and tv_bbox:
            # ★ 视觉切题（Level3）没有行坐标，但模型会返回 bbox；
            #   有它就用来做配图空间归属。
            y0 = float(tv_bbox[1])
        orig = (kept_orig[idx] if 0 <= idx < len(kept_orig) else idx)
        end_idx = it.line_end
        end_orig = (kept_orig[end_idx] if 0 <= end_idx < len(kept_orig)
                    else orig)
        raw = {
            "seq": it.seq,
            "stem_text": it.stem_text,
            "options": it.options,
            "answer": it.answer,
            "explanation": it.explanation,
            "group_title": it.group_title,
            # ★ 视觉模型给的题型（`segment_by_vision` 存进 SegmentItem.qtype，
            #   但此前没有任何地方读它 —— 整条信号被丢掉）。
            "qtype_hint": it.qtype,
            "warnings": it.warnings,
            "page": (page_of[idx] if 0 <= idx < len(page_of)
                     else it.page),
            # ★ 配图绑定：原始行号 + 原始 y（不能再用 anchors[k] 下标对齐）
            "source_line": orig,
            "line_end": end_orig,
            "printed_seq": it.printed_seq or it.seq,
            "y0": y0,
            "bbox": (kept_bbox[idx] if 0 <= idx < len(kept_bbox)
                     else None),
        }
        raw_items.append(normalize_item(raw))
    # ★ 题组块 → 「题组头 + 小题」/独立计算题两条流
    for gno, block in enumerate(group_blocks, 1):
        if block.get("kind") == "single":
            one = normalize_item({
                "seq": 0, "stem_text": block["stem"],
                "options": block.get("options") or [],
                "answer": block.get("answer") or None,
                "explanation": block.get("explanation") or "",
                "group_title": block.get("section_title") or "",
                "warnings": [], "page": block["page"],
                "source_line": block.get("line_start"),
                "line_end": block.get("line_end"),
                "printed_seq": block.get("printed_seq"),
                "y0": block.get("y"), "bbox": block.get("bbox"),
            })
            # ★ 大题已明确是计算/分析：不被「无选项 → 简答」覆盖；
            #   但如果这题确实带了 3+ 个选项，仍按选择题处理（否则
            #   入库时「主观题带 4 个选项」会被校验拒绝）。
            if not one.get("options"):
                # ★ 宿主类型同样看材料（识读零件图的单问题也该是 DRAWING）；
                #   没有大题类型时退回它自己已判出的题型。
                one["qtype"] = _host_type_of_block(
                    block, fallback=block.get("qtype") or one["qtype"])
            one["answer"], one["answer_raw"], one["warnings"] = (
                _answer_pair(one["qtype"], block.get("answer") or "",
                             one.get("warnings") or []))
            one["kind"] = "single"
            one["section_title"] = block.get("section_title") or ""
            raw_items.append(one)
            continue

        # ── 整题：**一条** item 装「材料题干 + N 个小问」（2026-11-07 阶段 B）──
        #
        # ★★ 为什么不再产「组头 + 小题」两条流：
        #   旧结构里材料题干挂在 `kind=group` 的组头上，组头**不是题目**，
        #   入库时靠 `create_group()` 落 `question_group` 表，再把每个小问
        #   各建一条 `Question`。后果正是需求方反复说的那三条：
        #     · 小题被拆成独立题目（进组卷池、题量虚高）；
        #     · 材料题干随组头一起消失（组头不入库）；
        #     · 上下关联的小问被拆散，判分与学情都按碎片走。
        #   现在整题是**一条题目**，小问只是它内部的结构（`sub_questions`）。
        from apps.common.constants import SUB_QUESTION_TYPES

        host_type = _host_type_of_block(block)
        subs: list[dict[str, Any]] = []
        sub_warnings: list[str] = []
        for i, ch in enumerate(block["children"], 1):
            sub_qtype = str(ch.get("qtype") or block.get("qtype") or host_type)
            if ch.get("options"):
                # ★ 带选项的小问只能是选择/判断：模板里 ANALYSIS 要求 0 个选项，
                #   这一条由 `_validate_sub_questions` 兜底，这里先给对形状。
                if sub_qtype not in (
                        "SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE"):
                    sub_qtype = "SINGLE_CHOICE"
            elif sub_qtype not in SUB_QUESTION_TYPES:
                # ★ 论述题等不能当小问（卷面上没有这种形态）：退回宿主题型
                #   并留一条告警 —— 静默改成 ANALYSIS 会让老师以为判对了。
                sub_warnings.append(
                    f"SUB_TYPE_FALLBACK: 第 {i} 问原判 {sub_qtype}，"
                    f"已按 {host_type}")
                sub_qtype = host_type
            sub_answer, sub_raw, sub_warns = _answer_pair(
                sub_qtype, ch.get("answer") or "", [])
            subs.append({
                "no": i,
                "stem_text": ch["stem"],
                "stem_html": "",
                "qtype": sub_qtype,
                "options": list(ch.get("options") or []),
                "answer": sub_answer or {},
                "answer_raw": sub_raw,
                # ★ 每个小问带自己的位置信息：配图归属要按小问的 y 区间判，
                #   而不是按整题的 y 区间（否则第 3 问的图会被判给第 1 问）。
                "page": ch.get("page"),
                "y0": ch.get("y"),
                "bbox": ch.get("bbox"),
                "source_line": ch.get("line_start"),
                "line_end": ch.get("line_end"),
                "score": 0,
                "warnings": list(sub_warns or []),
            })
        multi = normalize_item({
            "seq": 0, "stem_text": block["stem"], "options": [],
            "answer": None, "explanation": "",
            "group_title": block.get("section_title") or "",
            "warnings": [], "page": block["page"],
            "source_line": block.get("line_start"),
            "line_end": block.get("line_end"),
            "printed_seq": block.get("printed_seq"),
            "y0": block.get("y"), "bbox": block.get("bbox"),
        })
        multi.update({
            "kind": "multi",
            # ★ 父题题型只由大题标题定（分析/计算/识图），**不**因某个小问
            #   是判断题就改名 —— 那正是「判断题把分析题顶掉」的老毛病。
            "qtype": host_type,
            "group_kind": host_type,
            "sub_questions": subs,
            "warnings": (multi.get("warnings") or [])
            + [f"MULTI_QUESTIONS: 整题含 {len(subs)} 个小问，请逐问核对题型与答案"]
            + sub_warnings,
        })
        raw_items.append(multi)
    # ★★ 共用先决条件句摘成材料头（2026-11-02）：它印在某题之后、题组之前，
    #   切题层会把它并进**上一题**的题干。必须在排序前做 —— 新项的
    #   `source_line` 是上一题的 `line_end`，排序后才能落在正确位置。
    _decl = _split_shared_material(raw_items)
    if _decl:
        logger.info("摘出共用先决条件 %s 条", _decl)
    # ★★ 题组块是后追加的，必须按「页 + 来源行号」并回文档顺序：
    #   配图归属与题号都依赖真实顺序；否则题组会被排到卷尾。
    raw_items.sort(key=lambda it: (
        int(it.get("page") or 1),
        int(it["source_line"]) if isinstance(it.get("source_line"), int)
        and it["source_line"] >= 0 else 10 ** 9,
    ))
    # ★★ 标题是后到的：所有题（含题组头/小题）成形后统一按标题重算一遍题型。
    #   不做这一步，「三、作图、分析、计算题 → ANALYSIS」永远落不了地。
    _retyped = reconcile_section_types(raw_items)
    if _retyped:
        logger.info("按大题标题重算题型 %s 条", _retyped)
    quality = seg.get("quality") or {}
    strategy = seg.get("strategy") or ""
    # ★ OCR 通道（扫描 PDF / 图片）标成 VISION：页面上要能看出
    #   「这是机器识别的，校对要更仔细」。全写 TEXT_LAYER 会误导。
    if meta.get("strategy_hint"):
        strategy = str(meta["strategy_hint"])
    attempts = seg.get("attempts") or []
    # ★★ 剔掉卷头/考试说明（「本次考试时间：60 分钟」之类会被当成题）
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for it in raw_items:
        # ★ 材料说明头（`kind=group`）与整题（`kind=multi`）都不是「一段可能
        #   是卷头的文字」：
        #   · group 头本来就是说明，剔了等于整段消失；
        #   · multi 的材料往往很短（「如图 1 所示」），按 `_is_meta_item` 的
        #     「短、无选项、无答案」三条会被判成卷头整题丢掉 —— 而它下面挂着
        #     好几个小问，丢的是整道大题。
        if it.get("kind") in ("group", "multi") or not _is_meta_item(it):
            kept.append(it)
        else:
            dropped.append({"seq": it.get("seq"),
                            "stem": (it.get("stem_text") or "")[:40]})
    raw_items = kept
    dropped_meta = dropped
    if dropped:
        logger.info("剔除卷头/说明 %s 条", len(dropped))
    # ★★ 配图：先按「图注 → 选项字母 → 空间位置」判归属，
    #    再上传；判据全部基于题目的**真实行号/y 范围**。
    _bind_figures(org_id=org_id, user=user, meta=meta,
                  raw_items=raw_items,
                  pages=pages,
                  # ★ 上传是**逐页**做的（每张图都要裁 + 存），这里是切题阶段
                  #   唯一还能报「已处理 N/M 页」的地方。
                  progress_cb=(
                      (lambda done, total: progress_cb(
                          STAGE_SEGMENT, done, total))
                      if progress_cb is not None else None),
                  page_heights=page_heights)
    return raw_items, quality, strategy, attempts, dropped_meta


#: F2 · 上传切题的阶段（**枚举只有这一份**，前端文案按它映射）。
#:
#: ★ 为什么不用百分比：抽取阶段**拿不到总数**（页数要抽完才知道，
#:   题数要切完才知道）。此时给百分比只能靠猜，而「30%→60%→100%」这种
#:   匀速动画正是本次要禁掉的假进度。没有总数就给「阶段名 + 已处理数」。
STAGE_UPLOAD = "UPLOAD"
STAGE_EXTRACT = "EXTRACT"
STAGE_SEGMENT = "SEGMENT"
#: ★★ F2 补（2026-11-04）：视觉兜底那一次整卷模型调用单独成阶段。
#:
#: 为什么不能沿用 `SEGMENT`：SEGMENT 的分母是**页数**，而这次调用是
#: 「整卷一次」的（`ai_assist.build_vision_fn` 只发一条 `_call`）。
#: 把它算进 SEGMENT 就只能报 `0/11` 挂 60 秒 —— 实测 4392 那样：
#: 83 秒里 77 秒显示「切题 0%」，老师以为卡死。
#: 单独成阶段后 `total=0`（**确实不知道还要多久**），界面走不确定态 + 已用时，
#: 标签说的是正在发生的事，没有编造中间值。
STAGE_LAYOUT = "LAYOUT"
STAGE_SAVE = "SAVE"
STAGE_AI = "AI"
STAGE_DONE = "DONE"

STAGE_LABELS: dict[str, str] = {
    STAGE_UPLOAD: "已上传",
    STAGE_EXTRACT: "读取文件",
    STAGE_SEGMENT: "切题",
    STAGE_LAYOUT: "识别版面",
    STAGE_SAVE: "保存题目",
    STAGE_AI: "AI 增强",
    STAGE_DONE: "完成",
}

#: 阶段顺序。**只用于算「整体走到第几步」**，不用于判定是否成功。
STAGE_ORDER: tuple[str, ...] = (
    STAGE_UPLOAD, STAGE_EXTRACT, STAGE_SEGMENT, STAGE_LAYOUT,
    STAGE_SAVE, STAGE_AI, STAGE_DONE,
)


def _archive_source(
    *,
    org_id: int,
    user,
    filename: str,
    data: bytes,
    warnings: list[str],
) -> int | None:
    """源文件留档。失败**不阻断导入**，但**不静默**（写一条告警）。"""
    try:
        from apps.media.services import MediaService

        asset = MediaService.upload_directly(
            org_id=org_id,
            kind="UPLOAD_SOURCE",
            filename=filename,
            data=data,
            created_by_id=getattr(user, "id", None),
        )
        return int(asset.id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("源文件留档失败（不影响本次切题）：%s", exc)
        warnings.append(f"SOURCE_NOT_ARCHIVED: {exc}")
        return None


def start_batch_async(
    *,
    org_id: int,
    user,
    filename: str,
    data: bytes,
    ai_scope: list[str] | None = None,
    purpose: str = PURPOSE_BANK,
    course_id: int | None = None,
    #: 多选科目（2026-11-15）。`[]` = 全部科目。
    course_ids: list[int] | None = None,
    answer_filename: str = "",
    answer_data: bytes | None = None,
    engine: str = "LOCAL",
    target_collection_id: int | None = None,
    default_tags: list[str] | None = None,
    auto_approve: bool = True,
    page_roles: dict[int, str] | None = None,
) -> dict[str, Any]:
    """F2 · 上传**立刻返回**，切题在后台跑。返回 `{batch_id, job_id}`。

    ## 为什么必须后台化才能有真进度

    同步请求里不可能有中途进度：HTTP 响应只在**最后**发一次，
    期间前端拿不到任何字节。于是「进度条」只能靠定时器匀速走到 90%，
    再在响应回来时跳到 100% —— 那不是进度，是动画。本次要禁掉的正是它。

    ## 三段职责

    1. **同步段**（快，几十毫秒）：归档源文件 + 建一条 `UPLOADED` 批次行。
       ★ 必须先有 `batch_id`，前端才知道去轮询哪个批次；
       没有这一步，「上传中」这一格与后面的进度条接不上。
    2. **后台段**：抽取 → 切题 → 落库 → 投递 AI。`start_batch` 全程不变，
       只是多了 `progress_cb` 把阶段写进 `TaskRun`。
    3. **AI 段**：沿用既有 `ai_job`（G4），进度在 `ai-progress/`。

    ★★ 后台失败必须落到批次上：置 `FAILED` 并写原因。
       否则那条 `UPLOADED` 行会永远显示「解析中」，
       而 `_reason_of` 会在 15 分钟后把它判成 `STALLED` ——
       老师看到的是「卡住」，真因（文件格式不对）谁也不知道。

    ## 答案文件（2026-11-09）

    `answer_filename` / `answer_data` 是**可选**的参考答案册。三者分工：

    · **同步段**只判「这份册子能不能读」（扩展名、扫描版、空文件）——
      不合格当场 400，老师立刻换文件，不必等切题跑完才知道白传了；
    · **归档**在同步段做（与源文件同一套 `UPLOAD_SOURCE`），
      批次行建出来时 `file_keys` 就带着两个角色；
    · **解析与匹配**在后台段（`start_batch`）里做 —— 脏册子的行级问题
      进 `answer_match.parse_errors`，不把已经切好的题一起废掉。

    ★ 不传（默认）时行为与改造前**逐字一致**：`file_keys` 只写试卷，
      `answer_match` 恒为 `None`，界面不渲染匹配行。
    """
    from apps.ingest import answerkey, filekeys, parse_job

    warnings: list[str] = []
    source_asset_id = _archive_source(
        org_id=org_id, user=user, filename=filename, data=data,
        warnings=warnings)

    answer_asset_id: int | None = None
    if answer_data:
        if purpose != PURPOSE_BANK:
            # ★ 框选录入（MANUAL）不切题、没有题可匹配 —— 收下这份文件
            #   只能变成「占一份存储、界面上不出现」。当场拒掉，别让老师以为它生效了。
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="框选录入不参与答案匹配，请勿上传答案文件",
                extra={"code": "INGEST.ANSWER_FILE_NOT_APPLICABLE"},
            )
        # ★ 闸门放在归档**之前**：一份扫描版 PDF 不值得占一份存储，
        #   而老师要的错误信息也不该等到存储写完才给。
        try:
            answerkey.preflight(answer_data, answer_filename)
        except answerkey.AnswerKeyError as exc:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=exc.detail,
                extra={"code": f"INGEST.ANSWER_FILE_{exc.code}"},
            ) from exc
        answer_asset_id = _archive_source(
            org_id=org_id, user=user, filename=answer_filename,
            data=answer_data, warnings=warnings)

    keys = filekeys.append([], source_asset_id, filekeys.ROLE_PAPER)
    if answer_asset_id:
        keys = filekeys.append(keys, answer_asset_id, filekeys.ROLE_ANSWER)

    # ★★ 科目范围归一（2026-11-15）：
    #   `course_ids` 为空且给了单值 `course_id` → 就是「只选了那一门」（旧前端）；
    #   两个都空 → `[]`，表示**全部科目**（新前端不选时就是这个）。
    #   ★ 不能把「两个都空」当成 NULL 存：`course_ids` 列是 NOT NULL，
    #     而 `[]` 与「全部科目」在业务上就是同一件事，没必要再造第三种形态。
    course_scope = [int(x) for x in (course_ids or []) if x]
    if not course_scope and course_id:
        course_scope = [int(course_id)]
    # ★ 单门时仍写 `course`：还有读点只看这一列（旧报表、旧 `ai_job` 路径）。
    #   多门时它必须是 NULL —— 单值列表达不了多门，写第一门就是撒谎，
    #   表现是「AI 只在一门里找」，而批次详情看不出异常。
    single_course_id = course_scope[0] if len(course_scope) == 1 else None

    batch = IngestBatch.objects.create(
        org_id=org_id,
        created_by=user,
        source_type=_source_type(filename),
        status=IngestBatchStatus.UPLOADED,
        purpose=purpose,
        course_id=single_course_id,
        course_ids=course_scope,
        engine=str(engine or "LOCAL").upper() or "LOCAL",
        target_collection_id=target_collection_id,
        default_tags=list(default_tags or []),
        auto_approve=bool(auto_approve),
        detected_count=0,
        file_keys=keys,
        parse_log={
            "filename": filename,
            "file_size": len(data),
            "ai_scope": list(ai_scope or []),
        },
        warnings=list(warnings),
    )
    job = parse_job.submit(
        org_id=org_id, teacher_id=getattr(user, "id", None),
        batch_id=batch.id, filename=filename, data=data,
        ai_scope=list(ai_scope or []), purpose=purpose,
        source_asset_id=source_asset_id,
        answer_filename=answer_filename,
        answer_data=answer_data,
        answer_asset_id=answer_asset_id,
        page_roles=dict(page_roles or {}),
    )
    return {
        "batch_id": batch.id,
        "job_id": job.get("run_id"),
        "submitted": bool(job.get("submitted")),
        "purpose": purpose,
        # ★ 前端据此把按钮切到「切题中」并起轮询；
        #   `detected` 此刻恒为 0 —— 给一个假的题数没有任何意义。
        "detected": 0,
        "pages": 0,
        "items": [],
        "ai_job": {"run_id": None, "submitted": False, "actions": [],
                   "error": ""},
    }


def _segment_with_vision(
    *,
    org_id: int,
    user,
    kind: str,
    raw_bytes: bytes,
    pages: int,
    progress_cb: Callable[[str, int, int], None] | None = None,
    page_roles: dict[int, str] | None = None,
) -> dict[str, Any]:
    """VLM 整页视觉切题（PDF / DOCX 渲染件 / 图片），返回 {items, warnings, errors}。"""
    import io

    from PIL import Image

    from apps.ingest import pages as pages_mod
    from apps.ingest import vision_parser

    if kind != "IMAGE":
        try:
            hybrid_res = vision_parser.run_hybrid_vision_pipeline(
                org_id=org_id,
                pdf_bytes=raw_bytes,
                pages_limit=pages,
                user_id=getattr(user, "id", None),
                progress_cb=progress_cb,
                page_roles_override=page_roles,
            )
            if hybrid_res.get("items") or not hybrid_res.get("errors"):
                norm_items: list[dict[str, Any]] = []
                for h_it in hybrid_res.get("items") or []:
                    norm_q = normalize_item(h_it)
                    if h_it.get("printed_seq") is not None:
                        norm_q["printed_seq"] = h_it["printed_seq"]
                    norm_q["page"] = h_it.get("page") or 1
                    if h_it.get("stem_bbox"):
                        norm_q["stem_bbox"] = h_it["stem_bbox"]
                    if h_it.get("shared_material"):
                        norm_q["shared_material"] = h_it["shared_material"]
                    norm_q["source_ref"] = h_it.get("source_ref") or {
                        "page": norm_q["page"],
                        "engine": "VISION_V5",
                    }
                    norm_items.append(norm_q)
                return {
                    "items": norm_items,
                    "warnings": list(hybrid_res.get("warnings") or []),
                    "errors": list(hybrid_res.get("errors") or []),
                    "page_sizes": hybrid_res.get("page_sizes") or {},
                    "vision_pages": hybrid_res.get("vision_pages") or [],
                    "page_roles": hybrid_res.get("page_roles") or [],
                    "embedded_answer_key": hybrid_res.get("embedded_answer_key"),
                }
            # 若混合视觉管线已明确产出配置/凭证/模板类错误且 0 题，直接返回错误，不再逐页重复试错
            return {
                "items": [],
                "warnings": list(hybrid_res.get("warnings") or []),
                "errors": list(hybrid_res.get("errors") or []),
                "page_sizes": hybrid_res.get("page_sizes") or {},
                "vision_pages": hybrid_res.get("vision_pages") or [],
                "page_roles": hybrid_res.get("page_roles") or [],
                "embedded_answer_key": hybrid_res.get("embedded_answer_key"),
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning("V5 混合视觉管线异常，回退标准逐页 VLM: %s", exc)

    page_images: dict[int, tuple[bytes, int, int]] = {}
    errors: list[str] = []
    warnings: list[str] = []

    try:
        if kind == "IMAGE":
            im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            page_images[1] = (buf.getvalue(), im.width, im.height)
        else:
            import pymupdf

            doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
            try:
                for pno in range(1, min(pages, doc.page_count) + 1):
                    png, w, h = pages_mod.render_clip_png(doc[pno - 1], None)
                    page_images[pno] = (png, w, h)
            finally:
                doc.close()
    except Exception as exc:  # noqa: BLE001
        return {"items": [], "warnings": [], "errors": [f"页图渲染失败：{exc}"]}

    total_p = len(page_images) or max(1, pages)
    pages_qs: list[list[dict[str, Any]]] = []
    user_id = getattr(user, "id", None)
    for pno in sorted(page_images.keys()):
        png, _w, _h = page_images[pno]
        res = vision_parser.parse_page_with_vision(
            org_id=org_id,
            page_png_bytes=png,
            page_no=pno,
            operator_id=user_id,
        )
        if progress_cb is not None:
            progress_cb("VISION", pno, total_p)
        if res.get("ok"):
            pages_qs.append(list(res.get("questions") or []))
        else:
            err = str(res.get("error") or "视觉识别失败")
            errors.append(f"第{pno}页: {err}")
            warnings.append(f"VISION_PAGE_{pno}_FAILED")

    merged = vision_parser.merge_cross_page_questions(pages_qs)
    if not merged:
        return {"items": [], "warnings": warnings, "errors": errors}

    out_items: list[dict[str, Any]] = []
    for q in merged:
        pno = int(q.get("page") or 1)
        png, pw, ph = page_images.get(pno) or (b"", 0, 0)
        stem_bb = q.get("stem_bbox")
        bbox_px: list[float] | None = None
        if stem_bb and len(stem_bb) == 4 and pw > 0 and ph > 0:
            bbox_px = [
                round(stem_bb[0] / 1000.0 * pw, 1),
                round(stem_bb[1] / 1000.0 * ph, 1),
                round(stem_bb[2] / 1000.0 * pw, 1),
                round(stem_bb[3] / 1000.0 * ph, 1),
            ]
        figs: list[dict[str, Any]] = []
        if png and q.get("figure_boxes"):
            figs = vision_parser.crop_vision_figures(
                org_id=org_id,
                page_png_bytes=png,
                page_no=pno,
                figure_boxes=q["figure_boxes"],
                user_id=user_id,
            )
        norm_q = normalize_item({
            "seq": q.get("seq"),
            "qtype": q.get("qtype") or "",
            "stem_text": q.get("stem_text") or "",
            "options": q.get("options") or [],
            "answer_raw": q.get("answer_raw") or "",
            "explanation": q.get("explanation") or "",
            "group_title": q.get("group_title") or "",
            "figures": figs,
        })
        norm_q["page"] = pno
        if stem_bb:
            norm_q["stem_bbox"] = stem_bb
        norm_q["source_ref"] = {
            "page": pno,
            "bbox_px": bbox_px,
            "stem_bbox": stem_bb,
            "engine": "VISION",
        }
        out_items.append(norm_q)

    return {
        "items": out_items,
        "warnings": warnings,
        "errors": errors,
        "page_sizes": {pno: (pw, ph) for pno, (_png, pw, ph) in page_images.items()},
    }


def start_batch(
    *,
    org_id: int,
    user,
    filename: str,
    data: bytes,
    ai_scope: list[str] | None = None,
    purpose: str = PURPOSE_BANK,
    batch: IngestBatch | None = None,
    source_asset_id: int | None = None,
    progress_cb: Callable[[str, int, int], None] | None = None,
    answer_filename: str = "",
    answer_data: bytes | None = None,
    answer_asset_id: int | None = None,
    engine: str | None = None,
    page_roles: dict[int, str] | None = None,
) -> dict[str, Any]:
    """上传并切题。返回 `{batch_id, detected, warnings, items, ai_job}`。

    ★ 切题结果**不静默丢弃**：质量门不通过也照样落成 items（带
      `UNCERTAIN` 告警），由老师在页面上逐题确认 —— 这是「必须逐题确认」
      这条规则的自然结果：解析器不替老师做决定。

    ★★ **切题同步、AI 异步**（G4 · 2026-11-02）：本函数**不调用任何模型**。
      勾了 AI 的动作交给 `ai_job` 在后台逐题补，返回值的 `ai_job` 说明投递
      结果；`items[].answer/explanation` 此刻多半为空，那是**预期**，
      不是丢数据。前端靠 `GET batches/{id}/ai-progress/` 跟踪。
      修前这里是同步的：40 题 3–5 分钟，老师以为卡死 → 刷新 → 再传一次。

    ★★ `purpose=MANUAL`（框选录入真题）走的是**同一条抽行与页表**，
      但**不切题**：边界由老师在画布上框，切题结果没人用，
      凭空生成只会让「导入批次」列表里多一条 25 题待确认的假活。
      两种 purpose 落的是同一张 `ingest_batch` 表 —— 它们共享的就是
      「源文件 + 页图 + 行坐标」这三样，其余全部不同。

    ## F2（2026-11-03）· 三个新参数为什么长这样

    `batch` / `source_asset_id` / `progress_cb` 都是**可选**的，
    缺省时行为与改造前**逐字一致** —— 因为 `scripts/verify_*` 里有 26 处
    直调 `start_batch()`，它们要的是「调完就能拿到 items」的同步语义。

    · `batch`：外部已经建好的批次行（后台化时先落一行 `UPLOADED`，
      前端才能立刻拿到 `batch_id` 去轮询进度）。给了就更新它，
      不给就在这里新建。
    · `source_asset_id`：源文件已经归档过了。`None` 才归档 ——
      归档是纯 I/O、很快，后台化时留在同步段做掉，
      否则「上传中」这一格没有对应动作。
    · `progress_cb(stage, done, total)`：切题各阶段的回调。
      ★ 没有确定总数时 `total` 传 0，**由前端改显示「阶段名 + 已处理数」，
      不许拿 `done/0` 算百分比**（0 做除数会得到 100% 或 NaN，
      那正是「假进度」的第一种形态）。
    · `answer_filename` / `answer_data`：可选参考答案册。切题完成后
      **在入库校验之前**跑匹配（`answerkey.match_items`），
      把答案写进各题的 `raw_segment.answer`，报告落 `IngestBatch.answer_match`。
      ★ 匹配失败（脏册子）**不废掉切题结果**：报告里带 `error`、
        批次挂一条告警，题照旧可校对 —— 老师要么换册子重来，要么手工补。
    """

    def _tick(stage: str, done: int = 0, total: int = 0) -> None:
        if progress_cb is not None:
            try:
                progress_cb(stage, int(done), int(total))
            except Exception:  # noqa: BLE001
                # ★ 进度回调**不许影响切题**：它只是给界面看的。
                #   但也不静默 —— 写日志，不然「进度条不动」永远查不到原因。
                logger.warning("切题进度回调失败 stage=%s：%s", stage,
                               "callback raised")

    from apps.ingest import symbols as symbol_svc

    effective_engine = str(
        engine or (getattr(batch, "engine", None) if batch is not None else None) or "LOCAL"
    ).upper()
    _tick(STAGE_EXTRACT, 0, 0)
    if effective_engine == "VISION" and purpose == PURPOSE_BANK and _source_type(filename) == "IMAGE":
        extracted = {"lines": [], "pages": 1, "meta": {"kind": "IMAGE", "page_of": [], "ocr": False}}
    else:
        try:
            # ★★ 符号字典在这里注入（P5）：本机构标注过的符号直接给文本，
            #   导入时按 span 区间补回题干。没标注过就是空字典 —— 2688 那种
            #   「一个字都不改」的行为是**默认**，不是特例分支。
            extracted = extract_lines(
                data, filename, symbol_dict=symbol_svc.load_dict(org_id),
                # ★★ F2 补（2026-11-04）：逐页推进。抽取是唯一「页数已知、
                #   一页一页做」的步骤 —— 扫描件一页 OCR 约 20 秒，
                #   不给这个回调，10 页扫描卷就只能在「读取文件 已处理 0」上等。
                progress_cb=lambda d, t: _tick(STAGE_EXTRACT, d, t))
        except ExtractError as exc:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=exc.detail,
                extra={"code": f"INGEST.{exc.code}"},
            ) from exc

    meta = extracted.get("meta") or {}
    kind = meta.get("kind")
    # ★★ Word 渲染件**必须在这里就落库**（2026-11-16），不能等到切完题再写：
    #   下面的视觉兜底（`ai_assist.build_vision_fn`）要读页图，而页图渲染
    #   （`pages.ensure_page_asset`）靠 `batch.file_keys` 找源文件。
    #   若此刻还没写 PAPER_PDF，它就会拿原始 .docx 现转一次 —— 一次多余
    #   25 秒的转换，而结果与刚转好的这份一模一样。
    render_pdf = extracted.get("render_pdf")
    render_asset_id: int | None = None
    #: 渲染件留档的告警。★ 单开一个列表而不是直接用 `source_warnings`：
    #:  后者要到「源文件留档」那一节（本函数靠后）才初始化，这里用它会
    #:  `NameError` —— 而 NameError 在后台线程里只会变成一句
    #:  「切题任务失败」，看起来像文件坏了。最后在 `source_warnings`
    #:  初始化处一并带过去，告警一条都不会丢。
    render_warnings: list[str] = []
    if render_pdf:
        from apps.ingest import filekeys as _fk

        _render_name = ((filename.rsplit(".", 1)[0] if "." in filename
                         else filename) + ".pdf")
        render_asset_id = _archive_source(
            org_id=org_id, user=user, filename=_render_name,
            data=render_pdf, warnings=render_warnings)
        if render_asset_id and batch is not None:
            batch.file_keys = _fk.append(
                batch.file_keys, render_asset_id, _fk.ROLE_PAPER_PDF)
            batch.save(update_fields=["file_keys"])
    if purpose == PURPOSE_MANUAL and kind == "XLSX":
        # ★ Excel 题目表**没有版面坐标**（每行是一道题，不是一张图），
        #   没有坐标就没有画布可框。硬放进来会得到一个空页表，
        #   而前端只会显示「0 页」—— 那看起来像文件坏了。
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail="框选录入只支持 PDF 与图片；Excel 题目表请走「导入题目」",
            extra={"code": "INGEST.PURPOSE_MISMATCH"},
        )
    dropped_meta: list[dict[str, Any]] = []
    scope = [s for s in (ai_scope or [])
             if s in {"assist", "explain", "answer", "node", "difficulty"}]

    # 页级行表（框选切题的取景底座）。Excel 没有坐标，保持空。
    page_rows: dict[int, list[dict[str, Any]]] = {}

    vision_page_sizes: dict[int, tuple[int, int]] = {}
    vision_pages_meta: list[dict[str, Any]] = []
    page_roles_report: list[dict[str, Any]] = []
    embedded_answer_key: dict[str, Any] | None = None
    if kind == "XLSX":
        raw_items = [normalize_item(x) for x in meta.get("items") or []]
        quality = {"ok": True, "issues": [], "blocked": [], "source": "XLSX"}
        strategy = "TEXT_LAYER"
        attempts: list[dict[str, Any]] = []
        pages = 1
    else:
        all_lines = extracted["lines"]
        page_of = meta.get("page_of") or [1] * len(all_lines)
        # ★★ 必须在 `_extract_group_blocks()` **之前**摊页表：
        #   那个函数会把 `page_of` 改成「摘掉题组后的子集」，
        #   拿它配全量 `all_lines` 会整体错位（页号对不上行）。
        page_rows = lines_per_page(
            lines=all_lines,
            page_of=page_of,
            bboxes_px=meta.get("line_bboxes_px") or None,
            bboxes_pts=meta.get("line_bboxes") or None,
        )
        pages = int(extracted.get("pages") or 1)
        _tick(STAGE_SEGMENT, 0, pages)
        if purpose == PURPOSE_MANUAL:
            # ★ 框选录入：只要页表 + 行坐标。不切题、不建 IngestItem、不调 AI。
            raw_items = []
            quality = {"ok": True, "issues": [], "blocked": [],
                       "source": "MANUAL"}
            strategy = str(meta.get("strategy_hint") or "MANUAL")
            attempts = []
        else:
            vision_done = False
            if effective_engine == "VISION":
                v_res = _segment_with_vision(
                    org_id=org_id, user=user, kind=str(kind or ""),
                    raw_bytes=(render_pdf or data), pages=pages,
                    progress_cb=_tick,
                    page_roles=page_roles,
                )
                vision_page_sizes = v_res.get("page_sizes") or {}
                vision_pages_meta = v_res.get("vision_pages") or []
                page_roles_report = list(v_res.get("page_roles") or [])
                embedded_answer_key = v_res.get("embedded_answer_key")
                if v_res["items"]:
                    raw_items = v_res["items"]
                    quality = {"ok": True, "issues": v_res["warnings"], "blocked": [], "source": "VISION"}
                    strategy = "VISION_VLM"
                    attempts = [{"level": 3, "engine": "VISION", "count": len(raw_items),
                                 "errors": v_res["errors"]}]
                    dropped_meta = []
                    vision_done = True
                else:
                    # ★ 禁止静默降级：用户明确选择 AI 视觉高精度通道时，失败必须显式报错并给出自救方法
                    from apps.common.exceptions import ValidationFailed
                    err_reason = (v_res.get("errors") or ["未识别出任何题目"])[0]
                    raise ValidationFailed(
                        detail=(
                            f"AI 视觉识别失败：{err_reason}。"
                            "请前往「积分与凭证」检查视觉模型 API Key（推荐阿里云百炼 qwen3.8-flash），"
                            "或切换为「本地免费引擎」重试。"
                        )
                    )
            if not vision_done:
                # LOCAL 引擎对称过滤：基于 page_rows 先做页级角色分类，剔除答题卡与内嵌答案页
                seg_all_lines = all_lines
                seg_page_of = page_of
                seg_meta = meta
                if kind in ("PDF", "PDF_SCANNED", "DOCX") and page_rows:
                    from apps.ingest import answerkey as _ak_local, page_classifier as _pc_local

                    _p_infos = []
                    for _pno, _prows in sorted(page_rows.items()):
                        _ys = [float(r.get("y") or 0) for r in _prows]
                        _max_y = max(_ys) if _ys else 1000.0
                        _h_end = _max_y * 0.28
                        _f_start = _max_y * 0.84
                        _p_infos.append({
                            "page_no": _pno,
                            "head_text": "\n".join(str(r.get("text") or "") for r in _prows if float(r.get("y") or 0) <= _h_end),
                            "foot_text": "\n".join(str(r.get("text") or "") for r in _prows if float(r.get("y") or 0) >= _f_start),
                            "full_text": "\n".join(str(r.get("text") or "") for r in _prows),
                        })
                    page_roles_report = _pc_local.classify_pages_sequence(_p_infos, override=page_roles)
                    _role_map = {int(r["page_no"]): r["role"] for r in page_roles_report}
                    _paper_pages = {pno for pno, role in _role_map.items() if role == _pc_local.ROLE_PAPER}
                    _ans_pages = [pno for pno, role in sorted(_role_map.items()) if role == _pc_local.ROLE_ANSWER_KEY]
                    _sheet_pages = [pno for pno, role in sorted(_role_map.items()) if role == _pc_local.ROLE_ANSWER_SHEET]

                    if _ans_pages or _sheet_pages:
                        if not _paper_pages:
                            raise ZfError(
                                ErrorCode.COMMON_VALIDATION_ERROR,
                                detail="未检测到试卷正文页，请在导入前页面识别中调整页面角色",
                                extra={"code": "INGEST.NO_PAGES"},
                            )
                        _keep_idx = [i for i, p in enumerate(page_of) if int(p) in _paper_pages]
                        seg_all_lines = [all_lines[i] for i in _keep_idx]
                        seg_page_of = [page_of[i] for i in _keep_idx]
                        seg_meta = dict(meta)
                        for _k in ("line_y", "line_bboxes", "line_bboxes_px"):
                            if isinstance(meta.get(_k), list) and len(meta[_k]) == len(all_lines):
                                seg_meta[_k] = [meta[_k][i] for i in _keep_idx]
                        if isinstance(meta.get("symbol_slots"), list):
                            seg_meta["symbol_slots"] = [
                                s for s in meta["symbol_slots"]
                                if int(s.get("page") or 1) in _paper_pages
                            ]
                        if _ans_pages and not answer_data:
                            _ans_lines = [
                                str(r.get("text") or "")
                                for pno in _ans_pages
                                for r in (page_rows.get(pno) or [])
                            ]
                            try:
                                _parsed_emb = _ak_local.parse_entries(_ans_lines)
                                embedded_answer_key = {
                                    **_parsed_emb,
                                    "source_pages": _ans_pages,
                                    "raw_txt": _pc_local.build_embedded_answer_txt(
                                        _parsed_emb["entries"], _parsed_emb.get("sections")
                                    ),
                                }
                            except _ak_local.AnswerKeyError as _emb_exc:
                                embedded_answer_key = {
                                    "entries": [],
                                    "source_pages": _ans_pages,
                                    "raw_txt": b"",
                                    "error": {"code": _emb_exc.code, "detail": _emb_exc.detail},
                                }
                        page_rows = {pno: rows for pno, rows in page_rows.items() if pno in _paper_pages}

                (raw_items, quality, strategy, attempts,
                 dropped_meta) = _segment_document(
                    all_lines=seg_all_lines, page_of=seg_page_of, meta=seg_meta,
                    pages=pages, scope=scope, org_id=org_id, user=user,
                    progress_cb=_tick,
                )
        # ★ 切题阶段到此为止：`pages` 是**确定总数**（页数抽取时就定了），
        #   所以这一格可以给百分比；题数要等切完才知道，不给。
        _tick(STAGE_SEGMENT, pages, pages)

    # ══════════════════════════════════════════════════════════
    #  G4 · 切题同步、AI 异步（2026-11-02）
    # ══════════════════════════════════════════════════════════
    #
    # ★★ 这里以前是**同步**调 `ai_assist.enrich_items(...)`：一道题最多
    #   四项（答案/知识点/难度/解析），40 题跑 3–5 分钟，上传请求就一直
    #   挂着不返回。表现是：老师以为卡死 → 刷新 → 再传一次 → 现在有两个
    #   批次在跑，而他不知道哪个是有效的那份。
    #
    # ★ 现在这里只做**不产生模型调用**的事：
    #     · 记下 `assist` 的元信息（视觉切题跑没跑、跑了几次），数据来自
    #       上面的 `attempts`，不是 AI 的返回；
    #     · 算出要投递哪几个动作，交给 `ai_job`（见本函数末尾）。
    ai_meta: dict[str, Any] = {}
    if "assist" in scope:
        lvl3 = [a for a in attempts if a.get("level") == 3]
        ai_meta["assist"] = {
            "checked": True,
            "level3_attempted": bool(lvl3),
            "level3_count": (lvl3[-1].get("count") if lvl3 else 0),
            "strategy": strategy,
        }

    from apps.ingest import ai_job

    #: 要交给后台的动作。★ 用 `ai_job.JOB_ACTIONS` 过滤而不是自己列一遍：
    #: 两处各写一份清单，迟早出现「这个动作勾了却没跑」。
    job_actions = [a for a in scope if a in ai_job.JOB_ACTIONS]

    if purpose == PURPOSE_MANUAL:
        # ★★ 框选录入**本来就不切题**，`raw_items` 必空 ——
        #   拿「没切出题」去拦它，等于这条路第一步就走不通。
        #   它真正该拦的是「一页也没有」：没有页图就没有画布，
        #   老师进来只能看一片空白，而空白会被理解成「页面加载失败」。
        if not page_rows:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="这份文件没有可显示的页面（未抽到任何文本行），"
                       "无法框选录入",
                extra={"code": "INGEST.NO_PAGES"},
            )
    elif not raw_items:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail="没有切出任何题目：请确认文件里题号是「1.」「2、」这类格式，"
                   "或改用 Excel 题目表",
            extra={"code": "INGEST.NO_QUESTIONS"},
        )

    # ══════════════════════════════════════════════════════════
    #  源文件留档（P0-1）
    # ══════════════════════════════════════════════════════════
    #
    # ★★ 以前这里**什么都不存**：`IngestBatch.file_keys` 建了列、写了
    #   help_text，全项目却**零写入点**；`media` 里 `UPLOAD_SOURCE` 的
    #   kind、扩展名白名单、730 天保留期也都配好了，同样零写入点。
    #   两个配好却没接上的东西，后果是**源文件读完就丢**。
    #
    #   为什么现在必须留：
    #     · 框选切题要按框重裁配图，且要 **300dpi** —— 200dpi 页图上的
    #       细实线/虚线已经糊了，而"虚实线画错"正是制图题的考点；
    #     · 页图可以从源文件重生成，源文件丢了就只能靠页图凑，不可逆。
    #
    #   ★ 存储失败**不阻断导入**（存储不是导入的前置条件），但也**不静默**：
    #     写一条 `SOURCE_NOT_ARCHIVED` 告警，老师与验收脚本都看得见。
    #     这和「静默降级」那一族的分界线就在这里 —— 降级可以，瞒着不行。
    source_warnings: list[str] = list(render_warnings)
    if source_asset_id is None:
        # ★ 后台化路径已在同步段归档过（`source_asset_id` 传进来了），
        #   这里不再做一遍 —— 同一份字节存两遍会多占一份存储，
        #   而且第二条 asset 的 ref_count 恒为 0，谁也不会清理它。
        source_asset_id = _archive_source(
            org_id=org_id, user=user, filename=filename, data=data,
            warnings=source_warnings)
    # ★ 答案册同理：同步段（`start_batch_async`）已归档时这里直接复用。
    #   直调 `start_batch()` 的验收脚本没有同步段，在这里补一次。
    answer_warnings: list[str] = []
    if answer_data and answer_asset_id is None:
        answer_asset_id = _archive_source(
            org_id=org_id, user=user, filename=answer_filename,
            data=answer_data, warnings=answer_warnings)

    # ★★ E 组（2026-11-03）：把切题阶段算出的「符号插入点」分配到具体
    #   item / 字段，落进 `source_ref.symbol_slots`。标注时按它直接改写题干，
    #   不用重新导入（见 `symbols.apply_text`）。分不到位置的记进批次
    #   warnings —— 「锚文本不唯一」不能静默当 0，否则老师会以为都补好了。
    symbol_per_item, symbol_unmapped = symbol_svc.assign_slots(
        raw_items, list(meta.get("symbol_slots") or []))

    # ══════════════════════════════════════════════════════════
    #  答案文件：匹配并注入（2026-11-09）
    # ══════════════════════════════════════════════════════════
    #
    # ★ 放在这里（切题完成之后、入库校验之前）而不在 `parse_job` 里：
    #   本函数是所有切题出口的**共同下游**，26 处直调 `start_batch()` 的
    #   验收脚本也走它 —— 匹配逻辑放外面，脚本与页面就会跑出两套结果。
    #
    # ★ 顺序也重要：段序（section_index）必须在匹配之前写进 raw，
    #   否则 L1（段 + 题号）拿不到段身份，整份只能靠 L3 顺序对齐。
    # ★ 段序**无条件**写：它不只服务答案匹配，
    #   也顺手补上了 `section_title` 长期为空的那个缺口（独立题从来没人写过它）。
    #   放在 `if answer_data` 里面的话，同一份卷子「传不传答案册」会得到
    #   两套 raw 结构 —— 那是最难解释的一类差异。
    from apps.ingest import answerkey

    answerkey.assign_section_index(raw_items)

    answer_match: dict[str, Any] | None = None
    if answer_data:
        try:
            # ★★ 两步不能省成一步：`read_lines()` 只管「字节 → 文本行」，
            #   `parse_entries()` 才产出 `entries`。直接把它俩的返回值混用
            #   会让 `entries` 恒为空、`matched` 恒为 0，而 `E_EMPTY`
            #   也永远不触发 —— 界面上是一句「已匹配 0/2」，不报任何错。
            read = answerkey.read_lines(answer_data, answer_filename)
            parsed_key = answerkey.parse_entries(read["lines"])
            answer_match = answerkey.match_items(
                raw_items, parsed_key,
                asset_id=answer_asset_id,
                filename=answer_filename,
                source_type=read.get("source_type") or "",
            )
        except answerkey.AnswerKeyError as exc:
            # ★ 不废掉切题结果：题已经切好了，答案册的问题不该让整批白跑。
            #   但**必须**在界面上说清楚是哪一种问题（码 + 人话）。
            answer_match = {
                "file": {"asset_id": answer_asset_id,
                         "filename": answer_filename,
                         "source_type": ""},
                "error": {"code": exc.code, "detail": exc.detail},
            }
            logger.warning("答案文件解析失败 batch=%s code=%s：%s",
                           batch.id if batch else "-", exc.code, exc.detail)
    elif embedded_answer_key and purpose != PURPOSE_MANUAL:
        src_pages = list(embedded_answer_key.get("source_pages") or [])
        base_stem = filename.rsplit(".", 1)[0] if "." in (filename or "") else (filename or "paper")
        emb_name = f"{base_stem}_内嵌参考答案.txt"
        if embedded_answer_key.get("entries"):
            emb_bytes = bytes(embedded_answer_key.get("raw_txt") or b"")
            if emb_bytes:
                answer_asset_id = _archive_source(
                    org_id=org_id, user=user, filename=emb_name,
                    data=emb_bytes, warnings=answer_warnings)
            answer_match = answerkey.match_items(
                raw_items,
                embedded_answer_key,
                asset_id=answer_asset_id,
                filename=emb_name,
                source_type="EMBEDDED_ANSWER_PAGES",
                embedded=True,
                source_pages=src_pages,
            )
        elif embedded_answer_key.get("error"):
            answer_match = {
                "file": {
                    "asset_id": None,
                    "filename": emb_name,
                    "source_type": "EMBEDDED_ANSWER_PAGES",
                    "embedded": True,
                    "source_pages": src_pages,
                },
                "error": embedded_answer_key["error"],
            }
    # ★ 没传答案文件且无内嵌答案页时 `answer_match` 保持 `None` —— 界面据它决定
    #   **整行不渲染**（不是渲染 0/0，见模型字段注释）。

    _tick(STAGE_SAVE, 0, len(raw_items))
    # ★★ 源文件留档（P0-1）：框选切题靠它按 300dpi 重裁配图与重渲染页图。
    #   ★ 结构从「裸 id 数组」升级成「带角色的列表」（2026-11-09）：
    #     试卷与答案册都要留在 `file_keys` 里，而**裸 id 分不出谁是谁** ——
    #     `pages.ensure_page_asset()` 会把答案册当成源文件去渲染页图，
    #     且不报错。旧数据的裸 id 由 `filekeys` 读侧按 PAPER 兼容。
    from apps.ingest import filekeys

    _file_keys = filekeys.append([], source_asset_id, filekeys.ROLE_PAPER)
    if answer_asset_id:
        _file_keys = filekeys.append(
            _file_keys, answer_asset_id, filekeys.ROLE_ANSWER)
    # ★★ Word 渲染件（2026-11-16）：`_extract_docx` 转出来的 PDF 留一份，
    #   否则页图渲染（按需、在 Web 请求里同步跑）每次都要现转 Word ——
    #   老师点开框选页要干等 20 秒，Word 冷启动时更久。
    #   ★ 留档失败**不阻断**：切题结果已经出来了，页图退化成"调用时现转"
    #     （`pages.ensure_page_asset` 会拿原 docx 走一次转换），
    #     但那一步要慢 20 秒，所以必须写一条告警让老师知道。
    #   ★ 真正上传在**抽取之后、切题之前**（见本函数前段 `render_asset_id`）：
    #     视觉兜底要读页图，等不到这里。这一段只负责把它记进 `file_keys`。
    if render_asset_id:
        _file_keys = filekeys.append(
            _file_keys, render_asset_id, filekeys.ROLE_PAPER_PDF)

    with transaction.atomic():
        source_type = _source_type(filename)
        # ★ 扫描版 PDF 的源类型单独记（`PDF_SCANNED`），别和电子版混在一起
        if meta.get("kind") == "PDF_SCANNED":
            source_type = "PDF_SCANNED"
        _batch_kwargs: dict[str, Any] = dict(
            org_id=org_id,
            created_by=user,
            source_type=source_type,
            status=IngestBatchStatus.SEGMENTED,
            purpose=purpose,
            # ★ 只数**题**，不数题组材料头（`kind=group`）：组头不能确认、
            #   不入库，算进来会让「应有题数」永远比入库数多 1，
            #   于是 `HAS_GAP` 永远成立、批次永远赖在待办列表里。
            detected_count=sum(
                1 for x in raw_items if (x.get("kind") or "") != "group"),
            # ★ 源文件留档：框选切题靠它按 300dpi 重裁配图与重渲染页图
            file_keys=_file_keys,
            # ★ 答案文件匹配报告（`None` = 这个批次没有答案文件）
            answer_match=answer_match,
            parse_log={
                "strategy": strategy,
                "attempts": attempts,
                "quality": quality,
                "pages": pages,
                "filename": filename,
                "file_size": len(data),
                # ★ 卷头/考试说明被剔掉的条目（老师问「为什么少了两题」时看这里）
                "dropped_meta": dropped_meta,
                # ★ AI 介入范围（默认只有 assist；其余为老师勾选）
                "ai_scope": scope,
                # ★ AI 实际执行情况：哪些项真调了、跳过/失败的原因
                "ai": ai_meta,
                # ★ 配图归属结果（未归属/跨题风险要在校对页可见）
                "figures": {
                    "count": sum(len(it.get("figures") or [])
                                 for it in raw_items),
                    "issues": list(meta.get("figure_issues") or []),
                },
                # ★ 扫描件/拍照：页面上要提示「校对要更仔细」
                "ocr": bool(meta.get("ocr")),
                # ★ 页面级角色分类（试卷 / 答题卡 / 参考答案）
                "page_roles": page_roles_report,
            },
            # ★★ D2（2026-11-01）：批次头只收**批次级 + 页级**。
            #   逐题的 `NO_ANSWER_Q7` / `OPTION_COUNT_ANOMALY_Q15` 已经由
            #   `segmenter` 的 `merge_warnings()` 写进每道题，见
            #   `quality.top_level_issues()` 的说明 —— 两边不许重叠。
            warnings=top_level_issues(
                list(quality.get("issues") or [])
                + list(meta.get("figure_issues") or [])
                + source_warnings
                + answer_warnings
                # ★ P5：认出来但**位置读不出**的符号（压在图上、落在字中间）。
                #   这些一个字都没补进题干，必须说出来 —— 否则老师看到
                #   「已标注」以为已经补好了。
                + ([f"SYMBOL_TEXT_UNPLACED: {len(meta.get('symbol_unplaced') or [])}"]
                   if meta.get("symbol_unplaced") else [])
                # ★ E 组：符号位图位置读得出、但锚文本在全批里不唯一
                #   （或 0 命中）→ 不落定位，明确记一条，不静默跳过。
                + ([f"SYMBOL_SLOT_UNMAPPED: {symbol_unmapped}"]
                   if symbol_unmapped else [])
            )
            # ★★ 答案文件的「整份不可用」（扫描版 / 一条都解析不出）是**批次级**
            #   事实，而 `top_level_issues()` 只认它自己的前缀白名单 ——
            #   拼在它后面加，不能指望它放行。不加这一条，老师看到的是
            #   「答案文件已上传」+ 一行空白，真因只在日志里。
            + ([f"ANSWER_FILE_{answer_match['error']['code']}: "
                f"{answer_match['error']['detail']}"]
               if (answer_match or {}).get("error") else []),
        )
        if batch is None:
            batch = IngestBatch.objects.create(**_batch_kwargs)
        else:
            # ★ 后台化路径：批次行在同步段就建好了（`UPLOADED`），
            #   这里只把切题结果回填进去。**不新建行** ——
            #   新建会让前端拿到的 `batch_id` 与轮询的那条对不上，
            #   进度条显示「完成」而列表里多出一条空批次。
            for _k, _v in _batch_kwargs.items():
                setattr(batch, _k, _v)
            batch.save(update_fields=[k for k in _batch_kwargs
                                      if k not in ("org_id", "created_by")])

    # ── 题目：分批落库，每批**提交之后**推进一次进度（C4 · 2026-11-04）──
    #
    # ★★ 为什么不把 items 也塞进上面那个大事务：`TaskRun` 的进度是
    #   `qs.update()` 写的，在**未提交的事务里对外部连接不可见**。
    #   切题算法本身是毫秒级（纯文本/几何），真正能被轮询看到的窗口就在这里；
    #   同事务的话前端只能看到「保存题目 0/20」然后一步跳到 100 ——
    #   正是老师说的「进度从 0 直接跳到核对页」。
    #   分批各自提交后，每 800ms 的轮询能真的看到 5/10/15/20。
    #
    # ★ 原子性由补偿保证：中途失败按**本次已创建的 id** 删掉再抛，
    #   不让批次留下半套题（`parse_job` 的 except 会把批次标 FAILED）。
    #   只删本次创建的 id，不按 batch 条件扫 —— 后台路径的批次可能已有
    #   上一轮的数据，按条件删会连带删掉别人。
    # ★ 公式增强在建行之前跑：老师看到的第一眼就该是增强后的文本，
    #   而不是「先看错的、再被悄悄改一遍」。
    # ★★ L0（2026-11-10）：`meta["formula_lexicon"]` 是「哪几个字是上下标」
    #   的**确定性**答案（来自 PDF span 的字号与基线）。文本层 PDF 才有；
    #   OCR 通道是空 dict，传下去等于旧行为 —— 这里不做任何推测补全。
    _enhance_formulas(raw_items, lexicon=meta.get("formula_lexicon") or None)

    total_items = len(raw_items)
    save_chunk = 5
    created_ids: list[int] = []
    try:
        for start in range(0, total_items, save_chunk):
            stop = min(start + save_chunk, total_items)
            rows = [
                IngestItem(
                    org_id=org_id, batch=batch, seq=i,
                    raw_segment=raw_items[i - 1],
                    status=IngestItemStatus.PENDING,
                    source_ref={
                        **(raw_items[i - 1].get("source_ref") or {}),
                        "page": raw_items[i - 1].get("page") or 1,
                        # ★ E 组：没有定位的 item 也写空列表，明确「算过、没有」，
                        #   而不是让 `get()` 返回 None 被当成「存量老批次」。
                        "symbol_slots": symbol_per_item[i - 1],
                        # ★★ G 组：切题结果的**不可变快照**（训练样本的 ground truth）。
                        #   见 `_seg_snapshot()`：没有它，「系统当时切成了什么」
                        #   只能读当前 `raw_segment`，而老师早就改过题干与配图 ——
                        #   于是训练页的 `before` 是**改后**的文本，
                        #   「漏切 / 切碎了」这类判定全部失真（且全程不报错）。
                        "seg_snapshot": _seg_snapshot(raw_items[i - 1]),
                    },
                    confidence=None,
                )
                for i in range(start + 1, stop + 1)
            ]
            with transaction.atomic():
                IngestItem.objects.bulk_create(rows)
            created_ids.extend(int(x.pk) for x in rows if x.pk)
            _tick(STAGE_SAVE, stop, total_items)
    except Exception:
        if created_ids:
            IngestItem.objects.filter(pk__in=created_ids).delete()
        raise

    # ★ 页表：行 + bbox 落库，框选才能"吸附"，也不必每次重跑 OCR。
    #   `asset` 留空 —— 页图按需渲染（见 `pages.ensure_page_asset`）。
    # ★ 页表：横版双栏拆页或视觉管线已产出单栏页图时，以 vision_pages_meta 为唯一事实源，
    #   确保 IngestPage 与 item.page / bbox_px / stem_bbox 完全同源对齐。
    if vision_pages_meta and (len(vision_pages_meta) != len(page_rows) or any(vp.get("asset_id") for vp in vision_pages_meta)):
        with transaction.atomic():
            IngestPage.objects.bulk_create([
                IngestPage(
                    batch=batch,
                    page_no=int(vp["page_no"]),
                    asset_id=vp.get("asset_id"),
                    lines=vp.get("lines") or [],
                    symbols=[],
                    dpi=int(vp.get("dpi") or OCR_DPI),
                    width=int(vp.get("width") or 0),
                    height=int(vp.get("height") or 0),
                )
                for vp in sorted(vision_pages_meta, key=lambda x: int(x["page_no"]))
            ])
    elif page_rows:
        # ★★ 行内符号（P5）：与行表**同一次**落库。只活在
        #   `extract_lines` 的返回值里，落库之后再没有第二处拿得到
        #   「这个符号在哪一页的哪个位置」——不落，老师就永远看不到
        #   卷面上有 15 个 φ 等着标注。
        page_symbols = symbol_svc.persist_pages(
            runs=meta.get("formula_runs") or [],
            pages_present=set(page_rows))
        with transaction.atomic():
            IngestPage.objects.bulk_create([
                IngestPage(
                    batch=batch, page_no=no, lines=rows,
                    symbols=page_symbols.get(no) or [],
                    dpi=OCR_DPI,
                    width=(vision_page_sizes.get(no) or (0, 0))[0],
                    height=(vision_page_sizes.get(no) or (0, 0))[1],
                )
                for no, rows in sorted(page_rows.items())
            ])
    elif vision_page_sizes:
        with transaction.atomic():
            IngestPage.objects.bulk_create([
                IngestPage(
                    batch=batch, page_no=no, lines=[],
                    symbols=[], dpi=OCR_DPI, width=wh[0], height=wh[1],
                )
                for no, wh in sorted(vision_page_sizes.items())
            ])

    # ══════════════════════════════════════════════════════════
    #  G4 · 投递后台（切题已经同步做完，这里只是「交出去」）
    # ══════════════════════════════════════════════════════════
    #
    # ★★ G3 的「勾了生成解析就在识别阶段生成」没有作废，只是**执行者换了**：
    #   以前是这里同步调 `ai_rewrite.explain_items(...)`，一题 30–60s，
    #   40 题就是老师盯着一个转圈的页面。现在由 `ai_job` 在后台逐题写
    #   `IngestItem.raw_segment`（与入库无关），前端轮询进度。
    #   以前 `apply_batch` 只在「仍为空」时兜底的口径不变。
    #
    # ★★ 必须投在 `transaction.atomic()` **外面**，且等它提交完：
    #   线程用的是**另一条数据库连接**，事务内的行它看不见。投早了，
    #   后台第一句 `IngestBatch.objects.filter(pk=...)` 就是 None，
    #   报「批次不存在」—— 一道题都没补，而 HTTP 那边 200。
    #
    # ★ 为什么用 `on_commit` 而不是直接调：这里是 autocommit，两者等价；
    #   但若将来给视图加上 `ATOMIC_REQUESTS`、或在外层包一层 atomic，
    #   直接调就会踩上面那个坑。
    job_meta: dict[str, Any] = {"run_id": None, "submitted": False,
                                "actions": [], "error": ""}
    if job_actions and purpose != PURPOSE_MANUAL:
        _teacher_id = getattr(user, "id", None)
        _batch_id = batch.id

        def _submit_job() -> None:
            res = ai_job.submit(
                org_id=org_id, batch_id=_batch_id,
                teacher_id=_teacher_id, actions=job_actions)
            job_meta.update({
                "run_id": res.get("run_id"),
                "submitted": bool(res.get("submitted")),
                "actions": list(job_actions),
                "error": res.get("error") or "",
            })
            if not res.get("submitted"):
                # ★ 投递失败**不吞**：写进批次日志，老师在校对页能看见
                #   「AI 没跑起来，可以手动重跑」，而不是等半天什么都没发生。
                _b = IngestBatch.objects.filter(pk=_batch_id).first()
                if _b is not None:
                    _log2 = dict(_b.parse_log or {})
                    _log2["ai_job"] = {"submitted": False,
                                       "error": res.get("error") or "未投递",
                                       "actions": list(job_actions)}
                    _b.parse_log = _log2
                    _b.save(update_fields=["parse_log"])

        transaction.on_commit(_submit_job)

    # ★ 有 AI 动作时最后一格是「AI 增强」，由前端接着轮询 `ai-progress/`；
    #   没有就直接完成。★ 不许在这里假装 AI 已经跑完 ——
    #   「进度条 100% 但答案还没来」就是这么来的。
    _tick(STAGE_AI if job_actions and purpose != PURPOSE_MANUAL else STAGE_DONE,
          0, 0)
    return {
        "batch_id": batch.id,
        "purpose": purpose,
        "detected": len(raw_items),
        #: 页数。框选录入靠它决定画布要翻几页；题库导入也可用来提示「这是一份 6 页卷」
        "pages": pages,
        "strategy": strategy,
        "warnings": top_level_issues(
            list(quality.get("issues") or [])
            + list(meta.get("figure_issues") or [])),
        "items": [{**raw, "seq": i} for i, raw in enumerate(raw_items, 1)],
        #: ★ G4：AI 已交给后台。前端据此**立刻**显示「AI 处理中 0/N」，
        #:   而不是等响应里出现答案 —— 那要等 AI 跑完，就是原来的同步。
        #:   `actions` 为空 = 老师没勾 AI，界面不该显示进度条。
        #:   ★ `items[].answer/explanation` 此刻多半是空的，这是**预期**，
        #:     不是丢数据：后台补完由 `GET batches/{id}/ai-progress/` 通知。
        "ai_job": job_meta,
        #: ★ 答案文件匹配报告（`None` = 没传答案文件）。同步路径直调本函数时
        #:   验收脚本读它；HTTP 路径读 `batch.answer_match`（同一份数据）。
        "answer_match": answer_match,
    }


# ── 题组（分析题/材料题/计算题）预扫描 ──
#
# ★★ 为什么必须在**切题之前**做：
#   切题层把 `（1）` 也当成题号（`QUESTION_PATTERN_DEFS` 第 3/4 条），
#   于是 `1. 识读零件图…（1）…（2）…` 会被拆成「1. 大题干」与
#   「（2）…」，小题还会因为 seq 回退被并进上一题 —— 实测得到 3 道
#   互不相干的题，而正确结果是「1 道题组 + 3 道小题」。
#   所以先按行扫出「分析题大题 + (n) 小题」整块，从切题输入里摘掉。
#
# ★★ 2026-10-18 修复三件事：
#   ① `in_section` 进入后**再也不退出**：分析/计算大题之后的判断题、
#      选择题会被这个通道吞掉（没有 (n) 小题时整段消失）。现在遇到
#      任意新大题标题就 flush 并退出。
#   ② 计算题常常**没有 (1)(2) 小题**，旧实现 flush 时直接丢弃。
#      现在没有小题就落成一道独立的 CALCULATION 题，保留题干与作答区。
#   ③ 小题的「答案/解析/选项」以前都被并进题干。现在逐行解析，
#      与选项/答案逻辑兼容。

_GROUP_SECTION_RE = re.compile(
    r"^\s*[一二三四五六七八九十]+\s*[、.．]\s*.{0,30}"
    r"(分析|材料|识图|读图|综合|简答|计算)")
_TOP_Q_RE = re.compile(
    r"^\s*(?:[（(]\s*[)）]\s*)?(\d{1,2})\s*[.、．]\s*(\S.*)$")

#: 非锚定的 `(1)` `（2）` 编号扫描（R2 · 2026-11-02）。
#:
#: ★★ 为什么不能用 `^\s*[（(]\s*(\d{1,2})\s*[）)]\s*(\S.*)$` + `re.match`：
#:   正则带 `^\s*`，`re.match` 只能吃**行首那一个**子问。
#:   而真卷里两列排布很常见：
#:     `（1）读数______          （2）读数______`
#:   一行两个空、共四行 = 8 个空，用 match 只能切出 4 个，
#:   剩下 4 个空连告警都没有（它们被当成第一个子问的题干尾巴）。
#:   ★ 用 `[（(]\s*(\d{1,2})\s*[）)]` 而不是宽松的 `[（(].*?[）)]`：
#:     `(每空1分，共8分)` 括号里是文字，不该被子问扫描吃掉。
_SUB_Q_SCAN = re.compile(r"[（(]\s*(\d{1,2})\s*[）)]")


def _scan_sub_questions(
    line: str,
) -> list[tuple[int, str, float, float]]:
    """一行里的全部 `(N) 文本` 子问 → `[(题号, 文本, 起比例, 止比例), …]`。

    返回空列表表示「这一行不是子问行」。判据两条：
      ① 行内至少有一个 `(数字)`；
      ② **第一个** `(数字)` 之前只有空白 —— 否则这是正文里引用了
         「如图（1）所示」之类，不是子问。

    ★ 比例（0~1）用于把整行 bbox 按字符位置切成每段各一份：
      两列并排的两个子问必须各有自己的 bbox，否则配图会把两张图
      全绑到第一个空上（两个空共用整行 bbox = 同一 y 区间）。
    """
    hits = list(_SUB_Q_SCAN.finditer(line))
    if not hits:
        return []
    if line[: hits[0].start()].strip():
        return []
    n = max(len(line), 1)
    out: list[tuple[int, str, float, float]] = []
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(line)
        text = line[m.end():end].strip()
        if not text:
            # 只有编号没有内容（如单独一行「（3）」）—— 不当子问，
            # 否则会产生一条「题干为空」的题，入库时才报错。
            continue
        out.append((
            int(m.group(1)), text,
            m.start() / n, end / n,
        ))
    return out


def _slice_bbox(
    base: Any, f0: float, f1: float,
) -> list[float] | None:
    """把整行 bbox 按字符比例 `[f0, f1)` 切出一段（x 方向）。

    ★ 估算而非精确：PDF 抽行的 bbox 只有一个整体框，没有逐字坐标。
      对「左右并排两个子问」足够（误差远小于半个框）；
      不追求字符级精度，因为这里只用于配图归属的 y/重叠判断。
    """
    if not isinstance(base, (list, tuple)) or len(base) != 4:
        return None
    try:
        bx0, by0, bx1, by1 = (float(v) for v in base)
    except (TypeError, ValueError):
        return None
    span = bx1 - bx0
    return [
        round(bx0 + f0 * span, 2), round(by0, 2),
        round(bx0 + f1 * span, 2), round(by1, 2),
    ]

#: 材料文本里出现这些词 → 整题宿主是**作图/识图题**（`DRAWING`）。
#:
#: ★★ 为什么必须看材料而不只看标题（4392 实测）：
#:   同一道大题标题「三、分析、作图、计算题」下面挂着两组题 ——
#:   一组是螺旋压力机（计算），一组是「识读零件图」（识图）。
#:   只看标题，`_special_section_profile()` 因为「计算」在前面命中，
#:   两组都成了 `CALCULATION`；识读零件图被判成计算题，答案口径、组卷、
#:   判分全部走错分支，而且**不报错**。
#: ★ 不收「如图」：计算题也写「如图 6-2-10 所示」，收了会把计算题误判成作图。
_DRAWING_HOST_KEYS = ("识读", "读图", "零件图", "装配图", "剖视图", "三视图")


def _host_type_of_block(
    block: dict[str, Any], fallback: str = "ANALYSIS",
) -> str:
    """整题的宿主题型（`ANALYSIS` / `CALCULATION` / `DRAWING`）。

    判据顺序：**材料说的形态** > 大题标题给的类型 > `fallback`。
    `fallback` 供「没有小题的独立题」用：它们没有 `group_kind`，
    退回去应取自身已判出的题型，而不是一律 ANALYSIS。
    """
    from apps.common.constants import SUB_QUESTION_HOST_TYPES

    stem = str(block.get("stem") or "")
    if any(k in stem for k in _DRAWING_HOST_KEYS):
        return "DRAWING"
    kind = str(block.get("group_kind") or "")
    if kind in SUB_QUESTION_HOST_TYPES:
        return kind
    return fallback if fallback in SUB_QUESTION_HOST_TYPES else "ANALYSIS"


#: 特殊大题 → `(题组类型, 无小题时的题型)`
def _special_section_profile(title: str) -> tuple[str, str]:
    t = title or ""
    if "计算" in t:
        return "CALCULATION", "CALCULATION"
    if "分析" in t:
        return "ANALYSIS", "ANALYSIS"
    if "识图" in t or "读图" in t:
        return "DRAWING", "DRAWING"
    if "简答" in t:
        return "ANALYSIS", "SHORT_ANSWER"
    if "材料" in t or "综合" in t:
        return "MATERIAL", "SHORT_ANSWER"
    return "MATERIAL", "SHORT_ANSWER"


def _extract_group_blocks(
    lines: list[str],
    page_of: list[int],
    line_y: list[float] | None = None,
    line_bboxes: list[list[float]] | None = None,
) -> tuple[list[str], list[int], list[float], list[list[float]],
           list[int], list[dict[str, Any]]]:
    """从行流里摘出「分析题/计算题：大题 + (1)(2) 小题」。

    返回 `(剩余行, 剩余页码, 剩余 y, 剩余 bbox, 剩余原始行号, 块)`。

    块有两种：
      · `{"kind": "group", "stem", "page", "children": [...], ...}`
        —— 有 (1)(2) 小题，落成题组 + 小题；
      · `{"kind": "single", "stem", "qtype", "options", "answer", ...}`
        —— 没有小题（计算题最常见），落成一道独立题。

    ★ 只认「分析/材料/识图/综合/简答/计算」这类大题下的题；
      其它大题（单选/判断/填空）一律不进这个通道 —— 它们有选项，
      走切题正则更准。
    """
    from apps.ingest.patterns import (
        match_answer,
        match_explanation,
        match_group_title,
        match_option,
    )

    y_of = line_y or []
    bbox_of = line_bboxes or []
    kept_lines: list[str] = []
    kept_pages: list[int] = []
    kept_y: list[float] = []
    kept_bbox: list[list[float]] = []
    # ★ 保留「剩余行 → 原始行号」的映射：切题后的 source_line 是剩余行下标，
    #   而图注/选项字母/分组记录的是原始下标。不映射会把判断题排到分析题中间。
    kept_orig: list[int] = []
    blocks: list[dict[str, Any]] = []

    in_section = False
    group_kind = "MATERIAL"
    single_type = "SHORT_ANSWER"
    section_title = ""
    pending_intro: list[str] = []
    #: `pending_intro` 第一行的原始行号。★ 必须记：无主序号的题组
    #: （「四、分析题」+ 一段说明 + (1)(2)）要用**说明那一行**做题干，
    #: 它的 y/page 才是题组的真实起点。拿第一句子问的 y 当起点，
    #: 题组上方那张图就落到 y0 之外，配图又回到「向上吸上一题」。
    pending_start: int | None = None

    cur: dict[str, Any] | None = None

    def new_cur(line: str, idx: int, page: int) -> dict[str, Any]:
        return {
            "stem": line,
            "page": page,
            "line_start": idx,
            "line_end": idx,
            "y": y_of[idx] if idx < len(y_of) else None,
            "bbox": bbox_of[idx] if idx < len(bbox_of) else None,
            "options": [],
            "answer": "",
            "explanation": "",
            "children": [],
            "printed_seq": 0,
            "section_title": section_title,
        }

    def target() -> dict[str, Any] | None:
        if cur is None:
            return None
        return cur["children"][-1] if cur["children"] else cur

    def append_text(line: str, idx: int) -> None:
        nonlocal pending_start
        t = target()
        if t is None:
            if in_section:
                if pending_start is None:
                    pending_start = idx
                pending_intro.append(line)
            else:
                kept_lines.append(line)
                kept_pages.append(page_of[idx] if idx < len(page_of) else 1)
                kept_y.append(y_of[idx] if idx < len(y_of) else 0.0)
                kept_bbox.append(
                    bbox_of[idx] if idx < len(bbox_of) else [0, 0, 0, 0])
                kept_orig.append(idx)
            return
        t["stem"] = (t["stem"] + "\n" + line).strip()
        t["line_end"] = idx

    def flush() -> None:
        nonlocal cur, pending_intro, pending_start
        if cur is None:
            # ★★ 2026-11-02（R1）：原来这里是 `pending_intro = []; return`
            #   —— 整段静默丢弃，不计数、不告警。
            #   批次 2451 的「四、分析题」就是这样消失的：标题、说明、
            #   8 个读数空、8 张图全没了，而界面显示「已切出 44 题」。
            #   现在：段内有说明但没有子问/主序号 → 落成一道独立题。
            intro = "\n".join(pending_intro).strip()
            if intro:
                src = pending_start if pending_start is not None else 0
                blocks.append({
                    "kind": "single",
                    "stem": intro,
                    "page": page_of[src] if src < len(page_of) else 1,
                    "line_start": src,
                    "line_end": src,
                    "y": y_of[src] if src < len(y_of) else None,
                    "bbox": bbox_of[src] if src < len(bbox_of) else None,
                    "qtype": single_type,
                    "options": [],
                    "answer": "",
                    "explanation": "",
                    "printed_seq": 0,
                    "section_title": section_title,
                })
            pending_intro = []
            pending_start = None
            return
        children = cur["children"]
        if children:
            blocks.append({
                "kind": "group",
                "stem": "\n".join(
                    [x for x in ([*pending_intro, cur["stem"]]) if x]
                ).strip(),
                "page": cur["page"],
                "line_start": cur["line_start"],
                "line_end": max(
                    [cur["line_end"]] + [c["line_end"] for c in children]),
                "y": cur.get("y"),
                "bbox": cur.get("bbox"),
                "group_kind": group_kind,
                "printed_seq": cur.get("printed_seq"),
                "section_title": cur.get("section_title") or section_title,
                "children": children,
            })
        else:
            blocks.append({
                "kind": "single",
                "stem": "\n".join(
                    [x for x in ([*pending_intro, cur["stem"]]) if x]
                ).strip(),
                "page": cur["page"],
                "line_start": cur["line_start"],
                "line_end": cur["line_end"],
                "y": cur.get("y"),
                "bbox": cur.get("bbox"),
                "qtype": single_type,
                "options": cur["options"],
                "answer": cur["answer"],
                "explanation": cur["explanation"],
                "printed_seq": cur.get("printed_seq"),
                "section_title": cur.get("section_title") or section_title,
            })
        cur = None
        pending_intro = []
        pending_start = None

    for idx, raw in enumerate(lines):
        line = raw.strip()
        page = page_of[idx] if idx < len(page_of) else 1
        if not line:
            continue

        title = match_group_title(line)
        if title is not None:
            flush()
            in_section = bool(_GROUP_SECTION_RE.match(line))
            section_title = title
            if in_section:
                group_kind, single_type = _special_section_profile(line)
            # 大题标题始终留给常规切题层：它能据此推断题型
            kept_lines.append(line)
            kept_pages.append(page)
            kept_y.append(y_of[idx] if idx < len(y_of) else 0.0)
            kept_bbox.append(
                bbox_of[idx] if idx < len(bbox_of) else [0, 0, 0, 0])
            kept_orig.append(idx)
            continue

        if not in_section:
            kept_lines.append(line)
            kept_pages.append(page)
            kept_y.append(y_of[idx] if idx < len(y_of) else 0.0)
            kept_bbox.append(
                bbox_of[idx] if idx < len(bbox_of) else [0, 0, 0, 0])
            kept_orig.append(idx)
            continue

        # ── 子问 `(1)(2)…`（R1 + R2）──
        subs = _scan_sub_questions(line)
        if subs:
            if cur is None:
                # ★★ R1（2026-11-02）：没有主序号的题组。
                #   真卷里「四、分析题」下面经常直接给一段说明 +
                #   （1）（2）……，完全没有 `1. 2.` 主序号。
                #   旧实现要求 `cur is not None` 才收子问，而 cur 只能由
                #   `_TOP_Q_RE`（主序号）创建 —— 于是整段无处可挂，
                #   最后被 `flush()` 的 `cur is None` 分支清空。
                #   现在：用已累积的说明文字自建题干。
                #   ★ 题组的 page/y 取**说明首行**（pending_start），
                #     不是第一句子问那一行 —— 见 pending_start 的注释。
                intro = "\n".join(pending_intro).strip()
                src = pending_start if pending_start is not None else idx
                cur = new_cur(
                    intro or section_title, src,
                    page_of[src] if src < len(page_of) else page)
                pending_intro = []
                pending_start = None
            base_bbox = bbox_of[idx] if idx < len(bbox_of) else None
            for psq, text, f0, f1 in subs:
                cur["children"].append({
                    "stem": text,
                    "page": page,
                    "line_start": idx,
                    "line_end": idx,
                    "y": y_of[idx] if idx < len(y_of) else None,
                    # ★ 一行两个子问各拿半幅 bbox：共用整行会让配图
                    #   把两张图都判给第一个空（y 区间完全一样）。
                    "bbox": _slice_bbox(base_bbox, f0, f1),
                    "options": [],
                    "answer": "",
                    "explanation": "",
                    "printed_seq": psq,
                })
            continue

        m_top = _TOP_Q_RE.match(line)
        if m_top:
            flush()
            cur = new_cur(m_top.group(2).strip(), idx, page)
            cur["printed_seq"] = int(m_top.group(1))
            continue

        if cur is None:
            # 大题标题与第一道题之间的材料/说明。
            # ★ 走 `append_text` 而不是直接 append：起点行号（pending_start）
            #   只有那一处会记，绕过它 → 题组的 y/page 会退化成「第一句子问」，
            #   题组上方的配图就又落到 y0 之外。
            append_text(line, idx)
            continue

        opt = match_option(line)
        if opt is not None:
            t = target()
            labels = [o["label"] for o in (t or {}).get("options", [])]
            if t is not None and opt["label"] not in labels:
                t["options"].append(opt)
                t["line_end"] = idx
                continue
        ans = match_answer(line)
        if ans is not None:
            t = target()
            if t is not None:
                t["answer"] = ans
                t["line_end"] = idx
                continue
        exp = match_explanation(line)
        if exp is not None:
            t = target()
            if t is not None:
                t["explanation"] = exp
                t["line_end"] = idx
                continue

        # 正文行：有小题追加到最后一小题，否则追加到大题干。
        # ★ 「解：」「答：」等作答区也走这里 —— 必须保留在题干里。
        append_text(line, idx)

    flush()
    return kept_lines, kept_pages, kept_y, kept_bbox, kept_orig, blocks


def _source_type(filename: str) -> str:
    from apps.ingest.extract import detect_source_type

    try:
        return detect_source_type(filename)
    except ExtractError:
        return "DOCX"


# ══════════════════════════════════════════════════════════════
#  配图绑定（PDF 内嵌图片 → 题目）
# ══════════════════════════════════════════════════════════════


#: 判「两栏之间那道缝」的最小宽度（占页宽比例）。
#:
#: ★ 0.03 的依据：批次 2688 的合印页（1068.4pt 宽）中缝是 505→566 = 61pt
#:   （5.7%）；而「行首缩进」造成的假缝通常只有 20–40pt（2–4%）。
#:   取 3% 是为了**宁可漏判分栏，也不要把一栏切成两栏** ——
#:   漏判只是回到旧行为，误判会让同一栏的题互相抢图。
COLUMN_GUTTER_MIN_RATIO = 0.03
#: 竖向切线必须落在页面中部这个相对区间内。太靠边的不可能是栏缝。
COLUMN_CUT_RANGE = (0.30, 0.70)


def _column_cut(
    boxes: list[list[float]],
    page_w: float,
    obstacles: list[list[float]] | None = None,
) -> float | None:
    """一组题目 bbox → 那条「没有被任何题跨过」的竖向切线（没有则 None）。

    ★★ L0 的判据（2026-11-02）：试卷有两种「左右分家」的版式 ——
      **双栏排版**（同一页左右两栏各自连续）与**两页合印**（two-up，
      一个 PDF 页印原卷的两页，中缝在页面正中）。两者对切题器的表现
      完全一样：**同一页上有两条独立的 y 序列**，而
      `_assign_figure_ranges` 把它们当成一条排序，于是每道题的下边界
      都被另一栏的题截断。

      2688 的实测：Q1 的区间被压成 [292,297)（5pt），Q7 压成
      [409,442)、Q35 压成 [460,465)、Q41 压成 [77,78)。区间一扁，
      图就落到别的题名下 —— 这才是「第 7/9/41 题没识别到图」的真因，
      不是图源没抽到（那三题区间内都有内嵌图）。

    ★ 为什么用「切线」而不是「x 间隙聚类」：
      聚类要选阈值与传递规则，稍微一改就把一栏拆成两栏；
      而「存在一条没有被任何题跨过的竖线」是**卷面事实**，
      不成立就返回 None、退回单栏行为，失败方向是安全的。

    ★ 为什么要求两侧各 ≥2 题：只有 1 题的那一侧多半是页眉/页码残留，
      不是一栏。

    ★★ `obstacles` 必须把**配图**也算进去（2026-11-02 实测纠正）：
      题目的 bbox 只是**题干第一行**的宽度，一行常常只占半栏；
      如果只拿题目框判「有没有东西跨过这条线」，一条穿过图片中间的
      切线也会被判成栏缝。2688 第 2 页就踩了这个坑：算出 cut=375.5，
      而第 9 题那张 369pt 宽的图横跨 91–460 —— 于是那张图「跨栏」，
      栏过滤对它失效，又挂回了右栏的第 16 题。
      把配图 bbox 一起当障碍物，切线只能落在真正的空白缝里。
    """
    if len(boxes) < 4 or page_w <= 0:
        return None
    obstacles = obstacles if obstacles is not None else boxes
    lo, hi = page_w * COLUMN_CUT_RANGE[0], page_w * COLUMN_CUT_RANGE[1]
    # ★ 候选切线从**障碍物**（题 + 图）的边界生成，不是只从题目的边界。
    #   题目的 bbox 只有题干第一行宽，真正把一栏撑到 461 的往往是那张图；
    #   只看题的话，p1/p2 会连一个候选都凑不出来（实测 cut=None，
    #   于是整页退回旧行为，第 1/7/9 题又拿不到图）。
    xs0 = sorted({b[0] for b in obstacles})
    xs1 = sorted({b[2] for b in obstacles})
    best: tuple[float, float] | None = None
    for a in xs1:
        for b in xs0:
            if b <= a:
                continue
            gap = b - a
            if gap < page_w * COLUMN_GUTTER_MIN_RATIO:
                continue
            cut = (a + b) / 2.0
            if not (lo <= cut <= hi):
                continue
            # ★ 没有任何东西（题**或图**）跨过这条线 —— 这才是真正的栏缝
            if any(r[0] < cut < r[2] for r in obstacles):
                continue
            left = sum(1 for r in boxes if r[2] <= cut)
            right = sum(1 for r in boxes if r[0] >= cut)
            if left < 2 or right < 2 or left + right != len(boxes):
                continue
            if best is None or gap > best[0]:
                best = (gap, cut)
    return best[1] if best else None


def _page_column_cuts(
    raw_items: list[dict[str, Any]],
    page_widths: dict[int, float] | None = None,
    figures: list[dict[str, Any]] | None = None,
) -> dict[int, float | None]:
    """每页一条竖向切线 → `{page: cut_x | None}`（L0）。

    ★ `figures` 参与「有没有东西跨过这条线」的判定（见 `_column_cut`），
      但不参与「两侧各几道题」的计数 —— 图不是题。
    """
    by_page: dict[int, list[list[float]]] = {}
    for it in raw_items:
        bb = it.get("bbox")
        if not bb or len(bb) != 4:
            continue
        try:
            by_page.setdefault(int(it.get("page") or 1), []).append(
                [float(v) for v in bb])
        except (TypeError, ValueError):
            continue
    fig_by_page: dict[int, list[list[float]]] = {}
    for fig in figures or []:
        bb = fig.get("bbox")
        if not bb or len(bb) != 4:
            continue
        try:
            fig_by_page.setdefault(int(fig.get("page") or 1), []).append(
                [float(v) for v in bb])
        except (TypeError, ValueError):
            continue
    widths = page_widths or {}
    out: dict[int, float | None] = {}
    for page, boxes in by_page.items():
        out[page] = _column_cut(
            boxes, float(widths.get(page) or 0.0),
            obstacles=boxes + fig_by_page.get(page, []))
    return out


def _assign_figure_ranges(
    raw_items: list[dict[str, Any]],
    page_heights: dict[int, float],
    page_widths: dict[int, float] | None = None,
    page_cuts: dict[int, float | None] | None = None,
) -> list[dict[str, Any]]:
    """给每道题算**真实 y 范围**（配图归属用）。

    ★ 题目的下边界 = **同一栏**下一道题的起始 y。
    ★★ L0（2026-11-02）：从「同页下一题」改成「**同栏**下一题」。
      双栏/合印页上同一页有两条独立的 y 序列，按页排序会让每道题的
      下边界被另一栏的题截断（2688：Q1 只剩 5pt、Q7 剩 33pt、Q41 剩 1pt），
      图于是被判给邻栏的题 —— 这是「第 7/9/41 题没识别到图」
      「第 2 题吞了第 7 题的图」的直接机制。
      单栏页检测不到切线 → `_col` 全为 0 → 行为与改前**完全一致**。
    """
    by_page: dict[int, list[dict[str, Any]]] = {}
    for it in raw_items:
        page = int(it.get("page") or 1)
        y0 = it.get("y0")
        if y0 is None:
            continue
        try:
            y0 = float(y0)
        except (TypeError, ValueError):
            continue
        it["_y0"] = y0
        by_page.setdefault(page, []).append(it)

    # ★ 切线由调用方（`_bind_figures`）一次算好传进来：它要把配图也当障碍物，
    #   而这里是「只有题」的视角 —— 两边各算一次会得到不同的切线。
    cuts = page_cuts if page_cuts is not None else _page_column_cuts(
        raw_items, page_widths)

    def _side_of(it: dict[str, Any], cut: float | None) -> int | None:
        if cut is None:
            return 0
        bb = it.get("bbox")
        if not bb or len(bb) != 4:
            return None
        try:
            x0, x1 = float(bb[0]), float(bb[2])
        except (TypeError, ValueError):
            return None
        if x1 <= cut:
            return 0
        if x0 >= cut:
            return 1
        return None  # 跨栏（整行标题之类）：两边都算，别硬塞

    def _assign(seq: list[dict[str, Any]], page_h: float) -> None:
        seq.sort(key=lambda r: float(r["_y0"]))
        for i, it in enumerate(seq):
            nxt = seq[i + 1] if i + 1 < len(seq) else None
            y1 = (float(nxt["_y0"]) - 0.1 if nxt is not None else page_h)
            it["_y1"] = max(float(it["_y0"]) + 1.0, y1)

    for page, rows in by_page.items():
        cut = cuts.get(page)
        page_h = float(page_heights.get(page) or 0)
        if page_h <= 0:
            page_h = max(float(it["_y0"]) for it in rows) + 80.0
        for it in rows:
            it["_col"] = _side_of(it, cut)
        if cut is None:
            _assign(rows, page_h)
        else:
            for side in (0, 1):
                _assign([r for r in rows if r["_col"] == side], page_h)
            # ★ 跨栏或没有 bbox 的题：退回「全页一条 y 序列」，
            #   它们本来就无法判栏，硬塞进某一栏只会更错。
            _assign([r for r in rows if r["_col"] is None], page_h)

    return [
        {
            "index": i,
            "page": int(it.get("page") or 1),
            "y0": it.get("_y0"),
            "y1": it.get("_y1"),
            "col": it.get("_col"),
            "line_start": it.get("source_line", -1),
            "line_end": it.get("line_end", -1),
            "printed_seq": it.get("printed_seq") or 0,
            "kind": it.get("kind") or "single",
            "qtype": it.get("qtype") or "",
            "options": it.get("options") or [],
        }
        for i, it in enumerate(raw_items)
    ]


#: C1 · 自动拆分的达标判据（★ 阈值只有这一份）。
#:
#: ★★ 为什么「字母是唯一无歧义的分块依据」：
#:   块数对上了但字母与块序**矛盾**时按顺序落 A/B/C/D，卷面上缺 B 的拼图
#:   （只有 A/C/D 三图）会把 C 的图挂到 B 上 —— 老师看到的是
#:   「四张图都有、全挂上了」，错在哪一张他根本无从判断。
#:   宁可**不拆**、保持原图 + 「待确认」，让老师在素材管理页自己拆。
#:   ★ 这与「不许为了自动化率把不确定的也拆了」是同一条：
#:     四张错图比一张原图难修得多。
#:
#: ★★★ 2026-11-06（第八轮）补一条**窄路**：字母一个都没认出来（OCR 没把
#:   卷面上的 A/B/C/D 识成文字行，实测批次 6039 的 8 张选项拼图全这样），
#:   但空白带切出的块**排成一个填满的网格、块数等于选项数** —— 此时
#:   「阅读顺序 = 卷面顺序」不是猜的，是网格本身给出的：四个格子填满
#:   一行/一宫，就没有第二种排法。判据见 `_auto_order_labels()`，
#:   三条否决（字母与顺序矛盾 / 块数≠选项数 / 差一块或大小悬殊）任一命中
#:   就退回「原图 + 待确认」，交老师手动。
#:   ★ 与上面那条不冲突：上面否决的是「有字母证据且矛盾」，这里补的是
#:     「没有任何字母证据、但排布自身唯一」。
AUTO_SPLIT_MIN_BLOCKS = 2

#: 按阅读顺序补字母的块数上限。中职卷选项最多 A–D；E 及以后一律交老师 ——
#: 超过 4 块的「选项图组」多半是「四个选项 + 若干碎片」，顺序不可信。
OPTION_ORDER_MAX_BLOCKS = 4

#: 网格里最大块 / 最小块的**面积比**上限。超了说明混进了碎片
#: （一条边线、一个箭头、一段下划线），它们照样能把网格「填满」。
#: 依据：四个选项图是同一套版复制四份，实测面积比多在 1.5 以内；
#: 碎片与正常图差一个数量级。6 是「明显不同一档」的位置。
OPTION_ORDER_MAX_AREA_RATIO = 6.0

#: 拆出来的每张图记多少置信度 —— 按**字母是怎么来的**分档。
#: ★ 不许都写 0.9：`LAYOUT_ORDER` 是「按格子顺序推的」，
#:   与「字母印在图上、OCR 认得」不是一个可信度。界面与 `attach_debug`
#:   都按这个值分档，写平了就等于把推断说成识别。
_SPLIT_CONFIDENCE = {
    "LETTER": 0.90,           # 卷面字母 + 一对一配对
    "LETTER_POSITION": 0.85,  # 认出部分字母，其余按位置补齐
    "LAYOUT_ORDER": 0.80,     # 一个字母都没有，按填满网格的顺序
    "EVEN_ORDER": 0.70,       # 均分猜边界，顺序补字母
}


def _even_split_count(
    *, item: dict[str, Any], meta: dict[str, Any],
    img: dict[str, Any], im,
) -> int:
    """D 组闸门：这张「选项图组」能不能按 N 均分。返回 `0` = 不确定，别拆。

    ★★ 四道闸门缺一不可（顺序即优先级）：
      1. **选择题**：判断题只有对/错，等分没有意义；
      2. **选项文字为空**：有文字就说明图不是选项。这条与
         `figures._plan_blank_option_figures` 共用同一个判据，不另写一套；
      3. **A–D 字母齐全且数量为 2 或 4**：字母是卷面上**印出来的**，
         比宽高比硬得多，也是「分几块」唯一无歧义的来源；
      4. **宽高比 ≥ `MONTAGE_ASPECT_MIN`**：窄高图不是并排选项。

    ★★ 不知道 N 就**不拆**：「按比例平均分割」在 N 未知时不是修复，
      是把一张图切成 2 块还是 4 块的赌博 —— 两种都可能错，而且错了在
      界面上看不出来（切出来的每一块都是图）。4392 第 6 题选项全空、
      字母也没认全，就走「不拆 + 待确认」这条，并写明原因。
    """
    from apps.ingest.figures import MONTAGE_ASPECT_MIN
    from apps.ingest.figures import _options_blank_choice  # noqa: SLF001

    qtype = str(item.get("qtype") or "").upper()
    if qtype not in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
        return 0
    if not _options_blank_choice(item):
        return 0

    bb = img.get("bbox") or [0, 0, 0, 0]
    letters = _meta_option_letters(
        meta, page=int(img.get("page") or 1),
        x0=float(bb[0]), y0=float(bb[1]),
        x1=float(bb[2]), y1=float(bb[3]))
    # ★ 键名是 `text`（不是 `label`）—— 见 `_meta_option_letters()` 的返回。
    #   写成 `label` 会一个字母都取不到 → 闸门恒不通过 → 等分永远不发生，
    #   而全程不报错（正是本项目最常见的那类静默降级）。
    got = {str(lb.get("text") or "").upper() for lb in letters}
    want = [c for c in "ABCD" if c in got]
    if len(want) not in (2, 4):
        return 0

    w, h = im.size
    if h <= 0 or (w / float(h)) < MONTAGE_ASPECT_MIN:
        return 0
    return len(want)


def _even_split_rects(im, n: int) -> list[list[float]]:
    """按宽度均分 n 块（**图内 px**）。

    ★ 只在 `_even_split_count()` 通过后调用。均分**不找间隙** ——
      找间隙正是 `split_blocks()` 的工作，它失败了才走到这里。
    """
    w, h = im.size
    step = float(w) / float(n)
    return [[step * k, 0.0, step * (k + 1), float(h)] for k in range(n)]


def _piece_page_rect(
    row: dict[str, Any], im, rect: Iterable[float],
) -> list[float] | None:
    """拆分块（**源图内 px**）→ 页图 px 框（200dpi，与画布同口径）。

    ★★ 为什么必须有这一步（第十轮实测）：
      自动拆分原来只写 `split_rect`（图内 px），**故意不写 `bbox` / `bbox_px`** ——
      因为母图的坐标直接套到子图上会让「调整」预填到母图的位置，比没有更坏。
      但结果是子图**一个页内坐标都没有**：老师点「调整」，界面说
      「这张图没有可用坐标，已切到整页框选：请手动框住它」——
      而他刚才是看着系统把这张图切出来的。切得对却要重框一遍。

    ★ 正确算法是**按比例映射**，不是照抄母框：
      `split_blocks(im)` 给的是源图自身像素，源图渲染 dpi 与页图 dpi 不同
      （母图 300dpi、页图 200dpi），所以先算 `缩放 = 母框宽 / 源图宽`，
      再平移到母框左上角。少乘这个比例，切出来的框会差 1.5 倍。

    ★ 母图本身没有 `bbox_px`（老批次）→ 返回 `None`，界面照旧提示手动框选。
      不猜、不用 `split_rect` 充数（单位不同，看起来像个框但位置是错的）。
    """
    box = row.get("bbox_px")
    if not (isinstance(box, (list, tuple)) and len(box) == 4):
        return None
    try:
        x0, y0, x1, y1 = [float(v) for v in box]
        w = float(getattr(im, "width", 0) or 0)
        h = float(getattr(im, "height", 0) or 0)
        if w <= 0 or h <= 0:
            return None
        sx = (x1 - x0) / w
        sy = (y1 - y0) / h
        a, b, c, d = [float(v) for v in rect]
        return [round(x0 + a * sx, 1), round(y0 + b * sy, 1),
                round(x0 + c * sx, 1), round(y0 + d * sy, 1)]
    except (TypeError, ValueError):
        return None


def _pt_from_px(rect: Any) -> list[float] | None:
    """页图 px（200dpi）→ PDF 点。`bbox` 是**点**、`bbox_px` 是**像素**，
    两个口径同时落库，`source_ref` / 导出 / 画布各取所需，谁都不用自己乘 2.778。"""
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    try:
        from apps.ingest.pages import px_per_pt

        k = px_per_pt()
        return [round(float(v) / k, 2) for v in rect]
    except (TypeError, ValueError, ZeroDivisionError):
        return None


#: 等分闸门没过时给老师看的原因。★ 只有一处文案，界面与基线导出共用。
EVEN_GATE_REASON = (
    "空白带切不出，且无法确定分成几块"
    "（需要：选择题 + 选项无文字 + A–D 字母齐全 + 宽高比≥2）。"
    "请在裁剪里手动框选")


def _split_decision(
    *,
    item: dict[str, Any],
    meta: dict[str, Any],
    img: dict[str, Any],
    im,
    attach: str,
    block_count: int,
) -> tuple[str, int, str]:
    """**只做决策**：返回 `(kind, even_n, reason)`，不切图、不落库、不上传。

    kind ∈ `NONE` / `AUTO_SPLIT` / `EVEN_SPLIT` / `SKIPPED_EVEN_GATE`。

    ★★ 为什么要抽出来：`export_ingest_baseline.py` 要在**只读**前提下写出
      每张图的 `auto_split`。它不能调 `_maybe_auto_split()` —— 那条路会
      `MediaService.upload_directly()` 把切出来的图真的传上去，导出基线
      不该产生任何 asset。复制一份 if/else 又必然漂移（本项目最贵的一课）。
      所以判据只留在这里，执行侧与导出侧都调它。
    """
    if attach != "OPTIONS":
        # 「不是选项图组」——不拆，也不该记 SKIPPED（不是被闸门拦的）。
        return ("NONE", 0, "")
    if block_count >= AUTO_SPLIT_MIN_BLOCKS:
        # 空白带切得出：块数由 split_blocks() 现算，不在这里预判。
        return ("AUTO_SPLIT", 0, "")
    n = _even_split_count(item=item, meta=meta, img=img, im=im)
    if n == 0:
        return ("SKIPPED_EVEN_GATE", 0, EVEN_GATE_REASON)
    return ("EVEN_SPLIT", n, "")


def _option_slot_count(item: dict[str, Any]) -> int:
    """本题**应有几个选项**（自动拆分的块数必须等于它）。`0` = 不可知。

    ★ 为什么「没建选项壳子」时返回 4：切题时选项文字若全空，
      `_plan_blank_option_figures` 那一档的题有一条实测形态是
      `options == []`（批次 6039 的 8 道全这样，`_resplit_options`
      还没跑）。中职卷单选/多选固定四项，按 4 记 —— 但这个 4 **只有在
      「块数也是 4」时才被用上**（见 `_auto_order_labels`），
      所以它不是「猜选项数」，是「对齐一个必要前提」。
    """
    opts = [o for o in (item.get("options") or []) if isinstance(o, dict)]
    if opts:
        return len(opts)
    if str(item.get("qtype") or "") in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
        return 4
    return 0


def _grid_read_order(rects: list[list[float]]) -> list[int] | None:
    """这些框排成一个**填满的网格**吗？是则返回阅读顺序（行优先）的下标。

    返回 `None` = 排列不规则，不猜。

    ★★ 「填满」是这里唯一的执行力：行数 × 列数必须**正好等于块数**，
      且每行块数相同、行内互不重叠。少一格就不能按顺序补字母 ——
      「缺 B 的拼图」（A/C/D 三块）在网格上就是「有一个格子空着」，
      此时把 C 的图挂到 B 上是必然的错。
    ★ 面积比再挡一层：碎片（边线/箭头/下划线）也能凑出满格。
    ★ 行内纵向容差用「重叠 ≥ 较小高度的一半」而不是「y 起点相近」：
      选项图高低不齐是常态（视图有高有低），起点差几十 px 仍属同一行。
    """
    n = len(rects)
    if n < 2 or n > OPTION_ORDER_MAX_BLOCKS:
        return None
    areas = [max(1.0, (r[2] - r[0]) * (r[3] - r[1])) for r in rects]
    if max(areas) / min(areas) > OPTION_ORDER_MAX_AREA_RATIO:
        return None

    # ① 分行：与本行首个块纵向重叠 ≥ 较小高度的一半 → 同一行
    rows: list[list[int]] = []
    for i in sorted(range(n), key=lambda k: (rects[k][1], rects[k][0])):
        for row in rows:
            rep = rects[row[0]]
            h = min(rep[3] - rep[1], rects[i][3] - rects[i][1])
            ov = min(rep[3], rects[i][3]) - max(rep[1], rects[i][1])
            if h > 0 and ov / h >= 0.5:
                row.append(i)
                break
        else:
            rows.append([i])

    # ② 每行块数必须一样，且填满（行×列 == 块数）
    cols = len(rows[0])
    if cols * len(rows) != n or any(len(r) != cols for r in rows):
        return None

    # ③ 行内按 x 排，并要求横向互不重叠（重叠 = 切出来的块互相咬）
    order: list[int] = []
    for row in rows:
        xs = sorted(row, key=lambda k: rects[k][0])
        for a, b in zip(xs, xs[1:]):
            if rects[a][2] > rects[b][0]:
                return None
        order.extend(xs)
    return order if len(order) == n else None


def _auto_order_labels(
    *, item: dict[str, Any], blocks: list[dict[str, Any]],
) -> tuple[bool, str, str]:
    """字母没配齐时，能不能**按阅读顺序**补齐 A/B/C…？`(ok, source, why)`。

    `source` 两个取值（都写进 `attach_debug.letter_source`，界面据此换标签文案）：
      · `LETTER_POSITION` —— 已认出**部分**字母且与阅读顺序一致，
        缺的那几块由位置补齐（有真证据，只是不全）；
      · `LAYOUT_ORDER` —— 一个字母都没认出来，靠「填满网格 + 块数 = 选项数」定序。

    ★ 三条否决，任一命中就交老师（原图 + 待确认）：
      ① 块数 ≠ 选项数（少一块/多一块，哪块是哪个字母不可知）；
      ② 块不在一个填满的网格里，或块面积差一个量级；
      ③ 已认出的字母与阅读顺序**矛盾**（2688 第 30 题：2×2 拼图，底部只印
         `C D` 两个字母，一对一落在第 3/4 块上 —— 排布不是从左到右、
         从上到下，按顺序补就会把 C 的图挂到 A 上）。

    ★ 成功时会**就地重排 `blocks`**（阅读顺序）并补 `label`：后续落图按
      列表顺序生成 `OPTION_A..D`，顺序错一处就是四张图全错位。
    """
    n = len(blocks)
    want = _option_slot_count(item)
    if want and want != n:
        return (False, "", f"块数 {n} ≠ 选项数 {want}，无法确定哪块是哪个字母")

    order = _grid_read_order([list(b["rect"]) for b in blocks])
    if order is None:
        return (False, "", f"{n} 块没有排成填满的网格（有空格 / 大小悬殊），"
                           "无法确定顺序")

    ordered = [blocks[i] for i in order]
    has_label = any(str(b.get("label") or "") for b in ordered)
    if has_label:
        for i, b in enumerate(ordered):
            lb = str(b.get("label") or "").upper()
            if lb and lb != "ABCD"[i]:
                return (False, "", "已认出的字母与阅读顺序矛盾"
                                   f"（第 {i + 1} 块是 {lb}），排布不是从左到右"
                                   "、从上到下")

    filled = 0
    for i, b in enumerate(ordered):
        if not str(b.get("label") or ""):
            b["label"] = "ABCD"[i]
            filled += 1
    blocks[:] = ordered
    src = "LETTER_POSITION" if has_label else "LAYOUT_ORDER"
    why = (f"{n} 块排成 {n} 格网格，按阅读顺序补了 {filled} 个字母")
    return (True, src, why)


def _maybe_auto_split(
    *,
    org_id: int,
    user,
    item: dict[str, Any],
    meta: dict[str, Any],
    img: dict[str, Any],
    binding: dict[str, Any],
    block_count: int,
    row: dict[str, Any],
) -> list[dict[str, Any]]:
    """C1/C2 · 选项拼图在切题阶段**直接拆成 N 张并挂 A/B/C/D**。

    返回要落进 `item["figures"]` 的行：
      · 达标 → N 行（`OPTION_A`…），**原图不在其中**（C2）；
      · 不达标 → `[row]`（原图原样保留）；
      · 达标但拆分中途失败 → `[row]` 且 `needs_review=True`
        （★ 整批回滚：不许出现「原图没了、新图只有两张」）。

    ★★ 顺序铁律：**先落新图成功，再移除原图**。
      任何一张新图上传失败就整批放弃，原图必须还在 ——
      残破状态（原图已删、新图不全）没有任何界面能表达，
      老师只会看到「这题的图少了几张」，而不知道少了什么。

    ★★ 可回溯：每张自动拆出的图带 `auto_split=True` +
      `source_figure_ref`（来源图的 asset_id）+ `split_rect`（图内 px 框）
      + `chain_step`（归属判据）。撤销自动拆分靠**这条记录**还原，
      不靠「原图还在」—— 原图按 C2 已经从 `figures` 里移除了。

    ★★★ 2026-11-06（第八轮）改的是「不达标」的定义：字母没认全**不再等于**
      不达标。判据换成 `_auto_order_labels()`（块数 = 选项数 + 填满的网格），
      过了就按阅读顺序补字母、直接拆；没过才退回原图 + 待确认。
      依据是实测：批次 6039 的 8 张选项拼图 4 块切得整整齐齐，只是 OCR
      一个字母都没识出来 —— 那时「待确认」不是谨慎，是把系统的活推给老师。
      代价与边界写在 `_auto_order_labels()` 的三条否决里。
    """
    attach = str(binding.get("attach_point") or "")
    if attach != "OPTIONS":
        return [row]
    data = img.get("data")
    if not data:
        return [row]

    # ── 两道「一题只能有一组选项图」的闸门（2026-11-06）─────────────
    # ★★ 为什么必须有：一题出现两组 OPTION_A~D 时，入库后同一个挂载点
    #   会有两个 `seq`，组卷挑哪张是随机的 —— 而界面上八张图都「挂对了」。
    #   实测批次 6039 第 8 题：两张 4 块拼图，两张都被切过。
    #   ① 本题可切拼图多于一张 → 哪张承担选项不可知，整体让位；
    #   ② 本题**已经有** OPTION_* 图（多张单图按横向顺序挂的，或老师
    #      手工拆过）→ 不再插第二组。
    def _hold(why: str, code: str) -> list[dict[str, Any]]:
        r = dict(row)
        r["needs_review"] = True
        r["attach_debug"] = {
            **(r.get("attach_debug") or {}),
            "auto_split": code,
            "auto_split_reason": why,
        }
        return [r]

    group = int((binding.get("debug") or {}).get("option_group_size") or 0)
    if group > 1:
        return _hold(f"本题有 {group} 张可切拼图，无法确定哪张对应选项",
                     "SKIPPED_SIBLING_MONTAGE")
    if any(str(f.get("attach_point") or "").startswith("OPTION_")
           for f in (item.get("figures") or [])):
        return _hold("本题已有选项图，不再插第二组", "SKIPPED_SIBLING_OPTIONS")

    try:
        import io

        from PIL import Image

        from apps.ingest.pages import split_blocks

        im = Image.open(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        logger.warning("自动拆分失败（保留原图）xref=%s：%s",
                       img.get("xref"), exc)
        row = dict(row)
        row["needs_review"] = True
        row["attach_debug"] = {
            **(row.get("attach_debug") or {}),
            "auto_split": "FAILED_DECODE",
            "auto_split_error": str(exc)[:120],
        }
        return [row]

    # ★★ D 组（2026-11-04）「先判是不是选项图组，再判怎么切」：
    #   `attach == "OPTIONS"` 就是「这是选项图组」的结论（判据在上游的
    #   `figures._plan_blank_option_figures`，那一档跑在字母/图注之前）。
    #   这里只剩「怎么切」，两条路：
    #     · 空白带切得出 ≥2 块 → 按真实空白带切（原有路径，最准）；
    #     · 切不出（`block_count < 2`，4392 第 6 题的形态）→
    #       **闸门通过才按比例等分**，否则原图保留 + 待确认。
    #   ★ 顺序不能反：先等分再判「是不是选项图组」，会把题干里的三视图、
    #     零件图一起切碎（2688 第 1/2/3/4/6 题的题干图全都「可切」）。
    kind, even_n, skip_reason = _split_decision(
        item=item, meta=meta, img=img, im=im, attach=attach,
        block_count=block_count)
    if kind == "NONE":
        # 防御：`attach != "OPTIONS"` 上面已经 return 过，走到这里说明
        # 判据源被改坏了 —— 宁可原图不动，也不要按 EVEN 硬切 0 块。
        return [row]
    if kind == "SKIPPED_EVEN_GATE":
        # ★ 闸门没过 → **不自动拆**。原图保留 + 待确认，并写明原因，
        #   否则老师只看到「说能拆、点了没反应」（D3④ 的要求）。
        row = dict(row)
        row["needs_review"] = True
        row["attach_debug"] = {
            **(row.get("attach_debug") or {}),
            "auto_split": "SKIPPED_EVEN_GATE",
            "auto_split_reason": skip_reason,
        }
        return [row]
    if kind == "AUTO_SPLIT":
        split_by = "MONTAGE"
        rects = split_blocks(im)
    else:
        split_by = "EVEN"
        rects = _even_split_rects(im, even_n)

    if len(rects) < AUTO_SPLIT_MIN_BLOCKS:
        return [row]

    # ★ 字母归属：复用 `pages` 里那一对函数，不另写一份几何。
    #   `_page_option_letters` 吃 `page.lines`，切题阶段没有 `IngestPage`，
    #   所以用 `meta.option_labels`（同一份 OCR 结果，PDF 点坐标）。
    from apps.ingest.pages import _assign_letters  # noqa: SLF001

    bb = img.get("bbox") or [0, 0, 0, 0]
    letters = _meta_option_letters(
        meta, page=int(img.get("page") or 1),
        x0=float(bb[0]), y0=float(bb[1]),
        x1=float(bb[2]), y1=float(bb[3]))
    blocks = [{"rect": list(r), "label": None} for r in rects]
    _assign_letters(blocks, letters)

    labelled = [b for b in blocks if b.get("label")]
    #: 字母是怎么来的（写进 `attach_debug.letter_source`，界面据此换标签文案）
    letter_source = "LETTER" if len(labelled) == len(blocks) else ""
    order_why = ""
    if len(labelled) != len(blocks):
        if split_by == "EVEN":
            # ★ 等分路径允许**按顺序**补字母：闸门已经确认「这是选项图组、
            #   共 n 块」，缺字母只是 OCR 没认出，不是「不知道哪块是哪个」。
            #   代价仍然存在 —— 下面统一 `needs_review=True`，老师会看到
            #   「这是等分的，请核对顺序」。
            for k, b in enumerate(blocks):
                if not b.get("label"):
                    b["label"] = "ABCDEFGH"[k] if k < 8 else "A"
            letter_source = "EVEN_ORDER"
        else:
            # ★★ 2026-11-06（第八轮）：空白带切得出、但字母没认全 ——
            #   以前一律退回「原图 + 待确认」（实测批次 6039 的 8 张选项拼图
            #   全是这个形态：4 块切得整整齐齐，OCR 一个字母都没识出来，
            #   于是老师得逐张手点「一键分割」）。
            #   现在只在**排布自身唯一**时才按阅读顺序补字母：
            #   块数 = 选项数 + 填满的网格（`_auto_order_labels`）。
            #   三条否决里最要紧的是「已认出的字母与顺序矛盾」——
            #   那说明这张拼图不是从左到右、从上到下排的，硬补必错。
            ok, letter_source, order_why = _auto_order_labels(
                item=item, blocks=blocks)
            if not ok:
                row = dict(row)
                row["needs_review"] = True
                row["attach_debug"] = {
                    **(row.get("attach_debug") or {}),
                    "auto_split": "NOT_READY_NO_LABEL",
                    "auto_split_blocks": len(blocks),
                    "auto_split_labelled": len(labelled),
                    # ★ 原因必须落地：界面上「待确认」与「这张切不了」长得
                    #   一模一样，不写原因老师就不知道是自己该点「一键分割」
                    #   还是该去素材管理框选。
                    "auto_split_reason": order_why,
                }
                return [row]

    # ── 先落新图，全部成功才继续 ──
    from apps.media.services import MediaService

    src_asset_id = row.get("asset_id")
    figure_ref = f"asset:{src_asset_id}" if src_asset_id else ""
    made: list[dict[str, Any]] = []
    for b in blocks:
        try:
            x0, y0, x1, y1 = [int(round(float(v))) for v in b["rect"]]
            piece = im.crop((x0, y0, x1, y1))
            buf = io.BytesIO()
            piece.save(buf, format="PNG")
            payload = buf.getvalue()
            asset = MediaService.upload_directly(
                org_id=org_id,
                kind="QUESTION_FIGURE",
                filename=(f"split-p{img.get('page')}-{img.get('xref')}-"
                          f"{b['label']}.png"),
                data=payload,
                mime="image/png",
                created_by_id=getattr(user, "id", None),
                width=piece.width, height=piece.height,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("自动拆分落图失败（整批回滚）xref=%s：%s",
                           img.get("xref"), exc)
            row = dict(row)
            row["needs_review"] = True
            row["attach_debug"] = {
                **(row.get("attach_debug") or {}),
                "auto_split": "FAILED_UPLOAD",
                "auto_split_error": str(exc)[:120],
            }
            return [row]
        made.append({
            **{k: v for k, v in row.items()
               if k not in ("asset_id", "attach_point", "width", "height",
                            "bbox", "bbox_px")},
            "asset_id": asset.id,
            "attach_point": f"OPTION_{str(b['label']).upper()}",
            "width": piece.width,
            "height": piece.height,
            # ★ 拆分框是**图内 px**，与 `SelectionCanvas` 同一口径
            "split_rect": [float(v) for v in b["rect"]],
            # ★★ 第十轮：把这一块在**页面上**的位置也记下来（`split_rect` 只是
            #   图内 px，界面画不出来）。没有它，「调整」只会说「没有可用坐标」。
            "bbox_px": _piece_page_rect(row, im, b["rect"]),
            "bbox": _pt_from_px(_piece_page_rect(row, im, b["rect"])),
            "auto_split": True,
            "source_figure_ref": figure_ref,
            "source_figure_asset_id": src_asset_id,
            # ★★ D 组（2026-11-04）：等分与真实空白带切分**必须可区分**。
            #   老师看到「自动拆分」会以为是按空白带切的，而等分是均分猜的 ——
            #   两者的可信度差一个档，界面必须能看出是哪一种。
            "binding_method": ("AUTO_SPLIT" if split_by == "MONTAGE"
                               else "EVEN_SPLIT"),
            "binding_confidence": _SPLIT_CONFIDENCE.get(letter_source, 0.7),
            # ★ 只有**等分**一律待确认：它只保证「块数对」，不保证「边界对」。
            #   空白带切出来的块边界是真的，字母由网格顺序定 —— 那是排布
            #   本身的结论，不是猜的（见 `_auto_order_labels`）。
            "needs_review": letter_source == "EVEN_ORDER",
            "manual": False,
            "ref_attached": True,
            "attach_debug": {
                **(row.get("attach_debug") or {}),
                "auto_split": "OK",
                # ★ 字母依据：老师能看出「这四张的字母是印在图上的，
                #   还是按格子顺序推的」—— 两种可信度不一样，不许混成一句。
                "letter_source": letter_source,
                "chain_step": (
                    "EVEN_SPLIT+ORDER" if split_by == "EVEN"
                    else ("MONTAGE_SPLIT+LETTER" if letter_source == "LETTER"
                          else "MONTAGE_SPLIT+ORDER")),
                **({"order_reason": order_why} if order_why else {}),
            },
        })
        _attach_asset_ref(org_id=org_id, asset_id=asset.id)

    # ★ 撤销记录挂在**题**上（不是 `parse_log`）：老师点「撤销自动拆分」
    #   要的就是「把这几张删掉、把原图放回来」，记录必须跟着题走。
    item.setdefault("auto_splits", []).append({
            "source_figure_ref": figure_ref,
            "source_asset_id": src_asset_id,
            "page": img.get("page"),
            "bbox": img.get("bbox"),
            "attach_point_original": attach,
            "blocks": [{"asset_id": m["asset_id"],
                        "attach_point": m["attach_point"],
                        "rect": m["split_rect"]} for m in made],
        })
    return made


def _meta_option_letters(
    meta: dict[str, Any], *, page: int,
    x0: float, y0: float, x1: float, y1: float,
) -> list[dict[str, Any]]:
    """切题阶段的「图旁边的 A–D 字母」。

    ★ 与 `pages._page_option_letters` 判据**逐字一致**（一行一个 /
      一行多个两种排布都要认），只是取数来源不同：
      那里读已落库的 `IngestPage.lines`，这里读 `meta.option_labels`
      —— 切题时页表还没落库，但同一份 OCR 结果在内存里。
    ★★ 不许只认一种排布：四图并排时卷面写的是
      `A        B        C        D`（一行四个字母），
      只认「一行一个」会让所有横向拼图都配不到字母。
    """
    out: list[dict[str, Any]] = []
    import re

    for ln in meta.get("option_labels") or []:
        if int(ln.get("page") or 1) != page:
            continue
        raw = str(ln.get("text") or "")
        text = raw.strip().upper()
        bbox = ln.get("bbox") or []
        if len(bbox) != 4:
            continue
        if not (x0 - 20 <= float(bbox[0]) <= x1 + 20
                and y0 - 20 <= float(bbox[1]) <= y1 + 20):
            continue
        if text[:1] in {"A", "B", "C", "D"} and len(text) <= 3:
            out.append({"text": text[:1], "bbox": [float(v) for v in bbox]})
            continue
        compact = re.sub(r"\s", "", text)
        if not (2 <= len(compact) <= 6):
            continue
        if not all(c in "ABCD" for c in compact) \
                or len(set(compact)) != len(compact):
            continue
        span = float(bbox[2]) - float(bbox[0])
        denom = max(len(raw) - 1, 1)
        box_h = max(float(bbox[3]) - float(bbox[1]), 4.0)
        for m in re.finditer(r"(?<![A-Za-z])[A-Da-d](?![A-Za-z])", raw):
            cx = float(bbox[0]) + (m.start() / denom) * span
            out.append({"text": m.group(0).upper(),
                        "bbox": [cx, float(bbox[1]), cx,
                                 float(bbox[1]) + box_h]})
    return out


def _fig_bbox_px(bbox: Any) -> list[float] | None:
    """PDF 点 bbox → 200dpi 页图 px bbox。无效输入返回 `None`。

    ★ 单独抽出来是为了「换算只在一处」：将来若页图渲染 dpi 变了，
      只需改 `extract.OCR_DPI`，这里不用动。
    """
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        from apps.ingest.pages import rect_pts_to_px

        return [round(float(v), 1) for v in rect_pts_to_px(bbox)]
    except (TypeError, ValueError):
        return None


def _figure_block_counts(images: list[dict[str, Any]]) -> list[int]:
    """每张图**像不像选项拼图** → 可切块数（`0` 表示「不是拼图」）。

    ★★ L5（2026-11-02）：把「可切性」放在 pipeline 而不是 `figures.py` ——
      切块要看像素，而 `figures.py` 是**纯函数**（无 IO、无 numpy），
      那正是它能被穷举单测的原因。像素活留在这里，判据仍留在那边。

    ★★ 2026-11-02 纠偏：这里原来调 `len(split_blocks(im))`，等于把
      **「能沿空白带切开」当成「是选项拼图」**。机械制图卷里三视图、
      主视图+俯视图、局部放大图随便一张都能切 2–3 块，于是 2688 的
      第 1/2/3/4/6 题的**题干图**全部被判成可切，「同题有拼图」的结论
      失真，真正的选项拼图反而分不出来。改用 `montage_block_count()`：
      **底部有字母行**（A./B./C./D. 的墨迹簇）且块数 2–6 才算。
      没有字母行的拼图（第 8 题字母被裁在框外）退回宽高比老判据。
    """
    from io import BytesIO

    from PIL import Image

    from apps.ingest.pages import montage_block_count

    out: list[int] = []
    for i, img in enumerate(images):
        try:
            im = Image.open(BytesIO(img["data"]))
            out.append(int(montage_block_count(im)))
        except Exception as exc:  # noqa: BLE001
            # ★ 不静默：切不开只影响「建议块数」，但必须留一条痕迹，
            #   否则界面上「可切 0 块」和「图坏了」长得一样。
            logger.warning("配图可切性判定失败 figure=%s：%s", i, exc)
            out.append(0)
    return out


def _report_missing_option_figures(
    *,
    raw_items: list[dict[str, Any]],
    figure_items: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
    option_labels: list[dict[str, Any]],
) -> int:
    """「选项是图，但一张都没抽到」→ 逐题写一条告警。返回命中题数。

    ## 为什么要有这一条（4392 第 5 题，2026-11-04 实测）

    卷面：`选择正确的 B 向视图（ ）`，左侧两张视图（题干材料），
    右侧**四个菱形小图**就是选项 A/B/C/D（字母印在菱形下方）。

    实测坐标（PDF 点）：

    | 对象 | x 区间 | y 区间 |
    |---|---|---|
    | 选项字母 A/B/C/D | 255–381 | 155–157 |
    | `meta.images` 里唯一的两张（`kind=TABLE`） | 123–221 | 101–203 |

    那两张图的 x 上界 221 **比最左的字母还小 34pt**，它们是**题干视图的碎片**；
    四个菱形（x 240–500）是**矢量图形**，`extract` 既不把它们当位图
    （`get_image_info` 取不到），也不当成表格（没有成组的表格线）——
    于是 `meta.images` 里根本没有它们。

    ## 所以「让 TABLE 判据让位」是错的（量化过）

    按原计划那样让 `TABLE` 给「选项图组计划」让位，会让这两张**题干碎片**
    被挂成 `OPTION_*`：**2 张变错**，而四个真正的选项图**一张都没多出来**
    （它们不在 `images` 里，任何归属判据都变不出来）。
    这与 `AUTO_SPLIT` 那条铁律一致：宁可不动，也不要产出错图。

    ## 这条披露的判据（四条同时成立，且只写告警、不改归属）

      1. `_options_blank_choice()`：选择题，且选项文字全空（选项理应是图）；
      2. 该题被 ≥2 个选项字母认领（`_label_owner`）—— 字母是**卷面上印着的**证据；
      3. 该题**没有任何** binding 落到 `OPTION_*`；
      4. 题不是题组头（组头本身没有选项）。

    实测噪点：2688（51 题 / 20 道选项无文字）命中 **0**，
    4392（54 题 / 6 道）命中 **1** —— 正是第 5 题。所以它不是「见谁都报」。
    """
    from apps.ingest.figures import _label_owner, _options_blank_choice

    attach_by_item: dict[int, set[str]] = {}
    for b in bindings or []:
        idx = b.get("item_index")
        if idx is None:
            continue
        attach_by_item.setdefault(int(idx), set()).add(
            str(b.get("attach_point") or ""))

    letters_by_item: dict[int, int] = {}
    for lb in option_labels or []:
        owner = _label_owner(lb, figure_items)
        if owner is not None:
            k = int(owner["index"])
            letters_by_item[k] = letters_by_item.get(k, 0) + 1

    hits = 0
    for idx, item in enumerate(figure_items or []):
        if not _options_blank_choice(item):
            continue
        n_letters = letters_by_item.get(idx, 0)
        if n_letters < 2:
            continue
        if any(a.startswith("OPTION") for a in attach_by_item.get(idx, ())):
            continue
        if idx >= len(raw_items):
            # 结构对不上时**不猜**：宁可漏报一条，也不写到别的题上。
            logger.warning(
                "选项图告警：index=%s 超出题目数 %s，跳过", idx, len(raw_items))
            continue
        seq = item.get("printed_seq") or item.get("index")
        _add_warning(
            raw_items[idx], "OPTION_FIGURES_NOT_FOUND",
            f"第 {seq} 题有 {n_letters} 个选项字母，但没有图挂到选项"
            "（选项多半是矢量图，未能抽出）")
        hits += 1
    return hits


def _add_warning(item: dict[str, Any], code: str, detail: str = "") -> None:
    """给切题结果里的题目追加一条 `CODE: 诊断` 告警（去重）。

    ★ 与 `ai_assist._warn` 同一格式：**中文文案在前端**
      （`web/src/constants/ingestWarnings.ts`），后端只写码 + 诊断信息。
    """
    text = f"{code}: {detail}" if detail else code
    ws = list(item.get("warnings") or [])
    if any(str(w).split(":")[0].strip() == code for w in ws):
        return
    ws.append(text)
    item["warnings"] = ws


def _vision_stage_cb(
    progress_cb: Callable[[str, int, int], None] | None,
):
    """把 `segmenter` 的 `stage_cb(name)` 翻成进度阶段回调。

    ★ 只翻 `"vision"` 一个名字：`segmenter` 不认识阶段常量，
      也不该认识 —— 阶段表只有 `pipeline.STAGE_LABELS` 一份。
    ★ 未知名字直接忽略，不抛错：切题不能被进度卡住。
    """
    if progress_cb is None:
        return None

    def _cb(name: str) -> None:
        if name == "vision":
            progress_cb(STAGE_LAYOUT, 0, 0)

    return _cb


def _explode_for_figures(
    raw_items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[int, tuple[int, int | None]]]:
    """把整题（`kind="multi"`）展开成「材料伪项 + 每个小问伪项」。

    返回 `(扁平列表, 映射)`，映射是 `扁平下标 → (raw_items 下标, 小问序号|None)`。

    ★★ 为什么用「展开 → 绑定 → 折回」而不是在 `figures.py` 里再加一套整题判据：
      `bind_figures()` 里的四档判据（图注 / 选项字母 / 空间位置 / 顺序）
      已经把「一页两栏、跨页、图注区间、选项图组」这些坑都试过一遍。
      给它一个新的 item 形状，等于把这些坑重踩一次，而且不会有测试覆盖。
      展开成它本来就认识的 `group` / `child` 形状，算法一行不改，
      我们只在**折回时**把挂载点从 `STEM` 改写成 `SUB_n`。

    ★ 伪项是浅拷贝：`_assign_figure_ranges()` 会往里写 `_y0/_y1/_col`，
      不改原始 item（否则同一道题会被两套 y 范围污染）。
    """
    flat: list[dict[str, Any]] = []
    fmap: dict[int, tuple[int, int | None]] = {}

    def _push(host: dict[str, Any], ri: int, sub_no: int | None) -> None:
        fmap[len(flat)] = (ri, sub_no)
        flat.append(host)

    for ri, it in enumerate(raw_items):
        if (it.get("kind") or "single") != "multi":
            _push(it, ri, None)
            continue
        subs = [s for s in (it.get("sub_questions") or []) if isinstance(s, dict)]
        # 材料伪项：`kind="group"` → 材料图落 MATERIAL（figures.py 既有分支）
        material = dict(it)
        material["kind"] = "group"
        material["options"] = []
        _push(material, ri, None)
        for s in subs:
            no = int(s.get("no") or 0)
            if no < 1:
                continue
            _push({
                **it,
                "kind": "child",
                "stem_text": s.get("stem_text") or "",
                "options": list(s.get("options") or []),
                "page": s.get("page") or it.get("page"),
                "y0": s.get("y0"),
                "bbox": s.get("bbox"),
                "source_line": s.get("source_line"),
                "line_end": s.get("line_end"),
                # ★ 小问在卷面上没有独立题号，图注「第 X 题图」不该命中它
                "printed_seq": None,
            }, ri, no)
    return flat, fmap


def _bind_figures(
    *,
    org_id: int,
    user,
    meta: dict[str, Any],
    raw_items: list[dict[str, Any]],
    page_heights: dict[int, float] | None = None,
    pages: int = 0,
    progress_cb: Callable[[int, int], None] | None = None,
) -> None:
    """把页面上的图绑到题目。

    ★★ 判据（按优先级，2026-10-18 修复）：
      1. 图注「第 X 题图」—— 最高优先级，即使图在题目右侧/两题之间；
      2. 选项字母 A–D（只认该字母所属题目范围内的字母）；
      3. 空间位置：图落在哪道题的 y 区间内 / 本页上方最近；
      4. 图片数 == 选项数时，按阅读顺序挂 A/B/C/D。

    ★ 不再使用「第 k 个锚点 ≈ 第 k 道题」的下标对齐 —— 图注行、
      卷头剔除、题组拆分都会让这个假设失效（第 6 题图绑到第 13 题的根因）。

    ★ 同一个 xref 在页面上可能出现多次（如符号重复），只上传一次，
      多个位置共享同一个 asset。
    ★ 上传失败只告警、不阻断切题：配图是增强，不是导入的前提。

    `progress_cb(done, total)`（F2 补）：**逐页**推进。
      ★ 只在「这一页的图都处理完了」时发（下一页第一张图进来时补发上一页，
        循环结束补发最后一页）—— 先发后做是假进度。
      ★ 图按页自然有序（`extract._pdf_images` 逐页产出），不额外排序：
        排序会把跨页的 `xref` 顺序打乱，影响 `block_counts` 的下标对齐。

    ★★ R4（2026-11-04）· 「选项图没抽到」必须说出来：
      4392 第 5 题的四个选项是**矢量小图**，`meta.images` 里根本没有它们
      （详见下面 `_report_missing_option_figures` 的实测数据）。结果是老师
      看到这题「有图、挂在题干」，而**选项是空的**，谁也没告诉他图少了。
      这条不改任何归属判据（改判据会把题干视图错挂成选项，实测 2 张变错），
      只补一条逐题告警。
    """
    from apps.ingest.figures import bind_figures
    from apps.media.services import MediaService

    images = meta.get("images") or []
    captions = meta.get("captions") or []
    option_labels = meta.get("option_labels") or []
    page_heights = page_heights or meta.get("page_heights") or {}
    page_widths = meta.get("page_widths") or {}
    if not images or not raw_items:
        return
    total_pages = int(pages or 0)

    _last_page = 0
    _done_pages: set[int] = set()

    def _page_done(no: int) -> None:
        """报「第 no 页的图处理完了」。同一页只报一次。"""
        if progress_cb is None or no <= 0 or no in _done_pages:
            return
        _done_pages.add(no)
        progress_cb(no, total_pages or no)

    # ★★ 整题展开成「材料 + 小问」的绑定视图（见 `_explode_for_figures`）：
    #   绑完再按映射折回整题，挂载点改写成 `SUB_n`。
    flat_items, flat_map = _explode_for_figures(raw_items)
    page_cuts = _page_column_cuts(flat_items, page_widths, figures=images)
    figure_items = _assign_figure_ranges(
        flat_items, page_heights, page_widths=page_widths,
        page_cuts=page_cuts)
    block_counts = _figure_block_counts(images)
    bindings, issues = bind_figures(
        images, captions=captions, option_labels=option_labels,
        items=figure_items, page_heights=page_heights,
        page_cuts=page_cuts, block_counts=block_counts)
    meta["figure_issues"] = issues
    if issues:
        logger.info("配图归属告警：%s", issues[:6])
    # ★ R4：判据一行未动，只把「选项图根本没抽到」这件事写到题上。
    _report_missing_option_figures(
        raw_items=flat_items, figure_items=figure_items,
        bindings=bindings, option_labels=option_labels)

    asset_by_key: dict[tuple[int, float, float], int | None] = {}
    for _fi, (img, binding) in enumerate(zip(images, bindings)):
        # ★ 换页 → 上一页的图都处理完了，补一格进度（真事件，不是预估）。
        _page_no = int(img.get("page") or 0)
        if _page_no and _last_page and _page_no > _last_page:
            _page_done(_last_page)
        _last_page = max(_last_page, _page_no)
        idx = binding.get("item_index")
        if idx is None:
            continue
        # ★ 绑定索引是**扁平视图**的下标，题还是要落回 raw_items 那一条
        _host, _sub_no = flat_map[int(idx)]
        item = raw_items[_host]
        # ★ 小问的图统一挂 `SUB_n`：`SUB_n` 只有 12 档（`SUB_QUESTION_MAX`），
        #   越界由 `sub_attach_point()` 抛错，不许退回 `MATERIAL`。
        _point = binding.get("attach_point") or "STEM"
        if _sub_no is not None:
            from apps.common.constants import sub_attach_point

            _point = sub_attach_point(_sub_no)
        xref = int(img["xref"])
        # ★★ 2026-11-02（P0）：缓存键从 `xref` 改成「xref + 位置」。
        #   配图现在**按 bbox 渲染**（`extract._pdf_images`），同一个 xref
        #   在不同位置的渲染结果不同，共用一个 asset 会把位置裁错。
        bb = img.get("bbox") or [0, 0, 0, 0]
        key = (xref, round(float(bb[0]), 1), round(float(bb[1]), 1))
        if key not in asset_by_key:
            asset_id: int | None = None
            try:
                asset = MediaService.upload_directly(
                    org_id=org_id,
                    kind="QUESTION_FIGURE",
                    filename=(
                        f"pdf-p{img['page']}-{xref}-"
                        f"{int(bb[0])}x{int(bb[1])}.{img['ext']}"),
                    data=img["data"],
                    mime=f"image/{'jpeg' if img['ext'] in ('jpg', 'jpeg') else img['ext']}",
                    created_by_id=getattr(user, "id", None),
                    width=img.get("width"), height=img.get("height"),
                )
                asset_id = asset.id
            except Exception as exc:  # noqa: BLE001
                logger.warning("配图上传失败 xref=%s：%s", xref, exc)
            asset_by_key[key] = asset_id
        asset_id = asset_by_key[key]
        if asset_id is None:
            continue

        # ★★ 第十轮「一图多配」：图注写的是**区间**（「第 12-15 题图」）时，
        #   同一张图要挂到区间里的每一道题。这是卷面印刷事实，不是推断 ——
        #   所以不过 `_maybe_auto_split`（共用图不可能是选项图组，
        #   切成 A/B/C/D 会把一道材料图变成四道题各挂一张碎片）。
        _shared = [int(x) for x in (binding.get("shared_items") or [])]
        rows = _maybe_auto_split(
            org_id=org_id, user=user, item=item, meta=meta, img=img,
            binding=binding,
            # ★ 小问里的图组**不自动拆**：整题的小问选项不落 `question_option`，
            #   拆成 4 块也只能挂同一个 `SUB_n`，四个字母全丢 ——
            #   那比「保持一张、标待确认」更糟（老师看不出图丢了字母）。
            block_count=(0 if _sub_no is not None else
                         (block_counts[_fi] if _fi < len(block_counts) else 0)),
            row={
                "asset_id": asset_id,
                "page": img["page"],
                "bbox": img.get("bbox"),
                # ★★ 2026-11-02（P4）：`bbox` 的单位是 **PDF 点**，而裁剪对话框、
                #   `suggestMontage`、`SelectionCanvas` 统一用 **200dpi 页图 px**。
                #   两者差 2.778 倍 —— 直接透传会把预填框落在页面 1/3 高度处，
                #   看起来像「预填了一个和这张图无关的框」。
                #   ★ 前端**不许**自己乘：画布的坐标只有一个口径
                #     （见 SelectionCanvas 注释），换算只能在后端做一次。
                #   ★ 用 `rect_pts_to_px` 而不是写死 `×2.778`：dpi 改了它跟着改。
                "bbox_px": _fig_bbox_px(img.get("bbox")),
                "width": img.get("width"),
                "height": img.get("height"),
                "attach_point": _point,
                "binding_method": binding.get("method") or "SEQUENCE",
                "binding_confidence": binding.get("confidence"),
                # ★★ 2026-11-02（G2）：界面要能一眼看出「这张图是猜的」。
                #   置信度数字老师看不懂，`needs_review` 直接渲染成「待确认」。
                "needs_review": bool(binding.get("needs_review")),
                # ★ 点「为什么挂在这」时展开：候选字母、有符号偏移、方向、判定理由
                "attach_debug": binding.get("debug") or {},
                # ★ 可切块数：界面「裁剪」按钮据此直接给「切成 N 块」的建议
                "montage_blocks": int(
                    (binding.get("debug") or {}).get("montage_blocks") or 0),
                # ★ 手工调整后这两个字段用于原样回显/追溯
                "source_page": img["page"],
                "source_seq": item.get("printed_seq"),
                "manual": False,
            },
        )
        if _sub_no is not None:
            for _r in rows:
                _r["sub_no"] = _sub_no
                if (binding.get("debug") or {}).get("montage_candidate"):
                    # ★ 小问里的「一图四选项」无法按字母落库（小问选项只存
                    #   JSON，没有 OPTION_x 挂点可用），必须点名让老师手工裁，
                    #   而不是静静挂一张看不懂的横条图。
                    _r["needs_review"] = True
                    _dbg = dict(_r.get("attach_debug") or {})
                    _dbg["sub_montage"] = (
                        "小问内的选项图组需人工裁切：小问选项不进选项表，"
                        "拆开也无法按字母挂")
                    _r["attach_debug"] = _dbg
        if _shared:
            # ★ 共用图逐题各存一条（不是同一行被引用）：每题都要能独立
            #   调挂载点、独立删，引用同一行会让「在 A 题上删掉」把 B 题的
            #   图也删掉。`ref_attached` 由入库/删除时按题结算。
            _span = (binding.get("debug") or {}).get("shared_span") or []
            _text = (binding.get("debug") or {}).get("shared_text") or ""
            from apps.common.constants import sub_attach_point

            for _j in _shared:
                # ★ `shared_items` 也是扁平视图的下标
                _th, _tsub = flat_map[int(_j)]
                _t = raw_items[_th]
                _t.setdefault("figures", []).append({
                    **rows[0],
                    "attach_point": (_point if _tsub is None
                                     else sub_attach_point(_tsub)),
                    "binding_method": "SHARED_CAPTION",
                    "binding_confidence": 0.98,
                    "needs_review": False,
                    "shared": True,
                    "shared_seq": _span,
                    "shared_text": _text,
                    "source_seq": _t.get("printed_seq"),
                })
            continue
        item.setdefault("figures", []).extend(rows)
    # ★ 收尾补发最后一页：循环里只在「换页时」补上一页，
    #   不补这一发，界面上就永远差最后一页（例：11 页停在 10/11）。
    _page_done(_last_page)
    attach_reading_group_shared_figures(raw_items)


def _attach_figures(
    *, org_id: int, question, figures: list[dict[str, Any]],
) -> None:
    """把切题阶段抽出的图挂到题目上。

    ★ `src_path` 记 `PDF_OBJECT`（PDF 内嵌对象抽取），与「视觉抽取」区分开：
      老师看到来源就知道这张图是**原图**还是模型裁出来的。
    ★ `confirm_status` 用默认的 `PENDING`：配图必须逐图确认（A31），
      导入不能替老师把这一关跳过。

    ★★ 2026-11-10 需求 1：老师的「配图大小」写进 `source_ref.display_scale`。
      它是这条链的第一环 —— `source_ref` 是 `QuestionImage` 上唯一能带
      任意元数据的 JSON 字段，而组卷时的 `PaperItem.figure_display_scale`
      就是从这里读出来的。丢了这一行，老师调完大小、入库、组卷、导出，
      尺寸会**悄悄回到 100%**，全程不报错。
    """
    from apps.common.constants import FigureConfirmMethod, FigureReviewStatus
    from apps.media.services import MediaService
    from apps.questionbank.models import QuestionImage

    now = timezone.now()
    for i, f in enumerate(figures, 1):
        asset_id = f.get("asset_id")
        if not asset_id:
            continue
        ref: dict[str, Any] = {"page": f.get("page"), "bbox": f.get("bbox")}
        try:
            scale = float(f.get("display_scale") or 1.0)
        except (TypeError, ValueError):
            scale = 1.0
        if abs(scale - 1.0) > 1e-6:
            ref["display_scale"] = scale
        is_confirmed = bool(f.get("confirmed_at") or f.get("confirmed"))
        try:
            QuestionImage.objects.create(
                org_id=org_id, question=question, asset_id=asset_id,
                # ★ 选项图片按字母挂到 OPTION_A..D；没字母挂题干
                attach_point=f.get("attach_point") or "STEM",
                seq_in_question=i,
                src_path="VISION_BOX" if f.get("binding_method") == "VISION_BOX" else "PDF_OBJECT",
                source_ref=ref,
                review_status=(
                    FigureReviewStatus.CONFIRMED
                    if is_confirmed
                    else FigureReviewStatus.PENDING
                ),
                confirm_method=(
                    FigureConfirmMethod.CLICK if is_confirmed else ""
                ),
                confirmed_at=now if is_confirmed else None,
            )
            MediaService.attach(org_id=org_id, asset_id=asset_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("挂配图失败 qid=%s asset=%s：%s",
                           question.id, asset_id, exc)
    try:
        question.sync_figure_counters()
    except Exception as exc:  # noqa: BLE001
        logger.warning("同步配图计数失败 qid=%s：%s", question.id, exc)


# ══════════════════════════════════════════════════════════════
#  校对
# ══════════════════════════════════════════════════════════════


def _renumber_sub_questions(subs: Any) -> list[dict[str, Any]]:
    """把校对页提交的小问归一：序号重排 1..N、题型合法、数量不超上限。

    ★ 序号**由服务端重排**，不信前端传的 `no`：
      删掉第 2 问后前端可能仍传 1/3/4，存进去入库时就会被
      `_validate_sub_questions` 判成「不连续」而整题入不了库 ——
      老师看到的却是「保存成功」。
    ★ 数量超上限这里就拒（`SUB_OVERFLOW`），不要等到入库：
      校对页加小问是即时动作，等到批量入库才报错，老师得回头找是哪道题。
    """
    from apps.common.constants import (
        SUB_QUESTION_MAX,
        SUB_QUESTION_TYPES,
    )

    if subs in (None, ""):
        return []
    if not isinstance(subs, list):
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="sub_questions 必须是数组")
    if len(subs) > SUB_QUESTION_MAX:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"小问数 {len(subs)} 超过上限 {SUB_QUESTION_MAX}"
                   f"（SUB_OVERFLOW：第 {SUB_QUESTION_MAX + 1} 问没有配图挂点）",
        )
    out: list[dict[str, Any]] = []
    for i, raw in enumerate(subs, 1):
        if not isinstance(raw, dict):
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"第 {i} 个小问不是对象")
        qtype = str(raw.get("qtype") or "").strip().upper()
        if qtype and qtype not in SUB_QUESTION_TYPES:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"第 {i} 个小问题型 {qtype} 不能作为小问"
                       f"（可填 / 简答 / 判断 / 选择 / 计算 / 作图 / 分析）",
            )
        out.append({
            **raw,
            "no": i,
            "qtype": qtype,
            "stem_text": str(raw.get("stem_text") or ""),
            "options": list(raw.get("options") or []),
            "answer": raw.get("answer") if isinstance(
                raw.get("answer"), dict) else {},
        })
    return out


def derive_multi_answer(subs: Any) -> tuple[list[dict[str, Any]], dict]:
    """整题：重排小问、补 `answer_text`、**派生父题答案**。唯一实现。

    ★ 两个写入口共用它：`patch_item()`（老师改小问）与
      `ai_rewrite.apply_suggestion()`（采纳小问的 AI 建议）。
      两份实现必然漂移 —— 后果是「采纳 AI 答案后，列表里还是旧答案」，
      而且不抛异常。
    """
    from apps.questionbank.answer_text import answer_text_of

    out = _renumber_sub_questions(subs)
    for s in out:
        if not str(s.get("answer_text") or "").strip():
            s["answer_text"] = answer_text_of(
                s.get("qtype") or "", s.get("answer") or {})
    derived = {"sub": {str(s["no"]): s.get("answer_text") or ""
                       for s in out}}
    return out, derived


_EDITABLE = {
    "stem_text", "options", "answer", "explanation",
    "qtype", "node_id", "difficulty", "option_layout", "figure_layout", "review_note",
    # ★ 整题的小问（2026-11-07）：校对页要能逐问改题干/题型/答案/分值
    "sub_questions",
}

#: 允许被**显式置空**的字段。
#: ★ 只有这两个：切换课程后旧知识点必须能清掉（否则题目会挂在别的课的
#:   知识点上，而且不报错 —— 那是本次验收点名要避免的静默错挂）。
#:   其余字段传 None 一律按「没传」处理：题干/题型被清空没有任何合理场景，
#:   而 `answer` 有自己的一套清空逻辑（见下方 `answer` 分支）。
_NULLABLE = {"node_id", "difficulty"}


def update_item(
    *,
    org_id: int,
    user,
    item_id: int,
    patch: dict[str, Any],
) -> dict[str, Any]:
    """校对单题：改字段 / 确认 / 丢弃。

    ★ `status=CONFIRMED` 与字段修改分开记：改了但没确认的题仍是
      `PENDING`，不会入库 —— 「必须逐题确认」不能靠「改过就算确认」。
    """
    item = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    if item.status == IngestItemStatus.DISCARDED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="已丢弃的题不能再改")

    raw = dict(item.raw_segment or {})
    changed: list[str] = []
    for k in _EDITABLE:
        if k not in patch:
            continue
        # ★ `None` 的两种含义必须分开：没传 vs 传了空。
        #   旧实现一律当「没传」，于是前端把知识点清空后弹了提示、
        #   界面看着已清空，**库里还是旧值** —— 下次确认就把题挂回旧知识点。
        if patch[k] is None and k not in _NULLABLE:
            continue
        val = patch[k]
        if k in ("stem_text", "explanation", "answer_raw") and isinstance(val, str):
            from apps.questionbank.explain_service import repair_broken_latex

            val = repair_broken_latex(val)
        raw[k] = val
        changed.append(k)

    # ★★ 知识点必须落在**本批次的科目范围**内（2026-11-15 · 多选科目）。
    #   校对页的候选项只给范围内的节点，正常点不出范围外的 —— 这条防的是
    #   「绕过界面直接 PATCH」。挂错科目的题入库后不报错，组卷按任务抽题会
    #   抽错，等到学情报表对不上才发现。
    #   ★ 范围为空 = 全部科目，无从越界，直接放行（存量批次都是这个形态）。
    #   ★ 只在**本次真的传了 node_id** 时校验：老师改题干也会带上原有的
    #     node_id，若那题本来就历史性越界，不该因此连题干都改不了。
    if "node_id" in changed and raw.get("node_id"):
        scope = item.batch.scope_course_ids
        if scope:
            from apps.knowledge.models import KnowledgeNode

            node_course = (KnowledgeNode.objects
                           .filter(pk=raw["node_id"])
                           .values_list("course_id", flat=True).first())
            if node_course is None:
                raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                              detail="知识点不存在")
            if int(node_course) not in scope:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=(f"知识点 {raw['node_id']} 不属于本批次的科目范围"
                            f"（{scope}）"),
                )

    # ★ 老师手改过难度 → 来源必须变成 MANUAL。
    #   否则「AI 兜底 3 → 老师改成 4」之后来源仍写着 DEFAULT，
    #   统计上会算成「老师没标定」，而这恰恰是老师唯一亲手标的那次。
    #   `difficulty_source` 不进 `_EDITABLE`：它由服务端推导，前端不许直接改。
    #   ★ 难度被清空时不写来源（写 MANUAL 会变成「老师标定了一个空值」）。
    if "difficulty" in changed:
        if raw.get("difficulty") is None:
            raw.pop("difficulty_source", None)
        else:
            raw["difficulty_source"] = "MANUAL"
        if "difficulty_source" not in changed:
            changed.append("difficulty_source")

    if "shared_material_text" in patch and isinstance(patch.get("shared_material_text"), str):
        new_mat = patch["shared_material_text"].strip()
        sm = dict(raw.get("shared_material") or {})
        old_start = sm.get("start")
        old_end = sm.get("end")
        old_source_seq = sm.get("source_seq")
        sm["text"] = new_mat
        if not sm.get("prompt") or sm.get("prompt") != new_mat:
            sm["prompt"] = new_mat
        raw["shared_material"] = sm
        changed.append("shared_material")
        # 同步同组关联小题的共用资料文本（单一事实源）
        sibling_qs = IngestItem.objects.filter(batch=item.batch).exclude(pk=item.pk)
        for sib in sibling_qs:
            s_raw = dict(sib.raw_segment or {})
            s_sm = s_raw.get("shared_material")
            if not isinstance(s_sm, dict):
                continue
            same_group = (
                (old_start is not None and old_end is not None and s_sm.get("start") == old_start and s_sm.get("end") == old_end)
                or (old_source_seq is not None and s_sm.get("source_seq") == old_source_seq)
            )
            if same_group:
                s_sm = dict(s_sm)
                s_sm["text"] = new_mat
                s_sm["prompt"] = new_mat
                s_raw["shared_material"] = s_sm
                sib.raw_segment = s_raw
                sib.save(update_fields=["raw_segment"])

    # ★ 选项与答案合并后的一致性兜底：
    #   · 判断题永远有 A=正确 / B=错误 两个选项（前端可直接点选）
    #   · 分析/计算等主观题不保留 ABCD 选项
    if raw.get("qtype") == "TRUE_FALSE":
        if len(raw.get("options") or []) != 2:
            from apps.common.constants import canonical_true_false_options

            raw["options"] = canonical_true_false_options()
            changed.append("options")
    elif raw.get("qtype") in (
        "ANALYSIS", "CALCULATION", "SHORT_ANSWER", "DRAWING", "ESSAY",
    ):
        if raw.get("options"):
            raw["options"] = []
            changed.append("options")

    # 答案/题型改过 → 重新解析答案。
    # ★★ 必须支持 `answer=null`：老师取消选中、或切换题型后旧答案被清空，
    #   这时不能保留后端旧答案（否则选中态与答案会永远不同步）。
    if "answer" in patch or "answer_raw" in patch:
        qtype = raw.get("qtype") or "SINGLE_CHOICE"
        incoming = patch.get("answer")
        raw_answer = str(patch.get("answer_raw") or "")
        warns: list[str] = []
        if isinstance(incoming, dict) and incoming:
            raw["answer"] = incoming
        else:
            ans, warns = _parse_answer(
                qtype,
                raw_answer if "answer_raw" in patch
                else str(raw.get("answer_raw") or ""),
            )
            raw["answer"] = ans
        raw["answer_raw"] = raw_answer
        # ★ 老师手改过答案 → 来源变 MANUAL（2026-11-09）。
        #   与 `difficulty_source` 同一口径：来源由服务端推导，前端不许直接改。
        #   ★ 只在**真的写了答案**时改：清空答案（`answer=None` 且文本为空）
        #     记 MANUAL 会变成「老师标定了一个空答案」，与「还没填」混在一起。
        if raw.get("answer") in (None, {}, "") and not raw.get("answer_raw"):
            raw.pop("answer_source", None)
        else:
            raw["answer_source"] = "MANUAL"
        base = [w for w in (raw.get("warnings") or [])
                if not w.startswith(
                    ("ANSWER_MISSING", "ANSWER_UNPARSED", "ANSWER_MULTI",
                     "NO_ANSWER", "AI_SUGGESTED_ANSWER", "AI_ANSWER_CONFLICT"))]
        raw["warnings"] = list(dict.fromkeys(base + warns))
        if raw.get("answer_source") == "MANUAL":
            rev = raw.get("ai_review")
            if isinstance(rev, dict) and rev.get("status") in ("CONFLICT", "EXISTING_CONFLICT"):
                rev = dict(rev)
                rev["status"] = "RESOLVED"
                rev["resolved_by"] = "manual"
                raw["ai_review"] = rev
        changed.append("answer")

    # ── 整题：小问归一 + 父题答案**派生**（2026-11-07）──
    # ★ 放在答案解析之后：整题没有自己的答案，`answer` 永远由小问派生，
    #   前面对 `answer` 的处理只对独立题有意义。
    if "sub_questions" in changed:
        if (raw.get("kind") or "") != "multi":
            # 独立题没有小问。静默丢弃会让前端以为存上了，下次打开就没了。
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="这道题不是整题（kind=multi），不能设置小问",
            )
        subs, derived = derive_multi_answer(raw.get("sub_questions"))
        raw["sub_questions"] = subs
        # ★ 父题答案是派生量：存两份必然分叉（老师改了小问、列表还显示旧答案）
        raw["answer"] = derived
        raw["answer_raw"] = ""
        for _k in ("answer", "answer_raw"):
            if _k not in changed:
                changed.append(_k)
        # 小问答案齐不齐由入库把关；校对页保存不该因为「还没填完」失败
        raw["warnings"] = [
            w for w in (raw.get("warnings") or [])
            if not w.startswith("ANSWER_MISSING")
        ]

    item.raw_segment = raw
    item.updated_at = None  # 让 auto_now 生效
    if "status" in patch:
        st = str(patch["status"]).upper()
        if st == IngestItemStatus.DISCARDED:
            item.status = IngestItemStatus.DISCARDED
            item.discard_reason = str(patch.get("discard_reason") or "")[:200]
        elif st in (IngestItemStatus.CONFIRMED, IngestItemStatus.EDITED):
            item.status = (IngestItemStatus.EDITED if changed
                           else IngestItemStatus.CONFIRMED)
            item.reviewed_by = user
            from django.utils import timezone

            item.reviewed_at = timezone.now()
        else:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"不支持的状态 {st}")
    elif changed:
        item.status = (IngestItemStatus.PENDING
                       if item.status == IngestItemStatus.PENDING
                       else IngestItemStatus.EDITED)
    item.save()

    if item.batch.status in (IngestBatchStatus.SEGMENTED,
                             IngestBatchStatus.REVIEWING):
        item.batch.status = IngestBatchStatus.REVIEWING
        item.batch.save(update_fields=["status"])

    return serialize_item(item)


#: 配图显示比例的合法区间。
#:
#: ★ 语义是「相对**原尺寸**」：`1.0` = 按资源自身 dpi 换算出来的物理尺寸
#:   （与导出 `layout.figure_geometry` 同一口径）。上限 2.0 是因为再大
#:   一页就放不下列表里的题；下限 0.2 是「再小就认不出这是个零件图」。
FIGURE_SCALE_MIN = 0.2
FIGURE_SCALE_MAX = 2.0


def set_figure_scale(
    *, org_id: int, user, item_id: int, index: int, scale: float,
) -> dict[str, Any]:
    """调一张配图在卷面上的大小（2026-11-10 · 需求 1）。**只写 raw，不落新列**。

    ★★ 为什么存在 `figures[i].display_scale` 里而不是加一个模型字段：
      配图在核对阶段本来就是 `raw_segment.figures[]` 这组 JSON 行，
      挂载点、bbox、绑定依据全在里面。加一列意味着「同一个事实两个位置」，
      而入库时那条写 `QuestionImage` 的路径只读 JSON —— 迟早不一致。

    ★★ 为什么要一路传到导出：老师调大小是为了「印出来跟原卷一样」。
      只改预览就是骗自己，所以这条链是
      `figures[].display_scale` → `QuestionImage.source_ref.display_scale`
      → 组卷时的 `PaperItem.figure_display_scale` → `layout.figure_geometry`
      → PDF/Word。链上任何一环缺失都表现为「调了没用」，且不报错。

    ★ 已入库的题不许调：那时 `QuestionImage` 已经写好了，
      改 raw 不会同步过去（与 `move_figure` 同一条判据）。
    """
    src = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if src is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    batch = src.batch
    if batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="批次已入库，配图大小不能再改")
    if src.question_id:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该题已入库，配图大小不能再改")

    raw = dict(src.raw_segment or {})
    figs = list(raw.get("figures") or [])
    if index < 0 or index >= len(figs):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")

    try:
        value = round(float(scale), 2)
    except (TypeError, ValueError):
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="配图大小必须是数字") from None
    if not (FIGURE_SCALE_MIN <= value <= FIGURE_SCALE_MAX):
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=(f"配图大小要在 {FIGURE_SCALE_MIN:.0%}–"
                    f"{FIGURE_SCALE_MAX:.0%} 之间（100% = 原尺寸）"))

    fig = dict(figs[index])
    # ★ 回到 1.0 就**删掉**这个键，不留 `display_scale: 1.0`：
    #   存量数据里没有这个键，留着会让「有没有调过」多出一条假的判据。
    if abs(value - 1.0) < 1e-6:
        fig.pop("display_scale", None)
    else:
        fig["display_scale"] = value
    figs[index] = fig
    raw["figures"] = figs
    src.raw_segment = raw
    src.save(update_fields=["raw_segment", "updated_at"])

    if batch.status in (IngestBatchStatus.SEGMENTED,
                        IngestBatchStatus.REVIEWING):
        batch.status = IngestBatchStatus.REVIEWING
        batch.save(update_fields=["status"])

    return {"figures": figs, "index": index, "display_scale": value}


def move_figure(
    *,
    org_id: int,
    user,
    item_id: int,
    index: int,
    target_item_id: int | None = None,
    target_seq: int | None = None,
    attach_point: str | None = None,
) -> dict[str, Any]:
    """人工调整配图归属（拖拽/指定题目）。

    ★ 为什么必须有：图注缺失或图夹在两题之间时，任何自动规则都可能错；
      老师必须能一眼看到并把图拖到正确题目上。这是「错误匹配可被人工纠正」
      这条需求的落点。

    ★ 只允许在**入库前**调整：题目一旦 apply 成 `Question`，
      配图已经写成 `QuestionImage`，改 raw 不会再同步过去（会静默不一致）。
    """
    src = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if src is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    batch = src.batch
    if batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="批次已入库，配图归属不能再改")
    if src.question_id:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该题已入库，配图归属不能再改")

    if target_item_id is not None:
        target = (IngestItem.objects.for_org(org_id)
                  .filter(pk=target_item_id, batch=batch).first())
    elif target_seq is not None:
        target = (IngestItem.objects.for_org(org_id)
                  .filter(batch=batch, seq=int(target_seq)).first())
    else:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="必须指定目标题目（target_item_id 或 target_seq）")
    if target is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="目标题目不存在")
    # ★ 同题 = 「只改挂载点」。★ 这里原来是一刀切的
    #   `raise "目标题目与当前题目相同"` —— 于是素材管理抽屉里那个
    #   「挂载点」下拉（`setAttach` 传 `target_seq=自己的 seq`）**点了就 400**，
    #   B1 的「归属」动作实际不可用，而界面上只说「改归属失败」。
    #   改归属与挪到别的题是同一个动作的两半，不该互斥。
    same_item = target.id == src.id

    src_raw = dict(src.raw_segment or {})
    figs = list(src_raw.get("figures") or [])
    if index < 0 or index >= len(figs):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图不存在")

    point = (attach_point or "").strip().upper()
    from apps.common.constants import SUB_QUESTION_MAX

    allowed = (
        {"STEM", "MATERIAL"}
        | {f"OPTION_{c}" for c in "ABCDEFGH"}
        | {f"SUB_{i}" for i in range(1, SUB_QUESTION_MAX + 1)}
    )
    _kind = str((target.raw_segment or {}).get("kind") or "")
    if not point:
        # ★ 同题改挂载点时**必须**显式给：不给就推导回原值，等于什么都没改，
        #   而响应还是 200「配图归属已调整」—— 那是静默失败。
        if same_item:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="只改挂载点时必须给出 attach_point")
        # ★ 整题/材料头的图默认挂材料位（挂 STEM 会把零件图当题干图）
        point = "MATERIAL" if _kind in ("group", "multi") else "STEM"
    if point not in allowed:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail=f"不支持的挂载点 {point}")
    if _kind == "group":
        # 共用先决条件说明头只承载材料，没有小问位可用
        point = "MATERIAL"

    # ★★ 小问挂点必须真的存在（2026-11-16 · V-163）：
    #   原来只校验 `SUB_1..SUB_12` 这个**档位范围**，不看这题到底有几个小问 ——
    #   一道只有 2 问的整题照样能把图挂到 `SUB_7`，保存成功、界面显示
    #   「第 7 问」，而卷面上它会被排到最后一个问之后（或干脆按题干图印）。
    #   老师以为挂对了，学生拿到的卷子上图在别的问题下面。
    if point.startswith("SUB_"):
        if _kind != "multi":
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="只有整题（一题多问）才能把图挂到小问上",
            )
        _subs = [
            s for s in ((target.raw_segment or {}).get("sub_questions") or [])
            if isinstance(s, dict)
        ]
        _no = int(point[len("SUB_"):])
        if _no > len(_subs):
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(f"这题只有 {len(_subs)} 个小问，"
                        f"没有第 {_no} 问（挂载点 SUB_{_no}）"),
            )

    # ★ 一个挂载点最多一张图（前端已 disable 掉被占用的选项，但后端必须自己守）。
    host_figs = list((target.raw_segment or {}).get("figures") or [])
    clash = any(
        str(f.get("attach_point") or "").upper() == point
        for i, f in enumerate(host_figs) if not (same_item and i == index))
    if clash and same_item:
        # ★ 同题改点是老师**明确**选的挂载点，冲突必须拦：
        #   静默覆盖的表现是「刚才那张图不见了」，既不报错也没记录。
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"「{point}」已经挂了一张图，请先改掉那一张")

    old_fig = dict(figs[index])
    old_point = str(old_fig.get("attach_point") or "").upper()
    fig = dict(old_fig)
    fig.update({
        "attach_point": point,
        "binding_method": "MANUAL",
        "binding_confidence": 1.0,
        "manual": True,
    })

    # ★★ 跨题移动撞上「目标挂载点已有图」：不拒绝，也不覆盖 —— 标待确认。
    #   拒绝会让「把图挪过去」这个动作整个失败（老师得先去改那张再挪一次），
    #   覆盖则是「刚才那张图不见了」且不留痕。两条都不能走。
    #   规范口径就是 `AMBIGUOUS + 待确认`：两张都在，新图待老师处理。
    if clash and not same_item:
        fig["needs_review"] = True
        dbg = dict(fig.get("attach_debug") or {})
        dbg["ambiguous"] = f"目标「{point}」已有一张图，未覆盖"
        fig["attach_debug"] = dbg

    if same_item:
        figs[index] = fig
        src_raw["figures"] = figs
        src.raw_segment = src_raw
        src.save(update_fields=["raw_segment", "updated_at"])
    else:
        fig.setdefault("source_seq", src.raw_segment.get("printed_seq"))
        fig["moved_from_item_id"] = src.id
        figs.pop(index)
        src_raw["figures"] = figs
        src.raw_segment = src_raw

        tgt_raw = dict(target.raw_segment or {})
        tgt_figs = list(tgt_raw.get("figures") or [])
        tgt_figs.append(fig)
        tgt_raw["figures"] = tgt_figs
        target.raw_segment = tgt_raw

        src.save(update_fields=["raw_segment", "updated_at"])
        target.save(update_fields=["raw_segment", "updated_at"])

    # ★ G 组：老师改了配图归属 = 一条 ground truth，系统顺手记下来。
    #   只有挂载点**真的变了**才记（同题同点 = 没有信息）。
    if point != old_point:
        _auto_figure_feedback(
            org_id=org_id, user=user, item=src,
            old=old_fig, new=fig, old_point=old_point, new_point=point,
            same_item=same_item, target=target)

    if batch.status in (IngestBatchStatus.SEGMENTED,
                        IngestBatchStatus.REVIEWING):
        batch.status = IngestBatchStatus.REVIEWING
        batch.save(update_fields=["status"])

    return {
        "source": serialize_item(src),
        "target": serialize_item(target if not same_item else src),
        "moved": fig,
    }


def _enhance_formulas(raw_items: list[dict[str, Any]],
                      lexicon: dict[str, str] | None = None) -> None:
    """公式文本增强（第十轮第 3 项）：**只改无歧义写法，有歧义的只标记**。

    `lexicon` 是可选的**结构词典**（`{拍平串: φ80^{+a}_{-b}}`），由
    `extract.py` 从 PDF span 的**字号 + 基线**算出，随 `meta` 传进来。
    ★ 传 `None`（OCR 通道 / 手动框选 / 旧批次）时逐字节等于旧行为。

    ★★ 为什么放在建行之前、`_seg_snapshot()` 之前：
      快照是训练样本的 ground truth，记的是「系统当时给出的文本」。
      增强发生在快照之后，快照记的就会是**老师没见过的原文**，
      于是「切题算法给的题干」与「老师看到的题干」差一次替换，
      而两者都叫「系统结果」—— 这种偏差查不出来。

    ★ 为什么改得这么保守：这个平台录的是**别人出的卷子**，
      卷面把 `≤` 印成 `<` 也得以原样进去（`proofread_ocr` 那条边界）。
      所以 `O/0`、`l/1`、单位上标这些**有歧义**的一律只标记，
      交给老师在核对界面看一眼。
    """
    from apps.ingest import formula, formula_gate

    for raw in raw_items:
        # ★★ `answer` 是**结构化 JSON**（`{"value":"A"}` / `{"text":"60mm"}` /
        #   `{"blanks":[…]}`），不能整块 `str()` 丢给公式增强：
        #   `str({"value": "A"})` 是 `"{'value': 'A'}"`，一旦这一项触发了
        #   `fixes`，下面 `raw[key] = new[key]` 就把答案从 dict 覆盖成那串
        #   垃圾 —— 判分与组卷读不到答案，而界面只说「题干里的 x 改成了 ×」。
        #   2026-11-06 实测：同一批 8 道题里**第 1 题坏、第 2 题正常**，
        #   唯一差别就是第 1 题触发了半角 x→×，第 2 题没触发。这种「同批
        #   同构的数据一半好一半坏」最难查，因为代码看着完全合理。
        #   所以：只把**文本型**字段交出去，dict 的形状原地保持。
        fields: dict[str, str] = {
            "stem_text": str(raw.get("stem_text") or ""),
            "explanation": str(raw.get("explanation") or ""),
        }
        ans = raw.get("answer")
        ans_text_keys: list[str] = []
        if isinstance(ans, dict):
            for k in list(ans.keys()):
                v = ans.get(k)
                if isinstance(v, str) and v:
                    fields[f"answer_{k}"] = v
                    ans_text_keys.append(k)
        elif isinstance(ans, str):
            # 历史形态（答案还没解析成 JSON）→ 整块当文本处理
            fields["answer"] = ans
        opts = raw.get("options") or []
        for i, o in enumerate(opts):
            if isinstance(o, dict):
                fields[f"opt_{o.get('label') or i}"] = str(
                    o.get("content_text") or "")
        new, fixes, marks = formula.enhance_fields(fields, lexicon=lexicon)

        # ── P0 公式语法闸门（2026-11-10）──
        #
        # ★ 导入链路是坏 TeX 的**第一道入口**：`_extract_pdf` 的文本层
        #   可能把 `$…$` 切坏，`formula_lexicon` 的中间形态也可能碰上
        #   意料外的拼接。这里逐字段过一遍，坏了一律进 `warnings`。
        # ★ 与 `resegment` / `ai_rewrite` 用的是**同一个** `formula_gate`：
        #   三处各写一套判据，迟早出现「预览说好、导入说坏」。
        tex_issues: list[tuple[str, dict]] = []
        for key, val in new.items():
            for item in formula_gate.check(str(val or "")):
                tex_issues.append((key, item))

        if not fixes and not marks and not tex_issues:
            continue

        if "stem_text" in new:
            raw["stem_text"] = new["stem_text"]
        if "explanation" in new:
            raw["explanation"] = new["explanation"]
        # ★ answer 分两种：dict 就**原地改值**（形状一个字节都不动），
        #   str 才允许整块替换。`raw["answer"] = ans` 是多余的保险 ——
        #   万一将来有人把 ans 换成新对象，这里保证写回的还是同一个键。
        if isinstance(ans, dict):
            for k in ans_text_keys:
                key = f"answer_{k}"
                if key in new:
                    ans[k] = new[key]
            raw["answer"] = ans
        elif isinstance(ans, str) and "answer" in new:
            raw["answer"] = new["answer"]
        for i, o in enumerate(opts):
            if not isinstance(o, dict):
                continue
            key = f"opt_{o.get('label') or i}"
            if key in new:
                o["content_text"] = new[key]

        # 逐条进 `warnings`：这是老师唯一一定会看到的通道。
        # ★ 格式必须是 `CODE: 详情`（前端 `splitWarning` 按第一个冒号切）。
        warns = list(raw.get("warnings") or [])
        if fixes:
            detail = "、".join(
                f"{f['field']} {f['rule']}×{f['count']}" for f in fixes[:3])
            warns.append(f"FORMULA_TEXT_FIXED: {detail}")
        for m in marks:
            warns.append(f"FORMULA_SUSPECT: {m['hint']}（{m['sample']}）")
        for key, item in tex_issues:
            warns.append(f"TEX_INVALID: {key} {item['detail']}")
        raw["warnings"] = warns
        # 留档：改了什么、可疑在哪。界面不直接渲染这两项，
        # 但「为什么题干里的 x 变成 ×」必须能查到。
        raw["formula_fixes"] = fixes
        raw["formula_suspects"] = marks
        if tex_issues:
            raw["formula_issues"] = [
                {"field": k, **it} for k, it in tex_issues]


def _seg_snapshot(raw: dict[str, Any]) -> dict[str, Any]:
    """切题结果的**不可变**快照（G 组训练样本的 ground truth）。

    ★★ 为什么必须单独存一份，而不是读 `raw_segment`：
      `raw_segment` 是老师随后要改的东西。改完题干、改完配图挂载点之后，
      「系统当时切成了什么」就**再也拿不到**了。训练页于是拿改后的文本
      当 `before`，与老师给的 `after` 一比 —— 差异为空，
      画像里「漏切」「切碎了」永远 0 次。这是**不报错的错**：
      页面照常显示，只是训练毫无效果。

    ★ 只存「判定用得着的」字段，不整份复制 `raw_segment`：
      一份 51 题的卷子，整份复制会让每题多占一份 JSON；
      而训练只需要题干/选项/行区间/题型/**配图挂载点**这几项。

    ★ 选项只存 `label + content_text`：不存图（图在 `figures` 里另有引用），
      存了快照会随图片裁剪变旧，反而变成第二份会过期的真值。
    """
    opts = raw.get("options") or []
    return {
        "v": 1,
        "stem_text": str(raw.get("stem_text") or ""),
        "options": [
            {"label": str(o.get("label") or ""),
             "content_text": str(o.get("content_text") or "")}
            for o in opts if isinstance(o, dict)
        ],
        "qtype": str(raw.get("qtype") or ""),
        "kind": str(raw.get("kind") or "single"),
        "printed_seq": raw.get("printed_seq"),
        "source_line": raw.get("source_line"),
        "line_end": raw.get("line_end"),
        # ★ G 组 FIGURE_ATTACH 的 ground truth 就是它：
        #   系统当时把每张图挂在了哪。老师改了 → 这是「判错了」的证据。
        "figures": [
            {"asset_id": f.get("asset_id"),
             "attach_point": str(f.get("attach_point") or ""),
             "binding_method": str(f.get("binding_method") or "")}
            for f in (raw.get("figures") or []) if isinstance(f, dict)
        ],
    }


def _auto_figure_feedback(
    *, org_id: int, user, item, old: dict[str, Any], new: dict[str, Any],
    old_point: str, new_point: str, same_item: bool, target,
) -> None:
    """G 组：把「老师改了配图」自动记成一条待复核的训练反馈。

    ★ 失败**不影响主流程**：记反馈是旁路，它抛错不该让「改归属」失败
      （老师改图的动作必须成）。但不许 `except: pass` —— 记的是 warning 日志。
    """
    try:
        from apps.ingest import training

        training.record_auto_figure_feedback(
            org_id=org_id, user=user, item=item,
            diff=[{"path": "figures[].attach_point",
                   "from": old_point, "to": new_point}],
            before={"seq": item.seq, "attach_point": old_point,
                    "asset_id": old.get("asset_id"),
                    "binding_method": old.get("binding_method") or ""},
            after={"seq": item.seq, "attach_point": new_point,
                   "asset_id": new.get("asset_id"),
                   "binding_method": "MANUAL"},
            note=(f"第 {item.seq} 题：{old_point} → {new_point}"
                  + ("" if same_item
                     else f"（挪到第 {target.seq} 题）")),
        )
    except Exception as exc:  # noqa: BLE001
        # ★ 不是 `pass`：主流程照走，但必须留痕，否则「自动训练没数据」
        #   永远查不出是这里挂了。
        logger.warning("G 组自动反馈写入失败 item=%s: %s: %s",
                       item.id, type(exc).__name__, exc)


def create_item_from_rect(
    *,
    org_id: int,
    user,
    batch_id: int,
    page_no: int,
    rect: list[float],
    qtype: str = "",
) -> dict[str, Any]:
    """在 **BANK 批次**里手动框选切出一道题，落成 `IngestItem`（V-101）。

    ★★ 为什么必须有这一步：`manual.recognize()` 是**只读**的（它自己 docstring
      写明「识别即写库会让框错一次变成库里错一条」），而 `IngestItem` 全程只在
      `start_batch()` 里 `bulk_create`。于是老师们看得到识别结果，
      **没有任何办法把它变成一道题** —— 这就是「入口没有」的实质。

    ★★★ 落点必须是题库那条线：
       · `purpose` 必须是 `BANK`。真题批次走 `apps.exam`，两条线一旦串了，
         真题会污染组卷池（`ExamItem` → `Question` 的桥接是明令不做的）。
       · 选项键名要转：`manual` 出厂是 `{label, text}`，而
         `IngestItem.raw_segment.options` 的口径是 `{label, content_text}`
         （题库口径）。不转就是「四个选项全空、接口 200、页面显示选项齐全」
         —— V-78 踩过一次，这次是反方向。
       · 每题写 `source_ref{page, bbox}`，否则画布画不回已录的题、
         也没法跨天续录。

    ★ `qtype` 是老师**明确选**的题型。手动切题本来就是「自动切题/自动判型
      没弄对」时才用的，再让机器猜一次没有意义：一道分析题只有一段答案文字、
      没有选项也没有 `____`，推断层只能给出「题型无法判断 → 仍然按单选」，
      然后 `apply_batch` 在入库时才炸。传了就照传的来，不传才推断。
      推断不出时**不静默**，告警里带 `TYPE_INFERRED` 让老师核对。
    """
    from apps.ingest import manual
    from apps.ingest.models import IngestPage

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
    if batch.purpose != "BANK":
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=("这是真题录入批次（MANUAL），不能往里加题库导入的题。"
                    "真题请到「真题 → 框选录入」里录"),
        )
    if batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="批次已完成，不能再加题")

    page = IngestPage.objects.filter(batch=batch, page_no=page_no).first()
    if page is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                      detail=f"第 {page_no} 页不存在（老批次需重新导入）")

    res = manual.recognize(
        lines=page.lines or [],
        rect=rect,
        field=manual.FIELD_ITEM,
        page_width=float(page.width or 0),
    )
    stem = str(res.get("value") or "").strip()
    if not stem:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=("框里没识别到题干。把框拉大一点，"
                    "或者确认这一页的行表已经生成（老批次没有行表）"),
        )

    # ★★ 键名转换：`text` → `content_text`。见函数 docstring 第三条。
    options = [
        {"label": str(o.get("label") or "").upper(),
         "content_text": str(o.get("content_text") or o.get("text") or "")}
        for o in (res.get("options") or [])
        if str(o.get("label") or "").strip()
    ]
    for o in options:
        if not o["content_text"]:
            logger.warning("手动切题：选项 %s 内容为空（page=%s）",
                           o["label"], page_no)

    # ★ C3：手动框选也是一条切题出口，题号一样要剥
    #   （`normalize_item` 只覆盖自动切题那几条路，这里不过它）。
    stem, seq_prefix = strip_stem_seq(stem)
    answer_text = str(res.get("answer_text") or "").strip()
    if qtype:
        why = ""
        chosen = qtype
    else:
        chosen, why = _infer_qtype(stem, options, answer_text, "")
    answer, ans_warns = (_parse_answer(chosen, answer_text)
                         if answer_text else (None, []))

    warnings = list(res.get("warnings") or [])
    _append_type_warning(warnings, why)
    warnings.extend(ans_warns)
    if not answer_text:
        warnings.append("ANSWER_MISSING")
    warnings.append("MANUAL_CROP: 手动框选录入，请核对题干与选项是否被框全")

    bbox = res.get("bbox") or [float(v) for v in rect]
    raw_segment: dict[str, Any] = {
        "kind": "single",
        "qtype": chosen,
        "stem_text": stem,
        "seq_prefix": seq_prefix,
        "options": options,
        "answer": answer,
        "answer_raw": answer_text,
        "explanation": str(res.get("analysis_text") or "").strip(),
        "printed_seq": res.get("printed_seq"),
        "source_batch": batch.id,
        "warnings": warnings,
    }

    with transaction.atomic():
        from django.db.models import F

        max_seq = (IngestItem.objects.filter(batch=batch)
                   .aggregate(m=Max("seq"))["m"]) or 0
        item = IngestItem.objects.create(
            org_id=org_id,
            batch=batch,
            seq=int(max_seq) + 1,
            raw_segment=raw_segment,
            source_ref={"page": page_no, "bbox": bbox},
            status=IngestItemStatus.PENDING,
        )
        # ★★ C4（2026-11-04）：手动补题**必须回写** `detected_count`。
        #   原来这里只 `save(update_fields=["status"])`，计数停在自动切题
        #   那一刻的值 —— 而 `confirm_rate`、`Q(n_in_db__lt=F("detected_count"))`、
        #   `_expected_items()` 的兜底全按它算，且**都不报错**，
        #   表现只是「确认完了还永远差一道」。
        IngestBatch.objects.filter(pk=batch.pk).update(
            detected_count=F("detected_count") + 1)
        # ★ 只在这两个状态下推进：`PARSING` 推进会把「正在切题」改成「校对中」，
        #   自动切题结束时反而写不回 SEGMENTED（不报错，只是状态回退）。
        if batch.status in (IngestBatchStatus.UPLOADED,
                            IngestBatchStatus.SEGMENTED):
            IngestBatch.objects.filter(pk=batch.pk).update(
                status=IngestBatchStatus.REVIEWING)
            batch.status = IngestBatchStatus.REVIEWING
        # 让内存里的对象与库一致（调用方可能接着读它）
        batch.refresh_from_db(fields=["detected_count"])

    return {
        "item": serialize_item(item),
        "recognize": {
            "bbox": bbox,
            "line_count": res.get("line_count") or 0,
            "warnings": res.get("warnings") or [],
        },
    }


def _course_id_of_item(item: IngestItem) -> int | None:
    """从校对项已选的知识点反查课程。

    ★ 不从批次或请求体猜：图要进图库就必须知道挂哪门课，
      猜错就是「图挂到别的课去了」，而它在界面上看不出来。
    """
    raw = item.raw_segment or {}
    node_id = raw.get("node_id")
    if not node_id:
        return None
    from apps.knowledge.models import KnowledgeNode

    row = (KnowledgeNode.objects.for_org(item.org_id)
           .filter(pk=node_id)
           .values("task__chapter__course_id")
           .first())
    return (row or {}).get("task__chapter__course_id")


def _attach_asset_ref(*, org_id: int, asset_id: int) -> None:
    """给配图资源记一次引用（`Asset.ref_count`）。

    ★ 为什么现在才加：`upload_directly` 出来的资源 `ref_count` **从 0 起算**
      （`media/services.py` 明确「新行的引用由调用方自己 attach」），
      而导入侧从来没 attach 过 —— 于是配图资源的引用数恒为 0，
      `delete_asset()` 那条「`ref_count > 0` 拒删」的铁律对配图**永不生效**：
      一张已经被三道题引用的图能被悄悄删掉，下游全是死链且不报错。

    ★ 为什么加在这里而不是 `MediaService.upload_directly`：
      上传 ≠ 被引用。裁出来但没挂到任何题上的图（老师裁完又放弃）
      不该把资源钉住。
    """
    from apps.media.services import MediaService

    try:
        MediaService.attach(org_id=org_id, asset_id=int(asset_id), count=1)
    except Exception as exc:  # noqa: BLE001
        # ★ 引用计数失败**不阻断挂图**：它保护的是「别误删」，
        #   不是挂图的前置条件。但要说出来 —— 静默吞掉等于没有这次调用。
        logger.warning("配图引用计数 +1 失败 asset=%s：%s", asset_id, exc)


def _release_asset_ref(*, org_id: int, asset_id: int) -> None:
    """释放一次引用（与 `_attach_asset_ref` 成对）。

    ★★ 只对**带 `ref_attached` 标记**的图调：存量数据里这一份引用从来没加过，
      对它 release 会把别人的引用减掉（`ref_count` 是 `Greatest(x-1, 0)`，
      减错了不报错，只是铁律从此形同虚设）。
    """
    from apps.media.services import MediaService

    try:
        MediaService.detach(org_id=org_id, asset_id=int(asset_id), count=1)
    except Exception as exc:  # noqa: BLE001
        logger.warning("配图引用计数 -1 失败 asset=%s：%s", asset_id, exc)


def undo_auto_split(
    *,
    org_id: int,
    user,
    item_id: int,
    source_figure_ref: str = "",
) -> dict[str, Any]:
    """C1 · 撤销一次自动拆分：删掉拆出来的 N 张，把原图放回来。

    ★★ 还原靠 `auto_splits` 记录，不靠「原图还在」—— 原图按 C2 已经
      从 `figures` 里移除了（否则界面上会同时出现原图和它的四个碎片，
      老师得分两次删）。但**资源一直留着**（不物理删），所以放得回来。

    ★ 原图放回来时带 `needs_review=True`：它本来就是因为「拆不动/没把握」
      才需要老师看一眼，撤销之后这个判断没有变。
      直接标成已确认等于替老师跳过了配图门禁。

    ★ `source_figure_ref` 为空取**最近一次**拆分：一题被拆两次是可能的
      （同一页两张拼图），但撤销按钮总是贴在某一次上，
      前端会把 ref 原样带回。取最近一次只是兜底，不是默认行为。
    """
    item = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    if item.batch.status == IngestBatchStatus.COMPLETED or item.question_id:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该题已入库，配图不能再改")

    raw = dict(item.raw_segment or {})
    splits = list(raw.get("auto_splits") or [])
    if not splits:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="这一题没有自动拆分的图")
    rec = next((s for s in splits
                if str(s.get("source_figure_ref") or "") == source_figure_ref),
               splits[-1])

    figs = [dict(f) for f in (raw.get("figures") or [])]
    doomed = {int(b.get("asset_id") or 0)
              for b in (rec.get("blocks") or []) if b.get("asset_id")}
    kept: list[dict[str, Any]] = []
    for f in figs:
        if int(f.get("asset_id") or 0) in doomed:
            if f.get("ref_attached"):
                _release_asset_ref(org_id=org_id, asset_id=int(f["asset_id"]))
            continue
        kept.append(f)

    if rec.get("source_asset_id"):
        kept.append({
            "asset_id": int(rec["source_asset_id"]),
            "page": rec.get("page"),
            "bbox": rec.get("bbox"),
            "bbox_px": _fig_bbox_px(rec.get("bbox")),
            "attach_point": rec.get("attach_point_original") or "OPTIONS",
            "binding_method": "SEQUENCE",
            "binding_confidence": None,
            "needs_review": True,
            "manual": False,
            "attach_debug": {"auto_split": "UNDONE"},
        })

    raw["figures"] = kept
    raw["auto_splits"] = [s for s in splits if s is not rec]
    item.raw_segment = raw
    item.save(update_fields=["raw_segment", "updated_at"])

    # ★ G 组：撤销自动拆分 = 老师在说「这次自动拆分是判错的」。
    #   这是一条比改挂载点更强的证据（系统自作主张拆了四张，老师否了），
    #   同样记成 AUTO + 待复核。
    try:
        from apps.ingest import training

        training.record_auto_figure_feedback(
            org_id=org_id, user=user, item=item,
            diff=[{"path": "figures[].auto_split",
                   "from": "拆出 %d 张" % len(doomed), "to": "撤销，还原原图"}],
            before={"seq": item.seq, "auto_split": True,
                    "blocks": len(doomed),
                    "source_figure_ref": str(rec.get("source_figure_ref") or "")},
            after={"seq": item.seq, "auto_split": False,
                   "restored_asset_id": rec.get("source_asset_id")},
            note=f"第 {item.seq} 题：撤销自动拆分（{len(doomed)} 张）",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("G 组自动反馈写入失败（撤销拆分）item=%s: %s: %s",
                       item.id, type(exc).__name__, exc)
    return {
        "item": serialize_item(item),
        "restored_asset_id": rec.get("source_asset_id"),
        "removed": len(doomed),
    }


#: 「共用」被跳过的原因 —— 码要稳定，文案在视图里转。
SHARE_SKIP_NOT_FOUND = "TARGET_NOT_FOUND"
SHARE_SKIP_IN_LIBRARY = "TARGET_IN_LIBRARY"
SHARE_SKIP_ALREADY = "ALREADY_HAS_FIGURE"
SHARE_SKIP_DISCARDED = "TARGET_DISCARDED"


def share_figure(
    *,
    org_id: int,
    user,
    item_id: int,
    index: int,
    targets: list[int],
) -> dict[str, Any]:
    """把**同一张图**挂到本批别的题上（一图多配 · 第十轮）。

    高考/职教真题里「一张图服务连续几道题」是常态（卷面就写「第 12-15 题图」），
    自动判据能覆盖图注写得规整的那部分（`SHARED_CAPTION`），剩下的靠老师点
    「共用」勾几道题。

    ★★ 为什么不是「多题引用同一行」：每题都要能独立改挂载点、独立删。
      共享一行时「在 A 题上删掉」会把 B 题的图一起删掉，而界面上只删了一张。
      所以逐题各写一条 `figures[]`，共用同一个 `asset_id`。

    ★ 目标题已入库（`question_id`）→ 跳过并报原因：入库题的配图在题库侧，
      这里改不到，静默跳过会让老师以为挂上了。

    ★ 幂等：目标题已有同一张 asset → 跳过（不报错），重复点「共用」无害。
    """
    from apps.ingest.models import IngestItem

    src = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if src is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    if src.batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="批次已入库，素材不能再改")
    if src.question_id:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该题已入库；共用请到题库里做")

    raw = dict(src.raw_segment or {})
    figs = [dict(f) for f in (raw.get("figures") or [])]
    if index < 0 or index >= len(figs):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                      detail=f"这张素材不存在（本题共 {len(figs)} 张）")
    fig = dict(figs[index])
    aid = int(fig.get("asset_id") or 0)
    if not aid:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="这张素材没有图片文件，无法共用")

    wanted = [int(t) for t in (targets or []) if int(t) != int(src.id)]
    if not wanted:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="请至少勾选一道题")

    shared: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    touched: list[int] = []
    for tid in wanted:
        target = IngestItem.objects.for_org(org_id).filter(
            pk=tid, batch_id=src.batch_id).first()
        if target is None:
            skipped.append({"id": tid, "reason": SHARE_SKIP_NOT_FOUND})
            continue
        if target.question_id:
            skipped.append({"id": tid, "reason": SHARE_SKIP_IN_LIBRARY})
            continue
        if (target.status or "") == "DISCARDED":
            skipped.append({"id": tid, "reason": SHARE_SKIP_DISCARDED})
            continue
        t_raw = dict(target.raw_segment or {})
        t_figs = [dict(f) for f in (t_raw.get("figures") or [])]
        if any(int(f.get("asset_id") or 0) == aid for f in t_figs):
            skipped.append({"id": tid, "reason": SHARE_SKIP_ALREADY})
            continue
        row: dict[str, Any] = {
            "asset_id": aid,
            "attach_point": ("MATERIAL"
                             if (t_raw.get("kind") or "") in ("group", "multi")
                             else "STEM"),
            "binding_method": "SHARED_MANUAL",
            "binding_confidence": 1.0,
            "manual": True,
            "ref_attached": True,
            "shared": True,
            "shared_from": int(src.id),
            "shared_seq": fig.get("shared_seq") or [],
            "source_page": fig.get("page"),
            "source_seq": t_raw.get("printed_seq"),
        }
        # ★ 坐标跟着走：共用图在每道题里都要能「调整」预填原框。
        #   ★ 走 `_coord_fields` 而不是直接抄三个键 —— 直接抄会把 `None`
        #     写成 `"bbox_px": null`，于是「有没有坐标」这件事在数据里
        #     有两种表达，判据和界面各认一种。
        row.update(_coord_fields({
            "page": fig.get("page"),
            "bbox": fig.get("bbox"),
            # 源图自己的 bbox_px 就是页图 px，正好是 `rect` 的口径
            "rect": fig.get("bbox_px"),
        }))
        for key in ("width", "height"):
            if fig.get(key) is not None:
                row[key] = fig[key]
        t_figs.append(row)
        t_raw["figures"] = t_figs
        target.raw_segment = t_raw
        target.save(update_fields=["raw_segment", "updated_at"])
        _attach_asset_ref(org_id=org_id, asset_id=aid)
        shared.append({"id": int(target.id), "seq": t_raw.get("printed_seq")})
        touched.append(int(target.id))

    # 源图记一份共用清单：界面据此显示「已共用 N 题」，
    # 也让「再点一次共用」知道之前挂过谁（不靠反查全部题）。
    if touched:
        prev = [int(x) for x in (fig.get("shared_item_ids") or [])]
        fig["shared_item_ids"] = sorted({*prev, *touched})
        figs[index] = fig
        raw["figures"] = figs
        src.raw_segment = raw
        src.save(update_fields=["raw_segment", "updated_at"])

    src.refresh_from_db()
    return {
        "item": serialize_item(src),
        "shared": shared,
        "skipped": skipped,
        "touched": touched,
    }


def remove_figure(
    *,
    org_id: int,
    user,
    item_id: int,
    index: int,
    reason: str = "",
) -> dict[str, Any]:
    """删掉某题的一张素材（B1 · 2.1）。

    ★★ 只摘**这一题对这张图的引用**，**不物理删 `Asset`**：
      同一张图可能被别的题引用（切题判据会把它挂到多题，也可能已经入库
      成 `QuestionImage`）。物理删了就是一片死链，而且当时不报错。
      资源归零后由既有的清理策略（`retain_until` + `ref_count == 0`）处理。

    ★★ 为什么删的是 `raw_segment.figures[index]` 而不是「按 asset_id 找」：
      同一张图在同一题里理论上只有一个挂载点，但**数组里可能有两条指向
      同一 asset 的历史脏数据**（上一轮人工调整留下的）。按 asset 删会
      一次删掉两条，老师只点了一次删除。

    ★ `index` 会**重排**：删中间一张，后面所有图的下标前移一位。
      这是前端预览缓存最容易错的地方（见 `ImportView` 的预览 key），
      所以返回值带**删完之后的完整 figures**，前端照它重画，不许自己算。
    """
    item = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    if item.batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="批次已入库，素材不能再删")
    if item.question_id:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该题已入库，素材不能再删")

    raw = dict(item.raw_segment or {})
    figs = [dict(f) for f in (raw.get("figures") or [])]
    if index < 0 or index >= len(figs):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                      detail=f"这张素材不存在（本题共 {len(figs)} 张）")

    removed = figs.pop(index)
    if removed.get("ref_attached") and removed.get("asset_id"):
        _release_asset_ref(org_id=org_id, asset_id=int(removed["asset_id"]))

    raw["figures"] = figs
    # ★ 拆分记录同步（C1）：删掉的是某一块碎片时，记录里那一块要摘掉，
    #   否则「撤销自动拆分」会去删一个已经不存在的 asset，
    #   表现是「点了撤销、题上少了一张别的图」。
    splits: list[dict[str, Any]] = []
    for s in (raw.get("auto_splits") or []):
        blocks = [b for b in (s.get("blocks") or [])
                  if int(b.get("asset_id") or 0)
                  != int(removed.get("asset_id") or 0)]
        # ★ 一块都不剩也**保留记录**：撤销还能把原图放回来，
        #   那正是老师「四张都删错了」之后唯一的后悔药。
        splits.append({**s, "blocks": blocks})
    if splits:
        raw["auto_splits"] = splits

    item.raw_segment = raw
    item.save(update_fields=["raw_segment", "updated_at"])

    return {
        "item": serialize_item(item),
        "removed": {
            "index": index,
            "asset_id": removed.get("asset_id"),
            "attach_point": removed.get("attach_point") or "",
            "reason": reason or "TEACHER_DELETED",
        },
        "remaining": len(figs),
    }


def confirm_figure(
    *,
    org_id: int,
    user,
    item_id: int,
    index: int,
) -> dict[str, Any]:
    """老师确认「这张素材挂在这道题的这个位置是对的」（第七轮 · 配图确认入口）。

    ★★ 这一关原来**在导入链路上完全没有入口**：`figureNeedsReview()` 在
      核对界面显示「待确认」标签，但界面上没有任何按钮能清掉它；
      `FigureConfirmView` 是 `questionbank` 的端点，打的是**已入库**的
      `QuestionImage`，而核对界面里的图还在 `raw_segment.figures` 里。
      于是标签一直挂着，老师只能等入库后跑去题库再确认一遍。

    ★ 业务口径（2026-11-06 已拍板）：**只标在核对阶段**。
      本函数只改 `raw_segment.figures[index]`，**入库路径一个字节都不读它**
      —— `_attach_figures()` 挂出来的 `QuestionImage.review_status` 仍是
      `PENDING`，仍需在题库侧过门禁。写在这里是为了不让人误以为
      「核对界面确认过 = 可以组卷了」（默认未确认的题永久不可组卷）。

    ★ `confirmed_by` / `confirmed_at` 仍然写：**它们是审计凭据，不是生效开关**。
      将来若要把这一关带到入库，改的是 `_attach_figures()`，不是这里。

    ★ 幂等：已经确认过的图再点一次，返回 `already=True` 而不是报错 ——
      两个老师先后看同一道题是常态，第二个不该看到红字。
    """
    item = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    if item.question_id:
        # ★ 报错而不是静默通过：已入库的图在 `QuestionImage` 上，
        #   这里清 `needs_review` 对组卷没有任何影响，静默成功等于骗人。
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail="这道题已入库，配图请到题库确认（这里的确认不会改变组卷门禁）",
        )

    raw = dict(item.raw_segment or {})
    figs = [dict(f) for f in (raw.get("figures") or [])]
    if index < 0 or index >= len(figs):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                      detail=f"这张素材不存在（本题共 {len(figs)} 张）")

    fig = figs[index]
    already = not fig.get("needs_review") and bool(fig.get("confirmed_at"))
    if not already:
        fig.pop("needs_review", None)
        fig["confirmed_by"] = user.id
        fig["confirmed_at"] = timezone.now().isoformat()
        fig["confirm_method"] = "MANUAL"
        figs[index] = fig
        raw["figures"] = figs
        item.raw_segment = raw
        item.save(update_fields=["raw_segment", "updated_at"])

    return {
        "item": serialize_item(item),
        "confirmed": {
            "index": index,
            "asset_id": fig.get("asset_id"),
            "attach_point": fig.get("attach_point") or "",
            "already": already,
        },
    }


def _figure_coords(src: dict[str, Any]) -> tuple[Any, Any, Any]:
    """挂图请求里的 `page` / `rect` / `bbox` → `(page, bbox_pt, bbox_px)`。

    ★★ 为什么必须在这里算（第十轮实测）：
      裁剪与一键分割都**知道**自己是从哪个框裁出来的（`crop_figures_batch`
      逐框返回 `rect`），但第一版挂图只传了 `asset_id` + `attach_point`。
      于是图落库后**没有任何页内坐标**，老师下次点「调整」得到的是
      「这张图没有可用坐标，已切到整页框选：请手动框住它」——
      而他刚刚才框过。框对了却要再框一次，是最容易被当成「功能坏了」的那种错。

    ★ 三个口径一次算清，别让调用方各算各的：
      · `rect` 是 **200dpi 页图 px**（画布口径）→ 它就是 `bbox_px`，
        反向除 `px_per_pt()` 得到 PDF 点；
      · 只有 `bbox`（PDF 点，老调用方）→ `bbox_px` 由 `rect_pts_to_px` 换算；
      · 两个都没有 → 都返回 `None`（诚实为空，不编一个框）。
    """
    page = src.get("page")
    rect = src.get("rect")
    if isinstance(rect, (list, tuple)) and len(rect) == 4:
        try:
            px = [round(float(v), 2) for v in rect]
        except (TypeError, ValueError):
            px = []
        if px:
            from apps.ingest.pages import px_per_pt

            k = px_per_pt()
            return page, [round(v / k, 2) for v in px], px
    bbox = src.get("bbox")
    return page, bbox, _fig_bbox_px(bbox)


def _coord_fields(src: dict[str, Any]) -> dict[str, Any]:
    """`_figure_coords()` 的**落库版**：有才写键，没有就不写。

    ★ 别把 `None` 写进 JSON：`"bbox_px": null` 与「没有 bbox_px」在界面上
      是同一件事（前端判 `Array.isArray` + 长度 4），但在数据层是两件事 ——
      前者让「键是否存在」这类判据失真，也让存储里堆一批空坐标。
      ★ 同理 `page`：没有页码时**不要**从旧记录继承，否则换图之后
      「调整」会去读上一张图所在的页。
    """
    page, bbox_pt, bbox_px = _figure_coords(src)
    out: dict[str, Any] = {}
    if page is not None:
        out["page"] = page
    if bbox_pt is not None:
        out["bbox"] = bbox_pt
    if bbox_px is not None:
        out["bbox_px"] = bbox_px
    return out


def attach_figures(
    *,
    org_id: int,
    user,
    item_id: int,
    figures: list[dict[str, Any]],
    family: dict[str, Any] | None = None,
    replace_index: int | None = None,
    replace_by_attach_point: bool = False,
) -> dict[str, Any]:
    """把**新裁出来的**图追加/替换到某题的挂载点（题干 / OPTION_A~D）。

    ★ 与 `move_figure()` 的分工：那个搬「已有的图」，这个提交「新裁的图」。
      没有这一步，老师裁完四张选项图只有一张能挂上，剩下三张无处可去 ——
      这是「四选项图拆不开」的另一半原因。

    ★★ 同一张 asset 在同一题内**只允许一个挂载点**：重复提交时改挂载点，
      不新增一条。否则题详情里同一张图会出现在题干和选项两处，
      而 `QuestionImage` 那边是两条独立记录，入库后照着写两遍。

    ★★ A4（2026-11-04）「调整」与「添加」是**两个动作**：
      · `replace_index` 给了 → **替换**该位置那张素材（素材数不变）。
        旧 asset 只摘本条的引用（不物理删），新 asset 记一次引用；
        旧图的 `bbox_px` 必须清掉 —— 它是按旧 `bbox` 算的，
        留着会让裁剪框预填到「上一张图的位置」，而界面看不出是旧坐标。
      · `replace_index` 为空 → **追加**（素材数 +1）。「另存为新素材」
        与顶部「添加」都走这条。
      ★ 一次只允许替换一张：`figures` 长度必须为 1。批量替换的语义
        是「改哪几张」，而老师在界面上一次只可能点开一张图调整。

    ★ `family` 给了才会建族，且要求本题的 OPTION_A~D 正好齐四张。
      少一张就 400 —— 族不足 4 张永远出不了题，而界面上会显示「已建族」。
    """
    from apps.common.constants import AssetKind
    from apps.media.models import Asset

    item = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    if item.batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="批次已入库，配图不能再改")
    if item.question_id:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该题已入库，配图不能再改")

    raw = dict(item.raw_segment or {})
    is_group = (raw.get("kind") or "") == "group"
    figs = [dict(f) for f in (raw.get("figures") or [])]
    by_asset = {f.get("asset_id"): f for f in figs if f.get("asset_id")}

    allowed: set[str] = {"STEM", "MATERIAL"} | {f"OPTION_{c}" for c in "ABCDEFGH"}
    # ★ 整题的小问挂点（SUB_1..SUB_12）：裁好的图可以直接挂到某一问上
    from apps.common.constants import SUB_QUESTION_MAX

    allowed |= {f"SUB_{i}" for i in range(1, SUB_QUESTION_MAX + 1)}
    wanted: list[tuple[int, str, dict[str, Any]]] = []
    for f in figures:
        try:
            aid = int(f.get("asset_id") or 0)
        except (TypeError, ValueError):
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"asset_id 不合法：{f.get('asset_id')!r}") from None
        point = str(f.get("attach_point") or "").upper()
        if point not in allowed:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"不支持的挂载点 {point or '（空）'}")
        if is_group:
            point = "MATERIAL"
        wanted.append((aid, point, dict(f)))

    asset_ids = {aid for aid, _p, _f in wanted if aid}
    found = set(Asset.objects.filter(
        pk__in=asset_ids, org_id=org_id, kind=AssetKind.QUESTION_FIGURE,
    ).values_list("pk", flat=True))
    missing = sorted(asset_ids - found)
    if missing:
        raise ZfError(
            ErrorCode.COMMON_NOT_FOUND,
            detail=f"图不存在、不属于本机构或不是配图资源：{missing}",
        )

    replaced = False
    if replace_index is not None:
        # ── A4 · 「调整」：替换这一张，素材数不变 ──
        if len(wanted) != 1:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(f"「调整」一次只能替换一张素材（收到 {len(wanted)} 张）。"
                        "要再加图请用「添加」"),
            )
        if replace_index < 0 or replace_index >= len(figs):
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail=f"这张素材不存在（本题共 {len(figs)} 张）",
            )
        old = dict(figs[replace_index])
        old_aid = int(old.get("asset_id") or 0)
        aid, point, src = wanted[0]
        # ★ 只摘**这一条**的引用：同一 asset 可能还挂在本批别的题上，
        #   物理删就是一片死链。`ref_attached` 是「这份引用是我加的」的凭据，
        #   没有它的旧图（切题时落的）本来就没记引用，不许凭空减。
        if old.get("ref_attached") and old_aid:
            _release_asset_ref(org_id=org_id, asset_id=old_aid)
        row = {
            **old,
            "asset_id": aid,
            "attach_point": point,
            "binding_method": "MANUAL",
            "binding_confidence": 1.0,
            "manual": True,
            "ref_attached": True,
        }
        # ★★ 旧图的派生字段全部作废：
        #   `bbox_px` 是按旧 `bbox` 算的，留着会让**下次「调整」预填到上一张图的位置**；
        #   `page` 同理 —— 换图之后还指着旧页，框会画到另一页上去；
        #   `needs_review` / `attach_debug` 是旧判据的结论，老师刚手工改过就不该再顶着它们。
        for stale in ("page", "bbox", "bbox_px", "needs_review", "attach_debug",
                      "auto_split", "source_figure_ref", "source_figure_asset_id",
                      "split_rect"):
            row.pop(stale, None)
        # ★ 上面这一串是**清旧值**，所以新坐标必须在清完之后再写回去 ——
        #   写在 `row = {…}` 里会被最后那条 `row.pop("bbox_px")` 一起清掉，
        #   表现是「调整过的图永远预填不了框」，而代码看着完全合理。
        row.update(_coord_fields(src))
        figs[replace_index] = row
        by_asset = {f.get("asset_id"): f for f in figs if f.get("asset_id")}
        _attach_asset_ref(org_id=org_id, asset_id=aid)
        # ★ 拆分记录同步：不换 asset 的话，「撤销自动拆分」会去找一张
        #   已经被替换掉的旧 asset，表现是「点了撤销什么都没发生」。
        for split in (raw.get("auto_splits") or []):
            for blk in (split.get("blocks") or []):
                if old_aid and int(blk.get("asset_id") or 0) == old_aid:
                    blk["asset_id"] = aid
        replaced = True
    else:
        if replace_by_attach_point:
            target_points = {p for _aid, p, _src in wanted}
            kept: list[dict[str, Any]] = []
            for old in figs:
                old_pt = str(old.get("attach_point") or "").upper()
                if old_pt in target_points:
                    old_aid = int(old.get("asset_id") or 0)
                    if old.get("ref_attached") and old_aid and old_aid not in asset_ids:
                        _release_asset_ref(org_id=org_id, asset_id=old_aid)
                else:
                    kept.append(old)
            figs = kept
            by_asset = {f.get("asset_id"): f for f in figs if f.get("asset_id")}
        for aid, point, src in wanted:
            if aid in by_asset:
                by_asset[aid].update({
                    "attach_point": point,
                    "binding_method": "MANUAL",
                    "binding_confidence": 1.0,
                    "manual": True,
                })
                continue
            row = {
                "asset_id": aid,
                "attach_point": point,
                "binding_method": "MANUAL",
                "binding_confidence": 1.0,
                "manual": True,
                # ★ 引用计数：挂上就记一次引用，删素材时才好还原。
                #   见 `remove_figure()` —— 没有这个标记就分不清
                #   「这一份引用是我加的」和「题库另有一条引用」。
                "ref_attached": True,
            }
            # ★ 落库就记坐标：没有它「调整」只会说「没有可用坐标」，
            #   而老师**刚刚才框过**（`crop_figures_batch` 逐框返回了 rect）。
            row.update(_coord_fields(src))
            figs.append(row)
            by_asset[aid] = row
            _attach_asset_ref(org_id=org_id, asset_id=aid)
    raw["figures"] = figs

    family_id: int | None = None
    family_info: dict[str, Any] | None = None
    if family:
        picks = [f for f in figs
                 if str(f.get("attach_point") or "").startswith("OPTION_")]
        picks.sort(key=lambda f: str(f.get("attach_point")))
        if len(picks) != 4:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(f"建族需要本题 OPTION_A~D 各一张（当前 {len(picks)} 张）。"
                        "先把四张选项图都挂上，再点「存进图库」"),
            )
        labels = [str(f["attach_point"]).replace("OPTION_", "") for f in picks]
        correct_label = str(family.get("correct_label") or "").strip().upper()
        if correct_label not in labels:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(f"正确选项写的是 {correct_label or '（空）'}，"
                        f"但这四张图挂在 {'/'.join(labels)} 上 —— "
                        "正解必须就是这道题的正确答案"),
            )
        course_id = _course_id_of_item(item)
        if not course_id:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=("这题还没选知识点，算不出图该挂到哪门课。"
                        "先选知识点，再存进图库"),
            )
        from apps.figure.services import FigureFamilyService

        fam = FigureFamilyService.create_with_options(
            org_id=org_id,
            course_id=course_id,
            asset_ids=[int(f["asset_id"]) for f in picks],
            correct_index=labels.index(correct_label),
            view_kind=str(family.get("view_kind") or ""),
            figure_type=str(family.get("figure_type") or ""),
            subject_shape=str(family.get("subject_shape") or ""),
            knowledge_node_id=(item.raw_segment or {}).get("node_id"),
            created_by_id=getattr(user, "id", None),
        )
        raw["figure_family_id"] = fam.id
        family_id = fam.id
        family_info = {
            "id": fam.id,
            "name": fam.name,
            **FigureFamilyService.completeness(family=fam),
        }

    item.raw_segment = raw
    batch = item.batch
    fields = ["raw_segment", "updated_at"]
    item.save(update_fields=fields)
    if batch.status in (IngestBatchStatus.SEGMENTED,
                        IngestBatchStatus.REVIEWING):
        batch.status = IngestBatchStatus.REVIEWING
        batch.save(update_fields=["status"])

    return {
        "item": serialize_item(item),
        "attached": len(wanted),
        # ★ A4：true = 替换（素材数不变），false = 追加（素材数 +1）。
        #   前端据此决定提示语与是否切换选中张。
        "replaced": replaced,
        "family": family_info,
    }


#: 解析卡住的判据（秒）。
#:
#: ★ 依据：切题是**同步**跑的（`start_batch` 在请求里完成，单份几十题
#:   < 60 秒），所以 `PARSING` 超过 15 分钟只可能是进程被中断 / 请求超时。
#:   取 15 分钟 = 正常耗时的 15 倍余量：既不会把慢卷子误判成卡住，
#:   也不会让老师对着「解析中」等一整天（E 组）。
PARSING_STALL_SECONDS = 15 * 60

#: 未完成任务的三种原因（**枚举只有这一份**，前端文案按它映射）。
REASON_IN_PROGRESS = "IN_PROGRESS"
REASON_HAS_GAP = "HAS_GAP"
REASON_STALLED = "STALLED"

_UNFINISHED_STATUSES = (
    IngestBatchStatus.UPLOADED,
    IngestBatchStatus.SEGMENTED,
    IngestBatchStatus.REVIEWING,
)


def _last_active(batch: IngestBatch):
    """批次的「最后一次动过」时间。

    ★ 表里没有 `updated_at`，用 `annotate(Max(items__updated_at))` 算出
      （见 `list_batches`）；没有题时退回 `created_at`
      —— 解析中断的批次正是这种形态，它更需要被判成 STALLED。
    """
    return getattr(batch, "last_active", None) or batch.created_at


def _expected_items(batch: IngestBatch) -> int:
    """这一批「应该有几道题」。

    ★ 优先用现算的非组头题数（`n_real`）。`detected_count` 是老口径
      （`start_batch` 当时把题组材料头也数进去了），老批次不追改，
      用现算口径两代都成立 —— 否则老批次会永远 `HAS_GAP`（应有 9、
      入库 8 → 永远「还差 1」），确认完也离不开待办列表。
    ★ `n_real` 为 0 时退回 `detected_count`：0 有两种含义 ——「切出 0 道」
      与「还没 annotate」。退回老值不会让「0 题批次」消失，它在
      `_reason_of` 里单独按 `IN_PROGRESS` 处理。
    """
    n_real = int(getattr(batch, "n_real", 0) or 0)
    if n_real:
        return n_real
    return int(batch.detected_count or 0)


def _reason_of(batch: IngestBatch, *, now) -> str | None:
    """判断这一批「还没完」的原因；返回 None 表示确实已经做完。

    ★★ 三类必须分开（E 组）：
      · `STALLED`    —— 解析中断，界面不能永远显示「解析中」
      · `HAS_GAP`    —— **表面完成、实际没入全**，最危险的一类：
                       老师以为做完了，其实有几道题从来没进题库
      · `IN_PROGRESS`—— 就是还没确认完，正常待办

    ★ 判据全部来自 `annotate` 现算的计数，**不用** `confirmed_count`：
      那个字段只有 `apply_batch` 写一次，确认/丢弃/重切都不更新。
    """
    n_in_db = int(getattr(batch, "n_in_db", 0) or 0)
    n_discarded = int(getattr(batch, "n_discarded", 0) or 0)
    # ★ 必须用「不含组头」的应有题数：组头不入库，把它算进来会让
    #   每一批带题组材料的卷子都永远 `HAS_GAP`（永远「还差 1」）。
    detected = _expected_items(batch)

    if batch.status == IngestBatchStatus.PARSING:
        age = (now - _last_active(batch)).total_seconds()
        return REASON_STALLED if age > PARSING_STALL_SECONDS else REASON_IN_PROGRESS

    if batch.status in _UNFINISHED_STATUSES:
        # ★ 切出 0 道题的批次也算「没完」：页面上「确认导入(0)」点不动，
        #   老师不知道该干什么 —— 它需要出现在待办里被看见。
        return REASON_IN_PROGRESS

    if batch.status == IngestBatchStatus.COMPLETED:
        # ★ 「没入全」= 应有题数（扣掉老师明确丢弃的）比已入库题数多
        if n_in_db < detected - n_discarded:
            return REASON_HAS_GAP
        return None

    # FAILED：失败也是一种「还要处理」，但没有数据可继续，不进未完成列表
    return None


def list_batches(
    *,
    org_id: int,
    purpose: str,
    unfinished: bool = False,
    limit: int = 50,
    offset: int = 0,
    owner_id: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """批次列表（E 组）。返回 `(rows, meta)`。

    ★ `owner_id`（2026-11-23）：**内容型列表默认只看创建人**。接口层用
      `resolve_asset_owner(request.user, owner_id)` 解析后传入；这里不传时
      （历史脚本直调）保持旧的「全机构」行为，不改脚本语义。

    ★★ 三条硬约束，都是被线上情况逼出来的：

    1. **未完成列表不许被条数上限吞掉**。修前是 `[:50]` 硬截断 ——
       第 51 个未完成批次直接消失，老师永远不会知道它还在。
       现在：`unfinished=True` 时先按判据筛，再排序，再分页，
       并返回 `has_more` / `total`。
    2. **计数现算，不读冗余字段**。见 `_reason_of()`。
    3. **BANK 与 MANUAL 两套完成度口径不混算**，字段名也不同：
       BANK → `pending`（题），MANUAL → `pending_items`（真题条目）。
    """
    from django.db.models import Case, Count, F, IntegerField, Max, Q, When
    from django.utils import timezone

    status_rank = Case(
        When(status=IngestBatchStatus.PARSING, then=0),
        When(
            status__in=(IngestBatchStatus.REVIEWING, IngestBatchStatus.SEGMENTED),
            then=1,
        ),
        When(status=IngestBatchStatus.UPLOADED, then=2),
        When(status=IngestBatchStatus.FAILED, then=3),
        default=4,
        output_field=IntegerField(),
    )
    qs = IngestBatch.objects.for_org(org_id).filter(purpose=purpose)
    # ★ 只列「这个人」的批次 —— 与题/卷/作业同一口径（见 scope_assets）。
    #   不传 owner_id 是内部/验收脚本的历史路径，保持全机构可见。
    if owner_id is not None:
        qs = qs.filter(created_by_id=owner_id)
    qs = qs.annotate(
            n_items=Count("items", distinct=True),
            # ★★ 「题数」不含**题组材料头**（`raw_segment.kind == "group"`）。
            #   组头是一条分段记录，不是一道题：它不能确认、不入库。
            #   把它算进 detected_count 的后果不是少一位数，而是
            #   `HAS_GAP` 永远成立（应有 9 道、入库 8 道 → 永远「还差 1」），
            #   老师把 8 道全确认入库后这批次仍赖在待办列表里出不去。
            #   ★ `isnull` 那一支不能省：JSON `->>` 对 SQL NULL 返回 NULL，
            #     `NOT (...)` 于是也是 NULL，会被当成不匹配把整条漏掉。
            n_real=Count(
                "items",
                filter=(~Q(items__raw_segment__kind="group")
                        | Q(items__raw_segment__kind__isnull=True)),
                distinct=True),
            n_confirmed=Count(
                "items",
                filter=Q(items__status__in=(
                    IngestItemStatus.CONFIRMED, IngestItemStatus.EDITED)),
                distinct=True),
            n_discarded=Count(
                "items",
                filter=Q(items__status=IngestItemStatus.DISCARDED), distinct=True),
            n_in_db=Count(
                "items",
                filter=Q(items__question__isnull=False), distinct=True),
            # ★ `IngestBatch` **没有** `updated_at` 列（只有 created_at /
            #   completed_at）。硬要用一个不存在的字段就是「加列就为了排序」，
            #   而那一列同样会不同步。这里用「最后一题的更新时间」当活跃时间，
            #   它是真的会动的；没有题（PARSING 中断）时退回 created_at。
            last_active=Max("items__updated_at"),
            rank=status_rank,
        ).order_by("rank", F("last_active").desc(nulls_last=True),
                   "-created_at")
    if unfinished:
        qs = qs.filter(
            Q(status__in=_UNFINISHED_STATUSES)
            | Q(status=IngestBatchStatus.PARSING)
            | (Q(status=IngestBatchStatus.COMPLETED)
               & Q(n_in_db__lt=F("detected_count") - F("n_discarded")))
        )

    now = timezone.now()
    # ★ 未完成列表规模有界（= 老师手上没干完的活，几十条量级），
    #   所以先整体取出算 reason 再分页；不用「先切片后算」——
    #   那样 `HAS_GAP` 会被切掉，而它恰恰是最该被看见的一类。
    rows: list[dict[str, Any]] = []
    for b in qs:
        b.last_active = b.last_active or b.created_at  # type: ignore[attr-defined]
        reason = _reason_of(b, now=now)
        if unfinished and reason is None:
            continue
        rows.append(_serialize_batch_row(b, reason=reason))

    total = len(rows)
    page = rows[offset:offset + limit]
    return page, {
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + limit < total,
        # ★ 用途与口径一起返回：前端不需要再猜「这批是题库还是真题」
        "purpose": purpose,
        "unfinished": unfinished,
    }


def _serialize_batch_row(
    batch: IngestBatch, *, reason: str | None,
) -> dict[str, Any]:
    """把一个批次序列化成列表行。

    ★ 字段名按用途分开（见 `list_batches` 第 3 条）：
      · BANK   → `total` / `done` / `discarded` / `pending`
      · MANUAL → `total` / `done` / `pending_items`（真题条目口径）
    """
    from apps.ingest.quality import top_level_issues

    n_in_db = int(getattr(batch, "n_in_db", 0) or 0)
    n_confirmed = int(getattr(batch, "n_confirmed", 0) or 0)
    n_discarded = int(getattr(batch, "n_discarded", 0) or 0)
    detected = _expected_items(batch)

    row: dict[str, Any] = {
        "id": batch.id,
        "purpose": batch.purpose,
        "source_type": batch.source_type,
        "status": batch.status,
        "created_at": batch.created_at,
        "updated_at": _last_active(batch),
        "reason": reason,
        # ★ D2：只回批次级/页级。逐题问题在每道题自己的 warnings 上。
        "warnings": top_level_issues(list(batch.warnings or [])),
        # ★ `detected_count` 原样回传（诊断用），`total` 用「不含组头」的口径
        "detected_count": int(batch.detected_count or 0),
        "confirmed_count": batch.confirmed_count,
        "title": (batch.parse_log or {}).get("filename") or f"批次 #{batch.id}",
    }
    if batch.purpose == PURPOSE_MANUAL:
        row.update(_manual_progress(batch))
    else:
        pending = max(0, detected - n_confirmed - n_discarded)
        # ★ 只在这条批次**真的有缺口**时才去查题号：列表页会一次取几十批，
        #   无谓地给每批都发一条 SQL 是白花钱。没有缺口就给空列表。
        missing = _missing_seqs(batch) if n_in_db < detected - n_discarded else []
        row.update({
            "total": detected,
            "done": n_confirmed,
            "discarded": n_discarded,
            "pending": pending,
            # ★ 「继续」要落到**第一道未完成题**，不是第一题
            "next_seq": _first_pending_seq(batch),
            # 表面完成的缺口：用来看「是哪几道没入库」
            "missing_in_db": max(0, detected - n_discarded - n_in_db),
            # ★ F1 判据②：不只有个数字，要能看见「是哪几道」。
            #   `missing_in_db` 只说「还差 3」，老师得自己翻 12 道题去找。
            #   这里给题号列表，界面就能直接列出/跳过去。
            #   ★ 上限 20：一条列表行不该挂 200 个题号，超了由
            #     `missing_truncated` 明说「只列了前 20 道」，不静默截断。
            "missing_seqs": missing[:MISSING_SEQS_LIMIT],
            "missing_truncated": len(missing) > MISSING_SEQS_LIMIT,
        })
    return row


MISSING_SEQS_LIMIT = 20


def _missing_seqs(batch: IngestBatch) -> list[int]:
    """「表面完成、实际没进题库」的题号（F1 判据②）。

    ★ 判据与 `_reason_of` 的 `HAS_GAP` **必须同源**，否则会出现
      「列表说还差 3 道，点进去一条也列不出来」。这里的口径是：
      真题（`kind != group`）且**未丢弃**且 `question` 为空。
    ★ 不读 `status`：确认过但入库失败的题 `status` 可能是 EDITED，
      按 status 筛会把它漏掉 —— 而它恰恰是没进题库的那道。
    """
    from django.db.models import Q

    real = (Q(raw_segment__kind__isnull=True)
            | ~Q(raw_segment__kind="group"))
    qs = (
        IngestItem.objects.filter(real, batch=batch, question__isnull=True)
        .exclude(status=IngestItemStatus.DISCARDED)
        .order_by("seq")
        .values_list("seq", flat=True)
    )
    return [int(s) for s in qs[:MISSING_SEQS_LIMIT + 1]]


def _first_pending_seq(batch: IngestBatch) -> int | None:
    """第一道仍未完成（PENDING）的**题**号；没有则 None。

    ★ 必须跳掉题组材料头（`kind=group`）：它是一条分段记录，不能确认、
      不入库。不跳的话「继续」会落在组头上 —— 老师点进去发现那一行
      没有可确认的按钮，只能自己往下找。
    """
    from django.db.models import Q

    real = (Q(raw_segment__kind__isnull=True)
            | ~Q(raw_segment__kind="group"))
    return (
        IngestItem.objects.filter(real, batch=batch,
                                  status=IngestItemStatus.PENDING)
        .order_by("seq")
        .values_list("seq", flat=True)
        .first()
    )


def _manual_progress(batch: IngestBatch) -> dict[str, Any]:
    """真题录入批次（MANUAL）的完成度。

    ★ 口径与 BANK **不同**：MANUAL 没有 `IngestItem`，
      进度是「卷面题数 − 已录真题条数」。字段名也带 `_items`，
      避免和 BANK 的 `pending` 混算（E 组）。
    """
    from apps.exam.models import ExamItem, ExamPaper

    paper = ExamPaper.objects.filter(source_batch_id=batch.id).first()
    if paper is None:
        return {"total": 0, "done": 0, "pending_items": 0, "next_seq": None,
                "missing_in_db": 0}
    recorded = ExamItem.objects.filter(paper=paper).count()
    total = int(paper.item_count or 0)
    return {
        "total": total,
        "done": recorded,
        "pending_items": max(0, total - recorded),
        "next_seq": None,   # 真题续录在 /exams/entry，不在这里定位
        "missing_in_db": max(0, total - recorded),
    }


def _derive_bbox_px(
    figs: list[dict[str, Any]],
    dpi_by_page: dict[int, int],
) -> list[dict[str, Any]]:
    """给缺 `bbox_px` 的图补算一份（**读时补，不写库**）。

    ★★ 为什么需要在读的时候补（2026-11-02 · 真机验收才发现）：

      `bbox_px` 是 P4 新加的字段，**只有新导入的批次里才有** ——
      切题时由 `_fig_bbox_px()` 写入。存量批次（含 2451）里
      `figures[].bbox` 是 **PDF 点**，没有 px 版本。

      而裁剪对话框的预填只能用 px（画布坐标就是页图 px）。
      于是存量批次点「配图 / 拆分」时会走进「这张图没有可用坐标，
      已切到整页框选」——老师明明看到图就在那儿，却要自己重新框一遍。

      ★ 修法不是「把 pt 当 px 用」（差 2.78 倍，框会落到页外），
        而是用该页自己的 dpi 换算 —— 复用 `pages.rect_pts_to_px`，
        与建页表时**同一处口径**，绝不另写一份常数。

      ★ 为什么不写回库：存量数据不重算（任务书 3.2 C 的硬要求）。
        `bbox_px_source = "DERIVED"` 是留痕：老师若发现偏差，
        能一眼看出这个坐标是读时算的、不是切题时量的。
    """
    if not figs:
        return []
    from apps.ingest.pages import rect_pts_to_px

    out: list[dict[str, Any]] = []
    for f in figs:
        if not isinstance(f, dict):
            continue
        if f.get("bbox_px"):
            out.append(f)
            continue
        bbox = f.get("bbox")
        try:
            page = int(f.get("page") or 0)
        except (TypeError, ValueError):
            page = 0
        dpi = dpi_by_page.get(page)
        if not dpi or not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            # 判不出来就保持原样（前端会提示「请手动框选」），**不猜**
            out.append(f)
            continue
        try:
            px = rect_pts_to_px([float(v) for v in bbox], dpi=int(dpi))
        except (TypeError, ValueError):
            out.append(f)
            continue
        item = dict(f)
        item["bbox_px"] = [round(v, 1) for v in px]
        item["bbox_px_source"] = "DERIVED"
        out.append(item)
    return out


def serialize_item(item: IngestItem) -> dict[str, Any]:
    raw = item.raw_segment or {}
    figs = raw.get("figures") or []
    if figs:
        # ★ 一次查全批页 dpi（44 题也只 1 条 SQL），不在循环里逐题查
        dpi_by_page: dict[int, int] = {}
        if any(not f.get("bbox_px") for f in figs if isinstance(f, dict)):
            dpi_by_page = dict(
                IngestPage.objects.filter(batch_id=item.batch_id)
                .values_list("page_no", "dpi")
            )
        figs = _derive_bbox_px(figs, dpi_by_page)
    from apps.ingest.clean_gate import evaluate_item_health
    from apps.questionbank.explain_service import repair_broken_latex

    ai_review_raw = raw.get("ai_review")
    ai_review_out = None
    if isinstance(ai_review_raw, dict):
        ai_review_out = dict(ai_review_raw)
        if isinstance(ai_review_raw.get("models"), list):
            ai_review_out["models"] = [
                {
                    **m,
                    "explanation": repair_broken_latex(str(m.get("explanation") or "")),
                    "answer": repair_broken_latex(str(m.get("answer") or "")),
                }
                if isinstance(m, dict) else m
                for m in ai_review_raw["models"]
            ]

    sr = item.source_ref or {}
    return {
        "id": item.id,
        "seq": item.seq,
        "status": item.status,
        "stem_text": raw.get("stem_text") or "",
        # ★ C3：被剥掉的题号原文（`1.` / `（12）`），可追溯
        "seq_prefix": raw.get("seq_prefix") or "",
        # ★ B3：题块自己在页上的位置（页图 px）。配图页要靠它
        #   **定位到这道题所在的那一处**，而不是永远停在第 1 页。
        #   ★ 单位与 `figures[].bbox_px` 同一口径（200dpi 页图 px）。
        #   ★ 取不到时是 `null` —— 前端必须显式降级并说出来，
        #     不许拿「第 1 页」假装定位过了。
        "bbox_px": sr.get("bbox_px") or raw.get("bbox_px") or _fig_bbox_px(raw.get("bbox")),
        "stem_bbox": raw.get("stem_bbox") or sr.get("stem_bbox"),
        "node_confidence": raw.get("node_confidence"),
        "health": evaluate_item_health(item),
        "qtype": raw.get("qtype") or "",
        "options": raw.get("options") or [],
        "answer_raw": repair_broken_latex(str(raw.get("answer_raw") or "")),
        "answer": raw.get("answer"),
        # ★★ 答案来源（2026-11-09）：`PAPER` 卷面自带 / `ANSWER_FILE` 答案册 /
        #   `AI` AI 建议 / `MANUAL` 老师手改 / `""` 存量批次（没有这个概念）。
        #   ★ 校对页据此换徽标：答案册是**人工确认过的输入**，
        #     不能与「AI 建议」共用一套样式 —— 后者要老师复核，前者不必。
        "answer_source": raw.get("answer_source") or "",
        # 答案册这一题的命中明细：`{orig_no, section_index, aligned_by, text,
        # agree, conflict:{paper,file}}`。冲突时前端并列显示两个值。
        "answer_file": raw.get("answer_file"),
        "explanation": repair_broken_latex(str(raw.get("explanation") or "")),
        "group_title": raw.get("group_title") or "",
        "group_shared_figure": raw.get("group_shared_figure"),
        "shared_material": raw.get("shared_material"),
        "node_id": raw.get("node_id"),
        "difficulty": raw.get("difficulty"),
        "option_layout": raw.get("option_layout") or "",
        "figure_layout": raw.get("figure_layout") or "",
        "figures": figs,
        # ★ AI 建议（答案解析/知识点/难度）：页面上要高亮「AI 建议」
        "ai_suggestions": raw.get("ai_suggestions") or {},
        "ai_review": ai_review_out,
        # ★ 配图归属方法（CAPTION / OPTION_POS / SEQUENCE / MANUAL）
        "figure_binding": raw.get("figure_binding") or {},
        # ★ C1：自动拆分记录（撤销靠它，不靠「原图还在」—— 原图已被移除）
        "auto_splits": raw.get("auto_splits") or [],
        # ★ 结构：`single` 独立题 / `multi` 整题（材料 + 小问）/
        #   `group` 共用先决条件说明（不是题目，不入库）
        "kind": raw.get("kind") or "single",
        # ★★ 整题的小问（2026-11-07）：这里不返回，校对页就看不到小问，
        #   只能看到一道「没有答案的分析题」。白名单式返回的典型漏点。
        "sub_questions": raw.get("sub_questions") or [],
        "group_seq": raw.get("group_seq") or 0,
        "group_no": raw.get("group_no"),
        "parent_group_no": raw.get("parent_group_no"),
        "group_kind": raw.get("group_kind") or "",
        "section_title": raw.get("section_title") or "",
        "warnings": raw.get("warnings") or [],
        "review_note": raw.get("review_note") or "",
        "question_id": item.question_id,
        "discard_reason": item.discard_reason,
        "page": (item.source_ref or {}).get("page"),
    }


# ══════════════════════════════════════════════════════════════
#  入库
# ══════════════════════════════════════════════════════════════


def _answer_for_create(raw: dict[str, Any]) -> dict[str, Any] | None:
    """校对页可能改了答案文本，入库前再解析一次（以 raw 为准）。"""
    ans = raw.get("answer")
    if isinstance(ans, dict) and ans:
        return ans
    return _parse_answer(raw.get("qtype") or "SINGLE_CHOICE",
                         str(raw.get("answer_raw") or ""))[0]


def can_finalize_ingest_batch(*, org_id: int, batch_id: int) -> dict[str, Any]:
    """这套批次现在能不能标「已完成」。

    两条判据，缺一不可
    ------------------
    1. **题目逐题确认**：还有 `PENDING` 的题就不能完成。
       `apply_batch` 会跳过它们，但批次一旦标完成，老师会以为整批都入库了。
    2. **配图逐图确认**：已入库的题若有配图没过门禁，也不能完成。

    ★★ 第 2 条为什么是这里、而且必须独立于 `apply_batch`：
      `_attach_figures()` 挂图时 `review_status` 恒为 `PENDING`
      （它自己注释里写着「不能替老师跳过这一关」），
      而 `apply_batch` 的放行判据**只看 `item.status`**，完全不看配图。
      于是「题目已确认 + 配图未确认」的题照常入库、批次照常置 `COMPLETED`。
      那些题会被 `usable_for_paper()` 排除 —— **永久不可组卷**，
      而 A33 之前老师侧还没有任何确认配图的入口，
      题就这么卡在库里：界面上看是一道正常的题，就是怎么也抽不出来。

    ★ 判据用「未过门禁」而不是「等于 PENDING」：
      `DELETED`（判定为非配图）与 `RECROPPED` 等状态都算过门禁。
      写死 `PENDING` 会把「老师已经判过它不是图」的那些也算成阻塞 ——
      而那种阻塞老师永远解不掉，只能改判据。
    """
    from apps.common.constants import FIGURE_GATE_PASSED_STATUSES
    from apps.questionbank.models import QuestionImage

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    items = list(batch.items.order_by("seq"))
    # ★ 题组头（`kind=group`）不是题目，不参与判定 ——
    #   把它算成「还有 1 道题没确认」，那种批次永远完成不了。
    real = [i for i in items if (i.raw_segment or {}).get("kind") != "group"]

    pending = [i.seq for i in real if i.status == IngestItemStatus.PENDING]
    discarded = [i.seq for i in real if i.status == IngestItemStatus.DISCARDED]

    blocking: list[dict[str, Any]] = []
    if pending:
        blocking.append({
            "type": "ITEM_PENDING",
            "count": len(pending),
            "seqs": pending[:50],
            "message": (
                f"还有 {len(pending)} 道题没确认"
                f"（第 {'、'.join(str(s) for s in pending[:10])} 题）"
            ),
        })

    qids = [i.question_id for i in real if i.question_id]
    passed = {s.value for s in FIGURE_GATE_PASSED_STATUSES}
    bad_figures: dict[int, list[int]] = {}
    if qids:
        rows = (
            QuestionImage.objects
            .filter(question_id__in=qids, deleted_at__isnull=True)
            .exclude(review_status__in=passed)
            .values_list("question_id", "id")
        )
        for qid, fid in rows:
            bad_figures.setdefault(qid, []).append(fid)
    if bad_figures:
        flat = [f for ids in bad_figures.values() for f in ids]
        blocking.append({
            "type": "FIGURE_PENDING",
            "count": len(bad_figures),
            "question_ids": sorted(bad_figures)[:50],
            "figure_ids": flat[:50],
            "message": (
                f"还有 {len(bad_figures)} 道题的 {len(flat)} 张配图没确认 —— "
                "这些题现在进不了组卷池（确认之后才可组卷）"
            ),
        })

    return {
        "batch_id": batch.id,
        "status": batch.status,
        "can_finalize": not blocking,
        "blocking": blocking,
        "counts": {
            "items": len(real),
            "pending": len(pending),
            "discarded": len(discarded),
            "applied": len(qids),
            "figures_pending": sum(len(v) for v in bad_figures.values()),
        },
    }


def _append_item_warning(item, code: str, detail: str = "") -> None:
    """给**已入库**的校对项补一条告警（写回 `raw_segment.warnings`）。

    ★ 用途：入库之后才发生的失败（补解析、挂图）没有别的载体 —— 只写日志
      等于老师看不到。格式与 `ai_assist._warn()` 一致：`CODE: 诊断信息`，
      中文文案在前端 `ingestWarnings.ts`。
    """
    raw = dict(item.raw_segment or {})
    ws = list(raw.get("warnings") or [])
    text = f"{code}: {detail}" if detail else code
    if text not in ws:
        ws.append(text)
    raw["warnings"] = ws
    item.raw_segment = raw
    item.save(update_fields=["raw_segment"])


@transaction.atomic
def finalize_ingest_batch(
    *, org_id: int, batch_id: int, user=None,
) -> dict[str, Any]:
    """把批次标成「已完成」——**只在门禁通过时**。

    ★ 为什么不直接 `batch.status = COMPLETED`：
      那样「批次完成」就只是一个人为标记，与内容是否真干完无关。
      而 A31 整条验收要求的是这两件事**绑定**：
      「批次不能完成」必须是因为「真有活没干」，不是因为没人点那个按钮。
    """
    gate = can_finalize_ingest_batch(org_id=org_id, batch_id=batch_id)
    if not gate["can_finalize"]:
        kinds = {b["type"] for b in gate["blocking"]}
        # ★ 错误码按阻塞类型选：调用方看码就知道卡在哪一类，
        #   不用去解析中文消息。
        code = (
            ErrorCode.FIGURE_PENDING_CONFIRM
            if "FIGURE_PENDING" in kinds
            else ErrorCode.COMMON_INVALID_STATE_TRANSITION
        )
        raise ZfError(
            code,
            detail="；".join(b["message"] for b in gate["blocking"]),
        )

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:  # pragma: no cover - 门禁里刚查过
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
    batch.status = IngestBatchStatus.COMPLETED
    batch.completed_at = timezone.now()
    batch.save(update_fields=["status", "completed_at", "updated_at"])
    return {
        "batch_id": batch.id,
        "status": batch.status,
        "completed_at": batch.completed_at,
    }


@transaction.atomic
def abandon_batch(
    *, org_id: int, user, batch_id: int,
) -> dict[str, Any]:
    """「放弃剩余题目」（F1 任务管理）。

    ★★ 为什么必须分三步、顺序不能换：

      1. 未确认的题（`PENDING`）标 `DISCARDED` —— 这是老师说的「剩下的不要了」；
      2. **再把已确认的题入库**（`apply_batch`）—— 老师确认过的活不能白干，
         跳过这一步等于「放弃剩余」顺手把已完成的部分也扔了，
         而界面上的措辞只说了「剩余」；
      3. 仍没入库的（缺知识点 / 缺答案被 `apply_batch` 判失败的）也标丢弃，
         然后批次置 `COMPLETED`。

    ★★ 第 3 步为什么不能省：留下一条「已确认但入不了库」的题，
      批次就是 `HAS_GAP`，它会**继续挂在待办列表里** ——
      而老师点「放弃剩余」的目的正是让它消失。
      「点了放弃、它还在」比没有这个按钮更让人困惑。

    ★ 不用 `finalize_ingest_batch()`（它过门禁，配图未确认会 409）。
      放弃是老师的**显式收尾**动作，不该被门禁挡回来；
      被放弃的题本来就不会进题库，配图确不确认无所谓。
    """
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
    if batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该批次已结束，没有剩余题目可放弃")

    items = list(batch.items.order_by("seq"))
    pending = [it for it in items
               if it.status == IngestItemStatus.PENDING
               and (it.raw_segment or {}).get("kind") != "group"]
    for it in pending:
        it.status = IngestItemStatus.DISCARDED
        raw = dict(it.raw_segment or {})
        raw["discard_reason"] = "ABANDONED"
        it.raw_segment = raw
        it.save(update_fields=["status", "raw_segment", "updated_at"])

    applied: dict[str, Any] = {"created": [], "skipped": [], "failed": []}
    if any(it.status in (IngestItemStatus.CONFIRMED, IngestItemStatus.EDITED)
           and not it.question_id for it in items):
        # ★ `explain_missing=False`：放弃是收尾，不是「顺手把解析也补上」——
        #   那会在这条路径上产生模型调用，而老师只是想让任务消失。
        applied = apply_batch(
            org_id=org_id, user=user, batch_id=batch_id,
            explain_missing=False)

    leftover = [it for it in batch.items.order_by("seq")
                if not it.question_id
                and it.status != IngestItemStatus.DISCARDED]
    for it in leftover:
        it.status = IngestItemStatus.DISCARDED
        raw = dict(it.raw_segment or {})
        raw["discard_reason"] = "ABANDONED_NOT_IMPORTED"
        it.raw_segment = raw
        it.save(update_fields=["status", "raw_segment", "updated_at"])

    batch.refresh_from_db(fields=["status"])
    if batch.status != IngestBatchStatus.COMPLETED:
        batch.status = IngestBatchStatus.COMPLETED
        batch.completed_at = timezone.now()
        batch.save(update_fields=["status", "completed_at", "updated_at"])

    return {
        "batch_id": batch.id,
        "status": batch.status,
        "discarded": len(pending) + len(leftover),
        "discarded_seqs": [it.seq for it in pending + leftover],
        "imported": len(applied.get("created") or []),
        "applied": applied,
    }


@transaction.atomic
def set_batch_scope(
    *,
    org_id: int,
    user,
    batch_id: int,
    course_ids: list[int] | None,
    clear_out_of_scope: bool = False,
) -> dict[str, Any]:
    """改批次的**科目范围**（校对页可改，2026-11-16）。

    ## 为什么允许改

    上传时漏选科目是高频操作失误（旧前端还会把科目默认成列表第一门）。
    原来唯一的补救办法是「重新上传」—— 切题结果、配图归属、逐题校对
    全部重来，代价远大于「换个范围」。所以范围必须是**可改的状态**，
    而不是「上传那一刻定死的元数据」。

    ## 它改了什么、没改什么（必须对得上老师的预期）

    改：`batch.course_ids` / `batch.course`；越界知识点的清空（显式授权时）。
    不改：**已经算好的 AI 建议**。建议是按旧范围算的，重算要走
    「批量 AI → 知识点」或逐题的 AI 入口。回执里明确写 `ai_rerun=False`，
    否则老师会以为「改完科目 AI 自动重推了」。

    ## 越界知识点：先拦、要授权、给回执

    把范围从「机械基础 + 零件测量」收成「机械基础」时，已经挂在零件测量
    上的题就**越界**了。三种处置里只有一种是对的：

      · 静默清空 —— 老师看不出哪几道题的知识点没了（最坏）；
      · 静默留着 —— 入库后组卷按任务抽题会抽错科目，报表对不上才发现；
      · **拒绝并列出题号，授权后才清** —— 本实现。

    `clear_out_of_scope=False` 且存在越界项 → 400，`data` 带
    `out_of_scope: [{item_id, seq, node_id, course_id}]`，前端据此
    弹一次确认（「这 3 道题的知识点不在新范围里，继续会清空」）。
    """
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    # ★ 切题进行中不能改：`parse_job` 启动时就把范围读进内存了（AI 推荐
    #   按它取候选），此刻改库只会让「界面显示的范围」与「AI 实际用的范围」
    #   分叉 —— 而这正是 V-156 的成因，不能换个入口再来一次。
    if batch.status in (IngestBatchStatus.UPLOADED, IngestBatchStatus.PARSING):
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail="正在切题，完成后再改科目范围",
        )
    if batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail="批次已完成，科目范围不能再改",
        )

    # ★ 归一与上传同口径（见 `start_batch_async`）：`[]` = 全部科目；
    #   单门时仍写 `course` 列，多门时必须 NULL（单值列写第一门就是撒谎）。
    scope = [int(x) for x in (course_ids or []) if x]
    single_course_id = scope[0] if len(scope) == 1 else None
    before_scope = list(batch.scope_course_ids)

    # ── 找出会越界的题 ──────────────────────────────────────
    # ★ `[]`（全部科目）无从越界，不必扫库。
    out_of_scope: list[dict[str, Any]] = []
    if scope:
        from apps.knowledge.models import KnowledgeNode

        items = list(batch.items.only("id", "seq", "raw_segment"))
        node_of = {it.id: (it.raw_segment or {}).get("node_id") for it in items}
        node_ids = sorted({int(n) for n in node_of.values() if n})
        # ★ 一次查全：用 `KnowledgeNode.course_id`（与 `ai_assist._candidate_rows`
        #   和 `update_item` 的越界判据**同一个字段**）。换成
        #   `task__chapter__course_id` 会得到第二套口径，两处迟早分叉。
        course_of = dict(
            KnowledgeNode.objects.filter(pk__in=node_ids)
            .values_list("id", "course_id")
        ) if node_ids else {}
        for it in items:
            nid = node_of.get(it.id)
            if not nid:
                continue
            cid = course_of.get(int(nid))
            if cid is None:
                # ★ 知识点已被删（知识库重构过）—— 也算越界：留着它，
                #   入库时 `create_questions` 找不到节点会静默丢字段。
                out_of_scope.append({
                    "item_id": it.id, "seq": it.seq,
                    "node_id": int(nid), "course_id": None,
                    "reason": "知识点已不存在",
                })
            elif int(cid) not in scope:
                out_of_scope.append({
                    "item_id": it.id, "seq": it.seq,
                    "node_id": int(nid), "course_id": int(cid),
                    "reason": "不属于新的科目范围",
                })

    if out_of_scope and not clear_out_of_scope:
        seqs = [x["seq"] for x in out_of_scope]
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=(f"有 {len(seqs)} 道题的知识点不在新的科目范围里"
                    f"（第 {','.join(str(s) for s in seqs[:10])}"
                    f"{' 等' if len(seqs) > 10 else ''} 题）；"
                    "确认清空这些题的知识点后再提交"),
            extra={"out_of_scope": out_of_scope},
        )

    # ── 落库 ───────────────────────────────────────────────
    batch.course_ids = scope
    batch.course_id = single_course_id
    # ★ 只写这两列：`IngestBatch` 没有 `updated_at`（只有 `created_at` /
    #   `completed_at`），写一个不存在的字段会 `ValueError` 而不是静默忽略。
    batch.save(update_fields=["course_ids", "course"])

    cleared: list[dict[str, Any]] = []
    if out_of_scope:
        by_id = {x["item_id"]: x for x in out_of_scope}
        for it in IngestItem.objects.filter(pk__in=list(by_id)):
            raw = dict(it.raw_segment or {})
            raw["node_id"] = None
            # ★ 难度不动：难度是「这题多难」，与挂哪门课无关。
            #   但 AI 建议里的知识点要留痕，否则老师重开页面会看到
            #   「AI 建议挂 X」而当前是空的，以为系统把建议弄丢了。
            raw["scope_reset"] = {
                "node_id": by_id[it.id]["node_id"],
                "course_id": by_id[it.id]["course_id"],
                "at": timezone.now().isoformat(timespec="seconds"),
            }
            it.raw_segment = raw
            it.save(update_fields=["raw_segment", "updated_at"])
            cleared.append({"item_id": it.id, "seq": it.seq,
                            "node_id": by_id[it.id]["node_id"]})

    receipt = {
        "batch_id": batch.id,
        "course_ids": scope,
        "previous_course_ids": before_scope,
        "out_of_scope": out_of_scope,
        "cleared": cleared,
        "cleared_count": len(cleared),
        # ★ 明确说「没有重跑 AI」：改范围只影响**之后**的推荐候选。
        "ai_rerun": False,
    }
    try:
        AuditService.record(
            AuditAction.INGEST_BATCH_SCOPE,
            ("ingest_batch", batch.id),
            getattr(user, "id", None),
            org_id=org_id,
            before={"course_ids": before_scope},
            after={"course_ids": scope,
                   "cleared_item_ids": [c["item_id"] for c in cleared]},
            reason="修改导入批次的科目范围",
        )
    except Exception as exc:  # noqa: BLE001
        # ★ 与 `delete_batch` 同口径：审计失败不阻断业务，但必须留痕。
        logger.warning("改科目范围审计写入失败 batch=%s：%s", batch.id, exc)
    return receipt


@transaction.atomic
def delete_batch(*, org_id: int, user, batch_id: int) -> dict[str, Any]:
    """删除一条导入任务（F1 任务管理）。

    ## ★★ 这是**硬删**，不是软删（2026-11-04 更正）

    原注释写的是「软删（`SoftDeleteModel`）+ 级联」，而 `IngestBatch`
    继承的是 `models.Model`，**表里没有 `deleted_at` 列** ——
    `batch.delete()` 走的是真正的 `DELETE`，`IngestItem` / `IngestPage`
    随外键 `CASCADE` 一起消失。注释与实现不符的代价是实打实的：
    2026-11-04 一条按位置取按钮的脚本误删了批次 4392（54 题 / 11 页），
    有人（包括我）因为这句注释以为删了还能捞回来，结果只能从同一份 PDF
    的另一个解析批次逐题同构对照才恢复。详见
    `artifacts/import-r3/事故-4392误删与恢复.md`。

    ## 清到哪一层（**按实现如实写**）

      · 删 `IngestBatch` + 级联的 `IngestItem` / `IngestPage`（FK 是 CASCADE）；
      · **保留已入库的 `question`** —— `IngestItem.question` 是 `SET_NULL`，
        删导入记录不会动题库（`kept_questions` 就是它的条数）；
      · **不物理删配图 `Asset`**：可能已被别的题引用，
        引用归零后由既有清理策略处理（与 `remove_figure` 同一口径）。
      · **源文件 `Asset` 也留着**（`file_keys` 只是被删掉的那一行的引用，
        没有反向外键）→ 会不会变成没人引用的孤儿，取决于清理策略；
        这一轮**不在这里删**，因为同一个 asset 可能被重传的批次复用。

    ## 为什么「已入库的题不跟着删」

      回滚入库是另一个语义、且不可逆，藏在「删任务」里会让老师以为
      他删的是一个没进过题库的草稿。返回值把 `kept_questions` 说清楚，
      界面上照实显示（`ImportView.deleteTip` 的文案就是这么写的）。

    ## 为什么返回这么多字段

      不可逆操作要能当场核对「删掉的是什么」。事故之后补的：文件名、
      来源题数、页数、已入库题数 —— 调用方（界面 / 脚本）拿到回执就能
      确认删的是不是自己以为的那一条，而不是只看一个 `{ok: true}`。
    """
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    in_db = list(
        batch.items.exclude(question__isnull=True)
        .values_list("question_id", flat=True))
    item_count = batch.items.count()
    page_count = batch.pages.count()
    receipt = {
        "batch_id": batch_id,
        "filename": str((batch.parse_log or {}).get("filename") or "")[:200],
        "status": str(batch.status),
        "detected_count": int(batch.detected_count or 0),
        "deleted_items": item_count,
        "deleted_pages": page_count,
        # ★ 说清楚这是硬删：界面/脚本不必再猜「删了能不能恢复」。
        "hard_deleted": True,
        "kept_questions": len(in_db),
        "kept_question_ids": in_db[:50],
    }
    # ★ 先记审计再删：`target` 要的是 (类型, id)，行没了也能写。
    #   审计是**最后一道可追溯**，不写的话误删只剩「谁都说不知道」。
    try:
        AuditService.record(
            AuditAction.INGEST_BATCH_DELETE,
            ("ingest_batch", batch_id),
            getattr(user, "id", None),
            org_id=org_id,
            before={
                "filename": receipt["filename"],
                "status": receipt["status"],
                "detected_count": receipt["detected_count"],
                "items": item_count,
                "pages": page_count,
                "imported_questions": len(in_db),
            },
            reason="删除导入任务（硬删，题/页随批次级联删除）",
        )
    except Exception as exc:  # noqa: BLE001
        # ★ 审计失败**不阻断删除**（与全站 `strict=False` 口径一致），
        #   但必须留痕，否则「审计没写」这件事本身查不到。
        logger.warning("删除批次审计写入失败 batch=%s：%s", batch_id, exc)

    batch.delete()   # ★ 硬删 + 级联（`IngestBatch` 没有 `deleted_at`）
    return receipt


def _explain_failure(status: str, res: dict[str, Any]) -> tuple[str, str]:
    """「生成解析」的失败 → `(告警码, 诊断信息)`。

    ★★ 四类失败必须分开（A1）。它们的处置完全不同：

      · `AI_EXPLAIN_NO_KB`     —— 这题没挂知识点 / 知识库是空的。
                                 修法是「去挂知识点」，重试一百次也没用。
      · `AI_EXPLAIN_BAD_PAYLOAD` —— 模型回来了但结构不合 schema，修 prompt。
      · `AI_EXPLAIN_UNAVAILABLE` —— 余额/凭据/限流/超时，修配置。
      · `AI_EXPLAIN_SKIPPED`     —— 已有解析（force=false 时才会出现）。

      压成一句「AI 未给出解析」时，老师只能反复点「生成」，而上面四种里
      有三种反复点都是同一个结果。
    """
    detail = str(res.get("error") or res.get("reject_reason")
                 or status or "")[:200]
    reason = str(res.get("reject_reason") or "").upper()
    if status == "SCHEMA_INVALID":
        return "AI_EXPLAIN_BAD_PAYLOAD", detail
    if reason in {"KB_EMPTY", "KB_INSUFFICIENT", "MODEL_INSUFFICIENT"} \
            or status in {"REJECTED_NO_KB", "KB_EMPTY", "KB_INSUFFICIENT"}:
        return "AI_EXPLAIN_NO_KB", detail
    if status == "SKIPPED":
        return "AI_EXPLAIN_SKIPPED", detail
    return "AI_EXPLAIN_UNAVAILABLE", detail


def apply_batch(
    *,
    org_id: int,
    user,
    batch_id: int,
    explain_missing: bool = True,
    target_collection_id: int | None = None,
    auto_create_collection_name: str = "",
    default_tags: list[str] | None = None,
    auto_approve: bool | None = None,
    partial: bool = False,
    exam_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把**已确认**的题写进题库。

    ★★ 任务（`task`）由**每道题选的知识点反推**，不再在导入前统一指定。
      （2026-10-17 需求方口径：上传前不设知识点，审核时逐题确认难度与知识点。）
      `KnowledgeNode` 一定挂在某个 `task` 下，所以「选了知识点」就等于
      「确定了任务」——比让老师先猜一个任务再逐题挂点更准确。

    返回 `{created, skipped, failed, items}`：
      · `created` 成功入库的题号
      · `skipped` 重复或未确认（带原因，老师要能看到「为什么没进来」）
      · `failed` 结构不合法（如缺答案、缺难度、缺知识点）
    """
    from apps.questionbank.services import QuestionService

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
    if batch.status == IngestBatchStatus.COMPLETED:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="该批次已入库，不能重复提交")

    if exam_meta is not None:
        merged_meta = dict(batch.exam_meta or {})
        merged_meta.update(exam_meta)
        batch.exam_meta = merged_meta
        batch.save(update_fields=["exam_meta"])

    effective_exam_meta = dict(batch.exam_meta or {})
    if effective_exam_meta.get("enabled") and str(effective_exam_meta.get("mode") or "BOTH") == "EXAM_ONLY":
        from apps.exam.services import ExamPaperService

        exam_backup = ExamPaperService.backup_from_ingest_batch(
            org_id=org_id,
            batch_id=batch.id,
            user=user,
            exam_meta=effective_exam_meta,
            only_confirmed=True,
        )
        batch.status = IngestBatchStatus.COMPLETED
        batch.completed_at = timezone.now()
        batch.parse_log = {
            **(batch.parse_log or {}),
            "exam_backup": exam_backup,
        }
        batch.save(update_fields=["status", "completed_at", "parse_log"])
        return {
            "batch_id": batch.id,
            "requested": batch.items.count(),
            "created": 0,
            "skipped": 0,
            "failed": 0,
            "explained": 0,
            "created_items": [],
            "skipped_items": [],
            "failed_items": [],
            "collection": None,
            "status": batch.status,
            "can_finalize": True,
            "blocking": {},
            "counts": {},
            "mode": "EXAM_ONLY",
            "exam_backup": exam_backup,
            "exam_backup_error": "",
        }

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    explained: list[int] = []
    #: 解析失败的分类计数（A1）：界面据此说「3 道没生成，因为没有知识库依据」
    explain_codes: dict[str, int] = {}
    #: G3：入库时**兜底**补解析的题数（识别阶段已生成的不会进来）
    explain_attempted = 0
    # ★ 上传时勾选的 AI 范围（批次级）；apply 时严格按它决定是否调 AI
    ai_scope = set((batch.parse_log or {}).get("ai_scope") or [])

    # ★★ G4（2026-11-02）：上传后 AI 在**后台**补解析。老师很可能还没等它
    #   跑完就逐题确认、点入库 —— 此时这里的兜底会和后台任务对**同一道题**
    #   各生成一次解析：
    #     · 花两份钱；
    #     · 两次结果不同时后写的覆盖先写的，老师看到的解析会**自己变**。
    #   所以：后台还在跑 → 本次兜底**跳过**，并在 `parse_log` 里写明原因。
    #   ★ 不用「锁」：后台任务是单线程逐题写，锁会把它拖成同步。
    #   ★ 也不静默跳过：`explain_fallback.reason` 会说清是「AI 正在后台处理」，
    #     而不是让老师看到「无需兜底」然后疑惑解析为什么晚了几十秒才出现。
    ai_busy = False
    if explain_missing and "explain" in ai_scope:
        try:
            from apps.ingest import ai_job as _ai_job

            _p = _ai_job.progress(org_id=org_id, batch_id=batch.id)
            ai_busy = str(_p.get("status") or "") in ("PENDING", "RUNNING")
        except Exception:  # noqa: BLE001
            # 读进度失败不该阻断入库：它只影响「要不要兜底」这一个判断
            logger.warning("读 AI 进度失败，按未运行处理 batch=%s", batch.id)
            ai_busy = False

    from apps.knowledge.models import KnowledgeNode
    from apps.questionbank.collections import normalize_tags

    effective_tags = normalize_tags(
        default_tags if default_tags is not None else (batch.default_tags or [])
    )
    effective_auto_approve = (
        bool(auto_approve)
        if auto_approve is not None
        else bool(getattr(batch, "auto_approve", True))
    )

    items = list(batch.items.order_by("seq"))

    for item in items:
        raw = item.raw_segment or {}
        kind = raw.get("kind") or "single"
        # ★ 共用先决条件说明（`kind=group`）不是题目：它只承载一句
        #   「第 36~40 题共用」的交代，没有题号、没有答案、不入库。
        #   ★ 整题（`kind=multi`）与此无关：它**就是**一道题，下面照常入库。
        if kind == "group":
            continue
        if item.question_id:
            skipped.append({"seq": item.seq, "reason": "该题已入库过",
                            "question_id": item.question_id})
            continue
        if item.status == IngestItemStatus.DISCARDED:
            skipped.append({"seq": item.seq, "reason": "已丢弃"})
            continue
        if item.status == IngestItemStatus.PENDING:
            skipped.append({"seq": item.seq,
                            "reason": "未确认（必须先逐题确认才能入库）"})
            continue

        if kind == "multi":
            # ★ 整题的答案是**派生**的（`_sub_answer_of`），父题自己不带答案。
            #   这里必须传 `{}`：传别的会被 `create_question` 判成
            #   「两处答案必然分叉」而拒掉，那条判据是故意的。
            answer = {}
            if not (raw.get("sub_questions") or []):
                failed.append({
                    "seq": item.seq,
                    "reason": "整题里没有小问：切题结果异常，请重新切题",
                })
                continue
        else:
            answer = _answer_for_create(raw)
            if answer is None:
                failed.append({"seq": item.seq,
                               "reason": "答案无法解析，请在校对页补全"})
                continue

        # ── 知识点（必填）→ 反推任务 ──
        node_id = raw.get("node_id")
        if not node_id:
            failed.append({
                "seq": item.seq,
                "reason": "未选知识点：它是确定任务与组卷取数的依据，必须选",
            })
            continue
        node = (KnowledgeNode.objects.for_org(org_id)
                .filter(pk=node_id).select_related("task").first())
        if node is None:
            failed.append({"seq": item.seq, "reason": "知识点不存在"})
            continue
        task = getattr(node, "task", None)
        if task is None:
            failed.append({
                "seq": item.seq,
                "reason": f"知识点「{node.code}」没有归属任务，无法组卷",
            })
            continue

        # ── 难度（必填，1–5）──
        difficulty = raw.get("difficulty")
        if difficulty is None:
            failed.append({
                "seq": item.seq,
                "reason": "未设置难度：审核时请选择 1–5（难度决定练习能否选出题）",
            })
            continue
        try:
            difficulty = int(difficulty)
        except (TypeError, ValueError):
            failed.append({"seq": item.seq, "reason": "难度必须是 1–5 的整数"})
            continue
        if not 1 <= difficulty <= 5:
            failed.append({"seq": item.seq, "reason": "难度必须是 1–5"})
            continue

        # ── 整题：小问一并落库，**不建题组** ──
        # ★★ 旧实现这里先 `create_group()` 再把每个小问各建一条 `Question`，
        #   于是材料题干留在 `question_group`（那是一次都没被读过的表），
        #   小题变成独立题目进了组卷池、题量虚高、上下关联被拆散。
        #   现在整题是**一条** `Question`，小问在 `sub_questions` 里。
        subs = list(raw.get("sub_questions") or []) if kind == "multi" else []
        opts_payload = list(raw.get("options") or [])
        if raw.get("qtype") in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
            opt_by_lbl = {
                str(o.get("label") or "").strip().upper(): dict(o)
                for o in opts_payload
                if str(o.get("label") or "").strip()
            }
            for f in (raw.get("figures") or []):
                pt = str((f or {}).get("attach_point") or "").strip().upper()
                if pt.startswith("OPTION_") and len(pt) == 8:
                    lbl = pt[7:]
                    if lbl not in opt_by_lbl:
                        opt_by_lbl[lbl] = {"label": lbl, "content_text": ""}
            if opt_by_lbl:
                opts_payload = [opt_by_lbl[k] for k in sorted(opt_by_lbl.keys())]

        stem_for_create = raw.get("stem_text") or ""
        if kind == "single":
            sm_obj = raw.get("shared_material")
            mat_txt = (sm_obj.get("text") or sm_obj.get("prompt") or "").strip() if isinstance(sm_obj, dict) else ""
            if mat_txt and mat_txt not in stem_for_create:
                stem_for_create = f"{mat_txt}\n\n{stem_for_create}".strip()

        try:
            q = QuestionService.create_question(
                org_id=org_id,
                course_id=task.course_id,
                task_id=task.id,
                question_type=raw["qtype"],
                stem_text=stem_for_create,
                answer=answer,
                options=opts_payload,
                node_ids=[node.id],
                explanation=raw.get("explanation") or "",
                # ★ 难度由老师在审核页逐题确认（2026-10-17 口径），
                #   这里直接落 `difficulty_manual`，不再留空等后补。
                difficulty=float(difficulty),
                # ★ 来源跟着 raw_segment 走：「AI 没判出来 → 兜底 3」必须
                #   落 DEFAULT 而不是 MANUAL（后者等于把系统兜底冒充教师标定，
                #   教研统计会分不清「老师选的 3」和「系统给的 3」）。
                #   `update_item()` 在老师手改难度时已把它改回 MANUAL。
                difficulty_source=raw.get("difficulty_source") or None,
                created_by_id=user.id,
                # ★ 老师已逐题确认过，默认直接 APPROVED 才能被组卷抽中；
                status="APPROVED" if effective_auto_approve else "DRAFT",
                tags=effective_tags,
                option_layout=str(raw.get("option_layout") or ""),
                figure_layout=str(raw.get("figure_layout") or ""),
                check_duplicate=True,
                # ★ 整题的小问（独立题为空）：`sub_count` 由服务层按 len 算
                sub_questions=subs,
            )
        except ZfError as exc:
            # ★ 错误码属性是 `zf_code`（不是 `code`）——`ZfError` 把
            #   DRF 的 `code` 留给异常体系，自己的业务码叫 `zf_code`。
            #   写错属性名不会报语法错，只会在命中重复题时 500
            #   （实测 2026-10-17）。
            if getattr(exc, "zf_code", "") == ErrorCode.QUESTION_DUPLICATE:
                skipped.append({"seq": item.seq, "reason": "题库里已有重复题",
                                "detail": str(exc.detail)[:120]})
            else:
                failed.append({"seq": item.seq,
                               "reason": str(exc.detail)[:160]})
            continue
        except Exception as exc:  # noqa: BLE001
            logger.exception("导入入库失败 seq=%s", item.seq)
            failed.append({"seq": item.seq,
                           "reason": f"{type(exc).__name__}: {exc}"[:160]})
            continue

        item.question = q
        item.reviewed_by = user
        item.save(update_fields=["question", "reviewed_by"])

        # ★ 配图：把切题时抽出的内嵌图挂到题目上（07 文档 5.1）
        figs = raw.get("figures") or []
        if figs:
            _attach_figures(org_id=org_id, question=q, figures=figs)
        created.append({"seq": item.seq, "question_id": q.id,
                        "figures": len(figs)})

        # ★ 缺解析的题按需求方口径「调 AI 当场生成」。
        #   ★★ 2026-10-18：必须同时满足
        #     ① 上传时勾了「生成解析」；② 入库时 explain_missing=true。
        #   未勾选时**不调用** —— 这是「AI 勾选项真实生效」的落点。
        if (explain_missing and "explain" in ai_scope and not ai_busy
                and not (raw.get("explanation") or "").strip()):
            explain_attempted += 1
            # ★★★ A1 真因（2026-11-01）：`generate_explanation()` **不抛异常**。
            #   它在 AI 失败时正常返回 `{"status": "FAILED" / "REJECTED_NO_KB" …}`
            #   （见 `explain_service` 的 `if result.status != STATUS_SUCCESS`）。
            #   修前这里 `try: generate_explanation(...); explained.append(q.id)`
            #   —— 失败也被算成「已补解析」，于是界面上写着「AI 补解析 43 道」，
            #   而 `question.explanation_text` 一条都空。这是最典型的一种
            #   「不报错的错」：计数在动、数据没变。
            #
            #   现在按返回的 status 分档，四类失败各有自己的码（A1）。
            call_log_id = None
            try:
                from apps.questionbank.explain_service import (
                    generate_explanation,
                )

                res = generate_explanation(
                    org_id=org_id, question_id=q.id,
                    operator_id=user.id, apply=True, force=True)
                call_log_id = res.get("call_log_id")
                status = str(res.get("status") or "")
                if status == "SUCCESS":
                    explained.append(q.id)
                    created[-1]["explain_call_log_id"] = call_log_id
                else:
                    code, why = _explain_failure(status, res)
                    _append_item_warning(item, code, why)
                    explain_codes[code] = explain_codes.get(code, 0) + 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("导入补解析失败 qid=%s: %s", q.id, exc)
                # ★ 题已经入库了，解析没生成只有日志知道 —— 老师回看时会
                #   以为「我明明勾了生成解析」。记到题目的告警里（V-95）。
                _append_item_warning(
                    item, "AI_EXPLAIN_UNAVAILABLE",
                    f"{type(exc).__name__}: {exc}"[:200])
                explain_codes["AI_EXPLAIN_UNAVAILABLE"] = (
                    explain_codes.get("AI_EXPLAIN_UNAVAILABLE", 0) + 1)

    # ★★ 置完成之前先过门禁（题目逐题确认 + 配图逐图确认）。
    #   不过就停在 `REVIEWING` —— 不做静默完成。
    #   理由见 `can_finalize_ingest_batch` 的文档：配图未确认的题入库后
    #   会被 `usable_for_paper()` 排除，**永久不可组卷**，
    #   而批次标了完成，老师不会再回来处理它们。
    batch.confirmed_count = (
        IngestItem.objects.filter(batch_id=batch.id, question__isnull=False).count()
    )
    gate = can_finalize_ingest_batch(org_id=org_id, batch_id=batch.id)
    if gate["can_finalize"] and not partial:
        batch.status = IngestBatchStatus.COMPLETED
        batch.completed_at = timezone.now()
    else:
        batch.status = IngestBatchStatus.REVIEWING
        batch.completed_at = None

    # ── 自动归入个人题夹 ──
    collection_info: dict[str, Any] | None = None
    created_qids = [c["question_id"] for c in created if c.get("question_id")]
    col_id = target_collection_id or getattr(batch, "target_collection_id", None)
    if created_qids:
        from apps.questionbank.collections import QuestionCollectionService

        if col_id:
            QuestionCollectionService.add_questions(org_id, user, col_id, created_qids)
            col_obj = QuestionCollectionService.get_writable(org_id, user, col_id)
            collection_info = {"id": col_obj.id, "name": col_obj.name}
        elif (auto_create_collection_name or "").strip():
            col_res = QuestionCollectionService.create(
                org_id,
                user,
                name=auto_create_collection_name.strip()[:80],
                tags=effective_tags,
                question_ids=created_qids,
            )
            batch.target_collection_id = col_res["id"]
            collection_info = {"id": col_res["id"], "name": col_res["name"]}
    exam_backup: dict[str, Any] | None = None
    exam_backup_error = ""
    if effective_exam_meta.get("enabled"):
        from apps.exam.services import ExamPaperService

        try:
            exam_backup = ExamPaperService.backup_from_ingest_batch(
                org_id=org_id,
                batch_id=batch.id,
                user=user,
                exam_meta=effective_exam_meta,
                only_confirmed=True,
            )
        except ZfError as exc:
            exam_backup_error = str(exc.detail)

    batch.parse_log = {
        **(batch.parse_log or {}),
        **({"exam_backup": exam_backup} if exam_backup else {}),
        **({"exam_backup_error": exam_backup_error} if exam_backup_error else {}),
        "apply": {
            "created": len(created),
            "skipped": len(skipped),
            "failed": len(failed),
            "explained": len(explained),
            # ★ AI 范围与「生成解析」是否真的执行（未勾选应为 false）
            "ai_scope": sorted(ai_scope),
            "explain_called": bool(explained),
            # ★★ 解析失败的分类计数（A1）：没有它，「勾了生成解析但没产出」
            #   在界面上只能表现为 0，老师不知道是余额、是知识库、还是模型。
            "explain_codes": dict(explain_codes),
            # ★★ G3：入库时 explain **只做兜底**，这里要说清楚补了几道、
            #   为什么补。识别阶段已生成解析的题不会进这个计数；
            #   它非零就只有两种原因：识别阶段没勾（老师后来才勾），
            #   或者识别时生成了但该题解析仍为空（模型没给内容）。
            "explain_fallback": {
                "attempted": explain_attempted,
                "explained": len(explained),
                #: ★ G4：后台任务还在跑 → 本次一道都不兜底（不重复扣费）
                "skipped_because_ai_running": ai_busy,
                "reason": (
                    "AI 正在后台处理，本次不重复生成（避免同一题扣两次费）"
                    if ai_busy else
                    "识别阶段未生成/未勾选，入库时兜底"
                    if explain_attempted else "无需兜底"),
            },
        },
        # ★ 把门禁结果整块写进 `parse_log`：老师下次打开这个批次时，
        #   「为什么没完成」要能直接看到，不能只留一句「还差 3 条」。
        "gate": gate,
    }
    update_fields = ["status", "confirmed_count", "completed_at", "parse_log"]
    if batch.target_collection_id:
        update_fields.append("target_collection")
    batch.save(update_fields=update_fields)

    return {
        "batch_id": batch.id,
        "requested": len(items),
        "created": len(created),
        "skipped": len(skipped),
        "failed": len(failed),
        "explained": len(explained),
        "created_items": created,
        "skipped_items": skipped,
        "failed_items": failed,
        "collection": collection_info,
        # ★ 前端据此决定是「入库完成」还是「入库了但还有配图要确认」
        "status": batch.status,
        "can_finalize": gate["can_finalize"],
        "blocking": gate["blocking"],
        "counts": gate["counts"],
        "mode": str(effective_exam_meta.get("mode") or "BOTH") if effective_exam_meta.get("enabled") else "BANK_ONLY",
        "exam_backup": exam_backup,
        "exam_backup_error": exam_backup_error,
    }
