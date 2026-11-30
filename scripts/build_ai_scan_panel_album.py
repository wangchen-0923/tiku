# -*- coding: utf-8 -*-
"""AI 批改窗口 · 真实界面截图 → HTML 画廊 + 长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "ai_scan_panel_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (
        "01-阅卷页-开始AI批改本题.png", "① 入口", "填空题上有「开始 AI 批改本题」",
        "阅卷页右栏顶部就是入口，不用进菜单。左栏第 31 题 3/23 是真实终态数"
        "（只数已定稿状态，不数 PENDING 占位行）；其余第 32–40 题全是 0/23，"
        "正是「填空没人批」的真实起点。",
    ),
    (
        "02-批改窗口-识别中与判分结果.png", "② 看得见", "窗口里逐份给「认作什么」和分数",
        "每份一行：AI 认作「70」、置信 80%、0.00/2.00、转人工复核、6.5s。"
        "绿色「已自动给分」= 已进统计；橙色「转人工复核」= 不敢下结论并写明原因"
        "（「横线下方另有笔迹被裁切……转录疑似不完整」）。"
        "前两份显示「本次未识别」——它们是上次已批过的，默认跳过，不重复花钱。",
    ),
    (
        "03-已暂停-手上这份批完才停.png", "③ 暂停", "暂停不打断正在识别的那一份",
        "点暂停后进度停住（剩余 16 份），橙色提示写明「正在识别的那一份会批完"
        "（图已经送去识别了，中断只会白花一次钱），之后不再派新的」。"
        "「继续」变成主按钮，可随时接着跑；右侧「后台批改」此时仍可点。",
    ),
    (
        "04-后台批改-右下角浮条.png", "④ 后台", "关窗不等于停，浮条上照样能暂停/终止",
        "点「后台批改」后窗口关闭、队列继续；右下角浮条显示「AI 批改中 3/18 ·"
        " 第 31 题」并带暂停/终止/查看。没有这个浮条，后台批改就等于"
        "「看不见也停不了」，老师只能干等。",
    ),
    (
        "05-批完-自动切下一题.png", "⑤ 切题", "批完自动跳到下一道待批填空题",
        "本题 18 份跑完：8 份直接给分、10 份转人工、5 份跳过。"
        "左栏高亮已自动切到**第 32 题**（0/23），底部写明「已切到第 32 题"
        "（还有 23 份未批）」并给出「继续批第 32 题（23 份）」——"
        "切题是老师要的，但**不自动开批下一题**（那会花没被批准的钱）。",
    ),
    (
        "06-终止-剩下的标未批.png", "⑥ 终止", "终止后剩下的老实标「未批」",
        "在下一题跑到 2/23 时点终止：进度停在「已终止 · 批完 2/23」，"
        "已批的 2 份分数保留（那两笔钱已经花过，结论也在库里），"
        "剩下的行一律标「未批」而不是假装批完——否则统计会以为这题已处理完。",
    ),
]

CAPTION_HEADER = "AI 批改窗口 · 逐份可见、可暂停、可后台、批完自动切下一题"
CAPTION_SUB = "队列在前端逐份派发：一份一个请求，随时能喊停，关窗也继续跑"

EVIDENCE = [
    "队列为什么不在后端：每份一次视觉调用（实测 4–20 秒），一个班 40 多份塞进"
    "一个 HTTP 请求必被网关切断，断了后端还在跑 —— 老师重试就再花一次钱",
    "暂停 / 终止的真实语义都是「手上这份批完就不再派新的」：图已送出去，"
    "中断拿不到结果但钱照扣，掐断重批等于付两遍（界面必须写出来）",
    "默认只批「还没批过」的：已批过的要老师勾「重批已批过的」才重跑；"
    "已定稿（教师确认/修改/人工录入）无论怎么点都不覆盖",
    "批完自动切到下一道**待批的填空题**，但不会自动开批下一题；"
    "老师在后台期间换了题则不抢导航，只提示结果在哪一题",
    "类型判据：vue-tsc 0 错误；截图走真实登录 + 真实模型调用，"
    "6 个状态全部由真实操作触发",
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
  :root {{ --bg:#f5f7fb; --card:#fff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#1d4ed8; --accent-soft:#eff6ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  header {{ background:linear-gradient(135deg,#0f172a,#1d4ed8 60%,#38bdf8); color:#fff; border-radius:18px; padding:32px; }}
  h1 {{ margin:0 0 10px; font-size:26px; }}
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
<p>Edge 无头浏览器真实登录 → 作业 3277 第 31 题（填空）→ 开窗口批改 / 暂停 / 后台 / 批完切题 / 终止，逐步截图。2026-11-20</p>
<div class="evidence">{ev}</div></header>
<div class="grid">{''.join(cards)}</div>
<footer>演示数据：作业 3277（填空副本，第 31 题 = 卷面题 4504，标答 `70—80`、2 分）/ 23 名已交卷学生 / 每人一份精确题块切图。<br>
重放：<code>python scripts/reset_ai_scan_demo.py</code> 复位演示数据 → <code>node scripts/capture_ai_scan_panel.js</code>。</footer>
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
    font_t = ImageFont.truetype(FONT_BOLD, 30)
    font_s = ImageFont.truetype(FONT_REG, 17)
    font_step = ImageFont.truetype(FONT_BOLD, 20)
    font_cap = ImageFont.truetype(FONT_REG, 17)
    W = 1040
    header_h = 140
    parts = []
    for file, step, title, caption in SHOTS:
        img = Image.open(OUT / file).convert("RGB")
        ratio = min((W - 80) / img.width, 560 / img.height)
        img = img.resize((int(img.width * ratio), int(img.height * ratio)),
                         Image.LANCZOS)
        cap_lines = _wrap(caption, font_cap, W - 100)
        block_h = 40 + 34 + 12 + 24 + 14 + img.height + 20 + len(cap_lines) * 27 + 30
        parts.append((img, step, title, cap_lines, block_h))
    total_h = header_h + sum(p[4] for p in parts) + 40
    canvas = Image.new("RGB", (W, total_h), "#f5f7fb")
    d = ImageDraw.Draw(canvas)
    d.rectangle([0, 0, W, header_h], fill="#0f172a")
    d.text((40, 24), CAPTION_HEADER, font=font_t, fill="white")
    d.text((40, 70), CAPTION_SUB, font=font_s, fill="#93c5fd")
    d.text((40, 100), "关窗=后台跑 · 暂停/终止都等手上这份批完 · 默认不重批花钱",
           font=font_s, fill="#60a5fa")
    y = header_h + 20
    for img, step, title, cap_lines, block_h in parts:
        d.rounded_rectangle([24, y, W - 24, y + block_h - 16], radius=12,
                            fill="white", outline="#e2e8f0")
        sw = _text_w(step, font_step) + 28
        d.rounded_rectangle([44, y + 20, 44 + sw, y + 54], radius=16, fill="#eff6ff")
        d.text((58, y + 26), step, font=font_step, fill="#1d4ed8")
        d.text((44 + sw + 16, y + 25), title, font=font_step, fill="#1f2937")
        iy = y + 68
        canvas.paste(img, (40, iy))
        cy = iy + img.height + 16
        for line in cap_lines:
            d.text((50, cy), line, font=font_cap, fill="#64748b")
            cy += 27
        y += block_h
    p = OUT / "AI批改窗口-截图长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print("HTML:", build_html())
    print("长图:", build_long_image())
