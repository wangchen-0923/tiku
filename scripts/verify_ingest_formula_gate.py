#!/usr/bin/env python
"""公式语法闸门（P0）与数字守恒（P1）：**写坏的 TeX 必须被机器发现**

    python scripts/verify_ingest_formula_gate.py

背景（2026-11-10）：`render-service/src/math.js` 一直是
`throwOnError:false, strict:'ignore'` —— 写错的 TeX 渲染成红字，
**没有任何一处机器检查**。实测踩到的具体形态：

    `\\varphi 80^{+0.025}_{-0.013}`  →  `\\varphi $80^{+0.025}_{-0.013}$`

φ 被留在 `$` 外面、数字进了公式，接口 200、库照样存进去、导出时印成
一串「\\varphi」字母。**错得很安静**，正是本项目最贵的那类缺陷。

判据五组：

  A. 闸门本身对 —— 七类语法错全抓得住，且**不误报**。
     ★ 误报比漏报更糟：老师看到「正确的公式被判错」就会关掉提示，
       然后真的错也看不见了。所以 C 组专门盯误报。
  B. 接上了 —— 三个出口（导入 / 重切预览 / AI 建议写入口）都用**同一个**
     `formula_gate`。三处各写一套，迟早出现「预览说好、导入说坏」。
  C. 不误报 —— 真实会出现的正确写法（`x_1`、`30^\\circ`、填空线 `___`、
     `\\%`、`\\{`）一条都不许判红。
  D. 写入口只拦「AI 新引入的」—— 原文本来就有同样问题要放行，
     否则老师会卡在一个他改不掉的地方。
  E. 数字守恒 —— 模型看图重写时补/漏数字要提醒（**只提醒，不拦**：
     OCR 本就不准，改对了是好事）。

★ 不连数据库、不依赖 render-service；`resegment` 的出口用纯 dict 直接调。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.ingest import formula, formula_gate  # noqa: E402
from apps.ingest import resegment  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  [FAIL] {name}   {detail}")


def codes(text: str) -> list[str]:
    return [it["code"] for it in formula_gate.check(text)]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


print("=" * 64)
print("A · 闸门本身：七类语法错全抓得住")
print("=" * 64)

A = [
    ("A01 ★ φ 漂在 `$` 外（实测踩到的原形）",
     r"\varphi $80^{+0.025}_{-0.013}$", "TEX_BARE_COMMAND"),
    ("A02 `$` 个数为奇数", r"$\varphi 50^{+0.025}_{-0.013}",
     "TEX_UNBALANCED_DOLLAR"),
    ("A03 公式段内 `{}` 不配对", r"$\varphi 50^{+0.025}_{-0.013$}",
     "TEX_UNBALANCED_BRACE"),
    ("A04 `^` 后面没有参数", r"$\varphi 50^$", "TEX_DANGLING_SCRIPT"),
    ("A05 `^{}` 空参数（`{}` 是配对的，只有这条能抓）",
     r"$\varphi 50^{}$", "TEX_DANGLING_SCRIPT"),
    ("A06 白名单外的命令（KaTeX 同样认不出）", r"$\varphii 50$",
     "TEX_UNKNOWN_COMMAND"),
    ("A07 空公式段", r"$$", "TEX_EMPTY_MATH"),
    ("A08 `\\mathrm{}` 空参", r"$\mathrm{}$", "TEX_EMPTY_ARG"),
    ("A09 ★ 完全没 `$` 的裸命令也要抓", r"\varphi 80\mathrm{h7}",
     "TEX_BARE_COMMAND"),
]
for name, text, want in A:
    got = codes(text)
    check(name, want in got, f"want={want} got={got}")


print()
print("=" * 64)
print("B · 接上了：三个出口用同一个闸门")
print("=" * 64)

seg_src = read("server/apps/ingest/resegment.py")
pipe_src = read("server/apps/ingest/pipeline.py")
rewrite_src = read("server/apps/ingest/ai_rewrite.py")

check("B01 重切预览出口（`resegment._enhance_formulas`）调了 formula_gate",
      "formula_gate.check(" in seg_src, "")
check("B02 导入链路（`pipeline._enhance_formulas`）调了 formula_gate",
      "formula_gate.check(" in pipe_src, "")
check("B03 AI 建议写入口（`ai_rewrite.apply_suggestion`）调了 formula_gate",
      "formula_gate.check(" in rewrite_src, "")
check("B04 ★ 三处都是 `from apps.ingest import ... formula_gate`（同一实现）",
      seg_src.count("formula_gate") >= 2
      and pipe_src.count("formula_gate") >= 2
      and rewrite_src.count("formula_gate") >= 2, "")

# 落地形状：坏 TeX 要能被界面定位到字段，不能只给一句「有语法错」
r_out = resegment._enhance_formulas({
    "value": r"\varphi $80^{+0.025}_{-0.013}$",
    "answer_text": "", "analysis_text": "", "options": [],
    "source": "rules", "raw_text": "",
})
check("B05 ★ 坏 TeX → `formula_issues` 带 field（前端才能定位到那个框）",
      bool(r_out.get("formula_issues"))
      and r_out["formula_issues"][0].get("field") == "value",
      str(r_out.get("formula_issues")))
check("B06 坏 TeX → 同时进 `warnings`（老师唯一一定看得到的通道）",
      any(isinstance(w, str) and w.startswith("TEX_INVALID:")
          for w in (r_out.get("warnings") or [])),
      str(r_out.get("warnings")))

# ★★ 本轮亲手踩到的坑：`warnings` 是 `list[str]`（`CODE: 详情`），
#   推 dict 进去不抛错、只是让 `parseWarning()` 返回 null —— **界面一条都不显示**。
#   第一版验收断言写成 `w.get("code") == ...`，正好绕过了这个错（断言跟着错）。
#   所以这里单独钉一条「必须是字符串」，不依赖任何键名。
check("B09 ★ `warnings` 每一项都是 `CODE: 详情` 字符串（推 dict ＝ 界面全空）",
      all(isinstance(w, str) and ":" in w
          for w in (r_out.get("warnings") or [])) if r_out.get("warnings")
      else False,
      str(r_out.get("warnings")))

good_out = resegment._enhance_formulas({
    "value": r"$\varphi 80^{+0.025}_{-0.013}$",
    "answer_text": "", "analysis_text": "", "options": [],
    "source": "rules", "raw_text": "",
})
check("B07 ★ 正确 TeX → 一条 issues 都不报（否则闸门会被关掉）",
      not good_out.get("formula_issues"), str(good_out.get("formula_issues")))

# 前端文案表：后端产了码、前端没文案 → 界面显示原始码
warn_ts = read("web/src/constants/ingestWarnings.ts")
for code in ("TEX_INVALID", "RESEGMENT_DIGITS_CHANGED",
             "AI_REWRITE_TEX_INVALID", "AI_REWRITE_TEX_PREEXISTING"):
    check(f"B08 前端文案表有 {code}", code in warn_ts, "")


print()
print("=" * 64)
print("C · 不误报：真实会出现的正确写法一条都不许判红")
print("=" * 64)

GOOD = [
    (r"$\varphi 50^{+0.025}_{-0.013}$", "标准公差"),
    (r"5$\mathrm{mm}^{2}$", "单位幂次"),
    (r"$\varphi 50\mathrm{H7/g6}$", "配合代号"),
    (r"$\varphi 50\pm 0.05$", "± 偏差"),
    (r"如图，轴的直径为$\varphi 80^{+0.025}_{-0.013}$ mm。", "中英混排"),
    (r"$\frac{a}{b}+\sqrt{2}$", "分式与根号"),
    (r"$x_1 + x_2 = 30^\circ$", "单字符下标与角度"),
    (r"$\angle A = 90^{\circ}$", "角度"),
    (r"$\left(\frac{1}{2}\right)$", "可伸缩括号"),
    (r"尺寸为 ___ mm", "填空线（`_` 在公式外）"),
    (r"纯中文题干，没有任何公式。", "纯文本"),
    ("", "空串"),
    (r"正确率 95\% 以上", "百分号转义"),
    (r"$\{a, b\}$", "集合的花括号转义"),
]
for i, (text, note) in enumerate(GOOD, 1):
    got = codes(text)
    check(f"C{i:02d} {note}：{text[:34]!r}", not got, str(got))


print()
print("=" * 64)
print("D · 写入口只拦「AI 新引入的」语法错")
print("=" * 64)

check("D01 写入口用「判据码序列是否变化」而不是「有没有问题」",
      "before_codes" in rewrite_src, "")
check("D02 判据码相同 → 记 TEX_PREEXISTING 放行（不是拒写）",
      "CODE_TEX_PREEXISTING" in rewrite_src, "")
check("D03 判据码变了 → 返回 CODE_TEX_INVALID（拒写）",
      "CODE_TEX_INVALID" in rewrite_src, "")


print()
print("=" * 64)
print("E · 数字守恒：模型产物要提醒，不拦")
print("=" * 64)

same = resegment._enhance_formulas({
    "value": "尺寸 20+0.021", "answer_text": "", "analysis_text": "",
    "options": [], "source": "ai", "raw_text": "尺寸 20+0.021",
})
check("E01 数字没变 → 不报警",
      not any(isinstance(w, str) and w.startswith("RESEGMENT_DIGITS_CHANGED")
              for w in (same.get("warnings") or [])),
      str(same.get("warnings")))

diff = resegment._enhance_formulas({
    "value": "尺寸 20+0.031", "answer_text": "", "analysis_text": "",
    "options": [], "source": "ai", "raw_text": "尺寸 20+0.021",
})
diff_hits = [w for w in (diff.get("warnings") or [])
             if isinstance(w, str) and w.startswith("RESEGMENT_DIGITS_CHANGED")]
check("E02 ★ 数字变了 → 报 RESEGMENT_DIGITS_CHANGED", bool(diff_hits),
      str(diff.get("warnings")))
check("E03 ★ 告警里给出两边数字 + 位数差（老师才知道核哪一处）",
      bool(diff_hits) and "200021" in diff_hits[0]
      and "200031" in diff_hits[0] and "位数" in diff_hits[0],
      str(diff_hits))

# 少一位 / 位数相同，给的方向不一样（「漏认」与「认错一位」要分开）
fewer = resegment._enhance_formulas({
    "value": "尺寸 20+0.01", "answer_text": "", "analysis_text": "",
    "options": [], "source": "ai", "raw_text": "尺寸 20+0.021",
})
fewer_hits = [w for w in (fewer.get("warnings") or [])
              if isinstance(w, str) and w.startswith("RESEGMENT_DIGITS_CHANGED")]
check("E03b 少了一位 → 说「少了 N 位」（漏认的方向）",
      bool(fewer_hits) and "少了" in fewer_hits[0], str(fewer_hits))
check("E03c 位数相同 → 说「位数相同」（认错一位的方向）",
      bool(diff_hits) and "位数相同" in diff_hits[0], str(diff_hits))

rules_only = resegment._enhance_formulas({
    "value": "尺寸 20+0.031", "answer_text": "", "analysis_text": "",
    "options": [], "source": "rules", "raw_text": "尺寸 20+0.021",
})
check("E04 规则通道不比数字（它就是从原文来的，比了只会天天报警）",
      not any(isinstance(w, str) and w.startswith("RESEGMENT_DIGITS_CHANGED")
              for w in (rules_only.get("warnings") or [])),
      str(rules_only.get("warnings")))


print()
print("=" * 64)
print("F · `\\varphi` 反斜杠写法不再被拆坏（本轮修正则）")
print("=" * 64)

F = [
    (r"\varphi 80^{+0.025}_{-0.013}",
     r"$\varphi 80^{+0.025}_{-0.013}$", "成品 TeX 原样规范"),
    (r"\varphi 80^{ +0.025 }_{ -0.013 }",
     r"$\varphi 80^{+0.025}_{-0.013}$", "带空格的成品 TeX"),
    ("φ80^{+0.025}_{-0.013}",
     r"$\varphi 80^{+0.025}_{-0.013}$", "字形写法（旧通道）"),
]
for i, (src, want, note) in enumerate(F, 1):
    got = formula.enhance_fields({"s": src})[0]["s"]
    check(f"F{i:02d} {note}：{src!r}", got == want, f"got={got!r}")

# ★ 反例：不该被这条规则误伤
for i, src in enumerate([r"\varphi80h7", r"\varphifoo 80"], 4):
    got = formula.enhance_fields({"s": src})[0]["s"]
    check(f"F{i:02d} 不误改：{src!r}", got == src, f"got={got!r}")


print()
print("-" * 64)
print(f"PASS {PASS} / FAIL {FAIL}")
if FAILED:
    for name in FAILED:
        print(f"  !! {name}")
print("-" * 64)
sys.exit(1 if FAIL else 0)
