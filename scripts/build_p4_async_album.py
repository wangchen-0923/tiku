# -*- coding: utf-8 -*-
"""P4.5 异步解析 · 截图 → HTML 画廊 + 全流程长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
"""
from __future__ import annotations

import html
import os
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = Path(os.environ.get("OUT")) if os.environ.get("OUT") else ROOT / "artifacts" / "p4_async_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-before-parse.png", "① 发起之前", "14 个原文块、已挂 1 个知识点、入库 0 条",
     "资料处于 PARSED / 第 2 版。点「AI 拆解」后端点立即返回 run_id，"
     "不再让浏览器等 44 次模型调用——这正是老师上一轮遇到「转圈几分钟」的位置。"),
    ("02-progress-start.png", "② 受理即返回", "1.5 秒内出现进度：0 / 14 块",
     "抽屉打开就是进度条，不是转圈遮罩。文案写明「可以关掉这个窗口去做别的」，"
     "关页面不会中断后台任务，回来点「AI 拆解」会接上同一条 run，不重复花钱。"),
    ("03-progress-mid.png", "③ 进度真实推进", "21 秒后 3 / 14 块，进度条同步",
     "进度来自 TaskRun.done（每解析完一块 +1），不是匀速假动画；"
     "块号只增不减，跨批也不回退到 0。"),
    ("04-candidates.png", "④ 终态给候选", "14 块拆出 80 条，候选带块定位与知识点",
     "轮询到 SUCCESS 才取回候选整包：共 14 块 · 1 批、拆出 80 条、调用 14 次。"
     "候选仍不自动入库，逐条确认后提交；本次测试库里 0 条知识卡、BlockRef 仍为 0。"),
    ("05-cache-instant.png", "⑤ 重开秒开", "2 秒载入上次结果，不再花第二次模型钱",
     "候选缓存 1 小时：关掉抽屉再打开会直接载入（带「重新拆解」入口），"
     "不会因为「再看一眼」重复调用模型。缓存过期则明确提示需重新拆解，不静默重跑。"),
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
        cards.append(f"""
        <section class="shot">
          <h2>{html.escape(tag)} · {html.escape(title)}</h2>
          <p class="fact">{html.escape(desc)}</p>
          <img src="{html.escape(fn)}" alt="{html.escape(title)}" />
        </section>""")

    doc = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <title>P4.5 异步拆解 · 真机截图画廊</title>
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
    <header><h1>P4.5 异步拆解 · 真机截图画廊</h1>
    <p>受理即返回 → 进度可轮询 → 关页面不中断 → 终态取候选</p></header>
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
    long.save(OUT / "p45_fullflow.png")
    print("OK index.html + p45_fullflow.png", long.size)


if __name__ == "__main__":
    main()
