"""题号 / 大题 / 选项的模式表（07 文档 3.1）。

★★ 本模块是**纯正则**，无 IO、无状态，可穷举测试。

  切题错误是最难排查的导入问题：它会产出一批「看起来对但内容错位」的题，
  而老师在批量导入 200 道题时不会逐条核对。所以模式表要保守——
  **匹配不到就让下一级策略接手，而不是勉强切**。

★ 顺序有语义：`QUESTION_PATTERNS` 按「从最具体到最宽松」排列，
  第一个匹配的生效。把宽松的放前面会让 `(1)` 抢走 `1.` 的匹配。
"""

from __future__ import annotations

import re
from typing import Any

# ── 题号模式 ──
#: 每一组是 `(pattern, 说明)`。
QUESTION_PATTERN_DEFS: list[tuple[str, str]] = [
    # ★★ 2026-10-17 真文件实测补的两种：
    #   教材/试卷里常见「（1. 题干」与「1）题干」——括号只出现一半。
    #   只认 `（1）` 与 `1.` 会让整份文件**切出 0 道题**（用户报的就是这个）。
    # ★★ 2026-11-03（C3，同日二次修订）：三条裸数字模式都带「不许是小数」的
    #   负向断言。
    #
    #   第一版写的是 `(?![0-9])`（数字后面不许再跟数字），它确实挡住了
    #   `1.5mm 的孔`，但**也挡住了 `2.45钢的平均含碳量约为？`** ——
    #   OCR 会吃掉题号与正文之间的空格，于是「第 2 题」看起来就是
    #   `2.45钢…`，整行不匹配 → 一份 2 题的卷子只切出 1 道题，
    #   而 `detected` 只是少了一个，没有任何地方报错。
    #   （verify_ingest_import.py 的 I6 就是这么红的。）
    #
    #   ★ 判据改成「**像小数**才挡」：数字后紧跟
    #     · ASCII 字母单位（`5mm` / `4.5` 后接 `kg`）
    #     · 百分号 / 温度符号
    #     · 空白或行尾
    #     才算小数；数字后紧跟**汉字**（`45钢`、`0.45%` 后面接中文句子）
    #     仍按题号切 —— 那是「题号 + 以数字开头的题干」，不是小数。
    #
    #   ★ 断言放在分隔符**之后、空白之前**：`1. 5mm`（题号后有空格）里
    #     分隔符后是空格，`[0-9]+` 吃不到，照旧切 —— 空格是题号最可靠的信号。
    (r"^\s*[(（]\s*(?P<seq>\d{1,2})\s*[.、．]"
     r"(?![0-9]+\s*(?:[a-zA-Z%℃℉]|\s|$))\s*(?P<rest>.+)$",
     "（1. / (1."),
    (r"^\s*(?P<seq>\d{1,2})\s*[)）]"
     r"(?![0-9]+\s*(?:[a-zA-Z%℃℉]|\s|$))\s*(?P<rest>.+)$", "1） / 1)"),
    (r"^\s*(?P<seq>\d{1,2})\s*[.、．]"
     r"(?![0-9]+\s*(?:[a-zA-Z%℃℉]|\s|$))\s*(?P<rest>.+)$",
     "1. / 1、 / 1．"),
    (r"^\s*[(（]\s*(?P<seq>\d{1,2})\s*[)）]\s*(?P<rest>.+)$", "(1) / （1）"),
    (r"^\s*第\s*(?P<seq>\d{1,2})\s*题[.、:：]?\s*(?P<rest>.*)$", "第1题"),
]

QUESTION_PATTERNS: list[re.Pattern] = [
    re.compile(p) for p, _ in QUESTION_PATTERN_DEFS
]

