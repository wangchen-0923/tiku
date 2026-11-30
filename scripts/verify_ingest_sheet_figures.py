"""卷面预览的「配图规范位置」静态判据（跑在源码上，不碰活库）。

为什么单独一支：这个功能的正确性**跨两处源码**——
  · 排版口径在 `server/apps/paper/layout.py`（导出/组卷的既有规矩）
  · 渲染在 `web/src/components/ingest/PaperSheetPreview.vue`
有人改了其中一处、另一处没跟上，现象是「预览一套、导出另一套」，
而两边都各自"看起来对"，不跑对比永远发现不了。所以判据的一半是
**「前端那条判据与后端同义」**，不是「前端有这段代码」。

★ 为什么不用活库断言：这类一致性是结构性的（差集/顺位/文案），
  用真批次反而要造图造题，且断不了「以后改了一边」。
  真机渲染另由 `.cache/pw/probe_sheet_figures.mjs`（20 条）覆盖。

用法：python scripts/verify_ingest_sheet_figures.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHEET = ROOT / "web/src/components/ingest/PaperSheetPreview.vue"
LAYOUT = ROOT / "server/apps/paper/layout.py"
API = ROOT / "web/src/api/ingest.ts"

passed = 0
failed = 0
fails: list[str] = []


def check(label: str, cond: bool, extra: str = "", hint: str = "") -> None:
    """`extra` 是**通过时也值得看的证据**（数字/位置）；`hint` 是失败时
    才该出现的诊断，别把「找不到…」这类话挂在通过的条目后面。"""
    global passed, failed
    if cond:
        passed += 1
        print(f"  OK    {label}" + (f"  → {extra}" if extra else ""))
    else:
        failed += 1
        fails.append(label)
        msg = hint or extra
        print(f"  FAIL  {label}" + (f"  → {msg}" if msg else ""))


def strip_comments(src: str) -> str:
    """剥 Vue/TS 注释：本文件的注释里大量引用旧形态（说明为什么改），
    不剥就会「注释里提过也算命中」——这种断言会在真出问题时反而变绿。"""
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"(?m)^\s*//.*$", "", src)
    return src


sheet_raw = SHEET.read_text(encoding="utf-8")
sheet = strip_comments(sheet_raw)
tpl = sheet[:sheet.find("<style")] if "<style" in sheet else sheet
layout = LAYOUT.read_text(encoding="utf-8")
api = API.read_text(encoding="utf-8")

print("== 与导出口径同源（layout.py）==")
# ★★ 2026-11-16：这条原来是**按字面形状**匹配旧写法
#   （`stem_figs = [f for f in figs if not ...startswith("OPTION")]`）。
#   排版把图分成三类之后（OPTION / SUB_n / 其余），写法变了但**口径没变**：
#   「以 OPTION 前缀判选项图，其余归题干图」—— 附表（`TABLE`）这类挂点
#   必须仍走题干图，不能被当成选项图塞进选项格。
#   所以判据改成**三路分流的语义**，不再匹配某一行的字面形状：
#   每次排版重构都要改判据，最后没人记得它原来守的是什么。
check("后端 layout.py 仍是「以 OPTION 前缀判选项图、其余归题干图」（附表图安全）",
      'startswith("OPTION")' in layout
      and "opt_figs.append(_f)" in layout
      and "stem_figs.append(_f)" in layout,
      extra="三路分流：OPTION → 选项格，其余（含 TABLE）→ 题干图")
check("后端选项图仍是「以 OPTION 开头」（前缀，不是四值白名单）",
      'startswith("OPTION")' in layout)
check("前端选项图判据与后端同义（前缀 + 大小写归一）",
      "startsWith('OPTION')" in sheet
      and ".toUpperCase()" in sheet,
      hint="前端判据不同义 → 预览与导出会分叉")
check("前端**没有**把挂载点写成 OPTION_A..D 白名单",
      not re.search(r"OPTION_[A-D]\s*(?:===|==|\.includes)", sheet),
      hint="白名单会在新增挂载点时静默漏图")

print("\n== 顺位：题干图在题干后选项前；选项图**在选项格内** ==")
i_stem_fig = tpl.find('figsOf(it.id).stem')
i_opts = tpl.find('class="sheet__opts"')
i_optcell = tpl.find('class="sheet__optline"')
i_opt_fig = tpl.find('class="sheet__optfigs"')
i_loose = tpl.find('figsOf(it.id).loose')
check("模板里四块都出现",
      min(i_stem_fig, i_opts, i_optcell, i_opt_fig, i_loose) > 0,
      f"stem={i_stem_fig} opts={i_opts} cell={i_optcell} "
      f"opt_fig={i_opt_fig} loose={i_loose}")
check("题干图块在选项块**之前**", 0 < i_stem_fig < i_opts)
# ★ 2026-11-10 用户口径：「选项图片也是选项的一部分，要根据选项的位置走」。
#   所以选项图**必须在选项格内部**（`sheet__opt` → 图 → 下一个 `sheet__opt`），
#   而不是整块选项之后的独立一段 —— 后者是导出 `layout.py` 现在的做法，
#   会让预览里 4 张图纵向堆成一列，看不出「一排四个 / 两排两列」。
check("选项图渲染在**选项格内部**（跟选项走）",
      i_opts < i_optcell < i_opt_fig,
      hint="图落到选项块外 → 又变回纵向堆叠")
check("归不了位的选项图有兜底块（不丢图）", i_loose > i_opts > 0)

print("\n== 选项列数：纯文字照抄导出 4 → 2 → 1；带图按原题布局 ==")
m_auto = re.search(
    r"def _auto_option_cols.*?if fits\(4\):\s*\n\s*return 4,\s*False"
    r".*?if fits\(2\):\s*\n\s*return 2,\s*False"
    r".*?if fits\(1\):\s*\n\s*return 1,\s*False",
    layout, re.S)
check("后端仍是「4 → 2 → 1，取放得下的最大列数」", m_auto is not None,
      hint="导出的列数判定变了，前端的 textCols 得跟着改")
check("前端纯文字也是同一序列（4 → 2 → 1）",
      re.search(r"if \(fits\(4\)\) return 4\s*\n\s*if \(fits\(2\)\) return 2", sheet)
      is not None,
      hint="前端列数顺序不同义 → 预览与导出排版分叉")
check("列数**没有写死**（不再吃 opt-cols 参数）",
      "optCols" not in sheet and "opt-cols" not in
      (ROOT / "web/src/views/ImportView.vue").read_text(encoding="utf-8"),
      hint="写死列数就做不出「一排四个 / 两排两列」")
check("网格列数由 optionCols 驱动",
      "repeat(${optionCols(it)}" in sheet)
# ★ 2026-11-10 第二轮：图片选项**不能**用文字宽度判列数。
#   `textUnits('A.')` 恒为 1.5 → 任何图片选项都判成 4 列，而原题常常是
#   两排两列（真例：batch 8243 第 30 题，A/C 同一 x-band、B/D 同一 x-band）。
check("带图的选项按**原题 bbox** 定列数（不是文字宽度）",
      "function originalCols" in sheet and "bbox_px" in sheet,
      hint="用文字宽度判 → 两排两列的原题被排成一排四个缩略图")
check("读不出原题布局时退回 2 列（不猜 4 列）",
      re.search(r"originalCols\(it, withFig\) \|\| \(n >= 3 \? 2 : n\)", sheet)
      is not None)
check("文字与图两个口径**取小的**（文字放不下就别硬排）",
      re.search(r"return Math\.min\(byText, byImage\)", sheet) is not None)
check("窄栏不为自己好看重排原题（无降列后门）",
      "avail / c < 96" not in sheet,
      hint="为了让窄栏好读而改列数＝预览不再是「印出来像不像样」")
# 宽度口径：后端 `ord(ch) > 0x2E7F → 1 字宽，否则 0.5`；
# 前端必须用同一个阈值，否则同一个选项一边判 4 列、一边判 2 列。
check("文本宽度口径与后端同阈值（0x2E7F → 1 字宽）",
      "0x2e7f" in sheet.lower()
      and "0x2E7F" in layout,
      hint="阈值不同 → 同一个选项的列数判定会不一样")
check("可用宽度扣掉选项块左边距后再算列数",
      "1.6 * fontPx.value" in sheet)
check("栏宽变化会重算（ResizeObserver）",
      "ResizeObserver" in sheet and "disconnect()" in sheet)

print("\n== 选项图归属：按字母落到对应选项 ==")
check("有「挂载点 → 选项字母」的解析函数", "function optFigLabel" in sheet)
check("解析用正则取字母（不是四个字母的白名单）",
      "^OPTION_?([A-Z])$" in sheet,
      hint="白名单会在新增挂载点时静默漏图")
check("字母不在本题选项里时归入兜底（不丢）",
      "!labels.has(lb)" in sheet)
check("没有选项块的题（判断题/填空题）不走字母归格",
      "!hasOptBlock" in sheet,
      hint="归进不存在的格子＝图静默消失")
check("材料段也渲染兜底图（材料上的 OPTION 图不能丢）",
      "materialFigs" in sheet)

print("\n== 选项字母：纯图片选项题的字母只在挂载点上 ==")
# ★★ 2026-11-10 真机缺陷（batch 8243 第 30 题）：`raw.options` 是**空的**
#   （切题识别不到选项文字，同题带 `OPTIONS_MISSING` 告警），字母只活在
#   `figures[].attach_point` 的 `OPTION_A..D` 上。按 `options.length` 判有没有
#   选项块 → 四张图退回题干后一列堆着：没字母、每张占满整行。
check("有「选项字母 = options ∪ OPTION_x 图」的合并函数",
      "function optionLabels" in sheet)
check("合并时也遍历 it.figures 取挂载点字母",
      re.search(r"for \(const f of it\.figures \?\? \[\]\) \{\s*\n\s*const lb = "
                r"optFigLabel\(f\)", sheet) is not None,
      hint="只看 options 就会漏掉纯图片选项题的全部字母")
check("「有没有选项块」不再以 options.length 为判据",
      "(it.options?.length ?? 0) > 0" not in sheet,
      hint="纯图片选项题 options 为空 → 选项块被跳过 → 图堆成一列")
check("选项格按字母渲染（不是 v-for over it.options）",
      "v-for=\"lb in optionLabels(it)\"" in tpl)
check("图片选项的字母与图同行（原卷 `A. ▣` 同形）",
      "is-fig" in tpl and ".sheet__opt.is-fig" in sheet)

print("\n== 交互：单击切校对 / 双击放大 ==")
check("组件有 pick 与 zoom 两个出口",
      re.search(r"\(e: 'pick', it: IngestItem\): void", sheet) is not None
      and re.search(r"\(e: 'zoom', it: IngestItem\): void", sheet) is not None)
check("卷面题块上单击 emit('pick')、双击 emit('zoom')",
      "@click=\"emit('pick', it)\"" in tpl
      and "@dblclick=\"emit('zoom', it)\"" in tpl,
      hint="双击只切校对不放大 → 用户拿不到放大窗")
imp_src = (ROOT / "web/src/views/ImportView.vue").read_text(encoding="utf-8")
check("页面把 pick 接到 selectItem（切右侧校对）",
      re.search(r"@pick=\"\(it: IngestItem\) => selectItem\(it, true\)\"", imp_src)
      is not None,
      hint="pick 再接回 sheetPreviewId → 还是「点一下就弹窗」")
check("页面把 zoom 接到放大窗",
      re.search(r"@zoom=\"\(it: IngestItem\) => \(sheetPreviewId = it\.id\)\"",
                imp_src) is not None)
check("当前校对中的题传给卷面（高亮）",
      ":active-id=\"selectedItem?.id ?? null\"" in imp_src)
check("卷面点题不在窄屏上切走左栏（fromSheet）",
      "if (!fromSheet) mobileDetail.value = true" in imp_src,
      hint="置 mobileDetail 会把卷面整个换掉，点题等于放弃了卷面")

print("\n== 取图路径 ==")
check("走既有出口 fetchFigureBlob（不自己拼端点）",
      "fetchFigureBlob(it.id, idx)" in sheet)
check("没有直连 /media/assets/（那会绕过机构的图库权限）",
      "/media/assets/" not in sheet)
check("blob URL 会被回收（否则每切一次模式泄漏一批）",
      "revokeObjectURL" in sheet and "onBeforeUnmount" in sheet)
check("并发有上限（几十道题不会一次打满）",
      "CONCURRENCY" in sheet and "Math.min(CONCURRENCY" in sheet)
check("API 出口确实是 item+index 形态",
      "items/${itemId}/figures/${index}/" in api)

print("\n== 失败态：不许静默留白 ==")
check("取不到图时印「配图缺失」",
      "［配图缺失］" in tpl)
check("「配图缺失」与后端 issue 文案同义",
      "配图缺失" in layout)
check("取图失败被**记下来**（failed 表），不是只 catch 就算了",
      "failed.value[k] = true" in sheet)

print("\n== 图注不印（与入库后一致）==")
check("模板里不渲染 caption",
      "caption" not in tpl.split("<style")[0].replace("figTitle", ""),
      hint="校对阶段还没有 QuestionImage.caption，印了就是编造")

print(f"\n通过 {passed} 项，失败 {failed} 项")
if fails:
    print("失败清单：")
    for f in fails:
        print("  -", f)
sys.exit(0 if failed == 0 else 1)
