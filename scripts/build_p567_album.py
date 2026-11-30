# -*- coding: utf-8 -*-
"""P4.7 + P6 截图 → 统一画廊 + 长图（交付用）。"""
from __future__ import annotations

import html
import os
import shutil
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
A47 = ROOT / "artifacts" / "p47_candidates"
A6 = ROOT / "artifacts" / "p6_ops"
OUT = ROOT / "artifacts" / "p567_album"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (A47 / "01-grouped-collapsed.png", "① 候选项按原文块分组", "14 组；默认只展开有待补点的块",
     "92 条候选不再平铺：块头给块号、标题路径、条数与「N 条待补点」，右侧可本组全选。"),
    (A47 / "03-filter-need-node.png", "② 一键筛出待补点", "4 组 15 条，空选择框描橙边",
     "「待补点 15」是实时算的；筛选后只留缺口，每题的选择框有橙边与明确占位，不再靠老师逐条翻。"),
    (A47 / "04-expand-all.png", "③ 展开全部仍在同一页", "92 条连续渲染，底部提示缺 15 条",
     "需要通读时可一键展开；底部提前说「已选中有 15 条缺知识点，补齐后才能入库」。"),
    (A6 / "01-knowledge-header-syllabus.png", "④ 考纲入口补上", "知识体系页头新增「考纲设置」",
     "此前只有路由、没有任何入口，老师只能猜 URL。★ 不放顶栏：一级导航有「≤11 项」硬约束"
     "（verify_nav_hierarchy 守着，超了 1440 宽要横向滚动），所以挂在知识体系页头。"),
    (A6 / "03-node-ops-panel.png", "⑤ 结构操作面板", "合并 / 合并历史 / 批量打标",
     "三个后端能力此前零前端调用；面板写明「合并可回滚、批量打标只动自己的标签」。"),
    (A6 / "05-bulk-tag.png", "⑥ 批量打标", "范围：本任务 9 个知识点 / 仅当前",
     "加标签或去标签一次执行；后端跳过项（无权限、满 8 个）会在结果里点名。"),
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
    <title>P4.7 + P6 · 真机截图画廊</title>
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
    <header><h1>P4.7 + P6 · 真机截图画廊</h1>
    <p>候选抽屉重做（分组/筛选/可编辑标题） + 结构操作面板与考纲入口</p></header>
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
    long.save(OUT / "p567_fullflow.png")
    print("OK", OUT, long.size)


if __name__ == "__main__":
    main()