# ── 大题标题模式 ──
GROUP_PATTERN_DEFS: list[tuple[str, str]] = [
    (r"^\s*(?P<title>[一二三四五六七八九十]+\s*[、.．]\s*[^\n]{0,40}(题|部分).*)$",
     "一、选择题"),
    (r"^\s*(?P<title>第\s*[一二三四五六七八九十]+\s*部分.*)$", "第二部分"),
    (r"^\s*(?P<title>[（(]\s*[一二三四五六七八九十]+\s*[)）]\s*.*)$",
     "（一）单选题"),
    # ★★ 2026-10-31：阿拉伯数字写的大题标题（`3、分析题` / `3. 分析题（共10分）`）。
    #
    #   为什么前三条都覆盖不到：它们要求标题以「一/二/三」或「第X部分」开头，
    #   而有些卷子直接写「3、分析题」。这一行会先被 `match_question_number`
    #   抢成「第 3 题，题干=分析题」，于是整个「分析题」段的题型继承上一段
    #   （选择/判断），切出来的题全是单选 —— **不报错，只是题型全错**。
    #
    #   为什么敢说不会误伤：本模式**整行锚定**（`$`），且题型词后面只允许
    #   「括号说明 + 冒号」。所以
    #       `3、分析下列材料`       → 不匹配（「分析下列材料」不是白名单词）
    #       `3、计算题（每题 10 分）` → 匹配
    #       `3、选择题：A. 铸铁 …`  → 不匹配（冒号后还有内容）
    #   也就是说，只有「整行就是一句标题」才认，宁可漏切也不勉强。
    (
        r"^\s*(?P<title>[0-9]{1,2}\s*[、.．]\s*"
        r"(?:单项选择题|多项选择题|单选题|多选题|选择题|判断题|填空题|"
        r"分析题|计算题|简答题|论述题|作图题|证明题|实验题|应用题|综合题)"
        r"\s*(?:[（(][^）)]{0,30}[）)])?\s*[:：]?)$",
        "3、分析题",
    ),
    # ★★ 2026-11-02（G1）：没有「题」字的大题标题。
    #
    #   第一条要求标题里含「题」或「部分」，于是
    #       `二、判断正误` / `二、判断对错`
    #   两个字都不含 → 整行被拼进**上一题的题干**，`cur_group` 停在
    #   「一、选择题」，后面整段判断题顶着选择题的标题。实测表现是
    #   「判断题全变成选择题」，而代码里根本找不到判错的地方。
    #
    #   为什么敢收紧到整行锚定：题型词后面只允许「括号说明 + 冒号」，
    #   所以 `二、判断这句话是否正确`（题干）不会被抢成标题。
    (
        r"^\s*(?P<title>[一二三四五六七八九十]+\s*[、.．]\s*"
        r"(?:判断正误|判断对错|判断|是非|正误|对错)"
        r"\s*(?:[（(][^）)]{0,30}[）)])?\s*[:：]?)$",
        "二、判断正误",
    ),
]

GROUP_PATTERNS: list[re.Pattern] = [
    re.compile(p) for p, _ in GROUP_PATTERN_DEFS
]

# ── 选项模式 ──
#: 匹配 `A. 内容` / `A、内容` / `A：内容` / `A内容`（全角字母也认）。
#:
#: ★ 2026-11-01（C2）：`content` 改成 `.*`（可空），把「只有分隔符没有内容」
#:   的 `A：` 这类行也纳入匹配 —— 由 `match_option` 判成「字母存在、内容待补」，
#:   而不是让它落进 `.+` 匹配失败后被当成**题干正文**粘上去。
#:   以前 `A：` 会被匹配成 `content="："`，选项内容变成一个冒号。
OPTION_PATTERN = re.compile(
    r"^\s*(?P<label>[A-HＡ-Ｈ])\s*(?:[.、．:：]\s*)?(?P<content>.*)$"
)

#: 只有字母、没有内容（`B` / `B.` / `B、`）。
#:
#: ★ 用途：选项字母被 OCR 单独切出来一行是常见形态（尤其是**选项图**：
#:   字母印在图片上方，和图片内容不在同一行）。丢掉这一行会让
#:   「四选一」变成「三选一」，进而把题型判错。
OPTION_LABEL_ONLY_PATTERN = re.compile(
    r"^\s*(?P<label>[A-HＡ-Ｈ])\s*[.、．:：]?\s*$"
)

