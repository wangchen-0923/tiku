"""验收：前端样式门禁、对比度断言与阶段 0/1 防回归检查。

    <python> scripts/verify_frontend_style.py

自动纳入 `scripts/run_verify_all.py` 全量回归。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
SRC = WEB / "src"

PASS = 0
FAIL = 0


def check(label: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}   {extra}")


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def strip_comments(src: str) -> str:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"^\s*//.*$", "", src, flags=re.M)
    return src


def run_node(script_rel: str) -> tuple[int, str]:
    p = subprocess.run(
        ["node", script_rel],
        cwd=WEB,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode, out.strip()


def main() -> int:
    print("前端样式门禁与防回归检查")

    print("\n== S1 样式棘轮与对比度脚本 ==")
    rc_ratchet, out_ratchet = run_node("scripts/style-ratchet.mjs")
    check("style-ratchet.mjs 退出码为 0（违规未超基线）", rc_ratchet == 0, out_ratchet)

    rc_contrast, out_contrast = run_node("scripts/contrast-check.mjs")
    check("contrast-check.mjs 退出码为 0（对比度全部达标）", rc_contrast == 0, out_contrast)

    print("\n== S2 注释同源与单一事实源 ==")
    for rel in ("styles/app.css", "styles/tokens.css", "styles/zf-base.css", "main.ts"):
        txt = read(rel)
        check(
            f"{rel} 不含不存在的 sync-tokens.mjs / npm run lint:style",
            "sync-tokens.mjs" not in txt and "npm run lint:style" not in txt,
        )

    app_clean = strip_comments(read("styles/app.css"))
    check(
        "app.css 不重复定义 .el-table th.el-table__cell（单一事实源在 element-theme.css）",
        ".el-table th.el-table__cell" not in app_clean,
    )

    print("\n== S3 B1~B5 界面缺陷静态防回归 ==")
    app_vue = strip_comments(read("App.vue"))
    check(
        "B5: App.vue 顶栏登录链接含 route.name !== 'Login' 守卫",
        "route.name !== 'Login'" in app_vue,
    )

    my_practices = strip_comments(read("views/MyPracticesView.vue"))
    check(
        "B4: MyPracticesView.vue setup-card 使用互斥 v-else-if",
        bool(re.search(r'<section\s+v-else-if="identity && \(!identity\.has_password \|\| setupVisible\)"', my_practices)),
    )

    qlist = strip_comments(read("views/QuestionListView.vue"))
    check(
        "B3: QuestionListView.vue .qcards 包含 align-items: start",
        bool(re.search(r"\.qcards\s*\{[^}]*align-items:\s*start", qlist, flags=re.S)),
    )

    gw = strip_comments(read("views/GradingWorkbenchView.vue"))
    check(
        "B2: GradingWorkbenchView.vue 学生名单表格使用 min-width 弹性分配",
        'min-width="180"' in gw and 'min-width="116"' in gw,
    )
    check(
        "V4: GradingWorkbenchView.vue 待录分使用 is-todo 语义类",
        "gw-num is-todo" in gw,
    )

    gc = strip_comments(read("views/GradingCenterView.vue"))
    check(
        "B1: GradingCenterView.vue 操作列宽 >= 290 且使用 .gc-ops 清零相邻 margin",
        'width="296"' in gc and ".gc-ops" in gc and "margin-left: 0" in gc,
    )

    print("\n== S4 阶段 2 组件演进与路径可达 ==")
    import json
    baseline = json.loads((WEB / "style-baseline.json").read_text(encoding="utf-8"))
    check(
        "A3: style-baseline.json customMetricClasses 已清零",
        baseline.get("counts", {}).get("customMetricClasses") == 0,
        f"实际: {baseline.get('counts', {}).get('customMetricClasses')}",
    )

    shell = strip_comments(read("components/ui/AppShell.vue"))
    check(
        "Icon: AppShell.vue 已迁移到 <Icon> 且无内联 <svg",
        "<Icon " in shell and "<svg" not in shell,
    )

    check(
        "app.css: .zf-card 无 box-shadow 且已定义 .zf-card__section",
        bool(re.search(r"\.zf-card\s*\{[^}]*\}", app_clean, flags=re.S))
        and "box-shadow" not in re.search(r"\.zf-card\s*\{[^}]*\}", app_clean, flags=re.S).group(0)
        and ".zf-card__section" in app_clean,
    )

    all_vue = [p.read_text(encoding="utf-8") for p in (SRC / "views").rglob("*.vue")]
    all_src = all_vue + [p.read_text(encoding="utf-8") for p in (SRC / "components").rglob("*.vue")]
    check("StatTile 被至少 10 个视图/组件引用", sum("StatTile" in s for s in all_src) >= 10)
    check("StatusTag 被至少 2 个视图引用", sum("StatusTag" in s for s in all_vue) >= 2)
    check(
        "FilterBar 被题库/试卷/作业 3 个列表页引用",
        all(
            "FilterBar" in read(f)
            for f in ("views/QuestionListView.vue", "views/PaperListView.vue", "views/AssignmentListView.vue")
        ),
    )

    print("\n== S5 阶段 3 数据可视化组件与学情页升级 ==")
    for comp in ("LineChart.vue", "Sparkline.vue", "BarList.vue", "HeatCell.vue", "vizMath.ts"):
        check(f"viz 组件存在: {comp}", (SRC / "components" / "viz" / comp).is_file())
    viz_proc = subprocess.run(
        ["node", str(WEB / "scripts" / "viz-check.mjs")],
        cwd=WEB,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    check("viz-check 边界单测全部通过", viz_proc.returncode == 0, viz_proc.stdout.strip() or viz_proc.stderr.strip())
    ac = read("views/AnalyticsCenterView.vue")
    aa = read("views/AssignmentAnalyticsView.vue")
    check(
        "AnalyticsCenterView 已接入 LineChart / Sparkline / BarList",
        "LineChart" in ac and "Sparkline" in ac and "BarList" in ac,
    )
    check(
        "AssignmentAnalyticsView 已接入 LineChart / Sparkline / HeatCell",
        "LineChart" in aa and "Sparkline" in aa and "HeatCell" in aa,
    )

    print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
