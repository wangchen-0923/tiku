# -*- coding: utf-8 -*-
"""引用契约（去掉 section）截图 → 画廊 + 长图（交付用）。"""
from __future__ import annotations

import html
import os
import shutil
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
A3 = ROOT / "artifacts" / "citation_no_section"
OUT = ROOT / "artifacts" / "citation_album"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (A3 / "01-question-evidence.png", "① 题目依据区：只认版本", "每条证据：引文 + 块号 + 页码 + 上下文",
     "此前每条还会标「解释 / 定义」这类段标签。单段化后段恒为 EXPLANATION，"
     "标签不再提供任何信息；现在直接给「条目 #6 · v1 · 块 #1 · 第 1 页」，"
     "老师核对的是引文与原文，不是段名。"),
    (A3 / "02-entry-references.png", "② 知识卡：引用追溯只到版本", "题 #22018 · 引用 v1",
     "引用真正需要锁的是「哪一版」（版本不可变，老题依据不漂移）；"
     "段的定位精度已随单段正文消失。数据侧两列已删，旧调用传 section 会直接报错。"),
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
    <title>引用契约 · 去掉 section 真机截图画廊</title>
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
    <header><h1>引用契约 · 去掉 section 真机截图画廊</h1>
    <p>引用只锁版本 · 段定位下线 · 依据区与追溯都不再出现段标签</p></header>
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
    long.save(OUT / "citation_fullflow.png")
    print("OK", OUT, long.size)


if __name__ == "__main__":
    main()
