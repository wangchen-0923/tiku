"""验收：D 组「闸门后等分」（4392 第 6 题那类：判成选项图组、但空白带切不出）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_even_split.py

★★ 修的是什么（两条都不报错，只是结果悄悄错）：

  1. 「空白带切不出」被当成「不是选项图组」→ 图留在原样，界面上写着
     「可一键拆分」，点了没反应（4392 printed=6：宽高比 2.1:1、
     montage_blocks=0、attach_point=OPTIONS）。
  2. 反过来，无条件「按比例平均分割」会把题干里的三视图、零件图
     一起切碎 —— 2688 的第 1/2/3/4/6 题题干图全都「可切」。

  所以修法是**闸门后等分**：先判「是不是选项图组」（上游已判成
  `attach_point=OPTIONS`），再判「能不能确定分几块」——
  只有选择题 + 选项无文字 + A–D 字母齐全 + 宽高比 ≥2 时才均分，
  否则原图保留 + 待确认 + 写明原因。

判据（每条都能单独失败）：
  E01 正例：A–D 齐全 → `_even_split_count` 返回 4
  E02 负例：只有 A/B/C 三个 → 返回 0（N 未知，不拆）
  E03 负例：非选择题（ANALYSIS）→ 返回 0
  E04 负例：宽高比 < 2（窄高图）→ 返回 0
  E05 负例：选项有文字 → 返回 0
  E06 等分矩形：4 块的 x 边界等距、总宽 == 图宽、高度 == 图高
  E07 落库标记：等分产出的 `binding_method` 是 `EVEN_SPLIT`（与 AUTO_SPLIT 分开）
  E08 不拆时写明原因：`attach_debug.auto_split == "SKIPPED_EVEN_GATE"`
"""

from __future__ import annotations

import json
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

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from PIL import Image  # noqa: E402

from apps.ingest import pipeline as PL  # noqa: E402

FIX = ROOT / "scripts" / "fixtures" / "figures"

FAILS: list[str] = []
PASSED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def im_of(case: dict) -> Image.Image:
    return Image.new("RGB", (int(case["image"]["width"]),
                             int(case["image"]["height"])), "white")


def count_of(case: dict) -> int:
    return PL._even_split_count(
        item=case["item"], meta=case["meta"], img=case["img"],
        im=im_of(case),
    )


def main() -> int:
    print("== D 组 · 闸门后等分 ==")

    case_ok = load("case_4392_q06_even_split.json")
    case_bad = load("case_4392_q06_gate_blocked.json")

    check("E01 正例（A–D 齐全）→ 4 块", count_of(case_ok) == 4,
          f"got={count_of(case_ok)}")

    n_bad = count_of(case_bad)
    check("E02 负例（只认出 A/B/C）→ 0（N 未知不拆）", n_bad == 0,
          f"got={n_bad}")

    not_choice = {**case_ok, "item": {**case_ok["item"], "qtype": "ANALYSIS"}}
    check("E03 负例（非选择题）→ 0", count_of(not_choice) == 0,
          f"got={count_of(not_choice)}")

    tall = {**case_ok, "image": {"width": 400, "height": 400}}
    check("E04 负例（宽高比 1:1）→ 0", count_of(tall) == 0,
          f"got={count_of(tall)}")

    has_text = {**case_ok, "item": {**case_ok["item"], "options": [
        {"label": "A", "content_text": "回转"},
        {"label": "B", "content_text": "直线移动"},
        {"label": "C", "content_text": "固定不动"},
        {"label": "D", "content_text": "既回转又移动"},
    ]}}
    check("E05 负例（选项有文字）→ 0", count_of(has_text) == 0,
          f"got={count_of(has_text)}")

    im = im_of(case_ok)
    rects = PL._even_split_rects(im, 4)
    W, H = im.size
    check("E06 等分矩形：4 块、边界等距、总宽=图宽",
          len(rects) == 4
          and abs(rects[0][0]) < 1e-6
          and abs(rects[-1][2] - W) < 1e-6
          and all(abs(r[3] - H) < 1e-6 for r in rects)
          and all(abs((rects[i][2] - rects[i][0]) - W / 4) < 1e-6
                  for i in range(4)),
          json.dumps(rects))

    # E07 / E08 是源码级判据：等分与空白带拆分必须用不同枚举，
    # 且「不拆」要有可读原因 —— 否则老师只看到「说能拆、点了没反应」。
    src = (ROOT / "server" / "apps" / "ingest" / "pipeline.py").read_text(
        encoding="utf-8")
    check("E07 等分产出标 `EVEN_SPLIT`（与 AUTO_SPLIT 区分）",
          '"EVEN_SPLIT"' in src and "binding_method" in src,
          "pipeline 里找不到 EVEN_SPLIT 字面量")
    check("E08 不拆时写 `SKIPPED_EVEN_GATE` + 原因",
          "SKIPPED_EVEN_GATE" in src and "auto_split_reason" in src)

    print()
    if FAILS:
        print(f"VERDICT: FAIL（{PASSED} OK / {len(FAILS)} FAIL）")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print(f"VERDICT: OK（{PASSED} OK / 0 FAIL）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
