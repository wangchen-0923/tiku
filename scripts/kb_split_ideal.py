# -*- coding: utf-8 -*-
"""本地「理想流程」切块器 —— 按设计初衷把修订版切成可精准引用的原文块。

与系统现有 `import_service.split_document()` 的根本差别：
  现有：按标题层级分组 → 组内按 1800 字硬上限劈 → 不看语义边界
  本脚本：页眉先剥离 → 以正文**编号标记**为语义边界切到最小知识单元
          → 表格整体不劈 → 纲领类合并 → 碎片并入相邻块

★ 只读本地文件，不连库、不写库。输出到 `tmp/ideal/`。
用法：
    python scripts/kb_split_ideal.py --course JXJC
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REV_DIR = ROOT / "tmp" / "revise"
OUT_DIR = ROOT / "tmp" / "ideal"

# ── 语义边界：正文编号标记（深度用于判断层级，扁平切分时只看「是不是标记」）──
#   顺序即匹配优先级；每条必须能解释「为什么它是知识单元的起点」
MARKS: list[tuple[str, int, re.Pattern]] = [
    ("L1", 1, re.compile(r"^\d+[.．、]\s*\S")),          # 1. 使用性能
    ("L2", 2, re.compile(r"^[（(]\d+[）)]\s*\S")),        # （1）物理性能
    ("L3", 3, re.compile(r"^\d+[）)]\s*\S")),            # 1）强度
    ("L4", 4, re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩⑪⑫]")),   # ①防锈铝
]
# ★ 编号标记必须后接汉字才算数。否则「2.11%以下，并含有…」「0.025%)」这类
#   被 OCR 切断的数字尾巴会被误判成 L1 编号，导致残片无法回到上一块
#   （实测 #26「…碳的平均质量分数一般在」+ #27「2.11%以下，并含有…」）。
MARK_NEEDS_CN = re.compile(r"^(?:\d+[.．、]|[（(]\d+[）)]|\d+[）)])[ \t]*[\u4e00-\u9fff]")
TABLE_TITLE = re.compile(r"^(?:附?表\s*\d+(?:\s*[-—.．]\s*\d+)?)")
CONT_TABLE = re.compile(r"^续表")
FIG_TITLE = re.compile(r"^(?:附?图\s*\d+(?:\s*[-—.．]\s*\d+)?)")

# 纲领类活动：这些活动的正文是「项目/任务级介绍」，不该按编号切碎。
#   ★ 判据：项目目标/任务目标是**清单**（`1.掌握…` `2.了解…`），
#     每条都是一句话的目标陈述，切开只会产生无引用价值的碎片；
#     而「知识链接/知识拓展/任务实施」里的编号是**知识单元**边界，必须切。
OUTLINE_SECTIONS = {"项目描述", "项目目标", "任务描述", "任务目标", "任务小结"}

# ★ 两册活动层结构完全不同，必须都覆盖：
#   机械基础 89 个 level3，全是「任务目标/知识链接/知识拓展/任务实施」
#   零件测量 270 个 level3，含「活动一认识标准与标准化」「一、测量解读」
#             「二、测量步骤」「三、测量器具」等**中文序号小节名**
#   判据：以「活动N」「一二三…、」开头的小节，其正文是**流程/清单**，
#   不是知识单元；按内部编号切碎只会产生 400+ 无引用价值的碎片
#   （实测零件测量 450 个 <70 字块，58% 是这类）。
# ★ 但「活动N认识X」是**知识单元组**（如「活动二认识偏差、公差相关术语」
#   下辖 尺寸偏差/上极限偏差/下极限偏差/尺寸公差 四个知识点），
#   整块合并会让 6 个知识点共引一块（实测 LJCL #23）——与「多卡共引一块」
#   病根同型。故只把**纯流程名**当纲领，知识单元组照常按编号切。
# ★ 「一、标准」「二、标准化」「一、互换性的分类」是**知识性小节名**，
#   同样不能整块合并。判据收紧为：小节名含**流程动词**（测量/检测/步骤/
#   准备/处理/报告/方案/器具/工具/安全）才算流程；否则按编号切。
FLOW_VERB = re.compile(r"(?:测量|检测|步骤|准备|处理|报告|方案|器具|工具|安全|操作|实施|记录)")
FLOW_SECTION = re.compile(r"^[一二三四五六七八九十]+、")
# 「活动N + 认识/理解/掌握…」= 知识单元组，不是流程
KNOWLEDGE_GROUP = re.compile(r"^活动[一二三四五六七八九十]+\s*(?:认识|理解|掌握|学习|分析)")

# ★ 归一版里「项目描述/项目目标/任务描述」不是 level3 标题，而是**与正文粘在
#   同一行的 level0 行首小节名**（实测 i=1「项目描述材料作为人类生产…」、
#   i=6「金属材料的性能任务描述」）。现有切块器把它们当普通正文，
#   于是 seq1/seq2/seq3 被切成三块——这正是「123 号块本该是一块」的成因。
# ★ 任务标题常被拆成「H2 标题行 + 紧跟的副标题」两行，副标题与下一个
#   小节名粘成一行（实测 i=6「金属材料的性能任务描述」、i=51「非合金钢任务描述」），
#   故允许小节名前带一段副标题。
INLINE_SECTION = re.compile(
    r"^(?P<sub>[\u4e00-\u9fff、，]{2,24}?)?"
    r"(?P<sec>项目描述|项目目标|任务描述|任务小结)(?=[\u4e00-\u9fff0-9]|$)")

# 块字数护栏
MIN_CHARS = 70      # 低于此并入相邻块（碎片无引用价值）
MAX_CHARS = 1400    # 软上限：超过就在下一个语义边界切，不硬劈句子

# 页眉：页码 + 任务标题 + 可选「——副标题」；副标题可能被切块边界劈开，
#   故用「页码 + 任务标题」定位起点，再按副标题白名单吃掉后续残留。
HDR_PAGE = re.compile(r"\d{3}(?=任务[一二三四五六七八九十]|项目[一二三四五六七八九十])")
HDR_TITLE = re.compile(r"(?:任务|项目)[一二三四五六七八九十]+")

# ★ 无页码页眉：页码被 OCR 吞掉时，页眉只剩「任务标题——副标题」。
#   实测 #17 尾：「…铸造性能也较好。分析二级齿轮减速器中轴的力学性能——金属材料的性能」
#   ——注意标题主干前也没有「任务一」，说明 OCR 把「009任务一」整个吞了。
#   故判据改为：**已知任务主干 + 破折号 + 已知副标题**（两者都来自库内权威值，
#   双重锚定，不会误伤正文）。
def build_bare_header_re(task_mains: list[str], subs: list[str]) -> re.Pattern | None:
    mains = sorted({m for m in task_mains if m}, key=len, reverse=True)
    sub = sorted({s for s in subs if s}, key=len, reverse=True)
    if not mains or not sub:
        return None
    return re.compile(
        r"(?:任务[一二三四五六七八九十]+[\s　]*)?" + "(?:" + "|".join(map(re.escape, mains)) + r")"
        r"[\s　]*(?:——|一—|一一)[\s　]*" + "(?:" + "|".join(map(re.escape, sub)) + r")")


def load(course: str) -> dict:
    p = REV_DIR / f"{course}-修订清单.json"
    return json.loads(p.read_text(encoding="utf-8"))


# ══════════════════════════════════════════════════════════════
#  1. 页眉剥离（含带副标题形态 —— 现有修订脚本 HOLD 的那 27 处）
# ══════════════════════════════════════════════════════════════
def strip_headers(items: list[dict], subtitles: list[str],
                  task_mains: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    """剥离页眉，返回 (新 items, 剥离记录)。

    ★ 根因修复：现有规则只剥「页码+标题（后无副标题）」，带副标题的一律 HOLD。
      带副标题的页眉会横跨切块边界（如 seq4 尾「…009任务一…——金属材」+
      seq5 首「料的性能」），在**切块后**永远修不掉，必须在切块前处理。

    ★ 只在「副标题完整匹配白名单」或「副标题为空且标题后紧跟句读/行尾」时
      才吃后续文字；否则**只剥到标题末尾**。宁可留尾巴也不吞正文
      （反例：i=73 把「常见碳素结构钢的牌号…见表1-3。」整句吞掉）。
    """
    subs = sorted({s for s in subtitles if s}, key=len, reverse=True)
    mains = sorted({m for m in (task_mains or []) if m}, key=len, reverse=True)
    # ★ 完整页眉形态：页码 + 「任务X」 + 主干 + 破折号 + 副标题
    #   实测原文：「009任务一分析二级齿轮减速器中轴的力学性能——金属材料的性能」
    #   主干与副标题都取库内权威值 → 双重锚定，不会误伤正文。
    full_re = None
    if mains and subs:
        full_re = re.compile(
            r"\d{3}[\s　]*任务[一二三四五六七八九十]+[\s　]*"
            r"(?:" + "|".join(map(re.escape, mains)) + r")"
            r"[\s　]*(?:——|一—|一一)[\s　]*"
            r"(?:" + "|".join(map(re.escape, subs)) + r")")
    # 页眉尾无副标题时，标题后允许跟：句末标点 / 行尾 / 空白 —— 不允许跟汉字
    tail_ok = re.compile(r"^(?=$|[，。；：、！？,.;:!?\s]|$)")
    bare_re = build_bare_header_re(task_mains or [], subs)

    out, log = [], []
    for x in items:
        t = x["text"]
        if x["level"] != 0:
            out.append(x)
            continue
        new = t
        # ① 完整形态（页码+任务X+主干+破折号+副标题）
        if full_re:
            for m in list(full_re.finditer(new)):
                log.append(dict(i=x["i"], page=x["page"], removed=m.group(0), kind="页眉"))
                new = new.replace(m.group(0), "", 1)
        # ② 无页码页眉（主干+破折号+副标题 双锚定）
        if bare_re:
            for m in list(bare_re.finditer(new)):
                log.append(dict(i=x["i"], page=x["page"], removed=m.group(0), kind="页眉(无页码)"))
                new = new.replace(m.group(0), "", 1)
        # ③ 只剩「页码+任务X」（副标题不存在或写法不在白名单）：
        #    只剥到「任务X」末尾，**绝不继续往后吃**——
        #    后面紧跟的可能是正文（反例：i=73 整句被吞）。
        for m in list(HDR_PAGE.finditer(new)):
            seg = new[m.start():]
            tm = HDR_TITLE.match(seg[3:])
            if not tm:
                continue
            removed = seg[:3 + tm.end()]
            if not tail_ok.match(seg[3 + tm.end():]):
                # 后面还有汉字 → 只剥页码+任务X，尾巴留着（宁可留也不吞正文）
                pass
            log.append(dict(i=x["i"], page=x["page"], removed=removed, kind="页眉"))
            new = new.replace(removed, "", 1)
        new = new.rstrip()
        out.append({**x, "text": new} if new.strip() else None)
    items2 = [x for x in out if x is not None]

    # 第二遍：行首残留的副标题尾巴（如「料的性能」单独成行）
    sub_head = re.compile(r"^(" + ("|".join(re.escape(s) for s in subs) or r"(?!x)x") + r")\s*$")
    # 以及「主干——副标题」整行残留（页码与「任务X」都被吃掉后剩下的一行）
    bare_line = re.compile(r"^(?:" + ("|".join(map(re.escape, mains)) or r"(?!x)x")
                           + r")[\s　]*(?:——|一—|一一)[\s　]*"
                           + r"(?:" + ("|".join(map(re.escape, subs)) or r"(?!x)x") + r")\s*$")
    final, tail_log = [], []
    for x in items2:
        t = x["text"].strip()
        if x["level"] == 0 and (sub_head.match(t) or bare_line.match(t)):
            tail_log.append(dict(i=x["i"], page=x["page"], removed=t, kind="页眉尾行"))
            continue
        final.append(x)
    return final, log + tail_log


# ══════════════════════════════════════════════════════════════
#  2. 语义切块
# ══════════════════════════════════════════════════════════════
def mark_of(text: str) -> tuple[str, int] | None:
    t = text.strip()
    for name, depth, pat in MARKS:
        if pat.match(t):
            # ★ 阿拉伯数字编号必须后接汉字；纯数字尾巴不算编号
            if name != "L4" and not MARK_NEEDS_CN.match(t):
                continue
            return name, depth
    return None


def split_units(items: list[dict]) -> list[dict]:
    """把清单切成「最小知识单元」：每个编号标记开启一个单元。"""
    units: list[dict] = []
    cur: dict | None = None
    proj = task = sect = None

    def close() -> None:
        nonlocal cur
        if cur and cur["rows"]:
            units.append(cur)
        cur = None

    def open_unit(row: dict, kind: str, anchor: str = "") -> None:
        nonlocal cur
        close()
        cur = dict(kind=kind, anchor=anchor, rows=[], project=proj,
                   task=task, section=sect, page=row["page"])

    for x in items:
        lv = x["level"]
        if lv == 1:
            close()
            proj, task, sect = x["text"].strip(), None, None
            continue
        if lv == 2:
            close()
            task, sect = x["text"].strip(), None
            continue
        if lv == 3:
            close()
            sect = x["text"].strip()
            continue
        # ── level 0 正文 ──
        t = x["text"].strip()
        if not t:
            continue

        # ★ 行首小节名：把「项目描述/项目目标/任务描述」从正文里识别成活动层，
        #   其后续编号行归入同一纲领块（不切碎）
        im = INLINE_SECTION.match(t)
        if im:
            close()
            sect = im.group("sec")
            if cur is None or cur["kind"] != "outline":
                open_unit(x, "outline", anchor=sect)
            cur["rows"].append(x)
            continue

        sect_s = sect or ""
        is_outline = (sect_s in OUTLINE_SECTIONS
                      or (bool(FLOW_SECTION.match(sect_s)) and bool(FLOW_VERB.search(sect_s))))

        if is_outline:
            # 纲领类：整节合成一块，不按编号切
            if cur is None or cur["kind"] != "outline":
                open_unit(x, "outline", anchor=sect or "")
            cur["rows"].append(x)
            continue

        if TABLE_TITLE.match(t):
            open_unit(x, "table", anchor=t[:30])
            cur["rows"].append(x)
            continue
        if cur is not None and cur["kind"] == "table":
            # 表体 / 续表 / 表内图注：继续留在表格块
            if x.get("kind") == "table" or CONT_TABLE.match(t):
                cur["rows"].append(x)
                continue
            # 表后紧跟的图注也留在表块（表与图同属一个知识单元的插图）
            if FIG_TITLE.match(t) and len(cur["rows"]) <= 40:
                cur["rows"].append(x)
                continue
            close()

        mk = mark_of(t)
        if mk:
            name, depth = mk
            open_unit(x, "unit", anchor=t[:34])
            cur["rows"].append(x)
            continue

        # 无标记：图标题并入当前单元，其余作为续写
        if cur is None:
            open_unit(x, "unit", anchor=t[:34])
        cur["rows"].append(x)

    close()
    return units


def unit_text(u: dict) -> str:
    return "\n".join(r["text"].rstrip() for r in u["rows"] if r["text"].strip())


# ══════════════════════════════════════════════════════════════
#  3. 合并碎片 + 超长再切（只在语义边界切，不劈句子）
# ══════════════════════════════════════════════════════════════
def _looks_like_title(text: str) -> bool:
    """整行像**无编号**小标题：有中文、无句末标点、长度短。

    ★ 带编号的行（`1.使用性能` / `（1）物理性能` / `①防锈铝`）**不是**小标题，
      它是知识单元的起点，必须独立成块——否则「使用性能」这个知识点会和
      「物理性能」挤进同一块，回到「多卡共引一块」的老问题。
    """
    t = text.strip()
    if mark_of(t) is not None:
        return False
    if TABLE_TITLE.match(t) or FIG_TITLE.match(t):
        return False
    return (len(t) <= 20 and bool(re.search(r"[\u4e00-\u9fff]", t))
            and not re.search(r"[。！？；]$", t))


def _is_pure_title_unit(u: dict) -> bool:
    """整块只有一行、且是「编号 + 短标题」——它是小节壳，正文在后面的子块里。

    ★ 判据（实测反例）：`2.轴承的结构`(7字)、`3.轴承的类型`(7字)、
      `6.轴承的装卸`(7字)、`1）优点`(4字)、`2）缺点`(4字)、
      `2.常用非合金钢的牌号、性能和用途`(17字)。
      这些块若独立存在，知识卡引用它只会得到一个空壳标题。
    ★ 反例（不可判 True）：`③非合金钢按用途可分为碳素结构钢和非合金工具钢。`
      有句号，是完整的知识点陈述；`①内圈和轴颈配合。` 同理。
    """
    if u["kind"] != "unit" or len(u["rows"]) != 1:
        return False
    t = u["rows"][0]["text"].strip()
    if mark_of(t) is None:
        return False
    return len(t) <= 24 and not re.search(r"[。！？；]$", t)


def merge_small(units: list[dict]) -> list[dict]:
    """把碎片并入**同活动内**的相邻单元，两向都做。

    ★ 不跨活动合并：块要能回答「这句话出自哪一节」。
    ★ 前向合并（壳标题并入下一块）：`2.轴承的结构` + 其子块。
    ★ 后向合并（残片并入上一块）：句尾被 OCR 切断的尾巴。
    """
    def same(a: dict, b: dict) -> bool:
        return (a["task"], a["section"]) == (b["task"], b["section"])

    # ── 前向：纯小标题壳 → 并入下一块 ──
    fwd: list[dict] = []
    carry: dict | None = None
    for u in units:
        if carry is not None and same(carry, u):
            u = {**u, "rows": carry["rows"] + u["rows"],
                 "anchor": carry["anchor"], "merged": u.get("merged", 0) + 1}
            carry = None
            fwd.append(u)
            continue
        if carry is not None:
            # 活动变了：壳标题跟上一块走，不跨活动
            fwd.append(carry)
            carry = None
        if _is_pure_title_unit(u) or (u["kind"] == "unit" and len(u["rows"]) == 1
                                      and _looks_like_title(unit_text(u))):
            carry = u
            continue
        fwd.append(u)
    if carry and fwd:
        fwd[-1] = {**fwd[-1], "rows": fwd[-1]["rows"] + carry["rows"],
                   "merged": fwd[-1].get("merged", 0) + 1}

    # ── 后向：碎片 → 并入上一块 ──
    # ★ 带编号标记的单元**永不合并**：它是知识点的天然边界。
    #   反例（实测）：`1.使用性能` 78 字、`（1）物理性能` 66 字、`（2）化学性能` 66 字
    #   全部 < MIN_CHARS=70，被逐个吞进上一块 → 「使用性能/物理性能/化学性能/力学性能」
    #   四个知识点挤成一块，正是「多卡共引一块」的病根。
    out: list[dict] = []
    for u in fwd:
        n = len(unit_text(u))
        if out and n < MIN_CHARS and u["kind"] != "table" and same(out[-1], u):
            prev = out[-1]
            first = u["rows"][0]["text"].strip()
            # ★ 残片判据：不是编号、不是小标题、且**不以句末标点收尾**——
            #   说明这句话被 OCR 切断，尾巴必须回到上一块
            #   （实测：「…碳的平均质量分数一般在」+「2.11%以下，并含有…」、
            #    「（w_S≤0.050%,w_P≤0.045%）」+「0.025%)」）
            is_fragment = (mark_of(first) is None
                           and not _looks_like_title(first)
                           and not first.endswith(("。", "；", "！", "？", "：")))
            if is_fragment and len(unit_text(prev)) + n <= MAX_CHARS:
                prev["rows"].extend(u["rows"])
                prev["merged"] = prev.get("merged", 0) + 1
                continue
        out.append(u)
    return out


def split_oversize(units: list[dict]) -> list[dict]:
    """超 MAX_CHARS 的单元在**下一个语义边界**再切；绝不按字数硬劈句子。

    判据：切点必须落在 MARKS 标记行或表格行首。
    """
    out: list[dict] = []
    for u in units:
        txt = unit_text(u)
        if len(txt) <= MAX_CHARS or len(u["rows"]) <= 1:
            out.append(u)
            continue
        # 在累计字数超过 MAX_CHARS 之后的第一个「标记行」处切
        acc, cuts, buf = 0, [], []
        for r in u["rows"]:
            buf.append(r)
            acc += len(r["text"])
            nxt_is_mark = mark_of(r["text"]) is not None or TABLE_TITLE.match(r["text"].strip())
            if acc >= MAX_CHARS and nxt_is_mark and len(buf) > 1:
                cuts.append(buf)
                buf, acc = [], 0
        if buf:
            cuts.append(buf)
        for part in cuts:
            out.append({**u, "rows": part, "anchor": part[0]["text"].strip()[:34],
                        "split_from_oversize": True})
    return out


# ══════════════════════════════════════════════════════════════
#  4. 落地
# ══════════════════════════════════════════════════════════════
def build(course: str, subtitles: list[str], task_mains: list[str] | None = None) -> dict:
    data = load(course)
    items = data["items"]
    n_before = len(items)
    items2, hdr_log = strip_headers(items, subtitles, task_mains)
    units = split_units(items2)
    units = merge_small(units)
    units = split_oversize(units)

    blocks = []
    for seq, u in enumerate(units, 1):
        txt = unit_text(u)
        blocks.append(dict(
            seq=seq, kind=u["kind"], anchor=u["anchor"],
            project=u["project"], task=u["task"], section=u["section"],
            page_min=min(r["page"] for r in u["rows"]),
            page_max=max(r["page"] for r in u["rows"]),
            chars=len(txt), rows=len(u["rows"]),
            row_range=[u["rows"][0]["i"], u["rows"][-1]["i"]],
            merged=u.get("merged", 0),
            split_from_oversize=bool(u.get("split_from_oversize")),
            text=txt,
        ))
    return dict(course=course, items_before=n_before, items_after=len(items2),
                headers_stripped=len(hdr_log), header_log=hdr_log,
                blocks=blocks)


def report(res: dict) -> None:
    bs = res["blocks"]
    L = [b["chars"] for b in bs]
    print("=" * 78)
    print(f"{res['course']}  理想切块  {len(bs)} 块")
    print(f"页眉剥离 {res['headers_stripped']} 处；清单行 {res['items_before']} → {res['items_after']}")
    print(f"字数 min {min(L)} / 均值 {sum(L)//len(L)} / max {max(L)}")
    print(f"超过 {MAX_CHARS} 字的块: {sum(1 for x in L if x > MAX_CHARS)}")
    print(f"低于 {MIN_CHARS} 字的块: {sum(1 for x in L if x < MIN_CHARS)}")
    from collections import Counter
    print("块类型:", dict(Counter(b["kind"] for b in bs)))
    print("\n── 前 30 块 ──")
    for b in bs[:30]:
        print(f"  #{b['seq']:>3} {b['kind']:<7} {b['chars']:>5}字 p{b['page_min']}"
              f"{'' if b['page_min']==b['page_max'] else '-'+str(b['page_max'])} "
              f"{(b['section'] or '-')[:10]:<10} | {b['anchor'][:52]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True, choices=["JXJC", "LJCL"])
    ap.add_argument("--subtitles", default="", help="逗号分隔的副标题白名单")
    ap.add_argument("--mains", default="", help="逗号分隔的任务主干白名单")
    a = ap.parse_args()
    subs = [s for s in a.subtitles.split(",") if s.strip()]
    mains = [s for s in a.mains.split(",") if s.strip()]
    res = build(a.course, subs, mains)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"{a.course}-理想块.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    report(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
