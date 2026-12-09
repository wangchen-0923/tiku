# -*- coding: utf-8 -*-
"""两本教材 · 修订版生成器（B1）。

输入：tmp/{机械基础,零件测量}-归一清单.json（今日入库所用归一清单）
输出：
  docs/教材/修订版/{数控加工机械基础,典型零件测量技术}-修订版.md   含修订锚点注释
  docs/教材/修订版/修订台账.md                                    规则级汇总 + FIX/HOLD 明细
  docs/教材/修订版/修订台账明细.csv                                全量逐条明细
  tmp/revise/{JXJC,LJCL}-修订清单.json                            修订后清单（供 B3）
  tmp/revise/{JXJC,LJCL}-入库文本.md                              剥注释的干净入库文本（供 B3）

纪律：
  - 规则表是单一事实源；每条命中都记 (规则号, 类型, 原片段, 新片段, 依据)。
  - 无依据不改：HOLD 只登记，不动正文。
  - 不改术语口径、不改教材体例；块文本 = 修订后的教材正文。
"""
from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / "tmp"
OUT = ROOT / "docs" / "教材" / "修订版"
REV = TMP / "revise"

BOOKS = {
    "JXJC": {
        "title": "数控加工机械基础",
        "manifest": TMP / "机械基础-归一清单.json",
        "source": "G:/桌面/数控加工机械基础（可编辑版）.docx",
    },
    "LJCL": {
        "title": "典型零件测量技术",
        "manifest": TMP / "零件测量-归一清单.json",
        "source": "G:/桌面/典型零件测量技术（可编辑版）.docx",
    },
}

