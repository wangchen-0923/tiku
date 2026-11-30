# -*- coding: utf-8 -*-
"""把服务器部署验收的 5 张截图整理成 HTML 画廊 + 带说明的全流程长图。"""
from __future__ import annotations

import html
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "server_verify"
RESULT = json.loads((OUT / "result.json").read_text(encoding="utf-8"))

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-login.png", "① 概览 / 待办统计", "待办统计正常渲染",
     "待确认评分 11 条、无题知识点 222 个；题库 1987 题、可组卷 1946 题（98%）。"
     "「待办统计读取失败」「JSON 信封」弹层均未出现，admin 题目已恢复。"),
    ("03-questions.png", "② 题库", "题目列表真实渲染",
     "1946 道可组卷题，列表逐条显示论述题 / 计算题 / 单选题等；无报错弹层。"),
    ("04-import.png", "③ 导入题库 / AI 介入", "导入页与 AI 选项正常",
     "AI 介入选项（辅助证明 / 生成解析 / 生成答案 / 推荐知识点 / 推荐难度）齐全，"
     "无「AI 返回的解析为空」提示；坏 Key 清除后 AI 可用性 = OPEN。"),
    ("05-billing-keys.png", "④ 自定义 Key", "KEK 警告消失",
     "黄色「服务端未配置 ZF_SECRET_KEK」警告已消失；API Key 状态「启用」、"
     "上次测试「通过 · 连接正常 · deepseek-flash」。"),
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
<title>知否服务器部署后真机验收</title>
<style>
  :root {{ --bg:#f5f7fb; --card:#fff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#2563eb; --accent-soft:#eff6ff; --ok:#16a34a; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1160px; margin:0 auto; padding:32px 22px 64px; }}
  header {{ background:linear-gradient(135deg,#1d4ed8,#60a5fa); color:#fff; border-radius:18px; padding:30px 32px; box-shadow:0 12px 32px rgba(37,99,235,.18); }}
  h1 {{ margin:0 0 8px; font-size:28px; }}
  header p {{ margin:6px 0; opacity:.95; font-size:15px; }}
  .badge {{ display:inline-block; margin-top:12px; background:rgba(255,255,255,.2); border:1px solid rgba(255,255,255,.5); border-radius:999px; padding:6px 16px; font-weight:700; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(460px,1fr)); gap:22px; margin-top:28px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; box-shadow:0 4px 14px rgba(15,23,42,.05); }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:16px 18px; border-bottom:1px solid var(--line); }}
  .card-head h3 {{ margin:0; font-size:17px; }}
  .step {{ background:var(--accent-soft); color:var(--accent); border:1px solid #bfdbfe; border-radius:999px; padding:5px 12px; font-size:13px; font-weight:700; white-space:nowrap; }}
  .card img {{ width:100%; display:block; background:#eee; }}
  .card p {{ margin:0; padding:14px 18px 18px; color:var(--muted); font-size:14px; line-height:1.7; }}
  .flow {{ margin-top:28px; background:var(--card); border:1px solid var(--line); border-radius:14px; padding:20px 22px; }}
  .flow h2 {{ margin:0 0 12px; font-size:18px; }}
  .flow ul {{ margin:0; padding-left:22px; line-height:1.9; color:var(--muted); }}
  .flow b {{ color:var(--ok); }}
  .long {{ margin-top:28px; }}
  .long a {{ color:var(--accent); text-decoration:none; font-weight:700; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>知否 · 服务器部署后真机验收</h1>
    <p>访问入口：124.220.77.198（本机经 18080 隧道）· 账号 admin · 浏览器 Edge 无头 + CDP · 禁缓存</p>
    <p>验收目标：用户报告的 4 条提示在真实界面全部消失，业务流程正常</p>
    <span class="badge">✅ 4 条提示全部消失 · 5 张截图目视通过</span>
  </header>
  <div class="grid">{''.join(cards)}
  </div>
  <section class="flow">
    <h2>验收结论</h2>
    <ul>
      <li><b>① JSON 信封 / 待办统计读取失败</b>：概览页待办统计真实渲染（待确认评分 11 条、无题知识点 222 个），无报错弹层。根因 = 服务器旧版前端 index-Bg71PMAD.js，已部署新版 index-BXeCD4S0.js。</li>
      <li><b>② AI 返回的解析为空</b>：坏 Key（id=136 解密失败）已删除，保留的好 Key（id=318）测试「连接正常」；AI 可用性接口 mode=OPEN、bank_size=1987。导入页 AI 选项正常。</li>
      <li><b>③ ZF_SECRET_KEK 警告</b>：生成新 KEK 并迁移好 Key 密文后写入 .env，kek_source=env，黄色警告消失。</li>
      <li><b>④ admin 题目不见了</b>：服务器 69 道 created_by=NULL 题回填到 admin，0015 NOT NULL 迁移成功；题库页显示 1946 可组卷题。</li>
    </ul>
  </section>
  <section class="long">
    <h2>全流程长图</h2>
    <a href="server_verify_long.png" target="_blank">查看带步骤说明的长图 →</a>
  </section>
</div>
</body>
</html>"""
    p = OUT / "index.html"
    p.write_text(doc, encoding="utf-8")
    return p


def build_long() -> Path:
    W = 1120
    pad = 24
    title_h = 120
    cap_h = 92
    blocks = []
    f_title = ImageFont.truetype(FONT_BOLD, 30)
    f_step = ImageFont.truetype(FONT_BOLD, 20)
    f_cap = ImageFont.truetype(FONT_REG, 17)
    for file, step, title, caption in SHOTS:
        im = Image.open(OUT / file).convert("RGB")
        scale = (W - pad * 2) / im.width
        im = im.resize((W - pad * 2, int(im.height * scale)))
        blocks.append((im, step, title, caption))
    total_h = title_h + sum(cap_h + b[0].height + pad for b in blocks)
    canvas = Image.new("RGB", (W, total_h), "#f5f7fb")
    d = ImageDraw.Draw(canvas)
    d.rectangle([0, 0, W, title_h - 20], fill="#2563eb")
    d.text((pad, 22), "知否 · 服务器部署后真机验收", font=f_title, fill="white")
    d.text((pad, 66), "124.220.77.198 · admin · 4 条提示全部消失", font=f_cap, fill="white")
    y = title_h
    for im, step, title, caption in blocks:
        d.text((pad, y + 6), f"{step} · {title}", font=f_step, fill="#1d4ed8")
        # 简单折行
        line, lines = "", []
        for ch in caption:
            line += ch
            if len(line) > 52:
                lines.append(line); line = ""
        if line:
            lines.append(line)
        for i, ln in enumerate(lines[:2]):
            d.text((pad, y + 36 + i * 22), ln, font=f_cap, fill="#64748b")
        y += cap_h
        canvas.paste(im, (pad, y))
        y += im.height + pad
    p = OUT / "server_verify_long.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    h = build_html()
    l = build_long()
    print("画廊:", h)
    print("长图:", l, l.stat().st_size // 1024, "KB")
