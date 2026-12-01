# -*- coding: utf-8 -*-
"""待匹配知识卡流程截图 → 画廊 + 长图（交付用）。"""
from __future__ import annotations

import html
import os
import shutil
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
A3 = ROOT / "artifacts" / "pending_match"
OUT = ROOT / "artifacts" / "pending_match_album"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (A3 / "01-pending-badge.png", "① 待匹配是一个可见的入口", "头部常驻「待匹配知识卡 N」",
     "没挂点的卡不再阻塞入库，但也不能悄悄消失：数量挂在页头，点进去就能处理。"
     "以前没有合适知识点就入不了库，老师只能把资料存到别处。"),
    (A3 / "02-pending-drawer.png", "② 待匹配列表给建议", "基孔制配合(90) / 基轴制配合(90) / 配合制的选用(83)",
     "候选由「标题 + 正文首句」与课程内知识点名做确定性匹配，可复现、零模型成本。"
     "分数并列时会一起列出（90 对 90），不硬选一个——这正是自动匹配不介入的情形。"),
    (A3 / "03-match-confirm.png", "③ 点建议即挂，但要确认", "确认后写关联，不改正文",
     "挂点走独立写入口：不产版本（版本记内容），已锁版本的老题依据不受影响；"
     "跨课程会被拒绝并点名冲突课程。"),
    (A3 / "04-after-match.png", "④ 挂完即解除", "提示「已挂上，待匹配解除」，计数归零",
     "挂上后这张卡立刻进入出题检索；没挂的继续留在待匹配，等下一个知识点。"),
]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    items = []
    for src, tag, title, desc in SHOTS:
        if not src.exists():
            raise FileNotFoundError(src)
        dst = OUT / src.name
        shutil.copyfile(src, dst)
        items.append((src.name, tag, title, desc, Image.open(src).convert("RGB")))

    cards = []
    for fn, tag, title, desc, _im in items:
        cards.append(f"""
        <section class="shot">
          <h2>{html.escape(tag)} · {html.escape(title)}</h2>
          <p class="fact">{html.escape(desc)}</p>
          <img src="{html.escape(fn)}" alt="{html.escape(title)}" />
        </section>""")

    doc = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <title>待匹配知识卡 · 真机截图画廊</title>
    <style>
      body{margin:0;background:#f5f7fa;color:#1f2937;font-family:"Microsoft YaHei",sans-serif}
      header{padding:28px 40px;background:#fff;border-bottom:1px solid #e5e7eb}
      h1{margin:0;font-size:24px}
      header p{margin:8px 0 0;color:#6b7280;font-size:14px}
      main{max-width:960px;margin:0 auto;padding:24px 20px 60px}
      .shot{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:20px;margin-bottom:22px}
      h2{font-size:17px;margin:0 0 6px}
      .fact{color:#374151;font-size:14px;line-height:1.7;margin:0 0 14px}
      img{width:100%;border:1px solid #e5e7eb;border-radius:6px;display:block}
    </style></head><body>
    <header><h1>待匹配知识卡 · 真机截图画廊</h1>
    <p>没挂点也能入库 · 自动/手动匹配 · AI 体检与校准备注并入拆解</p></header>
    <main>""" + "".join(cards) + "</main></body></html>"
    (OUT / "index.html").write_text(doc, encoding="utf-8")

    cw, pad = 980, 24
    blocks = []
    font_b = ImageFont.truetype(FONT_BOLD, 22)
    font_r = ImageFont.truetype(FONT_REG, 15)
    for _fn, tag, title, desc, im in items:
        iw = cw - 2 * pad
        ih = int(im.height * iw / im.width)
        lines = textwrap.wrap(desc, 54)[:4]
        text_h = 20 * len(lines)
        block_h = 70 + text_h + ih + pad
        canvas = Image.new("RGB", (cw, block_h), "#ffffff")
        d = ImageDraw.Draw(canvas)
        d.text((pad, 12), f"{tag} · {title}", fill="#111827", font=font_b)
        for i, line in enumerate(lines):
            d.text((pad, 42 + 20 * i), line, fill="#4b5563", font=font_r)
        canvas.paste(im.resize((iw, ih), Image.LANCZOS), (pad, 70 + text_h))
        blocks.append(canvas)
    long = Image.new("RGB", (cw, sum(b.height for b in blocks)), "#f5f7fa")
    y = 0
    for b in blocks:
        long.paste(b, (0, y)); y += b.height
    long.save(OUT / "pending_match_fullflow.png")
    print("OK", OUT, long.size)


if __name__ == "__main__":
    main()
