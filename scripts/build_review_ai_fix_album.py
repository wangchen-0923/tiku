# -*- coding: utf-8 -*-
"""阅卷页 AI 批改区 17 条修复的截图画廊 + 带说明长图（2026-11-21）。

数据取自 `scripts/capture_review_ai_fixes.js`（10 步真实操作）与
`scripts/capture_review_scroll.js`（4 个视口的右栏滚动专项）。
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "review_ai_fix_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

TITLE = "阅卷页 AI 批改区 · 17 条实测问题修复验收"
SUB = "取图链路瘦身 / 下一份顺序 / 左栏计数 / 复核移出 / 队列持久化 / 右栏错因与滚动"

SHOTS = [
    ("01-打开阅卷页-左栏题号与计数.png", "问题 1", "打开阅卷页：左栏、首份全部就绪",
     "打开一道题不再「跑整份名单 + 逐个现生成切图」：取一张图现在是 4 条只读 SQL、0 次写库、约 22ms（首张冷启动 1.07s）。"
     "页面打点：左栏 0.69s、首份名单 1.98s 就绪。"),
    ("04-AI批改窗口-已批改待复核跳过.png", "问题 1.1–1.7", "AI 批改窗口：学号姓名一行、文字识别、置信度分色",
     "学号在前姓名在后固定间距；「AI 认作」改为「文字识别」；置信度按数值连续渐变（55% 偏黄、85% 偏绿、95% 更绿）；"
     "底部统计改为「已批改 / 待复核 / 跳过」，删掉了「本题批完：直接给分 17 份…」整句。"),
    ("05-队列查看-预览同步.png", "问题 6", "队列点「查看」→ 预览同步切到那一份",
     "队列第一行永远是当前批改的那一份（左 2px 主色条 + 淡底高亮），已完成的自动往后排；点任意一行的「查看」，中栏立刻切过去。"),
    ("06-刷新后-队列恢复.png", "问题 1.8", "F5 刷新：队列不丢，并按下库内真实状态对齐",
     "任务记录永久保留（不设过期）；刷新后 23 行队列原样回来，状态行「已终止 · 批完 19/23」。"
     "对齐只改结论型状态：库里终态→已批改、NEEDS_REVIEW→待复核，而「本次没送模型」的跳过行保持跳过。"),
    ("07-筛选待复核.png", "问题 5 / 1.5", "筛选项术语：全部 / 未批 / 待复核",
     "三态筛选与中栏筛选文案统一为「全部 / 未批 / 待复核」；左栏徽标同步显示「待复核 N」，可点它直接筛出这几份。"),
    ("08-待复核下查看已批改-自动切回全部.png", "问题 5", "待复核筛选下点已批改任务：自动切回「全部」，不报错",
     "以前这里弹「不在当前筛选结果里」，老师理解为报错。现在筛选被动让位：切回全部并定位到那一份，无任何错误提示。"),
    ("09-复核保存后-留本题-徽标减一.png", "问题 2 / 3 / 4", "「保存并下一位」：留在本题，待复核 9→8，计数 10→11",
     "保存后提示「已复核：从待复核移出（本题还剩 8 份）」；左栏徽标与计数立刻减/加（不再等整批结束）；"
     "下一位仍是本题的下一份待复核，不会跳到下一题。"),
    ("10-连按Enter11次-仍是同一题.png", "问题 2", "连按 Enter 11 次：全程停在第 33 题，且真的落分",
     "题号序列 11 次全部是「第 33 题」，计数从 0/23 递增到 10/23 —— 既没有换题，也不是「按键被吞掉」的假绿。"),
    ("02-右栏-常见错因四类（按题型排序）.png", "问题 2.1", "常见错因：四类，按题型排序 + 折叠",
     "填空题把「概念混淆 / 规则遗忘 / 审题偏差」推到前三，计算题把「计算错误」推第一；第四类收进「更多（1）」。"
     "只排序与折叠、不隐藏 —— 主观题也会算错，删掉选项会让这类错因永远统计不到。"),
    ("03-右栏-滚到最底部.png", "问题 2.2", "右栏可滚到底（1440×900）",
     "右栏改成「栏内滚动」：`.score` 设 overflow:auto，栅格行高固定 minmax(0,1fr)，滚的是评分栏本身而不是整页。"),
    ("20-右栏滚动-1440x620.png", "问题 2.2", "视口压到 1440×620：内容溢出时能滚到底",
     "scrollHeight 433 / clientHeight 342，溢出 91px，滚到底可见「答案与解析」全段 —— 这才是「内容多也能看」的实证。"),
    ("11-1024窄屏-右栏滚到底.png", "问题 2.2", "1024 窄屏：右栏有可见高度（不再被压成 32px）",
     "窄屏三栏竖排时放掉了 max-height/overflow，右栏高度 561px 且独立滚动；上一版这里只有 32px，内容根本露不出来。"),
]

#: 从步骤记录里抽出来的实测数字（steps.json 由截图脚本写）
KEY_NUMBERS = [
    ("取一张图", "4 条只读 SQL · 0 次写库 · 22ms（首张冷启动 1.07s）"),
    ("题内换一份", "386–395ms（含取图与渲染）"),
    ("打开阅卷页", "左栏 0.69s / 首份名单 1.98s 就绪"),
    ("复核保存", "待复核 9→8、计数 10→11、提示「已复核：从待复核移出」"),
    ("连按 Enter", "11 次全停在同一题，计数 0/23→10/23"),
    ("刷新恢复", "23 行队列全回，状态行「已终止 · 批完 19/23」"),
    ("右栏滚动", "1440×620：433/342 可滚到底；1024：561px 可见高度"),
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
            steps.append(
                f"<tr><td>{'✅' if r.get('ok') else '❌'}</td>"
                f"<td>{html.escape(r.get('name') or '')}</td></tr>")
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
<p>测试1020 · 2507数控1 · 作业 3277 · 真实登录 + 真实点击 + 真实按键截图，非示意图</p></header>
<h2>实测数字</h2><ul class="nums">{nums}</ul>
<h2>操作步骤（脚本自检）</h2>
<table class="steps">{''.join(steps)}</table>
<h2>逐条截图</h2>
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
    p = OUT / "阅卷AI批改修复-截图长图.png"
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
