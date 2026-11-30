# -*- coding: utf-8 -*-
"""独立知识库 P1 HTTP 闭环 · 真机截图 → HTML 画廊 + 全流程长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
"""
from __future__ import annotations

import html
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
import os as _os
OUT = Path(_os.environ.get("OUT")) if _os.environ.get("OUT") else ROOT / "artifacts" / "kb_base_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-kb-list.png", "① 资料列表", "独立知识库成为一级入口，教师只看自己上传的",
     "顶栏出现第 10 项「知识库」（与「知识体系」分开：这里是教材资料，那边是知识点树）。"
     "列表按 scope_assets 收窄，只显示 admin 自己上传的 1 份演示资料；状态显示"
     "「已抽取，待 AI 拆解」而非裸 PARSED——状态语义由后端按 status + commit_entry_count 判定。"),
    ("02-kb-detail.png", "② 资料详情 + 原文块", "抽取切块结果与切块错误标记同屏可见",
     "点开资料后显示统计「原文块 3 / 关联知识点 0 / 入库条目 0」与 3 个原文块正文。"
     "第 2 块带橙色「已标记切块错误」标记和红字「标记原因：演示：切块边界应把两节分开」"
     "——这证明 KnowledgeBlockFlag 独立表 + lifecycle=FLAGGED 在界面上真正落到了对应块。"),
    ("03-kb-upload-dialog.png", "③ 上传资料", "上传入口完整，AI 拆解沿用确认后才入库的口径",
     "上传对话框支持 .docx/.pdf/.txt，可选择机构可见 / 仅自己，文案明确写"
     "「AI 拆解候选需到导入题目向导确认后才入库」——抽取免费可见、入库须人工确认的两步口径"
     "在界面上说清，不会让老师误以为上传即入库。"),
]


def main() -> None:
    imgs = []
    for fn, tag, title, desc in SHOTS:
        p = OUT / fn
        if not p.exists():
            raise FileNotFoundError(p)
        imgs.append((Image.open(p).convert("RGB"), tag, title, desc))

    # HTML 画廊
    cards = []
    for i, (im, tag, title, desc) in enumerate(imgs, 1):
        cards.append(
            f'<div class="card"><div class="card-h"><span class="tag">{html.escape(tag)}</span>'
            f'<b>{html.escape(title)}</b></div>'
            f'<a href="{html.escape(SHOTS[i-1][0])}"><img src="{html.escape(SHOTS[i-1][0])}"></a>'
            f'<p>{html.escape(desc)}</p></div>'
        )
    doc = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>独立知识库 · P1 HTTP 闭环 · 截图验收</title>
<style>
body{{font-family:"Microsoft YaHei",sans-serif;background:#f5f6f8;color:#1f2329;margin:0;padding:28px}}
h1{{font-size:24px}} .sub{{color:#646a73;margin:6px 0 24px}}
.card{{background:#fff;border:1px solid #e5e6eb;border-radius:10px;padding:18px;margin-bottom:20px;max-width:1000px}}
.card-h{{display:flex;align-items:center;gap:12px;margin-bottom:12px;font-size:16px}}
.tag{{background:#e8f3ff;color:#1a6dcc;border-radius:5px;padding:3px 9px;font-size:12px}}
.card img{{width:100%;border:1px solid #e5e6eb;border-radius:6px;display:block}}
.card p{{color:#4e5969;line-height:1.8;font-size:13px}}
</style></head><body>
<h1>独立知识库 · P1 HTTP 闭环 · 真机截图验收</h1>
<p class="sub">v6.1a 冻结基线 · 1366×768 · Edge 无头 · 后端 8001 / 前端 5173 · 2026-11-24</p>
{''.join(cards)}
</body></html>"""
    (OUT / "index.html").write_text(doc, encoding="utf-8")

    # 全流程长图
    fw = max(im.width for im, *_ in imgs)
    pad = 16
    head_h = 46
    desc_h = 96
    total_h = sum(im.height + head_h + desc_h + pad for im, *_ in imgs) + pad
    canvas = Image.new("RGB", (fw + pad * 2, total_h), "#f5f6f8")
    d = ImageDraw.Draw(canvas)
    try:
        fb = ImageFont.truetype(FONT_BOLD, 18)
        fr = ImageFont.truetype(FONT_REG, 14)
    except Exception:
        fb = fr = ImageFont.load_default()
    y = pad
    for im, tag, title, desc in imgs:
        d.text((pad, y), f"{tag}  {title}", fill="#1f2329", font=fb)
        y += head_h
        canvas.paste(im, (pad, y))
        y += im.height
        # 描述按宽度折行
        line, lines = "", []
        for ch in desc:
            line += ch
            if d.textlength(line, font=fr) > fw - 8:
                lines.append(line)
                line = ch
        if line:
            lines.append(line)
        for ln in lines[:3]:
            d.text((pad, y), ln, fill="#4e5969", font=fr)
            y += 22
        y += desc_h - 22 * min(3, len(lines)) + pad
    canvas.save(OUT / "kb_base_fullflow.png")
    print("OK index.html + kb_base_fullflow.png", canvas.size)


if __name__ == "__main__":
    main()
