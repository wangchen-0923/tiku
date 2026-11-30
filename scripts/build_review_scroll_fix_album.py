# -*- coding: utf-8 -*-
"""阅卷页右栏滚动 · 返工验收画廊 + 长图（2026-11-21）。

数据来自 `scripts/capture_review_scroll_fix.js`（同一次渲染内注入旧规则做对照）
与 `scripts/verify_review_page_scroll.js`（6 个视口的整页/栏内滚动断言）。
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "review_scroll_fix"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

TITLE = "阅卷页右栏滚动 · 根因与修复"
SUB = "整页多出 8px 滚动条 + flex 把「答案与解析」压成 2px —— 两个独立缺陷，一起修掉"

SHOTS = [
    ("01-修前-整页溢出8px-1440x900.png", "修前",
     "整页 908 / 900：多出 8px 滚动条",
     "把旧规则 `height: calc(100vh - 96px)` 注入回去复现。布局实际给的是 "
     "`100vh - 56(顶栏) - 48(内边距)`，写 96 比可用高度多 8px：`.review` 被 overflow:hidden "
     "兜住，这 8px 顶高了 `.zf-main`，整页出现一条几乎看不见的滚动条 —— 滚轮一动三栏整体抖，"
     "老师感知到的就是「右栏在跟着页面滚」。图右下角「答案与解析」只剩一条边。"),
    ("02-修后-整页正好一屏-1440x900.png", "修后",
     "整页 900 / 900：不再有页面级滚动",
     "高度改用布局令牌 `calc(100vh - --zf-layout-topbar - 2 × --zf-layout-page-padding)`，"
     "与 `.zf-topbar` / `.zf-main` 共用同一来源；同时 `.score > * { flex: none }` 让右栏各块按内容排布。"
     "底部快捷键条完整落在窗口内，页面无滚动条。"),
    ("03-修后-右栏未滚动-1440x620.png", "返工点 1",
     "1440×620（笔记本半屏）：顶部「得分」正常",
     "矮屏下整页仍是 620/620 不滚；右栏内容 644 > 可视 334，滚动由 `.score` 自己承担。"),
    ("04-修后-右栏滚到底-1440x620.png", "返工点 2",
     "右栏滚到底：scrollTop 310，atBottom = true",
     "真实滚轮滚动后到底。修前这一步是「滚也看不到」——浏览器先把高度 213px 的 `.refbox` "
     "压成 2px（只剩两条边框），滚动区里根本没有它。现在它完整参与滚动。"),
    ("04b-修后-右栏滚到底-无数据条-1440x620.png", "返工点 2",
     "无遮挡版：底部露出参考答案与「有误？更正」",
     "同一位置去掉数据条重拍：`答案与解析 → 70~80/70-80/70到80 → 有误？更正` 全部可见，"
     "滚动条滑块已到最底。"),
    ("05-修后-窄屏右栏有可见高度-1024x800.png", "窄屏",
     "1024：允许整页滚，右栏有 600px 可见高度",
     "≤1200 三栏竖排，整页滚动是预期行为；右栏不再被压成一条，内容完整。"),
]

KEY_NUMBERS = [
    ("整页 scrollHeight / clientHeight", "修前 908 / 900（溢出 8px）→ 修后 900 / 900"),
    ("右栏「答案与解析」高度", "修前 2px（被 flex 压扁）→ 修后 213px"),
    ("1440×620 右栏", "内容 644 / 可视 334，滚到底可见参考答案"),
    ("真实滚轮滚动 10 次", "window.scrollY 恒为 0（整页不动）"),
    ("多视口断言", "1440×900 / 760 / 620 / 1920×1080 / 1366×768 / 1024×800 全过"),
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
    rows = []
    rp = OUT.parent / "review_ai_fix_screens" / "scroll-fix-report.json"
    if rp.exists():
        data = json.loads(rp.read_text(encoding="utf-8"))
        for r in data.get("rows", []):
            rows.append(
                "<tr>"
                f"<td>{html.escape(r['viewport'])}</td>"
                f"<td>{r['pageSH']} / {r['pageCH']}</td>"
                f"<td>{'是' if r['pageScrollable'] else '否'}</td>"
                f"<td>{r['pageYAfterWheel']}</td>"
                f"<td>{r['scoreSH']} / {r['scoreCH']}</td>"
                f"<td>{'是' if r['canScroll'] else '否'}</td>"
                f"<td>{'是' if r['scrolledToBottom'] else '否'}</td>"
                "</tr>")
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
  header p {{ margin:6px 0; opacity:.94; font-size:14px; line-height:1.8; }}
  h2 {{ margin:34px 0 14px; font-size:19px; }}
  ul.nums {{ list-style:none; margin:0; padding:0; display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:12px; }}
  ul.nums li {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; font-size:13px; }}
  ul.nums li b {{ display:block; color:var(--accent); margin-bottom:4px; font-size:13px; }}
  ul.nums li span {{ color:var(--muted); line-height:1.7; }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:12px; overflow:hidden; font-size:13px; }}
  th, td {{ padding:9px 12px; border-bottom:1px solid var(--line); text-align:left; color:var(--muted); }}
  th {{ background:#f8fafc; color:var(--text); font-weight:600; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(380px,1fr)); gap:22px; margin-top:22px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:14px 18px; border-bottom:1px solid var(--line); }}
  .card-head h3 {{ margin:0; font-size:15px; }}
  .step {{ background:var(--accent-soft); color:var(--accent); border-radius:999px; padding:5px 12px; font-size:12px; font-weight:700; white-space:nowrap; }}
  .card img {{ width:100%; display:block; }}
  .card p {{ margin:0; padding:14px 18px; font-size:13px; color:var(--muted); line-height:1.8; }}
</style></head><body><div class="wrap">
<header><h1>{TITLE}</h1><p>{SUB}</p>
<p>测试1020 · 2507数控1 · 作业 3277 · 真实登录进入阅卷页；修前用注入旧规则复现，修后即当前代码</p></header>
<h2>实测数字</h2><ul class="nums">{nums}</ul>
<h2>多视口断言（整页 / 右栏）</h2>
<table><thead><tr><th>视口</th><th>整页 SH/CH</th><th>整页可滚</th><th>滚轮后 scrollY</th><th>右栏 SH/CH</th><th>栏内可滚</th><th>能滚到底</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<h2>逐张对照</h2>
<div class="grid">{''.join(cards)}</div>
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
        img = img.resize((int(img.width * ratio), int(img.height * ratio)), Image.LANCZOS)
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
        d.rounded_rectangle([24, y, W - 24, y + block_h - 16], radius=12, fill="white", outline="#e2e8f0")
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
    p = OUT / "阅卷页右栏滚动-对照长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print("HTML:", build_html())
    print("长图:", build_long_image())
