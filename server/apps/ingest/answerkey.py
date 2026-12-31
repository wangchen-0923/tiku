"""参考答案文件（答案册）的解析与匹配。

## 这一层解决什么

试卷常常不带答案 —— 答案在另一份「参考答案」文件里。老师现在的做法是：
切完题 → 逐题从答案册抄进校对页。40 题就是 40 次复制粘贴，
而抄错一个字母（B 抄成 D）在下游完全看不出来。

本模块把那份答案册**解析成结构化条目**（大题段 + 段内题号 + 答案文本），
再与切题结果按编号匹配，把答案写进 `raw_segment.answer`。

## 三条不许越的线

1. **答案字符串 → JSON 只走 `pipeline._parse_answer/_answer_pair`**。
   这里绝不自己写「B → {"value": "B"}」的转换 —— 那会与填空/判断的
   规范结构分叉，而分叉的表现是「答案看着对、判分全 0」。
2. **题号不许从 warning 字符串里抠**。卷面原题号在
   `raw_segment.printed_seq`（一等字段），大题段身份由 `group_title`
   归一后得到。把 `"RESEQ_FROM_3"` 这种日志文本当数据用，
   等于把两个事实源缝在一起。
3. **解析不出就报行号，绝不返回空列表顶替**。一份 25 题的答案册解析出
   0 条，界面若显示「匹配 0/25」，老师会去改答案册的格式；
   而真实原因可能是「这是扫描件」或「文件其实没传上去」——
   两者要给的处置完全不同。

## 扫描版为什么在**读之前**就拒

`extract._extract_pdf` 遇到没有文本层的 PDF 会走 OCR（一页约 20 秒）。
答案册 20 页 = 几分钟，然后才告诉他「不支持」。所以这里先只统计文本层
字符数（`pymupdf` 打开即得，毫秒级），低于 `extract.PDF_MIN_CHARS` 直接拒。
"""

from __future__ import annotations

import re
from typing import Any

from apps.ingest.patterns import (
    infer_section_type_detail,
    match_answer,
    match_group_title,
    match_question_number,
    normalize_text,
)

#: 答案文件允许的扩展名。
#:
#: ★ 与试卷白名单（`extract._EXT_MAP`）**故意不同**：图片/扫描件这一版不做，
#:   而 txt 是答案册最常见的形态之一（教务给的电子答案常是纯文本）。
#:   两份白名单服务两件事，合并会让「图片能不能当答案」这类问题变得含糊。
ANSWER_EXTS: tuple[str, ...] = (".docx", ".pdf", ".txt")

#: 答案文件告警/错误码（对外可见，前端 `ingestWarnings.ts` 按码查文案）
E_UNSUPPORTED = "UNSUPPORTED_FORMAT"
E_SCANNED = "SCANNED_PDF"
E_EMPTY_FILE = "EMPTY_FILE"
E_EMPTY = "ANSWER_KEY_EMPTY"

#: 单条 answer_match 明细的截断长度（避免 200 条脏行把 JSON 撑爆）
_TEXT_HEAD = 60
#: 明细列表上限。★ 超出**不丢条数**：`*_total` 与 `truncated` 一起给出。
_DETAIL_CAP = 200

#: 区间式答案：`1-5 BCDAC` / `1～5 BCDAC` / `1—5 对对错对错` / `1-5 √××√√`
#:
#: ★ 为什么必须认：教务排版的答案册极常这样写，一整段压成一行。
#:   不认的话这一段的 5 道题全部落进 `unmatched`，而老师看到的是
#:   「答案册里明明有第 1–5 题」。
_RANGE_RE = re.compile(
    r"^\s*(?P<a>\d{1,2})\s*[-–—~～至]\s*(?P<b>\d{1,2})\s*"
    r"[:：、.．]?\s*(?P<val>[^\s]{2,16})\s*$"
)

#: 区间答案里允许出现的**单个答案字符**（选项字母 + 判断符号 + 判断词）。
#: ★ 别的字符一律 `RANGE_MISMATCH`：宁可整行报错，也不把
#:   「1-5 3.5mm」拆成 5 个莫名其妙的答案。
_RANGE_CHARS = set("ABCDEFGH" "√×✓✗" "对错正误是否真假")

#: 「行首像题号」但 `match_question_number` 没认出来（`7 C` / `7：C`）
_DIGIT_HEAD_RE = re.compile(r"^\s*[（(]?\s*(?P<n>\d{1,2})\b")

