"""验收：材料题切分（R1/R2）+ 无字选项图（P2/P3）+ 拼图几何（P5）
       + 空间兜底（R3）+ 前端接线（P4/P6~P10）。

    <py3.12> scripts/verify_ingest_material_and_optionfig.py

**纯函数 + 合成 fixture，不连库、不连 AI、不碰存储。**

★★ 为什么这几组必须放在一起验（2026-11-02）：
   批次 2451 暴露的不是四个独立 bug，而是**同一条链上的四段**：
     ① 切题器把「四、分析题」（只有 (1)(2)、没有主序号）整段丢掉；
     ② 丢掉的那一段里有 8 个空 + 8 张图，图找不到宿主，
        `_spatial_item` 把它们挂到上一道填空题；
     ③ 第 15/19 题的选项图没有字母行，`_option_band_owner` 不命中，
        同样掉到空间兜底变成「题干图」；
     ④ 老师想手动补救时，裁剪对话框写死从第 1 页开始。
   任何一段单独修好，另外三段都会让结果看起来「还是错的」。

判据：
  A01 无主序号的题组（只有 (1)(2)）→ 1 个 group + N 个 child
  A02 题组的 page/y 取**说明首行**，不是第一句子问
  A03 一行两个子问 → 两个都切出来（8 空不会变 4 空）
  A04 同一行的两个子问 bbox 各占半幅（不许共用整行）
  A05 段内只有说明、没有子问 → 落成独立题，不静默丢弃
  A06 有主序号的老形态（1. + (1)）仍然工作
  B01 选择题 + 选项全空 + 单张宽幅图 → OPTIONS / OPTION_EMPTY_TEXT
  B02 选择题 + 选项全空 + 4 张横向 → OPTION_A~D
  B03 选项**有文字** → 本档不启用（图仍是 STEM）
  B04 判断题 → 本档不启用
  B05 图注指向本题 → 保留图注（STEM / CAPTION）
  B06 图注指向他题 → 被推翻，且 `attach_debug.overridden` 留痕
  B07 该题有字母行 → 本档不启用（否则会盖掉更准的字母判据）
  B08 多张但不是横向（上下堆叠）→ OPTIONS + 待确认，不按顺序编字母
  C01 行投影在二维矩阵上切列（`ink[:, cx0:cx1]`）
  C02 不再出现 `row_ink[cx0:cx1]`（行投影按列下标切）
  C03 `MONTAGE_GAP_RATIO` == 0.02
  C04 四块并排的合成图能切出 4 段
  D01 图离宿主很远 → reason 说明「中间可能有一段落没切成题」
  D02 图紧贴宿主 → 不出现那句话（别把正常情况也写成可疑）
  E01 对话框模式由 `figures.length` 决定
  E02 预填只认 `bbox_px`，不拿 `bbox`（PDF 点）顶
  E03 顶部有来源说明
  E04 可以手动切到整页框选
  E05 详情侧栏只剩 2 块（题目属性 / 配图与素材）：小问改在主列编辑
  E06 校验与提示在主列、且在解析之后
  E07 题干/答案/解析各自的 AI 按钮已移除，改由详情头一个「AI 优化」承担（5.3）
  E08 全页只有一个 `runAIRewrite` 触发点（不许两处入口）
  E09 `validationNotes` 接管了 AI 建议的 value
  E10 前端能翻译 OPTION_EMPTY_TEXT / OPTIONS 两个新值
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from apps.ingest import figures as F  # noqa: E402
from apps.ingest import pages as P  # noqa: E402
from apps.ingest import pipeline as PL  # noqa: E402

VIEW = ROOT / "web" / "src" / "views" / "ImportView.vue"
DIALOG = ROOT / "web" / "src" / "components" / "ingest" / "FigureCropDialog.vue"
LABELS = ROOT / "web" / "src" / "utils" / "figureLabel.ts"

FAILS: list[str] = []
PASSED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


# ══════════════════════════════════════════════════════════════
#  fixture
# ══════════════════════════════════════════════════════════════


def seg_item(index: int, y0: float, y1: float, *, page: int = 1,
             seq: int | None = None, opts: list | None = None,
             qtype: str = "SINGLE_CHOICE", kind: str = "single") -> dict:
    return {
        "index": index, "page": page, "y0": y0, "y1": y1,
        "line_start": index * 10, "line_end": index * 10 + 5,
        "printed_seq": seq if seq is not None else index + 1,
        "kind": kind, "qtype": qtype, "options": opts or [],
    }


def fig(x0: float, y0: float, x1: float, y1: float, *, page: int = 1) -> dict:
    return {"page": page, "bbox": [x0, y0, x1, y1]}


def label(text: str, x0: float, y0: float, x1: float, y1: float,
          *, page: int = 1) -> dict:
    return {"page": page, "text": text, "bbox": [x0, y0, x1, y1], "y": y0}


def run_split(lines: list[str], pages: list[int], ys: list[float],
              bboxes: list[list[float]]):
    return PL._extract_group_blocks(lines, pages, ys, bboxes)


def groups(blocks: list[dict]) -> list[dict]:
    return [b for b in blocks if b.get("kind") == "group"]


# ══════════════════════════════════════════════════════════════
#  A · 材料题切分
# ══════════════════════════════════════════════════════════════


def part_a() -> None:
    print("\n【A · 材料题 / 分析题切分（R1 / R2）】")

    # ── A01 / A02：无主序号，一行两个子问，跨页 ──
    lines = [
        "三、填空题",
        "1. 极限偏差包括_______和________。",
        "四、分析题",
        "正确识读下列各量具的示值，并在对应横线上注明(每空1 分，共8 分)",
        "（1）读数______          （2）读数______",
        "（3）读数______          （4）读数______",
        "（5）读数______          （6）读数______",
    ]
    pages = [4, 4, 4, 4, 4, 4, 5]
    ys = [467.1, 510.4, 1290.3, 1333.6, 1637.1, 1940.5, 510.5]
    bboxes = [
        [250, 467.1, 411, 496.4], [250, 510.4, 1169, 539.8],
        [250, 1290.3, 411, 1319.6], [250, 1333.6, 1169, 1363.1],
        [250, 1637.1, 1125, 1666.5], [250, 1940.5, 1125, 1969.8],
        [250, 510.5, 1212, 539.8],
    ]
    kept, _kp, _ky, _kb, _ko, blocks = run_split(lines, pages, ys, bboxes)
    gs = groups(blocks)
    check("A01 无主序号的题组被切出来了（不再整段丢弃）",
          len(gs) == 1, f"blocks={[(b.get('kind'), len(b.get('children') or [])) for b in blocks]}")
    g = gs[0] if gs else {}
    check("A01 组类型 = ANALYSIS", g.get("group_kind") == "ANALYSIS",
          str(g.get("group_kind")))

    # ── A03：一行两个子问都要切出来 ──
    kids = g.get("children") or []
    check("A03 一行两个子问 → 共切出 6 个子问（不是 3 个）",
          len(kids) == 6, f"实际 {len(kids)} 个：{[k['stem'][:8] for k in kids]}")
    check("A03 子问题干不含下一句的编号",
          all("（" not in k["stem"] and "(" not in k["stem"] for k in kids),
          str([k["stem"] for k in kids]))

    # ── A02：组起点取说明首行 ──
    check("A02 题组 y 取说明首行（1333），不是第一句子问（1637）",
          abs(float(g.get("y") or 0) - 1333.6) < 1.0, str(g.get("y")))
    check("A02 题组 page = 说明所在页（4）", int(g.get("page") or 0) == 4,
          str(g.get("page")))

    # ── A04：两个子问各半幅 bbox ──
    row = [k for k in kids if k.get("line_start") == 4]
    ok_bbox = (
        len(row) == 2
        and all(isinstance(k.get("bbox"), list) and len(k["bbox"]) == 4
                for k in row)
        and row[0]["bbox"][2] <= row[1]["bbox"][0] + 1.0
    )
    check("A04 同一行的两个子问各占半幅（bbox 不重叠）", ok_bbox,
          str([k.get("bbox") for k in row]))

    # ── A05：只有说明、没有子问 → 独立题，不许丢 ──
    lines5 = ["四、简答题", "试述淬火的目的与常见缺陷。"]
    kept5, *_, blocks5 = run_split(lines5, [2, 2], [100.0, 140.0],
                                   [[50, 100, 500, 130], [50, 140, 500, 190]])
    singles = [b for b in blocks5 if b.get("kind") == "single"]
    check("A05 段内只有说明 → 落成一道独立题（不静默丢弃）",
          len(singles) == 1, str([(b.get("kind"), b.get("stem", "")[:16]) for b in blocks5]))
    check("A05 独立题的题型跟大题走（分析/简答 → ANALYSIS 系）",
          bool(singles) and singles[0].get("qtype") in ("ANALYSIS", "SHORT_ANSWER"),
          str(singles[0].get("qtype") if singles else None))

    # ── A06：老形态（有主序号）仍然工作 ──
    lines6 = [
        "四、分析题",
        "阅读下面材料，回答问题。",
        "1. 第一问？",
        "（1）子问一",
        "（2）子问二",
    ]
    kept6, *_, blocks6 = run_split(
        lines6, [3] * 5, [100.0, 140.0, 200.0, 240.0, 280.0],
        [[50, 100, 500, 130], [50, 140, 500, 190], [50, 200, 500, 230],
         [50, 240, 500, 270], [50, 280, 500, 310]])
    gs6 = groups(blocks6)
    check("A06 有主序号的老形态仍产出题组",
          len(gs6) == 1 and len(gs6[0].get("children") or []) == 2,
          str([(b.get("kind"), len(b.get("children") or [])) for b in blocks6]))


# ══════════════════════════════════════════════════════════════
#  B · 无字选项图
# ══════════════════════════════════════════════════════════════


def part_b() -> None:
    print("\n【B · 无字选项图（P2 / P3）】")

    # B01：单张宽幅
    it = [seg_item(0, 573.7, 713.9, page=2)]
    b, _ = F.bind_figures([fig(90, 588.9, 505.3, 693.6, page=2)],
                          items=it, option_labels=[])
    check("B01 选择题 + 选项全空 + 宽幅图 → OPTIONS",
          b[0]["attach_point"] == "OPTIONS", b[0]["attach_point"])
    check("B01 判据 = OPTION_EMPTY_TEXT",
          b[0]["method"] == F.M_OPTION_EMPTY, b[0]["method"])
    check("B01 标了 montage_candidate（可一键拆分）",
          bool(b[0]["debug"].get("montage_candidate")),
          str(b[0]["debug"].get("montage_candidate")))
    check("B01 一律 needs_review（位置是推断的）",
          b[0]["needs_review"] is True, "")

    # B02：4 张横向
    it2 = [seg_item(0, 100, 400)]
    figs2 = [fig(50, 150, 150, 260), fig(170, 152, 270, 262),
             fig(290, 148, 390, 258), fig(410, 151, 510, 261)]
    b2, _ = F.bind_figures(figs2, items=it2, option_labels=[])
    check("B02 4 张横向图 → A/B/C/D",
          [x["attach_point"] for x in b2]
          == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"],
          str([x["attach_point"] for x in b2]))
    check("B02 全部 needs_review",
          all(x["needs_review"] for x in b2), "")

    # B03：选项有文字 → 不启用
    it3 = [seg_item(0, 100, 400, opts=[
        {"label": "A", "content_text": "甲"}, {"label": "B", "content_text": "乙"},
        {"label": "C", "content_text": "丙"}, {"label": "D", "content_text": "丁"},
    ])]
    b3, _ = F.bind_figures([fig(50, 150, 150, 260)], items=it3,
                           option_labels=[])
    check("B03 选项有文字 → 不启用本档（图不是 OPTIONS）",
          b3[0]["method"] != F.M_OPTION_EMPTY, b3[0]["method"])

    # B04：判断题
    it4 = [seg_item(0, 100, 400, qtype="TRUE_FALSE")]
    b4, _ = F.bind_figures([fig(50, 150, 150, 260)], items=it4,
                           option_labels=[])
    check("B04 判断题 → 不启用本档",
          b4[0]["method"] != F.M_OPTION_EMPTY, b4[0]["method"])

    # B05：图注指向本题 → 保留
    it5 = [seg_item(0, 100, 400, seq=1)]
    cap5 = {"page": 1, "bbox": [50, 270, 140, 290], "text": "第1题图", "seq": 1}
    b5, _ = F.bind_figures([fig(50, 150, 300, 260)], captions=[cap5],
                           items=it5, option_labels=[])
    check("B05 图注指向本题 → 保留 STEM / CAPTION",
          b5[0]["attach_point"] == "STEM" and b5[0]["method"] == F.M_CAPTION,
          f"{b5[0]['attach_point']} / {b5[0]['method']}")
    check("B05 没有被记成「推翻」",
          not b5[0]["debug"].get("overridden"),
          str(b5[0]["debug"].get("overridden")))

    # B06：图注指向他题 → 推翻并留痕
    it6 = [seg_item(0, 100, 300, seq=1), seg_item(1, 320, 600, seq=2)]
    cap6 = {"page": 1, "bbox": [50, 470, 140, 490], "text": "第1题图", "seq": 1}
    b6, _ = F.bind_figures([fig(50, 340, 300, 460)], captions=[cap6],
                           items=it6, option_labels=[])
    ov = b6[0]["debug"].get("overridden") or {}
    check("B06 图注指向他题 → 按无字选项图覆盖",
          b6[0]["method"] == F.M_OPTION_EMPTY, b6[0]["method"])
    check("B06 推翻留痕（overridden 里有原图注）",
          ov.get("method") == F.M_CAPTION and "第1题图" in str(ov.get("caption")),
          str(ov))
    check("B06 reason 里也写了「覆盖图注」",
          "覆盖图注" in str(b6[0]["debug"].get("reason")),
          str(b6[0]["debug"].get("reason")))

    # B07：有字母行 → 不启用
    it7 = [seg_item(0, 100, 400)]
    labs7 = [label("A", 60, 180, 75, 192), label("B", 200, 180, 215, 192)]
    b7, _ = F.bind_figures([fig(50, 150, 150, 260)], items=it7,
                           option_labels=labs7)
    check("B07 本题有字母行 → 本档让位给字母判据",
          b7[0]["method"] != F.M_OPTION_EMPTY, b7[0]["method"])

    # B08：多张但上下堆叠
    it8 = [seg_item(0, 100, 700)]
    figs8 = [fig(50, 150, 250, 250), fig(50, 400, 250, 500)]
    b8, _ = F.bind_figures(figs8, items=it8, option_labels=[])
    check("B08 上下堆叠的多图 → OPTIONS，不按顺序编字母",
          all(x["attach_point"] == "OPTIONS" for x in b8),
          str([x["attach_point"] for x in b8]))
    check("B08 全部待确认",
          all(x["needs_review"] for x in b8), "")


# ══════════════════════════════════════════════════════════════
#  C · 拼图几何
# ══════════════════════════════════════════════════════════════


def part_c() -> None:
    print("\n【C · 拼图拆分几何（P5）】")
    src = (ROOT / "server" / "apps" / "ingest" / "pages.py").read_text(
        encoding="utf-8")
    check("C01 行投影在二维矩阵上切列（ink[:, cx0:cx1]）",
          "ink[:, cx0:cx1]" in src, "")
    check("C02 不再用 `_bands(row_ink[...])`（行投影按列下标切）",
          "_bands(row_ink[" not in src, "")
    check("C03 MONTAGE_GAP_RATIO == 0.02", P.MONTAGE_GAP_RATIO == 0.02,
          str(P.MONTAGE_GAP_RATIO))

    # C04：合成四块并排
    from PIL import Image, ImageDraw

    img = Image.new("L", (480, 120), 255)
    d = ImageDraw.Draw(img)
    for k in range(4):
        x = 10 + k * 115
        d.rectangle([x, 20, x + 90, 100], outline=0, width=3)
    ink = P._ink_mask(img)
    cols = P._bands(ink.sum(axis=0) > 0, min_gap=max(4, int(480 * P.MONTAGE_GAP_RATIO)))
    check("C04 四块并排的合成图 → 切出 4 段", len(cols) == 4,
          f"切出 {len(cols)} 段：{cols}")
    if len(cols) == 4:
        heights = []
        for cx0, cx1 in cols:
            rows = P._bands(ink[:, cx0:cx1].sum(axis=1) > 0,
                            min_gap=max(4, int(120 * P.MONTAGE_GAP_RATIO)))
            heights.append(rows[-1][1] - rows[0][0] if rows else 0)
        check("C04 每段的行边界各自算出（高度都接近 80px）",
              all(70 <= h <= 90 for h in heights), str(heights))


# ══════════════════════════════════════════════════════════════
#  D · 空间兜底
# ══════════════════════════════════════════════════════════════


def part_d() -> None:
    print("\n【D · 空间兜底不再「静默挂远题」（R3）】")
    # 唯一一题在 y=100..900，图在 y=700（距题首 600pt）
    it = [seg_item(0, 100, 900, opts=[{"label": "A", "content_text": "甲"}])]
    b, _ = F.bind_figures([fig(50, 700, 200, 780)], items=it,
                          option_labels=[])
    reason = str(b[0]["debug"].get("reason") or "")
    check("D01 图离宿主很远 → reason 点出「可能有一段落没切成题」",
          "没切成题" in reason, reason)
    check("D01 仍然是 needs_review（兜底一律待确认）",
          b[0]["needs_review"] is True, "")

    it2 = [seg_item(0, 100, 900, opts=[{"label": "A", "content_text": "甲"}])]
    b2, _ = F.bind_figures([fig(50, 160, 200, 240)], items=it2,
                           option_labels=[])
    reason2 = str(b2[0]["debug"].get("reason") or "")
    check("D02 图紧贴宿主 → 不出现那句话",
          "没切成题" not in reason2, reason2)


# ══════════════════════════════════════════════════════════════
#  E · 前端接线
# ══════════════════════════════════════════════════════════════


def part_e() -> None:
    print("\n【E · 前端接线（P4 / P6~P10）】")
    dlg = DIALOG.read_text(encoding="utf-8")
    view = VIEW.read_text(encoding="utf-8")
    labs = LABELS.read_text(encoding="utf-8")

    # ★★ 2026-11-04 A3：模式从「由 figures.length 决定」升级为「由**入口**决定」。
    #   旧行为在已有图的题上点「添加」，会先预填第 1 张的框 —— 老师以为要拆这张，
    #   实际想加一张新的。所以这里判的是**新**契约，而且比原来更严（多判两条）。
    check("E01 「添加」直接进整页框选（不预填第 1 张的旧框）",
          bool(re.search(r"props\.intent === 'add'[\s\S]{0,120}"
                         r"mode\.value = 'page'", dlg)),
          "add 态预填旧框 = 老师以为在拆图，实际想加图")
    check("E01 「调整」打开的就是**这张**（focusIdx = replaceIndex）",
          "focusIdx.value = want" in dlg,
          "恒开第 0 张 = 调 A 图改的却是 B 图")
    check("E01 调整下标越界 → 提示 + 退整页（不静默降级）",
          "要调整的素材已经不在了" in dlg,
          "静默退整页，老师会以为点错了")
    check("E01 未指定入口时仍按 figures.length 决定（兼容旧调用）",
          "mode.value = figs.length ? 'item' : 'page'" in dlg, "")
    check("E02 预填只认 bbox_px",
          "f.bbox_px" in dlg and "f.bbox " not in dlg.replace("f.bbox_px", ""),
          "")
    check("E02 没有把 bbox（pt）当 px 用",
          not re.search(r"bbox\[[0-9]\]\s*\*\s*2\.7", dlg), "")
    # ★ 2026-11-04 A3/A4 改写：对话框分成「添加」「调整」两个入口，
    #   来源说明也跟着分成两句 —— 判据跟着**新**设计判，不再盯旧字面量。
    #   要判的是「来源可追溯」：调整态说清第几张 + 第几页 + 原判；
    #   加图态说清「本题没有识别到配图」，否则老师不知道自己在整页上找什么。
    check("E03 顶部有来源说明（调整态：第几张 · 来源页 · 原判）",
          "来自第 ${f.page} 页" in dlg and "原判为" in dlg,
          "少了任一项，老师就看不出这张图是从哪页、按什么判据挂上来的")
    check("E03 加图态点明「本题没有识别到配图」",
          "本题没有识别到配图" in dlg, "")
    check("E03 调整态没有可调图时给的是另一句（不是复用加图那句）",
          "本题已经没有可调整的图" in dlg,
          "复用加图那句会让老师以为「这题本来就没图」")
    check("E04 可手动切到整页框选",
          "switchToPage" in dlg and "切到整页框选" in dlg, "")
    # ★★ 2026-11-03 B1 第 2 条改写：侧栏从「配图 / 拆分 + 一句引导」变成
    #   「缩略图 + 一个「素材管理」按钮」，那句 `本题没有配图 · 点上排…`
    #   按规则 1 删除（按钮就在旁边且叫「素材管理」，提示在替布局兜底）。
    #   ★ 判据要跟着判定**新**设计，否则「侧栏已经改了」会被判成失败。
    # ★★ 2026-11-06（第十一轮）：侧栏不再有「素材管理」按钮 —— 那个抽屉已删除，
    #   添加 / 删除 / 挂载三件事内联进「配图与素材」面板本身。
    #   判据**没删**，跟着搬到新入口上：它守的是「侧栏只给一个加图入口，
    #   且不再有第二个『配图 / 拆分』入口」。
    check("E04 ★ 侧栏的加图入口是「添加」（素材管理抽屉已删）",
          bool(re.search(r'@click="openAdd"', view))
          and not bool(re.search(r"openManager\(", view))
          and "配图 / 拆分" not in view, "")
    check("E04 ★ B1：那句「本题没有配图 · 点上排」已删（按钮在旁边）",
          "本题没有配图 · 点上排" not in view, "")
    check("E04 ★ 无图时也能添加（按钮不禁用，点开就是整页框选）",
          "switchToPage" in dlg
          and bool(re.search(r"@click=\"openAdd\"", view)), "")

    # E05：aside 只剩 2 块（判定 / 配图）
    m = re.search(r'<aside class="imp__detail-aside">(.*?)</aside>', view,
                  re.S)
    aside = m.group(1) if m else ""
    heads = re.findall(r"<h3>([^<]+)</h3>", aside)
    # ★★ 2026-11-07 整题化：「本组小题」这一块删了 —— 一道题的小问现在在
    #   **主列**里逐个编辑（`SubQuestionList`）。侧栏再列一份就是同一个东西
    #   两个入口，改哪一份为准说不清。
    #   判据跟着从「3 块」变「2 块」，并把「本组小题」加入下半条的黑名单
    #   —— 防它被加回来。
    check("E05 详情侧栏只剩 2 块（题目属性 / 配图与素材）",
          len(heads) == 2, str(heads))
    check("E05 侧栏里没有那几块的标题",
          not any(x in h for h in heads for x in
                  ("校验与提示", "AI 改写", "AI 建议", "识别信息",
                   "本组小题")), str(heads))

    # E06：校验与提示在主列、在解析之后
    i_parse = view.find("<span>解析</span>")
    i_notes = view.find("<span>校验与提示</span>")
    check("E06 校验与提示在解析之后",
          i_parse > 0 and i_notes > i_parse, f"解析@{i_parse} 提示@{i_notes}")
    check("E06 全页只有一处「校验与提示」标题",
          view.count("<span>校验与提示</span>") == 1,
          str(view.count("<span>校验与提示</span>")))

    # E07（**5.3 反转**，2026-11-10）：三个字段各挂一个 AI 按钮 →
    #   详情头**一个**「AI 优化」，一次调用拿题干/答案/解析三段建议。
    #   ★ 删掉的是**入口**不是能力：编排在 `ai_rewrite.optimize_item()`，
    #     采纳仍走 `ai/apply/`（唯一写入口），批量链路仍用 `/ai/rewrite/`。
    #   ★ 谁要把这两条断言改回 `== 1`，先读
    #     `docs/导入确认页优化-提示词包.md` 的 5.3 —— 那是刻意的，
    #     不是「不小心删了按钮」。
    check("E07 题干区不再有自己的 AI 按钮（已并入详情头）",
          view.count("askAI(detailItem, 'stem')") == 0,
          str(view.count("askAI(detailItem, 'stem')")))
    check("E07 解析区不再有自己的 AI 按钮（已并入详情头）",
          view.count("askAI(detailItem, 'explanation')") == 0,
          str(view.count("askAI(detailItem, 'explanation')")))
    check("E07 答案是同一个入口（不再单独生成）",
          view.count("askAI(detailItem, 'answer')") == 0,
          str(view.count("askAI(detailItem, 'answer')")))
    check("E07 详情头恰好一个「AI 优化」触发点",
          view.count("askAiOptimize(detailItem)") == 1,
          str(view.count("askAiOptimize(detailItem)")))
    check("E08 模板里不再直接调 runAIRewrite（去掉第二处入口）",
          view.count("runAIRewrite(detailItem") == 0,
          str(view.count("runAIRewrite(detailItem")))
    # E07 b（5.3）：前端不再按「空/非空」分两个按钮文案 ——
    #   哪段跑、跑的是「生成」还是「优化」，由后端按字段空否决定并回
    #   `status` / `skip_reason`，前端只渲染结果。
    #   ★ 只在**模板文本节点**里找（`>AI 生成解析<`）：
    #     这两个词在别处是合法的 —— 批量确认弹窗里写着
    #     「缺解析的题会调用 AI 生成解析」（那是批量链路，还在用），
    #     注释里也提到它们（说明为什么删）。按裸字符串数会误红。
    _tpl = re.sub(r"<!--.*?-->", "", view, flags=re.S)
    _oldbtn = re.findall(r">\s*AI (?:优化|生成)解析\s*<", _tpl)
    check("E07 模板里不再有「生成/优化」两套按钮文案",
          not _oldbtn, "/".join(_oldbtn))

    # E09：AI 建议 value 并进校验
    check("E09 validationNotes 接管 AI 建议",
          "AI 建议：" in view and "sugBits" in view, "")
    check("E09 侧栏没有第二份 AI 建议渲染",
          "detailItem.ai_suggestions.answer" not in view, "")

    # E10：新枚举的前端翻译
    check("E10 figureBindLabel 认 OPTION_EMPTY_TEXT",
          "OPTION_EMPTY_TEXT" in labs, "")
    check("E10 figureAttachLabel 认 OPTIONS",
          "'OPTIONS'" in labs and "选项图组" in labs, "")


def main() -> int:
    part_a()
    part_b()
    part_c()
    part_d()
    part_e()

    print("\n" + "=" * 72)
    print(f"通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败清单：")
        for f in FAILS:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