# --------------------------------------------------------------------------
# 规则表：单一事实源
#   kind  FIX   = 事实错，有国标/权威依据，必须教研确认
#         CLEAN = 转换错（形近字/符号丢失/页眉粘连/标点），不动术语口径
#         HOLD  = 无可靠依据或边界不可靠，只登记不改
# --------------------------------------------------------------------------
RULES = {
    "JXJC": [
        dict(id="JX-F01", kind="FIX", desc="疲劳循环基数上标被吃",
             basis="GB/T 3075—2021 金属材料 疲劳试验 循环基数：钢 10⁷ 次、非铁金属 10⁸ 次",
             pat=r"钢铁材料经受10次、非铁金属经受10\*次",
             repl="钢铁材料经受10⁷次、非铁金属经受10⁸次"),
        dict(id="JX-F02", kind="FIX", desc="GCr15 铬含量区间首数被吃",
             basis="GB/T 18254—2016 表 4：高碳铬轴承钢 GCr15 的 Cr 1.40%～1.65%",
             pat=r"通常铬的平均质量分数为0\.40%～1\.65%",
             repl="通常铬的平均质量分数为1.40%～1.65%"),
        dict(id="JX-C01", kind="CLEAN", desc="页眉粘连（页码+标题，标题后无副标题）",
             basis="PDF→Word 转换把页眉页码与标题粘进正文；标题取自本册 H1/H2 清单",
             pat="__HDR_A__", repl=""),
        dict(id="JX-C02", kind="CLEAN", desc="页眉粘连（标题+页码）",
             basis="同上",
             pat="__HDR_B__", repl=""),
        dict(id="JX-C03", kind="CLEAN", desc="疲劳极限符号丢失",
             basis="对称循环弯曲疲劳极限记 σ₋₁；原文「0-」「R-1」为同一符号的两种误识",
             pat=r"用0-表示", repl="用σ₋₁表示"),
        dict(id="JX-C04", kind="CLEAN", desc="疲劳极限符号丢失",
             basis="同上",
             pat=r"用R-1表示", repl="用σ₋₁表示"),
        dict(id="JX-C05", kind="CLEAN", desc="形近字 人→入",
             basis="「加人」「进人」无意义，「加入」「进入」为正文用词",
             pat=r"加人", repl="加入"),
        dict(id="JX-C06", kind="CLEAN", desc="形近字 人→入",
             basis="同上",
             pat=r"进人", repl="进入"),
        dict(id="JX-C07", kind="CLEAN", desc="编号括号半全角混用",
             basis="转换错；仅统一数字编号括号，图注 (a)(b) 不动",
             pat=r"\((\d+)）", repl=r"（\1）"),
        dict(id="JX-C08", kind="CLEAN", desc="编号括号半全角混用",
             basis="同上",
             pat=r"（(\d+)\)", repl=r"（\1）"),
        dict(id="JX-C09", kind="CLEAN", desc="度数符号被识别为 0",
             basis="教材自证：同段 (b) 为 α=20°，故 (a)(c) 的 200 应为 20°",
             pat=r"α<200", repl="α<20°"),
        dict(id="JX-C10", kind="CLEAN", desc="度数符号被识别为 0",
             basis="同上",
             pat=r"α>200", repl="α>20°"),
        dict(id="JX-C11", kind="CLEAN", desc="下标丢失",
             basis="教材自证：两齿轮分度圆压力角相等，即 α₁=α₂；「α2o」为 α₂ 的误识",
             pat=r"α=α2o", repl="α₁=α₂"),
        dict(id="JX-C12", kind="CLEAN", desc="转角符号误识",
             basis="教材自证：本段后文出现 Φ₂=180°−θ，故「@」为 Φ₁ 的误识",
             pat=r"转角@=180°\+θ", repl="转角Φ₁=180°+θ"),
        dict(id="JX-C13", kind="CLEAN", desc="转角符号误识",
             basis="教材自证：与前句 Φ₁=180°+θ 对称，「－0」的 0 为 θ 的误识",
             pat=r"Φ2=180°－0", repl="Φ₂=180°−θ"),
        dict(id="JX-C14", kind="CLEAN", desc="转角符号误识",
             basis="教材自证：本段已出现 Φ₁、Φ₂，「@>2」为 Φ₁>Φ₂ 的误识",
             pat=r"（@>2\)", repl="（Φ₁>Φ₂）"),
        dict(id="JX-C15", kind="CLEAN", desc="形近字 日→θ",
             basis="「极位夹角日」无意义；同段公式已用 θ 表示极位夹角",
             pat=r"极位夹角日", repl="极位夹角θ"),
        dict(id="JX-C16", kind="CLEAN", desc="分式被压平 + θ 误识为 0",
             basis="行程速比系数 K=(180°+θ)/(180°−θ)；原文「180°+0K=180°-θ」为分式压平后的残余",
             pat=r"即180°\+0K=180°-θ", repl="即K=(180°+θ)/(180°−θ)"),
        dict(id="JX-C17", kind="CLEAN", desc="句号被识别为字母 o",
             basis="「mmo」在中文正文里只能是 mm + 句号",
             pat=r"mmo", repl="mm。"),
        dict(id="JX-C18", kind="CLEAN", desc="质量分数下标丢失",
             basis="教材自证：前文讲碳/硫/磷的质量分数，工程记法 w_C、w_S、w_P",
             pat=r"\bwc(?=[≤>])", repl="w_C"),
        dict(id="JX-C19", kind="CLEAN", desc="质量分数下标丢失",
             basis="同上",
             pat=r"\bws(?=[≤>])", repl="w_S"),
        dict(id="JX-C20", kind="CLEAN", desc="质量分数下标丢失",
             basis="同上",
             pat=r"\bwp(?=[≤>])", repl="w_P"),
        dict(id="JX-C21", kind="CLEAN", desc="破折号被识别为两个「一」",
             basis="转换错；仅在「一一」连续出现时替换",
             pat=r"一一", repl="——"),
        dict(id="JX-C22", kind="CLEAN", desc="中文后半角逗号",
             basis="转换错；仅替换紧跟汉字的半角逗号，不动数字千分位与表格分隔",
             pat=r"(?<=[一-龥]),", repl="，"),
        dict(id="JX-C23", kind="CLEAN", desc="中文后半角分号",
             basis="同上",
             pat=r"(?<=[一-龥]);", repl="；"),
        dict(id="JX-C24", kind="CLEAN", desc="中文后半角冒号",
             basis="同上",
             pat=r"(?<=[一-龥]):", repl="："),
        dict(id="JX-C25", kind="CLEAN", desc="数字/%/右括号后半角逗号",
             basis="同上；仅替换紧跟汉字的逗号，且前面必须是数字、百分号或右括号——"
                   "字母后的逗号可能是公式下标误识（M, / L, / Pd,），一律不动",
             pat=r"(?<=[0-9%\)）]),(?=[一-龥])", repl="，"),
    ],
    "LJCL": [
        dict(id="LJ-C01", kind="CLEAN", desc="形近字 人→入",
             basis="「进人」「加人」无意义，「进入」「加入」为正文用词",
             pat=r"进人", repl="进入"),
        dict(id="LJ-C02", kind="CLEAN", desc="形近字 人→入",
             basis="同上",
             pat=r"加人", repl="加入"),
        dict(id="LJ-C03", kind="CLEAN", desc="段首噪声前缀",
             basis="归一 R5 只剥「凹回。口」，本册另有「XOX」前缀",
             pat=r"^XOX(?=任务)", repl=""),
        dict(id="LJ-C04", kind="CLEAN", desc="公式绝对值竖线误识",
             basis="β=30° 时螺距偏差中径当量 f=√3·|ΔP|，√3≈1.732；I、l 为竖线误识",
             pat=r"f=1\.732I△Pl", repl="f=1.732|ΔP|"),
        dict(id="LJ-C05", kind="CLEAN", desc="公式绝对值竖线误识",
             basis="同上；F, 为 f_p 的误识",
             pat=r"F,=1\.7321△ Pl", repl="f_p=1.732|ΔP|"),
        dict(id="LJ-C06", kind="CLEAN", desc="牙侧角偏差当量公式还原",
             basis="符号形态还原（K、I、1 均为竖线误识，右/左 为下标）；系数 0.073 未动，建议教研核对原书",
             pat=r"f=0\.073P（KI△βI\+KI△β右1\)",
             repl="f=0.073P（|Δβ左|+|Δβ右|）"),
        dict(id="LJ-C07", kind="CLEAN", desc="形近字 △→Δ",
             basis="偏差符号统一为 Δ",
             pat=r"△", repl="Δ"),
        dict(id="LJ-C08", kind="CLEAN", desc="句号被识别为字母 o",
             basis="「mmo」在中文正文里只能是 mm + 句号",
             pat=r"mmo", repl="mm。"),
        dict(id="LJ-C09", kind="CLEAN", desc="编号括号半全角混用",
             basis="转换错；仅统一数字编号括号",
             pat=r"\((\d+)）", repl=r"（\1）"),
        dict(id="LJ-C10", kind="CLEAN", desc="中文后半角逗号",
             basis="转换错；仅替换紧跟汉字的半角逗号",
             pat=r"(?<=[一-龥]),", repl="，"),
        dict(id="LJ-C11", kind="CLEAN", desc="中文后半角分号",
             basis="同上",
             pat=r"(?<=[一-龥]);", repl="；"),
        dict(id="LJ-C12", kind="CLEAN", desc="数字/%/右括号后半角逗号",
             basis="同上；仅替换紧跟汉字的逗号，且前面必须是数字、百分号或右括号——"
                   "字母后的逗号多为公式下标误识（M, / L, / d, / Pd,），一律不动",
             pat=r"(?<=[0-9%\)）]),(?=[一-龥])", repl="，"),
    ],
}

