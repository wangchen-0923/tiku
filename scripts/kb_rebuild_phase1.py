# -*- coding: utf-8 -*-
"""阶段一：正文净化 + 原文块重建（一次性数据重做，不改服务层判定逻辑）。

    python scripts/kb_rebuild_phase1.py --course JXJC --stage build
    python scripts/kb_rebuild_phase1.py --course JXJC --stage apply

为什么要有这一步（方案 49 §A2）：

  上一轮产的 626/526 块，是在**内存里剥过页眉的文本**上切的；
  那份干净文本从未落库。实测直接写库会出问题：
  626 块在库内 `normalized_text` 里顺序定位失败 **42 块**——
  因为正文里还留着 43 处页眉、以及页眉剥离后残留的页码（如「…润滑油。163」）。

  页眉必须**从正文层剔掉并写回**，否则：
    · 块的 start/end offset 全错；
    · `verify_quote` 的比对基准与正文对不上；
    · 阶段二的「结构守恒」断言永远红。

本脚本做四件事：
  1. 剥页眉（双锚定：task.name 主干 + —— + 副标题），**连残留页码一起去**；
  2. 清页眉剥离后遗留的孤立页码（只清紧邻剥离点的，不碰表格数字）；
  3. 按语义边界切块（编号 `1.`/`（1）`/`1）`/`①`，表格不劈，碎片合并）；
  4. 逐块算 offset / 页码 / project-task-section 元数据 / 质量档案（缺陷带 + 锚点）。

★ 结构守恒判据（方案 §A2.3）：
    Σ(块字数) + Σ(标题行字数) + Σ(被剥离量) == 正文字数（归一化去空白）
  差额必须逐条归因；归不完即视为正文丢失，拒绝落库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

from apps.knowledge.models import Course, KnowledgeDocument, Task  # noqa: E402

REV_DIR = ROOT / "tmp" / "revise"
OUT_DIR = ROOT / "tmp" / "rebuild"

# ── 语义边界（与 kb_split_ideal 同判据，此处内置一份避免跨脚本耦合）──
MARKS = [
    ("L1", re.compile(r"^\d+[.．、]\s*\S")),
    ("L2", re.compile(r"^[（(]\d+[）)]\s*\S")),
    ("L3", re.compile(r"^\d+[）)]\s*\S")),
    ("L4", re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩⑪⑫]")),
]
MARK_NEEDS_CN = re.compile(r"^(?:\d+[.．、]|[（(]\d+[）)]|\d+[）)])[ \t]*[\u4e00-\u9fff]")
TABLE_TITLE = re.compile(r"^(?:附?表\s*\d+(?:\s*[-—.．]\s*\d+)?)")
CONT_TABLE = re.compile(r"^续表")
FIG_TITLE = re.compile(r"^(?:附?图\s*\d+(?:\s*[-—.．]\s*\d+)?)")
OUTLINE_SECTIONS = {"项目描述", "项目目标", "任务描述", "任务目标", "任务小结"}
# ★ 两册活动层结构完全不同，判据必须都覆盖：
#   机械基础 level3 全是「任务目标/知识链接/任务实施」；
#   零件测量 270 个 level3，含「一、测量解读 / 二、测量步骤 / 三、测量器具」。
#   判据：中文序号小节名 **且含流程动词** → 整节一块（流程是"怎么做"，切开没引用价值）。
#   ★ 但「活动N认识X」是**知识单元组**（下辖多个知识点），必须照常按编号切，
#     否则 6 个知识点共引一块（与 seq4 病根同型）。
FLOW_SECTION = re.compile(r"^[一二三四五六七八九十]+、")
FLOW_VERB = re.compile(r"(?:测量|检测|步骤|准备|处理|报告|方案|器具|工具|安全|操作|实施|记录)")
KNOWLEDGE_GROUP = re.compile(r"^活动[一二三四五六七八九十]+\s*(?:认识|理解|掌握|学习|分析)")
INLINE_SECTION = re.compile(r"^(?P<sec>项目描述|项目目标|任务描述|任务目标|任务小结)(?=[^\s])")

MIN_CHARS = 70
MAX_CHARS = 1400

# ── 缺陷判据（阶段二代码化时复用同一口径）──
DEF_HEADER = re.compile(r"\d{2,3}任务[一二三四五六七八九十]|任务[一二三四五六七八九十][^\n]{2,40}——")
#: 孤立超长数字串 = OCR 噪声。★ 两个边界必须卡死（2026-12-06 二次校准）：
#:  ① 前面不能是数字或小数点：`29.530588日` 是真数值（朔望月长度），
#:     不加 `(?<![\d.])` 会把小数尾巴 `530588` 判成噪声 —— 实测误伤 1 块；
#:  ② 后面不能接数字：避免把长数字从中间截断。
DEF_NOISE = re.compile(r"(?<![\d.])\d{6,}(?![\d.])")
#: 版权页 / 出版信息 / 防伪说明 —— 这类段落**不承载知识**，
#: 却是「引文比对基准」的毒药（模型能从里面"引用"出 ISBN、举报电话）。
#: 实测：LJCL seq524「郑重声明…反盗版举报电话…防伪查询…学习卡账号」523 字，
#: 引用数 0 —— 判 C 零损失；不判它就会在证据池里冒充教材正文。
DEF_PUBLISH = re.compile(
    r"(?:反盗版举报|防伪查询|郑重声明|图书在版编目|ISBN\s*97[89]"
    r"|学习卡账号|读者意见反馈|版权所有|邮政编码\s*\d{6})"
)
DEF_ANCHOR = re.compile(
    r"(?:HT\d{3}|QT\d{3}|Q\d{3}[A-Z]?|\d{2}Cr[A-Za-z]*|GCr\d{2}|IT\d{1,2}|"
    r"HRC\d{1,2}|HBW\d{1,3}|GB/?T?\s*\d{3,5})"
)
DEF_NUMUNIT = re.compile(r"\d+(?:\.\d+)?\s*(?:mm|MPa|℃|%|HRC|HBW|kN|N·m|r/min|m/s)")
PUNCT_END = re.compile(r"[。！？；：）”\"】]$")


# ══════════════════════════════════════════════════════════════
#  1. 正文净化
# ══════════════════════════════════════════════════════════════


def _task_anchors(tasks: list[Task]) -> tuple[list[str], list[str]]:
    """从库内 task.name 取（主干, 副标题）白名单。

    ★ 副标题是页眉消歧的唯一权威源：同主干任务（C03-T01 / C04-T01 都叫
      「拆装一级齿轮减速器」）只能靠「——」后半段区分。
    """
    mains, subs = set(), set()
    for t in tasks:
        name = (t.name or "").strip()
        if not name:
            continue
        if "——" in name:
            a, b = name.split("——", 1)
            mains.add(a.strip())
            subs.add(b.strip())
        else:
            mains.add(name)
    return sorted(mains, key=len, reverse=True), sorted(subs, key=len, reverse=True)


def strip_headers(
    items: list[dict], mains: list[str], subs: list[str]
) -> tuple[list[dict], list[dict]]:
    """剥页眉，**连紧邻的页码残片一起剥**，返回 (新 items, 剥离记录)。

    ★★ 为什么用「副标题」而不是「主干」做主锚：
      实测教材写法与库内任务名有细微出入 ——
        库内 `选择数控加工用刀具、工量具的材料——低合金钢、合金钢`
        教材 `021任务三选择数控加工用刀具、工量具材料——低合金钢`
      主干差一个「的」，主干锚定会漏剥 11 处；副标题（低合金钢/合金钢）
      是教材与库内都一致的短词，可靠得多。

    ★ 为什么连页码一起剥：实测「…的润滑油。任务三拆装一级齿轮减速器的箱盖——
      润滑与密封163」，页眉后面粘着印刷页码 163。只剥页眉会留下「163」，
      下一轮切块时它就成了「正文」——正是 42 块定位失败的成因之一。
    """
    if not subs:
        # ★ 合法空态：零件测量的课内任务名不带「——」副标题，且其正文实测
        #   页眉残留 0 处（`grep 任务[一二三…]` 零命中）→ 剥页眉是 no-op，
        #   不是错误。判据在 build() 里用 header_residue 复核。
        return list(items), []
    sub_alt = "|".join(map(re.escape, subs))
    # 主形态：可选页码 + 任务X + 任意主干 + 破折号 + **副标题（权威）** + 可选尾随页码
    header_re = re.compile(
        r"(?:\d{2,3})?[\s　]*任务[一二三四五六七八九十]+[^\n]{0,45}?"
        r"(?:——|一—|一一)[\s　]*(?:" + sub_alt + r")(?:\d{2,3})?"
    )
    # ★ 逆序形态（OCR 把页眉顺序打乱）：页码 + 副标题 + 任务X + 主干 + 破折号
    #   实测：「093常用间歇机构任务三拆装外径干分尺——具，就可以…」
    #   副标题跑到了「任务X」前面，且破折号后只剩副标题的一个字。
    rev_re = re.compile(
        r"(?:\d{2,3})?[\s　]*(?:" + sub_alt + r")[\s　]*"
        r"任务[一二三四五六七八九十]+[^\n]{0,45}?(?:——|一—|一一)[^\n，。；]{0,6}"
    )
    out, log = [], []
    for x in items:
        t = x["text"]
        if x["level"] != 0:
            out.append(x)
            continue
        new = t
        hit = False
        for pat in (header_re, rev_re):
            for m in list(pat.finditer(new)):
                log.append({"i": x["i"], "page": x["page"], "removed": m.group(0), "kind": "页眉"})
                new = new.replace(m.group(0), "", 1)
                hit = True
        if hit:
            # 剥离点前后的裸页码一起清（2-3 位，紧邻被剥位置）
            new = re.sub(r"(?<=[。；！？，、）\u4e00-\u9fff])\s*\d{2,3}\s*$", "", new)
            new = re.sub(r"^\s*\d{2,3}\s*(?=[\u4e00-\u9fff])", "", new)
        new = new.strip()
        if new:
            out.append({**x, "text": new})
    return out, log


# ══════════════════════════════════════════════════════════════
#  2. 语义切块
# ══════════════════════════════════════════════════════════════


def mark_of(text: str):
    t = text.strip()
    for name, pat in MARKS:
        if pat.match(t):
            if name != "L4" and not MARK_NEEDS_CN.match(t):
                continue
            return name
    return None


def split_units(items: list[dict]) -> list[dict]:
    units: list[dict] = []
    cur = None
    proj = task = sect = None
    proj_seq = 0
    task_seq = 0

    def close():
        nonlocal cur
        if cur and cur["rows"]:
            units.append(cur)
        cur = None

    def open_unit(row, kind, anchor=""):
        nonlocal cur
        close()
        cur = {"kind": kind, "anchor": anchor, "rows": [],
               "project": proj, "task": task, "section": sect, "page": row["page"],
               "project_seq": proj_seq, "task_seq": task_seq}

    for x in items:
        lv = x["level"]
        if lv == 1:
            close()
            proj, task, sect = x["text"].strip(), None, None
            proj_seq += 1; task_seq = 0
            continue
        if lv == 2:
            close()
            task, sect = x["text"].strip(), None
            task_seq += 1
            continue
        if lv == 3:
            close(); sect = x["text"].strip(); continue
        t = x["text"].strip()
        if not t:
            continue

        im = INLINE_SECTION.match(t)
        if im:
            close()
            sect = im.group("sec")
            open_unit(x, "outline", anchor=sect)
            cur["rows"].append(x)
            continue

        sect_s = sect or ""
        is_flow = bool(FLOW_SECTION.match(sect_s)) and bool(FLOW_VERB.search(sect_s))
        if sect_s in OUTLINE_SECTIONS or is_flow:
            if cur is None or cur["kind"] != "outline":
                open_unit(x, "outline", anchor=sect or "")
            cur["rows"].append(x)
            continue

        if TABLE_TITLE.match(t):
            open_unit(x, "table", anchor=t[:30]); cur["rows"].append(x); continue
        if cur is not None and cur["kind"] == "table":
            if x.get("kind") == "table" or CONT_TABLE.match(t):
                cur["rows"].append(x); continue
            if FIG_TITLE.match(t) and len(cur["rows"]) <= 40:
                cur["rows"].append(x); continue
            close()

        if mark_of(t):
            open_unit(x, "unit", anchor=t[:34]); cur["rows"].append(x); continue

        if cur is None:
            open_unit(x, "unit", anchor=t[:34])
        cur["rows"].append(x)

    close()
    return units


def unit_text(u: dict) -> str:
    return "\n".join(r["text"].rstrip() for r in u["rows"] if r["text"].strip())


def _looks_like_title(text: str) -> bool:
    t = text.strip()
    return bool(t) and len(t) <= 24 and not PUNCT_END.search(t) and bool(re.search(r"[\u4e00-\u9fff]", t))


def merge_small(units: list[dict]) -> list[dict]:
    def same(a, b):
        return (a["task"], a["section"]) == (b["task"], b["section"])

    # 前向：纯标题壳并入下一块
    fwd, carry = [], None
    for u in units:
        if carry is not None and same(carry, u):
            fwd.append({**u, "rows": carry["rows"] + u["rows"], "anchor": carry["anchor"]})
            carry = None
            continue
        if carry is not None:
            fwd.append(carry); carry = None
        txt = unit_text(u)
        if len(txt) <= 24 and unit_text(u) and _looks_like_title(txt) and len(u["rows"]) == 1:
            carry = u; continue
        fwd.append(u)
    if carry and fwd:
        fwd[-1] = {**fwd[-1], "rows": fwd[-1]["rows"] + carry["rows"]}

    # 后向：碎片并入上一块（带编号的永不合并）
    out = []
    for u in fwd:
        n = len(unit_text(u))
        if out and n < MIN_CHARS and u["kind"] != "table" and same(out[-1], u):
            first = u["rows"][0]["text"].strip()
            is_fragment = (mark_of(first) is None and not _looks_like_title(first)
                           and not first.endswith(("。", "；", "！", "？", "：")))
            if is_fragment and len(unit_text(out[-1])) + n <= MAX_CHARS:
                out[-1]["rows"].extend(u["rows"]); continue
        out.append(u)
    return out


def split_oversize(units: list[dict]) -> list[dict]:
    out = []
    for u in units:
        if len(unit_text(u)) <= MAX_CHARS or len(u["rows"]) <= 1:
            out.append(u); continue
        acc, buf, cuts = 0, [], []
        for r in u["rows"]:
            buf.append(r); acc += len(r["text"])
            is_boundary = mark_of(r["text"]) is not None or TABLE_TITLE.match(r["text"].strip())
            if acc >= MAX_CHARS and is_boundary and len(buf) > 1:
                cuts.append(buf); buf, acc = [], 0
        if buf:
            cuts.append(buf)
        for part in cuts:
            out.append({**u, "rows": part, "anchor": part[0]["text"].strip()[:34]})
    return out


# ══════════════════════════════════════════════════════════════
#  3. 质量档案
# ══════════════════════════════════════════════════════════════


def quality_of(text: str) -> tuple[str, list[dict], list[dict]]:
    """块体检 —— **委托给服务层同一套判据**（`apps.knowledge.block_scan`）。

    ★ 为什么不再在脚本里写一份（2026-12-06 复查）：同一判据写两遍，早晚分叉。
      分叉的表现是「脚本算出来 A、服务层算出来 B」，而两边都不会报错。
      现在脚本与服务层共用 `scan_block()`，等价性由
      `scripts/verify_block_scan_parity.py` 在两册全部块上逐块比对守着。
    """
    from apps.knowledge.block_scan import scan_block

    return scan_block(text)


# ══════════════════════════════════════════════════════════════
#  4. 构建
# ══════════════════════════════════════════════════════════════


def build(course_code: str) -> dict:
    data = json.loads((REV_DIR / f"{course_code}-修订清单.json").read_text(encoding="utf-8"))
    items = data["items"]
    course = Course.objects.filter(code=course_code, org_id=1).exclude(status="ARCHIVED").order_by("id").first()
    if course is None:
        raise SystemExit(f"课程 {course_code} 不存在")
    tasks = list(Task.objects.filter(course=course, deleted_at__isnull=True).order_by("chapter__seq", "seq"))
    mains, subs = _task_anchors(tasks)

    items2, hdr_log = strip_headers(items, mains, subs)
    units = split_oversize(merge_small(split_units(items2)))

    # 干净正文：标题行保留 `#` 层级，正文行原样
    lines: list[str] = []
    for x in items2:
        t = (x["text"] or "").strip()
        if not t:
            continue
        lines.append(("#" * x["level"] + " " + t) if x["level"] in (1, 2, 3) else t)
    clean_text = "\n".join(lines)

    blocks, cursor, fails = [], 0, []
    for seq, u in enumerate(units, 1):
        txt = unit_text(u)
        if not txt.strip():
            continue
        start = clean_text.find(txt, cursor)
        if start < 0:
            fails.append({"seq": seq, "head": txt[:50]})
            continue
        cursor = start + len(txt)
        _g, defects, anchors = quality_of(txt)
        grade = grade_of(defects, txt)
        blocks.append({
            "seq": len(blocks) + 1,
            "kind": u["kind"],
            "anchor": u["anchor"],
            "project": u["project"],
            "task": u["task"],
            "section": u["section"],
            "project_seq": u.get("project_seq"),
            "task_seq": u.get("task_seq"),
            "page_min": min(r["page"] for r in u["rows"]),
            "page_max": max(r["page"] for r in u["rows"]),
            "start_offset": start,
            "end_offset": start + len(txt),
            "chars": len(txt),
            "sha256": hashlib.sha256(txt.encode("utf-8")).hexdigest(),
            "quality_grade": grade,
            "quality_defects": defects,
            "quality_anchors": anchors,
            "text": txt,
        })

    # 结构守恒：块外片段必须全是标题行/空行
    head_chars = sum(len(l) for l in lines if re.match(r"^#{1,6}\s", l))
    total_blocks = sum(b["chars"] for b in blocks)
    norm = lambda s: re.sub(r"\s+", "", s)
    from collections import Counter
    out_chars = Counter()
    pos = 0
    for b in blocks:
        if b["start_offset"] > pos:
            out_chars["gap"] += b["start_offset"] - pos
        pos = b["end_offset"]
    if pos < len(clean_text):
        out_chars["gap"] += len(clean_text) - pos

    return {
        "course": course_code,
        "document_id": None,
        "clean_text": clean_text,
        "blocks": blocks,
        "header_log": hdr_log,
        "stats": {
            "items_before": len(items),
            "items_after": len(items2),
            "headers_stripped": len(hdr_log),
            "blocks": len(blocks),
            "block_chars": total_blocks,
            "clean_chars": len(clean_text),
            "heading_chars": head_chars,
            "gap_chars": out_chars["gap"],
            "locate_fail": len(fails),
            "fail_samples": fails[:5],
            "grade_dist": dict(Counter(b["quality_grade"] for b in blocks)),
            "max_chars": max((b["chars"] for b in blocks), default=0),
            # ★ 附录国标附表允许超限（方案已拍板）：判据只统计**非附录**块
            "hit_cap": sum(1 for b in blocks
                           if b["chars"] >= 1800 and not re.match(r"^(?:附?表\s*\d|GB/T)", b["text"])),
            "header_residue": sum(1 for b in blocks if DEF_HEADER.search(b["text"])),
            "tiny": sum(1 for b in blocks if b["chars"] < MIN_CHARS),
            "avg_chars": round(total_blocks / max(len(blocks), 1), 1),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True, choices=["JXJC", "LJCL"])
    ap.add_argument("--stage", default="build", choices=["build", "apply"])
    ap.add_argument("--apply", action="store_true", help="写库（升 revision）")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if args.stage == "apply" or args.apply:
        import importlib
        mod = importlib.import_module("kb_rebuild_apply")
        return mod.apply_rebuild(args.course)

    res = build(args.course)
    out = OUT_DIR / f"{args.course}-重建块.json"
    out.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    s = res["stats"]
    print(f'== {args.course} 构建完成 → {out}')
    for k in ("blocks", "block_chars", "clean_chars", "heading_chars", "gap_chars",
              "locate_fail", "headers_stripped", "hit_cap", "header_residue", "tiny", "avg_chars"):
        print(f'  {k:16s} {s[k]}')
    print(f'  grade_dist       {s["grade_dist"]}')
    if s["fail_samples"]:
        print("  ★ 定位失败样例:", s["fail_samples"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
