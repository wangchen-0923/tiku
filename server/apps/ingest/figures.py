"""配图归属（纯函数，无 IO / 无数据库）。

★★ 为什么单独拆出来（2026-10-18 修复）：

    旧实现直接在 `pipeline._bind_figures` 里做绑定，判据是
    「`anchors` 的下标 ≈ `raw_items` 的下标」。这个假设在真实试卷上
    不成立：

      · 图注行（`第6题图`）本身又被题号正则匹配成一道题；
      · 卷头/说明被剔除后，`raw_items` 少了几条；
      · 分析/计算题被抽成题组后，一条锚点对应多条 item。

    三者叠加后，`anchors[5]` 可能指向第 13 题 —— 这就是
    「第 6 题图被绑到第 13 题」的根因。

    修复后的判据按**优先级**排列：

      1. 图注 `第 X 题图`（最高优先级，与图距离最近的那条）
      2. 选项字母 A–D（选项图片；只认本题题号范围内的字母）
      3. 空间位置：图片垂直中心落在哪道题的 y 区间内 / 同行的右侧
      4. 图片上方最近的一道题（最后兜底）

    本模块只产出「哪张图归哪道题、挂题干还是选项」，上传与落库仍在
    `pipeline` 里做 —— 这样绑定规则可以脱离数据库穷举测试。
"""

from __future__ import annotations

import math
from typing import Any

# ★ 选项挂载点拼法只有一份（`OPTION_A` 这类字符串），见该模块头注释：
#   导入挂图与读图解析必须用同一个函数，否则键对不上但不报错。
from apps.questionbank.figures import option_attach_point

#: 图注与图片的最大距离（PDF 点）。真试卷图注通常在图下方 5–60pt。
CAPTION_MAX_DIST = 140.0

#: 选项字母与图片的最大距离。选项图常见「字母在左/下 5–40pt」。
#:
#: ★★ 2026-11-02（G2）：这条**不再是判据**，只保留给调用方参考。
#:   它是无方向欧氏距离，注释里假设「字母在图片左侧或下方」——
#:   实测方向正好相反：选项图多在字母的**上方与右侧**。
#:   方向判据见 `_signed_hit`，距离见 `OPT_V_MAX` / `OPT_H_MAX`。
OPTION_LABEL_MAX_DIST = 80.0

#: 方向容差（pt）：同行/同列的抖动不该被算成「在下方 / 在左侧」。
OPT_DIR_TOL = 2.0
#: 垂直方向最大距离（图在字母上方多远还算同一组）。
OPT_V_MAX = 160.0
#: 水平方向最大距离（图在字母右侧多远还算同一组）。
#: ★ 与 `OPT_V_MAX` **分开设**，不合成一个欧氏半径 —— 选项是横排的，
#:   横向容差本就该比纵向大；合成一个半径会让「隔了一个选项的图」也命中。
OPT_H_MAX = 120.0
#: 图与字母所在**选项行**的 x 区间最小重叠比。
OPT_X_OVERLAP = 0.3
#: bbox 宽度小于它 → 视为「纯字母」（`A` 单独一行），x 重叠改用中心邻近度。
OPT_LABEL_NARROW = 24.0
#: 次优方向（图在字母下方或左侧）的罚分：保证主方向永远排在前面。
OPT_SECONDARY_PENALTY = 1e4

#: 图片与题目 y 区间的容差（图片顶边略高于题号行时仍算本题）。
Y_TOLERANCE = 14.0

#: **选项字母**与题号行的容差（pt）。
#:
#: ★★ 必须比 `Y_TOLERANCE` 小得多（2026-11-02 · L0 实测）：
#:   选项字母是题干**正文**的一部分，永远印在题号行之后。
#:   2688 第 30 题踩的就是这条：第 29 题的选项行（A/B/C/D）
#:   印在第 4 页顶部 y=173，而第 30 题的题号行在 y=187 ——
#:   14pt 的容差刚好把上一题的选项算成第 30 题的字母，
#:   于是那张 2×2 拼图的 x 中心正对字母 C，「AC 一起判给了 C」。
LABEL_Y_TOL = 2.0
#: 题目区间**下边界**的容差。`_item_y_range` 的 y1 就是「下一题 y0 - 0.1」，
#: 在这里也放宽 14pt 等于把下一题的第一张图算进本题。
RANGE_BOTTOM_TOL = 1.0

#: 绑定方法（与 `QuestionImage.binding_method` 的取值对齐）。
M_CAPTION = "CAPTION"
M_OPTION_POS = "OPTION_POS"
M_SEQUENCE = "SEQUENCE"
M_MANUAL = "MANUAL"
#: 两张图抢同一个字母 → 都不许静默分配，界面标「待确认」。
M_AMBIGUOUS = "AMBIGUOUS"
#: ★★ 无字选项图（2026-11-02 P2）：选择题、四个选项**都没有文字**、
#: 图落在题干之后 —— 只可能是选项图。
#: 这一档**优先级高于图注**，理由见 `_plan_blank_option_figures`。
M_OPTION_EMPTY = "OPTION_EMPTY_TEXT"
#: 「图落在选项区，但本题选项都是**文字**」→ 图归题干（P3-L2）。
#:
#: ★ 必须与 `M_OPTION_EMPTY` 分开：那两个判据的证据正好相反 ——
#:   `OPTION_EMPTY_TEXT` 是「选择题 + 选项一个字都没有 → 图就是选项」，
#:   本档是「选项都有文字 → 图不可能是选项」。印成同一句，
#:   老师看不出这题到底是「选项有字」还是「没字」，也就无从复核。
M_OPTION_TEXT = "OPTION_TEXT_ONLY"
#: ★★ 表格图（`kind="TABLE"`）：**只可能挂题干/材料**，不可能是选项（P2）。
#:
#: ★ 为什么必须单开一档（2026-11-02 · 2688 实测）：
#:   附表 1/2/3 是矢量画的表，本批把它们渲染成图后送进 `figures`。
#:   第 35 题是判断题（`TRUE_FALSE`，选项由 `canonical_true_false_options`
#:   补成 A=正确 / B=错误 两个），而末尾那条兜底判据是
#:   「**图数 == 选项数** → 按阅读顺序配字母」——
#:   两张附表正好等于两个选项，于是被判成 `OPTION_A` / `OPTION_B`。
#:   界面上就是「正确」旁边挂着一张公差表。
#:   ★ 判据是**图件类型**，不是题号：表格永远不是选项图。
M_TABLE = "TABLE"

#: 判「这是拼图（含多个选项图）」的宽高比下限。
#: 依据：批次 2451 第 15/19 题那张四图并排是 415×105 / 415×112 pt
#: （比例 3.96 / 3.70）；而一张正常的机构简图多数在 1.5 以内。
#: 取 2.0 是「明显比常见单图更宽」，再窄就可能是一张普通示意图。
MONTAGE_ASPECT_MIN = 2.0

#: 横向图组：两张图的 y 区间重叠比下限。
#: 并排的选项图几乎同高（重叠接近 1.0）；上下堆叠的两张图重叠接近 0。
Y_OVERLAP_MIN = 0.5

#: 空间兜底时「图离宿主题干多远算可疑」（pt）。
#: ★ R3（2026-11-02）：本题序的 y 区间是连续的（y1 = 下一题 y0 - 0.1），
#:   所以「中间有没有一段没被切成题」在区间上看不出来。可观测的代理是
#:   **图与宿主起点的距离**：正常题干图紧贴题干（几十 pt），一旦拉开
#:   两三百 pt，中间很可能还有一段被切题器丢掉的正文/小题。
#:   这不是新判据，只是把「空间兜底」的理由写具体 —— 老师点开
#:   「为什么挂在这」时能直接看到该往哪儿查，而不是只看到「上方最近的题」。
SPATIAL_FAR_GAP = 240.0


def _rect(obj: dict[str, Any]) -> tuple[float, float, float, float]:
    bbox = obj.get("bbox") or (0, 0, 0, 0)
    try:
        return (float(bbox[0]), float(bbox[1]),
                float(bbox[2]), float(bbox[3]))
    except (TypeError, ValueError, IndexError):
        x = float(obj.get("x") or 0)
        y = float(obj.get("y") or 0)
        w = float(obj.get("width") or 0)
        h = float(obj.get("height") or 0)
        return (x, y, x + w, y + h)


