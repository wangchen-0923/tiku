"""量填空切图的真实几何，判断「把高度下限抬到 12mm」是否会串到上一行。

只读：不生成切图、不改数据。

判据来源：
  - 行距 = `layout_json` 里同一题相邻两行 `lines[].y_mm` 之差（下划线的 y）
  - 切图几何 = `FILL_BLANK_ASCENT_MM + FILL_BLANK_DESCENT_MM`（线下贴线、线上按字高）
  - 设计契约 = `FILL_CROP_SAFE_LINE_MM = FILL_CROP_LINE_MM + FILL_CROP_WHITE_BAND_MM`
"""
from __future__ import annotations

import sys

sys.path.insert(0, "D:/tiku/server")
sys.path.insert(0, "D:/tiku/.devdeps")

import django  # noqa: E402

django.setup()

from apps.omr.crops import (  # noqa: E402
    FILL_BLANK_ASCENT_MM,
    FILL_BLANK_DESCENT_MM,
    FILL_INK_EXPAND_MAX_MM,
)
from apps.sheet.constants import (  # noqa: E402
    FILL_CROP_LINE_MM,
    FILL_CROP_SAFE_LINE_MM,
    FILL_CROP_WHITE_BAND_MM,
)
from apps.sheet.models import SheetTemplate  # noqa: E402

TARGET_H_MM = 12.0


def main() -> int:
    cur_h = FILL_BLANK_ASCENT_MM + FILL_BLANK_DESCENT_MM
    print("── 现状 ──")
    print(f"切图几何：线上 ascent={FILL_BLANK_ASCENT_MM} + 线下 descent={FILL_BLANK_DESCENT_MM}"
          f" => 每空高 {cur_h:.1f}mm")
    print(f"设计契约：切图行高 {FILL_CROP_LINE_MM} + 白带 {FILL_CROP_WHITE_BAND_MM}"
          f" => 行距至少 {FILL_CROP_SAFE_LINE_MM:.1f}mm")
    print(f"若高度下限定为 {TARGET_H_MM}mm，须多取 {TARGET_H_MM - cur_h:.1f}mm；"
          f"线下已贴线不能动，只能往上取")
    print()

    gaps: dict[int, list[float]] = {}
    n_tpl = n_item = n_line = 0

    qs = (SheetTemplate.objects
          .exclude(layout_json=None)
          .only("id", "layout_json", "updated_at")
          .order_by("id"))

    for tpl in qs.iterator(chunk_size=100):
        layout = tpl.layout_json or {}
        n_tpl += 1
        for page in layout.get("pages") or []:
            for entry in page.get("fill_blanks") or []:
                n_item += 1
                ys = [float(ln["y_mm"]) for ln in (entry.get("lines") or [])
                      if ln.get("y_mm") is not None]
                n_line += len(ys)
                ys.sort()
                for a, b in zip(ys, ys[1:]):
                    if b - a > 0.1:
                        gaps.setdefault(tpl.id, []).append(round(b - a, 2))

    all_gaps = [g for v in gaps.values() for g in v]
    print(f"扫描：{n_tpl} 份答题卡模板 / {n_item} 道填空题 / {n_line} 个填空行 / "
          f"{len(all_gaps)} 组相邻行距")

    if not all_gaps:
        print("\n库里没有多行填空题，行距取代码注释的实测值 8.30mm 判断。")
        gap = 8.30
        src = "注释实测"
    else:
        ds = sorted(all_gaps)
        n = len(ds)
        gap = ds[n // 2]
        src = f"{n} 组实测中位数"
        print(f"行距分布(mm)：min={ds[0]:.2f} p10={ds[n // 10]:.2f} "
              f"中位={gap:.2f} p90={ds[n * 9 // 10]:.2f} max={ds[-1]:.2f}")
        below = sum(1 for d in ds if d < FILL_CROP_SAFE_LINE_MM)
        print(f"低于契约 {FILL_CROP_SAFE_LINE_MM:.1f}mm 的 {below} 组"
              f"（占 {below * 100 / n:.0f}%）")

    print()
    print("── 判定 ──")
    # 上沿 = y - H；上一行下划线在 y - gap 处。H > gap 就压过上一行的线。
    over = TARGET_H_MM - gap
    print(f"行距 {gap:.2f}mm（{src}）")
    print(f"上沿取 {TARGET_H_MM:.1f}mm 时，越过上一行下划线 {over:+.2f}mm")
    if over > 0:
        print(f"=> 会串行：上一行的字（字顶在线下约 7mm 处）被整段框进本空。")
        print(f"   **不得把高度下限抬到 {TARGET_H_MM}mm**。")
    else:
        print("=> 不会串行。")

    print()
    print("── 现有兜底 ──")
    headroom = gap - cur_h
    print(f"几何框上沿到上一行下划线余量 {headroom:.2f}mm；"
          f"`expand_fill_rect_by_ink` 向上最多扩 {FILL_INK_EXPAND_MAX_MM}mm，"
          f"但受上一行中线硬上限截断。")
    print(f"即：越界靠「触边才扩 + 中线封顶」自适应处理，不是靠抬高固定几何。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
