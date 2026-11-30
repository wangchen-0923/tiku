# -*- coding: utf-8 -*-
"""阅卷时「更正标准答案」的截图画廊 + 带说明长图（2026-11-21）。

数据取自 `scripts/capture_answer_fix.js`（7 步真实操作，
每一步都带断言，断言结果在 `steps.json`）。
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "answer_fix_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

TITLE = "阅卷时更正参考答案 · 真实界面验收"
SUB = "弹窗预填结构化答案 / 一个空多条写法 / 保存即换文本 / 不改历史分"

SHOTS = [
    ("01-右栏-参考答案与更正入口.png", "入口",
     "右栏「答案与解析」下方多了「参考答案有误？更正」",
     "以前这里是纯只读：批改中发现答案漏了同义写法，只能去题库改 —— "
     "而已定稿卷子的快照被刻意冻结，改题库对这份卷完全无效。"),
    ("02-更正弹窗-预填当前答案.png", "预填",
     "弹窗按题型给控件，预填的是**结构化**答案",
     "填空题按空分行、行内 `/` 分同义；预填值来自快照 answer JSON，"
     "不是从展示文本反解析（反解析会把含 `/` 的单条答案劈成两条）。"),
    ("03-填好同义写法.png", "多答案",
     "一个空填三条可接受写法：70~80 / 70-80 / 70到80",
     "学生写其中任一个都算对；多空按空均分。判分仍走原规则链"
     "（精确→归一化→同义→模糊），这里只是把「标准」补齐。"),
    ("04-保存后-右栏已换新答案.png", "保存",
     "保存即换右栏文本，并如实告诉你影响面",
     "提示「标准答案已更正；已有 21 份按旧答案判过，要改这些分请逐份改或重批」——"
     "改答案**不**自动改任何历史分，这是刻意的。"),
    ("05-再次打开-同义写法仍在.png", "回填",
     "再打开：三条写法完整回填（防「编辑一次丢一条」）",
     "题库抽屉里同类缺陷已修：原来回填只取 accepted[0]、保存又只写回一条，"
     "老师「点开编辑→不改→保存」就把同义答案删了，界面上看不出丢过东西。"),
    ("06-题库新建-填空答案支持斜杠分同义.png", "题库",
     "题库新建/编辑：填空答案输入框同样支持 `/` 分同义",
     "四个入口（新建、编辑、导入校对、大题小问）统一走 utils/fillBlank 一套口径，"
     "不再各自 split('/')。"),
]

KEY_NUMBERS = [
    ("改动口径", "写卷面快照，只影响这份卷；题库同步是显式勾选"),
    ("历史成绩", "0 份变动：改答案只影响此后批改"),
    ("影响面提示", "保存后回显「已有 21 份按旧答案判过」"),
    ("回填完整性", "三条同义写法再打开仍三条（截图 A5 断言）"),
    ("权限", "学生 403 / 跨机构教师 4xx / 跨卷 paper_item 拒绝"),
    ("审计", "question.answer_correct 带 before/after + 理由"),
]


def build_html() -> Path:
    cards = []
    for file, step, title, caption in SHOTS:
        if not (OUT / file).exists():
            continue
        cards.append(f"""
        <article class="card">
          <div class="card-head"><span class="step">{html.escape(step)}</span><h3>{html.escape(title)}</h3></div>
          <a href="{html.escape(file)}" target="_blank"><img src="{html.escape(file)}" alt="{html.escape(title)}"></a>
          <p>{html.escape(caption)}</p>
        </article>""")
    nums = "".join(
        f"<li><b>{html.escape(k)}</b><span>{html.escape(v)}</span></li>"
        for k, v in KEY_NUMBERS)
    steps = []
    sj = OUT / "steps.json"
    if sj.exists():
        for r in json.loads(sj.read_text(encoding="utf-8")):
            mark = "✅" if r.get("ok") else "❌"
            detail = r.get("error") or ""
            steps.append(
                f"<tr><td>{mark}</td><td>{html.escape(r.get('name') or '')}</td>"
                f"<td>{html.escape(detail)}</td></tr>")
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{TITLE}</title>
<style>
  :root {{ --bg:#f5f7fb; --card:#fff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; --accent-soft:#eff6ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  header {{ background:linear-gradient(135deg,#1e40af,#38bdf8); color:#fff; border-radius:18px; padding:32px; }}
  h1 {{ margin:0 0 10px; font-size:27px; }}
  header p {{ margin:6px 0; opacity:.94; font-size:14px; }}
  h2 {{ margin:34px 0 14px; font-size:19px; }}
  ul.nums {{ list-style:none; margin:0; padding:0; display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:12px; }}
  ul.nums li {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; font-size:13px; }}
  ul.nums li b {{ display:block; color:var(--accent); margin-bottom:4px; font-size:13px; }}
  ul.nums li span {{ color:var(--muted); line-height:1.7; }}
  table.steps {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:12px; overflow:hidden; font-size:13px; }}
  table.steps td {{ padding:9px 14px; border-bottom:1px solid var(--line); color:var(--muted); }}
  table.steps td:first-child {{ width:44px; text-align:center; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(380px,1fr)); gap:22px; margin-top:22px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:14px 18px; border-bottom:1px solid var(--line); }}
  .card-head h3 {{ margin:0; font-size:15px; }}
  .step {{ background:var(--accent-soft); color:var(--accent); border-radius:999px; padding:5px 12px; font-size:12px; font-weight:700; white-space:nowrap; }}
  .card img {{ width:100%; display:block; }}
  .card p {{ margin:0; padding:14px 18px; font-size:13px; color:var(--muted); line-height:1.75; }}
</style></head><body><div class="wrap">
<header><h1>{TITLE}</h1><p>{SUB}</p>
<p>作业 3277 · 第 31 题（填空）· 真实登录 + 真实点击 + 真实保存，非示意图</p></header>
<h2>关键口径</h2><ul class="nums">{nums}</ul>
<h2>操作步骤（脚本自检）</h2>
<table class="steps">{''.join(steps)}</table>
<h2>逐条截图</h2>
<div class="grid">{''.join(cards)}</div>
</div></body></html>"""
    p = OUT / "index.html"
    p.write_text(doc, encoding="utf-8")
    return p


def _wrap(text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for ch in text:
        if _text_w(cur + ch, font) > max_w:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def _text_w(text: str, font) -> int:
    b = font.getbbox(text)
    return b[2] - b[0]


def build_long_image() -> Path:
    font_t = ImageFont.truetype(FONT_BOLD, 34)
    font_s = ImageFont.truetype(FONT_REG, 20)
    font_step = ImageFont.truetype(FONT_BOLD, 22)
    font_cap = ImageFont.truetype(FONT_REG, 19)
    W = 1000
    header_h = 150
    parts = []
    for file, step, title, caption in SHOTS:
        if not (OUT / file).exists():
            continue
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
    d.text((40, 30), TITLE, font=font_t, fill="white")
    d.text((40, 82), SUB, font=font_s, fill="#dbeafe")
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
    p = OUT / "阅卷更正答案-截图长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print(build_html())
    print(build_long_image())
