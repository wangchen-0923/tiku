# -*- coding: utf-8 -*-
"""V-173 验收相册：知识点统计口径只看「自己的树」。

★ 混合本地与服务端两组截图：
  - 本地（`artifacts/kp_scope_screens/`）有**多位教师**，能看出收窄前后差别
    （教师名下 262 个自有节点 vs 全校 729）；
  - 服务器（`artifacts/kp_scope_screens_server/`）是**真机经 nginx**，
    证明上线后的页面确实在跑新代码（课程下拉 + 按课程缺口）。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
LOCAL = ROOT / "artifacts" / "kp_scope_screens"
SERVER = ROOT / "artifacts" / "kp_scope_screens_server"
OUT = ROOT / "artifacts" / "kp_scope_album"

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"

#: (源目录, 文件名, 相册内文件名, 标题, 说明)
SHOTS = [
    (SERVER, "admin-01-kp-mark.png", "server-01-kp-mark.png",
     "① 真机 · 教师的补标页：课程由下拉选，左栏是自己的树",
     "课程下拉「机械基础」，右侧「只列出你课程树里的知识点（262 个）」；"
     "每个知识点带真实题量。修前这里写死 courseId=1，读的是平台账户的公共课程。"),
    (LOCAL, "teacher-01-kp-mark.png", "local-01-teacher-kp.png",
     "② 本地 · 教师账号：课程是「机械基础·我的」（他自己的挂载副本）",
     "顶部「知识点一道题都没有 262」只算他自己的树。修前同一位置是全校 465。"),
    (LOCAL, "empty-teacher-01-kp-mark.png", "local-02-empty.png",
     "③ 一位没有课程的教师：空态而不是别人的树",
     "「你还没有自己的课程树」+ 说明「补标只能挂到自己课程里的知识点」+ 去知识体系管理。"
     "修前这种账号会直接看到平台账户的 262 个知识点。"),
    (LOCAL, "teacher-02-home.png", "local-03-home.png",
     "④ 概览（首页）：无题知识点只数自己的树",
     "卡片 262 = 他自己的全部节点（挂载副本一条题都还没有），"
     "与补标页顶部、与 health 三处同一个数。"),
    (LOCAL, "teacher-03-knowledge-health.png", "local-04-health.png",
     "⑤ 知识库健康度：262 个知识点 / 1184 条条目 / 262 零题",
     "修前是全校的 465 个知识点 / 1998 条条目 —— 数字真实，但那不是他的资产。"),
    (SERVER, "admin-02-home.png", "server-02-home.png",
     "⑥ 真机 · 平台账户自己的概览：无题知识点 222",
     "服务器上 465 个节点全归 admin，所以按人与按全校数字相同（465/222），"
     "这是预期；差异要用本地「教师 + 挂载副本 + 公共库」的库才看得出来。"),
]

FLOW = [
    "server-01-kp-mark.png",
    "local-02-empty.png",
    "local-03-home.png",
    "local-04-health.png",
]


def _copy() -> list[tuple[str, str, str]]:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for src_dir, src, dst, title, desc in SHOTS:
        shutil.copyfile(src_dir / src, OUT / dst)
        rows.append((dst, title, desc))
    return rows


def build_html(rows) -> Path:
    blocks = "\n".join(
        f"""
    <section class="row">
      <h2>{title}</h2>
      <p class="desc">{desc}</p>
      <img src="{name}" alt="{title}">
    </section>""" for name, title, desc in rows
    )

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>V-173 验收 · 知识点统计只算自己的树</title>
<style>
  :root {{ --line:#e6e8ec; --ink:#1f2430; --sub:#6b7280; --bg:#f6f7f9; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:36px 40px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif; }}
  h1 {{ font-size:26px; margin:0 0 6px; }}
  .lead {{ color:var(--sub); margin:0 0 22px; max-width:980px; }}
  .note {{ background:#fff; border:1px solid var(--line); border-left:4px solid #b42318;
           border-radius:10px; padding:14px 18px; margin-bottom:22px; }}
  .note b {{ color:#b42318; }}
  .row {{ background:#fff; border:1px solid var(--line); border-radius:14px;
          padding:18px 20px 22px; margin-bottom:22px; }}
  .row h2 {{ font-size:17px; margin:0 0 6px; }}
  .row .desc {{ color:#4b5563; font-size:13px; margin:0 0 12px; }}
  .row img {{ width:100%; border:1px solid var(--line); border-radius:10px; display:block; }}
  code {{ background:#f3f4f6; padding:1px 6px; border-radius:4px; font-size:12px; }}
</style></head><body>
  <h1>V-173 验收 · 知识点统计只算自己的树</h1>
  <p class="lead">批次 B 把「一棵全校共用的树」改成「每人一棵树」，写入与列表都按人收窄了，
     但统计只改了分子（题），分母（知识点）还是全校。这一轮把四处一起收：
     <code>kp_gap</code>、<code>workbench</code> 无题卡、<code>health</code>、
     <code>coverage_report / review_queue</code>；前端补标页也不再写死课程 id。</p>
  <div class="note">
    <b>判据（verify_kp_scope_fix.py 12/12）：</b>
    教师缺口分母 == 自己名下节点数；用公共课程 id 问 → 0/0；
    首页卡 == 补标缺口 == 健康度三处同数；不传 scope_user 仍是全校（兼容旧调用）；
    对别人树上的知识点取候选 → <b>403</b> 且文案指向课程归属。
    <br>
    <b>真机核对：</b>服务器 <code>kp-queue</code> gap 465/222、<code>health</code> 465、
    <code>workbench</code> 222 —— 三处一致。
  </div>
  {blocks}
</body></html>"""
    path = OUT / "index.html"
    path.write_text(html, encoding="utf-8")
    return path


def build_long_image() -> Path:
    pad, gap, header = 24, 14, 72
    width = 1360
    inner = width - pad * 2
    imgs = []
    for name in FLOW:
        im = Image.open(OUT / name).convert("RGB")
        h = int(im.height * inner / im.width)
        imgs.append(im.resize((inner, h)))

    total_h = header + sum(im.height + gap for im in imgs) + pad
    canvas = Image.new("RGB", (width, total_h), "#f6f7f9")
    d = ImageDraw.Draw(canvas)
    f = ImageFont.truetype(FONT_BOLD, 24)
    d.text((pad, 22), "V-173 · 补标/概览/健康度 只看自己的树", font=f, fill="#1f2430")

    y = header
    for im in imgs:
        canvas.paste(im, (pad, y))
        y += im.height + gap
    out = OUT / "kp-scope-flow.png"
    canvas.save(out, quality=90)
    return out


if __name__ == "__main__":
    rows = _copy()
    print(build_html(rows))
    print(build_long_image())
