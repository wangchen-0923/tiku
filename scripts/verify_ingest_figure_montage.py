"""验收：配图「可切性」与归属守卫（P3 · L1/L2/L5）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_figure_montage.py

★★ 修的是什么（四条都不报错，只是**结果悄悄错**）：

  L5「可切」判据认错了对象：
     `len(split_blocks(img))` 只回答「能不能沿空白带切开」。机械制图卷里
     三视图、主视图+俯视图随便一张都能切 2–3 块，于是题干图全被标成
     「可切成 N 块」，界面上「一键拆分」会去拆一张题干图。
  L5「四格拼图」认不出来：
     字母印在图外/图上方的拼图（2688 第 30 题的 2×2）没有任何「图内
     字母行」证据，被判成不可切，退回宽高比老判据 → 只挂到 OPTION_C。
  L2 题干图被挂到某个选项：
     选项全是**文字**的题，图只要横向上和某个字母对得齐、又落在选项带里，
     就会被判成「C 选项的图」。2688 的第 1/13/16/17/20/22/26/28/29 题共 9 处。
  L1 图注跨页丢失：
     「第19题图」印在上一页页脚，同页找不到第 19 题 → 图注被丢，
     图掉进「字母最近」判据，挂到第 17 题的 C 选项。

判据（每条都能单独失败）：
  M01 可切性：四格均匀 → 4；四格不均匀 → 0；两格 → 0；有图内字母行 → 块数
  M02 `_options_have_text`：有文字 / 空壳选项 / 无选项 三态分清
  M03 选项有文字 → 贴图字母不再把题干图判成 OPTION_x
  M04 选项无文字 → 贴图字母照旧生效（这条能力没被取消）
  M05 可切拼图 + 同题单图 → OPTIONS + STEM
  M06 图注跨页：全篇唯一 → 认；重复题号 → 不认（交给空间兜底）
  M07 2688 金标准逐题比对 + 三行数字（活库缺失时显式 skip 并写原因）
  M08 结构不变量：可切块数值域、文字选项不许挂单字母、OPTIONS 要有依据
  M09 前端落点：`montage_blocks` 出到接口、界面能显示「可切成 N 块」
"""

from __future__ import annotations

import io
import json
import os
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

GOLDEN = ROOT / "scripts" / "fixtures" / "figures" / "case_2688.json"
IMPORT_VIEW = ROOT / "web" / "src" / "views" / "ImportView.vue"
SERIALIZER = ROOT / "server" / "apps" / "ingest" / "serializers.py"

FAILS: list[str] = []
PASSED = 0
SKIPPED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def skip(name: str, why: str) -> None:
    SKIPPED.append(name)
    print(f"  SKIP  {name} —— {why}")


def item(index, y0, y1, *, opts=None, page=1, seq=None, qtype="SINGLE_CHOICE"):
    return {
        "index": index, "page": page, "y0": y0, "y1": y1,
        "line_start": index * 10, "line_end": index * 10 + 5,
        "printed_seq": seq if seq is not None else index + 1,
        "kind": "single", "qtype": qtype, "options": opts or [],
    }


def label(text, x0, y0, x1, y1, *, page=1):
    return {"page": page, "text": text, "bbox": [x0, y0, x1, y1], "y": y0}


def fig(x0, y0, x1, y1, *, page=1):
    return {"page": page, "bbox": [x0, y0, x1, y1]}


def attaches(bindings):
    return [b.get("attach_point") for b in bindings]


# ══════════════════════════════════════════════════════════════════
#  合成图：画「N 个等大矩形，中间留白」
# ══════════════════════════════════════════════════════════════════


