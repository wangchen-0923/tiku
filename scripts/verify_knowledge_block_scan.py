# -*- coding: utf-8 -*-
"""块体检判据的**一致性与校准**验证（方案 49 §B5，2026-12-06 二次校准）。

    python scripts/verify_knowledge_block_scan.py

三组判据：

S1 代码 ↔ 库内数据一致
   用 `block_scan.scan_block()` 对库内每个活块重算，与三列存量逐块比对。
   ★ 这一组治的是「判据改了、数据没回填」——表现是界面显示 A，实际按 B 对待，
     两边都不报错。判据一旦调整，必须回填并让这一组变绿。

S2 四条校准用例（都是真实踩过的误判）
   · `29.530588日`   小数尾巴不能判噪声（旧判据误伤整块 727 字）
   · `图3-38胀紧连接原理` 图注结尾不算截断（旧判据让 194 个块降 B）
   · 版权声明在块首  → C（整块是版权页，LJCL seq524）
   · 版权声明在块尾  → B + PUBLISH_TAIL 污染带（JXJC seq622，附表主体仍可引）

S3 区间语义
   缺陷带必须带 start/end；TAIL 必须是零宽；污染带区间落在正文范围内。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

PASS = 0
FAIL = 0
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {name}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILS.append(name)
        print(f"  FAIL {name}" + (f"  —— {detail}" if detail else ""))


def s1_parity() -> None:
    print("\n【S1 · 代码 ↔ 库内数据】")
    from apps.knowledge.block_scan import scan_block
    from apps.knowledge.models import KnowledgeSourceBlock

    rows = KnowledgeSourceBlock.objects.filter(deleted_at__isnull=True).values(
        "id", "seq", "text", "quality_grade", "quality_defects", "quality_anchors",
    )
    total = 0
    grade_mismatch: list[str] = []
    defect_mismatch: list[str] = []
    anchor_mismatch: list[str] = []
    for r in rows:
        total += 1
        g, d, a = scan_block(r["text"])
        if g != (r["quality_grade"] or "A"):
            grade_mismatch.append(f"#{r['id']} 库={r['quality_grade']} 算={g}")
        if d != (r["quality_defects"] or []):
            defect_mismatch.append(f"#{r['id']}")
        if a != (r["quality_anchors"] or []):
            anchor_mismatch.append(f"#{r['id']}")

    check("活块数量 > 0", total > 0, f"{total} 块")
    check("分级一致", not grade_mismatch,
          f"{len(grade_mismatch)} 块不一致 {grade_mismatch[:3]}")
    check("缺陷带一致", not defect_mismatch,
          f"{len(defect_mismatch)} 块不一致 {defect_mismatch[:3]}")
    check("锚点清单一致", not anchor_mismatch,
          f"{len(anchor_mismatch)} 块不一致 {anchor_mismatch[:3]}")


def s2_calibration() -> None:
    print("\n【S2 · 四条校准用例】")
    from apps.knowledge.block_scan import scan_block

    # 1) 小数尾巴不能判噪声
    text = "南北朝时期祖冲之所测的朔望月为29.530588日，与如今采用的数值只差0.3s。" * 6
    g, d, _ = scan_block(text)
    check("29.530588日 不判 NOISE", not any(x["code"] == "NOISE" for x in d), f"grade={g}")

    # 2) 图注结尾不算截断（不降级）
    text = ("滚动轴承由内圈、外圈、滚动体和保持架组成，内圈与轴颈配合。" * 3
            + "\n图3-38胀紧连接原理")
    g, d, _ = scan_block(text)
    check("图注结尾 → 仅 TAIL 标记、不降级为 B",
          g == "A" and any(x["code"] == "TAIL" for x in d), f"grade={g}")

    # 3) 版权声明在块首 → C
    text = ("郑重声明高等教育出版社依法对本书享有专有出版权。任何未经许可的复制、"
            "销售行为均违反《中华人民共和国著作权法》。" * 3)
    g, d, _ = scan_block(text)
    check("版权页在块首 → C", g == "C", f"grade={g}")

    # 4) 版权声明在块尾 → B + PUBLISH_TAIL
    # ★ 附表主体必须够长（真实案例 JXJC seq622 是 1199 字、声明落在 681 处）。
    #   若样例太短，声明会落进「块首 200 字」判定，测出来是 C —— 那是样例失真，
    #   不是判据有问题（第一次跑就踩了这个，记在这里）。
    table = "\n".join(
        f"{200 + i * 16} {224 + i * 16} {250 + i * 16} {280 + i * 16} "
        f"{315 + i * 16} {355 + i * 16} {400 + i * 16} {450 + i * 16}"
        for i in range(12)
    )
    text = ("普通V带基准长度附表2普通V带基准长度（摘自GB/T11544—2012) mm\n"
            "Y | Z | A | B | C | D | E\n" + table + "\n"
            + "参考文献：孙恒，葛文杰，机械原理[M]．9版．北京：高等教育出版社，2021."
            + "郑重声明高等教育出版社依法对本书享有专有出版权。")
    g, d, _ = scan_block(text)
    codes = {x["code"] for x in d}
    check("版权声明在块尾 → B（附表主体仍可引）",
          g == "B" and "PUBLISH_TAIL" in codes, f"grade={g} codes={sorted(codes)}")


def s3_spans() -> None:
    print("\n【S3 · 区间语义】")
    from apps.knowledge.models import KnowledgeSourceBlock

    bad_shape = 0
    tail_nonzero = 0
    out_of_range = 0
    span_codes = {"HEADER", "NOISE", "PUBLISH", "PUBLISH_TAIL", "BOILER", "PAGENO"}
    for b in KnowledgeSourceBlock.objects.filter(deleted_at__isnull=True).values(
            "seq", "text", "quality_defects"):
        for d in b["quality_defects"] or []:
            if "start" not in d or "end" not in d:
                bad_shape += 1
                continue
            if d.get("code") == "TAIL" and d["start"] != d["end"]:
                tail_nonzero += 1
            if d.get("code") in span_codes and not (0 <= d["start"] <= d["end"] <= len(b["text"] or "")):
                out_of_range += 1
    check("每条缺陷都带 start/end", bad_shape == 0, f"{bad_shape} 条缺字段")
    check("TAIL 是零宽标记", tail_nonzero == 0, f"{tail_nonzero} 条非零宽")
    check("污染带区间落在正文内", out_of_range == 0, f"{out_of_range} 条越界")


def main() -> int:
    print("=" * 62)
    print("块体检判据一致性验证（block_scan）")
    print("=" * 62)
    s1_parity()
    s2_calibration()
    s3_spans()
    print("\n" + "=" * 62)
    print(f"PASS {PASS} / FAIL {FAIL}")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  - {f}")
    print("=" * 62)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
