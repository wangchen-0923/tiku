# -*- coding: utf-8 -*-
"""P4 资料 → AI 拆解 → 确认入库 · 截图 → HTML 画廊 + 全流程长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
"""
from __future__ import annotations

import html
import os
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = Path(os.environ.get("OUT")) if os.environ.get("OUT") else ROOT / "artifacts" / "p4_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-doc-before-parse.png", "① 资料待解析", "3 个原文块 + 1 个知识点，入库 0 条",
     "上传后资料处于 EXTRACTED：原文块可读、知识点已挂、入库条目为 0。"
     "「AI 拆解」按钮是本轮新增入口——P3 之前这里只能看块，走不到知识卡。"),
    ("02-parse-drawer.png", "② AI 拆解候选", "3 块拆出 4 条，逐条带块定位与知识点",
     "抽屉明写「只产出候选、不自动入库」。每条候选显示候选序号、来源块 seq、"
     "heading_path、置信度与建议知识点；正文可直接改，提交按候选序号幂等。"),
    ("03-parse-edited.png", "③ 候选可编辑", "老师改过的正文会原样入库",
     "第一条正文被追加「（老师已核对）」。候选不是只读预览——老师确认后的文字"
     "才是入库内容，避免把模型改写直接当教材原句。"),
    ("04-after-commit.png", "④ 确认入库", "4 条知识卡入库并绑定 4 个原文块",
     "状态变为「解析：已完成 · 提交进度：4 条已入库（1 次提交）」，入库条目 4。"
     "后端同时写 4 条 KnowledgeEntryBlockRef，证据池 collect 从此能取到原文块。"),
]


def main() -> None:
    imgs = []
    for fn, tag, title, desc in SHOTS:
        p = OUT / fn
        if not p.exists():
            raise FileNotFoundError(p)
        im = Image.open(p).convert("RGB")
        imgs.append((fn, tag, title, desc, im))

    cards = []
    for fn, tag, title, desc, im in imgs:
        w = min(880, im.width)
        h = int(im.height * w / im.width)
        thumb = im.resize((w, h), Image.LANCZOS)
        cards.append(f"""
        <section class="shot">
          <h2>{html.escape(tag)} · {html.escape(title)}</h2>
          <p class="fact">{html.escape(desc)}</p>
          <img src="{html.escape(fn)}" alt="{html.escape(title)}" />
        </section>""")

    doc = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <title>P4 资料到知识卡 · 真机截图画廊</title>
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
    <header><h1>P4 资料到知识卡 · 真机截图画廊</h1>
    <p>上传抽取 → AI 拆解候选 → 老师确认 → 入库并绑定原文块</p></header>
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
    total_h = sum(b.height for b in blocks)
    long = Image.new("RGB", (cw, total_h), "#f5f7fa")
    y = 0
    for b in blocks:
        long.paste(b, (0, y)); y += b.height
    long.save(OUT / "p4_fullflow.png")
    print("OK index.html + p4_fullflow.png", long.size)


if __name__ == "__main__":
    main()
