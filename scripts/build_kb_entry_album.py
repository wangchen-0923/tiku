"""把「教师能不能进知识体系管理」的 5 张截图整理成相册（index.html + 长图）。

用法：

    python scripts/build_kb_entry_album.py
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

SRC = Path(r"D:\tiku\artifacts\kb_entry")
OUT = Path(r"D:\tiku\artifacts\kb_entry_album")

#: (文件名, 标题, 说明)
ROWS: list[tuple[str, str, str]] = [
    (
        "01-teacher-knowledge-entry",
        "① 教师账号（施培如）现在看得到「知识体系管理」",
        "改之前这个按钮被 <code>knowledge.node.manage</code>（min = SCHOOL）挡着，"
        "教师看不到；而<b>全项目唯一的建课入口就在这一页</b>"
        "（<code>K.createCourse</code> 只在这里被调用）。"
        "注意右上「选择课程」是空的、左栏写「没有课程树」—— "
        "「一人一棵树」之后教师账号本来就是这样，问题是他没有任何办法把它填上。",
    ),
    (
        "02-teacher-manage-page",
        "② 点进去：我的课程 / 公共课程库，两个 Tab 都在",
        "教师能进，但<b>「待审核」Tab 不出现</b>（那条只给学校账户，"
        "按 <code>isAdmin</code> 隐藏）。空状态也没让人猜："
        "「从公共课程库挂载 / 自己新建一门」两条路摆在面前。"
        "顶部一行解释为什么必须建课 —— 组卷、个性化练习、学情统计都按知识点取数。",
    ),
    (
        "03-teacher-course-create-dialog",
        "③ 新建课程：编码就是全部知识点编码的前缀",
        "「课程编码」下面那句「全部章 / 任务 / 知识点编码以此为前缀，"
        "确定后尽量别改」是<b>后果说明</b>，不是装饰 —— "
        "改了前缀等于整棵树的编码全变，历史题目上的知识点关联会指空。",
    ),
    (
        "04-teacher-course-created",
        "④ 建完直接切到新课程，章 / 任务按钮同时可用",
        "建课之后不必再回下拉里找自己刚建的那门（<b>新建完的下一步一定是加章</b>）。"
        "「改课程 / 删课程 / 提交到公共库」三颗按钮跟着亮起来 —— "
        "它们原来全是 disabled，因为那时候没有「当前课程」。",
    ),
    (
        "05-teacher-public-courses",
        "⑤ 公共课程库：能看、能挂载，不能改",
        "挂载 = 把整棵树复制一份到自己名下（之后与源课不再联动）。"
        "公共课本身对教师是只读的：写判据在后端 <code>can_write_course()</code>，"
        "只认课程创建者 —— 前端放开入口<u>没有</u>顺带放开写。",
    ),
]

CSS = """
  :root { --line:#e6e8ec; --ink:#1f2430; --sub:#6b7280; --bg:#f6f7f9; }
  * { box-sizing:border-box; }
  body { margin:0; padding:36px 40px 64px; background:var(--bg); color:var(--ink);
         font:14px/1.7 "Microsoft YaHei",system-ui,sans-serif; }
  h1 { font-size:26px; margin:0 0 6px; }
  .lead { color:var(--sub); margin:0 0 22px; max-width:1000px; }
  .note { background:#fff; border:1px solid var(--line); border-left:4px solid #1f6feb;
           border-radius:10px; padding:14px 18px; margin-bottom:22px; }
  .note b { color:#1f6feb; }
  .note.warn { border-left-color:#e6a23c; }
  .note.warn b { color:#b45309; }
  .row { background:#fff; border:1px solid var(--line); border-radius:14px;
          padding:18px 20px 22px; margin-bottom:22px; }
  .row h2 { font-size:17px; margin:0 0 6px; }
  .row .desc { color:#4b5563; font-size:13px; margin:0 0 12px; }
  .row img { width:100%; border:1px solid var(--line); border-radius:10px; display:block; }
  code { background:#f3f4f6; padding:1px 6px; border-radius:4px; font-size:12px; }
"""


def build_html() -> None:
    parts = [
        "<!doctype html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        "<title>教师建课入口 · 真机截图验收（V-187）</title>",
        f"<style>{CSS}</style></head><body>",
        "<h1>教师建课入口 · 真机截图验收（V-187）</h1>",
        '<p class="lead">'
        "批次 B「一人一棵树」把课程改成了按人归属，教师账号一开始是干净的 —— "
        "但入口权限还停在旧口径（<code>knowledge.node.manage</code> min = SCHOOL），"
        "于是<b>教师永远建不了课</b>，而界面上什么都不报错，只是那个按钮不存在。"
        "这一组图证明从入口到建课整条路真的能走完。"
        "</p>",
        '<div class="note">'
        "<b>改动：</b><code>knowledge.node.manage</code> 由 SCHOOL 降到 TEACHER；"
        "路由 <code>KnowledgeManage</code> 的 <code>minLevel</code> 早就是 TEACHER，"
        "所以是「入口比页面还严」的倒挂，不是页面本身放权。"
        "<br><b>为什么放开是安全的：</b>后端 <code>POST /api/v1/knowledge/courses/</code> "
        "本来就是 <code>IsTeacherAccount</code>（早就允许教师建课）；"
        "写别人的课由 <code>can_write_course()</code> 挡（只认创建者）；"
        "「待审核」Tab 仍按 <code>isAdmin</code> 隐藏。"
        "</div>",
        '<div class="note warn">'
        "<b>顺带修正的两处规格漂移（都是脚本按旧规格写）：</b>"
        "<br>① <code>verify_nav_hierarchy</code> 原来断言「难度未分层」的入口在 "
        "<code>el-alert</code> 告警卡里 —— 那一块已重构成并排的三张指标卡"
        "（待审核 / 配图待确认 / 难度未标注，整块可点），断言改为验「卡片内部有入口 + "
        "<code>is-alert</code> 按 unrated &gt; 0 着重 + 点击真的跳打标页」。"
        "<br>② 同一脚本原来要求知识体系管理页 <code>minLevel = SCHOOL</code> —— "
        "现在改成与入口同门槛 TEACHER，并新增一条「权限常量与页面门槛一致」的断言。"
        "</div>",
    ]

    for stem, title, desc in ROWS:
        img = SRC / f"{stem}.png"
        if not img.exists():
            print(f"（缺图，跳过：{stem}）")
            continue
        parts.append(
            '<section class="row">'
            f"<h2>{html.escape(title)}</h2>"
            f'<p class="desc">{desc}</p>'
            f'<img src="../kb_entry/{html.escape(stem)}.png" alt="{html.escape(title)}">'
            "</section>"
        )

    parts.append("</body></html>")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "index.html").write_text("\n".join(parts), encoding="utf-8")
    print(f"已写 {OUT / 'index.html'}")


def build_long_image() -> None:
    """全流程长图：每张截图上面压一条标题，竖向拼。"""
    from PIL import Image, ImageDraw, ImageFont

    items = [(s, t) for s, t, _ in ROWS if (SRC / f"{s}.png").exists()]
    if not items:
        print("（没有可拼的图）")
        return

    imgs = [Image.open(SRC / f"{s}.png").convert("RGB") for s, _ in items]
    width = max(im.width for im in imgs)
    bar_h = 52
    gap = 18

    font: ImageFont.ImageFont
    for candidate in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\msyhbd.ttc",
    ):
        try:
            font = ImageFont.truetype(candidate, 22)
            break
        except Exception:
            continue
    else:  # pragma: no cover
        font = ImageFont.load_default()

    total_h = sum(bar_h + im.height + gap for im in imgs) + gap
    canvas = Image.new("RGB", (width + gap * 2, total_h), (246, 247, 249))
    draw = ImageDraw.Draw(canvas)

    y = gap
    for (stem, title), im in zip(items, imgs):
        draw.rectangle([gap, y, gap + width, y + bar_h - 10], fill=(255, 255, 255))
        draw.text((gap + 16, y + 8), title, fill=(31, 36, 48), font=font)
        y += bar_h
        canvas.paste(im, (gap + (width - im.width) // 2, y))
        y += im.height + gap

    out = OUT / "kb-entry-flow.png"
    canvas.save(out, "PNG", optimize=True)
    print(f"已写 {out}（{canvas.width}×{canvas.height}）")


def main() -> int:
    build_html()
    build_long_image()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
