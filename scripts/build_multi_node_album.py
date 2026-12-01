# -*- coding: utf-8 -*-
"""一题多知识点截图 → 画廊 + 长图（交付用）。"""
from __future__ import annotations

import html
import os
import shutil
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
A3 = ROOT / "artifacts" / "multi_node"
OUT = ROOT / "artifacts" / "multi_node_album"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (A3 / "01-detail-multi-nodes.png", "① 一道题挂 3 个知识点", "主 1 · 相关 2",
     "这道选择题的四个选项分别考「读数方法 / 刻线原理 / 综合判定」，"
     "三个点都挂上，学情才会同时记到三个考点上。此前只挂一个，"
     "另外两个考点永远「0 题」——按它们做个性化练习永远是空，而且不报错。"),
    (A3 / "02-edit-multi-select.png", "② 编辑器可多选", "3 个已选 + 主知识点单独选",
     "原来这个下拉的选项**只来自已有关联**：加不了新点，删了也加不回来。"
     "现在选项来自整门课程，并明确区分「主」与「相关」。"),
    (A3 / "03-node-options-groups.png", "③ 候选按「能不能当主」分组", "本题任务内 13 个点",
     "主知识点决定这道题归哪一章，所以只能选本题所在任务内的点；"
     "分组把这条规则直接摆在老师眼前，而不是保存时才报错。"),
    (A3 / "03b-groups-secondary.png", "④ 同课程其它章节只能作次要", "LJCL-C01 系列",
     "「选项 C 考的是下一章的概念」是常态。这些点可以挂，但不能当主 ——"
     "否则这道题会跑到别的章的组卷池里。"),
    (A3 / "04-edit-new-primary.png", "⑤ 加一个点、换一个主", "4 个点，主改为刻线原理",
     "主次可以随时改；改主只影响「归哪一章」，不影响已锁版本的老题。"),
    (A3 / "05-after-save.png", "⑥ 保存后如实反映", "4 个点，主 1 · 相关 3",
     "已通过状态的题点编辑会自动撤回草稿（提示写在顶部），保存后详情立刻反映新主次。"),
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
    <title>一题多知识点 · 真机截图画廊</title>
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
    <header><h1>一题多知识点 · 真机截图画廊</h1>
    <p>一题可挂主 1 + 相关 N · 权重分摊 · 主点决定归章</p></header>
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
    long.save(OUT / "multi_node_fullflow.png")
    print("OK", OUT, long.size)


if __name__ == "__main__":
    main()
