"""造一份真机验收用的样例试卷（.cache/ui_sample.docx）。

★ 为什么不用 verify_* 里的内存样例：那些是**单测输入**（只含被测的那一段），
  真机要走的是「上传 → 切题 → 批量 AI → 选项图拆分 → 入库」整条链，
  卷面必须同时具备三段题型，否则切题器看到的上下文与真实卷子不同。

卷面结构（判据要求的三段）：
    一、单项选择题  4 题，其中第 3 题带「四图并排 + 上方 ABCD 字母」的选项图
    二、判断题      2 题（无选项行，只有「答案：对/错」）
    三、分析题      1 组，内含 (1)(2) 两个小题 → 题组 + 小题

运行：
    <py3.12> scripts/make_ui_sample_paper.py
产物：
    D:/tiku/.cache/ui_sample.docx
    D:/tiku/.cache/ui_montage.png   （四小图并排，供人工核对）
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

CACHE = Path(r"D:\tiku\.cache")
OUT_DOCX = CACHE / "ui_sample.docx"
OUT_PNG = CACHE / "ui_montage.png"

#: 四个小图的尺寸（互不相同，用来证明「不是四等分」那条判据）
BLOCKS = [(150, 110), (170, 100), (160, 120), (145, 105)]
LABELS = ["A", "B", "C", "D"]

LINES = [
    "一、单项选择题（每题 2 分，共 8 分）",
    "1. 45 钢中的 45 表示什么？",
    "A. 含碳量 0.45%",
    "B. 抗拉强度 450MPa",
    "C. 硬度 45HRC",
    "D. 屈服强度 45MPa",
    "答案：A",
    "2. 下列材料中淬透性最好的是？",
    "A. 20 钢",
    "B. 45 钢",
    "C. 40Cr",
    "D. T10",
    "答案：C",
    "3. 图示四个零件，属于轴类零件的是？",
    "4. 布氏硬度的符号是？",
    "A. HBW",
    "B. HRC",
    "C. HV",
    "D. HB",
    "答案：A",
    "二、判断题（每题 1 分，共 2 分）",
    "5. 铸铁的抗压强度高于抗拉强度。",
    "答案：对",
    "6. 钢的含碳量越高塑性越好。",
    "答案：错",
    "三、分析题（共 10 分）",
    "7. 阅读下列材料，回答问题。",
    "45 钢是机械制造中最常用的中碳钢，广泛用于制造轴、齿轮等零件。",
    "（1）说明 45 钢的含碳量范围。",
    "（2）说明淬火的主要目的。",
    "答案：（1）0.42%～0.50%。（2）提高硬度和耐磨性。",
]


def build_montage() -> bytes:
    """四小图并排（宽度互不相同、中间留明显白带）。"""
    from PIL import Image, ImageDraw

    gap = 26
    pad = 12
    total_w = sum(w for w, _ in BLOCKS) + gap * (len(BLOCKS) - 1) + pad * 2
    total_h = max(h for _, h in BLOCKS) + pad * 2
    img = Image.new("RGB", (total_w, total_h), "white")
    draw = ImageDraw.Draw(img)
    x = pad
    for (w, h), label in zip(BLOCKS, LABELS):
        y = pad + 10
        # 每个小图是不同的简单图形，避免四块长得一样导致「看不出拆错」
        draw.rectangle([x, y, x + w, y + h], outline="black", width=3)
        if label == "A":
            draw.line([x + 12, y + h // 2, x + w - 12, y + h // 2],
                      fill="black", width=4)
        elif label == "B":
            draw.ellipse([x + w // 4, y + h // 4,
                          x + w * 3 // 4, y + h * 3 // 4],
                         outline="black", width=4)
        elif label == "C":
            draw.polygon([(x + w // 2, y + 12), (x + 12, y + h - 12),
                          (x + w - 12, y + h - 12)], outline="black")
        else:
            draw.line([x + 12, y + 12, x + w - 12, y + h - 12],
                      fill="black", width=4)
            draw.line([x + w - 12, y + 12, x + 12, y + h - 12],
                      fill="black", width=4)
        x += w + gap
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def main() -> int:
    from docx import Document
    from docx.shared import Pt

    png = build_montage()
    CACHE.mkdir(parents=True, exist_ok=True)
    OUT_PNG.write_bytes(png)

    doc = Document()
    style = doc.styles["Normal"]
    style.font.size = Pt(11)

    # ★ 把「四图并排」插在第 3 题的选项位置：
    #   题号行 → 字母行（A/B/C/D 用空格拉开）→ 图片行。
    #   字母必须在**图片之外**的独立一行：`suggest_montage` 是拿页面行表
    #   里的字母坐标去和切出来的块配对，字母画在图里就配不上（会提示
    #   「有 4 块没找到字母」）。
    # ★ 顺序必须是「题干 → 字母行 → 图片 → 选项行 → 答案」。
    #   答案一旦被插到选项前面，切题器会在答案行就收尾本题，
    #   后面那四行选择项归到下一题去 —— 表现为「第 3 题选项空、
    #   第 4 题多出四个 A~D」，而接口全 200。
    for line in LINES:
        doc.add_paragraph(line)
        if line.startswith("3. 图示四个零件"):
            doc.add_paragraph("A            B            C            D")
            doc.add_picture(io.BytesIO(png), width=Pt(330))
            doc.add_paragraph("A. A 类零件")
            doc.add_paragraph("B. B 类零件")
            doc.add_paragraph("C. C 类零件")
            doc.add_paragraph("D. D 类零件")
            doc.add_paragraph("答案：B")

    doc.save(str(OUT_DOCX))
    print(f"已生成：{OUT_DOCX}")
    print(f"拼图：{OUT_PNG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
