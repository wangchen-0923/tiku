"""验收：一级导航层级（2026-12-03 左侧分组外壳）。

    <python> scripts/verify_nav_hierarchy.py

全静态，不需要浏览器/数据库，跑一次不到 1 秒。

★★ 这个脚本要拦住的是**回退**，不是功能缺陷。

   2026-10 的顶栏在 11 项时横向滚动，滚动条隐藏，用户看不出右边还有内容。
   2026-12 已改为 `components/ui/AppShell.vue` 的左侧四组导航：
     工作台 / 教学资源 / 教学实施 / 管理
   1366px 展开，1200–1365px 只留图标，低于 1200px 转顶部横向。

   这份结构很容易被下一次「顺手加个入口」破坏——加一项不报错、
   不告警，只是侧栏悄悄变长或重新出现横向滚动。所以用静态断言钉住：

     1. 四个分组与固定入口顺序（多一个、少一个都红）
     2. 收起的入口不在 `<nav>` 里；账号区入口不在一级导航
     3. 每个收起的入口在**它该在的页面里**确实有（否则等于功能丢了）
     4. 每个入口的 route name 在 router 里真实存在（写错就是点了 404）
     5. 入口的权限要求与目标页的 `minLevel` 不矛盾
     6. 三档响应式断点仍在，而不是某次改动把折叠行为删了

★ 为什么不用真机脚本：真机要起前后端、要账号、要 30 秒，
  这种「结构有没有被破坏」的检查必须能在每次改动里跑。
  渲染与点击由人工真机抽查（截图见
  `artifacts/frontend-deep-optimization/after/`）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web" / "src"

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


def read(name: str) -> str:
    try:
        return (WEB / name).read_text(encoding="utf-8")
    except OSError:
        return ""


def strip_comments(src: str) -> str:
    """去掉 HTML / JS / CSS 注释。

    ★ 必须先去注释再断言：本项目的注释里**大量引用**页面名与路由名
      （例如「原来难度打标在顶栏」）。直接 `in` 判断会把注释算成代码，
      结果是**永久红**——而永久红的检查等于没有检查
      （2026-10-23 U27 的验收脚本就栽在这上面）。
    """
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"^\s*//.*$", "", src, flags=re.M)
    return src


APP = strip_comments(read("App.vue"))
SHELL = strip_comments(read("components/ui/AppShell.vue"))
ROUTER = strip_comments(read("router/index.ts"))
QLIST = strip_comments(read("views/QuestionListView.vue"))
KB = strip_comments(read("views/KnowledgeHubView.vue"))
SETTINGS = strip_comments(read("views/SettingsView.vue"))
IMPORT = strip_comments(read("views/ImportView.vue"))
TRAINING = strip_comments(read("views/IngestTrainingView.vue"))
PERMS = strip_comments(read("constants/permissions.ts"))


def nav_block(src: str) -> str:
    """取 `<nav ...>` 到 `</nav>` 之间的内容（顶栏菜单的唯一来源）。"""
    m = re.search(r"<nav[^>]*>(.*?)</nav>", src, flags=re.S)
    return m.group(1) if m else ""


NAV = nav_block(SHELL)
# 导航项写在 `const groups = computed(...)` 的数据里，模板只负责 v-for。
# 断言必须读数据段，不能只读 `<nav>` 模板。
NAV_DATA = (
    SHELL.split("const groups = computed", 1)[1].split("function isActive", 1)[0]
    if "const groups = computed" in SHELL and "function isActive" in SHELL
    else ""
)


def nav_links(src: str) -> list[str]:
    """导航数据里所有入口的目标路由名。"""
    return re.findall(r"label:\s*'[^']+',\s*name:\s*'([A-Za-z]+)'", src)


def nav_pairs(src: str) -> list[tuple[str, str]]:
    """导航数据里的 (显示名, route name)，按声明顺序。"""
    return re.findall(
        r"label:\s*'([^']+)',\s*name:\s*'([A-Za-z]+)'",
        src,
    )


def check_nav_shape() -> None:
    print("\n== A 一级导航的形状 ==")

    check("App.vue 使用 AppShell", "<AppShell" in APP)
    check("App.vue 不再自带业务 nav", nav_block(APP) == "")
    check("AppShell 的 nav 区块存在", bool(NAV.strip()))
    check("AppShell 的导航数据段存在", bool(NAV_DATA.strip()))

    pairs = nav_pairs(NAV_DATA)
    names = [name for _, name in pairs]

    expected = [
        ("概览", "Home"),
        ("题库", "QuestionList"),
        ("配图库", "FigureLibrary"),
        # 2026-12-06：知识体系与知识库合并为单入口「知识库」。
        ("知识库", "Knowledge"),
        ("真题库", "ExamLibrary"),
        ("班级", "Classroom"),
        ("试卷", "PaperList"),
        ("作业", "AssignmentList"),
        ("批改", "GradingCenter"),
        ("学情", "AnalyticsCenter"),
        ("公共题审核", "PublicReview"),
        ("设置", "Settings"),
    ]
    check(
        "一级入口固定 12 项（11 核心 + 公共题审核）且顺序正确",
        pairs == expected,
        f"实际: {'|'.join(f'{label}:{name}' for label, name in pairs)}",
    )

    # 四组是信息架构的一部分：入口数量不变但分组被删，也会让教师重新找一遍。
    for group in ("工作台", "教学资源", "教学实施", "管理"):
        check(f"分组「{group}」存在", f"label: '{group}'" in NAV_DATA)
    check(
        "公共题审核位于「管理」组（教学实施之后、设置之前）",
        NAV_DATA.find("label: '管理'") < NAV_DATA.find("name: 'PublicReview'")
        < NAV_DATA.find("name: 'Settings'"),
    )

    # ★★ 被收起的一律不许回一级导航。账号区允许有个人中心 / 积分，但不在 nav 里。
    hidden = {
        "任务": "TaskCenter",
        "难度打标": "QuestionMarkDifficulty",
        "导入题目": "ImportPaper",
        "知识点补标": "QuestionMarkKnowledge",
        "知识管理": "KnowledgeManage",
        "教师账号": "TeacherAccounts",
        "积分与凭证": "Billing",
        "答题卡": "SheetList",
    }
    for label, name in hidden.items():
        check(
            f"「{label}」不在左侧一级导航",
            name not in names and label not in NAV_DATA,
            f"一级导航数据里仍有 {name} / {label}",
        )

    check("账号区保留个人中心", "name: 'Profile'" in SHELL)
    check("账号区保留积分与凭证", "name: 'Billing'" in SHELL)
    check("一级导航没有下拉菜单", "el-dropdown" not in NAV)

    check("1365 断点仍折叠为图标", "max-width: 1365px" in SHELL)
    check("1199 断点仍转顶部横向", "max-width: 1199px" in SHELL)


def check_page_entries() -> None:
    print("\n== B 入口在各自页面里 ==")

    # ── 题库页：导入题目 + 难度打标（工具栏）──
    check("题库页有「导入题目」入口", "name: 'ImportPaper'" in QLIST)
    check("题库页有「难度打标」入口", "name: 'QuestionMarkDifficulty'" in QLIST)

    # ★★ 难度入口：从「el-alert 告警卡」改成了**指标卡整块可点**
    #   （2026-11-23 复跑发现的样式重构：待审核/配图待确认/难度未标注 三张
    #   `.metric` 卡并排，卡片本身就是按钮，`is-alert` 类仍然按「有没有
    #   问题」加着重色）。判据要跟着变——但**约束没变**：
    #   入口必须在卡片内部、必须指向真实路由、必须只在真有问题时着重。
    metric = re.search(
        r'<StatTile\b(?:(?!/>)[\s\S])*?label="可组卷"(?:(?!/>)[\s\S])*?/>', QLIST)
    diff_metric = re.search(
        r'<StatTile\b(?:(?!/>)[\s\S])*?label="难度未标注"(?:(?!/>)[\s\S])*?:alert="\(stats\?\.difficulty\?\.unrated \?\? 0\) > 0"(?:(?!/>)[\s\S])*?/>',
        QLIST)
    check(
        "「难度未标注」指标卡内部带打标入口（不是卡片旁边挂个按钮）",
        bool(metric) and bool(diff_metric)
        and "去打标" in diff_metric.group(0),
        "没找到统计条里的难度卡",
    )
    check(
        "难度卡按「有没有未标难度题」着重（:alert 用 unrated > 0 判）",
        "unrated ?? 0) > 0" in QLIST and ":alert=" in QLIST,
    )
    check(
        "难度卡的点击真的跳到打标页（goMarkDifficulty → QuestionMarkDifficulty）",
        re.search(r"goMarkDifficulty[\s\S]{0,300}QuestionMarkDifficulty'",
                  QLIST) is not None,
        "goMarkDifficulty 里没有跳 QuestionMarkDifficulty",
    )

    # ── 知识体系页：知识点补标 + 结构管理 ──
    check("知识体系页有「知识点补标」入口", "name: 'QuestionMarkKnowledge'" in KB)
    check(
        "知识体系页有「知识体系管理」入口",
        "name: 'KnowledgeManage'" in KB or 'command="KnowledgeManage"' in KB,
    )
    check(
        "结构管理入口受 knowledge.node.manage 控制",
        "knowledge.node.manage" in KB,
    )
    # ★ 零题知识点卡是补标的靶子：按钮要跟着「数量 > 0」出现。
    check(
        "「去补标」入口在问题状态条内且按零题数量条件渲染",
        "problembar" in KB
        and "v-if=\"zeroQuestion.length\"" in KB
        and "name: 'QuestionMarkKnowledge'" in KB,
        "问题状态条里找不到条件渲染的补标入口",
    )

    # ── 设置页：教师账号 + 积分与凭证 ──
    check("设置页有「教师账号」条目", "name: 'TeacherAccounts'" in SETTINGS)
    check("设置页有「积分与凭证」条目", "name: 'Billing'" in SETTINGS)
    check("设置页有「个人中心」条目", "name: 'Profile'" in SETTINGS)
    check(
        "教师账号条目要求 user.create",
        re.search(r"name: 'TeacherAccounts'.{0,400}?requires: 'user\.create'",
                  SETTINGS, flags=re.S) is not None,
        "条目缺少能力约束",
    )
    # ★★ 平台管理员也满足 `user.create`（min: SCHOOL），但他没有机构，
    #   后端会 403。必须再挂一条「有机构」判据，否则会给出一个
    #   点进去全是 403 的入口。
    check(
        "★ 教师账号条目还要求「属于某个机构」（挡住无机构的平台管理员）",
        re.search(r"name: 'TeacherAccounts'.{0,400}?requiresOrg: true",
                  SETTINGS, flags=re.S) is not None,
        "缺少 requiresOrg",
    )
    # ★ 设置页只分发，不放表单：两处都能改 = 两套校验。
    check("设置页不含任何输入控件（只做分发）",
          "<el-input" not in SETTINGS and "<el-form" not in SETTINGS)

    # ── 导入页：切题训练（P6，二级动线）──
    #
    # ★★ 为什么要单独断言「入口存在」而不是只断言「一级还是 9 项」：
    #   后者在**删掉入口**时同样会绿 —— 一级确实还是 9 项，只是训练页
    #   从此没有入口了。任务书 9.2 点名要求补的就是这一条。
    # ★★ 2026-11-03 D4 第 4 小条 + 拍板方案 A：页头工具行的入口**删除**，
    #   挪到首页任务列表旁。判据随之改成「在首页、且页头工具行不存在」——
    #   只卡「入口存在」会让「页头和首页各一个」也绿，那正是要防的重复入口。
    check("导入页有「切题训练」入口", "name: 'IngestTraining'" in IMPORT)
    check(
        "★ 方案 A：入口在首页（.imp__hometraining 内）",
        bool(re.search(r'class="imp__hometraining".*?name: \'IngestTraining\'',
                       IMPORT, flags=re.S)),
        "训练从「要专门去的页面」变成首页任务列表旁的一条待办",
    )
    check("★ 页头工具行 `.imp__tools` 已整行删除（D4 第 1/4/6 小条）",
          "imp__tools" not in IMPORT and "imp__toolbar" not in IMPORT,
          "定位题号 / 上一题 / 下一题 / 手动切题 / 切题训练 都在这一行")
    check(
        "★ 训练页本身没有二级编辑模板的入口（草稿只能新建版本）",
        "trainingPatch" not in TRAINING
        and "PATCH" not in TRAINING
        and "/api/v1/ai/templates/" not in TRAINING,
    )

    # ── 试卷页：收起的「答题卡」必须在试卷页与二级 Tab 可达 ──
    PLIST = strip_comments(read("views/PaperListView.vue"))
    check("试卷页有「答题卡排版」入口", "name: 'SheetList'" in PLIST)
    check("AppShell 二级导航有「答题卡排版」与「扫描导入」入口",
          "name: 'SheetList'" in SHELL and "name: 'SheetScan'" in SHELL)

    # ── 顶栏任务胶囊：收起的「任务」必须由 TaskTray 提供入口 ──
    TASK_TRAY = strip_comments(read("components/ui/TaskTray.vue"))
    check("AppShell 顶栏挂载了 TaskTray", "<TaskTray" in SHELL)
    check("TaskTray 包含「全部任务」入口（name: 'TaskCenter'）",
          "name: 'TaskCenter'" in TASK_TRAY)


def check_routes() -> None:
    print("\n== C 入口指向真实路由 ==")

    targets = {
        "QuestionList": "题目列表",
        "QuestionMarkDifficulty": "难度打标",
        "ImportPaper": "导入题目",
        "Knowledge": "知识库",
        "QuestionMarkKnowledge": "知识点补标",
        "KnowledgeManage": "知识体系管理",
        "Settings": "设置",
        "TeacherAccounts": "教师账号",
        "Billing": "积分与凭证",
        "Profile": "个人中心",
        "IngestTraining": "切题训练",
        "GradingCenter": "批改",
        "GradingErrorTags": "错因核实",
        "AnalyticsCenter": "学情",
        "TaskCenter": "异步任务中心",
        "SheetList": "答题卡排版",
    }
    for name, label in targets.items():
        check(f"路由 {name}（{label}）存在", f"name: '{name}'" in ROUTER)

    check("知识库路径为 /knowledge/base", "path: '/knowledge/base'" in ROUTER)
    check("设置页路由指向 SettingsView.vue", "views/SettingsView.vue" in ROUTER)
    check("设置页路径为 /settings", "path: '/settings'" in ROUTER)
    check("教师账号仍是 /settings/teachers（面包屑读作 设置 › 教师账号）",
          "path: '/settings/teachers'" in ROUTER)

    # ★ 入口的权限要求不得**弱于**目标页的 minLevel：
    #   弱了会渲染出一个点了被踢到 Forbidden 的入口。
    check(
        "教师账号页 minLevel = SCHOOL（与入口的 user.create 同门槛）",
        re.search(r"name: 'TeacherAccounts'.{0,300}?minLevel: LEVEL\.SCHOOL",
                  ROUTER, flags=re.S) is not None,
    )
    # ★ 2026-11-23 改判：批次 B「一人一棵树」之后课程按人归属，
    #   教师账号一开始是干净的（没有课），而全项目唯一的建课入口就是这一页。
    #   原来要求的 SCHOOL 会让「教师永远建不了课」，且后端 `POST /courses/`
    #   是 `IsTeacherAccount`（早就允许）—— 入口比后端还严，等于功能没做。
    #   ★ 权限变宽的同时，写判据没有变宽：后端 `can_write_course()` 只认创建者。
    check(
        "知识体系管理页 minLevel = TEACHER（与入口同门槛：教师建自己的树）",
        re.search(r"name: 'KnowledgeManage'.{0,300}?minLevel: LEVEL\.TEACHER",
                  ROUTER, flags=re.S) is not None,
    )
    check(
        "建课入口权限与页面门槛一致（同一条 knowledge.node.manage）",
        re.search(r"'knowledge\.node\.manage':\s*\{\s*min:\s*LEVEL\.TEACHER\s*\}",
                  PERMS, flags=re.S) is not None,
        "permissions.ts 里 knowledge.node.manage 仍高于 TEACHER",
    )

    # ★★ 切题训练：**二级可达**（9.2 的显式要求）
    check("切题训练页路径为 /import/training",
          "path: '/import/training'" in ROUTER)
    check("切题训练页 minLevel = TEACHER（教师可判定，草稿发布在页内按级禁用）",
          re.search(r"name: 'IngestTraining'.{0,300}?minLevel: LEVEL\.TEACHER",
                    ROUTER, flags=re.S) is not None,
          "教师也是判定主体，路由不该把教师挡在门外")
    check("★ 切题训练**不在**顶栏（不许因为好用就提上一级）",
          "IngestTraining" not in NAV)


def main() -> int:
    print("一级导航层级（AppShell 分组）  静态检查")
    check_nav_shape()
    check_page_entries()
    check_routes()
    print(f"\nPASS {PASS} / {PASS + FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