#: 答案行：`答案：A` / `【答案】B` / `答案A`
ANSWER_PATTERN = re.compile(
    r"^\s*(?:【\s*)?答案(?:\s*】)?\s*[:：]?\s*(?P<value>.+?)\s*$"
)

#: 解析行：`解析：…` / `【解析】…`
EXPLANATION_PATTERN = re.compile(
    r"^\s*(?:【\s*)?解析(?:\s*】)?\s*[:：]?\s*(?P<value>.*)$"
)

#: 全角字母 → 半角
_FULLWIDTH_ALPHA = {ord("Ａ") + i: ord("A") + i for i in range(26)}

# ── 大题标题 → 题型推断 ──
#:
#: ★★ 2026-11-02（P1）从「扁平有序表」升级为「**分组 + 组内优先级**」。
#:
#:   旧实现遍历一张扁平表、**第一个 `kw in title` 就返回**。于是
#:   `("选择", "SINGLE_CHOICE")` 排在 `("是非", "TRUE_FALSE")` 之前，
#:   「二、是非选择题」永远被判成单选 —— 批次 2688 的 31–40 全错，
#:   而代码里找不到一句「判错」的赋值。
#:
#:   ★ 为什么不能靠「挪位置」修：中文大题标题是**复合词**，
#:     「是非选择题」=「是非」+「选择题」，「分析并判断」=「分析」+「判断」，
#:     「作图、分析、计算题」= 三个词并列。任何一维顺序都会在某个组合上错：
#:     把「是非」提前 →「是非题与选择题」这种标题会把选择题判成判断；
#:     把「分析」提前 → 又会把「分析并判断」里的判断题抢走（那是**组头**，
#:     本来就该是 ANALYSIS，见 `_extract_group_blocks`）。
#:
#:   所以判据升级为**两个维度**：先按「组」取最强（组间优先级），
#:   组内再按词条具体程度取第一个。组间优先级的依据是**语义落点**：
#:     · 主观组（分析/作图/计算/简答/论述/证明/实验）最高 ——
#:       机械制图卷的「分析题」段常带共用条件与小问，绝不能按选择题切；
#:     · 判断组（判断/是非/正误/对错）次之 ——「是非选择题」「判断选择题」
#:       的语义落点在后半句，且判断题没有 ABCD 选项；
#:     · 填空组再次；
#:     · 选择组最低 —— 它是复合标题里最常见的**修饰成分**。
#:
#:   ★★ 这份表是**唯一事实源**：`infer_section_type_detail()` 只读它，
#:     单测按「是非选择题 / 判断选择题 / 单项选择题 / 多项选择题 /
#:     分析并判断 / 选择正确的说法 / 判断题」七种形态穷举。
SECTION_TYPE_GROUPS: tuple[tuple[str, int, tuple[tuple[str, str], ...]], ...] = (
    # (组名, 组优先级, ((关键词, 题型), …))  —— 组内**越具体越靠前**
    ("SUBJECTIVE", 40, (
        ("分析", "ANALYSIS"),
        ("作图", "ANALYSIS"),
        # ★ P1 拍板：画图/补画一律归 ANALYSIS，不进 DRAWING ——
        #   `DRAWING` 在答案解析与组卷侧没有专门处理，留着等于「能入库、
        #   不能判分」。作图题的判分需求与计算题一致（看图给分点）。
        ("画图", "ANALYSIS"),
        ("补画", "ANALYSIS"),
        ("计算", "CALCULATION"),
        ("证明", "PROOF"),
        ("解答", "CALCULATION"),
        ("简答", "SHORT_ANSWER"),
        ("论述", "ESSAY"),
        ("实验", "SHORT_ANSWER"),
        ("作文", "ESSAY"),
    )),
    ("JUDGE", 30, (
        ("是非", "TRUE_FALSE"),
        ("判断", "TRUE_FALSE"),
        ("正误", "TRUE_FALSE"),
        ("对错", "TRUE_FALSE"),
    )),
    ("FILL", 20, (
        ("填空", "FILL_BLANK"),
    )),
    ("CHOICE", 10, (
        # ★ 组内顺序同理：「多选题」必须在「选择」之前，
        #   否则「多项选择题」会被「选择」先命中判成单选。
        ("多项选择", "MULTIPLE_CHOICE"),
        ("多选题", "MULTIPLE_CHOICE"),
        ("多选", "MULTIPLE_CHOICE"),
        ("单选", "SINGLE_CHOICE"),
        ("选择", "SINGLE_CHOICE"),
    )),
)