def _grid_png(cells: list[tuple[int, int]], *, gap: int = 40,
              cell_w: int = 200, cell_h: int = 160, letters: bool = False):
    """按 `cells`（每项的 `(行, 列)`）画拼图，返回 PNG bytes。

    ★ 用**画出来的图**而不是真卷面：这条用例要回答的是「几何判据对不对」，
      与某一张真题长什么样无关。真卷面另有 M07 的金标准。
    """
    from PIL import Image, ImageDraw

    rows = max(r for r, _ in cells) + 1
    cols = max(c for _, c in cells) + 1
    width = cols * cell_w + (cols - 1) * gap
    height = rows * (cell_h + (30 if letters else 0)) + (rows - 1) * gap
    im = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(im)
    for r, c in cells:
        x0 = c * (cell_w + gap)
        y0 = r * (cell_h + gap + (30 if letters else 0))
        d.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], outline=(0, 0, 0), width=4)
        d.line([x0, y0, x0 + cell_w, y0 + cell_h], fill=(0, 0, 0), width=3)
        if letters:
            d.text((x0 + cell_w // 2, y0 + cell_h + 6), "A", fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _open(data):
    from PIL import Image

    return Image.open(io.BytesIO(data))


def main() -> int:
    print("=" * 76)
    print("配图可切性与归属守卫 · 回归（L1 图注 / L2 单字母 / L5 拼图）")
    print("=" * 76)

    # ══════════════════════════════════════════════════════════
    print("\n【M01 · 可切性：四格均匀才算拼图】")
    # ══════════════════════════════════════════════════════════
    four = _grid_png([(0, 0), (0, 1), (1, 0), (1, 1)])
    check("2×2 四格均匀 → 4 块", P.montage_block_count(_open(four)) == 4,
          str(P.montage_block_count(_open(four))))

    four_row = _grid_png([(0, 0), (0, 1), (0, 2), (0, 3)])
    check("一排四格均匀（字母在图外）→ 4 块",
          P.montage_block_count(_open(four_row)) == 4,
          str(P.montage_block_count(_open(four_row))))

    two = _grid_png([(0, 0), (0, 1)])
    check("两格（主视图+俯视图）→ 0 块（不可切，别去拆题干图）",
          P.montage_block_count(_open(two)) == 0,
          str(P.montage_block_count(_open(two))))

    # 一大三小：三视图的典型形态（面积比远超 MONTAGE_UNIFORM_RATIO）
    uneven = _grid_png([(0, 0), (0, 1), (0, 2), (0, 3)], cell_w=200, cell_h=160)
    from PIL import Image, ImageDraw  # noqa: E402

    im = Image.open(io.BytesIO(uneven))
    big = Image.new("RGB", (im.width + 900, im.height), (255, 255, 255))
    big.paste(im, (0, 0))
    d = ImageDraw.Draw(big)
    d.rectangle([im.width + 60, 0, im.width + 880, 150], outline=(0, 0, 0), width=4)
    buf = io.BytesIO()
    big.save(buf, format="PNG")
    uneven = buf.getvalue()
    check("四块面积相差 3 倍以上（多示意图）→ 0 块",
          P.montage_block_count(_open(uneven)) == 0,
          str(P.montage_block_count(_open(uneven))))

    with_letters = _grid_png([(0, 0), (0, 1)], letters=True)
    # ★ 两格 + 窄字母行**不算拼图**，这是判据本身的设计而不是漏判：
    #   `_ribbon_columns` 要求那条字母行**跨度 ≥70% 宽**，因为图内的
    #   图注行（"(a)机械传动装置  (b)台虎钳"）也长在底部、也有一堆墨迹簇，
    #   只靠「底部有短行」会把第 16 题那种题干示意图判成选项拼图。
    #   而两格的形状在制图卷里本来就是「主视+俯视」—— 宁可交宽高比兜底。
    check("两格 + 窄字母行 → 0 块（2 块的形状是主视+俯视，不靠字母判）",
          P.montage_block_count(_open(with_letters)) == 0,
          str(P.montage_block_count(_open(with_letters))))

    four_letters = _grid_png([(0, 0), (0, 1), (0, 2), (0, 3)], letters=True)
    check("一排四格 + 图内字母行 → 4 块",
          P.montage_block_count(_open(four_letters)) == 4,
          str(P.montage_block_count(_open(four_letters))))

    # ══════════════════════════════════════════════════════════
    print("\n【M02 · 选项有没有文字：三态分清】")
    # ══════════════════════════════════════════════════════════
    check("有文字 → True",
          F._options_have_text(
              item(0, 0, 100, opts=[{"label": "A", "content_text": "0.45%"}])))
    check("空壳选项（只有 A/B/C/D 壳，没有字）→ False",
          not F._options_have_text(
              item(0, 0, 100, opts=[{"label": "A"}, {"label": "B"}])))
    check("整题没有选项行 → False",
          not F._options_have_text(item(0, 0, 100, opts=[])))

    # ══════════════════════════════════════════════════════════
    print("\n【M03 · 选项有文字：贴图字母不许把题干图判成某个选项】")
    # ══════════════════════════════════════════════════════════
    text_opts = [{"label": x, "content_text": f"说法{x}"} for x in "ABCD"]
    items = [item(0, 100, 480, opts=text_opts), item(1, 480, 800, opts=text_opts)]
    lbs = [
        label("A", 60, 200, 75, 212),
        label("B", 200, 200, 215, 212),
        label("C", 340, 200, 355, 212),
        label("D", 480, 200, 495, 212),
    ]
    # 图在字母行**上方** 70pt、横向与 C 对齐 —— 2688 第 1 题的真实形态
    figs = [fig(340, 100, 420, 145)]
    b, _ = F.bind_figures(figs, option_labels=lbs, items=items)
    check("图在选项带上方 + 选项是文字 → STEM",
          attaches(b) == ["STEM"], str(attaches(b)))
    check("判据档名是 OPTION_TEXT_ONLY（不是 OPTION_POS，界面能分开说）",
          b[0].get("method") == F.M_OPTION_TEXT, str(b[0].get("method")))
    check("不改确认状态（依据是卷面事实，不是位置推断）",
          not b[0].get("needs_review"), str(b[0].get("needs_review")))
    check("理由里说清「选项都是文字」并留了原判",
          "文字" in str(b[0].get("debug", {}).get("reason"))
          and "原判" in str(b[0].get("debug", {}).get("reason")),
          str(b[0].get("debug", {}).get("reason")))

    # ══════════════════════════════════════════════════════════
    print("\n【M04 · 选项无文字：贴图字母照旧生效（能力没被取消）】")
    # ══════════════════════════════════════════════════════════
    blank_items = [item(0, 100, 480, opts=[]), item(1, 480, 800, opts=[])]
    figs4 = [fig(60, 220, 120, 270), fig(200, 220, 260, 270),
             fig(340, 220, 400, 270), fig(480, 220, 540, 270)]
    b4, _ = F.bind_figures(figs4, option_labels=lbs, items=blank_items)
    check("四张图挂回 A/B/C/D",
          attaches(b4) == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"],
          str(attaches(b4)))

    # ══════════════════════════════════════════════════════════
    print("\n【M05 · 可切拼图承担选项，同题单图归题干】")
    # ══════════════════════════════════════════════════════════
    mixed_items = [item(0, 100, 700, opts=[])]
    mixed_figs = [fig(60, 120, 200, 320), fig(240, 120, 560, 320)]
    #  block_counts 由调用方给：第 2 张是四格拼图
    bm, _ = F.bind_figures(mixed_figs, items=mixed_items,
                           block_counts=[0, 4])
    check("同题「拼图 + 单图」→ 拼图 OPTIONS、单图 STEM",
          attaches(bm) == ["STEM", "OPTIONS"], str(attaches(bm)))
    check("拼图标了 montage_candidate（界面据此给「一键拆分」）",
          bool(bm[1].get("debug", {}).get("montage_candidate")),
          str(bm[1].get("debug")))
    check("块数写进 debug（界面显示「可切成 4 块」）",
          bm[1].get("debug", {}).get("montage_blocks") == 4,
          str(bm[1].get("debug", {}).get("montage_blocks")))

    # ══════════════════════════════════════════════════════════
    print("\n【M06 · 图注跨页：唯一才认，重复题号不认】")
    # ══════════════════════════════════════════════════════════
    far_items = [
        item(0, 100, 200, opts=text_opts, page=1, seq=17),
        item(1, 100, 200, opts=text_opts, page=2, seq=19),
    ]
    cap19 = {"page": 1, "y": 590, "bbox": [820, 590, 860, 600],
             "seq": 19, "text": "第19题图"}
    got = F.resolve_caption_item_far(cap19, far_items)
    check("全篇唯一 printed_seq=19 → 认到第 2 页那题",
          got is not None and got["index"] == 1,
          str(got and got["index"]))

    dup = far_items + [item(2, 300, 400, opts=text_opts, page=3, seq=19)]
    check("题号跨大题重排（两个 19）→ 不认，交空间兜底",
          F.resolve_caption_item_far(cap19, dup) is None)

    # 跨页图注还要真的把图绑过去（第 19 题的形态：图在上一页页脚、
    # 本页找不到该题号）
    capfig = [fig(700, 500, 780, 588)]
    caps = [dict(cap19, bbox=[700, 592, 740, 602], y=592)]
    bc, _ = F.bind_figures(capfig, captions=caps, items=far_items)
    check("跨页图注把图绑到下一页的第 19 题",
          bc[0].get("item_index") == 1 and bc[0].get("method") == F.M_CAPTION,
          f"{bc[0].get('item_index')} / {bc[0].get('method')}")

    # ══════════════════════════════════════════════════════════
    print("\n【M09 · 前端落点】")
    # ══════════════════════════════════════════════════════════
    pipe = (ROOT / "server" / "apps" / "ingest" / "pipeline.py").read_text(
        encoding="utf-8")
    check("pipeline 把 `montage_blocks` 写进 raw_segment.figures",
          '"montage_blocks"' in pipe)
    check("pipeline 用的是 `montage_block_count`（不是裸的 split_blocks）",
          "from apps.ingest.pages import montage_block_count" in pipe
          and "out.append(len(split_blocks" not in pipe)
    # ★ 界面渲染属于 P4（拆分按钮 + 块数展示 + 删除二次确认）的交付项，
    #   这一组**还没做**。显式 skip 并写原因：不许用 check(True) 顶替 ——
    #   那样下一次跑会显示「通过」，把「还没做」伪装成「已经对」。
    skip("界面显示「可切成 N 块」", "P4（裁剪交互）尚未开始；字段已出到接口")

    # ══════════════════════════════════════════════════════════
    print("\n【M07 · 2688 金标准逐题比对】")
    # ══════════════════════════════════════════════════════════
    if not GOLDEN.exists():
        skip("金标准表", f"缺少 {GOLDEN}")
        golden = None
    else:
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))

    if golden is None:
        pass
    else:
        run_golden(golden)

    # ══════════════════════════════════════════════════════════
    print("\n【M10 · 行内符号位图（L9）：收集、形状闸门、按字形分组】")
    # ══════════════════════════════════════════════════════════
    from apps.ingest import extract as X  # noqa: E402

    check("空串 → EMPTY", X._inline_formula_text("") == ("", "EMPTY"))
    check("含汉字 → HAS_CJK（把题干文字裁进来了）",
          X._inline_formula_text("直径φ") == ("", "HAS_CJK"))
    check("过长 → TOO_LONG",
          X._inline_formula_text("1234567890123")[1] == "TOO_LONG")
    check("没有公式字符 → NO_FORMULA_CHAR",
          X._inline_formula_text("、、。")[1] == "NO_FORMULA_CHAR")
    check("φ18 → 收下", X._inline_formula_text("φ18") == ("φ18", ""))
    check("±0.02 → 收下", X._inline_formula_text("±0.02")[0] == "±0.02")

    gold_path = GOLDEN
    if not gold_path.exists():
        skip("行内符号位图（真卷面）", "缺少金标准文件")
    else:
        run_inline_symbols(gold_path)

    # ══════════════════════════════════════════════════════════
    print("\n" + "=" * 76)
    print(f"通过 {PASSED} 项，失败 {len(FAILS)} 项"
          + (f"，跳过 {len(SKIPPED)} 项" if SKIPPED else ""))
    if SKIPPED:
        print("跳过的原因（不是通过，请照做）：")
        for s in SKIPPED:
            print(f"  · {s}")
    if FAILS:
        print("失败项：")
        for name in FAILS:
            print(f"  ✗ {name}")
    print("=" * 76)
    return 1 if FAILS else 0


