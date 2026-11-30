"""把知识体系升级 P0+P1 的四张真机截图整理成相册（index.html + 长图）。

用法：

    python scripts/build_syllabus_p0_album.py
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

SRC = Path(r"D:\tiku\artifacts\syllabus_p0_screenshots")
OUT = Path(r"D:\tiku\artifacts\syllabus_p0_screenshots_album")

#: (文件名, 标题, 说明)
ROWS: list[tuple[str, str, str]] = [
    (
        "01-考纲-三栏总览",
        "① 考纲设置：预置共享 + 我的副本",
        "左栏两项平台预置考纲（高考 / 学考）可见且只读；中栏选课程、勾成员、改章/任务名；"
        "右栏汇总跨课程已选成员。未选自己的副本时不会出现「保存并同步」，"
        "选中预置考纲时会提示「只读取阅，请先复制成自己的副本再配置」。",
    ),
    (
        "02-知识体系-结构化条目入口",
        "② 知识体系：六段结构化条目 + 旧版单段并存",
        "知识点详情下明确给出「结构化条目（推荐）/ 旧版单段」切换。"
        "条目有题引用只显示「被 N 题引用」用于统计，不再把它说成「有题不可改」；"
        "编辑会生成不可变新版本，老题锁定旧版本不漂移。",
    ),
    (
        "03-试卷列表",
        "③ 组卷入口：从试卷列表进入真实组卷页",
        "「组卷」是行内操作按钮，不是详情链接；截图脚本按可见文本点击，"
        "再检查候选池是否渲染，避免只凭 HTTP 200 判定页面正确。",
    ),
    (
        "04-组卷-章节与标签分层筛选",
        "④ 组卷候选池：章节体系与标签/考纲体系交叉筛选",
        "筛选行同时提供「章节」与「标签 / 考纲」，标签按预置考纲 / 我的副本 / 个人标签分组。"
        "章节经 Task.chapter_id 派生任务集合，与任务、知识点、标签四维取交集；"
        "任一维解析为空返回 none()，绝不退化成全库。",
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
        "<title>知识体系升级 P0+P1 · 真机截图验收</title>",
        f"<style>{CSS}</style></head><body>",
        "<h1>知识体系升级 P0+P1 · 真机截图验收</h1>",
        '<p class="lead">'
        "本组截图在本地 PostgreSQL 15433 + 前端 5173 + 后端 8001 的真实界面上截取，"
        "覆盖考纲设置、结构化条目入口、试卷列表与组卷交叉筛选。"
        "按项目约定：接口 200 不算完成，必须逐屏目视检查。"
        "</p>",
        '<div class="note">'
        "<b>本次补齐的 P1 收尾：</b>知识库数量门禁（条目下限）与「有题不可改」写门禁均已取消；"
        "0 条依据改为 <code>kb_warning</code> 黄条软提示，仍可生成草稿。"
        "有条目时引证契约照常生效；题目锁定生成时的条目版本快照。"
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
            f'<img src="../syllabus_p0_screenshots/{html.escape(stem)}.png" alt="{html.escape(title)}">'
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

    out = OUT / "syllabus-p0-flow.png"
    canvas.save(out, "PNG", optimize=True)
    print(f"已写 {out}（{canvas.width}×{canvas.height}）")


def main() -> int:
    build_html()
    build_long_image()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
