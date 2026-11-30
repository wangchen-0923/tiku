"""「看整体」用答题卡模板大题外框（不再切边缘）验收画廊。"""
from pathlib import Path

BASE = Path("D:/tiku/artifacts/section_box_screens")
shots = [
    ("02-看整体-大题区域裁切.png", "① 看整体：模板大题外框",
     "整页图按答题卡模板的 section_box（166×30.9mm）裁切放大，完整显示整道填空题的表格边框、题号列与全部填空行；红框标出当前批的第31题。"),
    ("框线对比-旧切图vs新模板.png", "② 框线来源对比",
     "旧方案用切图外接框（135mm，蓝）会切掉左右边框/题号列与新方案用模板大题框（166mm，红）完整包住印刷外框的对比。"),
]
cards = "\n".join(
    f'''<figure><img src="{name}" alt="{title}"><figcaption>
    <b>{title}</b><span>{desc}</span></figcaption></figure>'''
    for name, title, desc in shots)

html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>看整体·模板大题外框验收</title>
<style>
body{{margin:0;background:#f5f6f8;color:#1f2329;font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif}}
header{{background:#fff;padding:22px 32px;border-bottom:1px solid #e5e6eb}}
h1{{margin:0 0 6px;font-size:22px}}
header p{{margin:0;color:#646a73;font-size:14px}}
main{{padding:28px 32px;display:grid;gap:26px;max-width:1000px;margin:0 auto}}
figure{{margin:0;background:#fff;border:1px solid #e5e6eb;border-radius:8px;overflow:hidden}}
figure img{{width:100%;display:block}}
figcaption{{padding:14px 18px;display:flex;flex-direction:column;gap:6px}}
figcaption b{{font-size:16px}}
figcaption span{{color:#646a73;font-size:13px;line-height:1.6}}
.note{{background:#e8f5e9;border:1px solid #b7dfb9;border-radius:8px;padding:14px 18px;
color:#256029;font-size:13px;line-height:1.7}}
</style></head><body>
<header><h1>「看整体」用答题卡模板大题外框 · 不再切边缘</h1>
<p>测试1020副本（作业3277）· 三、填空题 · 答题卡模板 section_box 直接读取 · Edge 真实界面截图</p></header>
<main>
{cards}
<div class="note"><b>改动要点：</b>上一轮用「同大题切图外接框」当大题区域（137mm），会切掉印刷边框与题号列；
本轮改为直接读答题卡模板里排版时就算好的大题精确外框 <code>pages[].section_boxes[section_order]</code>（166mm），
并与扩张墨迹取并集以防切掉越界字顶。<b>零图像识别、零新接口</b>——模板本身就有精确几何，比 OCR 识别框线更可靠。
DOM 断言：imgWidth=126.5%（210/166）、left=-13.25%（-22/166）、红框存在；专项 21/21、回归全通过。</div>
</main></body></html>"""

(BASE / "index.html").write_text(html, encoding="utf-8")
print("written", BASE / "index.html")
