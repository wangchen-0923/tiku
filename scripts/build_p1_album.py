# -*- coding: utf-8 -*-
"""P1 真实界面截图 → HTML 画廊 + 长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
  验收要的是证据，不是截图墙。
"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "p1_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-阅卷页-未批且有作答.png", "① 入口", "纯线上作业：中栏给原文，不再是红警",
     "这名学生一份评分记录都没有，且作业是线上提交、没有扫描件。"
     "中栏展示「线上作答」原文而不是红警报错；右栏两个输入框为空——"
     "「有建议」与「已经给过分」在界面上是两件事。左栏 第1题 3/8、第2题 0/8 是真实终态数。"),
    ("02-建议已生成-逐点标签.png", "② 逐点建议", "建议分只在标签里，绝不预填输入框",
     "第(1)问建议 4/4、第(2)问 6/6，各带一句理由；顶部汇总「AI 建议 10 / 10.00 分（置信度 95%）」。"
     "输入框仍然是空的——AI 不落分，这是 P1 的第一条护栏。"),
    ("03-采纳建议-逐问已填.png", "③ 采纳", "老师点「用」才填，且当场留痕",
     "4.0 / 6.0 填进各问、合计 10/10；右栏顶部立刻显示「本次将记为「采纳 AI 建议」」。"
     "该提示原先在评语框与保存按钮之间，1440 屏下正好在折叠线以下，截图验收时发现老师根本看不到，已上移。"),
    ("04-保存后-已人工录分.png", "④ 落库", "保存后状态 + 持久留痕同时可见",
     "状态「已人工录分」，标题右侧多一个「采纳过 AI 建议」的持久标记——一周后回头看，"
     "只有它能回答「这个分是我自己判的吗」。左栏 4/8 只增加 1 份：计数只认终态，不认 PENDING 占位行。"),
    ("05-双评开关-已开.png", "⑤ 双评开", "双评是显式开关，不是默认值",
     "双评要调两次模型、成本翻倍，所以默认关。勾选后才对同一份题发两路请求。"),
    ("06-双评结果-两模型分差.png", "⑥ 双评结果", "两个模型、两次总分、分差、阈值全摆出来",
     "deepseek-flash + deepseek-v4-pro：10 / 10 分，分差 0（阈值 2.000）。合并策略：取低分（保守）。"
     "两个模型都可用且分差在阈值内 → 直接采信；分歧则映射成「转人工复核」。"),
    ("07-答案聚类-分组.png", "⑦ 聚类", "4 组：写法相近 / 完全相同 / 未作答",
     "8 名学生 7 人作答，聚成 4 组（写法相近 4 人、完全相同 2 人、未作答 1 人、完全相同 1 人）。"
     "抽屉顶部写明「不提供按簇套分」——相似答案不等价于相同得分。"),
    ("08-聚类-成员与分散警示.png", "⑧ 分散警示", "同簇 6.00–10.00：标准可能有歧义",
     "第 1 组 3 份已批，分数 6.00–10.00 分散，出黄色提示「同一种写法给出了不同分数，可能是评分标准有歧义」。"
     "未批的学生显示「未批」而不是 0 分——这是同一类静默错分的又一处。"),
    ("09-独立计算题-进入.png", "⑨ 独立题", "一条评分记录都没有也能进",
     "第 2 题（8 分计算题）全班 0/8，主观题在教师动手前本来就没有评分行。"
     "「按坐标取建议」正是为这个最常见场景做的：后端先补一条 PENDING 空行，再挂建议。"),
    ("10-独立题-整题建议.png", "⑩ 整题建议", "独立题同样只给建议、不预填",
     "AI 建议 7 / 8.00（置信度 72%）+ 一句理由；得分框仍为空，老师要么自己填、要么点「用建议」再核对。"),
]

CAPTION_HEADER = "主观题逐评分点建议分 · 双评仲裁 · 答案聚类"
CAPTION_SUB = "P1 真实界面截图验收 · AI 只写建议字段，教师确认后才进终态"

EVIDENCE = [
    "护栏：AI 永不自动落主观题分 —— 建议写 score_points.ai_suggest，"
    "确认后才写 subs，采纳另记 ai_adopted（数据库三键隔离）",
    "回归：ai_guardrails 24/24 · subjective_suggest 50/50 · answer_cluster 23/23 · "
    "review_fixes 20 通过 0 失败 · crop_vision_input 19/19",
    "真实模型：机构 1 凭据（deepseek-flash + deepseek-v4-pro）实调，"
    "单次双评成本 0.0064 元；分差 0 落在阈值 2.000 内",
    "截图抓出并当场修掉：红警误报 / 白卷 UNSURE 被重贴成 UNKNOWN / "
    "左栏计数虚高 / 未批显示「0 分已批」/ 错误码字面值不符 / "
    "建议理由被挤成窄条 / 双评条被压成一条 / 采纳留痕落在折叠线以下",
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
  :root {{ --bg:#f5f7fb; --card:#fff; --text:#1f2937; --muted:#64748b; --line:#e2e8f0; --accent:#7c3aed; --accent-soft:#f5f3ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text); font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif; }}
  .wrap {{ max-width:1240px; margin:0 auto; padding:32px 24px 64px; }}
  header {{ background:linear-gradient(135deg,#4c1d95,#7c3aed 55%,#38bdf8); color:#fff; border-radius:18px; padding:32px; }}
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
<p>Edge 无头浏览器真实登录 → 点「AI 评分建议」→「用」→ 保存 → 开双评 → 取建议 → 开聚类 → 切第 2 题，逐步截图。2026-11-20</p>
<div class="evidence">{ev}</div></header>
<div class="grid">{''.join(cards)}</div>
<footer>演示数据：作业 3357 / 试卷 4283 / 第 1 题 97455（整题 2 小问 4+6）/ 第 2 题 97456（独立计算题 8 分）/ 8 名学生。<br>
造数与清理脚本幂等：prepare_p1_demo.py → reset_p1_demo.py，按固定标题与固定作答文本定位，可重复跑。</footer>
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
    d.rectangle([0, 0, W, header_h], fill="#4c1d95")
    d.text((40, 26), CAPTION_HEADER, font=font_t, fill="white")
    d.text((40, 74), CAPTION_SUB, font=font_s, fill="#ddd6fe")
    d.text((40, 106), "AI 只写 ai_suggest · 教师确认写 subs · 采纳留痕 ai_adopted",
           font=font_s, fill="#c4b5fd")
    y = header_h + 20
    for img, step, title, cap_lines, block_h in parts:
        d.rounded_rectangle([24, y, W - 24, y + block_h - 16], radius=12,
                            fill="white", outline="#e2e8f0")
        sw = _text_w(step, font_step) + 28
        d.rounded_rectangle([44, y + 20, 44 + sw, y + 56], radius=16, fill="#f5f3ff")
        d.text((58, y + 26), step, font=font_step, fill="#7c3aed")
        d.text((44 + sw + 16, y + 25), title, font=font_step, fill="#1f2937")
        iy = y + 70
        canvas.paste(img, (40, iy))
        cy = iy + img.height + 16
        for line in cap_lines:
            d.text((50, cy), line, font=font_cap, fill="#64748b")
            cy += 28
        y += block_h
    p = OUT / "P1-截图长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print("HTML:", build_html())
    print("长图:", build_long_image())
