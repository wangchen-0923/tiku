# -*- coding: utf-8 -*-
"""《零件测量》知识体系包 · 第二轮全量核实的写回脚本。

    python scripts/migrate/_fix_ljcl_pack2.py            # 预览
    python scripts/migrate/_fix_ljcl_pack2.py --apply    # 写回

本轮范围：203 个知识点 / 684 条条目**全部逐条过筛**（不是抽样），
只对含硬事实（数值、标准号、公式、等级、术语定义）的条目做外部查证，
操作步骤类条目按内部一致性与已有国标口径核对。

★★ 每条改动都要求「原文逐字命中」，任一不命中即整体中止、一条都不写。
   这样最坏情况是脚本跑不动，而不是改错行。

★ 本轮只改文字，不增不删条目、不改节点名，因此**不需要**动标题与关联，
  库里用 sync_ljcl_entries.py 按「节点 code + entry.id 顺序」同步即可。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]

PACK = Path("docs/教材/零件测量-知识体系包.json")
SNAPSHOT = Path("docs/教材/零件测量-本轮核前快照-20261108-2.json")

# ── 改动清单 ──────────────────────────────────────────────────────────
# (编码, 条目序号, 原文, 新文, 依据)
FIXES: list[tuple[str, int, str, str, str]] = [
    (
        "LJCL-C02-T01-K04", 0,
        "游标卡尺的示值误差就是游标卡尺本身的制造精度，如分度值 0.02 mm 的游标卡尺示值误差为 ±0.02 mm。",
        "游标卡尺的示值误差反映其本身的制造精度，分度值 0.02 mm 的游标卡尺示值误差一般为 ±0.02 mm；"
        "同一分度值下量程越大，允许的示值误差也越大。",
        "GB/T 21389—2008 表 12：示值最大允许误差随测量范围上限增大而增大"
        "（0.02 分度值：上限 70 mm 为 ±0.02、150 mm 为 ±0.03……）；"
        "「分度值」不等于「示值误差」，原句把两者说成等同属概念混淆",
    ),
    (
        "LJCL-C03-T03-K07", 2,
        "圆柱度误差同样按 Δ = (Mmax − Mmin)/2 计算，区别在于取各截面所有读数中的最大值作为被测工件的圆柱度误差。",
        "圆柱度误差同样按 Δ = (Mmax − Mmin)/2 计算，区别在于取各截面圆度误差值中的最大值作为被测工件的圆柱度误差。",
        "「所有读数中的最大值」是把单个读数当成误差值，与同节 K03 的"
        "「取各截面误差中的最大值」自相矛盾；圆柱度取各截面误差的最大值",
    ),
    (
        "LJCL-C03-T06-K02", 1,
        "根据被测对象的不同，圆跳动可分为径向圆跳动、轴向圆跳动、斜向圆跳动和给定方向的圆跳动。",
        "根据被测对象和测量方向的不同，圆跳动可分为径向圆跳动、轴向（端面）圆跳动、斜向圆跳动和给定角度的斜向圆跳动四类。",
        "GB/T 1182 圆跳动分四类：径向、端面、斜向、斜向（给定角度的）；"
        "第四类不是「给定方向的圆跳动」——「在给定方向上测得的读数差」是圆跳动的**测量**定义，不是它的分类",
    ),
    (
        "LJCL-C05-T03-K03", 1,
        "先根据梯形螺纹的公称直径查梯形螺纹基本尺寸数值表得到中径尺寸，例如公称直径 40 mm 的中径尺寸为 35.000 mm。",
        "先按梯形螺纹的公称直径和螺距查基本尺寸表得到中径，例如 Tr40×10 的中径为 35.000 mm，可按 d2 = d − 0.5P 验算。",
        "GB/T 5796.1：d2 = d − 0.5P。Tr40×10 → 35.000 mm 成立，但 Tr40×7 的中径是 36.500 mm；"
        "原句只给公称直径，读者会误以为直径 40 的梯形螺纹中径恒为 35.000",
    ),
]


def main() -> int:
    apply = "--apply" in sys.argv

    data = json.loads(PACK.read_text(encoding="utf-8"))
    index: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for ch in data["chapters"]:
        for t in ch["tasks"]:
            for k in t["knowledge"]:
                index[k["code"]] = k["entries"]
                names[k["code"]] = k["name"]

    # ── 校验：每条都必须在包内逐字命中，否则整体中止 ──
    bad = []
    for code, i, old, _new, _why in FIXES:
        if code not in index:
            bad.append(f"{code} 不在包内")
            continue
        entries = index[code]
        if i >= len(entries):
            bad.append(f"{code}#{i} 越界（该点只有 {len(entries)} 条）")
            continue
        if entries[i] != old:
            bad.append(f"{code}#{i} 原文不匹配\n     包内：{entries[i]}\n     期望：{old}")
    if bad:
        print("✗ 前置校验失败，未做任何修改：")
        for b in bad:
            print("   -", b)
        return 1

    print(f"包：{PACK.name}  知识点 {len(index)} 个 / 条目 {sum(len(v) for v in index.values())} 条")
    print(f"待改 {len(FIXES)} 处：\n")
    for code, i, old, new, why in FIXES:
        print(f"[{code}#{i}] 「{names[code]}」")
        print(f"  - {old}")
        print(f"  + {new}")
        print(f"  依据：{why}")
        print(f"  字数：{len(old)} → {len(new)}（上限 90）")
        print()

    overflow = [(c, i, len(n)) for c, i, _o, n, _w in FIXES if len(n) > 90]
    assert not overflow, f"超长条目：{overflow}"

    if not apply:
        print("（预览模式，未写文件；加 --apply 生效）")
        return 0

    SNAPSHOT.write_text(
        json.dumps(json.loads(PACK.read_text(encoding="utf-8")),
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"已备份本轮核前快照：{SNAPSHOT}")

    for code, i, _old, new, _why in FIXES:
        index[code][i] = new

    PACK.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写回 {PACK}")

    # ── 事后自检：逐条回读 ──
    back = json.loads(PACK.read_text(encoding="utf-8"))
    got: dict[str, list[str]] = {}
    for ch in back["chapters"]:
        for t in ch["tasks"]:
            for k in t["knowledge"]:
                got[k["code"]] = k["entries"]
    miss = [(c, i) for c, i, _o, n, _w in FIXES if got[c][i] != n]
    print(f"自检：{len(FIXES) - len(miss)}/{len(FIXES)} 条已落盘，未命中 {len(miss)}")
    return 0 if not miss else 1


if __name__ == "__main__":
    sys.exit(main())
