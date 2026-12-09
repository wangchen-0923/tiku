"""原文整理/重建后的界面验收画廊。"""
from pathlib import Path

OUT = Path("D:/tiku/artifacts/normalize_screens")
SHOTS = [
    ("01-library-list.png", "① 资料列表",
     "机械基础（教材·归一版）与齿轮传动演示资料；状态均为已抽取"),
    ("02-document-blocks.png", "② 重建后的原文块",
     "109041 字资料第 2 版，181 块；预览已无页眉页码，标题栈已并入正文块（块内保留标题路径）"),
]
items = "\n".join(
    f"""<figure><img src="{n}" alt="{t}">
<figcaption><b>{t}</b><span>{d}</span></figcaption></figure>"""
    for n, t, d in SHOTS
)
html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>原文 AI 整理 · 界面验收</title>
<style>
body {{ margin:0; padding:32px; background:#f5f6f8; color:#1f2430;
       font:14px/1.6 "Microsoft YaHei", system-ui, sans-serif; }}
h1 {{ font-size:22px; margin:0 0 8px; }}
p.lead {{ margin:0 0 24px; color:#6b7280; }}
.gallery {{ display:grid; grid-template-columns:1fr; gap:20px; max-width:1300px; }}
figure {{ margin:0; background:#fff; border:1px solid #e5e7eb; border-radius:10px;
          overflow:hidden; box-shadow:0 2px 10px rgba(0,0,0,.04); }}
figure img {{ width:100%; display:block; border-bottom:1px solid #eef0f3; }}
figcaption {{ padding:12px 14px; display:flex; flex-direction:column; gap:4px; }}
figcaption b {{ font-size:15px; }} figcaption span {{ color:#6b7280; font-size:12px; }}
</style></head><body>
<h1>原文 AI 整理 · 真实界面验收</h1>
<p class="lead">2026-12-05 · 6 份资料重建完成；只读截图，未改数据。</p>
<div class="gallery">{items}</div></body></html>"""
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "index.html").write_text(html, encoding="utf-8")
print("WROTE", OUT / "index.html")
