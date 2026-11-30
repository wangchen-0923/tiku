# -*- coding: utf-8 -*-
"""把五步闭环截图整理成 HTML 画廊 + 带步骤说明的长图。"""
from __future__ import annotations

import html
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "demo_screenshots"
DEMO = json.loads((ROOT / ".cache" / "demo_flow.json").read_text(encoding="utf-8"))

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-组卷-试卷列表.png", "① 组卷", "试卷列表", "演示卷已定稿：规则组卷、20 题、100 分。"),
    ("02-组卷-新建试卷对话框.png", "① 组卷", "选择组卷方式", "支持规则 / 学情 / 手动三种方式；学情组卷可直接选薄弱知识点。"),
    ("03-组卷-试卷详情.png", "① 组卷", "试卷详情", "组卷说明与 20 个题位可审阅，定稿后才能进入发布。"),
    ("04-发布-作业详情与入口.png", "② 发布作答", "作业已发布", "作业状态「已发布」，系统生成学生扫码 / 链接入口。"),
    ("05-作答-学生认人.png", "② 发布作答", "学生免登录认人", "班级练习码 + 学号 + 姓名三要素认人，不引入学生账号体系。"),
    ("06-作答-我的练习列表.png", "② 发布作答", "我的练习", "学生只看到属于自己的练习，含待完成 / 已完成 / 已过期三态。"),
    ("07-作答-学生入口绑定.png", "② 发布作答", "答题入口绑定", "从专属链接进入答题前，再次用学号与姓名绑定本次任务会话。"),
    ("08-作答-学生答题页.png", "② 发布作答", "在线作答", "20 题逐题作答，答题卡显示进度，草稿与用时自动采集。"),
    ("09-批改-工作台总览.png", "③ 批改", "批改工作台", "1 人已交卷；10/20 已自动批改，2 条留待人工处理。"),
    ("10-批改-评分明细.png", "③ 批改", "逐题评分明细", "逐题显示得分、对错与状态，教师可改分或作废。"),
    ("11-学情-总览与热力图.png", "④ 学情", "学情总览", "试卷分析、分数分布、班级知识点热力图由批改结果实时生成。"),
    ("12-学情-摘要与建议.png", "④ 学情", "学情摘要", "结论与建议均带依据，并明确声明「不参与判分」。"),
    ("13-回流-练习集详情与专属入口.png", "⑤ 回流", "专属练习生成并下发", "按目标知识点 2841 / 2839 / 4 生成 20 题练习，教师确认后下发。"),
    ("14-回流-学生端已下发练习.png", "⑤ 回流", "学生端收到回流练习", "学生「我的练习」出现「演示回流·专属精准练习」，闭环回到第 2 步。"),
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
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>五步精准作业闭环 · 全流程截图</title>
<style>
  :root {{ --bg:#f5f7fb; --card:#ffffff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; --accent-soft:#eff6ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  header {{ background:linear-gradient(135deg,#1d4ed8,#60a5fa); color:#fff; border-radius:18px; padding:32px; box-shadow:0 12px 32px rgba(37,99,235,.18); }}
  h1 {{ margin:0 0 10px; font-size:30px; }}
  header p {{ margin:6px 0; opacity:.94; }}
  .flow {{ margin:22px 0 30px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; }}
  .flow span {{ background:var(--accent-soft); color:var(--accent); border:1px solid #bfdbfe; border-radius:999px; padding:8px 16px; font-weight:700; }}
  .flow i {{ color:#94a3b8; font-style:normal; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:10px; margin-bottom:28px; }}
  .meta div {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; min-width:220px; }}
  .meta b {{ color:var(--accent); display:block; margin-bottom:4px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(460px,1fr)); gap:20px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; box-shadow:0 4px 16px rgba(15,23,42,.04); }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:16px 18px; border-bottom:1px solid var(--line); }}
  .step {{ background:var(--accent); color:#fff; border-radius:8px; padding:5px 10px; font-size:13px; white-space:nowrap; }}
  h3 {{ margin:0; font-size:17px; }}
  .card img {{ display:block; width:100%; height:460px; object-fit:contain; object-position:top; background:#f8fafc; border-bottom:1px solid var(--line); }}
  .card p {{ margin:0; padding:14px 18px 18px; color:var(--muted); line-height:1.6; }}
  footer {{ margin-top:36px; color:var(--muted); font-size:14px; line-height:1.7; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>五步精准作业闭环 · 全流程截图</h1>
    <p>组卷 → 发布作答 → 批改 → 学情 → 个性化练习回流</p>
    <p>全部截图来自本机开发环境的真实页面操作，非示意图。</p>
  </header>
  <div class="flow"><span>① 组卷</span><i>→</i><span>② 发布作答</span><i>→</i><span>③ 批改</span><i>→</i><span>④ 学情</span><i>→</i><span>⑤ 回流</span></div>
  <div class="meta">
    <div><b>演示班级</b>{html.escape(DEMO['classroom_name'])}（ID {DEMO['classroom_id']}）</div>
    <div><b>演示学生</b>{html.escape(DEMO['student_no'])} {html.escape(DEMO['student_name'])}</div>
    <div><b>演示试卷</b>ID {DEMO['paper_id']} · 20 题 / 100 分</div>
    <div><b>来源作业</b>ID {DEMO['assignment_id']} · 已发布</div>
    <div><b>回流练习</b>{html.escape('DEMO-PRACTICE-001')} · 已下发</div>
  </div>
  <div class="grid">{''.join(cards)}</div>
  <footer>
    说明：演示数据由 <code>scripts/prepare_demo_flow.py</code> 幂等生成；截图由 <code>scripts/capture_demo_screens.js</code> 通过浏览器真实操作采集。<br>
    每张图片均可点击查看原图。长图版本见 <code>五步闭环-截图长图.png</code>。
  </footer>
</div>
</body>
</html>"""
    p = OUT / "index.html"
    p.write_text(doc, encoding="utf-8")
    return p


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for ch in text:
        trial = cur + ch
        if draw.textlength(trial, font=font) > max_width and cur:
            lines.append(cur)
            cur = ch
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def build_long_image() -> Path:
    W = 1040
    M = 24
    inner = W - M * 2
    font_step = ImageFont.truetype(FONT_BOLD, 22)
    font_title = ImageFont.truetype(FONT_BOLD, 26)
    font_caption = ImageFont.truetype(FONT_REG, 18)

    blocks = []
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    for file, step, title, caption in SHOTS:
        im = Image.open(OUT / file).convert("RGB")
        max_w = inner - 24
        max_h = 640
        ratio = min(max_w / im.width, max_h / im.height, 1.0)
        im = im.resize((int(im.width * ratio), int(im.height * ratio)), Image.Resampling.LANCZOS)
        cap_lines = wrap_text(probe, caption, font_caption, inner - 48)
        cap_h = 18 + len(cap_lines) * 28
        h = 78 + im.height + cap_h + 30
        blocks.append((step, title, im, cap_lines, h))

    total = sum(b[4] for b in blocks) + M * 2
    canvas = Image.new("RGB", (W, total), (245, 247, 251))
    draw = ImageDraw.Draw(canvas)
    y = M
    for idx, (step, title, im, cap_lines, h) in enumerate(blocks, 1):
        draw.rounded_rectangle((M, y, W - M, y + h - 12), radius=14, fill=(255, 255, 255), outline=(226, 232, 240), width=1)
        draw.rounded_rectangle((M + 18, y + 18, M + 112, y + 56), radius=9, fill=(37, 99, 235))
        draw.text((M + 30, y + 25), step.split()[0], font=font_step, fill=(255, 255, 255))
        draw.text((M + 126, y + 22), title, font=font_title, fill=(31, 41, 55))
        iy = y + 74
        canvas.paste(im, (M + (inner - im.width) // 2, iy))
        cy = iy + im.height + 12
        for line in cap_lines:
            draw.text((M + 24, cy), line, font=font_caption, fill=(100, 116, 139))
            cy += 28
        y += h

    p = OUT / "五步闭环-截图长图.png"
    canvas.save(p, optimize=True)
    return p


if __name__ == "__main__":
    hp = build_html()
    ip = build_long_image()
    print(hp)
    print(ip)
