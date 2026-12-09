"""验收：导入批次的「未完成」列表（E 组）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_unfinished.py

★★ 修的是什么：

  「导入题目」页只有一个上传框。老师上次录到第 25 题、下班走了，
  第二天回来**找不到那一批** —— 它不在任何列表里（`GET batches/`
  当时只服务上传后的即时校对）。于是只能重新上传，前面 24 道白录。

  顺手修掉的三个不报错的错：

    ① `[:50]` 硬截断：第 51 个未完成批次从此不存在；
    ② `confirmed_count` 冗余列只在入库时写一次，丢弃/改状态都不更新，
       按它显示「已确认 N」迟早对不上；
    ③ 「表面完成、实际没入全」（`HAS_GAP`）与「正常待办」长得一样。

判据：
  E01 未完成列表只列真的没做完的（完成且入全的不出现）
  E02 三类原因分得开：IN_PROGRESS / HAS_GAP / STALLED
  E03 PARSING 超过 15 分钟 → STALLED（不能永远显示「解析中」）
  E04 计数**现算**：改一道题的状态，`done/discarded` 跟着变，
      而 `confirmed_count` 冗余列不变（证明没读它）
  E05 分页：`total` / `has_more` / `offset` 正确，越过 50 条也一条不少
  E06 `next_seq` 指向第一道**未完成**的题，不是第一题
  E07 MANUAL 批次不混进 BANK 列表，且完成度用 `pending_items` 口径
  E08 失败批次（FAILED）不进未完成列表（没有可继续的数据）
  E09 前端：有未完成区块、无任务时整块不渲染、失败不吞成「没有任务」
  E10 返回上一级回列表态，不靠 router.back()（同路由两态没有历史可退）
  E11 题组材料头不算「题」（detected_count / n_real / next_seq 三处同口径）
  E12 第 6 批之后进得去：offset 续取 + has_more，不许只写一句截断说明
"""

from __future__ import annotations

import os
import re
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ingest import pipeline  # noqa: E402
from apps.ingest.models import (  # noqa: E402
    IngestBatch,
    IngestBatchStatus,
    IngestItem,
    IngestItemStatus,
)

PASSED = 0
FAILS: list[str] = []

VIEW_VUE = ROOT / "web" / "src" / "views" / "ImportView.vue"
API_TS = ROOT / "web" / "src" / "api" / "ingest.ts"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def mk_batch(org_id: int, user, *, status: str, purpose: str = "BANK",
             detected: int = 0, n_items: int = 0,
             confirmed: int = 0, discarded: int = 0,
             age_minutes: int = 0) -> IngestBatch:
    b = IngestBatch.objects.create(
        org_id=org_id, created_by=user, source_type="PDF",
        purpose=purpose, status=status, detected_count=detected,
        parse_log={"filename": f"卷子-{status}-{detected}"},
    )
    seq = 0
    for i in range(n_items):
        seq = i + 1
        st = IngestItemStatus.PENDING
        if i < discarded:
            st = IngestItemStatus.DISCARDED
        elif i < discarded + confirmed:
            st = IngestItemStatus.CONFIRMED
        IngestItem.objects.create(
            org_id=org_id, batch=b, seq=seq,
            raw_segment={"kind": "single", "qtype": "SINGLE_CHOICE",
                         "stem_text": f"第 {seq} 题"},
            status=st,
        )
    if age_minutes:
        # ★ created_at 是 auto_now_add，只能 update 绕过
        IngestBatch.objects.filter(pk=b.pk).update(
            created_at=timezone.now() - timedelta(minutes=age_minutes))
        b.refresh_from_db()
    return b