def _rect_distance(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    """两个矩形之间的最短距离（相交为 0）。"""
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def _center_y(rect: tuple[float, float, float, float]) -> float:
    return (rect[1] + rect[3]) / 2.0


def _col_of(
    rect: tuple[float, float, float, float], cut: float | None,
) -> int | None:
    """矩形落在切线的哪一侧：`0` 左 / `1` 右 / `None` 跨栏或未分栏。

    ★ L0（2026-11-02）：切线由 `pipeline._column_cut()` 按「没有被任何题
      跨过的竖线」算出来。跨栏的图（整行宽的表头图）返回 None，
      表示「两边都可以争」—— 硬塞进某一栏比不判更错。
    """
    if cut is None:
        return None
    if rect[2] <= cut:
        return 0
    if rect[0] >= cut:
        return 1
    return None


def _same_col(item: dict[str, Any], fig_col: int | None) -> bool:
    """题与图是否同栏。未分栏（`fig_col is None`）时恒为真。"""
    if fig_col is None:
        return True
    return item.get("col") in (None, fig_col)


def _item_y_range(item: dict[str, Any]) -> tuple[float, float]:
    y0 = item.get("y0")
    y1 = item.get("y1")
    try:
        y0 = float(y0) if y0 is not None else 0.0
    except (TypeError, ValueError):
        y0 = 0.0
    try:
        y1 = float(y1) if y1 is not None else y0 + 1.0
    except (TypeError, ValueError):
        y1 = y0 + 1.0
    if y1 <= y0:
        y1 = y0 + 1.0
    return y0, y1


def _y_overlap_ratio(a: tuple[float, float, float, float],
                    b: tuple[float, float, float, float]) -> float:
    """两个 bbox 在 **y 方向**的重叠比（按较矮的那个归一化）。"""
    top = max(a[1], b[1])
    bot = min(a[3], b[3])
    if bot <= top:
        return 0.0
    ha = max(1.0, a[3] - a[1])
    hb = max(1.0, b[3] - b[1])
    return (bot - top) / min(ha, hb)


def _options_blank_choice(item: dict[str, Any]) -> bool:
    """这道题是不是「选择题、但四个选项一个字都没有」。

    ★ 两种数据形态都要认（实测都存在）：
      · `options == []`（整题没有选项行 —— 批次 2451 的第 15/19 题）；
      · `options` 有 4 项但 `content_text` 全是空串（切题时建了壳没填字）。
      只认第一种会把第二种漏掉，而界面上两种看起来一模一样。
    """
    if str(item.get("kind") or "") == "group":
        return False
    if str(item.get("qtype") or "") not in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
        return False
    opts = item.get("options") or []
    if not opts:
        return True
    return not any(
        str(o.get("content_text") or o.get("text") or "").strip()
        for o in opts if isinstance(o, dict)
    )


def _options_have_text(item: dict[str, Any]) -> bool:
    """这道题的选项里**印了文字**吗（= 不是「纯图选项」题）。

    ★★ 这条是「图能不能挂到**某个具体选项**」的闸门（P3-L2 · 2026-11-02）：

      卷面事实：机械制图卷的选择题有两种版式 ——
        ① 选项是**文字**（"A. 平面M 是侧垂面…"），题干带图 → 图属题干；
        ② 选项是**图**（"A. [图] B. [图] …"），选项文字一个字都没有。
      判据链在 ①② 之间没有区分能力：`_option_band_owner` 只知道
      「图落在本题的选项区里」，`_nearest_option_label` 只知道
      「这个字母离图最近」。于是一张**题干图**只要印在选项区上方
      70pt 处、横向又恰好和 C 对得齐，就会被判成「C 选项的图」——
      批次 2688 的第 1/13/16/20/22/26/28/29 题（8 处）全部如此，
      界面表现是「题目明明有图，却显示在选项 C 下面」。

    ★ 判据只在**有文字**时拦：选项没有文字时图只能是选项内容，
      那正是 `_plan_blank_option_figures` 那一档要处理的情形。
    """
    for o in item.get("options") or []:
        if not isinstance(o, dict):
            continue
        if str(o.get("content_text") or o.get("text") or "").strip():
            return True
    return False


def _is_wide_montage(fig: dict[str, Any]) -> bool:
    """单张超宽拼图（如 4 个选项图横向拼成一条）：宽高比 >= 2.5 且宽度足够宽。"""
    r = _rect(fig)
    w = max(1.0, r[2] - r[0])
    h = max(1.0, r[3] - r[1])
    return w >= 200.0 and (w / h) >= 2.5


def _find_horizontal_option_row(
    idxs: list[int], rects: dict[int, tuple[float, float, float, float]]
) -> tuple[list[int], list[int]] | None:
    """在一道题的多张图中，找出位于下方的 2..4 张横向对齐选项图，其余上方图归题干。"""
    if len(idxs) < 3:
        return None
    # 按 y 中心聚成行（y 重叠 >= Y_OVERLAP_MIN）
    rows: list[list[int]] = []
    for i in sorted(idxs, key=lambda k: (rects[k][1], rects[k][0])):
        placed = False
        for row in rows:
            if _y_overlap_ratio(rects[row[0]], rects[i]) >= Y_OVERLAP_MIN:
                row.append(i)
                placed = True
                break
        if not placed:
            rows.append([i])
    # 找最下方的一行，若该行有 2..4 张横向图，且上面还有其它图，则判为「上方题干图 + 下方选项图」
    rows.sort(key=lambda row: min(rects[k][1] for k in row))
    bottom_row = rows[-1]
    if 2 <= len(bottom_row) <= 4 and len(rows) >= 2:
        bottom_sorted = sorted(bottom_row, key=lambda k: (rects[k][0], rects[k][1]))
        top_figs = [k for row in rows[:-1] for k in row]
        return bottom_sorted, top_figs
    return None


def _plan_blank_option_figures(
    figures: list[dict[str, Any]],
    items: list[dict[str, Any]],
    option_labels: list[dict[str, Any]] | None = None,
    page_cuts: dict[int, float | None] | None = None,
    block_counts: list[int] | None = None,
) -> dict[int, dict[str, Any]]:
    """P2 · 「无字选项图」预判：图序号 → 判定结果。

    ★★ 为什么要单独一档、还要**优先于图注**（2026-11-02）：
      批次 2451 的第 15/19 题，四个选项全是图、选项文字一个字都没有，
      字母 A–D 印在每张小图的下方 —— 但 OCR **没把字母识成文字行**
      （页行表里这两题区间内 A/B/C/D 行数为 0）。
      于是：
        · `_option_band_owner` 靠字母定义区间 → 没有字母 → 这题根本不进
          `by_item` → 第 2 档永不命中；
        · 图掉到空间兜底 `_spatial_item` → 挂到「上方最近的题」（题干），
          而且它**根本不知道**这题是选择题、选项全空。
      而「选择题 + 选项全无文字 + 图在题干之后」是极强的反向证据：
      有选项却没有任何选项文字，只可能是「图就是选项」。

    ★ 为什么不复用 `_option_band_owner` 的区间：
      那个区间由字母行定义，恰恰是本类题目**没有**的东西（见上）。
      这里改用题目自身的 y 区间 `[y0, y1)`，其中 y1 已经是
      「下一题 y0 - 0.1」（见 `_item_y_range`），不需要字母。

    ★ 三种形态分开给结论，**不许硬凑四个**：
      · ≥2 张且横向排列 → 按 x 顺序配 A/B/C…，一律 `needs_review`
        （没有字母证据，位置是推断的）；
      · 单张宽幅（宽/高 ≥ `MONTAGE_ASPECT_MIN`）→ `OPTIONS` + 标
        `montage_candidate`，让老师一键拆分（2451 的实际形态）；
      · 多张但上下堆叠 → 不给字母，`OPTIONS` + 待确认。
    """
    blank_items = [it for it in items if _options_blank_choice(it)]
    if not blank_items:
        return {}

    # ★★ 有字母行时**不启用这一档**（2026-11-02 回归修）：
    #   字母是卷面上印出来的证据，`_option_band_owner` 能用它精确判到
    #   「第几题的哪个选项」；本档只有「图在题干之后」这一条弱证据。
    #   两者同时可用时必须让字母赢 —— 否则本档会把本来配对正确的
    #   选项图覆盖成「按 x 顺序猜的 A/B/C/D」，等于用一个更差的判据
    #   替换了更好的判据，而且都标着 0.9 的置信度。
    #   ★ 实测代价：不打这个补丁，`verify_ingest_figure_direction`
    #     的 A/B 字母用例全红（7 项）。
    labels = option_labels or []
    owned: set[int] = set()
    if labels:
        for lb in labels:
            owner = _label_owner(lb, items)
            if owner is not None:
                owned.add(int(owner["index"]))

    per_item: dict[int, list[int]] = {}
    owner_of: dict[int, dict[str, Any]] = {}
    cuts = page_cuts or {}
    for i, fig in enumerate(figures):
        page = int(fig.get("page") or 1)
        r = _rect(fig)
        # ★ L0：跨栏的图不许落到邻栏的题上（2688 第 2 题吞掉第 7 题两张图）
        fig_col = _col_of(r, cuts.get(page))
        for it in blank_items:
            if int(it.get("page") or 1) != page:
                continue
            if not _same_col(it, fig_col):
                continue
            y0, y1 = _item_y_range(it)
            # 图的**顶边**落在本题区间内。不用中心：选项图往往贴在
            # 题干下方，中心容易越过下一题边界。
            if y0 - Y_TOLERANCE <= r[1] < y1 + RANGE_BOTTOM_TOL:
                per_item.setdefault(int(it["index"]), []).append(i)
                owner_of[i] = it
                break

    counts = block_counts or []

    def _blk(i: int) -> int:
        return int(counts[i]) if i < len(counts) else 0

    # ★★ 字母证据与本档的**分工**（2026-11-02 · 2688 第 30 题）：
    #   题里有字母行时，本档本来整题让位（见上面「有字母行时不启用」）。
    #   但那条例外只对「一张图 = 一个选项」成立。**可切拼图**是
    #   「一张图 = 四个选项」，字母证据在这种题上只能给出**一个**字母
    #   （第 30 题：四块拼图 + 上方 A/B/C/D 四个字母 → 按最近距离挑中 C）。
    #   所以：**题里有可切拼图时不再让位**，交给下面的「可切」分支
    #   判成 OPTIONS；没有可切拼图的题照旧让位，一字不改。
    if owned:
        per_item = {
            idx: idxs for idx, idxs in per_item.items()
            if idx not in owned
            or any(_blk(i) >= 2 or _is_wide_montage(figures[i]) for i in idxs)
        }
    if not per_item:
        return {}

    plan: dict[int, dict[str, Any]] = {}
    for _item_index, idxs in per_item.items():
        it = owner_of[idxs[0]]
        rects = {i: _rect(figures[i]) for i in idxs}
        by_x = sorted(idxs, key=lambda i: (rects[i][0], rects[i][1]))

        # ★★ L5（2026-11-02）：「可切」证据优先于宽高比。
        #   `block_counts[i]` 是这张图按空白带切出来的块数（见
        #   `pages.split_blocks`）。≥2 块说明**画面上真的能切成几个图**，
        #   比「宽高比 > 2」这种间接指标可靠得多：
        #   2688 第 5 题的拼图宽高比 3.4，而第 1 题那张三视图也是 1.4 的
        #   复合图 —— 只靠比例区分不了「四个选项图」与「一张多视图」。
        montages = [i for i in by_x if _blk(i) >= 2]
        singles = [i for i in by_x if _blk(i) < 2]

        # ① 一道题里既有「可切拼图」又有「单张图」→ 拼图承担选项，其余是题干图
        if len(montages) == 1 and singles:
            i = montages[0]
            plan[i] = {
                "item": it,
                "attach": "OPTIONS",
                "reason": (
                    "选择题且选项全无文字；这张图可沿空白带切成 %d 块，"
                    "同题另有 %d 张单图 → 它才是选项图，另一张归题干"
                    % (_blk(i), len(singles))),
                "montage": True,
                "confidence": 0.90,
                "needs_review": True,
            }
            for j in singles:
                plan[j] = {
                    "item": it,
                    "attach": "STEM",
                    "reason": (
                        "选择题且选项全无文字；同题已有可切拼图承担选项图，"
                        "这张不可切，判为题干图"),
                    "montage": False,
                    "confidence": 0.80,
                    "needs_review": True,
                }
            continue

        horizontal = len(by_x) >= 2 and all(
            _y_overlap_ratio(rects[a], rects[b]) >= Y_OVERLAP_MIN
            for a, b in zip(by_x, by_x[1:])
        )
        # ② 全部可切（多张拼图）：各自 OPTIONS，但不按顺序编字母 ——
        #    「哪一张是 A」在没有字母证据时不可知。
        if len(montages) >= 2 and not singles:
            for i in montages:
                plan[i] = {
                    "item": it,
                    "attach": "OPTIONS",
                    "reason": (
                        "选择题且选项全无文字，%d 张图都可切成多块 —— "
                        "请确认哪张对应哪些选项" % len(montages)),
                    "montage": True,
                    "confidence": 0.70,
                    "needs_review": True,
                    # ★ 2026-11-06：一题里**多于一张**可切拼图时，
                    #   「哪张是 A–D」无从判断，自动拆分必须整体让位
                    #   （否则两张各拆 4 块，同一题出现两份 OPTION_A~D，
                    #   入库后一个挂载点两个 seq，组卷随机挑一张）。
                    #   消费方：`pipeline._maybe_auto_split` 一进门就判它。
                    "option_group_size": len(montages),
                }
            continue

        if horizontal:
            for k, i in enumerate(by_x):
                letter = "ABCDEFGH"[k] if k < 8 else "A"
                plan[i] = {
                    "item": it,
                    "attach": option_attach_point(letter),
                    "reason": (
                        "选择题且选项全无文字，%d 张图横向排列 → 按顺序判为"
                        "选项图（无字母证据，请核对）" % len(by_x)),
                    "montage": False,
                    "confidence": 0.90,
                    "needs_review": True,
                }
            continue

        # 题干图在上方 + 下方 2..4 张横向排列选项图（如机械制图识图选择题）
        row_split = _find_horizontal_option_row(by_x, rects)
        if row_split is not None:
            opt_row, stem_figs = row_split
            for k, i in enumerate(opt_row):
                letter = "ABCDEFGH"[k] if k < 8 else "A"
                plan[i] = {
                    "item": it,
                    "attach": option_attach_point(letter),
                    "reason": (
                        "选择题且选项全无文字，下方 %d 张图横向排列 → 按顺序判为选项图"
                        % len(opt_row)),
                    "montage": False,
                    "confidence": 0.88,
                    "needs_review": True,
                }
            for j in stem_figs:
                plan[j] = {
                    "item": it,
                    "attach": "STEM",
                    "reason": "位于横向选项图组上方，判为题干图",
                    "montage": False,
                    "confidence": 0.85,
                    "needs_review": True,
                }
            continue

        if len(by_x) == 1:
            r = rects[by_x[0]]
            w = max(1.0, r[2] - r[0])
            h = max(1.0, r[3] - r[1])
            if w / h >= MONTAGE_ASPECT_MIN:
                plan[by_x[0]] = {
                    "item": it,
                    "attach": "OPTIONS",
                    "reason": (
                        "选择题且选项全无文字，这张图宽高比 %.1f:1 —— "
                        "应是几个选项图拼在一起，可一键拆分" % (w / h)),
                    "montage": True,
                    "confidence": 0.88,
                    "needs_review": True,
                }
            continue

        # 多张但不是横向（上下堆叠）：给 OPTIONS，但不许按顺序编字母。
        for i in by_x:
            plan[i] = {
                "item": it,
                "attach": "OPTIONS",
                "reason": (
                    "选择题且选项全无文字，但 %d 张图不是横向排列，"
                    "请确认各图归属" % len(by_x)),
                "montage": False,
                "confidence": 0.70,
                "needs_review": True,
            }
    return plan


def _label_owner(
    label: dict[str, Any], items: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """字母标注属于哪道题。

    ★★ 必须**先按 y 区间**判，不能只看抽取行号：
      PDF 的文字块顺序不等于阅读顺序（后插入的 A/B/C/D 往往被排到
      所有题干之后），按行号会把第 15 题的选项字母判给第 18 题。
      行号只在没有坐标（Word OCR）时兜底。
    """
    page = label.get("page")
    lab_rect = _rect(label)
    lab_y = (lab_rect[1] + lab_rect[3]) / 2.0
    # ★ 字母自己的栏（由 `bind_figures` 按页切线填）。跨栏的字母不可能
    #   属于这一栏的题 —— 2688 第 2 页左栏的 A/B 行曾经被算成右栏第 7 题的。
    lab_col = label.get("col")

    by_y: list[tuple[float, dict[str, Any]]] = []
    for it in items:
        if it.get("page") != page:
            continue
        if lab_col is not None and it.get("col") is not None \
                and it.get("col") != lab_col:
            continue
        y0, y1 = _item_y_range(it)
        # ★ 用 `LABEL_Y_TOL` 而不是 `Y_TOLERANCE`：字母在题干之后，
        #   不能用「图片可以略高于题号行」那条容差。
        if y0 - LABEL_Y_TOL <= lab_y <= y1 + LABEL_Y_TOL:
            by_y.append((y0, it))
    if by_y:
        # ★ 优先「区间真正包含它」的题，其次才是容差带里的题。
        #   2688 第 6/7 题：字母行 y=410 落在第 7 题的区间上沿，
        #   却是第 6 题选项的排头 —— 按「包含优先」判给第 6 题。
        inside = [pair for pair in by_y
                  if _item_y_range(pair[1])[0] <= lab_y
                  <= _item_y_range(pair[1])[1]]
        pool = inside or by_y
        return max(pool, key=lambda pair: pair[0])[1]

    line = label.get("line_index")
    if line is None:
        return None
    for it in items:
        if it.get("page") != page:
            continue
        start = it.get("line_start", -1)
        end = it.get("line_end", -1)
        if start is not None and end is not None and start <= line <= end:
            return it
    return None


def resolve_caption_item(
    caption: dict[str, Any], items: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """图注题号 → 题目。

    ★ 题号可能跨大题从 1 重排（`printed_seq` 重复），所以：
      先按「同页 + 题号相同」筛；同页仍有多个时，取**图注上方最近**的那个。
      同页没有才退到全篇唯一匹配。
    """
    seq = caption.get("seq")
    page = caption.get("page")
    if seq is None:
        return None
    same_page = [
        it for it in items
        if it.get("printed_seq") == seq and it.get("page") == page
    ]
    candidates = same_page or [
        it for it in items if it.get("printed_seq") == seq
    ]
    if not candidates:
        return None
    cap_y = _rect(caption)[1]
    above = []
    for it in candidates:
        y0, _y1 = _item_y_range(it)
        if y0 <= cap_y + 2:
            above.append((y0, it))
    if above:
        return max(above, key=lambda pair: pair[0])[1]
    return min(candidates,
               key=lambda it: abs(_item_y_range(it)[0] - cap_y))


def resolve_caption_item_far(
    caption: dict[str, Any], items: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """图注题号在本页找不到时，去**全篇**找**唯一**匹配（跨页图）。

    ★★ 为什么需要（2026-11-02 · 2688 第 19 题）：
      卷面把「第 19 题图」印在**上一页**的页脚（与「第 17 题图」并排，
      两行图注都 y=595），而第 19 题的题干在下一页。
      `resolve_caption_item` 按「同页 + 同题号」筛 → 同页没有第 19 题
      → 返回 `None` → 图注被丢掉，这张图掉进「字母最近」判据，
      挂到了**第 17 题的 C 选项**上（用户原话：「第 19 题的图跑到第 17 题」）。

    ★ 只认**唯一**匹配：题号会跨大题重排（判断题又从 1 开始），
      全篇有两个 `printed_seq=19` 时宁可返回 `None` 交给空间兜底，
      也不能随手挑一个 —— 挑错就是「A 题的图挂到 B 题」，而且照样 0.98 置信度。
    """
    seq = caption.get("seq")
    if seq is None:
        return None
    hits = [it for it in items if it.get("printed_seq") == seq]
    if len(hits) != 1:
        return None
    return hits[0]


def _shared_span_items(
    caption: dict[str, Any], items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """图注是**题号区间**（「第 12-15 题图」）→ 区间内的题（含首尾）。

    ★★ 为什么按「(页, y) 区间」取而不是按 `printed_seq` 过滤：
      题号会跨大题重排（判断题又从 1 开始），按题号过滤会把**另一大题**
      同号题一起抓进来 —— 那是「图跑到别的题上」的典型形态，而且看着很合理。
      所以先定位首尾两道题（同一套 `resolve_caption_item` 判据），
      再取这两点**之间**的所有题：区间是卷面印的，中间不存在跳号。

    ★ 兜底：区间超过 12 道 → 返回空（「第1-99题图」这种解析错误，
      挂 99 道题比不挂更糟）。调用方据此保持「单题绑定」。
    """
    seq = caption.get("seq")
    end = caption.get("seq_end")
    if seq is None or end is None:
        return []
    if int(end) <= int(seq):
        return []
    head = resolve_caption_item(caption, items) or resolve_caption_item_far(
        caption, items)
    tail = (resolve_caption_item({**caption, "seq": int(end)}, items)
            or resolve_caption_item_far({**caption, "seq": int(end)}, items))
    if head is None or tail is None:
        return []

    def _key(it: dict[str, Any]) -> tuple[int, float]:
        return (int(it.get("page") or 1), _item_y_range(it)[0])

    lo, hi = _key(head), _key(tail)
    if hi < lo:
        lo, hi = hi, lo
    picked = [it for it in items if lo <= _key(it) <= hi]
    if len(picked) > 12:
        return []
    return picked


def _x_overlap_ratio(
    fig: tuple[float, float, float, float],
    label: tuple[float, float, float, float],
) -> float:
    """图与字母（所在选项行）的横向重叠比。

    ★ 字母单独一行（`A` 的 bbox 只有十几 pt 宽）时，重叠比几乎恒为 0，
      这条判据会把正确的配对全否掉。所以窄标签改用「字母中心落在
      图的 x 区间扩展 40pt 内」—— 那才是「这一列」的实际含义。
    """
    lw = max(label[2] - label[0], 1e-6)
    if lw < OPT_LABEL_NARROW:
        lcx = (label[0] + label[2]) / 2.0
        return 1.0 if (fig[0] - 40.0) <= lcx <= (fig[2] + 40.0) else 0.0
    overlap = max(0.0, min(fig[2], label[2]) - max(fig[0], label[0]))
    return overlap / lw


def _signed_hit(
    fig: tuple[float, float, float, float],
    label: tuple[float, float, float, float],
) -> dict[str, Any]:
    """图相对选项字母的**有符号**偏移 → 命中判定与打分。

    返回 `{"ok", "kind", "dx", "dy", "x_ratio", "score", "reason"}`。

    ★★ 为什么不能再用 `_rect_distance`（2026-11-02 · G2）：
      矩形最短距离**相交即为 0**，于是
        图在字母右上方 30pt  → 得分 0
        图在字母左下方 30pt  → 得分 0
      两者完全一样。判据里根本没有「方向」这个维度，
      而选项图的版式恰恰是靠方向区分的（字母在上、图在下；字母在左、图在右）。

    ★ 命中要三条同时成立：
      1. 方向：`dy <= -TOL`（图在上）或 `dx >= TOL`（图在右）
         → `PRIMARY`；反向（下/左）→ `SECONDARY`，置信度降一档；
      2. 距离：`|dy| <= OPT_V_MAX` 且 `|dx| <= OPT_H_MAX`（分开设）；
      3. 横向重叠：图与字母所在选项行的 x 区间重叠比 `>= OPT_X_OVERLAP`。
    """
    fx0, fy0, fx1, fy1 = fig
    lx0, ly0, lx1, ly1 = label
    fcx, fcy = (fx0 + fx1) / 2.0, (fy0 + fy1) / 2.0
    lcx, lcy = (lx0 + lx1) / 2.0, (ly0 + ly1) / 2.0
    dx = fcx - lcx
    dy = fcy - lcy
    x_ratio = _x_overlap_ratio(fig, label)
    base = {
        "dx": round(dx, 1), "dy": round(dy, 1),
        "x_ratio": round(x_ratio, 2),
    }
    if x_ratio < OPT_X_OVERLAP:
        return {**base, "ok": False, "kind": "", "score": 0.0,
                "reason": f"横向不重叠（{x_ratio:.2f}）"}
    if abs(dy) > OPT_V_MAX or abs(dx) > OPT_H_MAX:
        return {**base, "ok": False, "kind": "", "score": 0.0,
                "reason": f"距离超限（dy={dy:.0f} dx={dx:.0f}）"}
    above = dy <= -OPT_DIR_TOL
    right = dx >= OPT_DIR_TOL
    below = dy >= OPT_DIR_TOL
    left = dx <= -OPT_DIR_TOL
    if not (above or right or below or left):
        return {**base, "ok": False, "kind": "", "score": 0.0,
                "reason": "与字母几乎重合，方向不明"}
    dist = math.hypot(dx, dy)
    # ★ 方向按**主轴**判，不是「两条轴各自算」：
    #   图在字母正下方 40pt、同时偏右 10pt 时，「dx >= TOL」也会成立，
    #   若按「任一命中即主方向」就会把「正下方」判成主方向 —— 而判据 ②
    #   要求「图在字母正下方」看得出是次优方向。谁占主导看谁绝对值大。
    vertical = abs(dy) > abs(dx)
    primary = (dy <= -OPT_DIR_TOL) if vertical else (dx >= OPT_DIR_TOL)
    if primary:
        return {**base, "ok": True, "kind": "PRIMARY", "score": dist,
                "reason": "图在字母上方/右侧（主方向）"}
    return {**base, "ok": True, "kind": "SECONDARY",
            "score": dist + OPT_SECONDARY_PENALTY,
            "reason": "图在字母下方/左侧（次优方向）"}


def _option_label_candidates(
    fig_rect: tuple[float, float, float, float],
    page: int,
    items: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """所有候选字母，按「方向优先级 + 距离」排序（只保留命中的）。"""
    out: list[dict[str, Any]] = []
    for lb in labels:
        if lb.get("page") != page:
            continue
        owner = _label_owner(lb, items)
        if owner is None:
            continue
        # ★ 判据 7（区间边界）：图必须落在本题题干起点与**下一题题干起点**
        #   之间。只看「图上方最近的图注/字母」正是「下一题的图被吸上来」
        #   的根因。`_item_y_range` 的 y1 就是「下一题 y0 - 0.1」。
        #   ★ 底部容差只给 1pt：题目区间下边界是「下一题起点」，
        #     在这里放宽 14pt 等于把下一题的第一张图算进本题（判据 ③）。
        y0, y1 = _item_y_range(owner)
        fig_top = fig_rect[1]
        if not (y0 - Y_TOLERANCE <= fig_top <= y1 + RANGE_BOTTOM_TOL):
            continue
        hit = _signed_hit(fig_rect, _rect(lb))
        if not hit["ok"]:
            continue
        out.append({"label": lb, "owner": owner, **hit})
    out.sort(key=lambda c: (0 if c["kind"] == "PRIMARY" else 1, c["score"]))
    return out


def _closest_label(
    fig_rect: tuple[float, float, float, float],
    page: int,
    labels: list[dict[str, Any]],
    items: list[dict[str, Any]],
    *,
    max_dist: float,
) -> dict[str, Any] | None:
    """离图片**最近**的选项字母，不限题目区间。

    ★★ 用途只有一个：**图注已经定好宿主**时，决定这张图挂哪个选项。
      这时图可能印在题目上方（`第2题` 图注在图下方），它旁边的字母
      落在**上一题**的 y 区间里 —— 用区间去筛会把这类图全挂回题干，
      而它明明标着 B（`verify_ingest_import.py` 的 I8 用例）。
    ★ 绝不用它决定宿主：不限区间的「最近字母」正是把下一题的选项图
      吸到上一题的根因。
    """
    best: tuple[float, dict[str, Any]] | None = None
    for lb in labels:
        if lb.get("page") != page:
            continue
        if _label_owner(lb, items) is None:
            continue
        d = _rect_distance(fig_rect, _rect(lb))
        if d > max_dist:
            continue
        if best is None or d < best[0]:
            best = (d, lb)
    return best[1] if best else None


def _nearest_option_label(
    fig_rect: tuple[float, float, float, float],
    page: int,
    items: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]] | None:
    """找图片旁最匹配的选项字母，并确认它属于某道题。

    返回 `(字母, 所属题, 命中详情, 全部候选)`；一个都不命中返回 None。

    ★★ 必须返回「字母 + 它所属的题」：只拿字母不拿题，就会把
      第 15 题选项图的 A/B/C/D 挂到第 18 题（实测缺陷）。
    ★ 候选全量返回，写进 `bindings[].debug`，界面能点「为什么挂在这」。
    """
    cands = _option_label_candidates(fig_rect, page, items, labels)
    if not cands:
        return None
    best = cands[0]
    return best["label"], best["owner"], best, cands


def _option_band_owner(
    fig_rect: tuple[float, float, float, float],
    page: int,
    items: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> tuple[dict[str, Any], str | None] | None:
    """「这张图是否落在某道题的**选项区域**里」→ `(所属题, 最近的选项字母)`。

    ★★ 为什么要单独一档（C3 · 2026-11-01）：
      修前只有「字母近距离（≤80pt）」与「y 区间包含」两条判据。
      而**选项图**的典型版式是
          A        B        C        D      ← 字母四列
         ┌──┐    ┌──┐    ┌──┐    ┌──┐
         │图│    │图│    │图│    │图│      ← 图在字母下面
         └──┘    └──┘    └──┘    └──┘
      字母与图之间常超过 80pt（图大、字号小），于是「字母距离」判据失效；
      退到「y 区间包含」时，如果这张图跨了本题与下一题的边界，
      就会整组挂到**下一题**去（缺陷 6 的原型）。

      这一档用「选项区域的上下边界」而不是「单向距离」：
      区域 = 本题第一个选项字母的 y → 本题下边界（下一题题号行之前）。
      图落在里面就是本题的选项图，不管它离字母多远。

    ★ 落不进任何选项区域时返回 None，由调用方退回顺序兜底
      并保留低置信度（`SEQUENCE` 0.60 → 界面标「待确认」）。
    """
    by_item: dict[int, list[dict[str, Any]]] = {}
    for lb in labels:
        if lb.get("page") != page:
            continue
        owner = _label_owner(lb, items)
        if owner is None:
            continue
        by_item.setdefault(int(owner["index"]), []).append(lb)

    fig_top, fig_bottom = fig_rect[1], fig_rect[3]
    best: tuple[float, dict[str, Any], str | None, str] | None = None
    for idx, lbs in by_item.items():
        owner = next(it for it in items if int(it["index"]) == idx)
        y0, y1 = _item_y_range(owner)
        label_ys = [_rect(lb)[1] for lb in lbs]
        if not label_ys:
            continue
        band_top = min(label_ys) - Y_TOLERANCE
        # 上边界不能越过题号行太多，否则会把「上一题的最后一行」吞进来
        band_top = max(band_top, y0 - Y_TOLERANCE)
        # ★ 下边界同样不能放宽到「下一题的第一张图」（判据 ③）
        band_bottom = y1 + RANGE_BOTTOM_TOL

        # ★ 判据用**图片顶边**而不是中心：选项图的字母在图上/图旁，
        #   图片顶边才是「它属于哪一列」的锚点。
        #   用中心会让「图跨过下一题题号行」的那一类整组落到下一题（缺陷 6）。
        in_band = band_top <= fig_top <= band_bottom
        if not in_band:
            # 顶边略高于区域（常见于字母与图之间有图注行）时，
            # 用「垂直重叠超过图高一半」再给一次机会，仍然要求重叠发生在本题内。
            overlap = min(fig_bottom, band_bottom) - max(fig_top, band_top)
            in_band = overlap > 0 and overlap >= (fig_bottom - fig_top) * 0.5
        if not in_band:
            continue
        # 同一区间里取**方向 + 距离**最匹配的字母（字母可能属于本题的别的选项）。
        # ★ 2026-11-02（G2）：原来用 `_rect_distance`（相交即 0），
        #   图在字母右上和左下得分一样 —— 选项图经常就是这样错位的。
        scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
        for lb in lbs:
            h = _signed_hit(fig_rect, _rect(lb))
            key = h["score"] if h["ok"] else (
                _rect_distance(fig_rect, _rect(lb)) + 1e5)
            scored.append((key, lb, h))
        scored.sort(key=lambda t: t[0])
        key, nearest, hit = scored[0]
        label_text = str(nearest.get("text") or "").strip().upper()[:1] or None
        if best is None or key < best[0]:
            best = (key, owner, label_text, hit.get("kind") or "")
    if best is None:
        return None
    return best[1], best[2], best[3]


def _spatial_item(
    fig_rect: tuple[float, float, float, float],
    page: int,
    items: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """空间位置兜底：同行右侧 → y 区间包含 → 上方最近 → 本页第一题。"""
    same_page = [it for it in items if it.get("page") == page]
    if not same_page:
        return None
    same_page.sort(key=lambda it: _item_y_range(it)[0])

    fig_top, fig_bottom = fig_rect[1], fig_rect[3]
    fig_mid = _center_y(fig_rect)

    # ① 图片垂直中心落在题目 y 区间内：这一条覆盖「图在题目右侧」
    inside = [
        it for it in same_page
        if _item_y_range(it)[0] - Y_TOLERANCE <= fig_mid
        <= _item_y_range(it)[1] + Y_TOLERANCE
    ]
    if inside:
        # 多题区间重叠（题组）时取最近上方的题
        return max(inside, key=lambda it: _item_y_range(it)[0])

    # ② 图片在题目下方，但仍在「本题到下题之间」：取上方最近
    above = [
        it for it in same_page
        if _item_y_range(it)[0] <= fig_top + 2
    ]
    if above:
        return max(above, key=lambda it: _item_y_range(it)[0])

    # ③ 图片在整页第一题上方：归本页第一题
    return same_page[0]


def _material_host(
    fig_rect: tuple[float, float, float, float],
    page: int,
    items: list[dict[str, Any]],
    page_cuts: dict[int, float | None] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """表格/材料类图件的宿主：**它上方**最近的那道题。

    返回 `(题, 形态)`，形态 ∈ `INSIDE` / `PRECEDING` /
    `CROSS_COLUMN` / `CROSS_PAGE`。

    ★★ 为什么不能复用 `_spatial_item`（2026-11-02 · 2688 实测）：
      `_spatial_item` 的第 ③ 条是「图在整页第一题上方 → 归本页第一题」。
      附表 3 印在**第 9 页顶部**，而它服务的是**第 8 页底部**的第 35 题
      （题目原文是「查表计算可得」，表在下一页）。按第 ③ 条它会挂到
      第 9 页的第一题（第 36 题），而第 36 题是「识读轴承座零件图」，
      与这张螺纹公差表毫无关系 —— 且不报错。

    ★ 判据（全部是几何，不认题号）：
      ① 图顶落在某题的 y 区间内 → 这题；
      ② 同栏里图在某题**之后** → 取最后一题（`PRECEDING`）；
      ③ 图在本栏最上方（上方无题）→ 取**上一栏**的最后一题（`CROSS_COLUMN`）；
      ④ 已经是本页第一栏 → 取**上一页**最后一题（`CROSS_PAGE`）。
    """
    cuts = page_cuts or {}
    same_page = [it for it in items
                 if int(it.get("page") or 1) == page
                 and it.get("kind") != "group"
                 and it.get("y0") is not None]
    if not same_page:
        # 本页没有题 → 往前找最近的页（跨页续接）
        return _item_on_prev_page(page, items), "CROSS_PAGE"

    cut = cuts.get(page)
    fig_col = _col_of(fig_rect, cut)
    col_items = [it for it in same_page if _same_col(it, fig_col)]
    col_items.sort(key=lambda it: _item_y_range(it)[0])

    # ① 区间包含（图在题的垂直范围内，如题右侧的附表）
    fig_mid = _center_y(fig_rect)
    for it in col_items:
        y0, y1 = _item_y_range(it)
        if y0 - Y_TOLERANCE <= fig_mid <= y1 + Y_TOLERANCE:
            return it, "INSIDE"

    # ② 同栏内、图在该题之后
    above = [it for it in col_items if _item_y_range(it)[0] <= fig_rect[1] + 2]
    if above:
        return max(above, key=lambda it: _item_y_range(it)[0]), "PRECEDING"

    # ③ 图在本栏最上方 → 上一栏的最后一题
    if fig_col == 1:
        left = [it for it in same_page if _same_col(it, 0)]
        if left:
            return max(left, key=lambda it: _item_y_range(it)[0]), "CROSS_COLUMN"

    # ④ 本页第一栏 → 上一页最后一题
    prev = _item_on_prev_page(page, items)
    if prev is not None:
        return prev, "CROSS_PAGE"
    # 前面一题都没有（整卷第一页第一题上方的表）：归本栏第一题
    return (col_items[0] if col_items else same_page[0]), "INSIDE"


def _item_on_prev_page(page: int,
                       items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """`page` 之前最近一页的最后一题（按页号倒序找，不跳页猜）。"""
    pages = sorted({int(it.get("page") or 1) for it in items
                    if int(it.get("page") or 1) < page
                    and it.get("kind") != "group"
                    and it.get("y0") is not None}, reverse=True)
    for p in pages:
        rows = [it for it in items
                if int(it.get("page") or 1) == p
                and it.get("kind") != "group"
                and it.get("y0") is not None]
        if rows:
            return max(rows, key=lambda it: _item_y_range(it)[0])
    return None


def bind_figures(
    figures: list[dict[str, Any]],
    *,
    captions: list[dict[str, Any]] | None = None,
    option_labels: list[dict[str, Any]] | None = None,
    items: list[dict[str, Any]],
    page_heights: dict[int, float] | None = None,
    page_cuts: dict[int, float | None] | None = None,
    block_counts: list[int] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """把图绑到题。

    参数 `items` 每项至少要有：`index` / `page` / `y0` / `y1` /
    `line_start` / `line_end` / `printed_seq` / `kind` / `options`，
    以及 **`col`**（`0` 左栏 / `1` 右栏 / `None` 未分栏）。
    `page_cuts` 是每页的栏切线（`pipeline._page_column_cuts`），
    图只与**同栏**的题比较 —— 双栏/合印页上这是硬前提。

    返回 `(bindings, issues)`：
      `bindings[i]` = `{item_index, attach_point, method, confidence}`
      `issues` 是人能看懂的告警（例如「图片未归属」）。
    """
    captions = captions or []
    # ★★ 给每个字母补一个 `col`（页切线判定）。必须在这里做：
    #   `_label_owner()` 只拿到 `items` 与单个字母，它自己不知道页宽/切线；
    #   而「这个字母在哪一栏」是判宿主的前提（见 `LABEL_Y_TOL` 的注释）。
    #   用浅拷贝，不改调用方的 list。
    option_labels = [
        {**lb, "col": _col_of(_rect(lb), (page_cuts or {}).get(
            int(lb.get("page") or 1)))}
        for lb in (option_labels or [])
    ]
    page_heights = page_heights or {}
    page_cuts = page_cuts or {}
    block_counts = block_counts or []

    def _blk(i: int) -> int:
        """第 i 张图能沿空白带切成几块（0/1 = 不可切）。"""
        return int(block_counts[i]) if i < len(block_counts) else 0

    bindings: list[dict[str, Any]] = []
    issues: list[str] = []
    # ★★ 图注先做**一对一**分配：一张图注只属于离它最近的那张图。
    #
    #   不能「每张图各自找最近的图注」：第 13 题图注离第 15 题的
    #   四个选项图也很近（<140pt），四张选项图会全部被第 13 题抢走。
    #   先按「图注→图」贪心配对，配对过的图注不再参与其他图的判定。
    caption_of_image: dict[int, dict[str, Any]] = {}
    pairs: list[tuple[float, int, dict[str, Any]]] = []
    for cap in captions:
        cap_rect = _rect(cap)
        cap_page = int(cap.get("page") or 1)
        cap_col = _col_of(cap_rect, page_cuts.get(cap_page))
        for i, fig in enumerate(figures):
            if int(fig.get("page") or 1) != cap_page:
                continue
            # ★ L0：图注只配**同栏**的图。跨栏配对会把左栏的
            #   「第 2 题图」配到右栏那张尺寸更大的图上。
            fig_col = _col_of(_rect(fig), page_cuts.get(cap_page))
            if cap_col is not None and fig_col is not None \
                    and cap_col != fig_col:
                continue
            d = _rect_distance(cap_rect, _rect(fig))
            if d <= CAPTION_MAX_DIST:
                pairs.append((d, i, cap))
    pairs.sort(key=lambda p: p[0])
    used_caps: set[int] = set()
    for d, i, cap in pairs:
        if i in caption_of_image or id(cap) in used_caps:
            continue
        caption_of_image[i] = cap
        used_caps.add(id(cap))

    # 每张图先独立判宿主；选项图片的「字母」同时参与宿主判定。
    #: 字母占用表：`id(字母行) → [图序号]`。一个字母只能被一张图占用，
    #  第二张图抢同一字母时两张都标待确认 —— **不许顺序兜底静默分配**
    #  （顺序兜底会把「两张图都是这道题的」与「有一张是下一题的」
    #   弄成同一个结果，而界面上看不出区别）。
    # ★★ P2（2026-11-02）「无字选项图」预判，优先级**高于图注**。
    #   必须在这里整体预判而不是逐图判：横向图组要按「同题多图」
    #   一起看（y 重叠、x 顺序），逐图看不到彼此。
    blank_plan = _plan_blank_option_figures(
        figures, items, option_labels, page_cuts=page_cuts,
        block_counts=block_counts)

    claimed: dict[int, list[int]] = {}
    for i, fig in enumerate(figures):
        page = int(fig.get("page") or 1)
        fig_rect = _rect(fig)
        # ★★ L0 的落点（2026-11-02）：本图只在**同栏**的题里找宿主。
        #   2688 第 2 题（左栏 y441）与第 7 题（右栏 y409）几乎同一水平线，
        #   不加这一层，第 7 题的两张图会被第 2 题的 y 区间整段吞掉。
        fig_col = _col_of(fig_rect, page_cuts.get(page))
        items_here = [
            it for it in items
            if int(it.get("page") or 1) == page and _same_col(it, fig_col)
        ]
        host: dict[str, Any] | None = None
        attach = "STEM"
        method = M_SEQUENCE
        confidence = 0.60
        needs_review = False
        chosen_label: dict[str, Any] | None = None
        candidates_dbg: list[dict[str, Any]] = []
        reason = ""

        # ── 0a) 表格图（`kind="TABLE"`）：只挂题干/材料，不参与字母判据 ──
        #
        # ★★ 必须放在**所有**字母/选项判据之前（2026-11-02 · 2688 实测）：
        #   附表 1/2 正好是两张、第 35 题又是判断题（两个选项 A=正确/B=错误），
        #   末尾那条「图数 == 选项数 → 按阅读顺序配字母」于是把它们配成
        #   `OPTION_A` / `OPTION_B`。判据本身没错，错在**对象**：
        #   表格不是选项图。见 `M_TABLE` 的注释。
        if str(fig.get("kind") or "").upper() == "TABLE" and i not in blank_plan:
            host, how = _material_host(fig_rect, page, items, page_cuts)
            cross = how in ("CROSS_COLUMN", "CROSS_PAGE")
            if host is not None:
                # 跨栏/跨页续接：把「表在下一页、题在上一页末尾」说清楚，
                # 否则老师看到表挂在一道看起来无关的题上会以为判错了。
                attach = ("MATERIAL" if host.get("kind") == "group"
                          else "STEM")
                bindings.append({
                    "item_index": int(host["index"]),
                    "attach_point": attach,
                    "method": M_TABLE,
                    "confidence": 0.90 if not cross else 0.80,
                    "needs_review": cross,
                    "debug": {
                        "candidates": [],
                        "chosen": {"label": "", "method": M_TABLE,
                                   "attach_point": attach},
                        "reason": (
                            "附表附图 → %s（表格不是选项图，一律挂题干）"
                            % ("跨页/跨栏续接到上一题" if cross
                               else "本题上方的表")
                        ),
                        "overridden": None,
                        "cross_page": cross,
                        "montage_candidate": False,
                        "montage_blocks": 0,
                    },
                })
                continue
            # 找不到任何题（整卷第一页上方的表）：记一条未归属，不静默丢
            bindings.append({
                "item_index": None, "attach_point": "STEM",
                "method": M_TABLE, "confidence": 0.0,
                "needs_review": True,
                "debug": {"candidates": [], "chosen": None,
                          "reason": "附表前面没有任何题，无法归属"},
            })
            issues.append(f"FIGURE_{i + 1}_UNBOUND: 第 {page} 页的表格未归属")
            continue

        # ── 0) 无字选项图（P2 · 唯一能推翻图注的一档）──
        blank_hit = blank_plan.get(i)
        if blank_hit is not None:
            # 误伤边界①：图注**明确指向本题**时保留图注（印刷事实优先）。
            # 典型场景是「题干有图 + 选项也全是图」的四选一识图题，
            # 题干那张图本来就该是 STEM。
            cap0 = caption_of_image.get(i)
            if cap0 is not None:
                cap0_host = resolve_caption_item(cap0, items_here)
                if (cap0_host is not None
                        and int(cap0_host["index"])
                        == int(blank_hit["item"]["index"])):
                    blank_hit = None
        if blank_hit is not None:
            host = blank_hit["item"]
            attach = str(blank_hit["attach"])
            method = M_OPTION_EMPTY
            confidence = float(blank_hit["confidence"])
            needs_review = bool(blank_hit["needs_review"])
            reason = str(blank_hit["reason"])
            # ★ 推翻图注必须留痕：界面「为什么挂在这」要看得到原判。
            overridden = None
            cap0 = caption_of_image.get(i)
            if cap0 is not None:
                overridden = {
                    "method": M_CAPTION,
                    "caption": str(cap0.get("text") or ""),
                    "reason": "按无字选项图判定，不再按图注挂题干",
                }
                reason = (
                    "按无字选项图判定，覆盖图注「%s」"
                    % str(cap0.get("text") or "")
                )
            bindings.append({
                "item_index": int(host["index"]),
                "attach_point": attach,
                "method": method,
                "confidence": confidence,
                "needs_review": needs_review,
                "debug": {
                    "candidates": [],
                    "chosen": {"label": "", "method": method,
                               "attach_point": attach},
                    "reason": reason,
                    "overridden": overridden,
                    # 供前端显示「可一键拆分」：单张宽幅 = 几个选项图拼在一起
                    "montage_candidate": bool(blank_hit.get("montage")),
                    # ★ 可切块数（`pages.split_blocks` 的结果）：界面据此
                    #   显示「可切成 4 块」，「裁剪」按钮直接给建议。
                    "montage_blocks": _blk(i),
                    # ★ 本题里可切拼图的**张数**（0/1 = 唯一）。>1 时
                    #   `_maybe_auto_split` 不许自动拆 —— 判据见
                    #   `_plan_blank_option_figures` 的「多张拼图」分支。
                    "option_group_size": int(
                        blank_hit.get("option_group_size") or 0),
                },
            })
            continue

        # ── 1) 图注（最高优先级）──
        caption = caption_of_image.get(i)
        caption_host = False
        if caption is not None:
            host = resolve_caption_item(caption, items_here)
            if host is None:
                # ★ 跨页图注（2688 第 19 题）：图注在本页、题目在下一页。
                #   图注是**卷面印出来的**题号，比任何位置推断都硬；
                #   全篇唯一匹配时认它，不许让它掉进「字母最近」判据。
                host = resolve_caption_item_far(caption, items)
            if host is not None:
                caption_host = True
                method = M_CAPTION
                confidence = 0.98
                # 图注是卷面上**印出来的**题号，不是推断，不需要复检
                reason = "图注「%s」指明了题号" % (caption.get("text") or "")
                attach = (
                    "MATERIAL" if host.get("kind") == "group" else "STEM"
                )

        # ── 2) 选项区域（C3：按「本题选项区的上下边界」判，不靠单向距离）──
        if host is None:
            band_hit = _option_band_owner(
                fig_rect, page, items_here, option_labels)
            if band_hit is not None:
                band_owner, band_label, band_kind = band_hit
                host = band_owner
                method = M_OPTION_POS
                # 主方向 0.92；次优方向（图在字母下方/左侧）降一档并标待确认
                if band_kind == "SECONDARY":
                    confidence = 0.72
                    needs_review = True
                    reason = "图落在本题选项区，但位于字母下方/左侧（次优方向）"
                else:
                    confidence = 0.92
                    reason = "图落在本题的选项区域内"
                attach = option_attach_point(band_label) if band_label else "STEM"
                if band_label:
                    # band 选中的字母也要占位，防止另一张图再抢
                    for lb in option_labels:
                        if (lb.get("page") == page
                                and str(lb.get("text") or "").upper()[:1]
                                == str(band_label).upper()[:1]
                                and _label_owner(lb, items_here) is band_owner):
                            chosen_label = lb
                            break

        # ── 3) 选项字母（有符号方向判据；老判据在这里已经换掉）──
        near = _nearest_option_label(
            fig_rect, page, items_here, option_labels)
        if near is not None:
            label, owner, hit, cands = near
            candidates_dbg = [
                {
                    "label": str(c.get("label", {}).get("text") or ""),
                    "owner": int(c["owner"]["index"]),
                    "dx": c["dx"], "dy": c["dy"],
                    "kind": c["kind"],
                    "score": round(float(c["score"]), 1),
                }
                for c in cands[:6]
            ]
            sec = hit.get("kind") == "SECONDARY"
            if host is None:
                # 字母所属题就是宿主：这能把「第 15 题选项图」从
                # 空间上更近的第 18 题手里抢回来
                host = owner
                method = M_OPTION_POS
                confidence = 0.72 if sec else 0.90
                needs_review = sec
                reason = hit.get("reason") or ""
                attach = option_attach_point(label.get("text"))
                chosen_label = label
            elif owner is host or (
                caption_host
                and _rect_distance(fig_rect, _rect(label)) <= 30.0
            ):
                # 图注已定宿主 → 字母只决定挂到哪个选项。
                # ★ 字母的 y 可能落在上一题（图在题右侧、字母贴图），
                #   所以图注宿主 + 字母紧贴图片时以「贴图」为准（I8 用例）。
                attach = option_attach_point(label.get("text"))
                chosen_label = label
                if not reason:
                    reason = "图注定宿主，字母决定挂哪个选项"

        # ── 3b) 图注已定宿主、但图印在题目**上方**：字母不在本题区间内 ──
        #
        # ★ 这一类是 I8 的形态：图 (40,160)、图注「第2题」在 (176)，
        #   字母 B 在图的左侧 (176,104) —— 它落在**第 1 题**的 y 区间里。
        #   区间判据把这类候选全挡了，于是图注明明定了第 2 题，
        #   字母 B 却挂不上去。所以「挂哪个选项」这一步必须不限区间。
        if caption_host and attach == "STEM":
            close = _closest_label(
                fig_rect, page, option_labels, items_here, max_dist=30.0)
            if close is not None:
                attach = option_attach_point(close.get("text"))
                chosen_label = close
                reason = "图注定宿主，紧贴图片的字母决定挂哪个选项"

        # ── 4) 空间位置（前面的判据都没命中才走这里）──
        if host is None:
            host = _spatial_item(fig_rect, page, items_here)
            if host is not None:
                # ★ 判据 6：顺序/空间兜底**一律**待确认。
                #   这条兜底只是「离哪道题近」，没有任何版式证据。
                needs_review = True
                reason = reason or "按空间位置兜底（上方最近的题）"
                # ★★ R3（2026-11-02）：图离宿主题干很远 → 中间可能有一整段
                #   没被切成题（批次 2451 的「四、分析题」就是这样：整段被
                #   丢弃后，它的 4 张量具图被上一道填空题吸走）。
                #   ★ 只改说法、不改归属：把话说清楚，让老师知道该查哪里。
                #     「挂到上一题」这个结果本身没有更优的替代 —— 判不出宿主时
                #     硬换一道题只是换一个错法。
                gap = fig_rect[1] - _item_y_range(host)[0]
                if gap > SPATIAL_FAR_GAP:
                    reason = (
                        "按空间位置兜底：图在宿主下方 %.0fpt，"
                        "中间可能有一段落没切成题，请核对原件" % gap)

        if host is None:
            issues.append(f"FIGURE_{i + 1}_UNBOUND: 第 {page} 页的图未归属")
            bindings.append({
                "item_index": None, "attach_point": attach,
                "method": method, "confidence": 0.0,
                "needs_review": True,
                "debug": {"candidates": candidates_dbg, "chosen": None,
                          "reason": "没有可归属的题"},
            })
            continue

        # ── 3c) P3-L2 守卫：选项有文字 → 图不挂到**某个具体选项** ──
        #
        # ★★ 放在 last-mile（`attach` 已经定完、马上要 append）而不是
        #   塞进某一档里：这一条要拦的是「所有档」的共同盲点 ——
        #   第 2 档按「图落在选项区」判、第 3 档按「字母离图最近」判、
        #   第 3b 档按「图注定宿主 + 贴图字母」判，三者都会给出一个字母，
        #   而三者都不知道「这道题的选项是文字，图只能是题干图」。
        #   放进单档只堵一条路，另外两条照样漏（2688 实测：
        #   第 1/20/22/26 题走第 3 档、第 28/29 题走第 2 档、
        #   第 17 题走第 3b 档，逐个堵漏等于给每档写特例）。
        if attach.startswith("OPTION_") and _options_have_text(host):
            previous = attach
            attach = "STEM"
            confidence = min(float(confidence or 0.0), 0.85)
            # ★ 图注已经定了宿主的（`CAPTION` 0.98）保留它：这里改的只是
            #   「挂题干还是挂某个选项」，图注给出的**题号**仍是硬证据。
            if method != M_CAPTION:
                method = M_OPTION_TEXT
            # ★★ `needs_review` **不动**：这条判据用的是卷面印刷事实
            #   （选项里有字），不引入新的不确定性。守卫前就该确认的
            #   仍然确认；守卫前已定的（PRIMARY / CAPTION）不必因为
            #   「不挂 C 了」而变成待确认 —— 那会让 31 张图全亮黄点，
            #   「待确认」也就失去了筛选作用。
            reason = (
                "%s；但本题选项都是**文字**（%d 个），图不可能是某个选项的内容 "
                "→ 判为题干图（原判 %s）"
                % (reason or "按位置判到了选项区",
                   len(host.get("options") or []), previous)
            )
            chosen_label = None

        montage_override = False
        if (
            attach.startswith("OPTION_")
            and _options_blank_choice(host)
            and _is_wide_montage(fig)
        ):
            previous = attach
            attach = "OPTIONS"
            method = M_OPTION_EMPTY
            confidence = 0.88
            needs_review = True
            montage_override = True
            reason = (
                "%s；但该图宽高比超宽且选项无文字，不能只挂单个 %s → 改判为多选项拼图"
                % (reason or "按选项位置匹配", previous)
            )
            chosen_label = None

        if chosen_label is not None:
            claimed.setdefault(id(chosen_label), []).append(i)

        bindings.append({
            "item_index": int(host["index"]),
            "attach_point": attach,
            "method": method,
            "confidence": confidence,
            "needs_review": needs_review,
            "debug": {
                "candidates": candidates_dbg,
                "chosen": {
                    "label": str((chosen_label or {}).get("text") or ""),
                    "method": method,
                    "attach_point": attach,
                },
                **({"montage_candidate": True, "montage_blocks": _blk(i)} if montage_override else {}),
                "reason": reason,
            },
        })

    # ── 4) 一字母一图：第二张图抢同一字母 → 两张都待确认 ──
    for _lid, fig_ids in claimed.items():
        if len(fig_ids) < 2:
            continue
        for fi in fig_ids:
            b = bindings[fi]
            b["method"] = M_AMBIGUOUS
            b["needs_review"] = True
            b["debug"]["reason"] = (
                "同一个选项字母被 %d 张图争抢，请确认哪张属于它" % len(fig_ids))
            issues.append(
                f"FIGURE_{fi + 1}_AMBIGUOUS: 第 {figures[fi].get('page')} 页"
                f"有 {len(fig_ids)} 张图指向同一个选项字母")

    # ── 5) 选项图片成组推断（无字母时的兜底）──
    #
    # 一份题有 4 个选项、又恰好有 4 张图落在本题范围内 → 按阅读顺序
    # 挂 A/B/C/D。只在「图片数 == 选项数」时做，单张题干图不会误判。
    by_item: dict[int, list[int]] = {}
    for i, b in enumerate(bindings):
        if b.get("item_index") is not None:
            by_item.setdefault(int(b["item_index"]), []).append(i)
    for item in items:
        idxs = by_item.get(int(item["index"]), [])
        labels = [str(o.get("label") or "").upper()
                  for o in (item.get("options") or [])]
        # ★ 选项图没有文字选项行（字母印在图里/OCR 读不到）时：
        #   选择题恰好 4 张图 → 按 A–D；判断题 2 张 → A/B。
        if not labels:
            qtype = str(item.get("qtype") or "")
            if qtype in ("SINGLE_CHOICE", "MULTIPLE_CHOICE") \
                    and len(idxs) == 4:
                labels = ["A", "B", "C", "D"]
            elif qtype == "TRUE_FALSE" and len(idxs) == 2:
                labels = ["A", "B"]
        if len(idxs) < 2 or len(idxs) != len(labels):
            continue
        # 只有「全部仍挂题干」才推断，已被字母明确指派的不要覆盖
        #
        # ★★ 表格档也不许被这条覆盖（2026-11-02 · 2688 实测）：
        #   附表 1/2 正好两张，第 35 题是判断题（选项被
        #   `canonical_true_false_options` 补成 A=正确 / B=错误 两个），
        #   于是「图数 == 选项数」成立，两张公差表被配成 OPTION_A/B。
        #   `M_TABLE` 那一档已经给出了挂载点（题干），这里再改就是
        #   用一条更弱的判据（数数）覆盖一条更强的判据（图件类型）。
        if any(bindings[i].get("attach_point") != "STEM"
               or bindings[i].get("method") == M_TABLE for i in idxs):
            continue
        ordered = sorted(
            idxs,
            key=lambda i: (_rect(figures[i])[1], _rect(figures[i])[0]),
        )
        for label, i in zip(labels, ordered):
            bindings[i]["attach_point"] = option_attach_point(label)
            bindings[i]["method"] = M_OPTION_POS
            bindings[i]["confidence"] = max(
                float(bindings[i].get("confidence") or 0), 0.75)
            # ★ 按阅读顺序配字母也是**猜的**（没有字母证据）→ 待确认
            bindings[i]["needs_review"] = True
            bindings[i]["debug"]["reason"] = (
                "图数与选项数相等，按阅读顺序配字母（无字母证据）")

    # ── 6) 一图多配：图注写的是题号**区间**（「第 12-15 题图」）──
    #
    # ★ 放在所有归属判据之后、`return` 之前：它不改变「谁挂这张图」，
    #   只改变「挂给几道题」。放前面会被后面「按字母挂选项」的判据覆盖，
    #   表现是共用图变成某一道题的 OPTION_C。
    for _i, _b in enumerate(bindings):
        _cap = caption_of_image.get(_i)
        if _cap is None:
            continue
        _span = _shared_span_items(_cap, items)
        if len(_span) <= 1:
            continue
        _idxs = [int(it["index"]) for it in _span]
        if int(_b.get("item_index") or -1) not in _idxs:
            continue
        _b["shared_items"] = _idxs
        _dbg = _b.setdefault("debug", {})
        _dbg["shared_span"] = [int(_cap.get("seq") or 0),
                               int(_cap.get("seq_end") or 0)]
        _dbg["shared_text"] = str(_cap.get("text") or "")
        if str(_b.get("attach_point") or "").startswith("OPTION_"):
            # 共用图只能是题干图：选项图不会跨题共用（卷面也不会这么印）
            _b["attach_point"] = "STEM"
            (_dbg.get("chosen") or {})["attach_point"] = "STEM"
        _dbg["reason"] = (
            "%s；图注「%s」是题号区间，这张图由第 %d–%d 题共用"
            % (_dbg.get("reason") or "", _dbg["shared_text"],
               _dbg["shared_span"][0], _dbg["shared_span"][1]))

    return bindings, issues
