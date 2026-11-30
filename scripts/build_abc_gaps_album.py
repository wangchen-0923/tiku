# -*- coding: utf-8 -*-
"""批次 A/B/C 复核验收相册。

★ 混合本地与服务端两组：
  - 本地有多位教师与自己的课程树，能看出「管理员只看自己」的差别
    （全库 1993 道 / 自己 3 道 / 某教师 6 道）；
  - 服务器是真机经 nginx，证明上线后页面确实在跑新代码
    （admin 1946 道可组卷，与库里自己的题数一致）。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
LOCAL = ROOT / "artifacts" / "abc_gaps_screens"
SERVER = ROOT / "artifacts" / "abc_gaps_screens_server"
OUT = ROOT / "artifacts" / "abc_gaps_album"

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"

SHOTS = [
    (LOCAL, "admin-01-questions-own-only.png", "01-local-admin-questions.png",
     "① 本地 · 管理员题库：只剩自己的（不是全校 1993 道）",
     "修前走 `scope_queryset`，ORG_ALL 等于「本校全部」—— 管理员打开题库"
     "看到 1993 道，其中只有 3 道是他自己的。现在默认只看自己（这里 1 条是"
     "因为默认勾着「只看可组卷」，另有 2 道草稿）。看别人去资产管理页。"),
    (LOCAL, "admin-04-assets-teacher-detail.png", "02-local-admin-assets.png",
     "② 本地 · 资产管理页：显式选一位教师，才看得到他的资产",
     "右侧「只读视图：下列内容均为该教师创建，本页不提供修改入口」，"
     "汇总 6 题目 / 1 试卷 / 0 作业 / 1 课程 / 0 班级。"
     "写操作实测 403：「该题目属于其他教师，资产管理页只支持查看」。"),
    (LOCAL, "teacher-02-download-bind.png", "03-local-download-bind.png",
     "③ 本地 · 下载公共题：把原题考点映射到自己的树上（D6）",
     "修前这里只有「选课程」，且前端读的是后端早已删除的 `unmapped_node_codes`"
     "—— `.length` 抛错被 catch 吞掉，界面报「下载失败」而题其实建好了（V-176）。"
     "现在是两步：选课程 → 每个原题考点选一个自己的节点，不选也能下载。"),
    (LOCAL, "teacher-01-public-bank.png", "04-local-public-bank.png",
     "④ 本地 · 公共题库：唯一动作是「下载到本校」",
     "公共题不能直接组卷（决策 3），必须先下载成自己的副本再过审。"),
    (SERVER, "admin-01-questions-own-only.png", "05-server-admin-questions.png",
     "⑤ 真机 · 管理员题库 1946 道可组卷 / 40 道待审",
     "服务器上只有 admin 一个活跃账号，所以「按人」与「按全库」数字相同 ——"
     "这是预期，不是收窄没生效。差异要用本地「管理员 + 教师 + 历史账号」的库才看得出来。"),
    (SERVER, "admin-04-assets-teacher-detail.png", "06-server-admin-assets.png",
     "⑥ 真机 · 资产管理页：选到唯一一位教师（名下 0 资产）",
     "空态写的是「这位教师名下还没有题目」，而不是一片空白 ——"
     "「他没有资产」与「页面坏了」必须能分清。"),
    (SERVER, "admin-02-papers-own-only.png", "07-server-admin-papers.png",
     "⑦ 真机 · 管理员试卷：12 张，全部是自己组的",
     "收窄没有误伤线上：管理员自己的卷一张不少。"),
]

FLOW = [
    "01-local-admin-questions.png",
    "02-local-admin-assets.png",
    "03-local-download-bind.png",
    "05-server-admin-questions.png",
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
<title>批次 A/B/C 复核 · 遗漏项与修复后的界面</title>
<style>
  :root {{ --line:#e6e8ec; --ink:#1f2430; --sub:#6b7280; --bg:#f6f7f9; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:36px 40px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif; }}
  h1 {{ font-size:26px; margin:0 0 6px; }}
  .lead {{ color:var(--sub); margin:0 0 22px; max-width:1000px; }}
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
  <h1>批次 A/B/C 复核 · 遗漏项与修复后的界面</h1>
  <p class="lead">批次 C 完成后按方案逐条核对 A/B/C，补了四处遗漏：
    管理员日常列表仍混全校（D1 只做了一半）、读写判据没拆（管理员能改教师的题）、
    班级归属漏回填、公共题下载前端读已删除字段导致「下载成功却提示失败」。</p>
  <div class="note">
    <b>判据（<code>scripts/verify_abc_gaps.py</code> 19/19）：</b>
    管理员题库/试卷/作业 total == 自己的；传 <code>owner_id</code> 才看他人；
    教师传 <code>owner_id</code> → 403；管理员读他人题 200、写他人题 403、写自己的题不被误伤；
    首页草稿卡与列表同数；无库题 0、班级 owner 空 0、知识点/条目归属空 0；
    未绑知识点的副本即使过审也不进组卷池、绑了才进。
    <br>
    <b>单测：</b><code>apps/questionbank + paper + assignment + knowledge + common</code>
    154 passed（3 个 health 失败是本地 Redis 端口不在，与本次无关）；
    <code>apps/org + apps/omr</code> 24 passed。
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
    d.text((pad, 22), "批次 A/B/C 复核 · 管理员只看自己 / 资产页只读 / 下载两步绑定",
           font=f, fill="#1f2430")

    y = header
    for im in imgs:
        canvas.paste(im, (pad, y))
        y += im.height + gap
    out = OUT / "abc-gaps-flow.png"
    canvas.save(out, quality=90)
    return out


if __name__ == "__main__":
    rows = _copy()
    html = build_html(rows)
    long_img = build_long_image()
    print("相册：", html)
    print("长图：", long_img, f"{long_img.stat().st_size // 1024} KB")
    for name, _, _ in rows:
        print("  -", name)
