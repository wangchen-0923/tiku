# -*- coding: utf-8 -*-
"""知识库按课程隔离截图 → 画廊 + 长图（交付用）。"""
from __future__ import annotations

import html
import os
import shutil
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
A3 = ROOT / "artifacts" / "doc_course_scope"
OUT = ROOT / "artifacts" / "doc_course_album"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    (A3 / "01-no-course-selected.png", "① 未选课程：列表空、上传禁用", "不再默认落在机械基础",
     "此前页面没有课程概念，所有课的资料混在一张表里。现在课程是第一层筛选；"
     "未选时列表为空并说明原因，上传按钮禁用——避免把资料传进错误的课。"),
    (A3 / "02-course-filtered-list.png", "② 选中课程：只看本课资料", "零件测量 1 份",
     "列表按 course_id 收窄；接口侧 `course_id` 会校验可读，传别人的课程 id 直接 404，"
     "不会返回空列表让人以为「这门课没资料」。"),
    (A3 / "03-unassigned-bucket.png", "③ 存量「未归类」桶", "2 份历史资料仍可见",
     "隔离上线前上传的资料没有课程归属。下拉里的「未归类（N）」是显式桶（`unassigned=1`），"
     "不是魔法值 0；进去可以逐份归位，不会凭空消失。"),
    (A3 / "04-detail-course.png", "④ 详情里的所属课程", "可改；已挂点必须同课程",
     "存量资料归位入口。若这份资料已挂了别的课的知识点，改课程会 400 并点名冲突课程——"
     "否则会出现「资料在 A 课、点在 B 课」，两边都不报错。"),
    (A3 / "05-upload-course.png", "⑤ 上传写入当前课程", "弹层直接显示归属课程",
     "上传接口 `course_id` 必填，缺了 400 且不建资料；不再有「默认第一门课」的静默兜底。"),
    (A3 / "06-node-options-scoped.png", "⑥ 挂点只列本课程", "200 个 LJCL，0 个 JXJC",
     "挂知识点沿用资料所属课程的知识树；跨课程挂点被后端拒绝（conflict_course_ids）。"
     "这是 AI 拆解候选池与资料对不上的根因，已从入口堵住。"),
]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    items = []
    for src, tag, title, desc in SHOTS:
        if not src.exists():
            raise FileNotFoundError(src)
        dst = OUT / src.name
        shutil.copyfile(src, dst)
        items.append((src.name, tag, title, desc, Image.open(src).convert("RGB")))

    cards = []
    for fn, tag, title, desc, _im in items:
        cards.append(f"""
        <section class="shot">
          <h2>{html.escape(tag)} · {html.escape(title)}</h2>
          <p class="fact">{html.escape(desc)}</p>
          <img src="{html.escape(fn)}" alt="{html.escape(title)}" />
        </section>""")

    doc = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <title>知识库 · 按课程隔离真机截图画廊</title>
    <style>
      body{margin:0;background:#f5f7fa;color:#1f2937;font-family:"Microsoft YaHei",sans-serif}
      header{padding:28px 40px;background:#fff;border-bottom:1px solid #e5e7eb}
      h1{margin:0;font-size:24px}
      header p{margin:8px 0 0;color:#6b7280;font-size:14px}
      main{max-width:960px;margin:0 auto;padding:24px 20px 60px}
      .shot{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:20px;margin-bottom:22px}
      h2{font-size:17px;margin:0 0 6px}
      .fact{color:#374151;font-size:14px;line-height:1.7;margin:0 0 14px}
      img{width:100%;border:1px solid #e5e7eb;border-radius:6px;display:block}
    </style></head><body>
    <header><h1>知识库 · 按课程隔离真机截图画廊</h1>
    <p>上传必填课程 · 列表按课程收窄 · 存量未归类可归位 · 挂点限本课程</p></header>
    <main>""" + "".join(cards) + "</main></body></html>"
    (OUT / "index.html").write_text(doc, encoding="utf-8")

    cw, pad = 980, 24
    blocks = []
    font_b = ImageFont.truetype(FONT_BOLD, 22)
    font_r = ImageFont.truetype(FONT_REG, 15)
    for _fn, tag, title, desc, im in items:
        iw = cw - 2 * pad
        ih = int(im.height * iw / im.width)
        lines = textwrap.wrap(desc, 54)[:4]
        text_h = 20 * len(lines)
        block_h = 70 + text_h + ih + pad
        canvas = Image.new("RGB", (cw, block_h), "#ffffff")
        d = ImageDraw.Draw(canvas)
        d.text((pad, 12), f"{tag} · {title}", fill="#111827", font=font_b)
        for i, line in enumerate(lines):
            d.text((pad, 42 + 20 * i), line, fill="#4b5563", font=font_r)
        canvas.paste(im.resize((iw, ih), Image.LANCZOS), (pad, 70 + text_h))
        blocks.append(canvas)
    long = Image.new("RGB", (cw, sum(b.height for b in blocks)), "#f5f7fa")
    y = 0
    for b in blocks:
        long.paste(b, (0, y)); y += b.height
    long.save(OUT / "doc_course_fullflow.png")
    print("OK", OUT, long.size)


if __name__ == "__main__":
    main()