#: 扁平视图（**按优先级展开**），保留给「只想拿一个 (词, 题型) 序列」的调用方。
#: ★ 新代码请用 `infer_section_type_detail()`，它还会告诉你「命中哪一组」。
SECTION_TYPE_HINTS: list[tuple[str, str]] = [
    pair for _group, _prio, pairs in SECTION_TYPE_GROUPS for pair in pairs
]

#: 无选项/主观题型。★ 导入时这些题**不该**提示「缺选项」，
#: 也不能用「选项数 == 2/3」去反推题型。
SUBJECTIVE_TYPES: frozenset[str] = frozenset({
    "ANALYSIS", "CALCULATION", "SHORT_ANSWER", "DRAWING", "ESSAY", "PROOF",
})

#: 客观题题型（有选项）
OBJECTIVE_TYPES: frozenset[str] = frozenset({
    "SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE",
})

#: 题干里「引用配图」的词（07 文档 3.4）。
#:
#: ★ 用途：图文归属的**一致性检查**——
#:   某题范围内有图但题干不含任何引用词，多半归属错了，要标记待确认。
REFERENCE_WORDS: tuple[str, ...] = (
    "如图", "见图", "图中", "图所示", "下表", "如下表", "下图", "上图",
    "图1", "图2", "图3", "图4", "图甲", "图乙", "如图所", "表所示",
)


def normalize_text(s: str) -> str:
    """导入侧的轻量归一：全角字母→半角、去首尾空白。

    ★ 只做**不动语义**的改动。不做繁简转换、不做同义词——
      那些属于判分侧（`grading.normalize`），在导入阶段改了会丢原貌。
    """
    if not s:
        return ""
    return s.translate(_FULLWIDTH_ALPHA).strip()


def match_question_number(line: str) -> dict[str, Any] | None:
    """匹配题号行。

    返回 `{"seq": int, "rest": str, "pattern": 说明}`；不匹配返回 None。

    ★★ `（    ）1.题干` 这种写法要能认（2026-10-17 真文件实测）：
      题号前面有一对**空括号**（多是留给学生写答案的），
      于是 `（    ）1.` 既不是 `（1）` 也不是 `1.`，整份文件切出 **0 道题**。
      这里先剥掉「只含空白的一对括号」，再走题号模式。
    """
    s = normalize_text(line)
    if not s:
        return None
    # 只剥**空**括号：`（1）` 里的 1 是内容，不能剥
    s = re.sub(r"^(?:\s*[（(]\s*[)）])+\s*", "", s)
    for (pat, desc), rx in zip(QUESTION_PATTERN_DEFS, QUESTION_PATTERNS):
        m = rx.match(s)
        if m:
            return {
                "seq": int(m.group("seq")),
                "rest": (m.group("rest") or "").strip(),
                "pattern": desc,
            }
    return None


def match_group_title(line: str) -> str | None:
    """匹配大题标题行，返回归一化后的标题。"""
    s = normalize_text(line)
    if not s:
        return None
    for rx in GROUP_PATTERNS:
        m = rx.match(s)
        if m:
            return normalize_text(m.group("title"))
    return None


