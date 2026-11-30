"""验收：第八轮 · 选项图组「能切的自动切好挂上，不能切的列待确认」。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \
    ZF_CACHE=locmem <py3.12> scripts/verify_ingest_auto_split_order.py

**这一轮改了什么**
  切题阶段对「选项图组」的自动拆分，原来**要求每个块都配上字母**才拆
  （`_maybe_auto_split` 的 `NOT_READY_NO_LABEL` 一律退回「原图 + 待确认」）。
  实测批次 6039：8 张选项拼图空白带切出 4 块、块块整齐，但 OCR **一个字母
  都没识出来** → 8 张全要老师手点「一键分割」。

  现在补一条窄路：字母没认全时，若**块数等于选项数**且**块排成一个填满的
  网格**，就按阅读顺序（行优先）补 A/B/C…，直接拆、直接挂；否则仍退回
  原图 + 待确认（并写明原因）。

  依据：四个格子填满一行/一宫时，「阅读顺序 = 卷面顺序」没有第二种排法。

**判据**（每条都能单独失败）
  G01 `_grid_read_order`：一横排通过、2×2 通过、单列通过
  G02 缺一格 → None（「缺 B 的拼图」在网格上就是空一格）
  G03 行内横向重叠 → None（块互相咬）
  G04 面积悬殊（碎片混进来）→ None
  G05 超过 4 块 → None（中职卷选项到 D）
  O01 一横排 4 块 + **无字母** → 4 张 OPTION_A~D，且 `needs_review=False`
  O02 2×2 无字母 → OPTION_A 在左上、OPTION_D 在右下（顺序不能错位）
  O03 单列 4 块无字母 → 从上到下 A~D
  O04 部分字母且与顺序一致（第 1 块 A、第 3 块 C）→ 补齐，`LETTER_POSITION`
  O05 部分字母但与顺序**矛盾**（底部两块是 A/B）→ 不拆、原图 + 待确认 + 原因
  O06 6 块 → 不拆（块数 ≠ 选项数）
  O07 3 块 + 3 个选项壳 → 拆出 A/B/C（块数按**题目**算，不写死 4）
  O08 拆出来的四张都带 `auto_splits` 撤销记录、`split_rect`、`asset_id`
  O09 置信度分档：认出来的 0.9 > 按顺序 0.8 > 等分 0.7（不许写平）
  C01 `_option_slot_count`：空壳选择题→4 / 3 壳→3 / 判断题→0
  F01 前端：标签在 `LAYOUT_ORDER` 时改文案（「按顺序」），类型里有该字段

★ 所有写操作都在 `transaction.atomic()` + 必定回滚里；不调真模型、不读活库行。
★ 不写 `check(True)`：没有前提的用例显式 skip 并写原因。
"""

from __future__ import annotations

import io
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

from apps.ingest import pipeline as PL  # noqa: E402

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════
#  造图：N 格拼图（格间留白，就是「空白带」）

CELL_W, CELL_H, GAP = 200, 160, 40


def montage_png(cols: int, rows: int, *, widths: list[int] | None = None,
                heights: list[int] | None = None) -> bytes:
    """画一张 N 格拼图。`widths` 按**列**给、`heights` 按**行**给（造碎片用）。"""
    from PIL import Image, ImageDraw

    ws = widths or [CELL_W] * cols
    hs = heights or [CELL_H] * rows
    width = sum(ws) + (cols - 1) * GAP
    height = sum(hs) + (rows - 1) * GAP
    im = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(im)
    y = 0
    for r in range(rows):
        x = 0
        for c in range(cols):
            d.rectangle([x, y, x + ws[c], y + hs[r]], outline=(0, 0, 0), width=4)
            d.line([x, y, x + ws[c], y + hs[r]], fill=(0, 0, 0), width=3)
            x += ws[c] + GAP
        y += hs[r] + GAP
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def split_one(png: bytes, *, item: dict, block_count: int = 4,
              letters: list[dict] | None = None, group: int = 0):
    """把 `_maybe_auto_split` 跑在合成图上。bbox 与图像素 1:1（同既有脚本）。"""
    from PIL import Image

    im = Image.open(io.BytesIO(png))
    img = {"xref": 1, "page": 1, "data": png, "bbox": [0, 0, im.width, im.height],
           "width": im.width, "height": im.height, "ext": "png"}
    it = dict(item)
    row = {"asset_id": 900001, "page": 1, "bbox": [0, 0, im.width, im.height],
           "attach_point": "OPTIONS", "binding_method": "OPTION_EMPTY_TEXT",
           "binding_confidence": 0.9, "needs_review": True,
           "attach_debug": {}, "manual": False}
    rows = PL._maybe_auto_split(  # noqa: SLF001
        org_id=ORG_ID, user=USER, item=it, meta={"option_labels": letters or []},
        img=img, binding={"attach_point": "OPTIONS",
                          "method": "OPTION_EMPTY_TEXT", "confidence": 0.9,
                          "debug": {"option_group_size": group}},
        block_count=block_count, row=row,
    )
    return rows, it


