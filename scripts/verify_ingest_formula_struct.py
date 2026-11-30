#!/usr/bin/env python
"""矢量层还原上下标（L0 · `formula_lexicon`）：把「哪几个字是上标」从 PDF
span 的字号与基线里取出来，而不是让模型去猜

    python scripts/verify_ingest_formula_struct.py

背景（2026-11-10）：「公式识别不准」的主因不在模型 —— `extract.py` 把一行里
所有 span 的文本 `"".join(...)` 成一个字符串，上下标在**那一刻**就没了。
此后 `formula.to_tex()` 只能靠「公差必须 2–3 位小数」这类启发式反推，
而 `φ50+0.02-0.1`（位数不齐）它直接放弃。

判据六组：

  A. 接上了 —— `extract.py` 真的采了 `size`/`origin_y`/`flags`；
     `pipeline` 真的把 `meta["formula_lexicon"]` 传给了 `enhance_fields`；
     `to_tex` 里那条结构规则**排在直径规则之前**（否则 `φ80` 先被吃掉，
     `^{+…}` 漂在公式外面）。
  B. 端到端 —— **现造一份带真上下标的 PDF**，走 `extract_lines` 全链路，
     断言词典命中、题干变成 `$…^{+a}_{-b}$`。
  C. 行为对 —— 上下标判定、单位幂次、幂等、数字守恒。
  D. 不乱动 —— 四条反例，每条都对应一个真实踩过的坑：
       ① 同字号正文带 `flags=5`（真实卷子通病）→ 不许判成上标；
       ② 小字号但基线不动（小号注释）→ 不许判成上标；
       ③ OCR 通道（spans 无 size）→ 词典必须为空，不许推测；
       ④ 短键（`Z1`）→ 不许产出（`str.replace` 会从 `Z10` 里切走）。
  E. 冲突不猜 —— 同一拍平串两种结构 → 整条丢弃。
  F. 零回归 —— 不传词典时逐字节等于旧行为。

★ 不连数据库、不依赖外部服务；PDF 在临时目录现造现删。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.ingest import extract, formula, formula_lexicon as FL  # noqa: E402

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def sp(text: str, x0: float, x1: float, size: float = 10.5,
       oy: float = 700.0, flags: int = 4) -> dict:
    return {"text": text, "x0": x0, "x1": x1, "size": size,
            "origin_y": oy, "flags": flags}


# ══════════════════════════════════════════════════════════════
#  A · 接上了
# ══════════════════════════════════════════════════════════════
def part_wired() -> None:
    print("\n【A · 接上了】")
    ext_src = (ROOT / "server/apps/ingest/extract.py").read_text("utf-8")
    pipe_src = (ROOT / "server/apps/ingest/pipeline.py").read_text("utf-8")
    f_src = (ROOT / "server/apps/ingest/formula.py").read_text("utf-8")

    check("A01 ★ extract 采了 size", '"size": float(sp.get("size") or 0.0)' in ext_src)
    check("A02 ★ extract 采了 origin_y",
          '"origin_y"' in ext_src and 'sp.get("origin")' in ext_src)
    check("A03 ★ extract 采了 flags", '"flags": int(sp.get("flags") or 0)' in ext_src)
    check("A04 ★ 词典进了 meta", '"formula_lexicon": lexicon' in ext_src)
    check("A05 ★★ pipeline 把词典真的传下去了",
          "lexicon=meta.get(\"formula_lexicon\") or None" in pipe_src,
          "没传 = 这一层写了也不生效")
    check("A06 ★★ 结构规则排在直径规则之前",
          f_src.index("_struct_pass(s)") < f_src.index("_DIA_DIM_RE.sub"),
          "反了就会先包 `$\\varphi 80$`、`^{+…}` 漂在公式外")
    check("A07 ★ 判定只有一份实现",
          "def classify(" in (ROOT / "server/apps/ingest/formula_lexicon.py")
          .read_text("utf-8"))
    check("A08 ★ 词典在 normalize **之前**替换（否则键对不上，整张失效）",
          f_src.index("_apply_lexicon(value, lexicon)")
          < f_src.index("normalize(new)"),
          "先 normalize 会让 `Φ→φ` 改掉键，整张词典静默失效")


# ══════════════════════════════════════════════════════════════
#  B · 端到端（现造 PDF）
# ══════════════════════════════════════════════════════════════
def _make_pdf(path: Path) -> None:
    """造一页「正文 + 真上标 + 真下标」的 PDF。

    ★ 用 ASCII 数字做基准（`80`），不掺 `φ`/中文 —— PyMuPDF 内置字体不含这些
      字形，塞进去会被替换成空框，反而验不出东西。
      `φ` 那一路由 C 组的 span 级用例覆盖（不依赖字体）。

     ★★ 必须凑够 `PDF_MIN_CHARS = 80` 个字符，否则 `_extract_pdf()` 会判定
      「无文本层」直接转 OCR（`kind = PDF_SCANNED`）—— 那样整份 PDF 根本走不到
      我们这一层，B 组会假装通过（靠旧的正则启发式），**验的是别的东西**。
      这个坑第一次就踩了：B01 报 `PDF_SCANNED`，而 B05 仍然「通过」。

    ★★ 第二版又踩一次，更隐蔽：坐标用**手写的固定步长**（`x += 30`），
      于是上下标与基准之间留了 10pt 的空隙，PyMuPDF 判定「这是新的一行」，
      把 `-0.013` 单独切成一行 —— 那样 `line_spans` 每行只有 1 个 span，
      词典当然是空。**必须用 `get_text_length()` 算出真实笔宽**再定位，
      让四个 span 落在同一行的 x 连续区间里。
    """
    import pymupdf

    def tw(text: str, size: float) -> float:
        return pymupdf.get_text_length(text, fontname="helv", fontsize=size)

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    body = 12.0
    # ① 垫底正文（保证被认成文本层，不是扫描件）
    filler = [
        "This paper is used only to exercise the text layer path.",
        "Each line below is ordinary body text at the normal size.",
        "No superscript and no subscript appears in these lines.",
        "The dimension annotation comes after this block of text.",
    ]
    y = 72.0
    for row in filler:
        page.insert_text((72.0, y), row, fontsize=body)
        y += 18.0
    # ② 带真上下标的尺寸标注（同一行：基准 + 上标 + 下标 + 单位）
    base_y = y + 18.0
    x = 72.0
    page.insert_text((x, base_y), "Size ", fontsize=body)
    x += tw("Size ", body)
    page.insert_text((x, base_y), "80", fontsize=body)
    x += tw("80", body)
    small = body * 0.58
    # 上标：58% 字号、基线上抬 3pt（阈值 12*0.12 = 1.44）
    page.insert_text((x, base_y - 3.0), "+0.025", fontsize=small)
    x += tw("+0.025", small)
    # 下标：58% 字号、基线下压 1.5pt（阈值 12*0.10 = 1.20）
    page.insert_text((x, base_y + 1.5), "-0.013", fontsize=small)
    x += tw("-0.013", small)
    page.insert_text((x, base_y), " mm", fontsize=body)
    doc.save(str(path))
    doc.close()


def part_e2e() -> None:
    print("\n【B · 端到端（现造带真上下标的 PDF）】")
    tmp = Path(tempfile.mkdtemp(prefix="zf_struct_"))
    pdf = tmp / "struct.pdf"
    try:
        _make_pdf(pdf)
        data = pdf.read_bytes()
        out = extract.extract_lines(data, "struct.pdf")
        meta = out.get("meta") or {}
        lex = meta.get("formula_lexicon") or {}
        check("B01 抽取走的是文本层", meta.get("kind") == "PDF", str(meta.get("kind")))
        check("B02 ★★ 词典非空（真上标被认出来了）", bool(lex), f"{len(lex)} 条")
        check("B03 ★ 命中串含上下标原文",
              any("80" in k and "0.025" in k for k in lex),
              str(list(lex)[:2]))
        check("B04 ★ 形态带 ^{} 与 _{}",
              any("^{" in v and "_{" in v for v in lex.values()),
              str(list(lex.values())[:1]))

        line = " ".join(out.get("lines") or [])
        got, fixes, _marks = formula.enhance_fields(
            {"stem_text": line}, lexicon=lex)
        text = got.get("stem_text") or ""
        check("B05 ★★ 题干里出现 TeX 上下标",
              "^{" in text and "_{" in text, text[:80])
        check("B06 ★ 写了「按原图结构还原」的改动明细",
              any("原图结构" in str(f.get("rule")) for f in fixes),
              str([f.get("rule") for f in fixes]))
        check("B07 ★ 数字一个不增不减",
              formula.digits_of(text) == formula.digits_of(line),
              f"{formula.digits_of(line)} vs {formula.digits_of(text)}")
    finally:
        for p in sorted(tmp.glob("*")):
            p.unlink(missing_ok=True)
        tmp.rmdir()


# ══════════════════════════════════════════════════════════════
#  C · 行为对
# ══════════════════════════════════════════════════════════════
def part_behavior() -> None:
    print("\n【C · 行为对】")
    line = [sp("轴的直径为φ80", 0, 90),
            sp("+0.025", 90, 108, 6.1, 697.0),
            sp("-0.013", 108, 126, 6.1, 706.5),
            sp(" mm。", 126, 150)]
    check("C01 上下标判定", FL.classify(line) == [0, 1, -1, 0],
          str(FL.classify(line)))
    lex = FL.build([line])
    check("C02 词典形态",
          lex.get("轴的直径为φ80+0.025-0.013")
          == "轴的直径为φ80^{+0.025}_{-0.013}", str(lex))
    got = formula.enhance_fields(
        {"s": "轴的直径为φ80+0.025-0.013 mm。"}, lexicon=lex)[0]["s"]
    check("C03 ★ 端到端 TeX",
          got == "轴的直径为$\\varphi 80^{+0.025}_{-0.013}$ mm。", got)

    # 旧启发式失手、L0 救回的两例
    spans_a = [sp("φ50", 0, 30), sp("+0.02", 30, 48, 6.1, 697.0),
               sp("-0.1", 48, 62, 6.1, 706.5)]
    src_a = "φ50+0.02-0.1"
    old_a = formula.enhance_fields({"s": src_a})[0]["s"]
    new_a = formula.enhance_fields({"s": src_a},
                                  lexicon=FL.build([spans_a]))[0]["s"]
    check("C04 ★★ 公差位数不齐（旧规则放弃）→ L0 救回",
          new_a == "$\\varphi 50^{+0.02}_{-0.1}$" and new_a != old_a,
          f"旧={old_a} 新={new_a}")

    spans_b = [sp("φ50", 0, 30), sp("+0.02", 30, 48, 6.1, 697.0)]
    src_b = "φ50+0.02"
    old_b = formula.enhance_fields({"s": src_b})[0]["s"]
    new_b = formula.enhance_fields({"s": src_b},
                                   lexicon=FL.build([spans_b]))[0]["s"]
    check("C05 ★ 只有上标、没有下标 → L0 救回",
          new_b == "$\\varphi 50^{+0.02}$" and new_b != old_b,
          f"旧={old_b} 新={new_b}")

    unit = [sp("5mm", 0, 30), sp("2", 30, 36, 6.1, 697.0)]
    check("C06 单位幂次", FL.build([unit]).get("5mm2") == "5mm^{2}",
          str(FL.build([unit])))

    once = formula.enhance_fields({"s": src_a}, lexicon=FL.build([spans_a]))[0]["s"]
    twice = formula.enhance_fields({"s": once}, lexicon=FL.build([spans_a]))[0]["s"]
    check("C07 幂等（第二次不再变）", once == twice, f"{once} / {twice}")


# ══════════════════════════════════════════════════════════════
#  D · 不乱动（四条反例，每条都对着一个真实坑）
# ══════════════════════════════════════════════════════════════
def part_reject() -> None:
    print("\n【D · 不乱动】")
    # ① 同字号正文带 flags=5 —— 真实卷子 509/1285 个 span 就是这样
    liar = [sp("答题前", 0, 40, 9.7, 194.5, flags=5),
            sp("请务必将", 40, 80, 9.7, 194.5, flags=5)]
    check("D01 ★★ 同字号正文带 flags=5 → 一个都不判（真实卷子通病）",
          FL.classify(liar) == [0, 0], str(FL.classify(liar)))
    check("D02 由此词典为空", FL.build([liar]) == {})

    # ② 小字号但基线不动
    anno = [sp("见注释", 0, 60), sp("注", 60, 70, 7.0, 700.0)]
    check("D03 ★ 小号字、基线不动 → 不判", FL.classify(anno) == [0, 0],
          str(FL.classify(anno)))

    # ③ OCR 通道：没有 size / origin
    ocr = [{"text": "φ80", "x0": 0, "x1": 30},
           {"text": "+0.025", "x0": 30, "x1": 48}]
    check("D04 ★★ OCR 通道（无 size/origin）→ 零产出，不许推测",
          FL.build([ocr]) == {}, str(FL.build([ocr])))

    # ④ 短键：Z1 不许产出（会在 Z10 里被切走）
    gear = [sp("Z", 0, 12), sp("1", 9, 15, 5.34, 701.5)]
    check("D05 ★ 短键 Z1 不产出（防 `Z10` 被切成 `Z_{1}0`）",
          FL.build([gear]) == {}, str(FL.build([gear])))
    check("D06 ★ 反证：真的做了替换会毁掉 Z10",
          "Z1" in "Z10" and ("Z10".replace("Z1", "Z_{1}") == "Z_{1}0"),
          "这条就是安全阀存在的理由")


# ══════════════════════════════════════════════════════════════
#  E · 冲突不猜
# ══════════════════════════════════════════════════════════════
def part_clash() -> None:
    print("\n【E · 冲突不猜】")
    up = [sp("φ80", 0, 30), sp("+0.025", 30, 48, 6.1, 697.0)]
    down = [sp("φ80", 0, 30), sp("+0.025", 30, 48, 6.1, 706.5)]
    lex = FL.build([up, down])
    check("E01 ★★ 同一拍平串两种结构 → 整条丢弃",
          "φ80+0.025" not in lex, str(lex))


# ══════════════════════════════════════════════════════════════
#  F · 零回归
# ══════════════════════════════════════════════════════════════
def part_no_regress() -> None:
    print("\n【F · 零回归】")
    cases = ["φ50+0.025-0.013 mm", "5mm2", "φ50H7/g6", "φ50±0.05",
             "3+0.5-0.2", "Φ40f6，Φ40f7"]
    same = True
    detail = ""
    for src in cases:
        bare = formula.enhance_fields({"s": src})[0]["s"]
        with_none = formula.enhance_fields({"s": src}, lexicon=None)[0]["s"]
        with_empty = formula.enhance_fields({"s": src}, lexicon={})[0]["s"]
        if not (bare == with_none == with_empty):
            same = False
            detail = src
            break
    check("F01 ★★ 不传词典 / 空词典 → 逐字节等于旧行为", same, detail)

    plain = formula.enhance_fields({"s": "答题前请务必将姓名填写清楚"},
                                   lexicon={"这段串根本不在题干里": "X"})
    check("F02 ★ 词典里有、但题干里没有该串 → 不报改动",
          plain[1] == [] or all("原图结构" not in str(f.get("rule"))
                                for f in plain[1]),
          str(plain[1]))


def main() -> int:
    print("=" * 64)
    print("矢量层还原上下标（L0 · formula_lexicon）")
    print("=" * 64)
    part_wired()
    part_e2e()
    part_behavior()
    part_reject()
    part_clash()
    part_no_regress()
    bad = [r for r in results if not r[1]]
    print("\n" + "-" * 64)
    print(f"PASS {len(results) - len(bad)} / FAIL {len(bad)}")
    if bad:
        print("\n失败项：")
        for name, _ok, detail in bad:
            print(f"  · {name}  {detail}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