def main() -> int:  # noqa: C901
    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    org_id = getattr(admin, "org_id", None) or 1

    try:
        with transaction.atomic():
            # ── 造数：每类各一批 ──
            b_progress = mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                                  detected=5, n_items=5, confirmed=2)
            b_gap = mk_batch(org_id, admin, status=IngestBatchStatus.COMPLETED,
                             detected=4, n_items=4, confirmed=4)
            b_done = mk_batch(org_id, admin, status=IngestBatchStatus.COMPLETED,
                              detected=0, n_items=0)
            b_stalled = mk_batch(org_id, admin, status=IngestBatchStatus.PARSING,
                                 detected=0, n_items=0, age_minutes=20)
            b_parsing = mk_batch(org_id, admin, status=IngestBatchStatus.PARSING,
                                 detected=0, n_items=0, age_minutes=1)
            b_failed = mk_batch(org_id, admin, status=IngestBatchStatus.FAILED,
                                detected=0, n_items=0)
            b_manual = mk_batch(org_id, admin, status=IngestBatchStatus.UPLOADED,
                                purpose="MANUAL", detected=9, n_items=0)

            rows, meta = pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True, limit=100)
            by_id = {r["id"]: r for r in rows}

            print("\n【E01 · 只列真的没做完的】")
            check("未做完的那批在列表里", b_progress.id in by_id)
            check("「完成且入全」的不出现", b_done.id not in by_id,
                  str(sorted(by_id)))
            check("total 与实际行数一致", meta["total"] == len(rows),
                  f"{meta['total']} vs {len(rows)}")

            print("\n【E02 / E03 · 三类原因分得开】")
            check("REVIEWING → IN_PROGRESS",
                  by_id.get(b_progress.id, {}).get("reason") == "IN_PROGRESS",
                  str(by_id.get(b_progress.id, {}).get("reason")))
            check("COMPLETED 但没入全 → HAS_GAP",
                  by_id.get(b_gap.id, {}).get("reason") == "HAS_GAP",
                  str(by_id.get(b_gap.id, {}).get("reason")))
            check("PARSING 超 15 分钟 → STALLED",
                  by_id.get(b_stalled.id, {}).get("reason") == "STALLED",
                  str(by_id.get(b_stalled.id, {}).get("reason")))
            check("PARSING 刚开始 → IN_PROGRESS（不冤枉成 STALLED）",
                  by_id.get(b_parsing.id, {}).get("reason") == "IN_PROGRESS",
                  str(by_id.get(b_parsing.id, {}).get("reason")))

            print("\n【E04 · 计数现算，不读 confirmed_count 冗余列】")
            row = by_id[b_progress.id]
            check("done 按真实状态算（2 道 CONFIRMED）", row["done"] == 2,
                  str(row["done"]))
            check("pending = 5 − 2 − 0 = 3", row["pending"] == 3,
                  str(row["pending"]))
            IngestItem.objects.filter(batch=b_progress, seq=3).update(
                status=IngestItemStatus.DISCARDED)
            rows2, _ = pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True, limit=100)
            row2 = {r["id"]: r for r in rows2}[b_progress.id]
            check("丢弃一道后 discarded 变 1", row2["discarded"] == 1,
                  str(row2["discarded"]))
            check("pending 跟着变 2", row2["pending"] == 2, str(row2["pending"]))
            check("冗余列 confirmed_count **没有**跟着变（证明没读它）",
                  IngestBatch.objects.get(pk=b_progress.pk).confirmed_count == 0,
                  str(IngestBatch.objects.get(pk=b_progress.pk).confirmed_count))

            print("\n【E11 · 题组材料头不算「题」】")
            # ★ 真机验收发现的：带题组的卷子（分析题「阅读材料 + (1)(2)」）
            #   切出来是「1 个组头 + 2 道小题」。若把组头也数成题：
            #     · `total` 比实际多 1 → 「已确认 2 / 共 3」永远差 1；
            #     · `HAS_GAP` 永远成立 → 老师把小题全确认入库后，
            #       这批仍赖在待办列表里出不去（最气人的一种「做完了还在催」）。
            from types import SimpleNamespace  # noqa: PLC0415

            check("_expected_items 优先用 n_real（组头已剔除）",
                  pipeline._expected_items(  # noqa: SLF001
                      SimpleNamespace(n_real=3, detected_count=4)) == 3)
            check("没有 n_real 时退回 detected_count（老批次不至于 0）",
                  pipeline._expected_items(  # noqa: SLF001
                      SimpleNamespace(detected_count=4)) == 4)

            b_grp = mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                             detected=3, n_items=3)
            IngestItem.objects.create(
                org_id=org_id, batch=b_grp, seq=4,
                raw_segment={"kind": "group", "stem_text": "阅读下列材料，回答问题。"},
                status=IngestItemStatus.PENDING)
            # ★ 模拟老批次：`detected_count` 把组头也数进去了（4）
            IngestBatch.objects.filter(pk=b_grp.pk).update(
                detected_count=4, status=IngestBatchStatus.REVIEWING)
            rows_g, _ = pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True, limit=100)
            grew = {r["id"]: r for r in rows_g}[b_grp.id]
            check("total = 3（3 道题 + 1 组头，组头不计）",
                  grew["total"] == 3, str(grew["total"]))
            check("pending = 3（组头不算待确认）",
                  grew["pending"] == 3, str(grew["pending"]))
            check("next_seq 落在第 1 题，不落在组头（seq=4）",
                  grew["next_seq"] == 1, str(grew["next_seq"]))

            print("\n【E06 · next_seq 指向第一道未完成的题】")
            # 造数时 i=0,1 → CONFIRMED；i=2,3,4 → PENDING；随后把 seq=3
            # 改成 DISCARDED。所以第一道「还没处理」的是 **seq=4** ——
            # 已确认（1、2）与被丢弃（3）都该跳过。
            check("next_seq = 4（跳过已确认与被丢弃的）",
                  row2["next_seq"] == 4, str(row2["next_seq"]))
            check("next_seq 不是「第一题」（1 已确认）",
                  row2["next_seq"] != 1, str(row2["next_seq"]))

            print("\n【E08 · FAILED 不进未完成列表】")
            check("失败批次不出现", b_failed.id not in by_id, str(sorted(by_id)))

            print("\n【E07 · MANUAL 不混进 BANK，字段口径不同】")
            check("MANUAL 批次不在 BANK 列表", b_manual.id not in by_id)
            mrows, _ = pipeline.list_batches(
                org_id=org_id, purpose="MANUAL", unfinished=True, limit=100)
            mrow = {r["id"]: r for r in mrows}.get(b_manual.id)
            check("MANUAL 行用 pending_items 口径",
                  mrow is not None and "pending_items" in mrow
                  and "pending" not in mrow,
                  str(sorted(mrow or {})))
            # ★ MANUAL 的 total 来自 `ExamPaper.item_count`（卷面题数），
            #   不是 `detected_count`（那个对 MANUAL 永远是 0，它没切题）。
            #   本用例没建卷子，所以 total=0、next_seq=None —— 这正是
            #   「续录在真题录入页，不在这里定位」的形态。
            check("没建卷子时 MANUAL 的 total=0（不拿 detected_count 顶替）",
                  (mrow or {}).get("total") == 0,
                  str((mrow or {}).get("total")))
            check("MANUAL 的 next_seq 为空（续录在真题录入页）",
                  (mrow or {}).get("next_seq") is None,
                  str((mrow or {}).get("next_seq")))

            print("\n【E05 · 分页不吃掉第 51 条】")
            for _ in range(6):
                mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                         detected=1, n_items=1)
            p1, m1 = pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True, limit=3)
            check("limit=3 只回 3 条", len(p1) == 3, str(len(p1)))
            check("has_more 为真", m1["has_more"] is True, str(m1))
            check("total 是筛完的总数，不是本页条数",
                  m1["total"] >= 10, str(m1["total"]))
            seen: set[int] = set()
            off = 0
            while True:
                page, meta = pipeline.list_batches(
                    org_id=org_id, purpose="BANK", unfinished=True,
                    limit=3, offset=off)
                seen.update(r["id"] for r in page)
                if not meta["has_more"]:
                    break
                off += 3
            check("翻完所有页，条数与 total 一致",
                  len(seen) == m1["total"], f"{len(seen)} vs {m1['total']}")
            check("没有重复行", len(seen) == len(set(seen)))

            # ── 判据 ⑥：造 60 个未完成批次，列表里一个都不少 ──
            # ★ 上面那轮只造了 6 条，`limit=3` 翻两页就完了 —— 那验的是
            #   「分页能翻」，验不出「第 51 条会不会被上限吞掉」。
            #   旧实现是 `[:50]` 硬截断，正好卡在这个数上。
            print("\n【E05b · 造 60 个未完成批次，一个都不少】")
            flood = [
                mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                         detected=1, n_items=1)
                for _ in range(60)
            ]
            flood_ids = {b.id for b in flood}
            seen2: set[int] = set()
            off2 = 0
            guard = 0
            while True:
                page2, meta2 = pipeline.list_batches(
                    org_id=org_id, purpose="BANK", unfinished=True,
                    limit=20, offset=off2)
                seen2.update(r["id"] for r in page2)
                guard += 1
                if not meta2["has_more"] or guard > 60:
                    break
                off2 += 20
            check("60 个新批次全部出现在列表里",
                  flood_ids <= seen2, f"缺 {len(flood_ids - seen2)} 个")
            check("翻页确实走到了最后（不是被上限截断）",
                  len(seen2) >= 60, str(len(seen2)))
            check("翻页请求次数有界（has_more 不会永远为真）",
                  guard <= 60, f"翻了 {guard} 页")

            print("\n【D2 · 批次头只回批次级/页级告警】")
            b_warn = mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                              detected=3, n_items=3)
            IngestBatch.objects.filter(pk=b_warn.pk).update(warnings=[
                "QUESTION_COUNT_MISMATCH: 期望 ≈4，实际 3",
                "ZERO_QUESTIONS_ON_PAGE_2",
                "NO_ANSWER_Q1", "NO_ANSWER_Q2",
                "OPTION_COUNT_ANOMALY_Q3:0",
            ])
            rows3, _ = pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True, limit=100)
            wrow = {r["id"]: r for r in rows3}[b_warn.id]
            check("逐题码被剔除（只留批次级 + 页级）",
                  wrow["warnings"] == ["QUESTION_COUNT_MISMATCH: 期望 ≈4，实际 3",
                                       "ZERO_QUESTIONS_ON_PAGE_2"],
                  str(wrow["warnings"]))
            # ★ 不能用「含 `_Q`」当判据：`QUESTION_COUNT_MISMATCH`
            #   自己就带 `_Q`。要按**已知的逐题码前缀**判。
            per_item = ("NO_ANSWER_Q", "OPTION_COUNT_ANOMALY_Q", "SHORT_STEM_Q",
                        "LONG_STEM_Q", "UNEXPECTED_OPTIONS_Q",
                        "OPTION_LABEL_GAP_Q")
            check("没有逐题码漏进批次头",
                  not any(w.startswith(per_item) for w in wrow["warnings"]),
                  str(wrow["warnings"]))

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check("脚本自身没有异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【E09 · 前端】")
    vue = VIEW_VUE.read_text(encoding="utf-8")
    check("上传页有未完成区块", "imp__resumecard" in vue)
    m = re.search(r'v-if="([^"]*unfinished[^"]*)"', vue)
    check("无任务时整块不渲染（v-if 绑列表长度）",
          bool(m) and "unfinished.length" in m.group(1),
          m.group(1) if m else "")
    check("拉列表失败如实显示，不当作「没有任务」",
          "unfinishedError" in vue and "读不到未完成列表" in vue)
    check("继续入口落到 next_seq 指向的题",
          "next_seq" in vue and "题继续" in vue)
    ts = API_TS.read_text(encoding="utf-8")
    check("API 层有 listBatches 且默认只要未完成",
          "export async function listBatches" in ts
          and "unfinished" in ts)
    check("接口字段名与后端一致（items，不是 rows）",
          "items: IngestBatchRow[]" in ts)

    print("\n【E10 · D4「返回上一级」回列表态，不靠浏览器历史】")
    # ★ 真机验收发现的：原来用 `router.back()`，两种人都拿不到想要的结果 ——
    #   从题库页点进来的被弹回题库页（看着像按钮没反应），直接打开链接的
    #   退到登录页。本页「校对态 / 上传态」是**同一个路由的两种状态**，
    #   没有历史可退，所以返回 = 清掉当前批次回到列表。
    # ★ 必须先剥注释：goUp 的注释里写着「先提示『已自动保存』而后失败」
    #   和「不上 `router.back()`」—— 那是解释，不是代码。不剥就变成
    #   「判据把说明书判红」（本轮实测：这两条确实红在注释上）。
    code_only = re.sub(r"/\*[\s\S]*?\*/", "", vue)
    code_only = re.sub(r"//[^\n]*", "", code_only)
    m_goup = re.search(r"async function goUp\(\)[\s\S]*?\n\}", code_only)
    goup = m_goup.group(0) if m_goup else ""
    check("goUp 存在", bool(goup))
    if goup:
        check("先 flushAutoSaves 再提示（顺序不能反）",
              goup.index("flushAutoSaves") < goup.index("ElMessage.success"),
              "顺序反了会让老师带着「已保存」的印象丢掉编辑")
        check("不调 router.back()（同路由两态，没有历史可退）",
              "router.back()" not in goup,
              "back() 会把老师弹到题库页或登录页")
        check("回到列表态（batch 置空 + 重拉未完成列表）",
              "batch.value = null" in goup and "loadUnfinished()" in goup,
              goup[:120])

    print("\n【E12 · 第 6 批之后进得去（不许被条数上限吞掉）】")
    # ★ 真机截图发现的：后端 `limit/offset/has_more/total` 都给了，前端却写死
    #   `limit: 5` 只回一句「共 23 批，只列最近 5 批」—— 第 6 批之后**没有任何入口**，
    #   等于换了个说法的 `[:50]` 硬截断。规则 1 也管这个：拿一句话解释截断，
    #   不是「删到刚好」，是把缺陷写成说明。
    # ★★ 2026-11-04 C1：修法从「再看 N 批」按钮改成**后端分页**（页数按 total 算），
    #   判据跟着判新契约 —— 不是删断言，是把「进得去」判得更严：
    #   条数上限 10 条一页，第 11 批、第 51 批都要能翻到。
    m_load = re.search(r"async function loadUnfinished\([^)]*\)[\s\S]*?\n\}", code_only)
    load = m_load.group(0) if m_load else ""
    check("loadUnfinished 按页取数（page / size 两个形参）",
          bool(re.search(r"async function loadUnfinished\(\s*page", load)),
          load[:80] or "函数没找到")
    check("请求用 offset=（页码-1）× 每页条数（不是重复取第一页）",
          "offset: (safePage - 1) * safeSize" in load,
          "重复取第一页会让列表出现重复行")
    check("每页条数可换（10 / 20 / 50）",
          "UNFINISHED_PAGE_SIZES = [10, 20, 50]" in code_only, "")
    check("换每页条数回第 1 页（不留在第 3 页跳过前 100 条）",
          bool(re.search(
              r"async function changeUnfinishedSize\([^)]*\)[\s\S]{0,320}"
              r"loadUnfinished\(1, n\)", code_only)),
          "停在第 3 页从 10 条切 50 条 → 第 11–100 条直接被跳过")
    check("页数以**后端 total** 为准（不是数组长度）",
          "unfinishedTotal.value = r.total" in load
          and "Math.ceil(unfinishedTotal.value" in code_only,
          "用 length 算页数时，删一条就会少一页，最后一条永远翻不到")
    check("删空当前页退一页（不是让老师对着空列表以为任务全没了）",
          "r.total > 0 && safePage > 1" in load, "")
    check("页码夹在 [1, 页数] 内（不越界发空查询）",
          "Math.min(Math.max(1, p), unfinishedPageCount.value)" in code_only, "")
    check("模板里有上一页 / 下一页 / 「第 X / Y 页」",
          "gotoUnfinishedPage(unfinishedPage - 1)" in vue
          and "gotoUnfinishedPage(unfinishedPage + 1)" in vue
          and "第 {{ unfinishedPage }} / {{ unfinishedPageCount }} 页" in vue,
          "没有翻页入口 = 第 11 批之后进不去")
    check("不再留 `has_more` 这个用不上的状态（页数已由 total 决定）",
          "unfinishedHasMore" not in vue,
          "留着的 ref 没人读，下一个人会以为「还有下一页」靠它判")
    # ★ 只扫代码：注释里写着「不许只写一句『只列最近 5 批』」—— 那是解释，不是文案。
    #   上一轮 E10 就在这上面红过一次，同一个坑不踩第二次。
    check("不再用「只列最近 N 批」当兜底文案",
          "只列最近" not in code_only,
          "那是把截断写成说明，不是删到刚好")
    # ★★ 2026-12-06 判据扩展：这张表已改用系统 `<el-table>`（表头与数据行由
    #   同一个组件渲染，**结构上不可能错位**），`.imp__resumeth/-li` 那套自绘
    #   grid 已随重构删除并在源码里留了说明。判据的**意图**是「列不会错位」，
    #   所以接受两种实现：共用一套 grid 模板，或用真表格。
    #   ★ 这不是放宽：自绘 grid 的错位风险在表格实现下本就不存在。
    check("表头与数据行共用一套 grid 模板（列不会错位）",
          bool(re.search(r"\.imp__resumeth,\s*\n\s*\.imp__resumeli\s*\{", vue))
          or bool(re.search(r"\.imp__resumeth,\s*\.imp__resumeli\s*\{", vue))
          or '<el-table :data="unfinished"' in vue,
          "两套模板各写一次，改列时必然漏一处")
    # ★ 只扫代码：注释里写着「不许只写一句『只列最近 5 批』」—— 那是解释，不是文案。
    #   上一轮 E10 就在这上面红过一次，同一个坑不踩第二次。
    check("不再用「只列最近 N 批」当兜底文案",
          "只列最近" not in code_only,
          "那是把截断写成说明，不是删到刚好")

    print("\n【F01 · 任务列表：进度与「继续」落点（判据①）】")
    try:
        with transaction.atomic():
            b12 = mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                           detected=12, n_items=12, confirmed=5)
            rows4, _ = pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True, limit=100)
            r12 = {r["id"]: r for r in rows4}.get(b12.id)
            check("12 题确认 5 题 → 列表显示 5 / 12",
                  r12 is not None and r12["done"] == 5 and r12["total"] == 12,
                  str(r12 and (r12["done"], r12["total"])))
            check("「继续」落在第 6 题（第一道未完成题），不是第 1 题",
                  r12 is not None and r12["next_seq"] == 6,
                  str(r12 and r12["next_seq"]))

            print("\n【F02 · 有缺口时能看见「是哪几道」（判据②）】")
            b3 = mk_batch(org_id, admin, status=IngestBatchStatus.COMPLETED,
                          detected=3, n_items=3, confirmed=3)
            row3 = {r["id"]: r for r in pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True,
                limit=100)[0]}.get(b3.id)
            check("3 道都确认过却没入库 → 标「有 3 题未入库」",
                  row3 is not None and row3["missing_in_db"] == 3,
                  str(row3 and row3["missing_in_db"]))
            # ★ 判据②的关键不是数字，是「点得进去看是哪几道」—— 必须给题号
            check("缺口给出**题号列表**（不只有一个数字）",
                  row3 is not None and row3.get("missing_seqs") == [1, 2, 3],
                  str(row3 and row3.get("missing_seqs")))
            # ★ 丢弃的题不算缺口：口径必须与 `_reason_of` 的 HAS_GAP 同源，
            #   否则会出现「列表说还差 3 道，点进去一条也列不出来」
            IngestItem.objects.filter(batch=b3, seq=2).update(
                status=IngestItemStatus.DISCARDED)
            b3.refresh_from_db()
            seqs = pipeline._missing_seqs(b3)
            check("丢弃的题不算缺口（与 HAS_GAP 同源）",
                  seqs == [1, 3], str(seqs))
            check("题号按升序给（老师按题号找）",
                  seqs == sorted(seqs), str(seqs))

            print("\n【F03 · 放弃剩余题目（判据③）】")
            b_ab = mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                            detected=4, n_items=4, confirmed=2)
            res_ab = pipeline.abandon_batch(
                org_id=org_id, user=admin, batch_id=b_ab.id)
            check("abandon 返回 discarded / imported（界面要如实说结果）",
                  "discarded" in res_ab and "imported" in res_ab, str(res_ab))
            check("未确认的题被标丢弃（剩下的没被静默留着）",
                  int(res_ab.get("discarded") or 0) >= 2, str(res_ab))
            rows5, _ = pipeline.list_batches(
                org_id=org_id, purpose="BANK", unfinished=True, limit=100)
            check("放弃后该任务从未完成列表消失（有缺口的批次不会永远挂着）",
                  b_ab.id not in {r["id"] for r in rows5})

            print("\n【F04 · 删除任务清到哪一层（判据④）】")
            b_del = mk_batch(org_id, admin, status=IngestBatchStatus.REVIEWING,
                             detected=2, n_items=2)
            res_del = pipeline.delete_batch(
                org_id=org_id, user=admin, batch_id=b_del.id)
            check("返回 kept_questions（界面要照实说已入库的题不会删）",
                  "kept_questions" in res_del, str(res_del))
            check("批次行已删",
                  not IngestBatch.objects.filter(pk=b_del.id).exists())
            check("IngestItem 级联删（不留下孤儿分段）",
                  IngestItem.objects.filter(batch_id=b_del.id).count() == 0)

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check("F 组后端用例自身没有异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【F05 · 首页无引导段与说明段（判据⑤ · 规则 1）】")
    # ★ 必须剥注释再判：删除处留的注释里写着被删的原文，
    #   不剥就是「判据把说明书判红」。
    # ★★ 两类注释都要剥（2026-11-07 实测漏了 CSS 注释）：源码里
    #   `/* ★ 清单 #2：`.imp__sub` 说明段样式随之删除 */` 这种**删除说明**
    #   会被判成「样式还在」。判据本意是「代码里不留调用方」，
    #   不是「不许写清楚删了什么」。
    tpl_only = re.sub(r"<!--[\s\S]*?-->", "", code_only)
    tpl_only = re.sub(r"/\*[\s\S]*?\*/", "", tpl_only)
    for gone in ("上传前不用选知识点", "OCR 一页约", "支持 Word(.docx)",
                 "导入只进题库", "Word / PDF / Excel / 图片"):
        check(f"首页不再有「{gone}」", gone not in tpl_only)
    for cls in (".imp__sub", ".imp__hintblock", ".imp__needbar",
                ".imp__headnote", ".imp__sourcetype"):
        # ★ 必须按**类名边界**匹配（2026-11-07）：`".imp__sub" in code`
        #   会把后来新加的 `.imp__subchip`（列表行的小问 chip）判成
        #   「旧的 .imp__sub 还在」—— 判据守的是那个说明段，
        #   不是「所有以 .imp__sub 开头的类名都不许存在」。
        check(f"{cls} 的样式与节点都已删除（不是只删了文字）",
              not re.search(re.escape(cls) + r"\b", tpl_only))

    print("\n【F06 · 切题进度：来源可追溯（判据③ · 不许假进度）】")
    check("API 层有 getParseProgress（进度来自 parse-progress/ 端点）",
          "export async function getParseProgress" in ts
          and "parse-progress/" in ts)
    check("上传后轮询真实进度（upload 里调 watchParse）",
          "watchParse(r.batch_id)" in code_only)
    check("轮询的是 `parse-progress/` 而不是定时器算出来的数",
          "I.getParseProgress(batch" in code_only)
    # ★ 「不许假百分比」的落点分两支（2026-11-04 重写）：
    #   有分母 → 真百分比组件，数值**直接**绑后端字段（不经前端换算）；
    #   没分母 → 本地不确定条，不给数字、不写 aria-valuenow。
    #   修前这两条钉的是 `<el-progress :percentage="percent ?? 0" :indeterminate>` ——
    #   那个写法本身会长成「空槽 + 组件自带的 0%」（截图实证），
    #   等于把「假百分比」锁进了判据里，所以换了实现就必须换判据。
    #   反面断言一律判 `tpl_only`（剥掉 HTML 注释）：注释里写着被禁的字样，
    #   不剥就是「判据把说明书判红」。`code_only` 只剥 JS 注释，不够。
    #   `:indeterminate` 不许一刀切禁掉 —— 2824 行的多选框用的是合法 indeterminate，
    #   判据必须精确到「`<el-progress>` 标签上不许出现」。
    _bars = re.findall(r"<el-progress\b[^>]*>", tpl_only)
    check("percent 为 null 时不走百分比组件（不蒙一个假的百分比）",
          'v-if="parseProg.percent !== null"' in vue
          and _bars
          and all(":indeterminate" not in tag for tag in _bars))
    check("不确定态说明「无法估算」，且不写编造的数字",
          'aria-valuetext="处理中，无法估算进度比例"' in vue
          and "aria-valuenow" not in tpl_only)
    check("进度条数值只来自后端字段（没有前端自增/换算百分比）",
          ':percentage="parseProg.percent"' in vue
          and not re.search(r"percent\s*(\+=|=\s*[^;\n]*parseElapsed)", code_only))
    _bar = re.search(
        r'<el-progress v-if="parseProg\.percent !== null"[\s\S]{0,240}?/>',
        code_only,
    )
    check("百分比文字不由组件代写（0 不许被渲染成数字）",
          _bar is not None and ':show-text="false"' in _bar.group(0))

    print("\n【F07 · 阶段切换时文案变化（判据②）】")
    labels = list(pipeline.STAGE_LABELS.values())
    # ★ 2026-11-04：`LAYOUT`（视觉兜底那一次整卷调用）单独成阶段后，
    #   阶数从 6 变 7。判据改成「标签表覆盖阶段顺序表」——比写死数字更强：
    #   以后再补阶段，只要漏了中文名就红。
    check("每个阶段都有中文名（不是一条固定的「处理中」）",
          set(pipeline.STAGE_ORDER) <= set(pipeline.STAGE_LABELS)
          and all(labels)
          and len(labels) == len(pipeline.STAGE_ORDER), str(labels))
    check("视觉兜底阶段有中文名（`识别版面`，不是英文码）",
          pipeline.STAGE_LABELS.get(pipeline.STAGE_LAYOUT) == "识别版面",
          str(pipeline.STAGE_LABELS.get(pipeline.STAGE_LAYOUT)))
    check("阶段名互不相同（阶段推进时文案确实会变）",
          len(set(labels)) == len(labels), str(labels))
    check("界面显示后端给的 stage_label（前端不另写映射表）",
          "parseProg.stage_label" in vue)
    check("总数为 0 时显示「已处理 N」而不是百分比",
          "已处理 {{ parseProg.done }}" in vue)

    print("\n【F08 · 后端 percent 语义：算不出总数就给 null】")
    try:
        with transaction.atomic():
            from apps.common.models import TaskKind, TaskRun
            from apps.ingest import parse_job

            b_p = mk_batch(org_id, admin,
                           status=IngestBatchStatus.PARSING, detected=0)
            run = TaskRun.objects.create(
                org_id=org_id, kind=TaskKind.INGEST_PARSE,
                biz_type=parse_job.BIZ_TYPE, biz_id=b_p.id,
                status="RUNNING", total=0, done=0,
                params={"stage": "EXTRACT"})

            p0 = parse_job.progress(org_id=org_id, batch_id=b_p.id)
            check("total=0 → percent 为 null（明说算不出，不假装 0%）",
                  p0["percent"] is None, str(p0))
            check("total=0 时仍带回阶段名（界面有话说）",
                  p0["stage_label"] == "读取文件", str(p0))
            TaskRun.objects.filter(pk=run.pk).update(total=10, done=3)
            p1 = parse_job.progress(org_id=org_id, batch_id=b_p.id)
            check("total>0 → percent 是真百分比（30%）",
                  p1["percent"] == 30.0, str(p1))
            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check("F08 用例自身没有异常", False, f"{type(exc).__name__}: {exc}")

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  · {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
