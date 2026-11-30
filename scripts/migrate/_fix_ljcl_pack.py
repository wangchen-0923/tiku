# -*- coding: utf-8 -*-
"""《零件测量》知识点包 —— 国标校核后的更正与补全（只改知识体系包，不动库）。

    python scripts/migrate/_fix_ljcl_pack.py            # 预览
    python scripts/migrate/_fix_ljcl_pack.py --apply    # 写回

★ 每条改动都要求「原文逐字命中」，命中不了就整体中止（不做模糊替换）。
  否则一处措辞微调会让后面所有替换悄悄落空。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

PACK = Path("docs/教材/零件测量-知识体系包.json")
SNAP = Path("docs/教材/零件测量-校核前快照-20261108.json")

# ── 更正：把错的改成对的 ────────────────────────────────────────────────────
# (节点 code, 条目序号, 原文, 更正文, 依据)
FIXES: list[tuple[str, int, str, str, str]] = [
    (
        "LJCL-C03-T02-K02", 0,
        "在平行于基准 A 的给定平面内与给定方向上，直线度公差带是间距等于公差值 t 的两平行直线所限定的区域，适用于平面内的直线。",
        "在给定平面内，直线度公差带是间距等于公差值 t 的两平行直线所限定的区域，适用于平面内的直线；直线度属于形状公差，不标注基准。",
        "GB/T 1182：形状公差是对单一要素提出的要求，**无基准**；公差带为距离为 t 的两平行直线之间的区域",
    ),
    (
        "LJCL-C05-T01-K02", 4,
        "锯齿形螺纹工作面的牙型角为 3°、非工作面的牙型角为 30°，广泛用于单向受力的传动机构，外螺纹牙根处有圆角可减轻应力集中、牙根强度高。",
        "锯齿形螺纹的牙型为不等腰梯形，工作面（承载侧）的牙侧角为 3°、非工作面的牙侧角为 30°，牙型角为 33°；广泛用于单向受力的传动机构，外螺纹牙根处有圆角可减轻应力集中、牙根强度高。",
        "GB/T 13576《锯齿形(3°、30°)螺纹》：牙侧角 3°/30°（单侧牙面与垂直面的夹角），牙型角 = 3° + 30° = 33°",
    ),
    (
        "LJCL-C03-T05-K02", 2,
        "导出点的位置度公差带形状是一个球面。",
        "导出点的位置度公差带是直径等于公差值 t 的球面所限定的区域（即一个球），标注时公差值前加 Φ。",
        "GB/T 1182：点的位置度公差带是直径等于公差值 t 的球面所限定的区域",
    ),
    (
        "LJCL-C04-T02-K01", 3,
        "电动轮廓仪测量法的测量范围为 Ra 0.025～6.3 μm，是 Ra 值测量最常用的方法，便携式电动轮廓仪可在生产现场使用。",
        "电动轮廓仪（触针式）测量法的测量范围为 Ra 0.025～6.3 μm（Rz 0.1～25 μm），是 Ra 值测量最常用的方法，便携式电动轮廓仪可在生产现场使用。",
        "经典“五种表面粗糙度检测方法”对照表：电动轮廓仪 Ra 0.025～6.3、Rz 0.1～25",
    ),
    (
        "LJCL-C03-T03-K02", 3,
        "常用 2α = 90° 的 V 形块测量时，K 的值取 2。",
        "常用 2α = 90° 的 V 形块测量三棱圆（棱边数 n = 3）时，K 的值取 2；棱边数不同，K 值也不同。",
        "K 为换算系数，与棱边数 n 和 V 形块夹角 2α 共同决定；2α=90° 时 n=3 对应 K=2",
    ),
    (
        "LJCL-C06-T02-K02", 2,
        "法兰盘上有 4 个 φ10H7 通孔，未注公差的尺寸按 IT12 级加工。",
        "法兰盘上有 4 个 Φ10H7 通孔，未注公差的尺寸按 IT12 级加工。",
        "直径符号统一：全库其余 27 处均写作 Φ，此处为半角 φ，属输入不一致",
    ),
]

# ── 补全：原文没错，缺的是可命题的硬事实 ────────────────────────────────────
# (节点 code, 追加条目, 依据)
ADDS: list[tuple[str, str, str]] = [
    (
        "LJCL-C05-T01-K06",
        "普通螺纹的旋合长度按公称直径和螺距大小分为短旋合长度组 S、中等旋合长度组 N 和长旋合长度组 L 三组，其中中等旋合长度组 N 最常用。",
        "GB/T 197：普通螺纹旋合长度分 S / N / L 三组（原条目只讲“是什么”，没讲“分几组”）",
    ),
    (
        "LJCL-C05-T01-K11",
        "普通螺纹的公差等级用数字表示：内螺纹的中径和小径各规定 4、5、6、7、8 五级，外螺纹的中径规定 3～9 七级、大径规定 4、6、8 三级，其中 6 级为基本级、应用最广。",
        "GB/T 197 表 2～表 5（原条目只讲精密/中等/粗糙三级精度，没讲公差等级数字）",
    ),
    (
        "LJCL-C04-T02-K01",
        "干涉显微镜测量法利用光波干涉原理，以光波波长为基准测量，适用于 Rz 0.032～0.8 μm，是高精度表面（研磨、抛光等）的常用方法，须在计量室使用。",
        "经典“五种方法”对照表：干涉显微镜 Rz 0.032～0.8，原节点只列了四种，量程阶梯在 0.8 处断开",
    ),
]

# ── 节点改名（补全第 3 条使“四种”不再成立）──────────────────────────────────
RENAMES: list[tuple[str, str, str]] = [
    ("LJCL-C04-T02-K01", "表面粗糙度检测的四种常用方法", "表面粗糙度检测的常用方法",
     "补入干涉显微镜法后为五种，“四种”不再成立"),
]


def walk(pack: dict):
    for ch in pack["chapters"]:
        for t in ch["tasks"]:
            for kn in t["knowledge"]:
                yield ch, t, kn


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    pack = json.loads(PACK.read_text(encoding="utf-8"))
    index = {kn["code"]: kn for _c, _t, kn in walk(pack)}
    before_n = sum(len(kn["entries"]) for _c, _t, kn in walk(pack))
    before_p = len(index)

    # ① 前置断言：每个待改节点都在包里，且原文逐字命中
    problems: list[str] = []
    for code, idx, old, _new, _why in FIXES:
        kn = index.get(code)
        if kn is None:
            problems.append(f"节点不存在：{code}")
            continue
        if idx >= len(kn["entries"]):
            problems.append(f"{code} 条目只有 {len(kn['entries'])} 条，取不到 #{idx}")
            continue
        if kn["entries"][idx] != old:
            problems.append(f"{code}#{idx} 原文不匹配\n   期望：{old}\n   实际：{kn['entries'][idx]}")
    for code, _txt, _why in ADDS:
        if code not in index:
            problems.append(f"补全目标节点不存在：{code}")
    for code, old_name, _new_name, _why in RENAMES:
        kn = index.get(code)
        if kn is None:
            problems.append(f"改名节点不存在：{code}")
        elif kn["name"] != old_name:
            problems.append(f"{code} 节点名不匹配：期望「{old_name}」实际「{kn['name']}」")
    if problems:
        print("✗ 前置断言未通过，未做任何改动：")
        for p in problems:
            print("   ", p)
        return 1

    # ② 预览
    print("=== 更正 ===")
    for code, idx, old, new, why in FIXES:
        print(f"[{code}#{idx}]")
        print(f"   -  {old}")
        print(f"   +  {new}")
        print(f"   依据：{why}\n")
    print("=== 补全 ===")
    for code, txt, why in ADDS:
        print(f"[{code}] 追加：{txt}")
        print(f"   依据：{why}\n")
    print("=== 改名 ===")
    for code, o, n, why in RENAMES:
        print(f"[{code}] {o} → {n}（{why}）")

    # ③ 应用
    for code, idx, _old, new, _why in FIXES:
        index[code]["entries"][idx] = new
    for code, txt, _why in ADDS:
        index[code]["entries"].append(txt)
    for code, _o, n, _why in RENAMES:
        index[code]["name"] = n

    after_n = sum(len(kn["entries"]) for _c, _t, kn in walk(pack))
    print(f"\n条目 {before_n} → {after_n}（+{after_n - before_n}），知识点 {before_p} 个（不变）")

    if not args.apply:
        print("（预览模式，未写回；加 --apply 生效）")
        return 0

    if not SNAP.exists():
        shutil.copy2(PACK, SNAP)
        print(f"已备份 → {SNAP}")
    PACK.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写回 → {PACK}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
