#!/usr/bin/env python
"""尺寸标注 → TeX（`formula.to_tex`）：公式符号能不能真的变成公式

    python scripts/verify_ingest_formula_tex.py

背景（2026-11-07 反馈：「公式符号仍然识别不出来，调用了 AI 也识别不到 φ
和上下偏差」）：以前这一层只把 `Φ` 统一成 `φ`，**不动结构** —— 卷面上的
`φ50+0.025-0.013` 进来是一串平文本，上下偏差只能写成 `+a-b`，读起来像算式。
本次给 `formula.py` 加 `to_tex()`：把**结构明确**的写法包成 TeX。

判据五组：
  A. 接上了 —— `enhance_fields()` 真的调了 `to_tex()`，且顺序是「先统一符号、
     再定结构」（反过来 `Φ50±0.05` 会整条漏掉）。
  B. 行为对 —— 六种写法各自的 TeX；**幂等**；**数字一个都不变**；
     已经在 `$…$` 里的段不重复包。
  C. 不乱动 —— 算式（`3+0.5-0.2`）、误差（`+0.01mm`）、无符号句子原样返回。
  D. 说清楚 —— 坏字形（`0φφφφ`）报 `FORMULA_GLYPH_LOST`；而**修好之后的**
     公差题不许再报「偏差没有配尺寸」（`FORMULA_TOL_ORPHAN` 必须跳过公式段，
     否则每道公差题都带一条假告警 —— 第一版就是这样）。
  E. 走到链路 —— `pipeline._enhance_formulas()` 就地改写 `raw_segment`，
     并写出 `FORMULA_TEXT_FIXED` 告警；`answer` 是 dict 时形状不被破坏。

★ 不连数据库、不需要跑服务：全是纯函数。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.ingest import formula  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


# ══════════════════════════════════════════════════════════════
#  A · 接上了
# ══════════════════════════════════════════════════════════════
def part_wired() -> None:
    src = (ROOT / "server" / "apps" / "ingest" / "formula.py").read_text(
        encoding="utf-8")
    check("A01 有 to_tex() 实现", "def to_tex(" in src, "")
    check("A02 ★ enhance_fields() 真的调了它（不是写了个没人用的函数）",
          "to_tex(new)" in src, "")
    # ★ 顺序：normalize 在前、to_tex 在后。反过来 `Φ50±0.05` 里 Φ 还没变 φ，
    #   直径规则整条认不出来 —— 而且不会报错，只是少改了一处。
    #
    # ★★ 2026-11-10 改锚点：原来找的是 `normalize(value)`，而 L0（矢量层）
    #   把 `enhance_fields` 里那个变量改叫 `new` 了 —— 于是 `find()` 返回 -1，
    #   这条**变红**。红得对：判据锚在变量名上，改名就失效。
    #   现在按「三段调用的先后」断言，比原来更严 —— 多钉了一条
    #   「结构词典必须早于 normalize」（先 normalize 会把 `Φ→φ` 改掉键，
    #   整张词典静默失效）。
    #   ★ 不删、不放宽：只把锚点从「变量名」换成「调用序列」。
    i_lex = src.find("_apply_lexicon(value, lexicon)")
    i_norm = src.find("normalize(new)")
    i_tex = src.find("to_tex(new)")
    check("A03 ★ 顺序是 词典 → normalize → to_tex",
          0 <= i_lex < i_norm < i_tex,
          f"lexicon@{i_lex} normalize@{i_norm} to_tex@{i_tex}")
    check("A04 认 diameter 的字符类覆盖 Φ/Ø/∅ 等印法",
          all(c in src for c in ("Φ", "Ø", "∅")), "")
    check("A05 偏差限定 2–3 位小数（否则算式 3+0.5-0.2 会被当公差）",
          r"\d{2,3}" in src, "")


# ══════════════════════════════════════════════════════════════
#  B · 行为
# ══════════════════════════════════════════════════════════════
#: (输入, 期望输出, 说明)
CASES: list[tuple[str, str, str]] = [
    (r"公称尺寸为φ50+0.025-0.013mm",
     r"公称尺寸为$\varphi 50^{+0.025}_{-0.013}$mm",
     "φ + 上下两个偏差"),
    (r"φ50+0.025-0mm",
     r"$\varphi 50^{+0.025}_{0}$mm",
     "下偏差为 0"),
    (r"φ50+0.025/0mm",
     r"$\varphi 50^{+0.025}_{0}$mm",
     "斜杠写法的下偏差 0"),
    (r"无 φ 的尺寸 50+0.025-0.013 的轴",
     r"无 φ 的尺寸 $50^{+0.025}_{-0.013}$ 的轴",
     "没有直径符号的尺寸也要包"),
    (r"φ50±0.05 的孔",
     r"$\varphi 50\pm 0.05$ 的孔",
     "对称公差 ±"),
    (r"φ50H7/g6 的配合",
     r"$\varphi 50\mathrm{H7/g6}$ 的配合",
     "配合代号要正体"),
    (r"φ50H7 的孔",
     r"$\varphi 50\mathrm{H7}$ 的孔",
     "单边配合代号"),
    (r"φ80mm 的轴",
     r"$\varphi 80$mm 的轴",
     "只有直径+尺寸（单位留在公式外）"),
    (r"面积为 5mm2",
     r"面积为 5$\mathrm{mm}^{2}$",
     "单位上标"),
    (r"$\varphi $80mm",
     r"$\varphi 80$mm",
     "★ 修「φ 进了公式、数字没进」的撕裂写法"),
    (r"$\varphi $80+0.06-0mm",
     r"$\varphi 80^{+0.06}_{0}$mm",
     "★ 撕裂 + 公差一起修"),
    (r"已知 $x^2$ 与 φ30+0.02-0.01 无关",
     r"已知 $x^2$ 与 $\varphi 30^{+0.02}_{-0.01}$ 无关",
     "已有公式段原样保留，只包段外的"),
]


def part_behavior() -> None:
    for i, (src, want, desc) in enumerate(CASES, start=1):
        got, fixes = formula.to_tex(src)
        check(f"B{i:02d} {desc}", got == want, got)
        # 幂等：改完的都在 `$…$` 里，再跑一次必须不变
        again, _ = formula.to_tex(got)
        check(f"B{i:02d}b 幂等 · {desc}", again == got, again)
        # 数字序列不许变（与 normalize 同一条硬约束）
        check(f"B{i:02d}c 数字一个不变 · {desc}",
              formula.digits_of(got) == formula.digits_of(src),
              f"{formula.digits_of(src)} → {formula.digits_of(got)}")
        if not fixes:
            check(f"B{i:02d}d 有改动明细（老师要能查到改了什么）", False, "fixes 为空")


# ══════════════════════════════════════════════════════════════
#  C · 不乱动
# ══════════════════════════════════════════════════════════════
def part_untouched() -> None:
    for i, src in enumerate([
        r"3+0.5-0.2 的算式结果",
        r"误差为+0.01mm",
        r"变量 x 与 φ 的关系",
        r"M20×1.5 的螺纹",
        r"没有符号的一句话",
        r"",
    ], start=1):
        got, fixes = formula.to_tex(src)
        check(f"C{i:02d} 原样保留 {src!r}", got == src and not fixes, got)


# ══════════════════════════════════════════════════════════════
#  D · 坏字形与假告警
# ══════════════════════════════════════════════════════════════
def part_suspects() -> None:
    # 真实坏串（批次 6039 第 31 题，卷面是 20 φ +0.021 / 0）
    broken = "尺寸20φ 0φφφφ-0.021和2000-0.029"
    codes = [s["code"] for s in formula.suspects(broken)]
    check("D01 ★ 坏字形（0φφφφ）报 FORMULA_GLYPH_LOST",
          "FORMULA_GLYPH_LOST" in codes, str(codes))
    check("D02 坏字形的 hint 说清「去对照原图」",
          any("原图" in s["hint"] for s in formula.suspects(broken)), "")

    # ★★ 误报闸门：正常的误差值 `+0.01mm` / 正常公差 `φ50+0.025-0.013`
    #    都不许报。第一版还有一条 `FORMULA_TOL_ORPHAN`（任何漂着的偏差值），
    #    实测它把「校对后的实际示值误差为+0.01mm」判成「公差被拍平了」——
    #    噪声会淹掉真错（V-123 的老账），所以整条删掉，只留高精度的
    #    `GLYPH_LOST`。
    for i, text in enumerate([
        "校对后的实际示值误差为+0.01mm",
        "间隙配合的孔和轴,已知公称尺寸为φ50+0.025-0.013mm",
        "该轴的上偏差为-0.02",
        "φ50±0.05 的孔与轴",
    ], start=3):
        got = [s["code"] for s in formula.suspects(text)]
        check(f"D{i:02d} 不误报：{text[:22]}…", got == [], str(got))

    # 修好之后仍然不许冒出新告警（`to_tex` 的输出要能过可疑项这一关）
    fixed, _ = formula.to_tex(r"φ50+0.025-0.013mm")
    check("D07 ★ 修好的公差题零告警（公式段不参与可疑项判定）",
          formula.suspects(fixed) == [], str(formula.suspects(fixed)))

    # 小数点后被吃掉一位的情形（`0.φφ`）
    check("D08 小数点后的 φ 也认（0.φφ）",
          "FORMULA_GLYPH_LOST" in
          [s["code"] for s in formula.suspects("公差为0.φφmm")], "")

    check("D09 一条题最多两条提示（多了等于没报）",
          formula.MAX_SUSPECTS_PER_ITEM == 2, "")


# ══════════════════════════════════════════════════════════════
#  E · 走到链路：_enhance_formulas 就地改写 + 告警
# ══════════════════════════════════════════════════════════════
def part_pipeline() -> None:
    from apps.ingest.pipeline import _enhance_formulas

    raw = {
        "stem_text": "公称尺寸为φ50+0.025-0.013mm,求最大间隙",
        "options": [
            {"label": "A", "content_text": "φ50±0.05"},
            {"label": "B", "content_text": "50+0.02-0.01"},
        ],
        "answer": {"value": "A"},
        "explanation": "",
        "warnings": [],
    }
    _enhance_formulas([raw])

    check("E01 题干被包成 TeX",
          "$\\varphi 50^{+0.025}_{-0.013}$" in raw["stem_text"], raw["stem_text"])
    check("E02 选项也走同一条路",
          all("$" in o["content_text"] for o in raw["options"]),
          str([o["content_text"] for o in raw["options"]]))
    check("E03 answer 是 dict 时形状不被破坏（V-122 的回归闸门）",
          isinstance(raw["answer"], dict) and raw["answer"].get("value") == "A",
          str(raw["answer"]))
    check("E04 写了 FORMULA_TEXT_FIXED 告警（老师看得见改了什么）",
          any("FORMULA_TEXT_FIXED" in w for w in raw["warnings"]),
          " / ".join(raw["warnings"])[:120])
    check("E05 改动明细留档（含 rule 与 count）",
          bool(raw.get("formula_fixes"))
          and all("rule" in f and "count" in f for f in raw["formula_fixes"]),
          str(raw.get("formula_fixes"))[:160])


def main() -> int:
    part_wired()
    part_behavior()
    part_untouched()
    part_suspects()
    part_pipeline()

    bad = [r for r in results if not r[1]]
    print("-" * 60)
    print(f"PASS {len(results) - len(bad)} / FAIL {len(bad)}")
    if bad:
        print("\n失败项：")
        for name, _, detail in bad:
            print(f"  · {name}  {detail}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
