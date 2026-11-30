# -*- coding: utf-8 -*-
"""P0.5 真实界面截图 → HTML 画廊 + 长图。"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "p05_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-设计器-封闭小方框预览.png", "P0.5 方框", "排版预览：一框一线并存",
     "模板972右侧预览：第31空是封闭虚线框，其余空仍是下划线——存量版式不变。"),
    ("02-设计器-逐题开关.png", "P0.5 方框", "逐题开关：仅第1题开启",
     "「题目区域」里第1题的「封闭小方框」开关为开，第2题起为关，可渐进启用。"),
    ("03-阅卷页-AI看卷面按钮.png", "P0.5 裁切", "阅卷页的卷面转录入口",
     "25251405 陈佑磊第31题，右栏「AI 看卷面」按钮：按模板精确题块转录，不自动改分。"),
    ("04-卷面转录-结果.png", "P0.5 裁切", "真实视觉模型转录结果",
     "deepseek-flash、置信度90%，转录「70」；输入图2张（精确题块1张 + 大题上下文1张）。"),
]

CAPTION_HEADER = "题块精确裁切 + 封闭小方框 · 真实界面截图验收"
CAPTION_SUB = "P0.5 · 模板毫米坐标直接进视觉模型 / 有 box 画框直接裁 / 存量下划线不变"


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
  header {{ background:linear-gradient(135deg,#0f766e,#38bdf8); color:#fff; border-radius:18px; padding:32px; }}
  h1 {{ margin:0 0 10px; font-size:28px; }}
  header p {{ margin:6px 0; opacity:.94; }}
  .evidence {{ margin-top:18px; background:rgba(255,255,255,.14); border-radius:12px; padding:14px 18px; font-size:13px; line-height:1.9; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:22px; margin-top:28px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:14px 18px; border-bottom:1px solid var(--line); }}
  .card-head h3 {{ margin:0; font-size:16px; }}
  .step {{ background:var(--accent-soft); color:var(--accent); border-radius:999px; padding:5px 12px; font-size:12px; font-weight:700; white-space:nowrap; }}
  .card img {{ width:100%; display:block; }}
  .card p {{ margin:0; padding:14px 18px; font-size:13px; color:var(--muted); line-height:1.7; }}
</style></head><body><div class="wrap">
<header><h1>{CAPTION_HEADER}</h1><p>{CAPTION_SUB}</p>
<p>Edge 无头浏览器真实登录 / 切 tab / 点按钮，非示意图。2026-11-20</p>
<div class="evidence">
方框证据：verify_fill_blank_box.py 21/21；有 box 内缩 0.3mm + 跳过墨迹扩张，无 box 几何逐字段不变<br>
视觉证据：AICallLog=10201 · grading_crop_transcribe · deepseek-flash · 2 images · 转录「70」· 分数/状态未变
</div></header>
<div class="grid">{''.join(cards)}</div>
</div></body></html>"""
    p = OUT / "index.html"
    p.write_text(doc, encoding="utf-8")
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


def build_long_image() -> Path:
    font_t = ImageFont.truetype(FONT_BOLD, 34)
    font_s = ImageFont.truetype(FONT_REG, 20)
    font_step = ImageFont.truetype(FONT_BOLD, 22)
    font_cap = ImageFont.truetype(FONT_REG, 19)
    W = 1000
    header_h = 170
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
    d.rectangle([0, 0, W, header_h], fill="#0f766e")
    d.text((40, 30), CAPTION_HEADER, font=font_t, fill="white")
    d.text((40, 82), CAPTION_SUB, font=font_s, fill="#ccfbf1")
    d.text((40, 122), "box 21/21  |  AICallLog 10201  deepseek-flash  2 images  |  score unchanged",
           font=font_s, fill="#99f6e4")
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
    p = OUT / "P0.5-截图长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print("HTML:", build_html())
    print("长图:", build_long_image())
