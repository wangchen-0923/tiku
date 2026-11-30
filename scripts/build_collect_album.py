# -*- coding: utf-8 -*-
"""手机扫码采集（目标三）的截图画廊 + 说明长图（2026-11-21）。

截图全部来自真实浏览器操作：
  - `scripts/capture_collect_h5.js`：给无头 Edge 灌一段假摄像头画面
    （`make_fake_card_y4m.py` 造的 A4 假答题卡），手机视口 390×844
  - `scripts/capture_phone_entry.js`：PC 端「用手机拍」→ 二维码弹层
  - `scripts/verify_collect_insecure.js`：非安全连接分支

判据结果（脚本自检）：
  verify_anchor_detect.js  11 项（四角检测 + 本地质检）
  verify_collect_session.py 21 项（令牌作用域 / 去重 / 名册 / 姓名一致）
  capture_collect_h5.js      6 项（自动采集全链路）
  verify_collect_insecure.js 4 项（判据 6 的文案）
"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "collect"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

TITLE = "手机扫码采集 · 真实界面验收"
SUB = "扫描作业二维码 → 摄像头自动找四角 → 对准即拍 → 识别学号 → 挂到批次"

SHOTS = [
    ("pc_01_phone_qr.png", "入口",
     "PC 端「用手机拍」→ 二维码 + 三条前置提醒",
     "二维码放在扫描页而不是作业详情页：详情页上已经有「学生答题入口」的码，"
     "两个码并排，老师在讲台上举着手机很容易扫错。"
     "本机用 localhost 打开时，码里编的就是 127.0.0.1 —— 手机扫了只会指向手机自己，"
     "所以这里必须直接说「这个码手机扫不了」。"),
    ("h5_01_viewfinder.png", "取景",
     "打开即识别：四个角标围成的绿色四边形",
     "没有任何快门按钮。检测器每 120ms 跑一帧：降采样到长边 960 → Otsu 二值化 → "
     "连通域按面积/长宽比/实心度/腐蚀筛 → 每象限取「离画面中心最远」的那块 → "
     "几何校验（凸、内角 60–120°、对边比 ≤1.4、四边距边缘 ≥3%）。"),
    ("h5_02_captured.png", "自动拍",
     "连续 3 帧通过才抓拍，抓完立刻上传",
     "单帧通过就拍是这类功能最典型的翻车点：手一晃、画面里刚好有四个像角标的东西，"
     "就拍下一张糊的。抓拍用的是**通过判据的那一帧**本身，"
     "不让父组件再去 video 上重抓一次。"),
    ("h5_03_result.png", "结论",
     "识别结论直接回在卡片行上",
     "假卡上没人涂学号，所以正确结果是「学号没认出来，请指定学生」——"
     "不是「识别失败」。判断依据是 `student_id` 而不是 `status`："
     "`AUTO_OK` 只说明客观题批完了，学号区涂改时学生仍然为空。"),
    ("h5_04_roster.png", "指派",
     "学号认不出 → 从名册点一个人（只有姓名+学号）",
     "令牌能拿到的全部信息就是这张表：45 行姓名学号。没有分数、没有错题、"
     "没有手机号——采集码泄漏时能造成的损失被限制在「往这个批次传图」和"
     "「把这张卡指给某个人」两件事上。"),
    ("h5_05_assigned.png", "挂载",
     "指派完成：卡片行显示「学号 · 姓名 · 待复核」",
     "★ 这里抓出过一个恒为空的 bug：后端用 `getattr(user, 'name', '')` 取姓名，"
     "而 `User` 的字段叫 `real_name` —— 接口 200、页面不报错，只是永远只显示学号。"
     "现在 `verify_collect_session.py` 的 K12 逐条比对「手机端姓名 = 名册姓名」。"),
    ("h5_00_insecure.png", "判据6",
     "http 局域网访问：给出能照做的三句话，不是白屏",
     "手机浏览器只在 secure context 开放摄像头。这条判据的重点不是「提示一下」，"
     "而是**给出下一步**：换 https 域名 / 开隧道 / 改用电脑上传扫描件。"
     "`isSecureContext` 只认浏览器自己的判定——手写 localhost 白名单反而会"
     "让这条分支在验证时走不到。"),
]

KEY_NUMBERS = [
    ("检测画布", "长边 960（不是 480/640）：6mm 角标在 1080p 取景里只有 21px，"
                "降到 640 只剩 7px，降采样是区域平均，四个角标会随机丢一个"),
    ("选角策略", "每象限取「离画面中心最远」，不是「面积最大」："
                "答题卡的填涂框和角标在同一象限，按面积会选到题目区中间"),
    ("面积口径", "四角四边形占画面 14%–80%：它比纸面小一圈（页边距），"
                "直接套用「卡片 30%–90%」会把占满画面的卡判成「太远」"),
    ("长宽比口径", "角标四边形比例，不是纸张比例：A4 两者差 7.7%，"
                  "30mm 边距时差 10.5%，用纸张比例只剩 1.5% 余量会误报「拍太斜」"),
    ("权限边界", "一张采集令牌：传图 1 个批次 / 查 1 张卡 / 读只有姓名学号的名册；"
                "读不到分数、改不了分、跨批次一律拒"),
    ("去重", "同批次同 sha256 → 第二次返回同一张卡，不新建（K7 逐条验证）"),
    ("有效期", "签名式令牌 2 小时，零迁移；不可提前撤销（方案 D2 的取舍）"),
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
  ul.nums {{ list-style:none; margin:0; padding:0; display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:12px; }}
  ul.nums li {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; font-size:13px; }}
  ul.nums li b {{ display:block; color:var(--accent); margin-bottom:4px; font-size:13px; }}
  ul.nums li span {{ color:var(--muted); line-height:1.7; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); gap:22px; margin-top:22px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; }}
  .card-head {{ display:flex; align-items:center; gap:12px; padding:14px 18px; border-bottom:1px solid var(--line); }}
  .card-head h3 {{ margin:0; font-size:15px; }}
  .step {{ background:var(--accent-soft); color:var(--accent); border-radius:999px; padding:5px 12px; font-size:12px; font-weight:700; white-space:nowrap; }}
  .card img {{ width:100%; display:block; }}
  .card p {{ margin:0; padding:14px 18px; font-size:13px; color:var(--muted); line-height:1.75; }}
</style></head><body><div class="wrap">
<header><h1>{TITLE}</h1><p>{SUB}</p>
<p>作业「测试1020」· 手机视口 390×844 · 假摄像头 = 一张 A4 假答题卡（四角 6mm 黑块）</p>
<p>判据：检测 11 项 / 采集接口 21 项 / 全链路 6 项 / 非安全连接 4 项，全部通过</p></header>
<h2>关键口径</h2><ul class="nums">{nums}</ul>
<h2>逐条截图</h2>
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
        if _text_w(cur + ch, font) > max_w:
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
    header_h = 190
    parts = []
    for file, step, title, caption in SHOTS:
        if not (OUT / file).exists():
            continue
        img = Image.open(OUT / file).convert("RGB")
        ratio = min((W - 80) / img.width, 720 / img.height)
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
    d.text((40, 116), "检测 11 / 采集 21 / 全链路 6 / 非安全连接 4 —— 全部通过",
           font=font_s, fill="#bfdbfe")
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
    p = OUT / "手机采集-截图长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print(build_html())
    print(build_long_image())
