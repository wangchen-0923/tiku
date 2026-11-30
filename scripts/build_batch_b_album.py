# -*- coding: utf-8 -*-
"""批次 B 验收：知识库归属/共享 + 资产管理页 的截图画廊与流程长图。

★ 截图取自**服务器真机**（经 nginx 访问），不是本地 dev：
  这一轮就有一条只有真机才暴露的错 —— 路由 `/admin/assets` 被
  nginx 的 `location ^~ /admin/` 抢去给了 Django 后台，
  浏览器落在「Django 管理」登录页；本地 dev 没有这条规则，怎么看都正常。
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = ROOT / "artifacts" / "batch_b_screens_server"

FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

#: (文件名, 标题, 说明)
SHOTS = [
    ("admin-01-settings-entry.png", "① 入口：设置 › 资产管理",
     "平台账户在「设置」里看到新增的资产管理入口（与「教师账号」同组，都是关于教师的动作）。"),
    ("admin-02-assets-empty.png", "② 资产页：不选人就没有内容",
     "进门只列教师，右侧是「在左侧选一位教师」——刻意不做「一页看全校」的混合视图。"),
    ("admin-03-assets-teacher-questions.png", "③ 选定教师：五类资产汇总 + 题目",
     "右侧显示该教师姓名、只读标记、题目/试卷/作业/课程/班级五个数字；页签按需加载。"),
    ("admin-05-assets-courses.png", "④ 课程页签：能看出「挂载自哪门课」",
     "课程行带「挂载自「机械基础」」的来源说明，以及 项目/任务/知识点 计数。"),
    ("admin-06-assets-classrooms.png", "⑤ 班级页签：区分归属人与班主任",
     "班级的归属字段是 owner 而不是 created_by，界面上用「归属人 / 班主任」两种标记区分。"),
    ("admin-08-km-public.png", "⑥ 公共课程库：计数来自后端现算",
     "两门公共课都带 项目/任务/知识点 计数与维护人；数字与知识体系页一致。"),
    ("teacher-01-km-mine.png", "⑦ 教师自己的课程树",
     "教师进「知识体系管理」只看到自己的课；页头出现「提交到公共库」，改/删仍归他自己。"),
    ("teacher-02-km-public.png", "⑧ 教师侧公共课程库",
     "只读资源：只有「挂载到我的课程」一个动作，没有编辑入口。"),
    ("teacher-03-mount-dialog.png", "⑨ 挂载弹窗：可选层级 + 知识库条数",
     "三层勾选（项目/任务/知识点），每个知识点后面标着知识库条数；默认整门课复制。"),
]

#: 主流程长图用哪几张（顺序即流程）
FLOW = [
    "admin-01-settings-entry.png",
    "admin-02-assets-empty.png",
    "admin-03-assets-teacher-questions.png",
    "admin-08-km-public.png",
    "teacher-02-km-public.png",
    "teacher-03-mount-dialog.png",
]


def build_html() -> Path:
    blocks = []
    for name, title, desc in SHOTS:
        blocks.append(f"""
    <section class="row">
      <h2>{title}</h2>
      <p class="desc">{desc}</p>
      <img src="{name}" alt="{title}">
    </section>""")

    html = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>批次 B 验收 · 知识库归属与资产管理</title>
<style>
  :root {{ --line:#e6e8ec; --ink:#1f2430; --sub:#6b7280; --bg:#f6f7f9; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:36px 40px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif; }}
  h1 {{ font-size:26px; margin:0 0 6px; }}
  .lead {{ color:var(--sub); margin:0 0 22px; max-width:940px; }}
  .row {{ background:#fff; border:1px solid var(--line); border-radius:14px;
          padding:18px 20px 22px; margin-bottom:22px; }}
  .row h2 {{ font-size:17px; margin:0 0 6px; }}
  .row .desc {{ color:#4b5563; font-size:13px; margin:0 0 12px; }}
  .row img {{ width:100%; border:1px solid var(--line); border-radius:10px; display:block; }}
  .note {{ background:#fff; border:1px solid var(--line); border-left:4px solid #4338ca;
           border-radius:10px; padding:14px 18px; margin-bottom:22px; }}
  .note b {{ color:#4338ca; }}
  code {{ background:#f3f4f6; padding:1px 6px; border-radius:4px; font-size:12px; }}
</style></head><body>
  <h1>批次 B 验收 · 知识库归属与资产管理</h1>
  <p class="lead">服务器真机截图（经 nginx 访问，非本地 dev）。
     本批次把「一棵全校共用的知识树」改成「每位教师有自己的树 + 公共课程库」，
     并新增平台账户的只读资产管理页。</p>
  <div class="note">
    <b>判据（都已用接口断言核对）：</b>
    ① 教师访问资产接口 403、平台账户 200；② 资产页只接受教师 id（指向管理员返 404）、只接受 GET；
    ③ 资产页计数与明细接口 <code>total</code> 同源；④ 公共课 <code>kind=PUBLIC / review=APPROVED</code>
    且 created_by 已回填；⑤ 教师 PATCH 公共课 403。接口验收 <b>17/17 通过</b>。
    <br>
    <b>真机才暴露的一条：</b>前端路由原本是 <code>/admin/assets</code>，被 nginx 的
    <code>location ^~ /admin/</code> 抢去代理给 Django 后台，浏览器停在「Django 管理」登录页；
    退回 <code>/assets</code> 又撞上构建产物目录 <code>dist/assets</code>（301 到目录）。
    最终改为 <code>/admin-assets</code>。
  </div>
  {''.join(blocks)}
</body></html>"""
    path = OUT / "index.html"
    path.write_text(html, encoding="utf-8")
    return path


def build_long_image() -> Path:
    """主流程长图：竖向拼接六张关键截图。"""
    pad, gap, header = 24, 14, 72
    width = 1360
    inner = width - pad * 2

    imgs = []
    for name in FLOW:
        im = Image.open(OUT / name).convert("RGB")
        h = int(im.height * inner / im.width)
        imgs.append((im.resize((inner, h)), name))

    total_h = header + sum(im.height + gap for im, _ in imgs) + pad
    canvas = Image.new("RGB", (width, total_h), "#f6f7f9")
    d = ImageDraw.Draw(canvas)
    f_title = ImageFont.truetype(FONT_BOLD, 24)
    d.text((pad, 22), "批次 B · 挂载 → 使用 → 审核 全流程", font=f_title, fill="#1f2430")

    y = header
    for im, _name in imgs:
        canvas.paste(im, (pad, y))
        y += im.height + gap

    out = OUT / "batch-b-flow.png"
    canvas.save(out, quality=90)
    return out


if __name__ == "__main__":
    print(build_html())
    print(build_long_image())