# HOLD 登记（只登记，不改正文）
HOLDS = {
    "JXJC": [
        dict(id="JX-H01", where="正文段尾", desc="页眉带副标题（27 处）",
             why="副标题边界不可靠（如「一一非合金钢常见碳素结构钢的牌号」已吃进正文），自动剥离会误删正文",
             todo="需对照原书页眉逐条确定副标题边界后再剥"),
        dict(id="JX-H02", where="p50 任务二·急回运动特性", desc="「摇杆摆动的角度为y」",
             why="y 是否为 ψ（摆角）无法从本册自证",
             todo="对照原书确认符号后修订"),
        dict(id="JX-H03", where="p134 项目五·齿轮传动", desc="「cos α =r」公式不完整",
             why="分子分母在转换中丢失，无法凭本册还原",
             todo="对照原书补全公式"),
        dict(id="JX-H04", where="表格行（34 处）", desc="表内数值粘连（如 0.0450.0500.045）",
             why="单元格内多值连写，需原书表格列结构才能拆",
             todo="按原书表格逐格核对后重建"),
        dict(id="JX-H05", where="p149 附录", desc="「z1n1 = z2n2」变量连写",
             why="下标丢失但可读性尚可，改动会影响既有卡片引用",
             todo="与题库口径一并确认"),
        dict(id="JX-H06", where="正文（残留约 70 处）",
             desc="字母后的半角逗号（如 56～62HRC,轴颈、0.25 mm, 轴）",
             why="字母后的逗号可能是公式下标误识，自动改会破坏 M, / L, / Pd, 这类记号",
             todo="逐条判断是标点还是下标，需对照原书"),
    ],
    "LJCL": [
        dict(id="LJ-H01", where="公差带图例与练习（约 122 处）",
             desc="偏差上下标丢失（如 Φ50+0.039、Φ42+0:039、Φ25+0.:020）",
             why="偏差值是上标还是正负号无法从文本判定，且「0:039」「0.:020」已丢小数点",
             todo="必须对照原书或图样还原，属高风险项，建议教研专项处理"),
        dict(id="LJ-H02", where="p7 任务二·尺寸公差",
             desc="「T,=ILmax-Lmin/=|ES-EIlT=max-minl=les-eil」公式严重损坏",
             why="分式与上下标全部丢失，文本不可还原",
             todo="对照原书重排公式"),
        dict(id="LJ-H03", where="表格行（268 处）",
             desc="表内数值粘连（如 0.0150.020.030.03、19.98619.990）",
             why="单元格内多值连写，需原书表格列结构才能拆",
             todo="按原书表格逐格核对后重建"),
        dict(id="LJ-H04", where="p97 任务一·普通螺纹",
             desc="「增大的量为f」与「减小的量为Fp」符号不一致",
             why="两处是否都应为 f_p 无法从本册自证",
             todo="对照原书确认"),
        dict(id="LJ-H05", where="正文与表格（残留约 18 处）",
             desc="字母后的半角逗号，其中多为下标误识（M,和M2、L,为被测轴线长度、d,、Pd,）",
             why="与标点无法自动区分；已确认属公式下标误识而非标点",
             todo="对照原书还原下标，或确认原文即如此"),
    ],
}


