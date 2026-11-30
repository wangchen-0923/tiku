# -*- coding: utf-8 -*-
"""P3 前端独立板块 · 真机截图 → HTML 画廊 + 全流程长图。

★ 每张图的说明写「它证明了什么业务事实」，不写「页面长这样」。
"""
from __future__ import annotations

import html
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(r"D:\tiku")
OUT = Path(os.environ.get("OUT")) if os.environ.get("OUT") else ROOT / "artifacts" / "p3_screens"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_REG = r"C:\Windows\Fonts\msyh.ttc"

SHOTS = [
    ("01-kb-p3-actions.png", "① 知识库资料页", "上传后的原文块可操作，状态语义可读",
     "资料详情头出现「挂知识点 / 重新切块 / 删除」与新共享范围。状态写成"
     "「解析：已完成 · 提交进度：N 条已入库（M 次提交）」，不裸显 PARSED（P1-11）。"
     "原文块每行带「详情 / 标记错误」按钮——P1 只能看，P3 把后端已有的块操作真正接到界面。"),
    ("02-block-detail-context.png", "② 原文块详情", "点引文能看到前后上下文与反向题目",
     "块详情对话框同屏给出上一段 / 本段原文 / 下一段，并列出引用该块的题目。"
     "这是「引文 → 原文块 → 题目」双向导航在界面上的落地（P0–P3 判据 3）。"),
    ("03-flag-dialog.png", "③ 标记切块错误", "切错边界留痕而不改原文",
     "标记要求填写原因，界面明确告知会置 FLAGGED 并在 KnowledgeBlockFlag 留下标记人与原因，"
     "原文不改动——符合 R64 独立表与「切块错误是生命周期问题、不是改写教材」的口径。"),
    ("04-node-dialog.png", "④ 挂知识点", "资料↔知识点导航索引，不冒充出题依据",
     "对话框明确写「只建立资料↔知识点反向导航索引，挂节点本身不会提升出题质量」。"
     "这与 P2 的真实证据链（块↔知识卡↔题目）区分开，避免老师误以为挂完就能出题。"),
    ("05-question-evidence.png", "⑤ 题目依据区", "逐条引文证据在题目详情可见、可复核",
     "题目抽屉新增「依据」区：每条证据显示引文、校验态、知识卡版本、原文块页码与正文、"
     "前后文与切块/历史标记。文案只说「引文核实存在于原文」，不写「已被教材背书」。"),
    ("06-entry-editor-blocks.png", "⑥ 知识卡编辑器", "单段知识卡 + 多块对照取代六段表单",
     "编辑器改为单段正文（老师确认后的一段表述）加候选原文块多选；存量六段内容回落成单段不丢原文。"
     "保存写 block_ids 整体替换中间表并生成不可变新版本，旧题依据不漂移。"),
]


def main() -> None:
    imgs = []
    for fn, tag, title, desc in SHOTS:
        p = OUT / fn
        if not p.exists():
            raise FileNotFoundError(p)
        im = Image.open(p).convert("RGB")
        imgs.append((fn, tag, title, desc, im))

    cards = []
    for fn, tag, title, desc, im in imgs:
        w = min(880, im.width)
        h = int(im.height * w / im.width)
        thumb = im.resize((w, h), Image.LANCZOS)
        cards.append(f"""
        <section class="shot">
          <h2>{html.escape(tag)} · {html.escape(title)}</h2>
          <p class="fact">{html.escape(desc)}</p>
          <img src="{html.escape(fn)}" alt="{html.escape(title)}" />
        </section>""")

    doc = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <title>P3 前端独立板块 · 真机截图画廊</title>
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
    <header><h1>P3 前端独立板块 · 真机截图画廊</h1>
    <p>知识库块操作 · 题目依据区 · 知识卡编辑器 · 双口径证据链</p></header>
    <main>""" + "".join(cards) + "</main></body></html>"
    (OUT / "index.html").write_text(doc, encoding="utf-8")

    # 全流程长图：缩略图 + 说明
    cw, pad = 980, 24
    blocks = []
    font_b = ImageFont.truetype(FONT_BOLD, 22)
    font_r = ImageFont.truetype(FONT_REG, 15)
    for fn, tag, title, desc, im in imgs:
        iw = cw - 2 * pad
        ih = int(im.height * iw / im.width)
        block_h = 70 + ih + pad
        canvas = Image.new("RGB", (cw, block_h), "#ffffff")
        d = ImageDraw.Draw(canvas)
        d.text((pad, 12), f"{tag} · {title}", fill="#111827", font=font_b)
        d.text((pad, 42), desc[:110], fill="#4b5563", font=font_r)
        canvas.paste(im.resize((iw, ih), Image.LANCZOS), (pad, 70))
        blocks.append(canvas)
    total_h = sum(b.height for b in blocks)
    long = Image.new("RGB", (cw, total_h), "#f5f7fa")
    y = 0
    for b in blocks:
        long.paste(b, (0, y)); y += b.height
    long.save(OUT / "p3_fullflow.png")
    print("OK index.html + p3_fullflow.png", long.size)


if __name__ == "__main__":
    main()