def match_option(line: str) -> dict[str, str] | None:
    """匹配选项行。返回 `{"label": "A", "content": "..."}`。

    ★ 内容为空（`A` / `A.` / `A：`）时返回 **None**，由
      `match_option_label_only()` 认领 —— 两者职责分开，
      调用方才能区分「这不是选项行」和「这是选项但内容待补」。
    """
    s = normalize_text(line)
    if not s:
        return None
    m = OPTION_PATTERN.match(s)
    if not m:
        return None
    content = (m.group("content") or "").strip()
    # ★ 排除误报：`A` 后面什么都没有时不算「带内容的选项行」
    if not content:
        return None
    return {"label": m.group("label").upper(), "content": content}


def match_option_label_only(line: str) -> str | None:
    """只有字母、没有内容的选项行 → 返回大写字母；否则 None。

    ★ 2026-11-01（C2）：以前这类行被 `match_option` 直接丢掉，
      表现为「四个选项只认出三个」→ 题型被判成填空/兜底。
      现在调用方可以把它记成「字母存在、内容待补」并告警。
    """
    s = normalize_text(line)
    if not s:
        return None
    m = OPTION_LABEL_ONLY_PATTERN.match(s)
    return m.group("label").upper() if m else None


def match_answer(line: str) -> str | None:
    """匹配答案行，返回值部分。"""
    s = normalize_text(line)
    m = ANSWER_PATTERN.match(s)
    return (m.group("value") or "").strip() if m else None


def match_explanation(line: str) -> str | None:
    """匹配解析行，返回值部分。"""
    s = normalize_text(line)
    m = EXPLANATION_PATTERN.match(s)
    return (m.group("value") or "").strip() if m else None


_CALC_NOTE_RE = re.compile(r"(?:涉及计算的|计算过程请保留|计算结果保留)[^\n。；;]*")


def infer_section_type_detail(title: str) -> dict[str, Any] | None:
    """从大题标题推断题型，**并给出判据**。

    返回 `{"qtype", "group", "priority", "keyword", "hits": [...]}`；
    标题为空或无词条命中时返回 None。

    ★★ 为什么必须返回 `hits`（2026-11-02 · P1）：
      复合标题（「是非选择题」「分析并判断」）会同时命中两组，
      最终只取一组。不留痕的话，老师看到「这道判断题被标成单选」
      没有任何线索可查 —— 与「题型判错但不报错」是同一类问题。
      `hits` 写进 `raw_segment.section_type_basis`，校对页可查
      「为什么是这个题型」。
    """
    if not title:
        return None
    t = normalize_text(title)
    if not t:
        return None
    # 优先仅在去掉括号说明后的第一行正式大题名匹配，避免括号内「错选、多选或未选」「涉及计算的…」劫持题型
    first_line = t.splitlines()[0].strip()
    head_only = re.sub(r"[（(][\s\S]*?[）)]", "", first_line).strip()
    candidates = [c for c in (head_only, first_line) if c]
    stripped_full = _CALC_NOTE_RE.sub("", t).strip()
    if stripped_full and stripped_full not in candidates:
        candidates.append(stripped_full)

    hits: list[dict[str, Any]] = []
    for scope_txt in candidates:
        hits = []
        for group, priority, pairs in SECTION_TYPE_GROUPS:
            for kw, qtype in pairs:
                if kw in scope_txt:
                    hits.append({
                        "group": group,
                        "priority": priority,
                        "keyword": kw,
                        "qtype": qtype,
                    })
                    break  # 组内只取最具体的那个
        if hits:
            break
    if not hits:
        return None
    # ★ 组间取最强（priority 大的组赢）；同组内已在上面取过最具体的词条
    best = max(hits, key=lambda h: h["priority"])
    return {
        "qtype": best["qtype"],
        "group": best["group"],
        "priority": best["priority"],
        "keyword": best["keyword"],
        "hits": hits,
        "title": t,
    }


