"""「看整体」裁到大题区域验收画廊。"""
from pathlib import Path

BASE = Path("D:/tiku/artifacts/section_view_screens")
shots = [
    ("01-阅卷页-单题切图.png", "① 默认：单题切图",
     "未点看整体时只显示当前第31题一格（放大到243%），老师逐题细批。"),
    ("02-看整体-大题区域裁切.png", "② 看整体：整道大题裁切",
     "点「看整体」后整页图被裁到整道填空题答题区并放大，红框标出正在批的第31题。"),
]
cards = "\n".join(
    f'''<figure><img src="{name}" alt="{title}"><figcaption>
    <b>{title}</b><span>{desc}</span></figcaption></figure>'''
    for name, title, desc in shots)

html = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>看整体·大题区域裁切验收</title>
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
.note{{background:#fff8e6;border:1px solid #ffe0a3;border-radius:8px;padding:14px 18px;
color:#8a6d1f;font-size:13px;line-height:1.7}}
</style></head><body>
<header><h1>「看整体」裁到大题区域 · 界面验收</h1>
<p>测试1020副本（作业3277）· 三、填空题 seq31~40 · Edge 无头浏览器真实操作截图</p></header>
<main>
{cards}
<div class="note"><b>验收要点：</b>① 点「看整体」显示的是整道填空题答题区（多个空/多行），
而不是整张答题卡加小红框；② 整页扫描图按大题外接矩形裁切并放大铺满，无变形；
③ 红框标出当前正在批的小题；④ DOM 断言：容器纵横比 4.81、图片放大到 154%、红框存在；
⑤ 单题 rect / overall_rect 等旧字段保持不变，前后端类型检查与构建通过。</div>
</main></body></html>"""

(BASE / "index.html").write_text(html, encoding="utf-8")
print("written", BASE / "index.html")
