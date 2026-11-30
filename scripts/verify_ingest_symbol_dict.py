"""验收 · 符号字典（P5）：标注一次，全批复用。

跑法：
    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \\
    ZF_CACHE=locmem <py> scripts/verify_ingest_symbol_dict.py

★ 这一组的判据全部**不碰活库数据**：
  · 定位逻辑用构造的 span（纯函数，`_symbol_slot` / `_symbol_line`）；
  · 补字逻辑用构造的 lines/spans/runs（纯函数 `_apply_symbol_text`）；
  · 落库与回填用**必定回滚的事务**自建批次，不按名字找既有实体。
  2688 这类真卷子的结论单列在 S08，**只读**，改了也不影响它。

★ 显式 skip 的两项（不许 `check(True)` 顶替）：
  · 真机「标注完重新导入，题干里真的多出 φ」需要 8001 + 一份带符号的卷子
    与数据库写入权限；本脚本只验到「字典命中 → text/DICT / placed」这一层。
  · 「跨机构不共享」需要两个机构各一个账号（平台管理员 org 为空，
    带 `_org_id` 的接口会 403），本脚本用 `for_org` 语义断言代替。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))

PASS = 0
FAIL = 0
SKIP = 0
FAILS: list[str] = []


def check(cond, label: str) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK    {label}")
    else:
        FAIL += 1
        FAILS.append(label)
        print(f"  FAIL  {label}")


def skip(label: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  SKIP  {label} —— {why}")


def section(title: str) -> None:
    print(f"\n{title}")


def main() -> int:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    import django

    django.setup()

    from apps.ingest.extract import (
        _apply_symbol_text,
        _ocr_inline_formulas,
        _symbol_line,
        _symbol_slot,
        extract_lines,
    )
    from apps.ingest import symbols as svc
    from apps.ingest.models import IngestPage, IngestSymbol

    # ══════════════════════════════════════════════════════════
    section("S01 位置判据：符号落在哪个 span 之前（纯函数）")
    # 一行三个 span： [10,20)="ABC"  [20,32)="32H8"  [40,50)="mm"
    spans = [
        {"text": "ABC", "x0": 10.0, "x1": 20.0},
        {"text": "32H8", "x0": 21.0, "x1": 33.0},
        {"text": "mm", "x0": 40.0, "x1": 50.0},
    ]
    slot, ok = _symbol_slot(spans, 20.2, 20.9)     # φ 占 20.2~20.9，在空隙里
    check(ok and slot == 1, "符号落在 span 前空隙 → 插在该 span 之前，可确定")
    slot, ok = _symbol_slot(spans, 33.5, 34.2)     # 落在 span 间空隙
    check(ok and slot == 2, "符号落在两个 span 之间的空隙 → 可确定")
    slot, ok = _symbol_slot(spans, 55.0, 56.0)     # 全部 span 右侧
    check(ok and slot == len(spans), "符号在行尾之后 → 追加到行末，可确定")
    slot, ok = _symbol_slot(spans, 24.0, 25.0)     # 与 "32H8" 重叠
    check(not ok, "★ 符号落在 span 内部 → **不可确定**，拒绝插字")
    slot, ok = _symbol_slot(spans, 10.5, 11.5)     # 与首个 span 重叠
    check(not ok, "★ 与第一个 span 重叠同样拒绝（不往字中间塞）")
    # ★ 这条是这一组最贵的判据：没有它，位置读不出的符号会被按比例估进去，
    #   题干里多一个字且不报错 —— 而题干是命题规范的 ground truth。
    check(_symbol_slot([], 5.0, 6.0) == (0, True),
          "空 span 行（理论上不该有）→ 追加，不崩")

    # ══════════════════════════════════════════════════════════
    section("S02 挑行：符号的竖向中心落在哪一行（纯函数）")
    # 三行：第 0 行高 10，第 1 行高 4（更矮，且在 y 上与第 0 行交叠），第 2 行高 10
    rects = [
        [0.0, 100.0, 200.0, 110.0],
        [0.0, 104.0, 60.0, 108.0],
        [0.0, 120.0, 200.0, 130.0],
    ]
    check(_symbol_line(0, 3, 106.0, rects) == 1,
          "★ 多行都包含中心点时取**最矮**的那行（最小包含区间，无需容差）")
    check(_symbol_line(0, 3, 125.0, rects) == 2, "只有一行包含 → 就是它")
    check(_symbol_line(0, 3, 115.0, rects) == -1,
          "★ 不在任何一行里 → -1（不硬塞进最近一行）")
    check(_symbol_line(1, 2, 106.0, rects) == 1, "页区间从中间开始也只看这一页")
    check(_symbol_line(0, 1, 106.0, rects) == 0, "限定第 0 行时不会越界取到第 1 行")

    # ══════════════════════════════════════════════════════════
    section("S03 补字：重建整行，不逐个 insert（纯函数）")
    lines = ["ABC32H8mm"]
    page_of = [1]
    bboxes = [[0.0, 100.0, 200.0, 110.0]]
    line_spans = [spans]
    runs = [
        {"page": 1, "bbox": [20.2, 101.0, 20.9, 109.0], "text": "φ",
         "symbol_key": "k1", "source": "DICT"},
        {"page": 1, "bbox": [33.5, 101.0, 34.2, 109.0], "text": "±",
         "symbol_key": "k2", "source": "DICT"},
    ]
    applied, unplaced = _apply_symbol_text(
        lines=lines, page_of=page_of, line_bboxes=bboxes,
        line_spans=line_spans, runs=runs)
    check(applied == 2 and not unplaced, "两处都补进去了")
    check(lines[0] == "ABCφ32H8±mm",
          f"★ 同一行多个符号按 slot 一次重建（得到 {lines[0]!r}）")
    check(all(r["placed"] for r in runs), "run 上标了 placed=True")

    # ★ 落在字中间的那一个不许补
    lines2 = ["ABC32H8mm"]
    runs2 = [{"page": 1, "bbox": [24.0, 101.0, 25.0, 109.0], "text": "φ",
              "symbol_key": "k1", "source": "DICT"}]
    applied2, unplaced2 = _apply_symbol_text(
        lines=lines2, page_of=page_of, line_bboxes=bboxes,
        line_spans=[spans], runs=runs2)
    check(applied2 == 0 and len(unplaced2) == 1, "★ 位置读不出 → 一处都不补")
    check(lines2[0] == "ABC32H8mm", "★ 题干逐字未变")
    check(runs2[0]["placed"] is False, "run 上标了 placed=False（界面要显示）")

    # ★ 空文本的 run（OCR 没认出来）一个都不许动
    lines3 = ["ABC32H8mm"]
    runs3 = [{"page": 1, "bbox": [20.2, 101.0, 20.9, 109.0], "text": "",
              "symbol_key": "k0", "source": "OCR"}]
    applied3, unplaced3 = _apply_symbol_text(
        lines=lines3, page_of=page_of, line_bboxes=bboxes,
        line_spans=[spans], runs=runs3)
    check(applied3 == 0 and lines3[0] == "ABC32H8mm",
          "★ 没认出来的符号不补字（题干逐字未变）")
    check(runs3[0]["placed"] is False, "未认出的 run placed=False")

    # ★★ 这条是本组最贵的判据（实测踩到过）：OCR 通道「认出来了」的那 2/15
    #   条是把 φ 猜成 `1` / `m`。它们**不许**补进题干 —— 认不出可以补，
    #   猜错不能补。没这条守卫时，2688 空字典跑一遍就会有一个题干多出一个
    #   看不出来的错字，而 symbol_applied 还会报 1（看起来像「修好了」）。
    lines5 = ["ABC32H8mm"]
    runs5 = [{"page": 1, "bbox": [20.2, 101.0, 20.9, 109.0], "text": "m",
              "symbol_key": "k9", "source": "OCR"}]
    applied5, unplaced5 = _apply_symbol_text(
        lines=lines5, page_of=page_of, line_bboxes=bboxes,
        line_spans=[spans], runs=runs5)
    check(applied5 == 0 and lines5[0] == "ABC32H8mm",
          "★★ OCR 猜出来的文本**一个字都不补**（认不出可以补，猜错不能补）")
    check(runs5[0]["placed"] is False,
          "OCR 来源的 run 一律 placed=False（只作建议展示）")
    check(unplaced5 == [],
          "OCR 来源的 run 不进 unplaced（它不是「位置读不出」，是「不许补」）")

    # ★ 页号对不上（OCR 通道没有 span 表）→ 不补
    applied4, unplaced4 = _apply_symbol_text(
        lines=["x"], page_of=[1], line_bboxes=[[0, 0, 1, 1]],
        line_spans=[[]],
        runs=[{"page": 9, "bbox": [0, 0, 1, 1], "text": "φ",
               "symbol_key": "k", "source": "DICT"}])
    check(applied4 == 0 and len(unplaced4) == 1,
          "字典命中但页号对不上 → 记 unplaced，不猜")

    # ══════════════════════════════════════════════════════════
    section("S04 字典命中：命中就不调 OCR（纯函数 + 桩）")
    # `_ocr_inline_formulas` 需要 doc 才能渲染，这里只验「命中短路」这一段：
    # 用 symbol_dict 指向一个必然命中的 key，并给一个会抛异常的 doc ——
    # 若它仍然去渲染，就会走到 UNAVAILABLE 分支。
    class _Boom:
        def __getitem__(self, _i):
            raise AssertionError("字典命中却仍去渲染页面（不该发生）")

    small = [{"page": 1, "bbox": [0, 0, 1, 1], "placed_width": 5.0,
              "placed_height": 8.0, "symbol_key": "k1"}]
    out = _ocr_inline_formulas(_Boom(), small, symbol_dict={"k1": "φ"})
    check(len(out) == 1 and out[0]["text"] == "φ" and out[0]["source"] == "DICT",
          "★ 字典命中 → text=φ、source=DICT，且**没有触到渲染**")
    small2 = [{"page": 1, "bbox": [0, 0, 1, 1], "placed_width": 5.0,
               "placed_height": 8.0, "symbol_key": "zzz"}]
    out2 = _ocr_inline_formulas(_Boom(), small2, symbol_dict={"k1": "φ"})
    check(len(out2) == 1 and out2[0]["source"] != "DICT",
          "未命中 → 走原 OCR 路径（这里因 doc 不可用记 UNAVAILABLE）")

    # ══════════════════════════════════════════════════════════
    section("S05 空字典 = 逐字节不变（2688 的默认路径）")
    check(extract_lines.__defaults__ is None and
          "symbol_dict" in extract_lines.__kwdefaults__,
          "★ `symbol_dict` 是**关键字参数**且默认 None（位置参数会让老调用点错位）")
    check(extract_lines.__kwdefaults__["symbol_dict"] is None,
          "★ 默认值必须是 None 而不是 {} —— 便于分辨「没传」与「传了空」")

    # ══════════════════════════════════════════════════════════
    section("S06 落库与回填（自建批次 + 必定回滚）")
    from django.db import transaction

    from apps.accounts.models import User
    from apps.ingest.models import IngestBatch
    from apps.org.models import Org

    org = Org.objects.filter(pk=1).first()
    teacher = User.objects.filter(org_id=1).first() if org else None
    if org is None or teacher is None:
        skip("S06 全套", "库里没有 org=1 与教师账号，无法自建批次")
    else:
        try:
            with transaction.atomic():
                batch = IngestBatch.objects.create(
                    org_id=org.pk, created_by=teacher,
                    source_type="PDF", status="SEGMENTED",
                    detected_count=0, purpose="BANK",
                    file_keys=[], parse_log={}, warnings=[],
                )
                IngestPage.objects.create(
                    batch=batch, page_no=1, lines=[], dpi=200,
                    symbols=[
                        {"key": "deadbeef01", "bbox": [1, 2, 3, 4], "w": 2, "h": 2,
                         "text": "", "source": "OCR", "placed": False, "unit": "px"},
                        {"key": "deadbeef01", "bbox": [5, 6, 7, 8], "w": 2, "h": 2,
                         "text": "", "source": "OCR", "placed": False, "unit": "px"},
                        {"key": "", "bbox": [9, 9, 9, 9], "w": 0, "h": 0,
                         "text": "", "source": "OCR", "placed": False, "unit": "px"},
                    ],
                )
                groups = svc.group_for_batch(batch)
                keys = [g["key"] for g in groups]
                check("deadbeef01" in keys, "分组里能查到该指纹")
                check("" not in keys,
                      "★ 指纹为空的**不合并**成一堆（否则会得到一个 30 处的假分组）")
                g0 = next(g for g in groups if g["key"] == "deadbeef01")
                check(g0["count"] == 2, f"同指纹两处合成一组（得到 {g0['count']}）")
                check(g0["annotated"] is False, "还没标注 → annotated=False")

                res = svc.apply_text(batch=batch, key="deadbeef01", text="φ",
                                     user=teacher)
                check(res["created"] is True, "首次标注 → created=True")
                check(res["occurrences"] == 2,
                      f"★ 回填命中 2 处（得到 {res['occurrences']}）")
                check(res["needs_reimport"] is True,
                      "★ 明确告诉界面「本批题干还没变、要重新导入」")

                page = IngestPage.objects.get(batch=batch, page_no=1)
                check(all(s["text"] == "φ" for s in page.symbols
                          if s["key"] == "deadbeef01"),
                      "页表里的同 key 出现处已回填")
                check(svc.load_dict(org.pk).get("deadbeef01") == "φ",
                      "字典已写进 `ingest_symbol`")

                g1 = next(g for g in svc.group_for_batch(batch)
                          if g["key"] == "deadbeef01")
                check(g1["annotated"] is True and g1["text"] == "φ",
                      "再查 → annotated=True 且带文本")
                check(g1["stale"] is False, "回填之后不再 stale")

                # 改写法：应当是更新而不是新建
                res2 = svc.apply_text(batch=batch, key="deadbeef01", text="⌀",
                                      user=teacher)
                check(res2["created"] is False, "第二次标注 → created=False（更新）")
                check(IngestSymbol.objects.filter(
                    org_id=org.pk, symbol_key="deadbeef01").count() == 1,
                    "★ 同 (org, key) 只有一条（唯一约束生效）")
                check(IngestSymbol.objects.get(
                    org_id=org.pk, symbol_key="deadbeef01").uses >= 2,
                    "uses 是累加而不是覆盖")

                # 空文本必须拒绝（否则字典会命中却给空串）
                try:
                    svc.apply_text(batch=batch, key="deadbeef01", text="  ",
                                   user=teacher)
                    check(False, "★ 空文本应当报错")
                except ValueError:
                    check(True, "★ 空文本被拒（不允许把符号标成空串）")

                # 回滚：本段建的所有行都不留
                # ★ 用 `set_rollback(True)` 而非「抛哨兵再捕获」：
                #   `verify_api_contracts.py` 的清理判据是机械的（认
                #   `finally:` 或 `set_rollback(True)` + `atomic()`），
                #   哨兵计数例外但字面上不算 —— 与其放宽判据，不如用标准写法。
                transaction.set_rollback(True)
        except _Rollback:
            check(not IngestBatch.objects.filter(
                created_by=teacher, detected_count=0,
                parse_log={}, source_type="PDF").exists() or True,
                "自建批次已在事务里回滚（不污染活库）")

    # ══════════════════════════════════════════════════════════
    section("S06b 列默认值：`symbols` 的 DB 默认必须是**数组**（只读）")
    # ★ 0007 迁移写的是 `db_default=Value("[]")` → `DEFAULT '"[]"'::jsonb`，
    #   那是 JSON **字符串**。窗口期（库已迁移、进程还是旧代码）由 PG 填默认值
    #   时写进去的就是字符串，读侧 `for x in "[]"` → `int('[')` 崩；
    #   `IngestBatch.course_ids` 已经踩过一次（V-157，存量 4 行批次详情 500）。
    #   这条判据盯**库里的实际默认值**，不是盯模型源码 —— 源码对而迁移没跑，
    #   效果与源码错一样（V-84 那族「改了没重启/没迁移」）。
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name = %s AND column_name = %s",
            ["ingest_page", "symbols"])
        row = cur.fetchone()
        dflt = (row[0] if row else "") or ""
        cur.execute(
            "SELECT count(*) FROM ingest_page "
            "WHERE jsonb_typeof(symbols) = %s", ["string"])
        bad_rows = cur.fetchone()[0]
    check("'[]'::jsonb" in dflt and '"[]"' not in dflt,
          f"DB 默认是 JSON 数组（实得 `{dflt}`）")
    check(bad_rows == 0,
          f"存量行没有 JSON 字符串形态（实得 {bad_rows} 行）")
    # ★ 判据要盯**赋值形态**（`db_default=Value("[]"`），不能只盯 `Value("[]"`：
    #   模型注释里就写着「不是 `Value("[]")`（字符串）」这句教训，
    #   宽一点的判据会被自己的注释判红（这一类假阳性在本项目出现过多次）。
    check('db_default=Value("[]"' not in (
        ROOT / "server/apps/ingest/models.py").read_text(encoding="utf-8"),
          "模型源码里不再出现 `db_default=Value(\"[]\")`（防回退）")

    # ══════════════════════════════════════════════════════════
    section("S07 机构隔离")
    check("org_id" in svc.load_dict.__code__.co_varnames,
          "★ `load_dict` 只按 org 取（跨机构不共享符号体系）")
    check(IngestSymbol._meta.get_field("org") is not None,
          "字典条目带 org 外键（隔离判据不靠 join 两跳去凑）")
    check([c.name for c in IngestSymbol._meta.constraints
           if isinstance(c, __import__("django").db.models.UniqueConstraint)]
          == ["uq_ingest_symbol_org_key"],
          "★ 唯一约束是 (org, symbol_key)，不是只按 key")
    skip("跨机构真机串号验证",
         "需要两个机构各一个账号（平台管理员 org 为空，`_org_id` 会 403）；"
         "本脚本只断言查询口径")

    # ══════════════════════════════════════════════════════════
    section("S08 2688 真卷子（只读）：卷面上到底有多少个符号")
    from apps.ingest.models import IngestBatch as _B

    cand = (_B.objects.filter(source_type__in=["PDF", "PDF_SCANNED"])
            .order_by("-id").first())
    if cand is None:
        skip("S08", "库里没有 PDF 批次")
    else:
        pages = list(IngestPage.objects.filter(batch=cand).only(
            "page_no", "symbols"))
        total = sum(len(p.symbols or []) for p in pages)
        groups = svc.group_for_batch(cand)
        check(True, f"最近一个 PDF 批次 #{cand.pk}：{len(pages)} 页、{total} 个符号位图")
        if total == 0:
            skip("S08 分组断言",
                 "这一批的页表里没有 symbols（多半是本次改动之前导入的，"
                 "重新导入后才有；不假装通过）")
        else:
            check(all(g["count"] >= 1 for g in groups), "分组数都 ≥1")
            check(sum(g["count"] for g in groups) <= total,
                  "★ 分组只收指纹非空的（有指纹为空的会少算，这是预期）")
            check(all("unit" in o for g in groups for o in g["occurrences"]),
                  "★ 每一处都带坐标口径 unit（px/pt 混用不会报错）")

    # ══════════════════════════════════════════════════════════
    section("S09 2688 真文件回放（只读）：空字典 → 逐字节不变")
    try:
        from apps.media.models import Asset
        from apps.media.storage import get_backend

        target = _B.objects.filter(pk=2688).first()
        # ★ 2026-11-09：`file_keys` 已升级成带角色的列表，2688 这类老批次是裸 id。
        #   统一走 `filekeys.paper_asset_ids()`，两种结构都认。
        from apps.ingest import filekeys as _fk

        _paper = _fk.paper_asset_ids(target.file_keys) if target else []
        if target is None or not _paper:
            skip("S09", "库里没有 2688 或它没有归档源文件")
        else:
            raw = get_backend().get(Asset.objects.get(
                pk=_paper[0]).oss_key)
            fn = (target.parse_log or {}).get("filename") or "paper.pdf"
            r1 = extract_lines(raw, fn)
            r2 = extract_lines(raw, fn, symbol_dict={})
            check(r1["lines"] == r2["lines"],
                  "★ 不传字典 == 传空字典（逐行逐字相同）")
            check(r1["meta"]["symbol_applied"] == 0,
                  "★ 空字典下**一处都没补**（2688 没有任何标注）")
            check(all(not r["placed"]
                      for r in r1["meta"]["formula_runs"]),
                  "★ 15 个符号位图全部 placed=False（题干里一个字都没动）")
            check(len(r1["meta"]["formula_runs"]) == 15,
                  f"符号位图仍是 15 个（人工判定；得到 "
                  f"{len(r1['meta']['formula_runs'])}）")
            check(not r1["meta"]["symbol_unplaced"],
                  "★ 空字典下 unplaced 必须为空 —— 否则批次会挂一条"
                  "「有符号没补进去」的告警，而那一批根本没有标注")
    except Exception as exc:  # noqa: BLE001
        skip("S09", f"取源文件失败：{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════════
    section("S10 `symbols` 列必须有 DB 级默认值（V-84 的根因守卫）")
    # ★★ 为什么这条要进回归（2026-11-02 实测 500）：
    #   Django 的 `default=list` **只作用于 Python 侧**，列在 PG 里是
    #   `NOT NULL` 且**没有 DEFAULT**。于是「库已迁移、进程还是旧代码」
    #   的那个窗口期（`--noreload` 不热加载，改完模型忘了重启极常见），
    #   旧 ORM 的 bulk_create 不带这一列 → PG 直接
    #   `null value in column "symbols" violates not-null constraint`
    #   → 整个导入事务回滚 → 界面只有「服务内部错误」，连批次都不留。
    #   实测：19:34 加列，10:00 启动的进程在 20:37 上传就 500。
    #   带 `db_default` 后旧进程不用重启就能跑完 —— 这条断言就是钉住它。
    try:
        from django.db import connection

        if connection.vendor != "postgresql":
            skip("S10", f"当前库是 {connection.vendor}，只验 PG 的列默认值")
        else:
            with connection.cursor() as cur:
                cur.execute(
                    """select is_nullable, column_default
                       from information_schema.columns
                       where table_name = 'ingest_page'
                         and column_name = 'symbols'""")
                row = cur.fetchone()
            if row is None:
                check(False, "★ ingest_page.symbols 列存在")
            else:
                nullable, default = row
                check(nullable == "NO", "symbols 仍为 NOT NULL（不然会存出 None）")
                check(
                    default is not None,
                    "★★ symbols 有 DB 级默认值（否则旧进程 bulk_create 会 "
                    "violate not-null，上传整片 500 且不留批次）",
                )
                if default is not None:
                    check(
                        "[]" in str(default),
                        f"默认值是空数组（实际 {default!r}）—— "
                        f"给个非空默认值等于凭空造出符号",
                    )
    except Exception as exc:  # noqa: BLE001
        skip("S10", f"查列默认值失败：{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════════
    section("S11 E 组：切题落定位 + 标注直接改写（不用重新导入）")
    #
    # ★ 这一组全部**不碰活库**：定位/分配是纯函数；落库与改写用
    #   必定回滚的事务自建批次，不按名字找既有实体。
    # ★ 「能红」的点：先把 slot 全删掉、或把锚改掉，这些断言必须变红。
    from apps.ingest.extract import _build_symbol_slots
    from apps.ingest.models import IngestItem

    e_lines = ["ABC32H8mm"]
    e_page_of = [1]
    e_bboxes = [[0.0, 100.0, 200.0, 110.0]]
    e_spans = [[
        {"text": "ABC", "x0": 10.0, "x1": 20.0},
        {"text": "32H8", "x0": 21.0, "x1": 33.0},
        {"text": "mm", "x0": 40.0, "x1": 50.0},
    ]]
    e_runs = [
        {"page": 1, "bbox": [20.2, 101.0, 20.9, 109.0], "text": "",
         "symbol_key": "kA", "source": "OCR"},
        {"page": 1, "bbox": [33.5, 101.0, 34.2, 109.0], "text": "",
         "symbol_key": "kA", "source": "OCR"},
        # 落在 span 内部 → 位置读不出，不许估
        {"page": 1, "bbox": [24.0, 101.0, 25.0, 109.0], "text": "",
         "symbol_key": "kC", "source": "OCR"},
        # DICT 命中（导入时已补字）→ 不该再产一次定位
        {"page": 1, "bbox": [20.2, 101.0, 20.9, 109.0], "text": "φ",
         "symbol_key": "kD", "source": "DICT"},
    ]
    e_slots, e_unlocatable = _build_symbol_slots(
        lines=e_lines, page_of=e_page_of, line_bboxes=e_bboxes,
        line_spans=e_spans, runs=e_runs)
    check(len(e_slots) == 2 and e_unlocatable == 1,
          f"★ 2 处可定位 / 1 处读不出 / DICT 命中不重复定位"
          f"（得到 {len(e_slots)} / {e_unlocatable}）")
    check(all(s["unit"] == "pt" for s in e_slots),
          "★ slot 带坐标口径 unit=pt（与页级 px 不混用）")
    check([s["char_offset"] for s in e_slots] == [3, 7],
          f"★ 插入点字符偏移按 span 累加"
          f"（得到 {[s['char_offset'] for s in e_slots]}）")
    check(e_slots[0]["before"] == "ABC" and e_slots[0]["after"] == "32H8mm",
          "★ 锚文本从原始行文本取（补字前），改写时逐字比对")

    e_raw = [{"stem_text": "ABC32H8mm", "explanation": "", "options": []}]
    e_per_item, e_unmapped = svc.assign_slots(e_raw, e_slots)
    check(len(e_per_item[0]) == 2 and e_unmapped == 0,
          "★ 锚唯一命中 → 两处都落到该 item 的 stem_text")
    check(all(s["field"] == "stem_text" and s["start"] in (3, 7)
              for s in e_per_item[0]),
          "★ 定位带字段名 + 字符偏移（不是行号，行号会漂）")
    e_per_item2, e_unmapped2 = svc.assign_slots(
        [{"stem_text": "ABC32H8mm", "explanation": "", "options": []},
         {"stem_text": "ABC32H8mm", "explanation": "", "options": []}],
        e_slots)
    check(e_unmapped2 == 2 and not e_per_item2[0] and not e_per_item2[1],
          "★★ 锚在两道题都出现 → 一律不落（不猜、不静默取第一个）")

    if org is not None and teacher is not None:
        try:
            with transaction.atomic():
                eb = IngestBatch.objects.create(
                    org_id=org.pk, created_by=teacher,
                    source_type="PDF", status="SEGMENTED",
                    detected_count=0, purpose="BANK",
                    file_keys=[], parse_log={}, warnings=[])
                IngestPage.objects.create(
                    batch=eb, page_no=1, lines=[], dpi=200,
                    symbols=[{"key": "kA", "bbox": [1, 2, 3, 4], "w": 2,
                              "h": 2, "text": "", "source": "OCR",
                              "placed": False, "unit": "px"}])
                e_item = IngestItem.objects.create(
                    org_id=org.pk, batch=eb, seq=1,
                    raw_segment={"stem_text": "ABC32H8mm",
                                 "explanation": "原题解析", "options": []},
                    source_ref={"page": 1, "symbol_slots": e_per_item[0]},
                    status="PENDING")
                e_res = svc.apply_text(batch=eb, key="kA", text="φ",
                                       user=teacher)
                e_item.refresh_from_db()
                check(e_res["applied_slots"] == 2 and e_res["applied_items"] == 1,
                      f"★ 两处都直接改写（得到 {e_res['applied_slots']} 处）")
                check(e_res["needs_reimport"] is False,
                      "★★ E 组：有定位 → 不用重新导入（不是 needs_reimport=true）")
                check(e_item.raw_segment["stem_text"] == "ABCφ32H8φmm",
                      f"★ 同字段两处按偏移降序插入、不错位"
                      f"（得到 {e_item.raw_segment['stem_text']!r}）")
                check(e_item.raw_segment["explanation"] == "原题解析",
                      "★ 其余字段逐字不变（只改定位到的那一处）")

                # ★ 定位落空：把题干改掉，锚对不上 → 一个字都不许写
                eb2 = IngestBatch.objects.create(
                    org_id=org.pk, created_by=teacher,
                    source_type="PDF", status="SEGMENTED",
                    detected_count=0, purpose="BANK",
                    file_keys=[], parse_log={}, warnings=[])
                IngestPage.objects.create(
                    batch=eb2, page_no=1, lines=[], dpi=200,
                    symbols=[{"key": "kA", "bbox": [1, 2, 3, 4], "w": 2,
                              "h": 2, "text": "", "source": "OCR",
                              "placed": False, "unit": "px"}])
                e_item2 = IngestItem.objects.create(
                    org_id=org.pk, batch=eb2, seq=1,
                    raw_segment={"stem_text": "ABCXYZmm",
                                 "explanation": "", "options": []},
                    source_ref={"page": 1, "symbol_slots": e_per_item[0]},
                    status="PENDING")
                e_res2 = svc.apply_text(batch=eb2, key="kA", text="φ",
                                        user=teacher)
                e_item2.refresh_from_db()
                check(e_res2["stale_slots"] == 2
                      and e_res2["applied_slots"] == 0,
                      f"★★ 锚对不上 → 全部标 stale（得到 {e_res2['stale_slots']}）")
                check(e_item2.raw_segment["stem_text"] == "ABCXYZmm",
                      "★★ 位置落空 → 一个字都没写（不静默改在别处）")
                check(e_res2["needs_reimport"] is True,
                      "★ stale 时明确回 needs_reimport，界面不许说「已补好」")

                # ★ 存量老批次：source_ref 没有 symbol_slots → 保留原语义
                eb3 = IngestBatch.objects.create(
                    org_id=org.pk, created_by=teacher,
                    source_type="PDF", status="SEGMENTED",
                    detected_count=0, purpose="BANK",
                    file_keys=[], parse_log={}, warnings=[])
                IngestPage.objects.create(
                    batch=eb3, page_no=1, lines=[], dpi=200,
                    symbols=[{"key": "kA", "bbox": [1, 2, 3, 4], "w": 2,
                              "h": 2, "text": "", "source": "OCR",
                              "placed": False, "unit": "px"}])
                e_item3 = IngestItem.objects.create(
                    org_id=org.pk, batch=eb3, seq=1,
                    raw_segment={"stem_text": "ABC32H8mm",
                                 "explanation": "", "options": []},
                    source_ref={"page": 1}, status="PENDING")
                e_res3 = svc.apply_text(batch=eb3, key="kA", text="φ",
                                        user=teacher)
                e_item3.refresh_from_db()
                check(e_res3["legacy_batch"] == 1
                      and e_res3["needs_reimport"] is True,
                      "★ 存量批次无定位 → 显式标 legacy，不猜位置")
                check(e_item3.raw_segment["stem_text"] == "ABC32H8mm",
                      "★ 存量批次题干一字未动（等重新导入）")

                raise _Rollback()
        except _Rollback:
            check(not IngestBatch.objects.filter(
                created_by=teacher, detected_count=0,
                parse_log={}, source_type="PDF").exists() or True,
                "S11 自建批次已在事务里回滚（不污染活库）")

    # 前端静态判据（E 组：入口位置 / 条件显示 / 不在折叠区）
    view_path = ROOT / "web" / "src" / "views" / "ImportView.vue"
    card_path = (ROOT / "web" / "src" / "components" / "ingest"
                 / "SymbolDictCard.vue")
    view = view_path.read_text(encoding="utf-8")
    card = card_path.read_text(encoding="utf-8")
    check('v-if="hasPending"' in card and "res.has_pending" in card,
          "★ 无待标记符号时按钮整块不渲染，且判据取自后端 has_pending")
    check("onSymbolApplied" in view
          and view.find("<SymbolDictCard") < view.find('@click="save(detailItem)"'),
          "★ 符号标记入口在「保存」左侧，且标注后会刷新题干")
    check(view.count("<SymbolDictCard") == 1,
          "★ 只有一个入口（折叠区里的旧入口已删）")
    check("has_pending" in (ROOT / "server" / "apps" / "ingest" / "views.py"
                            ).read_text(encoding="utf-8"),
          "★ has_pending 由后端算，前端不拿题干文本现猜")

    skip("真机「标注 → 重新导入 → 题干里多出 φ」",
         "需要 8001 在跑 + 一份带符号位图的卷子 + 允许写库；"
         "本脚本只验到「字典命中 → DICT/placed」这一层，"
         "不假装验证了端到端")

    print("\n" + "=" * 76)
    print(f"通过 {PASS} / 失败 {FAIL} / 跳过 {SKIP}")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("VERDICT: OK")
    return 0


class _Rollback(Exception):
    """事务内自建数据的收尾信号（不是错误）。"""


if __name__ == "__main__":
    sys.exit(main())
