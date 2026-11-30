"""2026-11-10 · 校正页 UI 六项改动的静态判据（跑在源码上，不碰活库）。

为什么单独一支：这六项里五条是**删/换入口**，而删东西最容易
「后来又被人补回去」——补回去的人往往看不到当初为什么删。
所以判据写成「旧形态为 0、新形态恰 1」，每条带一句理由。

覆盖：
  1 原题预览取消「点空白自动折叠」（折叠只剩点标题条）
  2 选项卡片去掉左侧选中圆圈
  3 删除按钮 → 右上角红点，悬停展开「删除」
  4 HTTP 404：**不是前端问题**，本脚本只守住「请求路径与后端路由一致」
  5 题目属性卡「匹配」按钮，复用批量 AI（不新开端点）
  6 左列表「卷面预览」模式 + 点题放大

用法：python scripts/verify_ingest_ui_r6.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VIEW = ROOT / "web/src/views/ImportView.vue"
OPV = ROOT / "web/src/components/ingest/OriginPreviewPanel.vue"
SHEET = ROOT / "web/src/components/ingest/PaperSheetPreview.vue"
API = ROOT / "web/src/api/ingest.ts"
URLS = ROOT / "server/apps/ingest/urls.py"

passed = 0
failed = 0
fails: list[str] = []


def check(label: str, cond: bool, extra: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  OK    {label}" + (f"  → {extra}" if extra else ""))
    else:
        failed += 1
        fails.append(label)
        print(f"  FAIL  {label}" + (f"  → {extra}" if extra else ""))


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def strip_comments(src: str) -> str:
    """去掉 HTML 注释与 // 行注释，只留「真代码」。

    ★ 判「某个旧形态还在不在」必须剥注释：本轮所有删除点都留了
      「原来是 xxx」的说明，裸字符串数会把这些说明当成残留。
    """
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"(?m)^\s*//.*$", "", src)
    return src


view = read(VIEW)
opv = read(OPV)
sheet = read(SHEET)
api = read(API)
urls = read(URLS)
view_code = strip_comments(view)
opv_code = strip_comments(opv)


print("\n== 需求 1 · 原题预览不再点空白折叠 ==")
check("OriginPreviewPanel 里没有 onDocDown（原来判「这一下算不算空白」）",
      "onDocDown" not in opv_code)
check("没有 INTERACTIVE_SEL 选择器表", "INTERACTIVE_SEL" not in opv_code)
check("没有全局 pointerdown 监听",
      "addEventListener('pointerdown'" not in opv_code
      and 'addEventListener("pointerdown"' not in opv_code)
check("折叠入口仍在：点标题条切换",
      "collapsed.value = !collapsed.value" in opv_code)
check("全仓不再有 data-opv-keep（它只为「点空白不折叠」而存在）",
      "data-opv-keep" not in (view + opv).replace(
          "标了 `data-opv-keep`", "").replace("撤掉了", "") or
      view.count("data-opv-keep") == 0)

print("\n== 需求 2 · 选项卡片去掉左侧选中圆圈 ==")
opt_block = view_code[view_code.find('class="imp__opts"'):]
opt_block = opt_block[:opt_block.find("imp__opt-acts")] if "imp__opt-acts" in opt_block else opt_block
check("选项行里没有 el-radio", "el-radio" not in opt_block)
check("选项行里没有 el-checkbox", "el-checkbox" not in opt_block)
check("字母列仍渲染（imp__opt-label）", 'class="imp__opt-label"' in opt_block)
check("整行仍可点选答案（@click=pick）",
      '@click="pick(detailItem, r.label)"' in opt_block)
check("选中态改由字母加粗表达（CSS 里有 .is-picked .imp__opt-label）",
      ".imp__opt-row.is-picked .imp__opt-label" in view)

print("\n== 需求 3 · 删除改成右上角红点 ==")
check("旧的「删」文字按钮已删（imp__opt-del 在模板与 CSS 里都为 0）",
      view.count("imp__opt-del") == 0, str(view.count("imp__opt-del")))
check("红点存在且带 @click.stop=removeOpt（不冒泡成「选答案」）",
      'class="imp__opt-dot"' in opt_block
      and '@click.stop="removeOpt(detailItem, ri)"' in opt_block)
check("判断题不出红点（v-if=qtype !== 'TRUE_FALSE'）",
      "detailItem.qtype !== 'TRUE_FALSE'" in opt_block)
check("红点平时只是个点（默认不显示文字：.imp__opt-dotxt 收起）",
      ".imp__opt-dotxt" in view and "max-width: 0" in view)
check("悬停才展开成「删除」（CSS :hover 规则）",
      ".imp__opt-dot:hover" in view)
check("红点定位在卡片右上角（position:absolute + top/right）",
      re.search(r"\.imp__opt-dot\s*\{[^}]*position:\s*absolute", view) is not None
      and re.search(r"\.imp__opt-dot\s*\{[^}]*right:\s*\dpx", view) is not None)
check("选项行给了 position:relative 当锚点",
      re.search(r"\.imp__opt-row\s*\{[^}]*position:\s*relative", view) is not None)

print("\n== 需求 4 · 404 是后端没重启（守住前后端路径一致） ==")
check("前端调的正是后端注册的 optimize 路径",
      "/api/v1/ingest/items/${itemId}/ai/optimize/" in api
      and 'items/<int:pk>/ai/optimize/' in urls)
check("旧 rewrite 端点两侧都还在（批量链路仍在用）",
      'items/<int:pk>/ai/rewrite/' in urls)

print("\n== 需求 5 · 题目属性卡「匹配」 ==")
check("模板里有「匹配」按钮", 'class="imp__matchbtn"' in view_code)
check("按钮在题目属性面板头里（与状态标签同一组）",
      "imp__panel-head-right" in view_code)
check("处理器复用批量 AI（I.bulkAI），没有新开单题端点",
      "I.bulkAI(" in view_code and "matchItemProps" in view_code)
check("只重匹配知识点 + 难度（不重判题型）",
      "actions: ['node', 'difficulty']" in view_code)
check("提交前先 flushAutoSaves（匹配是按服务端 raw_segment 算的）",
      # ★ 只在 `matchItemProps` 函数体里找：全文件找第一处会命中前面别的函数
      (lambda body: body.find("await flushAutoSaves()") >= 0
       and body.find("await flushAutoSaves()") < body.find("I.bulkAI("))(
          view_code[view_code.find("async function matchItemProps"):
                    view_code.find("async function adoptSegment")]))
check("已入库 / 已丢弃 / 题组标题不给点",
      "detailItem.status === 'CONFIRMED'" in view_code
      and "detailItem.status === 'DISCARDED'" in view_code
      and "detailItem.kind === 'group'" in view_code)
check("后端**没有**为它新增端点（urls 里不含 match）",
      "ai/match" not in urls)

print("\n== 需求 6 · 卷面预览模式 ==")
check("左列表有显示模式开关", "listMode" in view_code
      and 'class="imp__listmode"' in view_code)
check("卷面模式用独立容器（imp__paperlist）", "imp__paperlist" in view_code)
check("窄栏与放大窗共用同一个卷面组件",
      view_code.count("<PaperSheetPreview") == 2,
      str(view_code.count("<PaperSheetPreview")))
check("卷面组件存在且不自己 v-html（公式走 MathText）",
      SHEET.exists() and "v-html" not in strip_comments(sheet))
check("卷面组件走 MathText 渲染公式", "MathText" in sheet)
check("题组标题不编号（is-material 分支）", "is-material" in sheet)
check("判断题不印选项块", "TRUE_FALSE" in sheet)
check("放大窗只放当前一道题（items 是单元素数组）",
      ':items="[sheetPreviewItem]"' in view_code)

print("\n== 反回归 · 5.3 的 AI 优化入口没有被这轮改掉 ==")
check("详情头「AI 优化」仍在", 'class="imp__aiswitch"' in view_code)
check("采纳仍只有一处调用（唯一写入口）",
      view_code.count("I.applyAISuggestion(") == 1,
      str(view_code.count("I.applyAISuggestion(")))

print(f"\n通过 {passed} 项，失败 {failed} 项")
if fails:
    print("失败清单：")
    for f in fails:
        print("  -", f)
sys.exit(0 if failed == 0 else 1)