#: 行首其实是**小数/尺寸**（`1.5mm` / `2.45钢` 的续行）
#:
#: ★ 这条挡住的是「把答案正文当题号」：`normalize_text` 不认小数，
#:   而 `match_question_number` 的负向断言只在数字后跟字母单位时才生效，
#:   `1.5-2.5` 这种写法会漏进来，被「漏分隔符」的兜底当成第 1 题。
_DECIMAL_HEAD_RE = re.compile(r"^\s*[（(]?\s*\d{1,2}\s*[.．]\d")

#: 一行里出现第二次题号（`1.A 2.B`）。★ 只用来**报错**，不用来拆条目 ——
#: 主观题答案里的「1. 先算…2. 再算…」与紧凑答案册长得一模一样，
#: 拆错的代价是把步骤文字当成某道题的答案。
#:
#: ★ 分隔符后限「非数字」：`1. 3.5mm` 里的 `3.` 后面是 `5`，
#:   那是小数不是题号。少了这条断言，填空题答案会被逐条报成
#:   `MULTI_IN_LINE`（实测：`1. 3.5mm` 与 `4. 0.02` 全中招）。
_MULTI_IN_LINE_RE = re.compile(
    r"[\s，,；;、)）]\s*(\d{1,2})\s*[.、．)）]\s*(?![0-9])\S")

#: 中文序号（只用来判「这一行是不是大题标题」，不做题型识别）
_CN_NUMERALS = "一二三四五六七八九十"

#: 一行标题的最大长度。★ 超过就是正文，不是「一、选择题（每题2分，共20分）」
_TITLE_MAX = 40


class AnswerKeyError(Exception):
    """答案文件**整份**不可用（类型不支持 / 扫描版 / 空文件）。

    ★ 与「部分行解析不出」严格分开：前者在**上传时**就 400 拒收
      （老师当场换文件）；后者进 `answer_match.parse_errors` 并带行号
      （切题结果仍然保留，只为那几行答案没有落上）。
    """

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail or code
        super().__init__(self.detail)


# ══════════════════════════════════════════════════════════════
#  读文件（含扫描版闸门）
# ══════════════════════════════════════════════════════════════


def _ext_of(filename: str) -> str:
    m = re.search(r"(\.[A-Za-z0-9]+)\s*$", filename or "")
    return m.group(1).lower() if m else ""


def pdf_text_chars(data: bytes) -> int:
    """PDF 文本层字符数。扫描件 ≈ 0，电子版是几百到几万。"""
    import pymupdf

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        raise AnswerKeyError("FILE_UNREADABLE", f"PDF 打不开：{exc}") from exc
    try:
        total = 0
        for page in doc:
            total += len((page.get_text("text") or "").strip())
            # ★ 提前退出：只要超过阈值就够判「不是扫描件」，
            #   没必要把 60 页全读一遍。
            from apps.ingest.extract import PDF_MIN_CHARS

            if total >= PDF_MIN_CHARS:
                return total
        return total
    finally:
        doc.close()


def preflight(data: bytes, filename: str) -> str:
    """上传时（同步段）的闸门。返回源类型，不合格抛 `AnswerKeyError`。

    ★ 只判「能不能读」，不做完整解析 —— 同步段要快，
      脏册子的行级问题留给后台的 `parse_entries()`。
    """
    if not data:
        raise AnswerKeyError(E_EMPTY_FILE, "答案文件是空的")
    ext = _ext_of(filename)
    if ext not in ANSWER_EXTS:
        raise AnswerKeyError(
            E_UNSUPPORTED,
            f"答案文件只支持 Word / 电子版 PDF / txt；收到的是 {ext or '(无扩展名)'}。"
            "扫描件与照片暂不支持，请上传电子版",
        )
    if ext == ".pdf":
        chars = pdf_text_chars(data)
        from apps.ingest.extract import PDF_MIN_CHARS

        if chars < PDF_MIN_CHARS:
            raise AnswerKeyError(
                E_SCANNED,
                "答案文件是扫描版（没有文字层），暂不支持，请上传电子版",
            )
    return {"docx": "DOCX", "pdf": "PDF", "txt": "TXT"}[ext.lstrip(".")]


def read_lines(data: bytes, filename: str) -> dict[str, Any]:
    """取答案册的文本行。返回 `{"lines": [...], "source_type": str}`。"""
    source_type = preflight(data, filename)
    if source_type == "TXT":
        return {"lines": _txt_lines(data), "source_type": source_type}

    from apps.ingest.extract import ExtractError, extract_lines

    try:
        # ★ 复用现有抽行机器（Word 段落+表格、PDF 文本层）；
        #   不走 OCR —— 扫描版已在 `preflight()` 拒掉。
        out = extract_lines(data, filename)
    except ExtractError as exc:
        raise AnswerKeyError(exc.code, exc.detail) from exc
    return {
        "lines": [str(x) for x in (out.get("lines") or [])],
        "source_type": source_type,
    }