def rects_of(png: bytes) -> list[list[float]]:
    from PIL import Image

    from apps.ingest.pages import split_blocks

    return split_blocks(Image.open(io.BytesIO(png)))


CHOICE = {"qtype": "SINGLE_CHOICE", "options": [], "kind": "single"}
BLANK3 = {"qtype": "SINGLE_CHOICE", "kind": "single",
          "options": [{"label": "A", "content_text": ""},
                      {"label": "B", "content_text": ""},
                      {"label": "C", "content_text": ""}]}


# ══════════════════════════════════════════════════════════════
#  G · 纯函数：网格判据

def part_grid() -> None:
    print("\n【G · 网格判据（纯函数）】")
    g = PL._grid_read_order  # noqa: SLF001
    row4 = [[0, 0, 200, 160], [240, 0, 440, 160],
            [480, 0, 680, 160], [720, 0, 920, 160]]
    check("G01 一横排 4 块 → 0,1,2,3", g(row4) == [0, 1, 2, 3], str(g(row4)))

    # 2×2：故意打乱输入顺序，输出必须是「左上/右上/左下/右下」
    grid = [[0, 0, 200, 160], [240, 0, 440, 160],
            [0, 200, 200, 360], [240, 200, 440, 360]]
    shuffled = [grid[3], grid[0], grid[2], grid[1]]
    got = g(shuffled)
    check("G01 2×2 打乱输入 → 行优先（左上先）",
          got == [1, 3, 2, 0], f"输入序 [BR,TL,BL,TR] → {got}")

    col4 = [[0, 0, 200, 160], [0, 200, 200, 360],
            [0, 400, 200, 560], [0, 600, 200, 760]]
    check("G01 单列 4 块 → 从上到下", g(col4) == [0, 1, 2, 3], str(g(col4)))

    # G02 缺一格：3 块（2×2 的右下空着）
    hole = [[0, 0, 200, 160], [240, 0, 440, 160], [0, 200, 200, 360]]
    check("G02 缺一格（3 块）→ None", g(hole) is None, str(g(hole)))

    # G03 行内横向重叠：两块咬着
    bite = [[0, 0, 240, 160], [200, 0, 440, 160],
            [0, 200, 200, 360], [240, 200, 440, 360]]
    check("G03 行内横向重叠 → None", g(bite) is None, str(g(bite)))

    # G04 面积悬殊：第 4 块是 20px 宽的碎片（面积比 10，真实反例见下）
    sliver = [[0, 0, 200, 160], [240, 0, 440, 160],
              [480, 0, 680, 160], [720, 0, 740, 160]]
    check("G04 面积差一个量级（碎片）→ None", g(sliver) is None, str(g(sliver)))

    # ★ 阈值有实测依据（2026-11-06 批次 6039 / 4392 第 19 题）：
    #   该自动拆的 9 张，块面积比 1.00–1.29；必须拒的第 19 题是 23.14。
    #   6.0 落在「明显同档」与「差一个量级」之间，不是拍的。
    real_ok = [[0, 0, 200, 160], [240, 0, 458, 160],
               [495, 0, 695, 160], [735, 0, 935, 160]]   # 1.29 倍
    check("G04 实测上界（1.29 倍）仍判为满格", g(real_ok) == [0, 1, 2, 3],
          str(g(real_ok)))

    # G05 超过 4 块
    row6 = [[i * 240, 0, i * 240 + 200, 160] for i in range(6)]
    check("G05 6 块 → None（选项只到 D）", g(row6) is None, str(g(row6)))


# ══════════════════════════════════════════════════════════════
#  O · 端到端：合成拼图喂 `_maybe_auto_split`

