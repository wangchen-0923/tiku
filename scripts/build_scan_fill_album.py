# -*- coding: utf-8 -*-
"""扫描填空 AI 自动批改 · 真实界面截图 → HTML 画廊 + 长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "scan_fill_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (
        "01-填空阅卷页-AI批改入口.png", "① 入口", "填空题第一眼就有「一键批完」",
        "右栏顶部两个入口：「AI 批改本题（全班）」与「AI 批改这一份」。"
        "填空题是一个班工作量最大的一类，入口不能藏进菜单。"
        "左栏第 31 题 3/23 是真实终态数——批改前它是 2/23 与 3/23 的差别，"
        "只认终态，不认 PENDING 占位行。",
    ),
    (
        "02-判对-直接给分.png", "② 判对直落", "认出来就是分，不用老师点第二次",
        "学生手写 `70~80` = 标答，AI 转录后精确判等命中，**直接落 2.00 分进统计**，"
        "状态「已自动批改」，左栏 3/23 → 3/23（同一份不重复计数）。"
        "顶部提示把 AI 认作什么一起给出来——老师看到分数时，"
        "必须能同时看到它凭什么这么判。",
    ),
    (
        "03-漏读-转人工带转录.png", "③ 漏读不猜", "只认出「70」就绝不给 0 分",
        "标答是 `70—80`，切图里只框到「70」。规则会判「不匹配 → 0 分」，"
        "但那可能是切图不全/漏读，一个写对了范围的学生会凭空丢分。"
        "闸门拦下：状态「待人工确认」、分数 0 分只是暂记、细则写明"
        "「转录疑似不完整」，按钮变成「重新 AI 批改」。",
    ),
]

CAPTION_HEADER = "扫描填空 AI 自动批改 · 认字 → 判等 → 落分"
CAPTION_SUB = "填空有客观标答：判对直接进统计，认不清一律转人工，绝不猜"

EVIDENCE = [
    "链路：精确题块切图 → 视觉转录（deepseek-flash 实调，单份约 11 秒、成本 0 元）"
    "→ 逐空判等 → 落分；method=AI_TRANSCRIBE 留痕，教师随时可覆盖",
    "三道闸门：转录不可读 / 空数对不上 / 转录只是标答的一部分 —— 一律 NEEDS_REVIEW，不落 0 分",
    "判据：verify_scan_fill_blank 20 通过 0 失败（切空、漏读识别、非填空拒绝、"
    "无图不落分、已定稿不覆盖、存疑不重跑）",
    "修掉的两个真问题：短答案用模糊相似度会把「0.6 写成 0.5」误判成漏读；"
    "NEEDS_REVIEW 行此前在界面上「无分数、无状态」",
]


def build_html() -> Path:
    cards = []
    for file, step, title, caption in SHOTS:
        cards.append(f"""
        <article class="card">
          <div class="card-head"><span class="step">{html.escape(step)}</span><h3>{html.escape(title)}</h3></div>
          <a href="{html.escape(file)}" target="_blank"><img src="{html.escape(file)}" alt="{html.escape(title)}" loading="lazy"></a>
          <p>{html.escape(caption)}</p>
        </article>""")
    ev = "<br>".join(html.escape(x) for x in EVIDENCE)
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{CAPTION_HEADER}</title>
<style>
  :root {{ --bg:#f5f7fb; --card:#fff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#0f766e; --accent-soft:#ecfdf5; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  header {{ background:linear-gradient(135deg,#064e3b,#0f766e 55%,#38bdf8); color:#fff; border-radius:18px; padding:32px; }}
  h1 {{ margin:0 0 10px; font-size:27px; }}
  header p {{ margin:6px 0; opacity:.94; font-size:14px; }}
  .evidence {{ margin-top:18px; background:rgba(255,255,255,.15); border-radius:12px; padding:16px 18px; font-size:13px; line-height:1.95; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(380px,1fr)); gap:22px; margin-top:28px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:14px 18px; border-bottom:1px solid var(--line); }}
  .card-head h3 {{ margin:0; font-size:16px; }}
  .step {{ background:var(--accent-soft); color:var(--accent); border-radius:999px; padding:5px 12px; font-size:12px; font-weight:700; white-space:nowrap; }}
  .card img {{ width:100%; display:block; }}
  .card p {{ margin:0; padding:14px 18px; font-size:13px; color:var(--muted); line-height:1.75; }}
  footer {{ margin-top:28px; font-size:12px; color:var(--muted); }}
</style></head><body><div class="wrap">
<header><h1>{CAPTION_HEADER}</h1><p>{CAPTION_SUB}</p>
<p>Edge 无头浏览器真实登录 → 进作业 3277 第 31 题（填空）→ 点「AI 批改这一份」，逐步截图。2026-11-20</p>
<div class="evidence">{ev}</div></header>
<div class="grid">{''.join(cards)}</div>
<footer>演示数据：作业 3277（填空副本，第 31 题 = 卷面题 4504，标答 `70—80`、2 分）/ 23 名学生 / 每人一份精确题块切图。<br>
重放：<code>node scripts/capture_scan_fill_screens.js</code>，脚本会自己拉起无头浏览器、自己登录。</footer>
</div></body></html>"""
    p = OUT / "index.html"
    p.write_text(doc, encoding="utf-8")
    return p