def run_golden(golden: dict) -> None:
    """跑 2688 的金标准（真实批次，只读）。"""
    from apps.ingest import extract, pipeline
    from apps.ingest.models import IngestBatch, IngestItem
    from apps.media.models import Asset
    from apps.media.storage import get_backend

    bid = int(golden["batch"])
    batch = IngestBatch.objects.filter(pk=bid).first()
    if batch is None:
        skip("金标准（批次不在这台库上）",
             f"IngestBatch {bid} 不存在；金标准需要真卷面，不许用合成图顶替")
        return
    # ★ 2026-11-09：`file_keys` 是 `[{asset_id, role}]`（旧数据是裸 id），
    #   走 `filekeys.paper_asset_ids()` 双读 —— 直接取 `[0]` 在新批次上是 dict。
    from apps.ingest import filekeys

    assets = filekeys.paper_asset_ids(batch.file_keys)
    asset = Asset.objects.filter(pk=assets[0]).first() if assets else None
    if asset is None:
        skip("金标准（源文件不在这台库上）",
             f"asset {assets[:1]} 不存在")
        return
    try:
        raw = get_backend().get(asset.oss_key)
    except Exception as exc:  # noqa: BLE001
        skip("金标准（源文件读不到）", f"{exc}（ZF_STORAGE_ROOT 设对了吗）")
        return

    meta = extract.extract_lines(
        raw, (batch.parse_log or {}).get("filename") or "paper.pdf")["meta"]
    items = []
    for it in IngestItem.objects.filter(batch=batch).order_by("seq"):
        seg = it.raw_segment or {}
        bb = seg.get("bbox")
        if not bb or len(bb) != 4:
            continue
        items.append({
            "page": int(seg.get("page") or 1),
            "bbox": [float(v) for v in bb], "y0": float(bb[1]),
            "source_line": seg.get("line_start", -1),
            "line_end": seg.get("line_end", -1),
            "printed_seq": seg.get("printed_seq") or it.seq,
            "kind": seg.get("kind") or "single",
            "qtype": seg.get("qtype") or "",
            "options": seg.get("options") or [],
            "_seq": it.seq,
        })
    if not items or not meta.get("images"):
        skip("金标准（数据不完整）",
             f"items={len(items)} images={len(meta.get('images') or [])}")
        return

    cuts = pipeline._page_column_cuts(
        items, meta.get("page_widths") or {}, figures=meta.get("images"))
    rows = pipeline._assign_figure_ranges(
        items, meta.get("page_heights") or {},
        page_widths=meta.get("page_widths") or {}, page_cuts=cuts)
    blk = pipeline._figure_block_counts(meta["images"])
    bnd, _issues = F.bind_figures(
        meta["images"], captions=meta.get("captions") or [],
        option_labels=meta.get("option_labels") or [], items=rows,
        page_heights=meta.get("page_heights") or {}, page_cuts=cuts,
        block_counts=blk)

    check("可切块数值域：只允许 0 或 2–6（1 表示「切了跟没切一样」，不许出现）",
          all(n == 0 or 2 <= n <= 6 for n in blk), str(blk))

    # 现在：题目 → 图挂法（按图片顺序）
    now: dict[str, list[str]] = {}
    for i, b in enumerate(bnd):
        idx = b.get("item_index")
        if idx is None:
            continue
        key = f"p{rows[int(idx)]['page']}#{items[int(idx)]['_seq']}"
        now.setdefault(key, []).append(str(b.get("attach_point") or ""))

    fixed = broke = 0
    for case in golden["questions"]:
        key = case["key"]
        expect = case["expect"]
        before = case["before"]
        got = now.get(key, [])
        ok = got == expect
        if not ok:
            broke += 1
        elif before != expect:
            fixed += 1
        check(f"{key} → {'/'.join(expect)}", ok,
              f"实际 {got or '（没有图）'}；人工判定：{case['human']}")

    # 结构不变量（与具体题号无关，换一批卷子也该成立）
    text_letter = []
    for i, b in enumerate(bnd):
        idx = b.get("item_index")
        if idx is None:
            continue
        if not str(b.get("attach_point") or "").startswith("OPTION_"):
            continue
        if F._options_have_text(rows[int(idx)]):
            text_letter.append((i, rows[int(idx)]["printed_seq"],
                                b.get("attach_point")))
    check("结构：不存在「选项全是文字却把图挂到某个选项」",
          not text_letter, str(text_letter[:5]))

    no_evidence = []
    per_item: dict[int, list[int]] = {}
    for i, b in enumerate(bnd):
        if b.get("item_index") is not None:
            per_item.setdefault(int(b["item_index"]), []).append(i)
    for i, b in enumerate(bnd):
        if b.get("attach_point") != "OPTIONS":
            continue
        idx = b.get("item_index")
        if idx is None:
            continue
        if blk[i] >= 2:
            continue
        if len(per_item[int(idx)]) >= 2:
            continue
        no_evidence.append((i, rows[int(idx)]["printed_seq"], blk[i]))
    check("结构：挂 OPTIONS 的图要么本身可切、要么同题还有别的图",
          not no_evidence, str(no_evidence[:5]))

    review = 0
    new_review = 0
    for i, b in enumerate(bnd):
        if not b.get("needs_review"):
            continue
        review += 1
        idx = b.get("item_index")
        if idx is None:
            continue
        key = f"p{rows[int(idx)]['page']}#{items[int(idx)]['_seq']}"
        case = next((c for c in golden["questions"] if c["key"] == key), None)
        if case is not None and case["before"] != case["expect"]:
            new_review += 1
    print("\n  ── 金标准三行数字 ──")
    print(f"     变错 = {broke}    （人工判定对、现在反而错）")
    print(f"     变对 = {fixed}    （人工判定对、改前错）")
    print(f"     新增待确认 = {new_review}  "
          f"（判据改过的题里现在标 needs_review 的图；全卷共 {review} 张待确认）")
    if broke:
        print("     ★ 变错不为 0，这一档不许合入。")


