"""知识卡优化试点截图与报告画廊。"""
from __future__ import annotations

from pathlib import Path

OUT = Path("D:/tiku/artifacts/kb_optimize_pilot_screens")
SHOTS = [
    ("01-optimized-list.png", "① 优化后的知识卡列表（测量、测试与检验）",
     "「测量的定义与单位比较实质」v2；同节点「测试的定义」「检验的定义与合格性判定特征」也已更新"),
    ("02-version-v2.png", "② 版本快照",
     "v2「按知识卡规则优化：标题/归类/正文」，v1 初始创建保留，可回溯"),
    ("gauge/01-optimized-list.png", "③ 量具节点：三张同源卡都拿到区分性标题",
     "「量具的定义与常见类型」「常见量具的种类」「量具的定义」均 v2，不再用 #1/#2 编号区分"),
    ("gauge/02-version-v2.png", "④ 量具卡版本快照",
     "同一张卡 v2 与 v1 并存，旧内容可回看"),
    ("../kb_optimize_node_screens/01-optimized-list.png",
     "⑤ 刚性联轴器：同节点 10 张全部改成区分性标题",
     "结构特点 / 适用限制 / 夹壳 / 凸缘组成 / 对中 / 凸缘不足 / 适用场合 / 套筒组成 / 拆装缺点 / 适用工况"),
    ("../kb_optimize_node_screens/02-version-v2.png",
     "⑥ 节点批的版本快照", "v2 与存量迁移 v1 并存，可回看"),
    ("../kb_governance_screens/01-optimized-list.png",
     "⑦ 自动治理批：链传动 9 张全部改成区分性标题",
     "传动比/环境适应/承载尺寸/张紧多轴/轴系限制/缺点/不宜场合/安装维护/过载保护"),
]
items = "\n".join(
    f"""<figure><img src="{n}" alt="{t}">
<figcaption><b>{t}</b><span>{d}</span></figcaption></figure>"""
    for n, t, d in SHOTS
)
html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>知识卡优化试点 · 界面验收</title>
<style>
body {{ margin:0; padding:32px; background:#f5f6f8; color:#1f2430;
       font:14px/1.6 "Microsoft YaHei", system-ui, sans-serif; }}
h1 {{ font-size:22px; margin:0 0 8px; }}
p.lead {{ margin:0 0 24px; color:#6b7280; }}
.gallery {{ display:grid; grid-template-columns:1fr; gap:20px; max-width:1200px; }}
figure {{ margin:0; background:#fff; border:1px solid #e5e7eb; border-radius:10px;
          overflow:hidden; box-shadow:0 2px 10px rgba(0,0,0,.04); }}
figure img {{ width:100%; display:block; border-bottom:1px solid #eef0f3; }}
figcaption {{ padding:12px 14px; display:flex; flex-direction:column; gap:4px; }}
figcaption b {{ font-size:15px; }} figcaption span {{ color:#6b7280; font-size:12px; }}
</style></head><body>
<h1>知识卡优化试点 · 真实界面验收</h1>
<p class="lead">2026-12-05 · 累计 3060 张卡片已回写并生成 v2；只读截图，未再改数据。
对照报告：<a href="../kb_optimize_pilot_20261205.md">kb_optimize_pilot_20261205.md</a></p>
<div class="gallery">{items}</div></body></html>"""
OUT.mkdir(parents=True, exist_ok=True)
(OUT / "index.html").write_text(html, encoding="utf-8")
print("WROTE", OUT / "index.html")
