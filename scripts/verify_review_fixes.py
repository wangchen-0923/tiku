"""主观题阅卷四项修复的专项验证（2026-11-20）。

覆盖：
  F1 批改状态 BUG：有作答的客观题批完后不再卡在 PENDING_AUTO（测试1020 样本）；
     无作答的客观题不进待批分母；人工题分母不受影响。
  F2 自适应裁剪：墨迹检测剔除下划线、空行不扩；定向扩张只扩被触边；
     相邻行硬上限生效；不引入手写 OCR 依赖。

★ 连库自检：必须打印 host:port/name，避免漏 ZF_DB_PORT 连到默认 5432。
★ 活库样本只读；结构性判据用纯函数合成数据，不依赖历史数据定值。
"""
from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402

print("DB =", settings.DATABASES["default"]["HOST"],
      ":", settings.DATABASES["default"]["PORT"],
      "/", settings.DATABASES["default"]["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"[OK] {name}")
    else:
        failed.append(name)
        print(f"[FAIL] {name}  {detail}")


# ════════════════════════════════════════════════════════════
#  F2 自适应裁剪（纯函数 + 合成图，零活库依赖）
# ════════════════════════════════════════════════════════════
from PIL import Image, ImageDraw  # noqa: E402

from apps.omr.crops import (  # noqa: E402
    detect_ink_bbox, expand_fill_rect_by_ink, ink_search_box,
    neighbor_limits_for_fill, neighbor_limits_for_fill_y,
)

# 合成：下划线 + 三个越界字（字顶在 y=250，下划线 y=300）
img = Image.new("L", (600, 600), 255)
d = ImageDraw.Draw(img)
d.line([(20, 300), (580, 300)], fill=0, width=2)
d.rectangle([40, 250, 80, 298], fill=0)
d.rectangle([100, 260, 140, 298], fill=0)
d.rectangle([160, 255, 200, 298], fill=0)
ink = detect_ink_bbox(img, (20, 250, 580, 310))
check("F2.1 墨迹框排除下划线", ink is not None and ink[1] <= 252 and ink[3] < 305,
      str(ink))
img_blank = Image.new("L", (600, 600), 255)
ImageDraw.Draw(img_blank).line([(20, 300), (580, 300)], fill=0, width=2)
check("F2.2 仅下划线无字→不扩",
      detect_ink_bbox(img_blank, (20, 250, 580, 310)) is None)

rect = {"x_mm": 10.0, "y_mm": 20.0, "w_mm": 40.0, "h_mm": 8.0}
scale = 11.81
box = (int(10 * scale), int(20 * scale), int(50 * scale), int(28 * scale))
ink_top = (box[0] + 50, box[1] - 24, box[2] - 50, box[3] + 3)
r1, m1 = expand_fill_rect_by_ink(
    rect, ink_top, box=box, scale=scale, page_w_mm=210, page_h_mm=297)
check("F2.3 字顶越界→向上扩", r1["y_mm"] < rect["y_mm"] and "top" in m1["sides"],
      f"{r1} {m1}")
r2, m2 = expand_fill_rect_by_ink(
    rect, ink_top, box=box, scale=scale, page_w_mm=210, page_h_mm=297,
    top_limit_mm=19.0)
check("F2.4 相邻行上限生效", m2["clamped"] and r2["y_mm"] >= 19.0 - 0.01,
      f"{r2} {m2}")
r3, m3 = expand_fill_rect_by_ink(
    rect, None, box=box, scale=scale, page_w_mm=210, page_h_mm=297)
check("F2.5 无墨迹→原样返回", r3 == rect and not m3["expanded"])
lines = [{"y_mm": 12.0}, {"y_mm": 20.4}, {"y_mm": 28.8}]
u, lo = neighbor_limits_for_fill(lines, 1, rect)
check("F2.6 相邻行中线落在安全区",
      u is not None and lo is not None and 12.0 < u < 20.4 and 20.4 < lo < 28.8,
      f"u={u} lo={lo}")

# ★ 死区回归（2026-11-20 实测发现）：原实现只在裁切框内检测墨迹，
#   越框的字永远看不见，扩张恒不触发。这里断言检测窗确实扩到框外。
import math  # noqa: E402
img_out = Image.new("L", (600, 600), 255)
d2 = ImageDraw.Draw(img_out)
d2.line([(100, 300), (500, 300)], fill=0, width=2)   # 下划线
d2.rectangle([180, 268, 220, 299], fill=0)           # 字顶在 y=268
base_box = (150, 280, 450, 305)                       # 原裁切框顶=280
ink_inside = detect_ink_bbox(img_out, base_box)
check("F2.7 框内检测看不到越框字顶",
      ink_inside is None or ink_inside[1] >= 280, str(ink_inside))
search = ink_search_box(base_box, scale=1.0, page_w_mm=600,
                        page_h_mm=600, image_size=(600, 600))
ink_search = detect_ink_bbox(img_out, search)
check("F2.8 扩展检测窗能看见框外字顶",
      ink_search is not None and ink_search[1] < 280,
      f"box={base_box} search={search} ink={ink_search}")
# 跨 seq 物理相邻行：三个独立题占三行，中间题必须拿到上下限
page_ys = [216.09, 224.39, 232.69]
r_mid = {"x_mm": 30.76, "y_mm": 216.79, "w_mm": 25.17, "h_mm": 8.0}
pu, pl = neighbor_limits_for_fill_y(page_ys, 224.39, r_mid)
check("F2.9 跨seq物理相邻行上限生效",
      pu is not None and pl is not None and pu < r_mid["y_mm"] and pl > r_mid["y_mm"] + 8,
      f"upper={pu} lower={pl}")
# 独立首行（无上一行）不应被误判有上限
r_first = {"x_mm": 30.76, "y_mm": 208.49, "w_mm": 25.17, "h_mm": 8.0}
fu, fl = neighbor_limits_for_fill_y(page_ys, 216.09, r_first)
check("F2.10 首行无上邻行→上限留空", fu is None, f"upper={fu} lower={fl}")

# ════════════════════════════════════════════════════════════
#  F1 批改状态（只读活库样本：测试1020 = assignment 428）
# ════════════════════════════════════════════════════════════
from apps.grading.selectors import GradingSelector  # noqa: E402
from apps.assignment.models import Assignment  # noqa: E402

a = Assignment.objects.for_org(1).filter(pk=428).first()
if a is None or "测试1020" not in (a.title or ""):
    print("[SKIP] F1 测试1020(428) 不存在或标题不符，跳过活库判据")
else:
    roster = GradingSelector.roster(1, 428)
    # ★★ 样本从数据里自己找：**谁真的被自动批过**，就断言谁。
    #
    #   F1 的原判据写死了 608 / 620 两个学号，前提是「这份作业已经整份自动批过」。
    #   2026-11-20 复跑时这个前提已经不存在了：assignment 428 只剩 53 行
    #   （30 行 AUTO_GRADED 全在 625 一个人身上，23 行一人一条 MANUAL_ENTERED），
    #   608 / 620 名下各只有 1 条人工行、`scored_auto` 为 0。
    #   此时 `remaining_auto` 必然等于「作答的客观题数」（29），
    #   报红是**假红**——那不是「批完又卡住」，是「从没批过」。
    #
    #   ★ 为什么不用「有客观题评分行」当前提：行数会被**人工录分**污染。
    #     学生对填空题手工给分也落一行，题型属于 AUTO_GRADABLE_TYPES，
    #     于是 obj_rows>0 但其实是人工行，前提照样误判（实测就是这么翻车的）。
    #     **只有 `scored_auto` 是真信号**——它算的是「作答过的客观题里已出终态的分母」。
    #
    #   ★ 这样写不掩盖真回归：判据仍逐人严格（remaining_auto==0 且状态不卡），
    #     只是把「断言哪些人」交给数据决定；若真有学生批完还卡，他一定在
    #     `graded_rows` 里，照样报红。
    #   ★ 不 `check(True)` 顶替：样本不足时显式 SKIP 并写明原因，红/绿都不装。
    graded_rows = [i for i in roster["items"] if i["scored_auto"] > 0]
    if not graded_rows:
        print(
            "[SKIP] F1 样本前提不成立：assignment 428 没有任何学生"
            "（`scored_auto` > 0）被自动批改过 —— 无法复核"
            "「批完不再卡待自动批」，不作通过也不作假通过。"
            f" 当前 counts={roster['counts']}")
    else:
        for row in graded_rows:
            check(f"F1 学生{row['student_no']}客观题不再卡待自动批",
                  row["remaining_auto"] == 0
                  and row["grading_state"] != "PENDING_AUTO",
                  str({k: row[k] for k in
                       ("grading_state", "remaining_auto", "scored_auto")}))
        # 汇总口径：**批过的人**一分子都不该留在「待自动批」里。
        # 未批的学生天然 pending，不能算进来（那是「还没批」，不是「卡住」）。
        check("F1 批过的学生无一留在待自动批",
              all(r["grading_state"] != "PENDING_AUTO" for r in graded_rows),
              str(roster["counts"]))
        # 汇总口径只剩一个提示：整份还有多少「还没批」的学生。
        # ★ 刻意**不做断言**：这份活库样本只有 1 人批过，
        #   「pending_auto 归零」在它身上没有意义（写 `check(True)` 就是作假通过）。
        #   真正的「批完整份后归零」由 `verify_grading_services.py` 在
        #   自建作业上验证，那里是能控制前提的。
        if roster["counts"]["pending_auto"]:
            print(
                "  [INFO] 整份仍有 "
                f"{roster['counts']['pending_auto']} 名学生停在待自动批 ——"
                " 这是「还没批」，不是「批完卡住」，故不在本样本上断言")
    # 人工题分母不受影响：这道题的扫描填空题必须仍有「去处」。
    #
    # ★★ 2026-11-21 改口径（原来断言 `pending_manual > 0`，复跑报红）：
    #    实测该卷 `pending_manual=0` 而 `needs_review=19` —— 不是分母丢了，
    #    是扫描填空题被 AI 批改推到了「待复核」（AI 给了结论但不敢定稿）。
    #    `PENDING_MANUAL` 只是人工题的**初始**状态，一旦跑过 AI 就会离开它，
    #    所以「必须是 PENDING_MANUAL」这条断言会随着**别人点过按钮**变红，
    #    属于「活库数据进断言」的典型假红。
    #
    # ★ 真正要守的不变量是「人工题不能凭空消失」：该卷有人工题时，
    #   它们必须落在「待人工」或「待复核」二者之一 —— 两个都是 0 才说明
    #   分母被吞了（例如被错当成自动题判完）。
    manual_items = (
        roster.get("scan_manual_item_count", 0)
        + roster.get("subjective_item_count", 0))
    manual_states = (roster["counts"]["pending_manual"]
                     + roster["counts"]["needs_review"])
    if manual_items == 0:
        print(
            "[SKIP] F1 人工题分母判据不适用：该卷没有主观题/扫描填空题"
            f"（scan_manual={roster.get('scan_manual_item_count')}，"
            f"subjective={roster.get('subjective_item_count')}）")
    elif (roster["counts"]["pending_auto"]
          and not roster["counts"]["pending_manual"]
          and not roster["counts"]["needs_review"]):
        # ★★ 2026-11-23 复跑加的分支：整卷**还没开始批**（全班停在待自动批）。
        #
        #   这时「待人工 / 待复核 都是 0」是**必然的**，不是分母被吞 ——
        #   人工题要先经过「机器批客观题 → 学生进人工阶段」，才开始计数。
        #   这台机器上 428 的 24 名学生自 2026-10-20 扫描后一直没被机器判过
        #   （三批 `auto_grade` 的 graded 都是 0/1），于是 F1 永远红。
        #   ★ 判 SKIP 而不是 check(True)：前提不具备时要说清原因，
        #   不能让一条假绿替掉这个不变量。
        print(
            "[SKIP] F1 人工题分母判据前提不具备：整卷仍停在待自动批"
            f"（pending_auto={roster['counts']['pending_auto']}，"
            "还没有学生进入人工阶段）—— 待批完再跑这条")
    else:
        check("F1 人工题分母保留（有待人工或待复核的人）",
              manual_states > 0,
              f"人工题 {manual_items} 道，但待人工+待复核=0；"
              f"counts={roster['counts']}")

# ════════════════════════════════════════════════════════════
#  F3 看整体裁到大题区域（只读活库：副本 3277 填空题）
# ════════════════════════════════════════════════════════════
from apps.grading.selectors import review_students  # noqa: E402

clone = Assignment.objects.for_org(1).filter(pk=3277).first()
if clone is None or "副本" not in (clone.title or ""):
    print("[SKIP] F3 副本 3277 不存在，跳过看整体判据")
else:
    d = review_students(1, 3277, 4504, ensure_crops=False)  # seq31 填空题
    rows = d["items"]
    check("F3 大题标题正确",
          bool(rows) and rows[0].get("section_title") == "三、填空题",
          str(rows and rows[0].get("section_title")))
    with_sec = [r for r in rows if r.get("section_rect", {}).get("w_mm")]
    check("F3 每份都返回 section_rect", len(with_sec) == len(rows),
          f"{len(with_sec)}/{len(rows)}")
    # 关键：大题外接框宽度应远大于单题（填空题 10 小题同页横向排布）
    ratios = [r["section_rect"]["w_mm"] / max(r["rect"].get("w_mm") or 1, 1)
              for r in with_sec]
    check("F3 大题区域明显大于单题（≥2倍）",
          bool(ratios) and min(ratios) >= 2.0,
          f"min ratio={min(ratios) if ratios else 0:.2f}")
    # 高度也应覆盖多行填空（>单题行高）
    h_ratios = [r["section_rect"]["h_mm"] / max(r["rect"].get("h_mm") or 1, 1)
                for r in with_sec]
    check("F3 大题区域覆盖多行（高度>1.5倍）",
          bool(h_ratios) and max(h_ratios) > 1.5,
          f"max h ratio={max(h_ratios) if h_ratios else 0:.2f}")
    check("F3 单题 rect 未被破坏（兼容旧字段）",
          all(r.get("rect", {}).get("w_mm") for r in rows))
    # ★ 大题外框取自答题卡模板 section_box（并集扩张墨迹），不再被切边缘
    from apps.omr.models import SubjectiveCrop  # noqa: E402
    check("F3 大题框来源为模板+墨迹并集",
          all(r.get("section_rect_source") in ("template", "template+ink")
              for r in rows),
          str(Counter(r.get("section_rect_source") for r in rows)))
    covered = 0
    for r in rows:
        sec = r["section_rect"]
        cs = SubjectiveCrop.objects.filter(
            assignment_id=3277, student_id=r["student_id"],
            page_no=r.get("page_no") or 1)
        if not cs.exists():
            continue
        minx = min(c.rect_json.get("x_mm", 0) for c in cs)
        miny = min(c.rect_json.get("y_mm", 0) for c in cs)
        maxx = max(c.rect_json.get("x_mm", 0) + c.rect_json.get("w_mm", 0)
                   for c in cs)
        maxy = max(c.rect_json.get("y_mm", 0) + c.rect_json.get("h_mm", 0)
                   for c in cs)
        if (sec["x_mm"] <= minx + 0.01 and sec["y_mm"] <= miny + 0.01
                and sec["x_mm"] + sec["w_mm"] >= maxx - 0.01
                and sec["y_mm"] + sec["h_mm"] >= maxy - 0.01):
            covered += 1
    check("F3 大题框完整覆盖该生全部小题切图（含扩张墨迹）",
          covered == len(rows), f"{covered}/{len(rows)}")

# ════════════════════════════════════════════════════════════
#  F4 待复核单独计数（与库内 NEEDS_REVIEW 行数逐一核对）
#
#  ★ 为什么是「结构对账」而不是写死数字：
#    样本会变（重批/复核都会改状态），写死 2 份下次必红。
#    这里断言的是**口径一致**：选择器说几份，库里就该有几份。
# ════════════════════════════════════════════════════════════
from apps.common.constants import ScoreState  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.selectors import (  # noqa: E402
    review_item_progress,
    reviewable_students,
)

if clone is None or "副本" not in (clone.title or ""):
    print("[SKIP] F4 副本 3277 不存在，跳过待复核计数判据")
else:
    items4, overall4 = review_item_progress(1, 3277)
    check("F4 题进度返回 needs_review 字段",
          all("needs_review" in i for i in items4),
          str(list(items4[0].keys()) if items4 else "空"))
    check("F4 overall 也带 needs_review",
          "needs_review" in overall4, str(overall4))

    sids4 = list(
        reviewable_students(1, 3277).values_list("student_id", flat=True))
    mismatched = []
    for it in items4:
        db_n = (
            ScoreResult.objects.for_org(1)
            .filter(assignment_id=3277,
                    paper_item_id=it["paper_item_id"],
                    student_id__in=sids4,
                    state=ScoreState.NEEDS_REVIEW)
            .count()
        )
        if db_n != it["needs_review"]:
            mismatched.append(
                f"第{it['seq']}题 选择器={it['needs_review']} 库={db_n}")
    check("F4 每题的 needs_review 与库内行数一致",
          not mismatched, "；".join(mismatched[:6]))
    # ★ 关键语义：待复核**不再**被算进「未批」，也不虚增「已批」
    bad_pending = [
        i["seq"] for i in items4
        if i["pending"] != max(
            0, i["total_students"] - i["graded"] - i["needs_review"])
    ]
    check("F4 pending 不再吞掉待复核（graded+needs_review+pending = 总数）",
          not bad_pending, str(bad_pending))


print(f"\n合计：{passed} 通过 / {len(failed)} 失败")
if failed:
    print("失败项：", "、".join(failed))
    sys.exit(1)