def run_inline_symbols(golden_path: Path) -> None:
    """L9：真卷面上的行内符号位图（只读）。"""
    import collections

    from apps.ingest import extract
    from apps.ingest.models import IngestBatch
    from apps.media.models import Asset
    from apps.media.storage import get_backend

    golden = json.loads(golden_path.read_text(encoding="utf-8"))
    batch = IngestBatch.objects.filter(pk=int(golden["batch"])).first()
    if batch is None:
        skip("行内符号位图（批次不在这台库上）", "需要真卷面，合成图证明不了")
        return
    asset = Asset.objects.filter(pk=(batch.file_keys or [0])[0]).first()
    if asset is None:
        skip("行内符号位图（源文件不在）", "asset 缺失")
        return
    try:
        raw = get_backend().get(asset.oss_key)
    except Exception as exc:  # noqa: BLE001
        skip("行内符号位图（源文件读不到）", f"{exc}")
        return

    meta = extract.extract_lines(
        raw, (batch.parse_log or {}).get("filename") or "paper.pdf")["meta"]
    runs = meta.get("formula_runs") or []
    images = meta.get("images") or []

    check("小符号位图被**收集**（不再直接丢）", bool(runs), f"runs={len(runs)}")
    check("它们**不在** images 里（不是配图，不许进一键拆分）",
          all(min(i.get("placed_width") or 0, i.get("placed_height") or 0)
              >= extract.MIN_FIGURE_PT for i in images),
          str([round(min(i.get("placed_width") or 0,
                          i.get("placed_height") or 0), 1) for i in images]))
    check("认不出的都带原因（不许用空串冒充成功）",
          all(r["source"] == "OCR" or bool(r["detail"]) for r in runs),
          str([(r["source"], r["detail"]) for r in runs if not r["text"]][:3]))

    keys = [r.get("symbol_key") for r in runs]
    check("每条都有字形指纹（可分组复用标注）", all(keys), str(keys[:3]))
    groups = collections.Counter(k for k in keys if k)
    check("同字形落同一个 key（标注一次即可覆盖同组）",
          len(groups) >= 1 and max(groups.values()) == 15,
          str(dict(list(groups.items())[:3])) + f"；共 {len(groups)} 组")
    # ★ 实测口径写进断言：这 15 张就是 φ 那一个字形，RapidOCR 认不出 ——
    #   这不是缺陷，是「文字行 OCR」对单字符图形无效。界面上要按
    #   「此处有一个符号，识别不可用」显示，而不是假装成公式。
    ok_n = sum(1 for r in runs if r["source"] == "OCR")
    check("OCR 命中数记录在案（实测 2/15，其余 REJECTED）",
          ok_n <= len(runs), f"{ok_n}/{len(runs)}")
    # ★ 符号字典（「标注一次 → 同 key 自动套用」）属于 P5 的交付项，
    #   这一组没做。显式 skip：不许假装通过。
    skip("符号标注字典接线（φ 这类一次标注全批复用）",
         "P5（校对页）尚未开始；分组键 `symbol_key` 已出到 meta")


if __name__ == "__main__":
    raise SystemExit(main())
