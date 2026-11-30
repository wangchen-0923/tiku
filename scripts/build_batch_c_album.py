# -*- coding: utf-8 -*-
"""批次 C 验收相册：知识点个性标签 + 按标签组卷。

★ 混合本地与服务端两组截图：
  - 本地（`artifacts/batch_c_screens/`）：教师账号（e2e-teacher-735121），
    自己的挂载课程 + 6 道演示题 —— 能看清「标签 → 节点 → 题」这条链；
  - 服务器（`artifacts/batch_c_screens_server/`）：真机经 nginx，
    admin（ORG_ADMIN）名下 262 个知识点 / 1987 道题，证明上线后可用。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
LOCAL = ROOT / "artifacts" / "batch_c_screens"
SERVER = ROOT / "artifacts" / "batch_c_screens_server"
OUT = ROOT / "artifacts" / "batch_c_album"

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"

#: (源目录, 文件名, 相册内文件名, 标题, 说明)
SHOTS = [
    (SERVER, "teacher-01-node-tags.png", "s1-node-tags.png",
     "① 真机 · 知识体系管理：知识点后面挂着彩色标签，右栏有「个性标签」区",
     "左栏每个知识点后面是「重点 / 易错 / 实训必考」小标；右栏显示这个考点上"
     "已经打了哪几个，并写明「标签只属于你；公共题库的题挂在来源机构的知识树上，"
     "标签对它无效」——这句话是这个功能唯一的真实边界。"),
    (SERVER, "teacher-02-tag-dialog.png", "s2-tag-dialog.png",
     "② 真机 · 标签弹窗：勾选即覆盖、可现建、可删（删标签不动知识点）",
     "每个标签后面写着「N 个知识点」——挂了 0 个的标签在这里一眼能看出来。"
     "删除确认文案明确「知识点与题目都不受影响」。"),
    (SERVER, "teacher-04-candidates-filtered.png", "s3-candidates-server.png",
     "③ 真机 · 组卷页按「重点」筛题：共 111 道可用题",
     "筛选后下拉里打勾的是「重点」，候选池右上角写「共 111 道可用题」。"
     "（后端按标签取到 151 道，扣掉已在本卷的 40 道 → 111。）"),
    (LOCAL, "teacher-01-node-tags.png", "l1-teacher-tags.png",
     "④ 本地 · 教师账号：标签挂在他自己挂载出来的课程树上",
     "教师 e2e-teacher-735121 的「机械基础·我的」（262 个知识点）。"
     "标签只能挂在自己的树上 —— 公共课程库里的节点要先挂载出副本才能打标。"),
    (LOCAL, "teacher-04-candidates-filtered.png", "l2-candidates-local.png",
     "⑤ 本地 · 同一标签筛出 6 道：标签 → 节点 → 题这条链闭合",
     "6 道题全部挂在「重点」标签下的 6 个知识点上；"
     "题干列在这一轮之前是**整列空白**（V-175：`MathText` 没引入），已修。"),
]

FLOW = [
    "s1-node-tags.png",
    "s2-tag-dialog.png",
    "s3-candidates-server.png",
    "l1-teacher-tags.png",
    "l2-candidates-local.png",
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
<title>批次 C 验收 · 知识点个性标签与按标签组卷</title>
<style>
  :root {{ --line:#e6e8ec; --ink:#1f2430; --sub:#6b7280; --bg:#f6f7f9; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:36px 40px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif; }}
  h1 {{ font-size:26px; margin:0 0 6px; }}
  .lead {{ color:var(--sub); margin:0 0 22px; max-width:980px; }}
  .note {{ background:#fff; border:1px solid var(--line); border-left:4px solid #1f6feb;
           border-radius:10px; padding:14px 18px; margin-bottom:22px; }}
  .note b {{ color:#1f6feb; }}
  .row {{ background:#fff; border:1px solid var(--line); border-radius:14px;
          padding:18px 20px 22px; margin-bottom:22px; }}
  .row h2 {{ font-size:17px; margin:0 0 6px; }}
  .row .desc {{ color:#4b5563; font-size:13px; margin:0 0 12px; }}
  .row img {{ width:100%; border:1px solid var(--line); border-radius:10px; display:block; }}
  code {{ background:#f3f4f6; padding:1px 6px; border-radius:4px; font-size:12px; }}
</style></head><body>
  <h1>批次 C 验收 · 知识点个性标签与按标签组卷</h1>
  <p class="lead">「重点 / 易错 / 实训必考」这类**教师自己的分类**，挂在**自己的**知识节点上；
     组卷时把标签翻译成节点集合，复用现有 <code>node_ids</code> 通道
     —— <b>组卷引擎零改动</b>。</p>
  <div class="note">
    <b>判据（verify_batch_c_tags.py 17/17 · pytest 10 条）：</b>
    标签按人归属（两个老师各有一个「重点」互不影响）；同一个人重名 → 400；
    打标是<b>覆盖式</b>（取消勾选真的取消）；别人的标签 → <b>403</b>；
    公共课程节点打标 → <b>403</b>（要先挂载）；<b>空标签 → 0 道题，绝不回落成全库</b>；
    标签 + 知识点同时给 → 取交集。
    <br>
    <b>真机核对：</b>服务器 admin 打 10 个节点的标 → 按「重点」151 道、
    「易错」46 道、「实训必考」14 道；节点列表回读 <code>tags</code> 正常。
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
    d.text((pad, 22), "批次 C · 知识点个性标签与按标签组卷", font=f, fill="#1f2430")

    y = header
    for im in imgs:
        canvas.paste(im, (pad, y))
        y += im.height + gap
    out = OUT / "batch-c-flow.png"
    canvas.save(out, quality=90)
    return out


if __name__ == "__main__":
    rows = _copy()
    print(build_html(rows))
    print(build_long_image())
