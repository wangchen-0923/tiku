"""测试1020副本裁剪验收画廊（新旧对比 + 真实界面截图）。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "artifacts" / "clone_1020_new_crops"
REPORT = json.loads((BASE / "clone_report.json").read_text(encoding="utf-8"))
DIFF = REPORT["crop_diff"]
CROPS = BASE / "crops"
SCREENS = BASE / "screens"


def card(src: str, title: str, note: str, caption: str = "") -> str:
    return f"""<figure class="shot"><img src="{src}" alt="{title}" loading="lazy"/>
<figcaption><h3>{title}</h3><p>{note}</p>{f'<p class="cap">{caption}</p>' if caption else ''}</figcaption></figure>"""


items: list[str] = []
# 1) 界面截图
for name, title, note in [
    ("screens/01-副本作业阅卷页.png", "① 副本作业阅卷页",
     "真实界面：标题为「测试1020 · 新批改方案裁剪副本（验收专用）」。第31题切图中手写「10」字顶完整可见，未被旧方案切掉。"),
    ("screens/02-看整体-整题兜底.png", "② 看整体（整题兜底）",
     "裁剪异常时可按「看整体」查看整道大题的答题区，作为兜底方案。"),
    ("screens/03-看整体-高亮定位.png", "③ 看整体高亮定位",
     "整页答题区高亮，红框定位当前题；上一行答案仍在视野内但不误判为本题。"),
]:
    items.append(card(name, title, note))

# 2) 新旧对比图
for name, title, note in [
    ("crops/expanded-vs-old-context.png", "④ 扩张样本：新框 vs 旧框",
     "红框=新方案裁切范围，蓝框=旧方案。学生写「70」的字顶被旧蓝框切掉，新红框完整覆盖；红框顶部横线是答题区表格边框（本题为首行），非上一题答案。"),
    ("crops/clamped-sample.png", "⑤ 触上限样本：防串扰",
     "学生「10~80」写得过高，红框向上扩到相邻区上限（clamped=true）后停止；下一行「抗剪」未被框入，靠「看整体」兜底。"),
    ("crops/old-sample.jpg", "⑥ 旧方案切图（同一学生）",
     "作业428原切图：字顶被裁切框上沿切掉。" ),
    ("crops/expanded-sample.jpg", "⑦ 新方案切图（同一学生）",
     "副本3277切图：同一学生的同一题，字顶已完整保留。" ),
]:
    items.append(card(name, title, note))

stats = f"""
<div class="stats">
  <div><b>{DIFF['old_crops']}</b><span>原作业切图（未改动）</span></div>
  <div><b>{DIFF['new_crops']}</b><span>副本新切图</span></div>
  <div><b>{DIFF['expanded']}</b><span>触发定向扩张</span></div>
  <div><b>{DIFF['unchanged']}</b><span>墨迹在框内·保持原样</span></div>
  <div><b>{DIFF['clamped']}</b><span>触相邻行上限</span></div>
  <div><b>{DIFF['ink_found']}</b><span>检测到手写墨迹</span></div>
</div>
"""
sides = "、".join(f"{k} {v}条" for k, v in DIFF["sides"].items())

html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"/>
<title>测试1020副本 · 新裁剪方案验收</title>
<style>
body{{font-family:'Microsoft YaHei',sans-serif;background:#f5f7fa;color:#1f2937;margin:0;padding:24px;}}
header{{background:#fff;border-radius:12px;padding:24px 28px;margin-bottom:20px;box-shadow:0 1px 3px #0001;}}
h1{{font-size:22px;margin:0 0 8px;}} .sub{{color:#6b7280;font-size:14px;line-height:1.7;}}
a.btn{{display:inline-block;margin-top:12px;padding:8px 16px;background:#2563eb;color:#fff;border-radius:6px;text-decoration:none;font-size:14px;}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:20px 0;}}
.stats div{{background:#fff;border-radius:10px;padding:16px;text-align:center;box-shadow:0 1px 3px #0001;}}
.stats b{{display:block;font-size:26px;color:#2563eb;}} .stats span{{font-size:12px;color:#6b7280;}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:18px;}}
.shot{{background:#fff;border-radius:12px;overflow:hidden;margin:0;box-shadow:0 1px 3px #0001;}}
.shot img{{width:100%;display:block;background:#eee;}}
.shot figcaption{{padding:14px 18px;}} .shot h3{{font-size:16px;margin:0 0 6px;}}
.shot p{{font-size:13px;color:#4b5563;line-height:1.6;margin:0;}}
.shot .cap{{color:#9ca3af;font-size:12px;margin-top:4px;}}
.note{{background:#fffbeb;border-left:4px solid #f59e0b;padding:12px 16px;border-radius:6px;font-size:13px;line-height:1.7;margin-bottom:20px;}}
</style></head><body>
<header><h1>测试1020 · 新批改方案裁剪验收</h1>
<div class="sub">原作业 <b>428</b>（测试1020，未改动） → 副本 <b>{REPORT['clone_assignment']['id']}</b>（{REPORT['clone_assignment']['title']}）<br/>
重切结果：{DIFF['expanded']} 条触发定向扩张（{sides}），其中 {DIFF['clamped']} 条顶到相邻行上限；{DIFF['unchanged']} 条墨迹本就在框内，保持原样。<br/>
数据库：{REPORT['db']}　生成时间：{REPORT['generated_at']}</div>
<a class="btn" href="http://127.0.0.1:5173/assignments/{REPORT['clone_assignment']['id']}/review" target="_blank">打开副本阅卷页 →</a></header>
<div class="note"><b>验收要点：</b>① 副本切图里越界书写的字顶已完整保留；② 扩张受相邻行中线约束，未把上一题/下一题答案框入；③ 顶到上限仍切不全时，可用「看整体」兜底；④ 原作业428及其评分数据一字未动。</div>
{stats}
<div class="grid">{''.join(items)}</div>
</body></html>"""
out = BASE / "index.html"
out.write_text(html, encoding="utf-8")
print("[OK]", out)
