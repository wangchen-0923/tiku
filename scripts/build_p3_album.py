# -*- coding: utf-8 -*-
"""P3 单段知识卡截图 → 画廊 + 长图（交付用）。"""
from __future__ import annotations

import html
import os
import shutil
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
A3 = ROOT / "artifacts" / "p3_single_segment"
OUT = ROOT / "artifacts" / "p3_album"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (A3 / "01-entry-list.png", "① 知识卡列表", "4 条卡：类型 / v1 / 正文两行 / 依据块数",
     "归属、来源、被几题引用都在同一行；操作分「编辑 / 版本与引用 / 归档 / 删除」，"
     "不可改时按钮置灰并给出原因。"),
    (A3 / "02-editor-content-vs-source.png", "② 单段正文 + 依据原文", "左右并排：左写正文，右看教材原文",
     "正文只有一段（六段表单已删）；右侧逐块给出文档名、序号、标题路径与原文，"
     "写卡时不用来回切页面找依据。"),
    (A3 / "03-block-picker.png", "③ 选依据块", "候选池 14 块，按标题/正文可筛",
     "块池来自该知识点下未删资料的原文块；已切块标记的也会提示。勾选即进右栏对照，**保存才落库**。"),
    (A3 / "04-two-blocks.png", "④ 两块对照", "同一条卡挂 2 块，逐块可读全文",
     "一条知识卡可以有多块依据（多本教材/多处原文）；这是「多块对照」的实际形态。"),
    (A3 / "05-version-trace.png", "⑤ 版本与引用", "v1 快照 / 被几题引用 / 引用明细",
     "编辑只生成新版本，已引用旧版本的题目依据不漂移；历史题没有引用记录时如实写「未记录」，不补造。"),
    (A3 / "06-knowledge-page-entry-editor.png", "⑥ 知识体系页同一套", "两页共用一个编辑器",
     "「知识体系」与「知识体系管理」原来各有一套（判据不同、一个有依据块一个没有），"
     "现在只有 `KnowledgeEntryEditor`。"),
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
    <title>P3 · 单段知识卡真机截图画廊</title>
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
    <header><h1>P3 · 单段知识卡真机截图画廊</h1>
    <p>单段正文 + 多块对照 · 六段表单下线 · 两套编辑器合并为一套</p></header>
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
    long.save(OUT / "p3_fullflow.png")
    print("OK", OUT, long.size)


if __name__ == "__main__":
    main()