def _text_w(text: str, font) -> int:
    b = font.getbbox(text)
    return b[2] - b[0]


def _wrap(text: str, font, max_w: int) -> list[str]:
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
    font_t = ImageFont.truetype(FONT_BOLD, 32)
    font_s = ImageFont.truetype(FONT_REG, 18)
    font_step = ImageFont.truetype(FONT_BOLD, 21)
    font_cap = ImageFont.truetype(FONT_REG, 18)
    W = 1040
    header_h = 150
    parts = []
    for file, step, title, caption in SHOTS:
        img = Image.open(OUT / file).convert("RGB")
        ratio = min((W - 80) / img.width, 620 / img.height)
        img = img.resize((int(img.width * ratio), int(img.height * ratio)),
                         Image.LANCZOS)
        cap_lines = _wrap(caption, font_cap, W - 100)
        block_h = 40 + 34 + 12 + 24 + 14 + img.height + 20 + len(cap_lines) * 28 + 30
        parts.append((img, step, title, cap_lines, block_h))
    total_h = header_h + sum(p[4] for p in parts) + 40
    canvas = Image.new("RGB", (W, total_h), "#f5f7fb")
    d = ImageDraw.Draw(canvas)
    d.rectangle([0, 0, W, header_h], fill="#064e3b")
    d.text((40, 26), CAPTION_HEADER, font=font_t, fill="white")
    d.text((40, 74), CAPTION_SUB, font=font_s, fill="#a7f3d0")
    d.text((40, 106), "认不清就不判 · 判对才进统计 · 教师可覆盖",
           font=font_s, fill="#6ee7b7")
    y = header_h + 20
    for img, step, title, cap_lines, block_h in parts:
        d.rounded_rectangle([24, y, W - 24, y + block_h - 16], radius=12,
                            fill="white", outline="#e2e8f0")
        sw = _text_w(step, font_step) + 28
        d.rounded_rectangle([44, y + 20, 44 + sw, y + 56], radius=16, fill="#ecfdf5")
        d.text((58, y + 26), step, font=font_step, fill="#0f766e")
        d.text((44 + sw + 16, y + 25), title, font=font_step, fill="#1f2937")
        iy = y + 70
        canvas.paste(img, (40, iy))
        cy = iy + img.height + 16
        for line in cap_lines:
            d.text((50, cy), line, font=font_cap, fill="#64748b")
            cy += 28
        y += block_h
    p = OUT / "扫描填空-AI批改-截图长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print("HTML:", build_html())
    print("长图:", build_long_image())
