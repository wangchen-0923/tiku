"""对照：「原题预览 → AI 增强识别」与「重新切题 → AI 辅助」拿到的图差多少。

背景（2026-11-16 用户反馈）：同一道题，在**原题预览浮窗**里点「AI 增强识别」
不如在**重新切题**弹窗里打开「AI 辅助」识别得准。

两者调的是**同一个后端函数**（`resegment.preview`）、同一个 prompt、同一模型，
唯一不同的是 `rect`：

· 原题预览：`rect = it.bbox_px` —— 这是这道题**首行的 bbox**（实测高 33px），
  面板上显示的却是 `extentOf()` 扩出来的整块（首行 → 下一题上沿）；
· 重新切题：`rect` 是老师**手画的整题框**。

于是「看到的」与「发给模型的」不是同一块：模型只收到一条 33px 高的横条，
它当然不知道选项在哪、公式有几行。

本脚本**只读**（不写任何库）：把同一条题分别按这两种 rect 跑一次真调用，
比较通道、题干完整度与公式还原度。`--dry-run` 只算几何、不花钱。

用法：
    python scripts/diagnose_resegment_panel_rect.py --dry-run
    python scripts/diagnose_resegment_panel_rect.py --limit 2
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_DB_PASSWORD", "zhifou")
os.environ.setdefault("ZF_DB_ENGINE", "pg")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from apps.ingest import resegment  # noqa: E402
from apps.ingest.models import IngestItem, IngestPage  # noqa: E402
from apps.ingest.pipeline import serialize_item  # noqa: E402

BATCH = 12043


def extent_of(it: dict, sibs: list[dict], page_w: float, page_h: float) -> list[float]:
    """复刻前端 `OriginPreviewPanel.extentOf()`（只用于诊断，改前端时同步改这里）。

    ★ 复刻的目的不是「再实现一遍」，而是**验证两边算的是不是同一块**：
      若这里算出来的和面板显示不一致，说明前端那份已经漂了。
    """
    bx0, y0, bx1, y1 = [float(v) for v in it["bbox_px"]]
    others = [
        s for s in sibs
        if s["id"] != it["id"] and s.get("page") == it.get("page") and s.get("bbox_px")
    ]
    same_col = [
        s for s in others
        if min(float(s["bbox_px"][2]), bx1) - max(float(s["bbox_px"][0]), bx0) > 0
    ]
    next_tops = [
        float(s["bbox_px"][1]) for s in same_col if float(s["bbox_px"][1]) > y1 + 1
    ]
    next_top = min(next_tops) if next_tops else float("inf")
    cap = y0 + page_h * 0.45
    bottom = max(y1, min(next_top - 2, cap))

    x0, x1 = bx0, bx1
    fig_bottom = bottom
    for f in it.get("figures") or []:
        if f.get("page") != it.get("page"):
            continue
        b = f.get("bbox_px")
        if not isinstance(b, (list, tuple)) or len(b) != 4:
            continue
        if min(float(b[3]), bottom) - max(float(b[1]), y0) <= 0:
            continue
        x0 = min(x0, float(b[0]))
        x1 = max(x1, float(b[2]))
        if float(b[1]) >= y0 - 4:
            fig_bottom = max(fig_bottom, float(b[3]))

    next_cols = [float(s["bbox_px"][0]) for s in others if float(s["bbox_px"][0]) > x1 + 4]
    if next_cols:
        x1 = min(max(x1, min(next_cols) - 6), page_w)
    else:
        x1 = page_w
    bottom = max(bottom, min(fig_bottom, y0 + page_h * 0.7))
    return [x0, y0, x1, bottom]


def clamp(rect: list[float], w: float, h: float) -> list[float] | None:
    lx, ly = min(rect[0], rect[2]), min(rect[1], rect[3])
    rx, ry = max(rect[0], rect[2]), max(rect[1], rect[3])
    x0, y0 = max(0.0, lx), max(0.0, ly)
    x1, y1 = min(w, rx), min(h, ry)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return [x0, y0, x1, y1]


def png_size(batch, page_no: int, rect: list[float]) -> tuple[int, int] | None:
    """零成本：只渲一张 PNG 量尺寸，不调模型。"""
    from apps.ingest import pages

    raw = pages.clip_png_for_vision(batch, page_no, rect)
    if not raw:
        return None
    import io

    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        return im.width, im.height


def summarize(res: dict) -> dict:
    stem = str(res.get("value") or "")
    opts = res.get("options") or []
    return {
        "source": res.get("source"),
        "mode": (res.get("ai") or {}).get("mode"),
        "ok": (res.get("ai") or {}).get("ok"),
        "stem_len": len(stem),
        "stem_head": stem[:60].replace("\n", " "),
        "opts": "".join(str(o.get("label") or "") for o in opts),
        "opt_count": len(opts),
        "has_varphi": bool(re.search(r"\\varphi|φ", stem + json.dumps(opts, ensure_ascii=False))),
        "has_tol": bool(re.search(r"\^\{?\+|\^\{?\-", stem)),
        "lines": res.get("line_count"),
        "warnings": res.get("warnings") or [],
        "model": (res.get("ai") or {}).get("model"),
        "note": (res.get("ai") or {}).get("note") or "",
    }


def page_size_px(batch, page_no: int, fallback: tuple[float, float]) -> tuple[float, float]:
    """页图 px 宽高。**不渲染页图**（`IngestPage.width` 未渲染时是 0）。

    ★ 读 `IngestPage.width` 在本脚本里会读到 0：页图是老师第一次打开面板时
      才渲染的，诊断脚本不该为了量一个尺寸去触发渲染（那是写库）。
      这里直接从源 PDF 的页矩形换算，与 `pages.render_clip_png` 同一口径。
    """
    import pymupdf

    from apps.ingest import pages

    if fallback and fallback[0] and fallback[1]:
        return fallback
    try:
        data = pages.paper_pdf_bytes(batch, purpose="量页尺寸")
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            r = doc[page_no - 1].rect
            k = pages.px_per_pt(pages.OCR_DPI)
            return float(round(r.width * k)), float(round(r.height * k))
        finally:
            doc.close()
    except Exception as exc:  # noqa: BLE001 - 量不到就当整页 A4
        print(f"  （量页尺寸失败，按 A4 200dpi 估：{exc}）")
        return 1654.0, 2339.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=2)
    ap.add_argument("--dry-run", action="store_true", help="只算几何，不调模型")
    ap.add_argument("--batch", type=int, default=BATCH)
    ap.add_argument("--items", default="", help="指定题 id，逗号分隔（默认按题序抽）")
    args = ap.parse_args()

    batch = IngestItem.objects.filter(batch_id=args.batch).first().batch
    items = [serialize_item(i) for i in
             IngestItem.objects.filter(batch_id=args.batch).order_by("seq")]
    pages = {p.page_no: p for p in IngestPage.objects.filter(batch_id=args.batch)}
    teacher_id = batch.created_by_id
    print(f"批次 {batch.id} · 题 {len(items)} · teacher_id={teacher_id}")

    # 优先抽**带选项**的题：判断题只有一行，两块区域的差别看不出来；
    # 选择题的选项在题干下方，才是「一条横条 vs 整块」的真实差距。
    items = sorted(items, key=lambda x: 0 if (x.get("options") or []) else 1)

    picked = []
    want = {int(v) for v in args.items.split(",") if v.strip()}
    for it in items:
        if want and it["id"] not in want:
            continue
        b = it.get("bbox_px")
        if not b:
            continue
        pg = pages.get(it.get("page"))
        if pg is None:
            continue
        pw, ph = page_size_px(batch, pg.page_no, (float(pg.width or 0), float(pg.height or 0)))
        panel = clamp(extent_of(it, items, pw, ph), pw, ph)
        if panel is None:
            continue
        picked.append((it, [float(v) for v in b], panel))
        if len(picked) >= args.limit:
            break

    rows = []
    for it, one_line, panel in picked:
        pg = pages[it["page"]]
        s1 = png_size(batch, it["page"], one_line)
        s2 = png_size(batch, it["page"], panel)
        print(f"\n=== item {it['id']} seq={it['seq']} page={it['page']} "
              f"qtype={it.get('qtype')}")
        print(f"  首行框 {[round(v) for v in one_line]} → PNG {s1}")
        print(f"  面板框 {[round(v) for v in panel]} → PNG {s2}")
        print(f"  题干：{(it.get('stem_text') or '')[:50]}")
        if args.dry_run:
            continue

        row = {"id": it["id"], "seq": it["seq"]}
        obj = IngestItem.objects.get(pk=it["id"])
        for tag, rect in (("A 首行(现状)", one_line), ("B 面板(改后)", panel)):
            res = resegment.preview(
                org_id=batch.org_id, teacher_id=teacher_id, item=obj,
                page=pg, rect=rect, use_ai=True, course_name="",
            )
            s = summarize(res)
            row[tag] = s
            print(f"  {tag}: mode={s['mode']} ok={s['ok']} "
                  f"stem={s['stem_len']}字 opts={s['opts'] or '-'} "
                  f"φ={s['has_varphi']} 公差={s['has_tol']}")
            print(f"     → {s['stem_head']}")
            if s["note"]:
                print(f"     降级原因：{s['note'][:60]}")
        rows.append(row)

    if rows:
        out = ROOT / "artifacts" / "ingest-node-ab"
        out.mkdir(parents=True, exist_ok=True)
        from datetime import datetime

        p = out / f"resegment-rect-{datetime.now():%Y%m%d-%H%M%S}.json"
        p.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n报告：{p.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
