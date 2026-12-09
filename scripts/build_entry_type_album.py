"""把类型徽标收口的真实界面截图整理成画廊 index.html。"""
from __future__ import annotations

from pathlib import Path

OUT = Path("D:/tiku/artifacts/entry_type_badge")
SHOTS = [
    ("01-core-badge.png", "① 核心依据（THEOREM）",
     "尺寸公差及其计算：标题前徽标显示「核心依据」，不再显示 8 类内容分类名"),
    ("02-type-tip.png", "② 编辑器白名单说明",
     "类型下拉下方明确：只有「概念 / 定理·公式」进入 AI LIMITED 生题白名单"),
    ("02-type-dropdown-and-tip.png", "③ 8 类中文下拉",
     "概念、定理·公式、方法、例题、常见错误、考纲要求、实验·实训、参考资料"),
    ("03-aux-badge.png", "④ 辅助材料（REFERENCE）",
     "测量过程的四个要素：非白名单类型显示「辅助材料」"),
]

items = "\n".join(
    f"""<figure>
  <img src="{name}" alt="{title}">
  <figcaption><b>{title}</b><span>{desc}</span></figcaption>
</figure>"""
    for name, title, desc in SHOTS
)

html = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>知识卡类型徽标收口 · 界面验收</title>
<style>
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px; background: #f5f6f8; color: #1f2430;
       font: 14px/1.6 "Microsoft YaHei", system-ui, sans-serif; }
h1 { font-size: 22px; margin: 0 0 8px; }
p.lead { margin: 0 0 24px; color: #6b7280; }
.gallery { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; }
figure { margin: 0; background: #fff; border: 1px solid #e5e7eb; border-radius: 10px;
         overflow: hidden; box-shadow: 0 2px 10px rgba(0,0,0,.04); }
figure img { width: 100%; display: block; border-bottom: 1px solid #eef0f3; }
figcaption { padding: 12px 14px; display: flex; flex-direction: column; gap: 4px; }
figcaption b { font-size: 15px; }
figcaption span { color: #6b7280; font-size: 12px; }
@media (max-width: 1100px) { .gallery { grid-template-columns: 1fr; } }
</style></head><body>
<h1>知识卡类型徽标收口 · 真实界面验收</h1>
<p class="lead">2026-12-04 · 浏览器实测；全程未保存知识卡，不产生新版本。</p>
<div class="gallery">
__ITEMS__
</div></body></html>
""".replace("__ITEMS__", items)

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "index.html").write_text(html, encoding="utf-8")
print("WROTE", OUT / "index.html")
