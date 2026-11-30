"""造一张「假答题卡」的摄像头画面（Y4M），喂给无头浏览器当摄像头。

用途：手机采集页需要在**真实浏览器**里被验收，但 CI/本机没有摄像头。
Chromium 支持 `--use-file-for-fake-video-capture=<file.y4m>`，于是我们
画一张带四角定位块的答题卡，转成 I420 的 Y4M 灌进去。

★ 为什么不用 `--use-fake-device-for-media-stream` 自带的彩条：
  彩条里没有「四个差不多大的黑色方块」，检测器永远找不到角标，
  验收就只剩「页面能打开」——那不能证明自动采集真的能用。

席位：纸张 A4 纵向，四角 6mm 黑块，边距按 `SheetStyle.margin_mm` 的
默认量级（20mm）。

★★ 画面必须是 **1920×1080（16:9）**，不能是 4:3。
   采集页的 `getUserMedia` 请求的是 `1920×1080`，Chromium 的假摄像头
   会把源文件**按目标比例裁切**：用 4:3 的源，上下各被切掉 12.5%，
   四个角标只剩上面两个。第一次跑就栽在这里，页面提示「只找到 2 个角标」，
   而实际画面上四个角块清清楚楚（截图 `h5_01_viewfinder.png` 留证）。

用法：
    python scripts/make_fake_card_y4m.py [输出路径]
默认写到 `artifacts/collect/fake_card.y4m`。
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "artifacts" / "collect" / "fake_card.y4m"

W, H = 1920, 1080
FRAMES = 3
BG = (138, 143, 150)          # 桌面：中性灰，避免整幅过曝判据误伤
PAPER = (250, 250, 248)
INK = (18, 18, 18)

MM_PER_PAGE = (210.0, 297.0)  # A4 纵向
ANCHOR_MM = 6.0
MARGIN_MM = 20.0


def build_card() -> Image.Image:
    """画一帧：灰桌面 + 一张 A4 卡 + 四个角标 + 一点题目痕迹。"""
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # 卡高占画面 94%：落在「卡片面积占画面 30%–90%」的中段
    page_h = int(H * 0.96)
    page_w = int(page_h * MM_PER_PAGE[0] / MM_PER_PAGE[1])
    left = (W - page_w) // 2
    top = (H - page_h) // 2
    right = left + page_w
    bottom = top + page_h
    d.rectangle([left, top, right, bottom], fill=PAPER, outline=(200, 200, 200))

    px_per_mm = page_h / MM_PER_PAGE[1]
    anchor = max(8, int(round(ANCHOR_MM * px_per_mm)))
    m = int(round(MARGIN_MM * px_per_mm))

    for (x, y) in (
        (left + m, top + m),
        (right - m - anchor, top + m),
        (right - m - anchor, bottom - m - anchor),
        (left + m, bottom - m - anchor),
    ):
        d.rectangle([x, y, x + anchor, y + anchor], fill=INK)

    # 标题条 + 若干填涂块：让它看起来像一张卡，而不是四个孤立的黑点
    d.rectangle([left + m, top + m + anchor + 30,
                 right - m, top + m + anchor + 30 + 46], fill=(60, 60, 60))

    iso = left + m + 10
    row_y = top + m + anchor + 140
    for _ in range(6):
        d.rectangle([iso, row_y, iso + 320, row_y + 30], fill=(120, 120, 120))
        row_y += 70

    # 填涂块：**只比角标大 20%**。
    # ★ 第一版写成固定 46px（= 2 倍角标），结果被检测器的
    #   「四个角标尺寸相近」判据挡了下来——那是判据在正确工作，
    #   真实答题卡上的填涂框（2–3mm）本来就比角标（6mm）小。
    #   这里放大 20% 是有意的：让「按面积选」和「按离画面中心最远选」
    #   两种策略在这张图上会给出不同结果，用来证明选择策略是对的。
    box = max(10, int(round(anchor * 1.2)))
    gap = box + int(round(14 * px_per_mm))
    col_x = left + page_w // 2 + int(round(20 * px_per_mm))
    row_y0 = top + m + anchor + int(round(40 * px_per_mm))
    for r in range(8):
        for c in range(4):
            x = col_x + c * gap
            y = row_y0 + r * gap
            # ★ 不许越出纸面：画到灰底上的黑块会变成「离画面中心最远」的
            #   假角标，把四角定位带偏（第一版就画到了纸外）
            if x + box > right - m or y + box > bottom - m:
                continue
            d.rectangle([x, y, x + box, y + box],
                        outline=(90, 90, 90), width=max(1, box // 12))
            if (r + c) % 3 == 0:
                d.rectangle([x + 2, y + 2, x + box - 2, y + box - 2], fill=INK)
    return img


def to_yuv420(img: Image.Image) -> tuple[bytes, bytes, bytes]:
    """RGB → I420（BT.601 有限范围），返回三个平面。"""
    import numpy as np

    a = np.asarray(img, dtype=np.float32)
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    y = (0.257 * r + 0.504 * g + 0.098 * b + 16.0).clip(0, 255)
    u = (-0.148 * r - 0.291 * g + 0.439 * b + 128.0).clip(0, 255)
    v = (0.439 * r - 0.368 * g - 0.071 * b + 128.0).clip(0, 255)

    yp = y.astype(np.uint8)
    # 4:2:0：2×2 取平均再抽样
    up = u.reshape(H // 2, 2, W // 2, 2).mean(axis=(1, 3)).astype(np.uint8)
    vp = v.reshape(H // 2, 2, W // 2, 2).mean(axis=(1, 3)).astype(np.uint8)
    return yp.tobytes(), up.tobytes(), vp.tobytes()


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    out.parent.mkdir(parents=True, exist_ok=True)

    img = build_card()
    yp, up, vp = to_yuv420(img)

    header = f"YUV4MPEG2 W{W} H{H} F30:1 Ip A1:1 C420mpeg2\n".encode("ascii")
    with out.open("wb") as f:
        f.write(header)
        for _ in range(FRAMES):
            f.write(b"FRAME\n")
            f.write(yp)
            f.write(up)
            f.write(vp)

    # 顺手存一张 PNG：截图脚本要拿它做「画面对不对」的对照
    png = out.with_suffix(".png")
    img.save(png)
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {FRAMES} 帧)")
    print(f"wrote {png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
