# -*- coding: utf-8 -*-
"""AI 批改区（停靠版）截图 → HTML 画廊 + 长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "ai_dock_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (
        "01-停靠入口-预览在上AI区在下.png", "① 位置",
        "AI 区在答题图下方，不再压住预览",
        "同一屏同时看得见图和队列：预览在上、AI 区在下（300px，可拖到 560px）。"
        "顶部「满分 2.00 分 · 18 份」是本题真实待批数 —— 旧版停靠区这里写「满分 0 分」，"
        "因为配分只在开批时才写进状态。空状态也不再是「这道题没有可批改的学生」，"
        "而是「点『开始批改本题』，按名单顺序批 18 份」。",
    ),
    (
        "02-跟随预览-实时识别与判分.png", "② 跟随",
        "批到谁，中栏就显示谁；识别内容逐份可见",
        "队列派发前先切预览：中栏是「25251407 陈乙哲 · 第 4/23 份」，"
        "顶栏徽标「AI 正在判 陈乙哲」。逐份行里写着 AI 认作「70」、置信 90%、"
        "11.2s、转人工复核，理由「横线下方被裁切的笔画属于相邻题号……转录疑似不完整」。"
        "已跳过的行标「本次没送模型」—— 跳过 ≠ 认不出来，这一份压根没花钱。",
    ),
    (
        "03-已暂停-手上这份批完才停.png", "③ 暂停",
        "暂停不打断手上这份，界面把这句话写出来",
        "点暂停后进度停在「已暂停，剩余 16 份」，提示写明「正在识别的那一份会批完"
        "（请求已经发出去了，中断只会白花一次钱），之后不再派新的」。"
        "「继续」变成主按钮；终止同理，也是等手上这份落地。",
    ),
    (
        "04-收起态-进度与暂停终止仍在.png", "④ 收起",
        "收起 ≠ 停止：36px 窄条上进度与命令都在",
        "收起后预览立刻变高，占满原来 AI 区的位置。窄条上是「● AI 批改 · 第 31 题 "
        "填空题 已暂停 · 剩余 16 份」+ 继续 / 终止 / 展开，橙色点表示已暂停、"
        "蓝色脉动表示在跑。这就是「后台批改」的正确形态 —— 原来的右下角浮条"
        "因为和页面元素总打架已经删掉。",
    ),
    (
        "05-批完-自动切下一题.png", "⑤ 切题",
        "批完自动切下一题，但不自动开批下一题",
        "本题 18 份跑完：7 份直接给分、11 份转人工、5 份跳过。左栏高亮已自动切到"
        "第 32 题（0/23），第 31 题挂着「待复核 13」（13/23）。底部写明"
        "「本题批完……已切到第 32 题（还有 23 份未批）」并给出「继续批第 32 题（23 份）」"
        "—— 切题是老师要的，开批下一题会花没被批准的钱。",
    ),
    (
        "06-结束态-只看转人工的这N份.png", "⑥ 待复核",
        "「只看转人工的 11 份」真的筛得出人",
        "点下去会切回刚批完那道题并只筛待复核：中栏变成「第 31 题 · 第 1/13 份」，"
        "筛选框是「只看待复核」，左栏第 31 题仍是 13/23。这是待复核四个入口之一，"
        "另外三个是左栏徽标、三态筛选、队列行内「查看」。"
        "（旧版这个按钮筛的是「当前题」—— 而批完已自动切到下一题，点了列表是空的。）",
    ),
    (
        "07-主观题-同一队列另一种链路.png", "⑦ 主观题",
        "主观题共用同一套队列，只是后端换了条链路",
        "满分 10 分、4 份待批，页签多一个「评分建议」。右栏逐问给分照旧，"
        "AI 建议以「AI 建议 4 / 4 · 用建议」的注解形式贴在分数框下 —— 它属于"
        "输入框，不属于队列，所以没有搬进 AI 区。",
    ),
    (
        "08-主观题-双评后落分或转人工.png", "⑧ 双评",
        "双评通过就落分，不通过就转人工，都在这一个队列里",
        "队列 4 份跑完：3 份直接给分（双评两模型一致才落分）、1 份转人工；"
        "另有 4 份已定稿，直接跳过不覆盖。花费 ¥0.04。转人工那份写着"
        "「双评两次调用均未成功」；给分那份写着「各问 3/4 · 6/6」。"
        "落分的分值与理由写进 score_points.ai_auto（模型、prompt 版本、置信度、"
        "分差、call_log_id），审计动作 score_result.ai_auto，graded_by 为空 ——"
        "机器不冒充人。",
    ),
]

CAPTION_HEADER = "AI 批改区（停靠版）· 能看见、能跟随、能收起、能转人工"
CAPTION_SUB = "预览在上、AI 区在下；批到谁就切到谁；收起成窄条照样能暂停"

EVIDENCE = [
    "为什么停靠而不是弹窗：旧版 780px 弹窗直接压在答题图上，老师看不到图只能盲信分数；"
    "而「批到谁」只发生在清单里，页面完全不动，于是「AI 在判谁」和「眼前这张图是谁」经常不是同一个人",
    "收起 ≠ 停止：只是把高度压成 36px 窄条，进度与暂停/终止仍在条上；"
    "右下角浮条因此删掉（它和页面元素总打架）",
    "暂停 / 终止的真实语义都是「手上这份批完就不再派新的」：请求已发出，"
    "中断拿不到结果而钱照扣，界面必须把这句话写出来",
    "已定稿（教师确认 / 教师修改 / 人工录入）无论怎么点都不覆盖；"
    "已批过的默认跳过，要重批必须勾「重批已批过的」——不重复花钱",
    "待复核有四个入口：左栏「待复核 N」徽标 / 中栏三态筛选 / 结束态「只看转人工的 N 份」"
    "/ 队列行内「查看」；它不是「未批」的一种，混在一起等于没有入口",
    "主观题与填空共用一条前端队列、一套结果契约（AiGradeResult），"
    "差别只在后端：填空走转录+判等，主观题走双评+置信度闸门",
]


def build_html() -> Path:
    cards = []
    for file, step, title, caption in SHOTS:
        cards.append(f"""
        <article class="card">
          <div class="card-head"><span class="step">{html.escape(step)}</span>
          <h3>{html.escape(title)}</h3></div>
          <a href="{html.escape(file)}" target="_blank">
          <img src="{html.escape(file)}" alt="{html.escape(title)}" loading="lazy"></a>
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
<p>Edge 无头浏览器真实登录 → 作业 3277 第 31 题（填空，18 份待批）→ 开批 / 跟随 / 暂停 / 收起 / 批完切题 / 只看转人工；
再切到作业 3357 第 1 题（简答，4 份待批）→ 双评落分。2026-11-21</p>
<div class="evidence">{ev}</div></header>
<div class="grid">{''.join(cards)}</div>
<footer>演示数据：作业 3277（填空副本，第 31 题 = 卷面题 4504，标答 `70—80`、2 分）/ 23 名已交卷学生；
作业 3357（演示作业 P1，第 1 题 = 卷面题 97455，简答 10 分，标答以「参考解答」给出）。<br>
重放：<code>python scripts/prepare_ai_dock_demo.py</code> 复位演示数据 → <code>node scripts/capture_ai_dock.js</code>。</footer>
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
    header_h = 150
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
    d.text((40, 26), CAPTION_HEADER, font=font_t, fill="white")
    d.text((40, 74), CAPTION_SUB, font=font_s, fill="#93c5fd")
    d.text((40, 106), "停靠不遮挡 · 批到谁切到谁 · 收起=后台跑 · 待复核四个入口",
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
    p = OUT / "AI批改区停靠版-截图长图.png"
    canvas.save(p)
    return p


if __name__ == "__main__":
    print("HTML:", build_html())
    print("长图:", build_long_image())