def part_split() -> None:
    print("\n【O · 无字母时按阅读顺序自动拆】")

    png = montage_png(4, 1)
    check("造数：一横排切出 4 块", len(rects_of(png)) == 4,
          f"实际 {len(rects_of(png))}")
    rows, item = split_one(png, item=CHOICE)
    check("O01 4 块无字母 → 拆出 4 张", len(rows) == 4, f"实际 {len(rows)}")
    pts = sorted(str(r.get("attach_point")) for r in rows)
    check("O01 挂 OPTION_A~D",
          pts == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"], str(pts))
    check("O01 不再要老师确认（needs_review 全 False）",
          all(r.get("needs_review") is False for r in rows),
          str([r.get("needs_review") for r in rows]))
    check("O01 字母来源记 `LAYOUT_ORDER`",
          all((r.get("attach_debug") or {}).get("letter_source") == "LAYOUT_ORDER"
              for r in rows),
          str([(r.get("attach_debug") or {}).get("letter_source") for r in rows]))
    check("O01 置信度 0.8（低于「认出来的」0.9）",
          all(abs(float(r.get("binding_confidence") or 0) - 0.8) < 1e-9
              for r in rows),
          str([r.get("binding_confidence") for r in rows]))
    check("O01 原图不在其中（C2 仍成立）",
          len({r.get("asset_id") for r in rows}) == 4
          and all(r.get("source_figure_asset_id") == 900001 for r in rows),
          "4 个新 asset + source 指回原图")

    # O02 2×2：顺序必须是左上/右上/左下/右下
    png2 = montage_png(2, 2)
    check("造数：2×2 切出 4 块", len(rects_of(png2)) == 4,
          f"实际 {len(rects_of(png2))}")
    rows, _ = split_one(png2, item=CHOICE)
    by_pt = {r.get("attach_point"): r.get("split_rect") for r in rows}
    a = by_pt.get("OPTION_A") or []
    d = by_pt.get("OPTION_D") or []
    b = by_pt.get("OPTION_B") or []
    c = by_pt.get("OPTION_C") or []
    check("O02 2×2 → A 左上（x 最小、y 最小）",
          len(rows) == 4 and a[0] < b[0] and a[1] < c[1],
          f"A={a} B={b} C={c} D={d}")
    check("O02 2×2 → D 右下（x 最大、y 最大）",
          len(rows) == 4 and d[0] > c[0] and d[1] > b[1], f"D={d}")
    check("O02 四块互不重复",
          len({tuple(r.get("split_rect") or []) for r in rows}) == 4, "")

    # O03 单列：从上到下
    png3 = montage_png(1, 4)
    rows, _ = split_one(png3, item=CHOICE)
    ys = [(r.get("attach_point"), (r.get("split_rect") or [0, 0])[1]) for r in rows]
    ok = (len(rows) == 4
          and [p for p, _y in sorted(ys, key=lambda kv: kv[1])]
          == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"])
    check("O03 单列 4 块 → 从上到下 A~D", ok, str(ys))

    # O04 部分字母且与顺序一致 → 补齐
    r4 = rects_of(png)
    letters = [
        {"page": 1, "text": "A",
         "bbox": [r4[0][0] + 80, r4[0][3] + 6, r4[0][0] + 96, r4[0][3] + 26]},
        {"page": 1, "text": "C",
         "bbox": [r4[2][0] + 80, r4[2][3] + 6, r4[2][0] + 96, r4[2][3] + 26]},
    ]
    rows, _ = split_one(png, item=CHOICE, letters=letters)
    src = {(r.get("attach_debug") or {}).get("letter_source") for r in rows}
    check("O04 认出一半字母（A、C）→ 仍拆出 4 张", len(rows) == 4,
          f"实际 {len(rows)}")
    check("O04 字母来源记 `LETTER_POSITION`", src == {"LETTER_POSITION"}, str(src))
    check("O04 置信度 0.85（比纯顺序高、比全认出低）",
          all(abs(float(r.get("binding_confidence") or 0) - 0.85) < 1e-9
              for r in rows),
          str([r.get("binding_confidence") for r in rows]))
    check("O04 补出来的 B/D 用的是空位（不是覆盖已认出的）",
          sorted(str(r.get("attach_point")) for r in rows)
          == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"], "")

    # O05 部分字母与顺序矛盾 → 必须不拆（守住既有 S05 的意图）
    r2 = rects_of(png2)
    bad = [
        {"page": 1, "text": "A",
         "bbox": [r2[2][0] + 80, r2[2][3] + 6, r2[2][0] + 96, r2[2][3] + 26]},
        {"page": 1, "text": "B",
         "bbox": [r2[3][0] + 80, r2[3][3] + 6, r2[3][0] + 96, r2[3][3] + 26]},
    ]
    rows, _ = split_one(png2, item=CHOICE, letters=bad)
    dbg = (rows[0].get("attach_debug") or {}) if rows else {}
    check("O05 字母与阅读顺序矛盾 → 不拆（保持原图 1 张）", len(rows) == 1,
          f"实际 {len(rows)}")
    check("O05 标 `needs_review`",
          bool(rows[0].get("needs_review")) if rows else False, "")
    check("O05 写明原因（含「矛盾」），不许只说「待确认」",
          "矛盾" in str(dbg.get("auto_split_reason") or ""),
          str(dbg.get("auto_split_reason")))

    # O06 6 块 → 块数 ≠ 选项数
    png6 = montage_png(6, 1)
    check("造数：一横排 6 块可切", len(rects_of(png6)) == 6,
          f"实际 {len(rects_of(png6))}")
    rows, _ = split_one(png6, item=CHOICE, block_count=6)
    check("O06 6 块 vs 4 个选项 → 不拆", len(rows) == 1, f"实际 {len(rows)}")
    check("O06 原因写的是「块数 ≠ 选项数」",
          "块数" in str((rows[0].get("attach_debug") or {})
                        .get("auto_split_reason") or ""),
          str((rows[0].get("attach_debug") or {}).get("auto_split_reason")))

    # O07 3 块 + 3 个选项壳 → 拆 A/B/C（块数按题目算）
    png3c = montage_png(3, 1)
    rows, _ = split_one(png3c, item=BLANK3, block_count=3)
    pts = sorted(str(r.get("attach_point")) for r in rows)
    check("O07 3 块 + 3 个选项 → 拆出 A/B/C（不写死 4）",
          pts == ["OPTION_A", "OPTION_B", "OPTION_C"], str(pts))

    # O08 可撤销 + 可回放
    rows, item = split_one(png, item=CHOICE)
    recs = item.get("auto_splits") or []
    check("O08 题上留了 1 条 `auto_splits` 撤销记录", len(recs) == 1,
          f"实际 {len(recs)}")
    blocks = (recs[0].get("blocks") or []) if recs else []
    check("O08 撤销记录带 4 个块（asset + attach_point + rect）",
          len(blocks) == 4
          and all({"asset_id", "attach_point", "rect"} <= set(b) for b in blocks),
          f"{len(blocks)} 块")
    check("O08 每张都带 `split_rect`（图内 px，4 个数）",
          all(len(r.get("split_rect") or []) == 4 for r in rows), "")
    check("O08 每张都带 `source_figure_ref`",
          all(str(r.get("source_figure_ref") or "").startswith("asset:")
              for r in rows),
          str([r.get("source_figure_ref") for r in rows][:1]))

    # O09 置信度分档：不许写平
    conf = PL._SPLIT_CONFIDENCE  # noqa: SLF001
    check("O09 置信度分档：LETTER > LAYOUT_ORDER > EVEN_ORDER",
          conf["LETTER"] > conf["LAYOUT_ORDER"] > conf["EVEN_ORDER"],
          f"{conf}")

    # O10 一题两张可切拼图 → 谁敢拆谁就是错的（会出两份 OPTION_A~D）
    rows, _ = split_one(png, item=CHOICE, group=2)
    dbg = (rows[0].get("attach_debug") or {}) if rows else {}
    check("O10 本题有 2 张可切拼图 → 不拆", len(rows) == 1, f"实际 {len(rows)}")
    check("O10 状态码是 SKIPPED_SIBLING_MONTAGE",
          dbg.get("auto_split") == "SKIPPED_SIBLING_MONTAGE", str(dbg.get("auto_split")))
    check("O10 原因写清「哪张对应选项无从判断」",
          "哪张" in str(dbg.get("auto_split_reason") or ""),
          str(dbg.get("auto_split_reason")))

    # O11 本题已有 OPTION_*（老师手工拆过 / 多张单图按横向顺序挂的）→ 不再插第二组
    busy = dict(CHOICE)
    busy["figures"] = [{"asset_id": 1, "attach_point": "OPTION_A"}]
    rows, _ = split_one(png, item=busy)
    dbg = (rows[0].get("attach_debug") or {}) if rows else {}
    check("O11 已有 OPTION_* → 不再拆第二组", len(rows) == 1, f"实际 {len(rows)}")
    check("O11 状态码是 SKIPPED_SIBLING_OPTIONS",
          dbg.get("auto_split") == "SKIPPED_SIBLING_OPTIONS",
          str(dbg.get("auto_split")))


# ══════════════════════════════════════════════════════════════
#  C · 选项槽位数

def part_slots() -> None:
    print("\n【C · `_option_slot_count`】")
    f = PL._option_slot_count  # noqa: SLF001
    check("C01 选择题 + 选项壳为空列表 → 4", f(CHOICE) == 4, str(f(CHOICE)))
    check("C01 选择题 + 3 个壳 → 3", f(BLANK3) == 3, str(f(BLANK3)))
    check("C01 判断题 → 0（等分/顺序都不适用）",
          f({"qtype": "TRUE_FALSE", "options": []}) == 0,
          str(f({"qtype": "TRUE_FALSE", "options": []})))
    check("C01 有 4 个壳 → 4（不按题型猜）",
          f({"qtype": "SINGLE_CHOICE",
             "options": [{"content_text": ""}] * 4}) == 4, "")


# ══════════════════════════════════════════════════════════════
#  F · 前端（静态判据）

def part_frontend() -> None:
    print("\n【F · 前端】")
    vue = read("web/src/views/ImportView.vue")
    check("F01 标签在 `LAYOUT_ORDER` 时改文案（不新增第 4 个标签）",
          "'LAYOUT_ORDER'" in vue and "自动拆分（按顺序）" in vue,
          "标签文案按来源分档")
    check("F01 只保留一个「自动拆分」标签节点（不叠两个）",
          vue.count(">自动拆分<") == 0, "没有写死的旧单行标签")
    api = read("web/src/api/ingest.ts")
    check("F02 类型里有 `letter_source` 与 `auto_split_reason`",
          "letter_source?: string" in api and "auto_split_reason?: string" in api,
          "")
    pipe = read("server/apps/ingest/pipeline.py")
    check("F03 后端确实写 `letter_source`（不是只在前端读）",
          '"letter_source": letter_source' in pipe, "")

    # F04–F06：补跑脚本的三条自我限制（改坏了会让「补跑」变成批量误伤）
    bf = read("scripts/backfill_option_split.py")
    check("F04 补跑必须显式 --batch（不支持扫全库找候选）",
          'required=True, help="批次 id（必填）"' in bf, "")
    check("F05 只碰「一个字母都没认出」的图（labelled == 0）",
          'int(dbg.get("auto_split_labelled") or 0) != 0' in bf, "")
    check("F06 dry-run 用假上传挡副作用（跑前跑后 Asset.max(id) 不变）",
          "def _no_side_effects" in bf
          and "MediaService.upload_directly = staticmethod(_fake_upload)" in bf, "")


def main() -> int:
    print("=" * 64)
    print("第八轮验收 · 选项图组自动切好挂上 / 切不了的待确认")
    print("=" * 64)
    part_grid()
    print("-" * 64)
    part_slots()
    print("-" * 64)
    part_split()
    print("-" * 64)
    part_frontend()
    print("=" * 64)
    ok = sum(1 for _n, o, _d in _results if o)
    bad = len(_results) - ok
    print(f"PASS {ok} / FAIL {bad}")
    for n, o, d in _results:
        if not o:
            print(f"  ✗ {n}  → {d}")
    return 0 if bad == 0 else 1


# ★ 造数：机构与用户从活库取（只读），所有写入都在必定回滚的事务里。
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import transaction  # noqa: E402

from apps.org.models import Org  # noqa: E402

ORG_ID = None
USER = None
if __name__ == "__main__":
    org = Org.objects.order_by("id").first()
    USER = get_user_model().objects.order_by("id").first()
    if org is None or USER is None:
        print("FAIL 环境里没有机构或用户，无法造数（不是 skip —— 跑不起来要看见）")
        sys.exit(1)
    ORG_ID = org.id
    with transaction.atomic():
        try:
            rc = main()
        finally:
            transaction.set_rollback(True)   # ★ 上传的 asset 行一定回滚
    sys.exit(rc)