def build_header_patterns(items):
    """用本册 H1/H2 标题构造页眉剥离正则（标题白名单，精确匹配）。"""
    titles = [x["text"] for x in items if x["level"] in (1, 2)]
    alt = "|".join(re.escape(t) for t in sorted(titles, key=len, reverse=True))
    # 形态 A：3 位页码 + 标题，且标题后**不**跟副标题（一一/一—/——）
    hdr_a = re.compile(r"\d{3}(?:" + alt + r")(?![一—]{2})")
    # 形态 B：标题 + 3 位页码
    hdr_b = re.compile(r"(?:" + alt + r")\d{3}")
    return hdr_a, hdr_b


def apply_rules(course, items):
    """逐条应用规则，返回 (新 items, 明细列表)。"""
    rules = RULES[course]
    hdr_a, hdr_b = build_header_patterns(items)
    details = []
    out = []
    for x in items:
        text = x["text"]
        anchors = []
        for r in rules:
            pat = r["pat"]
            if pat == "__HDR_A__":
                rx, repl = hdr_a, ""
            elif pat == "__HDR_B__":
                rx, repl = hdr_b, ""
            else:
                rx, repl = re.compile(pat), r["repl"]
            for m in rx.finditer(text):
                old = m.group(0)
                new = rx.sub(repl, old, count=1) if repl else ""
                details.append(dict(rule=r["id"], kind=r["kind"], i=x["i"], page=x["page"],
                                    item_kind=x.get("kind", ""), old=old, new=new,
                                    basis=r["basis"], desc=r["desc"]))
            new_text, n = rx.subn(repl, text)
            if n:
                if pat in ("__HDR_A__", "__HDR_B__"):
                    anchors.append((r["id"], r["kind"], r["desc"], r["basis"]))
                text = new_text
        y = dict(x)
        y["text"] = text
        if anchors:
            seen, uniq = set(), []
            for a in anchors:
                if a[0] not in seen:
                    seen.add(a[0]); uniq.append(a)
            y["anchors"] = uniq
        out.append(y)
    return out, details