def _txt_lines(data: bytes) -> list[str]:
    """纯文本答案册：utf-8 → gb18030 → 显式报错。

    ★ 不许 `errors="ignore"` 兜底：那是把乱码当成功，
      结果是「一行行解析不出题号」，而真因是编码猜错。
    """
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        return [x for x in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    raise AnswerKeyError(
        "FILE_UNREADABLE",
        "txt 答案文件编码无法识别（已试 utf-8 / gb18030），请另存为 UTF-8",
    )


# ══════════════════════════════════════════════════════════════
#  大题段身份（切题侧与答案册侧的**同一把尺**）
# ══════════════════════════════════════════════════════════════


def section_key_of(title: str) -> str:
    """大题标题 → 匹配用的段身份。

    ★★ 为什么不用「大题序号」当身份：答案册常只印**部分**大题的答案
      （只给选择+判断，主观题省略）。序号一比就整段错位，
      而错位的结果是「判断题全挂上了选择题的答案」，且不报错。
      语义组（CHOICE/FILL/JUDGE/SUBJECTIVE）+ 题型 由标题本身决定，
      不依赖「它排第几个」。

    ★ 语义组取不到（自定义标题）时退回**归一标题原文**：
      两侧抄的是同一句话就命中，抄得不一样就落到 L2/L3，
      不在这里硬猜。
    """
    t = normalize_text(title)
    if not t:
        return ""
    detail = infer_section_type_detail(t)
    if detail:
        return f"{detail.get('group')}|{detail.get('qtype')}"
    return "TITLE:" + t


def _section_title_of(line: str) -> str:
    """这一行是不是大题标题；是就返回标题原文。

    ★ 只用两把现成的尺，不新写「一、选择题」正则：
      · `patterns.match_group_title`（切题层同一个函数）
      · `patterns.infer_section_type_detail` + 中文序号开头 + 短行
    """
    t = match_group_title(line)
    if t:
        return t
    s = normalize_text(line)
    if not s or len(s) > _TITLE_MAX or s[0] not in _CN_NUMERALS:
        return ""
    if infer_section_type_detail(s) is None:
        return ""
    return s


# ══════════════════════════════════════════════════════════════
#  解析状态机
# ══════════════════════════════════════════════════════════════


def _err(errors: list[dict[str, Any]], line_no: int, text: str,
         reason: str) -> None:
    errors.append({
        "line": int(line_no),
        "text": (text or "")[:_TEXT_HEAD],
        "reason": reason,
    })


def parse_entries(lines: list[str]) -> dict[str, Any]:
    """把答案册的行解析成条目。

    返回 `{entries, sections, parse_errors, preamble_lines, diagnostics}`。

    状态机（顺序固定，每一步只判一件事）：

      ① 大题标题 → 开新段（同名标题复用首次的段序，不新开）
      ② 区间式 `1-5 BCDAC` → 展开成 5 条
      ③ 题号开头 → 新条目；`答案：xx` 前缀在这里剥掉
      ④ 行首是数字但 ③ 没命中：
           · 数字 == 上一条 + 1 且余文很短 → 仍当新条目（`7 C` 这种漏分隔符），
             计入 `split_guess`，匹配后给题目挂告警
           · 否则 → 上一条的续行（主观题要点/公式天然多行）
      ⑤ `答案：` / `解析：` 行 → 有上一条就并进去
      ⑥ 其余：有上一条则续行；在第一条之前 → `preamble_lines`
    """
    entries: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    by_key: dict[str, int] = {}
    diagnostics = {"preamble_lines": 0, "split_guess": 0}

    cur_index: int | None = None
    cur_key = ""
    last: dict[str, Any] | None = None

    def _open_section(title: str) -> None:
        nonlocal cur_index, cur_key
        key = section_key_of(title)
        if key and key in by_key:
            # ★ 判重键是 `section_key`（与切题侧同一把尺），不是标题原文：
            #   同一段跨页会印两次标题（「一、选择题」在第 2 页再来一次），
            #   而两侧标题写法偶尔差一个字（「一、选择题」/「一、单项选择」）——
            #   按原文判重会把同一段裂成两段，段内配对随之失效。
            cur_index = by_key[key]
            cur_key = key
            return
        cur_index = len(sections)
        cur_key = key
        if key:
            by_key[key] = cur_index
        sections.append({
            "index": cur_index,
            "title": title,
            "key": key,
            "count": 0,
            "numbers": [],
        })

    def _emit(orig_no: int, text: str, line_no: int, *,
              guess: bool = False) -> None:
        nonlocal last
        body = (text or "").strip()
        if not body:
            _err(errors, line_no, "", "EMPTY_VALUE")
            return
        if cur_index is None:
            # ★ 答案册没有大题标题（连续编号册）：视为**单段**。
            #   这里必须建一个空标题段，否则条目的 section_key 是空串，
            #   L1 永远命中不了，整份只能靠 L3 顺序对齐。
            _open_section("")
        for old in entries:
            if (old["section_index"] == cur_index
                    and old["orig_no"] == orig_no):
                _err(errors, line_no, body, "DUPLICATE")
                return
        entry = {
            "section_index": cur_index,
            "section_title": (sections[cur_index]["title"] if cur_index is not None
                              else ""),
            "section_key": cur_key,
            "orig_no": int(orig_no),
            "text": body,
            "line_no": int(line_no),
            "split_guess": bool(guess),
        }
        entries.append(entry)
        sec = sections[cur_index]
        sec["count"] = int(sec.get("count") or 0) + 1
        sec["numbers"].append(int(orig_no))
        last = entry

    # 预处理：横向表格客观题答案（如「1 2 3 4 5」紧邻「D C A C B」）展开为单题行
    expanded_lines: list[tuple[int, str]] = []
    idx_ln = 0
    n_raw = len(lines)
    while idx_ln < n_raw:
        cur_txt = normalize_text(lines[idx_ln])
        if idx_ln + 1 < n_raw:
            nxt_txt = normalize_text(lines[idx_ln + 1])
            nums = [int(x) for x in re.findall(r"\b\d{1,2}\b", cur_txt)]
            vals = re.findall(r"\b([A-Ha-h]|√|×|✓|✗|对|错|是|否)\b", nxt_txt)
            if (
                len(nums) >= 3
                and nums == list(range(nums[0], nums[0] + len(nums)))
                and len(vals) == len(nums)
                and not re.search(r"[\u4e00-\u9fff]{3,}", cur_txt)
            ):
                for num_v, ans_v in zip(nums, vals):
                    expanded_lines.append((idx_ln + 1, f"{num_v}. {ans_v.upper()}"))
                idx_ln += 2
                continue
        expanded_lines.append((idx_ln + 1, cur_txt))
        idx_ln += 1

    for line_no, line in expanded_lines:
        if not line:
            continue

        title = _section_title_of(line)
        if title:
            _open_section(title)
            last = None
            continue

        if _MULTI_IN_LINE_RE.search(line):
            # ★ 只取第一条并报错：拆「1.A 2.B」与拆「1. 先算… 2. 再算…」
            #   在文本上不可区分，猜错的代价是答案挂错题。
            _err(errors, line_no, line, "MULTI_IN_LINE")

        m_range = _RANGE_RE.match(line)
        if m_range:
            a, b = int(m_range.group("a")), int(m_range.group("b"))
            vals = [c.upper() for c in m_range.group("val")]
            if (b < a or len(vals) != (b - a + 1)
                    or any(c not in _RANGE_CHARS for c in vals)):
                _err(errors, line_no, line, "RANGE_MISMATCH")
            else:
                for k, one in enumerate(vals):
                    _emit(a + k, one, line_no)
            continue

        q = match_question_number(line)
        if q:
            body = (q.get("rest") or "").strip()
            stripped = match_answer(body)
            if stripped is not None:
                body = stripped
            _emit(int(q["seq"]), body, line_no)
            continue

        m_digit = _DIGIT_HEAD_RE.match(line)
        if m_digit and last is not None:
            n = int(m_digit.group("n"))
            rest = line[m_digit.end():].strip(" .、．:：")
            if _DECIMAL_HEAD_RE.match(line):
                # `1.5-2.5` 是正文里的尺寸，不是第 1 题
                last["text"] = f"{last['text']}\n{line}".strip()
                continue
            if n == int(last["orig_no"]) + 1 and 0 < len(rest) <= _TITLE_MAX:
                # ★ 漏了分隔符（`7 C`）：数字正好是下一条 + 余文很短，
                #   这两条同时成立才认，并记账 —— 猜过就要能看见。
                diagnostics["split_guess"] += 1
                _emit(n, rest, line_no, guess=True)
                continue
            last["text"] = f"{last['text']}\n{line}".strip()
            continue

        ans = match_answer(line)
        if ans is not None and last is not None:
            last["text"] = f"{last['text']}\n{ans}".strip()
            continue

        if last is not None:
            last["text"] = f"{last['text']}\n{line}".strip()
            continue

        if m_digit:
            _err(errors, line_no, line, "NO_SEPARATOR")
        else:
            diagnostics["preamble_lines"] += 1

    # ★★ 一条都没有 = 这份册子对不上任何题号，**必须**报错。
    #   返回空列表会让界面显示「匹配 0/25」，老师只会去改格式。
    if not entries:
        raise AnswerKeyError(
            E_EMPTY,
            "答案文件里没解析出任何「题号 + 答案」条目："
            "请确认每行形如「1. B」「2、BCD」「第3题 对」",
        )

    return {
        "entries": entries,
        "sections": sections,
        "parse_errors": errors,
        "diagnostics": diagnostics,
    }


# ══════════════════════════════════════════════════════════════
#  切题侧的段序（与答案册侧共用 `section_key_of`）
# ══════════════════════════════════════════════════════════════


def assign_section_index(raw_items: list[dict[str, Any]]) -> int:
    """给切题结果写 `section_index` / `section_key`（就地，返回改了多道）。

    ★ 段序按**出现顺序**递增，「同一个标题再来一次」沿用首次的段序 ——
      跨页续排的大题标题是常态（一、选择题 … 第 2 页又印一次「一、选择题」）。
      每次遇见都 +1 的话，同一段会裂成两段，段内配对直接失效。

    ★ 只认 `group_title`：`section_title` 在独立题上长期为空
      （`_segment_document` 组装 raw 时没带它），不能当判据。
    """
    seen: dict[str, int] = {}
    next_index = 0
    touched = 0
    for it in raw_items:
        if (it.get("kind") or "single") == "group":
            continue
        title = str(it.get("group_title") or "").strip()
        if not title:
            it["section_index"] = None
            it["section_key"] = ""
            continue
        key = section_key_of(title)
        if key not in seen:
            seen[key] = next_index
            next_index += 1
        it["section_index"] = seen[key]
        it["section_key"] = key
        # ★ 顺手把 `section_title` 补上：`serialize_item` 一直在读它，
        #   而独立题的 raw 里从来没人写过（只有题组块写）—— 于是校对页
        #   拿到的大题标题恒为空。这里与段身份同源写一次，不再另算。
        it["section_title"] = title
        touched += 1
    return touched


# ══════════════════════════════════════════════════════════════
#  匹配（三级退化）
# ══════════════════════════════════════════════════════════════

#: 每条命中记录的 `aligned_by`
BY_KEY = "KEY"
BY_ORDER = "ORDER"

#: 逐题告警码（前端 `ingestWarnings.ts` 按码查文案）
W_ORDER = "ANSWER_FILE_ALIGNED_BY_ORDER"
W_CONFLICT = "ANSWER_FILE_CONFLICT"
W_SEP_GUESS = "ANSWER_FILE_SEP_GUESS"
W_MULTI = "ANSWER_FILE_MULTI_NOT_SPLIT"
W_UNPARSED = "ANSWER_FILE_UNPARSED"


def _answer_head(text: str) -> str:
    return (text or "").strip().replace("\n", " ⏎ ")[:_TEXT_HEAD]


def _flat(text: str) -> str:
    """比较用的归一口径：去所有空白。

    ★ 只去空白，不做同义词/繁简/大小写之外的改写：
      答案比较一旦「聪明」起来，把 B 当成 D 这种真错就会被判成一致。
    """
    return re.sub(r"\s+", "", (text or "")).upper()


def _text_of(qtype: str, ans: Any) -> str:
    """答案 JSON → 展示文本（与答案页/题库同一函数，不另写一套）。"""
    from apps.questionbank.answer_text import answer_text_of

    return str(answer_text_of(qtype, ans if isinstance(ans, dict) else {}))


def _same_answer(qtype: str, paper_ans: Any, file_ans: Any) -> bool:
    a = _flat(_text_of(qtype, paper_ans))
    b = _flat(_text_of(qtype, file_ans))
    if not a or not b:
        return False
    return a == b


def _dedup(seq: list[str]) -> list[str]:
    return list(dict.fromkeys([x for x in seq if x]))


def _cap(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, bool]:
    total = len(rows)
    return rows[:_DETAIL_CAP], total, total > _DETAIL_CAP


def _matchable(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """可匹配的题（跳过题组材料头：它不是题目，没有答案）。

    ★ `seq` 取自列表下标 +1 —— 与 `start_batch()` 落库时的
      `seq=i`（`enumerate(raw_items, 1)`）同一口径。不读 `raw["seq"]`：
      那里在 `normalize_item` 之后可能被上游改过，下标才是真正的批次序号。
    """
    out: list[dict[str, Any]] = []
    for idx, it in enumerate(raw_items):
        if (it.get("kind") or "single") == "group":
            continue
        try:
            orig = int(it.get("printed_seq") or 0)
        except (TypeError, ValueError):
            orig = 0
        out.append({
            "idx": idx,
            "seq": idx + 1,
            "orig_no": orig,
            "section_key": str(it.get("section_key") or ""),
            "kind": it.get("kind") or "single",
        })
    return out


def match_items(
    raw_items: list[dict[str, Any]],
    parsed: dict[str, Any],
    *,
    asset_id: int | None = None,
    filename: str = "",
    source_type: str = "",
    embedded: bool = False,
    source_pages: list[int] | None = None,
) -> dict[str, Any]:
    """把答案册条目匹配到切题结果，**就地**写 `raw_segment`。返回批次级报告。

    三级退化（顺序固定，命中即停）：

      L1  `(section_key, orig_no)` —— 大题段身份 + 段内题号。
          段身份由 `section_key_of()` 从标题归一而来，不用「第几段」——
          答案册少印一段（主观题省略）时，序号比较会整段错位。
      L2  只用 `orig_no`，要求**两侧全局唯一** —— 答案册没写大题标题时靠它。
      L3  顺序对齐：某段 L1/L2 一条没中，按顺序对贴，标 `aligned_by=ORDER`。

    ★ 命中后一律走 `pipeline._answer_pair()`（懒导入，避免模块级循环）：
      这里绝不自己写「B → {"value": "B"}」，否则填空/判断的结构会分叉。
    ★ 冲突（卷面有答案且与册子不同）**不改 answer**：卷面值保持不动，
      双方值写进 `answer_file.conflict` 与批次报告（口径③）。
    """
    # ★★ 入参是 `parse_entries()` 的结果，**不是** `read_lines()` 的。
    #   两者都是 dict，混用在类型上完全合法，后果却是 `entries` 恒空、
    #   `matched` 恒 0、`E_EMPTY` 永不触发 —— 静默降级里最难发现的一类。
    if "entries" not in parsed:
        raise ValueError(
            "match_items() 需要 parse_entries() 的结果（含 entries）；"
            f"收到的是 {sorted(parsed.keys())} 形状的 dict —— "
            "read_lines() 的返回值必须再过一次 parse_entries()"
        )
    paper = _matchable(raw_items)
    entries: list[dict[str, Any]] = list(parsed.get("entries") or [])

    paper_by_key: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for p in paper:
        if p["kind"] == "multi":
            continue          # 整题不参与匹配（见下方 multi 处置）
        if not p["section_key"] or not p["orig_no"]:
            continue
        paper_by_key.setdefault((p["section_key"], p["orig_no"]), []).append(p)
    entry_by_key: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for e in entries:
        if not e["section_key"]:
            continue
        entry_by_key.setdefault((e["section_key"], int(e["orig_no"])), []).append(e)

    hits: list[tuple[int, dict[str, Any], str]] = []   # (raw idx, entry, aligned_by)
    used_paper: set[int] = set()
    used_entry: set[int] = set()
    section_hits: dict[str, int] = {}

    # ── L1 ──
    for k, plist in paper_by_key.items():
        elist = entry_by_key.get(k) or []
        if not elist:
            continue
        plist.sort(key=lambda x: x["seq"])
        elist.sort(key=lambda x: x["line_no"])
        if len(plist) != len(elist):
            # 两侧同键条目数不等 → 这条键没有独立证据，交给 L2/L3。
            # ★ 不「取前 N 条硬配」：那是猜，且错位后每题都错得不显眼。
            continue
        for p, e in zip(plist, elist):
            if p["idx"] in used_paper or id(e) in used_entry:
                continue
            used_paper.add(p["idx"])
            used_entry.add(id(e))
            section_hits[k[0]] = section_hits.get(k[0], 0) + 1
            hits.append((p["idx"], e, BY_KEY))

    # ── L2（全局唯一题号） ──
    paper_by_no: dict[int, list[dict[str, Any]]] = {}
    for p in paper:
        if p["kind"] == "multi" or not p["orig_no"]:
            continue
        paper_by_no.setdefault(p["orig_no"], []).append(p)
    entry_by_no: dict[int, list[dict[str, Any]]] = {}
    for e in entries:
        entry_by_no.setdefault(int(e["orig_no"]), []).append(e)
    for no, plist in paper_by_no.items():
        elist = entry_by_no.get(no) or []
        rest_p = [p for p in plist if p["idx"] not in used_paper]
        rest_e = [e for e in elist if id(e) not in used_entry]
        if len(rest_p) != 1 or len(rest_e) != 1:
            continue
        p, e = rest_p[0], rest_e[0]
        used_paper.add(p["idx"])
        used_entry.add(id(e))
        section_hits[p["section_key"]] = section_hits.get(p["section_key"], 0) + 1
        hits.append((p["idx"], e, BY_KEY))

    # ── L3 段内顺序对齐 ──
    order_hits = 0
    for key in {p["section_key"] for p in paper}:
        if section_hits.get(key):
            continue
        rem_p = [p for p in paper
                 if p["section_key"] == key and p["kind"] != "multi"
                 and p["idx"] not in used_paper]
        rem_e = [e for e in entries
                 if e["section_key"] == key and id(e) not in used_entry]
        if not rem_p or not rem_e:
            continue
        rem_p.sort(key=lambda x: x["seq"])
        rem_e.sort(key=lambda x: x["line_no"])
        for p, e in zip(rem_p, rem_e):
            used_paper.add(p["idx"])
            used_entry.add(id(e))
            order_hits += 1
            hits.append((p["idx"], e, BY_ORDER))

    # ── L3 全局顺序对齐（整份一条都没命中时的最后一道兜底） ──
    if not hits and entries:
        rem_p = [p for p in paper if p["kind"] != "multi"]
        if len(rem_p) == len(entries):
            rem_p.sort(key=lambda x: x["seq"])
            for p, e in zip(rem_p, entries):
                used_paper.add(p["idx"])
                used_entry.add(id(e))
                order_hits += 1
                hits.append((p["idx"], e, BY_ORDER))

    # ── 落库（就地写 raw_segment） ──
    from apps.ingest.pipeline import _answer_pair

    matched = agree = conflict = 0
    unparsed: list[dict[str, Any]] = []
    split_guess_used = 0
    for raw_idx, entry, aligned_by in hits:
        it = raw_items[raw_idx]
        qtype = str(it.get("qtype") or "")
        base = [w for w in (it.get("warnings") or [])
                if not w.startswith(("ANSWER_MISSING", "ANSWER_UNPARSED",
                                     "ANSWER_MULTI"))]
        new_ans, raw_text, warns = _answer_pair(qtype, entry["text"], base)
        extra: list[str] = []
        if aligned_by == BY_ORDER:
            extra.append(f"{W_ORDER}: 这一题的答案是按顺序贴的（题号对不上）")
        if entry.get("split_guess"):
            split_guess_used += 1
            extra.append(f"{W_SEP_GUESS}: 答案册第 {entry['line_no']} 行按"
                         f"「{entry['orig_no']} {_answer_head(entry['text'])}」切分")
        if new_ans is None:
            # ★ 题型与答案形态不符（单选给了三行文字）：`_parse_answer` 的
            #   warnings 原样透出、不拦，但**不落值** —— 落一个 {} 等于
            #   「这道题有答案了」，入库时就不会再拦。
            unparsed.append({
                "seq": raw_idx + 1, "line": entry["line_no"],
                "text": _answer_head(entry["text"]),
                "warnings": list(warns),
            })
            it["warnings"] = _dedup(list(warns) + extra
                                    + [f"{W_UNPARSED}: 答案册第 "
                                       f"{entry['line_no']} 行的答案与题型"
                                       f"（{qtype or '未定'}）不符，未写入"])
            it["answer_file"] = {
                "orig_no": int(entry["orig_no"]),
                "section_index": it.get("section_index"),
                "section_key": str(it.get("section_key") or ""),
                "aligned_by": aligned_by,
                "text": _answer_head(entry["text"]),
                "file_line": int(entry["line_no"]),
                "agree": None,
                "conflict": None,
                "unparsed": True,
            }
            continue

        it["warnings"] = _dedup(warns + extra)
        info: dict[str, Any] = {
            "orig_no": int(entry["orig_no"]),
            "section_index": it.get("section_index"),
            "section_key": str(it.get("section_key") or ""),
            "aligned_by": aligned_by,
            "text": raw_text,
            "file_line": int(entry["line_no"]),
            "agree": None,
            "conflict": None,
        }
        paper_raw = str(it.get("answer_raw") or "").strip()
        paper_ans = it.get("answer")
        has_paper = bool(paper_raw) or bool(
            isinstance(paper_ans, dict) and paper_ans)
        if not has_paper:
            it["answer"] = new_ans
            it["answer_raw"] = raw_text
            it["answer_source"] = "ANSWER_FILE"
            matched += 1
        elif _same_answer(qtype, paper_ans, new_ans):
            # 两侧算出来一模一样：不必改任何值，但要记「核对过」。
            info["agree"] = True
            it["answer_source"] = str(it.get("answer_source") or "PAPER")
            matched += 1
            agree += 1
        else:
            # ★ 冲突：**answer 保持卷面值不动**（口径③）。
            #   覆盖它等于「数据被改了而界面不知道」。
            info["conflict"] = {
                "paper": _text_of(qtype, paper_ans) or paper_raw,
                "file": _text_of(qtype, new_ans) or raw_text,
            }
            it["answer_source"] = str(it.get("answer_source") or "PAPER")
            it.setdefault("warnings", [])
            it["warnings"] = _dedup(list(it["warnings"]) + [
                f"{W_CONFLICT}: 卷面「{info['conflict']['paper']}」/"
                f"答案文件「{info['conflict']['file']}」"])
            matched += 1
            conflict += 1
        it["answer_file"] = info
        if entry.get("explanation") and not str(it.get("explanation") or "").strip():
            it["explanation"] = str(entry["explanation"]).strip()

    # ── 整题（kind=multi）：本轮不拆小问，但必须说出来 ──
    #
    # ★ 为什么不硬塞到父题 `answer`：整题的父题答案是**派生量**
    #   （`derive_multi_answer()` 每次保存都由小问重算），塞进去下一次
    #   自动保存就被覆盖，而界面上一瞬间「有答案」过 —— 那是最难查的一类。
    # ★ 只在**册子里确实有这一题**时才告警：没有就只是「这份卷子没给答案」。
    skipped_multi: list[int] = []
    booklet_nos = {int(e["orig_no"]) for e in entries}
    for p in paper:
        if p["kind"] != "multi" or p["orig_no"] not in booklet_nos:
            continue
        it = raw_items[p["idx"]]
        skipped_multi.append(p["seq"])
        it["warnings"] = _dedup(list(it.get("warnings") or []) + [
            f"{W_MULTI}: 答案册第 {p['orig_no']} 题的整段答案未拆到各小问"
            "（小问结构需逐问填，本轮不自动拆）"])

    missing = [p["seq"] for p in paper
               if p["kind"] != "multi" and p["idx"] not in used_paper]
    multi_nos = {p["orig_no"] for p in paper if p["kind"] == "multi"}
    unmatched = [{
        "section": e.get("section_title") or "",
        "orig_no": int(e["orig_no"]),
        "text": _answer_head(e["text"]),
        "line": int(e["line_no"]),
        # ★ 挂在小问结构题上的答案不是「册子里多一条」，而是「没拆」——
        #   两者的处置完全不同（一个改册子、一个改结构），必须能分开。
        "note": "MULTI_NOT_SPLIT" if int(e["orig_no"]) in multi_nos else "",
    } for e in entries if id(e) not in used_entry]

    parse_errors, err_total, err_trunc = _cap(
        list(parsed.get("parse_errors") or []))
    unmatched_c, unmatched_total, unmatched_trunc = _cap(unmatched)

    return {
        "file": {
            "asset_id": asset_id,
            "filename": filename,
            "source_type": source_type,
            "embedded": bool(embedded),
            "source_pages": [int(p) for p in (source_pages or [])],
        },
        "items_total": len([p for p in paper if p["kind"] != "multi"]),
        "entries_total": len(entries),
        "matched": matched,
        "agree": agree,
        "conflict_count": conflict,
        "missing": missing,
        "unmatched": unmatched_c,
        "unmatched_total": unmatched_total,
        "skipped_multi": skipped_multi,
        "aligned_by_order": order_hits,
        "split_guess": split_guess_used,
        "unparsed": unparsed,
        "parse_errors": parse_errors,
        "parse_errors_total": err_total,
        "preamble_lines": int(
            (parsed.get("diagnostics") or {}).get("preamble_lines") or 0),
        "sections": _section_report(parsed, paper),
        "truncated": bool(err_trunc or unmatched_trunc),
    }


def _section_report(
    parsed: dict[str, Any], paper: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """两侧的分段对照（老师问「为什么这一段没配上」时看它）。"""
    out: list[dict[str, Any]] = []
    paper_count: dict[str, int] = {}
    paper_title: dict[str, str] = {}
    for p in paper:
        if p["kind"] == "multi":
            continue
        key = p["section_key"]
        paper_count[key] = paper_count.get(key, 0) + 1
    for row in parsed.get("sections") or []:
        paper_title[row["key"]] = row.get("title") or ""
    for row in parsed.get("sections") or []:
        out.append({
            "key": row["key"],
            "booklet_title": row.get("title") or "",
            "booklet_count": int(row.get("count") or 0),
            "paper_count": paper_count.get(row["key"], 0),
        })
    for key, n in paper_count.items():
        if key not in {r["key"] for r in parsed.get("sections") or []}:
            out.append({
                "key": key,
                "booklet_title": "",
                "booklet_count": 0,
                "paper_count": n,
                "paper_title": paper_title.get(key, ""),
            })
    return out
