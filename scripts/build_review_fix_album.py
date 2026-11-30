# -*- coding: utf-8 -*-
"""把主观题阅卷四项修复的截图整理成 HTML 画廊 + 带说明的长图。"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "review_fix_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-阅卷页-整体布局.png", "④ 给分便利", "四项改造集中可见",
     "右栏：常见错因六类快捷多选 + 底部紧凑快捷键 footer（不再遮挡答案）；顶栏「看整体」按钮。"),
    ("02-看整体-整题高亮.png", "③ 看整体", "整页视图切换",
     "点击「看整体」后切换为整页扫描图，按钮变为「看切图」，提示文案标明按整道大题高亮。"),
    ("03-看整体-滚动到高亮区.png", "③ 看整体", "整题高亮覆盖多行",
     "红色高亮框框住整道填空题的多份答案区（含全部分段），书写越界时可用它复核学生答案。"),
    ("04-预填分数-下一位.png", "④ 给分便利", "同题换人预填上次分数",
     "给上一位打 1 分后「保存并下一位」，下一位分数框自动预填 1；数字键 0-9 可自动聚焦分数框。"),
]

CAPTION_HEADER = "主观题阅卷修复 · 真实界面截图验收"
CAPTION_SUB = "BUG 状态修复 / 书写越界自适应裁剪 / 看整体兜底 / 给分便利四项"


def build_html() -> Path:
    cards = []
    for file, step, title, caption in SHOTS:
        cards.append(f"""
        <article class="card">
          <div class="card-head"><span class="step">{html.escape(step)}</span><h3>{html.escape(title)}</h3></div>
          <a href="{html.escape(file)}" target="_blank"><img src="{html.escape(file)}" alt="{html.escape(title)}"></a>
          <p>{html.escape(caption)}</p>
        </article>""")
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{CAPTION_HEADER}</title>
<style>
  :root {{ --bg:#f5f7fb; --card:#fff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; --accent-soft:#eff6ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  header {{ background:linear-gradient(135deg,#1e40af,#38bdf8); color:#fff; border-radius:18px; padding:32px; }}
  h1 {{ margin:0 0 10px; font-size:28px; }}
  header p {{ margin:6px 0; opacity:.94; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:22px; margin-top:28px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:14px 18px; border-bottom:1px solid var(--line); }}
  .card-head h3 {{ margin:0; font-size:16px; }}
  .step {{ background:var(--accent-soft); color:var(--accent); border-radius:999px; padding:5px 12px; font-size:12px; font-weight:700; white-space:nowrap; }}
  .card img {{ width:100%; display:block; }}
  .card p {{ margin:0; padding:14px 18px; font-size:13px; color:var(--muted); line-height:1.7; }}
</style></head><body><div class="wrap">
<header><h1>{CAPTION_HEADER}</h1><p>{CAPTION_SUB}</p>
<p>测试1020（作业 428）· 2507数控1 · 真实界面操作截图，非示意图</p></header>
<div class="grid">{''.join(cards)}</div>
</div></body></html>"""
    p = OUT / "index.html"
    p.write_text(doc, encoding="utf-8")
    return p


def build_long_image() -> Path:
    font_t = ImageFont.truetype(FONT_BOLD, 34)
    font_s = ImageFont.truetype(FONT_REG, 20)
    font_step = ImageFont.truetype(FONT_BOLD, 22)
    font_cap = ImageFont.truetype(FONT_REG, 19)
    W = 1000
    header_h = 150
    parts = []
    for file, step, title, caption in SHOTS:
        img = Image.open(OUT / file).convert("RGB")
        ratio = min((W - 80) / img.width, 700 / img.height)
        img = img.resize((int(img.width * ratio), int(img.height * ratio)),
                         Image.LANCZOS)
        cap_lines = _wrap(caption, font_cap, W - 100)
        block_h = 40 + 34 + 12 + 24 + 14 + img.height + 20 + len(cap_lines) * 30 + 30
        parts.append((img, step, title, cap_lines, block_h))
    total_h = header_h + sum(p[4] for p in parts) + 40
    canvas = Image.new("RGB", (W, total_h), "#f5f7fb")
    d = ImageDraw.Draw(canvas)
    d.rectangle([0, 0, W, header_h], fill="#1e40af")
    d.text((40, 30), CAPTION_HEADER, font=font_t, fill="white")
    d.text((40, 82), CAPTION_SUB, font=font_s, fill="#dbeafe")
    y = header_h + 20
    for img, step, title, cap_lines, block_h in parts:
        d.rounded_rectangle([24, y, W - 24, y + block_h - 16], radius=12,
                            fill="white", outline="#e2e8f0")
        sw = _text_w(step, font_step) + 28
        d.rounded_rectangle([44, y + 20, 44 + sw, y + 56], radius=16, fill="#eff6ff")
        d.text((58, y + 26), step, font=font_step, fill="#2563eb")
        d.text((44 + sw + 16, y + 25), title, font=font_step, fill="#1f2937")
        iy = y + 70
        canvas.paste(img, (40, iy))
        cy = iy + img.height + 16
        for line in cap_lines:
            d.text((50, cy), line, font=font_cap, fill="#64748b")
            cy += 30
        y += block_h
    p = OUT / "阅卷修复-截图长图.png"
    canvas.save(p)
    return p


def _text_w(text, font) -> int:
    b = font.getbbox(text)
    return b[2] - b[0]


def _wrap(text, font, max_w) -> list[str]:
    lines, cur = [], ""
    for ch in text:
        if _text_w(cur + ch, font) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


if __name__ == "__main__":
    print("HTML:", build_html())
    print("长图:", build_long_image())