def render_md(course, meta, items, fix_count):
    lines = [
        "---",
        f"title: {meta['title']}（修订版）",
        f"source: {meta['source']}",
        "revision: 2",
        "revised_at: 2026-12-05",
        f"rule_hits: {fix_count}",
        "basis: GB/T 3075—2021、GB/T 18254—2016；其余为转换错形态还原",
        "note: 修订锚点为 HTML 注释，入库前必须剥离；块文本 = 修订后的教材正文",
        "---",
        "",
    ]
    for x in items:
        for a in x.get("anchors", []):
            lines.append(f"<!-- {a[0]} | {a[1]} | {a[2]} | 依据：{a[3]} -->")
        t = x["text"].rstrip()
        lv = x["level"]
        if lv == 1:
            lines.append(f"# {t}")
        elif lv == 2:
            lines.append(f"## {t}")
        elif lv == 3:
            lines.append(f"### {t}")
        else:
            lines.append(t)
        lines.append("")
    return "\n".join(lines)


def render_ingest_text(items):
    """剥离全部修订注释，只留正文（供 reextract）。

    ★ 每条**恰好一行**、行间**不留空行**：升版后按「行号 → 清单 page」精确回填
      `page_no`（与 `kb_ingest_textbook.py` 同一判据），空行会让行号与清单段数错位。
    """
    out = []
    for x in items:
        t = x["text"].rstrip()
        lv = x["level"]
        if lv == 1:
            out.append(f"# {t}")
        elif lv == 2:
            out.append(f"## {t}")
        elif lv == 3:
            out.append(f"### {t}")
        else:
            out.append(t)
    return "\n".join(out)