def infer_section_type(title: str) -> str | None:
    """从大题标题推断题型（只要结果；判据见 `infer_section_type_detail`）。

    ★ 顺序语义已从「扁平表顺序」升级为「分组优先级」，见
      `SECTION_TYPE_GROUPS` 的注释。这个函数**不再**依赖列表位置。
    """
    detail = infer_section_type_detail(title)
    return detail["qtype"] if detail else None


def has_reference_word(stem: str) -> bool:
    """题干是否含配图引用词（「如图」等）。"""
    if not stem:
        return False
    s = normalize_text(stem)
    return any(w in s for w in REFERENCE_WORDS)


def strip_option_label(content: str) -> str:
    """去掉选项内容里可能重复的标签前缀（`A. A. 内容` 这类粘连）。"""
    s = (content or "").strip()
    m = OPTION_PATTERN.match(s)
    if m and m.group("content"):
        return m.group("content").strip()
    return s


# ── 作图题信号（2026-11-05 · 第六轮第 5 项）─────────────────────────
#
# ★ 为什么需要它：题型判定是「大题标题优先」（`_infer_qtype` 第 1 条）。
#   「三、分析、作图、计算题」这种**混合标题**只会命中「分析」，
#   于是一整段的画图题都被判成 ANALYSIS —— 批次 4392 第 41 题
#   「完成全剖左视图」的题面里明明写着要画视图，题型却是「分析题」。
#   老师在核对页看到「题型：分析题」，会以为自己录错了。
#
# ★ 为什么判据放在 patterns 里、而且只有这一份：
#   `_infer_qtype()` 与 `reconcile_section_types()` 都要用它。
#   两处各写一份正则，迟早出现「归一说是画图、对账又改回分析」的来回摆，
#   而且两边都"有理由"，排查时看不出谁对。
#
# ★ 为什么必须「动词 + 图形名词」成对，不只看名词：
#   「如图所示」「读图并回答」满卷都是，只看名词会把整卷判成作图题。
#   只看动词也不行：「分析该零件的视图表达方案」是分析题。
#
# ★ 为什么动词表里**没有裸「作」**：
#   「作用力示意图」「作用点」都含「作」，配合后面的图形名词会把它判成
#   作图题。只保留「作出」「作图」这两个明确的动宾形态。
#   ★ 保留「完成」：「完成全剖左视图」是真实卷面写法，且它后面紧跟
#     图形名词才成立，「完成下列计算」不命中。
_DRAW_VERBS: tuple[str, ...] = (
    "补画", "补全", "补齐", "画出", "绘出", "绘制", "勾画", "改画",
    "作出", "作图", "完成", "画",
)
#: 图形名词刻意**不含裸「图」**：「附图」「见图」「图 6-2-10」会把它刷满。
_DRAW_NOUNS: tuple[str, ...] = (
    "视图", "剖视", "断面图", "剖视图", "轴测图", "三视图", "装配图",
    "零件图", "示意图", "结构图", "缺线", "图线", "线条", "受力图",
)

#: 动词与图形名词之间允许夹的字数。「完成**全剖左**视图」夹了 3 个字；
#: 放宽到 8 是为了「补画**下图所示零件的**主视图」这类写法，
#: 再宽就会跨过逗号把两件事连起来（下面的否定字符里含逗号/句号）。
DRAW_PATTERN = re.compile(
    r"(?:" + "|".join(_DRAW_VERBS) + r")[^。；;，,、]{0,8}?(?:"
    + "|".join(_DRAW_NOUNS) + r")"
)


def has_drawing_signal(stem: str) -> bool:
    """题干是否在**要求画图**（而非仅仅提到「图」）。

    ★ 只判「有没有作图要求」，不判题型 —— 题型怎么落由调用方决定。
      这样这条判据可以同时服务 `_infer_qtype`（首次判定）与
      `reconcile_section_types`（按标题复算），两边口径天然一致。
    """
    if not stem:
        return False
    return bool(DRAW_PATTERN.search(normalize_text(stem)))
