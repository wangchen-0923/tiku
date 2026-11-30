# -*- coding: utf-8 -*-
"""批次 A 验收：教师 vs 平台管理员对比画廊 + 对照长图。"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "perm_a_screens"

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

ROWS = [
    ("teacher-01-home.png", "admin-01-home.png", "① 首页概览",
     "教师：6 张卡片 5 张「已清空」，待仲裁 0、题库 0 题。",
     "管理员：待仲裁 8 张（自己名下），题库 1987 题、可组卷 1946。"),
    ("teacher-02-mark-difficulty.png", "admin-02-mark-difficulty.png", "② 难度打标",
     "教师：进度 0 / 0，空状态提示「题库还没有题目」。",
     "管理员：1986 / 1987，剩余 1 道（刚归库的演示题）。"),
    ("teacher-03-mark-knowledge.png", "admin-03-mark-knowledge.png", "③ 知识点补标",
     "教师：每个知识点 0 题，缺口 465，与首页卡片一致。",
     "管理员：知识点 13 题等真实题数，缺口 222，与首页卡片一致。"),
    ("teacher-04-scan.png", "admin-04-scan.png", "④ 答题卡扫描",
     "教师：未选作业时为空的初始态。",
     "管理员：同样为空——队列按作业加载，顶部待仲裁 8 张见首页。"),
]


def build_html() -> Path:
    blocks = []
    for lt, rt, title, lc, rc in ROWS:
        blocks.append(f"""
    <section class="row">
      <h2>{title}</h2>
      <div class="pair">
        <figure>
          <figcaption class="tag tag--t">教师（施培如）</figcaption>
          <img src="{lt}" alt="{title} 教师侧">
          <p>{lc}</p>
        </figure>
        <figure>
          <figcaption class="tag tag--a">平台管理员（admin）</figcaption>
          <img src="{rt}" alt="{title} 管理员侧">
          <p>{rc}</p>
        </figure>
      </div>
    </section>""")

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>批次 A 验收 · 资产权限收窄</title>
<style>
  :root {{ --line:#e6e8ec; --ink:#1f2430; --sub:#6b7280; --bg:#f6f7f9; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:36px 40px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif; }}
  h1 {{ font-size:26px; margin:0 0 6px; }}
  .lead {{ color:var(--sub); margin:0 0 28px; max-width:900px; }}
  .row {{ background:#fff; border:1px solid var(--line); border-radius:14px;
          padding:18px 20px 22px; margin-bottom:22px; }}
  .row h2 {{ font-size:17px; margin:0 0 14px; }}
  .pair {{ display:grid; grid-template-columns:1fr 1fr; gap:18px; }}
  figure {{ margin:0; }}
  figcaption.tag {{ display:inline-block; font-size:12px; font-weight:700;
                    padding:3px 10px; border-radius:999px; margin-bottom:8px; }}
  .tag--t {{ background:#eef2ff; color:#3730a3; }}
  .tag--a {{ background:#fff7ed; color:#9a3412; }}
  figure img {{ width:100%; border:1px solid var(--line); border-radius:10px; display:block; }}
  figure p {{ margin:8px 0 0; color:#374151; font-size:13px; }}
  .note {{ background:#fff; border:1px solid var(--line); border-left:4px solid #4338ca;
           border-radius:10px; padding:14px 18px; margin-bottom:22px; }}
  .note b {{ color:#4338ca; }}
</style></head><body>
  <h1>批次 A 验收 · 资产权限收窄</h1>
  <p class="lead">同一套后端、同一个机构，仅切换登录账号。左列是教师，右列是平台管理员（admin）。
     验收目标是「教师看不到平台账户的任何数据」，同时「管理员的日常视图也不与教师数据混合」。</p>
  <div class="note">
    <b>判据：</b>教师侧的待仲裁答题卡、难度打标队列与进度、知识点题数、扫描批次<b>全部为 0</b>；
    管理员侧保持原有数字且与首页卡片逐一对应。两列中同一张卡片/同一个统计的
    <b>数字来源是同一份查询</b>（首页卡片与列表同源，已用接口断言核对）。
  </div>
  {''.join(blocks)}
</body></html>"""
    path = OUT / "index.html"
    path.write_text(html, encoding="utf-8")
    return path


def build_long_image() -> Path:
    """左右对照长图：一行一组，左教师右管理员。"""
    pad, gap, header = 28, 16, 76
    cols = []
    for lt, rt, title, lc, rc in ROWS:
        cols.append((Image.open(OUT / lt), Image.open(OUT / rt), title, lc, rc))

    width = 1560
    colw = (width - pad * 2 - gap) // 2
    heights = []
    for li, ri, *_ in cols:
        h = int(li.height * colw / li.width)
        heights.append(h)

    total_h = header + sum(h + 84 + gap for h in heights) + pad
    canvas = Image.new("RGB", (width, total_h), "#f6f7f9")
    d = ImageDraw.Draw(canvas)
    f_title = ImageFont.truetype(FONT_BOLD, 26)
    f_h = ImageFont.truetype(FONT_BOLD, 19)
    f_c = ImageFont.truetype(FONT_REG, 15)

    d.text((pad, 24), "批次 A 验收 · 教师 vs 平台管理员", font=f_title, fill="#1f2430")

    y = header
    for (li, ri, title, lc, rc), h in zip(cols, heights):
        d.text((pad, y), title, font=f_h, fill="#111827")
        y += 30
        for img, x, cap in ((li, pad, lc), (ri, pad + colw + gap, rc)):
            canvas.paste(img.resize((colw, h)), (x, y))
            # 说明文字按宽度折行
            line, ly = "", y + h + 8
            for ch in cap:
                if d.textlength(line + ch, font=f_c) > colw - 8:
                    d.text((x, ly), line, font=f_c, fill="#4b5563")
                    line, ly = ch, ly + 22
                else:
                    line += ch
            if line:
                d.text((x, ly), line, font=f_c, fill="#4b5563")
        y += h + 84 + gap

    out = OUT / "batch-a-compare.png"
    canvas.save(out, quality=92)
    return out


if __name__ == "__main__":
    print(build_html())
    print(build_long_image())