def main():
    REV.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    all_details = []
    summary = {}
    for course, meta in BOOKS.items():
        raw = json.loads(meta["manifest"].read_text(encoding="utf-8"))
        items = raw["items"]
        new_items, details = apply_rules(course, items)
        changed = sum(1 for a, b in zip(items, new_items) if a["text"] != b["text"])
        cnt = Counter(d["rule"] for d in details)
        kinds = Counter(d["kind"] for d in details)
        summary[course] = dict(title=meta["title"], items=len(items), changed_items=changed,
                               hits=len(details), by_kind=dict(kinds),
                               h1=sum(1 for x in new_items if x["level"] == 1),
                               h2=sum(1 for x in new_items if x["level"] == 2),
                               chars_before=sum(len(x["text"]) for x in items),
                               chars_after=sum(len(x["text"]) for x in new_items))
        for d in details:
            d["course"] = course
            d["book"] = meta["title"]
        all_details.extend(details)

        md = render_md(course, meta, new_items, len(details))
        (OUT / f"{meta['title']}-修订版.md").write_text(md, encoding="utf-8", newline="\n")
        (REV / f"{course}-入库文本.md").write_text(render_ingest_text(new_items),
                                                    encoding="utf-8", newline="\n")
        payload = dict(raw)
        payload["items"] = new_items
        payload["revision"] = 2
        payload["rule_hits"] = len(details)
        (REV / f"{course}-修订清单.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    # 明细 CSV
    with open(OUT / "修订台账明细.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["册", "规则号", "类型", "条目i", "资料页", "条目类型", "原文片段", "修订后", "依据", "说明"])
        for d in all_details:
            w.writerow([d["book"], d["rule"], d["kind"], d["i"], d["page"], d["item_kind"],
                        d["old"], d["new"], d["basis"], d["desc"]])

    # 台账 md
    L = ["# 两本教材 · 修订台账", "",
         "> 生成脚本：`scripts/textbook_revise.py`（规则表即单一事实源，可复跑）",
         "> 类型：**FIX** 事实错有国标依据 · **CLEAN** 转换错形态还原 · **HOLD** 无依据只登记",
         "> 确认人栏：**FIX 与 HOLD 必须经教研确认后才允许进入 B3 覆盖**（当前均为「待教研确认」）",
         "> 全量逐条明细：`修订台账明细.csv`", "",
         "## 一、总览", "",
         "| 册 | 条目数 | 被改条目 | 命中次数 | FIX | CLEAN | H1/H2 | 字数变化 |",
         "|---|---:|---:|---:|---:|---:|---|---:|"]
    for course, s in summary.items():
        k = s["by_kind"]
        L.append(f"| {s['title']} | {s['items']} | {s['changed_items']} | {s['hits']} | "
                 f"{k.get('FIX', 0)} | {k.get('CLEAN', 0)} | {s['h1']}/{s['h2']} | "
                 f"{s['chars_before']:,} → {s['chars_after']:,} |")
    L += ["", "## 二、规则级汇总", ""]
    for course, meta in BOOKS.items():
        L.append(f"### {meta['title']}")
        L.append("")
        L.append("| 规则号 | 类型 | 说明 | 命中 | 依据 | 决定 | 确认人 |")
        L.append("|---|---|---|---:|---|---|---|")
        cnt = Counter(d["rule"] for d in all_details if d["course"] == course)
        for r in RULES[course]:
            n = cnt.get(r["id"], 0)
            decide = "自动放行（抽样复核）" if r["kind"] == "CLEAN" else "人工确认"
            L.append(f"| {r['id']} | {r['kind']} | {r['desc']} | {n} | {r['basis']} | {decide} | 待教研确认 |")
        L.append("")
    L += ["## 三、FIX 明细（必须教研确认）", "",
          "| 册 | 资料页 | 原文 | 修订后 | 依据 | 确认人 |", "|---|---|---|---|---|---|"]
    for d in all_details:
        if d["kind"] == "FIX":
            L.append(f"| {d['book']} | p{d['page']} | `{d['old']}` | `{d['new']}` | {d['basis']} | 待教研确认 |")
    L += ["", "## 四、HOLD 清单（只登记，不改正文）", ""]
    for course, meta in BOOKS.items():
        L.append(f"### {meta['title']}")
        L.append("")
        L.append("| 编号 | 位置 | 现象 | 为什么不改 | 待办 | 确认人 |")
        L.append("|---|---|---|---|---|---|")
        for h in HOLDS[course]:
            L.append(f"| {h['id']} | {h['where']} | {h['desc']} | {h['why']} | {h['todo']} | 待教研确认 |")
        L.append("")
    L += ["## 五、复现", "", "```bash",
          "PYTHONPATH=\"D:/tiku/.devdeps;D:/tiku/server\" <py3.12> scripts/textbook_revise.py",
          "```", "",
          "产物：`docs/教材/修订版/*-修订版.md`（含锚点注释）、`tmp/revise/*-入库文本.md`（剥注释）、"
          "`tmp/revise/*-修订清单.json`（供 B3 升版）。", ""]
    (OUT / "修订台账.md").write_text("\n".join(L), encoding="utf-8", newline="\n")

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("明细条数:", len(all_details))


if __name__ == "__main__":
    main()
