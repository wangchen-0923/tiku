"""验收：导入校对页的勾选与全选（V-98）。

    <py3.12> scripts/verify_ingest_bulk_select.py

★★ 修的是什么：
   校对页原来自称有「批量确认」，实际是「一键确认全部可确认项」——
   老师没有任何子集选择能力。勾选这件事本身不难，难的是三处**不报错的错**：

     ① 勾选键用数组下标 → 丢弃/重排后按下标提交，**确认了另一道题**；
     ② 勾了但不满足条件的题被静默跳过，只报「成功 N 道」→
        老师以为都成了，入库时才炸；
     ③ 表头全选顺手把**当前筛选看不见的**题也选上 →
        老师筛「仅看异常」点全选，本意是这批异常，结果确认了全部。

   这三条都不会让页面报错，只会让数据悄悄错。所以固定它们的判据是**结构性**的：
   看代码怎么写，而不是跑一遍看返回码。

判据：
  S01 勾选键是 `item.id`，不是下标
  S02 表头全选只作用于当前筛选可见项
  S03 批量确认吃「勾选项」，不吃「全部可确认项」
  S04 未勾选时按钮禁用
  S05 勾了但不 ready 的会点名列出（不静默跳过）
  S06 有半选态（indeterminate）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VIEW = ROOT / "web" / "src" / "views" / "ImportView.vue"

PASSED = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def strip_comments(s: str) -> str:
    """去掉注释：本文件刻意保留了「不许用下标」的说明，不剥会误判。"""
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    s = re.sub(r"//[^\n]*", "", s)
    return s


def block(src: str, header: str, span: int = 1600) -> str:
    """取某个函数/常量定义后面的片段（够覆盖它整个函数体）。"""
    i = src.find(header)
    return "" if i < 0 else src[i:i + span]


def main() -> int:
    raw = VIEW.read_text(encoding="utf-8")
    src = strip_comments(raw)

    print("\n【S01 · 勾选键是 item.id，不是下标】")
    check("勾选集合按 id 判定（checkedIds.has(it.id)）",
          "checkedIds.has(it.id)" in src)
    bad = re.findall(r"checkedIds\.has\(\s*\w*[Ii]ndex\s*\)", src)
    check("没有按数组下标判定勾选", not bad, str(bad))
    bad2 = re.findall(r"checkedIds\.(?:add|delete)\(\s*\w*[Ii]ndex\s*\)", src)
    check("没有按下标增删勾选", not bad2, str(bad2))
    check("注释里说明了为什么不能用下标",
          "不许用数组下标" in raw)

    print("\n【S02 · 全选只作用于当前筛选可见项】")
    toggle = block(src, "function toggleAll(")
    check("找到 toggleAll()", bool(toggle))
    check("toggleAll 遍历的是 checkableVisible（当前筛选）",
          "checkableVisible.value.forEach" in toggle, toggle[:200])
    check("toggleAll 没有遍历 items.value（全部）",
          "items.value.forEach" not in toggle)
    check("checkableVisible 由 visibleItems 派生",
          "visibleItems.value.filter" in block(src, "const checkableVisible"))

    print("\n【S03 · 批量确认吃勾选项】")
    bf = block(src, "async function bulkConfirm(")
    check("bulkConfirm 取的是 checkedItems", "checkedItems.value" in bf, bf[:160])
    check("不再按「全部可确认项」一把梭",
          "bulkConfirmable" not in src)
    check("弹窗按钮文案说明了确认范围",
          "确认勾选的" in raw)

    print("\n【S04 · 未勾选时按钮禁用】")
    check("按钮 :disabled 绑定 checkedItems.length",
          bool(re.search(r':disabled="!checkedItems\.length"', raw)))

    print("\n【S05 · 勾了但没备齐的会点名】")
    check("区分出 notReady 集合", "const notReady = targets.filter" in bf)
    check("列出具体题号（不是只说「失败 N 道」）",
          "notReady.map((x) => x.seq)" in bf)
    check("只有全部就绪时才报纯成功",
          "ok && !notReady.length" in bf)

    print("\n【S06 · 半选态】")
    check("表头用 :indeterminate", ":indeterminate=\"someChecked\"" in raw)
    check("someChecked 的语义是「选了但没全选」",
          "n > 0 && n < checkableVisible.value.length"
          in block(src, "const someChecked"))

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：" + "；".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
