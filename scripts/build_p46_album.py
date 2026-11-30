# -*- coding: utf-8 -*-
"""P4.6 标题匹配 · 截图 → HTML 画廊 + 全流程长图。"""
from __future__ import annotations

import html
import os
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = Path(os.environ.get("OUT")) if os.environ.get("OUT") else ROOT / "artifacts" / "p46_node_match"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-candidates-with-nodes.png", "① 候选全部带知识点", "79 条候选，79 条都有知识点",
     "同一份资料（14 块、只挂 1 个知识点）改前只有前 2 条带知识点，其余 78 条全空。"
     "现在首屏 20 条每条的「知识点」框里都已选中，来源是「整门课程的标题预筛 + 模型确认」。"),
    ("02-all-candidates.png", "② 顶部口径可见", "共 14 块 · 1 批 / 拆出 79 条 / 3 条按标题补挂",
     "「3 条按标题补挂」是模型没给建议、由标题确定性补上的条数——"
     "这类候选带「标题匹配」黄标与「请核对」提示，不会被当成模型判断。"),
    ("03-tail-candidates.png", "③ 末尾同样有依据", "#79 附录块挂上间隙/过盈配合两个点",
     "滚到列表末尾仍是带知识点的候选；模型确实给不出建议的少数条目会明确显示"
     "「模型未给出可用的知识点建议，入库前请老师补选」，而不是静默空着。"),
]


def main() -> None:
    imgs = []
    for fn, tag, title, desc in SHOTS:
        p = OUT / fn
        if not p.exists():
            raise FileNotFoundError(p)
        imgs.append((fn, tag, title, desc, Image.open(p).convert("RGB")))

    cards = []
    for fn, tag, title, desc, im in imgs:
        cards.append(f"""
        <section class="shot">
          <h2>{html.escape(tag)} · {html.escape(title)}</h2>
          <p class="fact">{html.escape(desc)}</p>
          <img src="{html.escape(fn)}" alt="{html.escape(title)}" />
        </section>""")

    doc = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <title>P4.6 标题匹配 · 真机截图画廊</title>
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
    <header><h1>P4.6 标题匹配 · 真机截图画廊</h1>
    <p>14 块 / 只挂 1 个知识点：改前 2 条带点，改后 79 条全带点</p></header>
    <main>""" + "".join(cards) + "</main></body></html>"
    (OUT / "index.html").write_text(doc, encoding="utf-8")

    cw, pad = 980, 24
    blocks = []
    font_b = ImageFont.truetype(FONT_BOLD, 22)
    font_r = ImageFont.truetype(FONT_REG, 15)
    for fn, tag, title, desc, im in imgs:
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
    long.save(OUT / "p46_fullflow.png")
    print("OK index.html + p46_fullflow.png", long.size)


if __name__ == "__main__":
    main()
