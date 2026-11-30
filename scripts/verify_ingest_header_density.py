"""验收：导入页页头密度与折叠（H-INGEST-HEADER）。

    <py3.12> scripts/verify_ingest_header_density.py [ImportView 文件路径]

**纯文件检查，不连库、不连前端**：这一组判据全是「模板与样式长什么样」，
跑一次 0.2 秒。真实高度由真机脚本 `.cache/pw/ui_import_flow.mjs` 量，
两者分工：这里守**结构**（该删的删了、该折的折了、计数只剩一处），
真机守**结果**（高度 ≤96px、题目区可见 ≥60%）。

★★ 为什么需要它（2026-11-01）：
   页头 396px（1280×800 下 494px），题目区只剩 26% 视口。诊断出的根因不是
   「排版挤」，而是**同一组数字说了三遍**（`.imp__sub` / `.imp__metrics` /
   `.imp__filter`），三条都是一行，叠起来就是四层。删掉重复的那两层，
   高度问题自然消失；只想「压一压间距」的话，改完还是一样高。

★ 为什么默认参数可传文件：判据要能对**修复前的版本**复现红。
   修完再写判据，很容易写出「照着我改完的样子描述」，那种判据永远绿、
   也永远拦不住回退。复现方式：
       git show HEAD:web/src/views/ImportView.vue > .cache/ImportView.before.vue
       <py3.12> scripts/verify_ingest_header_density.py .cache/ImportView.before.vue

判据：
  H01 `.imp__eyebrow` 全文件 0 处（与顶栏导航/标题重复的那句已删干净）
  H02 `.imp__metrics` 六卡视图不再存在（样式与媒体查询里都不许留）
  H03 页头里「待确认 / 总题数 / 已丢弃」不再重复计数
  H04 「定位异常」按钮与其函数已删（两个入口做同一件事）
  H05 `overview.pending` 全文件只出现一次（只在筛选上）
  H06 折叠用 `v-if`，不是 `v-show`（后者照样占 DOM）
  H07 `.imp__topbar` 不再 sticky；`calc(100vh - 360px)` 已消失
  H08 告警条保留、chip 仍调 `locateWarning`（折叠不等于删除）
  H09 工作台高度改由 flex 撑满（不再写死视口减去常数）
  H10 粘顶条走层级令牌，厚度 ≤48px
  H11 折叠控件的可达性：`aria-expanded` 与「定位后自动收起」
  H12 `source_type` 显示中文标签，不印内部枚举
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMPORT_VIEW = ROOT / "web" / "src" / "views" / "ImportView.vue"
INGEST_VIEWS = ROOT / "server" / "apps" / "ingest" / "views.py"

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


def _read(p: Path) -> str:
    if not p.exists():
        print(f"找不到文件：{p}")
        sys.exit(2)
    return p.read_text(encoding="utf-8")


def strip_comments(src: str) -> str:
    """剥掉 HTML 注释与 JS 注释。

    ★ 必须先剥再判「某段文字不存在」：本仓库的注释习惯是写出「原来这里是 X，
      为什么删掉」，用原文扫就会**红在注释上**（同一坑已踩三次）。
    """
    s = re.sub(r"<!--[\s\S]*?-->", "", src)
    s = re.sub(r"/\*[\s\S]*?\*/", "", s)
    # 只剥行首缩进后面的 `//`：避免把 `https://` 这类 URL 削掉
    s = re.sub(r"(?m)^\s*//[^\n]*", "", s)
    return s


def block(src: str, pattern: str) -> str:
    """取一段标签块（含自身）。找不到返回空串。"""
    m = re.search(pattern, src)
    return m.group(0) if m else ""


def css_rule(src: str, selector: str) -> str:
    """取一条 CSS 规则体（不支持嵌套大括号，本文件的规则都没有嵌套）。"""
    m = re.search(rf"{re.escape(selector)}\s*\{{([\s\S]*?)\}}", src)
    return m.group(1) if m else ""


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else IMPORT_VIEW
    raw = _read(target)
    src = strip_comments(raw)

    header = block(src, r'<header class="imp__topbar">[\s\S]*?</header>')
    ctxbar = block(src, r'<div class="imp__ctxbar">[\s\S]*?\n\s*</div>')
    panel = block(src, r'<div v-if="ctxOpen" class="imp__ctxpanel">[\s\S]*?\n\s*</div>')

    print(f"\n被测文件：{target}")

    print("\n【H01 · 「导入题目 / 逐题确认」不再顶在页头上】")
    # 依据规则 1：它与 App.vue 顶栏的「题库」导航语义重复，且面包屑不参与操作。
    # ★ 2026-11-04 C2：最后那一处（上传页标题上方那句「导入题目 / 逐题确认」）
    #   也删了 —— h1 已经写着「导入题库」，那句只是把标题换个说法再说一遍。
    #   所以判据从「只剩 1 处」改成「0 处」，**不是放宽**：多一处就红。
    eyebrow_hits = src.count('class="imp__eyebrow"')
    check("`.imp__eyebrow` 全文件 0 处（与顶栏导航/标题重复的那句已删干净）",
          eyebrow_hits == 0, f"实测 {eyebrow_hits} 处；≥1 说明页头那句又回来了")
    check("页头块里没有 eyebrow",
          "imp__eyebrow" not in header, header[:120])

    print("\n【H02 · 六张概览卡不再存在】")
    check("模板与样式里都没有 `.imp__metrics`",
          "imp__metrics" not in src, "含媒体查询里的 repeat(3) / repeat(2) 两条")
    check("`.imp__metric-value` / `.imp__metric-label` 已随卡删除",
          "imp__metric-value" not in src and "imp__metric-label" not in src,
          "留着的是一套没人用的样式，下一个人会以为还有六张卡")

    print("\n【H03 · 同一组数字只说一遍】")
    # 页头里现在应有的数字：筛选上的「全部 / 仅看异常 / 待确认 / 已确认」各一次。
    pending_in_header = header.count("待确认")
    check("页头里「待确认」只出现 1 次（筛选按钮）",
          pending_in_header == 1, f"实测 {pending_in_header} 次")
    check("页头里没有「总题数」卡",
          "总题数" not in header, "它原来同时出现在 metrics 与 sub 里")
    check("页头里没有「已丢弃」这一路计数",
          "已丢弃" not in header,
          "原 `.imp__sub` 的四处计数已整体删除，已丢弃无副本、不保留")

    print("\n【H04 · 「定位异常」重复入口已删】")
    check("模板里没有「定位异常」按钮", "定位异常" not in src)
    check("`locateFirstAbnormal` 已并入 `locateWarning` 的兜底分支",
          "locateFirstAbnormal" not in src,
          "函数名留着但没人调 = 死代码，`noUnusedLocals` 也会红")

    print("\n【H05 · 待确认计数只剩筛选一处】")
    pending_uses = len(re.findall(r"overview\.pending\b", src))
    check("`overview.pending` 全文件只出现 1 次",
          pending_uses == 1, f"实测 {pending_uses} 次")

    print("\n【H06 · 折叠是 v-if，不是 v-show】")
    check("折叠区用 `v-if=\"ctxOpen\"`", 'v-if="ctxOpen"' in src)
    check("全文件没有 `v-show`（用它折等于只是不显示，DOM 照旧撑起来）",
          "v-show" not in src)

    print("\n【H07 · 页头不再整体粘顶，高度不再写死常数】")
    topbar_css = css_rule(src, ".imp__topbar")
    check("`.imp__topbar` 不是 `position: sticky`",
          "sticky" not in topbar_css, topbar_css[:160])
    check("`.imp__topbar` 不再挂 `z-index`",
          "z-index" not in topbar_css,
          "不粘了还留着层级，会让下一个人以为它还在参与层叠")
    check("`calc(100vh - 360px)` 已消失",
          not re.search(r"100vh\s*-\s*\d+px", src),
          "那个 360 是「页头高度」的手工折算，页头一改就悄悄错位")

    print("\n【H08 · D4：异常栏删除，但「从告警跳到题」不许消失】")
    # ★★ 2026-11-03 D4 第 1 小条把 `.imp__batchwarn` 整条删了。
    #   原判据是「折叠区内还能看到告警条」，那是**旧设计**；
    #   现在要卡的是「删栏不等于删能力」——locateWarning 必须挂到
    #   侧栏「校验与提示」的可点 chip 上，否则老师再也跳不过去。
    check("`.imp__batchwarn` 已从模板删除（不是折叠、不是隐藏）",
          "imp__batchwarn" not in src,
          "D4 第 1 小条要求删除整条异常显示栏")
    check("折叠区里不再有告警 chip", "imp__warnchip" not in src,
          "旧 chip 样式与模板都应随栏一起删掉")
    check("批次级提示搬进侧栏 inline chip（D6 流式 + D4 迁移）",
          "imp__notes is-batchnotes" in src
          and "imp__notechip is-clickable" in src,
          "告警 chip 必须在侧栏「校验与提示」里渲染")
    check("侧栏 chip 仍调 `locateWarning`（从告警跳到题）",
          '@click="locateWarning(n)"' in src,
          "这是「从告警跳到题」的唯一入口，删栏时最容易被一起删掉")

    print("\n【H09 · 工作台定高 + flex 吃剩余空间】")
    workspace_css = css_rule(src, ".imp__workspace")
    bench_css = css_rule(src, ".imp--workbench")
    check("`.imp__workspace` 用 `flex: 1 1 0%`（基础尺寸 0，只吃剩余空间）",
          "flex: 1 1 0%" in workspace_css,
          f"写 auto 会拿内容高度当基准，把页头与上下文条一起挤小：{workspace_css[:120]}")
    check("页头与上下文条都 `flex: 0 0 auto`（不许被工作台挤扁）",
          "flex: 0 0 auto" in css_rule(src, ".imp__topbar")
          and "flex: 0 0 auto" in css_rule(src, ".imp__ctx"),
          "挤扁的表现是文字被裁/按钮换行，看不出根因")
    # ★ 容器必须**定高**（height，不是 min-height）：flex 分配的前提是
    #   容器有确定高度。只给 min-height 时，工作台会被内容撑成几千像素，
    #   左右两栏的内部滚动全部失效（实测 5042px，整页变长卷轴）。
    check("工作台容器定高（`height: calc(100dvh` 减顶栏与留白）",
          "height: calc(100dvh" in bench_css, bench_css[:200])
    check("这个减法只含全局顶栏与留白，不含页内页头高度",
          "imp__topbar" not in bench_css and "ctxbar" not in bench_css,
          bench_css[:200])
    check("`.imp--workbench` 只在打开批次时挂",
          "imp--workbench" in src)

    print("\n【H10 · 粘顶条走令牌、厚度 ≤48px】")
    ctx_css = css_rule(src, ".imp__ctx")
    bar_css = css_rule(src, ".imp__ctxbar")
    check("`.imp__ctx` 的 top 走 `--zf-layout-topbar`",
          "top: var(--zf-layout-topbar)" in ctx_css, ctx_css[:160])
    check("`.imp__ctx` 的层走 `--zf-z-sticky`",
          "z-index: var(--zf-z-sticky)" in ctx_css, ctx_css[:160])
    m_h = re.search(r"height:\s*(\d+)px", bar_css)
    bar_h = int(m_h.group(1)) if m_h else 0
    check("`.imp__ctxbar` 固定高度 ≤48px", 0 < bar_h <= 48, f"实测 {bar_h}px")
    check("条上没有裸 `z-index: 数字`",
          not re.search(r"z-index:\s*\d", src), "层级只许走令牌")

    print("\n【H11 · 折叠控件可达】")
    check("摘要按钮带 `aria-expanded`",
          'aria-expanded="ctxOpen"' in src or ':aria-expanded="ctxOpen"' in src)
    check("没有告警时摘要按钮不渲染（v-if 绑 ctxHasHints）",
          re.search(r'<button v-if="ctxHasHints"', src) is not None,
          "用 v-show 或常驻空条都是把「没有」当信息说一遍")
    m_loc = re.search(r"function locateWarning\([\s\S]*?\n\}", src)
    loc = m_loc.group(0) if m_loc else ""
    check("定位后自动收起折叠区",
          "ctxOpen.value = false" in loc,
          "不收起的话，跳过去的题仍被展开的页头挡住")
    check("「确认导入」在常驻条里，不在折叠区里",
          "确认导入" in ctxbar and "确认导入" not in panel,
          "塞进折叠区 = 主操作变成二级入口")

    print("\n【H12 · 来源类型显示人话，不印内部枚举】")
    # ★★ D5（2026-11-03，清单 #4 已签字）：批次头的来源类型说明**整条删除**。
    #   原判据是「模板用 `source_type_label`」—— 那是要求把它**印出来**；
    #   而 D5 要求的是「内部枚举 / 题组材料个数不该印给老师」。判据方向反了。
    #   ★ 后端仍返回 `source_type_label`（契约保留，别处可能用），
    #     这里判的是**页面上不许出现**：内部枚举与来源说明都不印。
    check("模板不再渲染 `batch.source_type` 裸值",
          "batch.source_type }}" not in src and "{{ batch.source_type }}" not in src)
    check("★ D5：页面不再印来源类型（`source_type_label` 已从模板删除）",
          "source_type_label" not in src)
    check("★ D5：页面 grep 不到 `PDF_SCANNED` / `PDF_TEXT` 字面量",
          "PDF_SCANNED" not in src and "PDF_TEXT" not in src,
          "内部枚举不许出现在界面")
    check("★ D5：题组材料个数的说明（`.imp__headnote`）已删",
          "imp__headnote" not in src)
    try:
        views = _read(INGEST_VIEWS)
    except SystemExit:
        views = ""
    check("后端批次详情仍返回 `source_type_label`（契约保留，只是不印）",
          "source_type_label" in views,
          "前端自己写一张「枚举→人话」的表就是第二份事实源")
    # ★ 截图实证：页头曾显示「批次 #1779 [SEGMENTED]」—— 状态码也是裸的。
    check("批次状态同样走中文标签（不印 `SEGMENTED` 这类码）",
          "status_label" in src and "status_label" in views,
          "`statusTag()` 只认逐题状态，批次状态传进去会原样返回")

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("\n失败清单：")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
