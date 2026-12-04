"""批改术语口径守卫（2026-12-04）。

★★ 为什么需要这个脚本

  批改的文案有两份实现：前端 `web/src/api/grading.ts` 与后端
  `server/apps/common/labels.py`。同一张表写两遍，改一边忘另一边**不会
  报任何错** —— 只表现为「导出里叫待人工录分、界面里叫待人工批改」，
  而没人会把这种差异当成 bug 提出来。

  更贵的是**维度串味**：整份卷（人）和单条作答（题）用了同一个词根时，
  老师会把「待录分 4 人」当成「4 道题」。这种错在界面上完全合理，
  只有把「词」和「单位」一起看才发现 —— 所以本脚本按「词 + 单位」检。

检查项

  T1 两张标签表**逐字一致**（键集合 + 每个中文值）
  T2 学生维度的词里不得出现「录分」（那是题目维度的动作）
  T3 题目维度的词里不得出现「批改」（那是学生维度的动作）
  T4 模板里 `待录分 {{ }} 人` / `待批改 {{ }} 题` 这类**词与单位错配**
  T5 旧的三种说法（待人工录分 / 待人工确认 / 已人工录分）不得再出现在
     前端标签表里（注释里保留历史说明是允许的，所以只看表内）

运行::

    python scripts/verify_grading_terms.py

★ 纯静态检查，不连库、不需要服务在跑。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TS = ROOT / "web" / "src" / "api" / "grading.ts"
PY = ROOT / "server" / "apps" / "common" / "labels.py"
SRC = ROOT / "web" / "src"

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def _block(text: str, start: str) -> str:
    """截取以 `start` 开头、到第一个 `}` 结束的块（够这两张表用）。"""
    i = text.find(start)
    if i < 0:
        return ""
    j = text.find("}", i)
    return text[i:j] if j > 0 else text[i:]


def parse_ts() -> dict[str, dict[str, str]]:
    src = TS.read_text(encoding="utf-8")
    out: dict[str, dict[str, str]] = {}
    for name in ("SCORE_STATE_LABEL", "GRADING_STATE_LABEL"):
        block = _block(src, f"export const {name}")
        out[name] = dict(re.findall(r"(\w+):\s*'([^']+)'", block))
    return out


def parse_py() -> dict[str, dict[str, str]]:
    src = PY.read_text(encoding="utf-8")
    out: dict[str, dict[str, str]] = {}
    for py_name, ts_name in (
        ("SCORE_STATE_LABELS", "SCORE_STATE_LABEL"),
        ("GRADING_STATE_LABELS", "GRADING_STATE_LABEL"),
    ):
        block = _block(src, f"{py_name}: dict[str, str] = {{")
        out[ts_name] = dict(re.findall(r'"(\w+)":\s*"([^"]+)"', block))
    return out


def main() -> int:
    print(f"前端: {TS.relative_to(ROOT)}")
    print(f"后端: {PY.relative_to(ROOT)}\n")

    ts = parse_ts()
    py = parse_py()

    for name in ("SCORE_STATE_LABEL", "GRADING_STATE_LABEL"):
        a, b = ts.get(name, {}), py.get(name, {})
        check(f"T1 {name} 两张表解析到内容（防正则失配后「空==空」通过）",
              bool(a) and bool(b), f"ts={len(a)} py={len(b)}")
        check(f"T1 {name} 键集合一致", set(a) == set(b),
              f"仅前端={sorted(set(a) - set(b))} 仅后端={sorted(set(b) - set(a))}")
        diff = {k: (a[k], b.get(k)) for k in a if b.get(k) != a[k]}
        check(f"T1 {name} 中文值逐字一致", not diff, f"差异={diff}")

    # T2/T3 维度纪律
    bad_student = {k: v for k, v in ts["GRADING_STATE_LABEL"].items() if "录分" in v}
    check("T2 学生维度（整份卷）的词里没有「录分」", not bad_student, f"{bad_student}")

    bad_item = {k: v for k, v in ts["SCORE_STATE_LABEL"].items() if "批改" in v or "批阅" in v}
    check("T3 题目维度（条）的词里没有「批改/批阅」", not bad_item, f"{bad_item}")

    # T5 旧说法不得留在表内
    legacy = ("待人工录分", "待人工确认", "已人工录分", "教师已确认")
    hit = [
        f"{name}.{k}={v}"
        for name, table in ts.items()
        for k, v in table.items()
        if any(x in v for x in legacy)
    ]
    check("T5 前端标签表里没有旧说法", not hit, f"{hit}")

    # T4 词与单位错配（扫模板与组件）
    unit_bad: list[str] = []
    pair_rules = (
        (re.compile(r"待录分[\s\S]{0,40}?\{\{[^}]*\}\}\s*人"), "题目维度的词跟了「人」"),
        (re.compile(r"待批改[\s\S]{0,40}?\{\{[^}]*\}\}\s*题"), "学生维度的词跟了「题」"),
    )
    for f in sorted(SRC.rglob("*.vue")):
        text = f.read_text(encoding="utf-8")
        for pat, why in pair_rules:
            for m in pat.finditer(text):
                unit_bad.append(f"{f.relative_to(ROOT)}: {why} → {m.group(0)!r}")
    check("T4 模板里没有「词 + 单位」错配", not unit_bad,
          "\n      " + "\n      ".join(unit_bad[:6]))

    print(f"\n通过 {PASS} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for f in FAIL:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
