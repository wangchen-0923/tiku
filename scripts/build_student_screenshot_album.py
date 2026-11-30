# -*- coding: utf-8 -*-
"""把学生端「登录 → 作答 → 查看」截图整理成 HTML 画廊 + 带步骤说明的长图。"""
from __future__ import annotations

import html
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "student_screenshots"
DEMO = json.loads((ROOT / ".cache" / "demo_student.json").read_text(encoding="utf-8"))

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-登录-账号密码入口.png", "① 登录", "账号密码登录（默认）", "学生端「我的练习」双入口之一：设置过密码后，用账号与密码进入。"),
    ("01b-登录-班级码认人入口.png", "① 登录", "班级码认人（兼容入口）", "首次使用或手机共用场景：班级练习码 + 学号 + 姓名认人，随后自助设密。"),
    ("02-登录-填写账号密码.png", "① 登录", "填写账号与密码", f"演示账号 {DEMO['username']}，学号登录建议同时填班级练习码以避免跨校同学号歧义。"),
    ("03-列表-我的练习三态.png", "② 列表", "我的练习三态", "登录后只看到本人练习：待完成 / 已完成 / 已过期；顶部显示学生身份与修改密码入口。"),
    ("04-作答-身份绑定.png", "③ 作答", "任务会话绑定", "点「去完成」进入专属答题链接，再用学号与姓名绑定本次任务会话。"),
    ("05-作答-答题页首题.png", "③ 作答", "在线作答", "一屏一题，显示进度 1/20、题型分值、题干与选项，底部答题卡标注已答状态。"),
    ("06-作答-已选题进度.png", "③ 作答", "答题卡实时同步", "已选题在答题卡变绿并显示「已答 3」，草稿与用时后台自动采集。"),
    ("07-作答-交卷完成.png", "③ 作答", "交卷完成", "确认交卷后显示成功页，成绩由老师批改后公布，学生不能重复作答。"),
    ("08-查看-已完成练习.png", "④ 查看", "已完成练习", "切到「已完成」标签，可对本练习点「看结果」回看本人得分与错因。"),
    ("09-查看-结果总分与逐题.png", "④ 查看", "结果总分与逐题明细", "结果弹层同屏显示总分 40.0、逐题对错与得分，以及知识点掌握度变化（35%→70%、+35% 等）。"),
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
<title>学生端 · 登录 / 作答 / 查看 全流程截图</title>
<style>
  :root {{ --bg:#f5f7fb; --card:#ffffff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; --accent-soft:#eff6ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  header {{ background:linear-gradient(135deg,#0f766e,#38bdf8); color:#fff; border-radius:18px; padding:32px; box-shadow:0 12px 32px rgba(15,118,110,.18); }}
  h1 {{ margin:0 0 10px; font-size:30px; }}
  header p {{ margin:6px 0; opacity:.94; }}
  .flow {{ margin:22px 0 30px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; }}
  .flow span {{ background:var(--accent-soft); color:var(--accent); border:1px solid #bfdbfe; border-radius:999px; padding:8px 16px; font-weight:700; }}
  .flow i {{ color:#94a3b8; font-style:normal; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:10px; margin-bottom:28px; }}
  .meta div {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; min-width:220px; }}
  .meta b {{ color:var(--accent); display:block; margin-bottom:4px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:20px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; box-shadow:0 4px 16px rgba(15,23,42,.04); }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:16px 18px; border-bottom:1px solid var(--line); }}
  .step {{ background:var(--accent); color:#fff; border-radius:8px; padding:5px 10px; font-size:13px; white-space:nowrap; }}
  h3 {{ margin:0; font-size:16px; }}
  .card img {{ display:block; width:100%; height:440px; object-fit:contain; object-position:top; background:#f8fafc; border-bottom:1px solid var(--line); }}
  .card p {{ margin:0; padding:14px 18px 18px; color:var(--muted); line-height:1.6; font-size:14px; }}
  footer {{ margin-top:36px; color:var(--muted); font-size:14px; line-height:1.7; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>学生端 · 登录 / 作答 / 查看 全流程截图</h1>
    <p>账号密码登录 → 我的练习三态 → 在线作答与交卷 → 结果与掌握度回看</p>
    <p>全部截图来自本机开发环境的真实页面操作，非示意图。</p>
  </header>
  <div class="flow"><span>① 登录</span><i>→</i><span>② 列表</span><i>→</i><span>③ 作答</span><i>→</i><span>④ 查看</span></div>
  <div class="meta">
    <div><b>演示班级</b>{html.escape(DEMO['classroom_name'])}（ID {DEMO['classroom_id']}）</div>
    <div><b>演示学生</b>{html.escape(DEMO['student_no'])} {html.escape(DEMO['student_name'])}</div>
    <div><b>演示账号</b>{html.escape(DEMO['username'])} / {html.escape(DEMO['password'])}</div>
    <div><b>待完成练习</b>{html.escape('DEMO-PRACTICE-001')} · ID {DEMO['practice_set_id']}</div>
    <div><b>结果回看练习</b>{html.escape('DEMO-PRACTICE-002')} · ID {DEMO['completed_practice_set_id']}</div>
  </div>
  <div class="grid">{''.join(cards)}</div>
  <footer>
    说明：演示数据由 <code>scripts/prepare_student_demo.py</code> 幂等生成；截图由 <code>scripts/capture_student_screens.js</code> 通过浏览器真实操作采集。<br>
    每张图片均可点击查看原图。长图版本见 <code>学生端全流程-截图长图.png</code>。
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
    W = 760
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
        max_h = 900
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
    for step, title, im, cap_lines, h in blocks:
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

    p = OUT / "学生端全流程-截图长图.png"
    canvas.save(p, optimize=True)
    return p


if __name__ == "__main__":
    hp = build_html()
    ip = build_long_image()
    print(hp)
    print(ip)
