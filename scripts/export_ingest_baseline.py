"""导出 / 比对批次 2688（或任意批次）的**当前判定基线**。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/export_ingest_baseline.py --batch 2688
    <py3.12> scripts/export_ingest_baseline.py --batch 2688 --diff artifacts/2688/baseline-20261103.json

为什么要有它
------------
改配图判据 / 切题判据之前，必须先有一份「改之前全批判成什么样」的底稿。
没有底稿就只剩两种结局：

  · 改完看界面「好像没变」——因为只有 44 题里错 3 题，肉眼扫不出来；
  · 改完发现「第 1 题不对了」——但说不清它是本来就错还是被这次改坏的。

★ 本脚本**只读**，不写库、不建数据、不调 `start_batch`。

它导什么
--------
1. **重算态**：从批次源文件重新抽取 → 跑当前判据链（`_assign_figure_ranges`
   + `bind_figures`）。这是「判据现在说什么」，与库里存了什么无关，
   因此**改前改后都可用同一条路径复现**，diff 才有意义。
2. **落库态**：`IngestItem.raw_segment` 里已存的 `qtype` 与
   `figures[].attach_point / method`。这是老师此刻在界面上看到的东西。

   ★ 两者必须同时导：只导落库态的话，老师手工改过归属的题会被算成
     「判据变了」；只导重算态则看不出存量数据会不会受影响。

三行数字怎么算（`--diff`）
--------------------------
需要金标准 `scripts/fixtures/figures/case_2688.json`（人工判定表）：

  变错       = 基线对、现在错      → 不为 0 即推翻既有规则，回去重做
  变对       = 基线错、现在对      → 本次修好的
  新增待确认 = 现在标 needs_review 而基线没标的图

★ 金标准缺失时不许默认 0：显式报「缺金标准，三行数字算不出来」。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from apps.ingest import figures as F  # noqa: E402
from apps.ingest import pipeline  # noqa: E402

GOLDEN_PATH = ROOT / "scripts" / "fixtures" / "figures" / "case_2688.json"


def golden_path_for(batch_id: int, override: str = "") -> Path:
    """金标准按批次推导（case_{batch}.json），`--golden` 显式指定优先。

    ★ R3：原实现把 2688 写死在 GOLDEN_PATH，4392 跑 `--vs-golden`
      会拿 2688 的人工表去对一批完全不同的题 —— 数字看着有结论，
      实际毫无意义。参数化后 4392 会如实报「缺金标准」
      （case_4392.json 不存在；本轮 D 组人工表尚待用户签字），
      而不是默认 0。
    """
    if override:
        return Path(override)
    return ROOT / "scripts" / "fixtures" / "figures" / f"case_{batch_id}.json"


#: 每图导出的字段（重算态与落库态共用同一套键名，便于 D2 交叉聚合）。
#: ★ R3 补：bbox / binding_method / auto_split（用户要求），以及
#:   source / needs_review / attach_debug / montage_blocks。
#: ★ 字段缺失一律如实写 null 并在 meta.field_notes 记数，不许
#:   `or []` / `or ""` 把「没有」伪装成「有」。
FIG_KEYS = ("page", "bbox", "attach_point", "binding_method", "confidence",
            "auto_split", "source", "needs_review", "attach_debug",
            "montage_blocks", "montage_candidate", "method")


# ══════════════════════════════════════════════════════════════════
#  采集
# ══════════════════════════════════════════════════════════════════


def _load_batch(batch_id: int):
    from apps.ingest.models import IngestBatch, IngestItem
    from apps.media.models import Asset
    from apps.media.storage import get_backend

    batch = IngestBatch.objects.filter(pk=batch_id).first()
    if batch is None:
        raise SystemExit(f"批次 {batch_id} 不存在（不许拿别的批次顶替）")
    # ★ 2026-11-09：`file_keys` 已升级成「带角色的列表」，取源文件走 filekeys
    from apps.ingest import filekeys as _fk

    keys = _fk.paper_asset_ids(batch.file_keys)
    asset = Asset.objects.filter(pk=keys[0]).first() if keys else None
    if asset is None:
        raise SystemExit(f"批次 {batch_id} 的源文件 asset 缺失：{keys[:1]}")
    try:
        raw = get_backend().get(asset.oss_key)
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(
            f"源文件读不到：{exc}（ZF_STORAGE_ROOT 设对了吗）") from exc

    from apps.ingest import extract

    filename = (batch.parse_log or {}).get("filename") or "paper.pdf"
    meta = extract.extract_lines(raw, filename)["meta"]

    persisted: dict[str, dict] = {}
    for it in IngestItem.objects.filter(batch=batch).order_by("seq"):
        seg = it.raw_segment or {}
        p = int(seg.get("page") or 1)
        # ★ R3：options 真读。原实现在 rows_src 里硬编码 options=[]，
        #   会让所有选择题都满足 figures._options_blank_choice。
        #   这里保留 None 表示「库里没有这个键」，由 collect() 记
        #   options_missing；不许 `or []` 把「缺」伪装成「空」。
        opts = seg.get("options")
        figs = []
        for i, f in enumerate(seg.get("figures") or []):
            if not isinstance(f, dict):
                continue
            dbg_raw = f.get("attach_debug")
            dbg = dbg_raw if isinstance(dbg_raw, dict) else {}
            figs.append({
                "index": i,
                # ★ 图自身的 page/bbox 一律取库里原值：老师手工挂的图
                #   （4392 printed=5）是 page=null / bbox=null，不许用
                #   题目页/坐标回退把它伪装成有坐标。
                "page": f.get("page"),
                "bbox": f.get("bbox"),
                "attach_point": f.get("attach_point"),
                "binding_method": f.get("binding_method"),
                # 落库态真实字段名是 binding_confidence（旧代码读
                # f.get("confidence") 恒为 None）→ 映射到统一键名。
                "confidence": _f(f.get("binding_confidence")),
                # 落库态 figures 顶层没有 auto_split；部分图在
                # attach_debug.auto_split 记了结果（如 NOT_READY_NO_LABEL）。
                "auto_split": (f["auto_split"] if "auto_split" in f
                               else dbg.get("auto_split")),
                # 两态的图记录都没有名为 source 的字段（见 meta.field_notes）
                "source": f.get("source"),
                "needs_review": f.get("needs_review"),
                "attach_debug": f.get("attach_debug"),
                "montage_blocks": f.get("montage_blocks"),
                "montage_candidate": dbg.get("montage_candidate"),
                "method": f.get("binding_method"),
            })
        persisted[f"p{p}#{it.seq}"] = {
            "seq": it.seq, "page": p,
            "qtype": seg.get("qtype") or "",
            "kind": seg.get("kind") or "single",
            "printed_seq": seg.get("printed_seq"),
            "stem_head": (seg.get("stem_text") or "")[:40],
            "options": opts,
            "figures": figs,
        }
    return batch, asset, meta, persisted


def _f(v):
    try:
        return round(float(v), 4)
    except (TypeError, ValueError):
        return None


def _split_probe(*, img, img_index, binding, rows, meta, blk) -> dict:
    """只读探测「这张图会不会被拆、按哪种判据拆」。

    ★ 调的是 `pipeline._split_decision()` —— 与真正执行拆分的
      `_maybe_auto_split()` **同一份判据**。这里不切图、不上传 asset，
      所以导出基线是**纯读**（`auto_split_executed` 恒 False）。
    ★ 探不出来不许写 None 了事：写 `PROBE_FAILED` + 原因，否则
      「没拆」与「没测」在 diff 里长得一样（本项目的典型静默降级）。
    """
    attach = str(binding.get("attach_point") or "")
    if attach != "OPTIONS":
        return {"kind": None, "blocks": 0, "reason": ""}
    data = img.get("data")
    if not data:
        return {"kind": "PROBE_NO_DATA", "blocks": 0,
                "reason": "image 无 data（未渲染）"}
    idx = binding.get("item_index")
    try:
        import io

        from PIL import Image

        from apps.ingest.pages import split_blocks

        im = Image.open(io.BytesIO(data))
        kind, n, reason = pipeline._split_decision(
            item=rows[int(idx)] if idx is not None else {},
            meta=meta, img=img, im=im, attach=attach,
            block_count=int(blk[img_index]) if img_index < len(blk) else 0)
        blocks = n
        if kind == "AUTO_SPLIT":
            # 空白带切几块要真算（纯几何，不落库）
            try:
                blocks = len(split_blocks(im))
            except Exception as exc:  # noqa: BLE001
                return {"kind": "PROBE_FAILED", "blocks": 0,
                        "reason": f"split_blocks: {type(exc).__name__}: {exc}"[:160]}
        return {"kind": kind, "blocks": blocks, "reason": reason}
    except Exception as exc:  # noqa: BLE001
        return {"kind": "PROBE_FAILED", "blocks": 0,
                "reason": f"{type(exc).__name__}: {exc}"[:160]}


def collect(batch_id: int, *, legacy_empty_options: bool = False) -> dict:
    """导出某批的重算态 + 落库态。

    ★ `legacy_empty_options=True` 只为一件事：**与 2026-11-03 的旧基线对齐输入**。
      旧版导出脚本在 `rows_src` 里硬编码 `options=[]`，于是每个选择题都被
      `figures._options_blank_choice` 当成「选项无文字」，图会被按位置挂到
      OPTION_x 上。拿真读 options 的新基线去比旧基线，diff 里会冒出一片
      「OPTION_C → STEM」，那是**输入不同**，不是判据变了。
      所以要比「代码改动有没有改变判定」，必须两边喂同一份输入。
    """
    batch, asset, meta, persisted = _load_batch(batch_id)

    # 重算要的是「题块在页上的位置」——取切题产物 `raw_segment.bbox`，
    # 与 `verify_ingest_figure_montage.run_golden` 同一口径
    # （不重新切一遍：本脚本要测的是**配图/题型判据**，不是切题本身）。
    from apps.ingest.models import IngestItem

    bb_by_seq: dict[int, list] = {}
    for it in IngestItem.objects.filter(batch=batch).only("seq", "raw_segment"):
        bb = (it.raw_segment or {}).get("bbox")
        if bb and len(bb) == 4:
            bb_by_seq[it.seq] = [float(v) for v in bb]

    rows_src = []
    options_missing = 0   # 库里根本没有 options 键（或为 None）的题数
    options_empty = 0     # options 真实存在且为 [] 的题数（卷面无选项行）
    for key in sorted(persisted, key=lambda k: persisted[k]["seq"]):
        p = persisted[key]
        bb = bb_by_seq.get(p["seq"])
        if not bb:
            continue
        opts = p["options"]
        if isinstance(opts, list):
            row_opts = opts
            if not opts:
                options_empty += 1
        else:
            # ★ 读不到就如实留空并在 meta 记数，不许 `or []` 掩盖。
            row_opts = []
            options_missing += 1
        if legacy_empty_options:
            # ★ 见 collect() 文档：只为与 1103 旧基线对齐输入，产物文件名必须带
            #   `legacyinput`，不许当作正常基线使用。
            row_opts = []
        rows_src.append({
            "page": p["page"], "bbox": bb, "y0": float(bb[1]),
            "source_line": -1, "line_end": -1,
            "printed_seq": p["printed_seq"] or p["seq"],
            "kind": p["kind"], "qtype": p["qtype"], "options": row_opts,
            "_seq": p["seq"], "_key": key,
        })

    if not rows_src:
        raise SystemExit("没有任何题带 bbox，基线导不出来（切题产物缺失）")

    cuts = pipeline._page_column_cuts(
        [dict(r) for r in rows_src], meta.get("page_widths") or {},
        figures=meta.get("images"))
    rows = pipeline._assign_figure_ranges(
        [dict(r) for r in rows_src], meta.get("page_heights") or {},
        page_widths=meta.get("page_widths") or {}, page_cuts=cuts)
    blk = pipeline._figure_block_counts(meta["images"])
    bnd, issues = F.bind_figures(
        meta["images"], captions=meta.get("captions") or [],
        option_labels=meta.get("option_labels") or [], items=rows,
        page_heights=meta.get("page_heights") or {}, page_cuts=cuts,
        block_counts=blk)

    recomputed: dict[str, list[dict]] = {}
    for i, b in enumerate(bnd):
        idx = b.get("item_index")
        img = meta["images"][i] or {}
        debug_raw = b.get("debug")
        debug = debug_raw if isinstance(debug_raw, dict) else {}
        split = _split_probe(img=img, img_index=i, binding=b, rows=rows_src,
                             meta=meta, blk=blk)
        rec = {
            "image_index": i,
            "page": int(img.get("page") or 0),
            "bbox": img.get("bbox"),
            "attach_point": str(b.get("attach_point") or ""),
            "binding_method": str(b.get("method") or ""),
            "method": str(b.get("method") or ""),
            "confidence": _f(b.get("confidence")),
            # ★★ R3-补（2026-11-04）：`auto_split` 原来是 **恒 None** ——
            #   导出脚本只跑 `bind_figures`，从不跑 `pipeline._maybe_auto_split`，
            #   而「拆/不拆」正是在后者里决定的。于是基线对「拆分判据」完全
            #   无覆盖，diff 写「变错 0」也只证明了归属判据没变。
            #   现在调 `pipeline._split_decision()`（纯决策，不切图不上传），
            #   如实写 决策结果；`auto_split_executed=False` 说明**没有真的拆**。
            "auto_split": split["kind"],
            "auto_split_blocks": split["blocks"],
            "auto_split_reason": split["reason"],
            "auto_split_executed": False,
            # meta.images 无 source 字段 → None（见 meta.field_notes）。
            "source": img.get("source"),
            "needs_review": bool(b.get("needs_review")),
            "attach_debug": b.get("debug"),
            "montage_blocks": int(blk[i]) if i < len(blk) else 0,
            "montage_candidate": bool(debug.get("montage_candidate")),
        }
        if idx is None:
            rec["item_key"] = ""
            recomputed.setdefault("", []).append(rec)
            continue
        key = rows_src[int(idx)]["_key"]
        rec["item_key"] = key
        recomputed.setdefault(key, []).append(rec)

    out_items = []
    for key in sorted(persisted, key=lambda k: persisted[k]["seq"]):
        p = dict(persisted[key])
        p["key"] = key
        p["figures_recomputed"] = recomputed.get(key, [])
        p["figures_persisted"] = p.pop("figures")
        out_items.append(p)

    n_recomputed = sum(len(i["figures_recomputed"]) for i in out_items)
    n_persisted = sum(len(i["figures_persisted"]) for i in out_items)
    persist_figs = [f for i in out_items for f in i["figures_persisted"]]
    # 落库态每个新字段「不存在或为 null」的图数 → 如实标注，不静默降级
    missing = {
        k: sum(1 for f in persist_figs if k not in f or f[k] is None)
        for k in ("bbox", "page", "binding_method", "confidence",
                  "auto_split", "source", "needs_review", "attach_debug",
                  "montage_blocks")
    }
    return {
        "meta": {
            "batch": batch_id,
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "asset": asset.pk,
            "filename": (batch.parse_log or {}).get("filename") or "",
            "item_count": len(out_items),
            # ★ 保留原字段（现有输出格式）= 重算态图数，不是落库态图数。
            "figure_total": n_recomputed,
            "options_missing": options_missing,
            "options_empty": options_empty,
            "options_mode": ("LEGACY_EMPTY（仅为与旧基线对齐输入，"
                             "不代表当前判据）"
                             if legacy_empty_options else "REAL（真读选择题选项）"),
            # ★ R3：两种口径各自的来源与数值，都导出，不许静默取一个。
            "figure_count": {
                "recomputed": {
                    "value": n_recomputed,
                    "source": ("重算态：源 PDF extract_lines(meta.images) → "
                               "bind_figures 成功绑定到题的图数"),
                    "source_images": len(meta["images"]),
                },
                "persisted": {
                    "value": n_persisted,
                    "source": ("落库态：Σ len(IngestItem.raw_segment.figures)"
                               "（只读 SELECT）"),
                },
                "note": (
                    "两个口径来源不同、不可互相替代：重算态是本次代码"
                    "从源 PDF 重抽并绑定的图集，落库态是历史入库/人工"
                    "调整后实际存在题上的图集。逐题常见双向差异"
                    "（落库>重算 与 落库<重算 同时存在），不是同一集合"
                    "的两种计数。旧基线 meta.figure_total=34 属重算态，"
                    "不代表落库态。"
                ),
            },
            "field_notes": {
                "source": ("重算态 meta.images 与落库态 raw_segment.figures "
                           "均无名为 source 的字段（落库态只有 "
                           "source_page/source_seq）→ 该键如实为 null"),
                "auto_split": ("重算态 = `pipeline._split_decision()` 的**决策**"
                               "结果（NONE / AUTO_SPLIT / EVEN_SPLIT / "
                               "SKIPPED_EVEN_GATE），不执行、不传 asset，"
                               "`auto_split_executed` 恒 False；落库态 figures "
                               "顶层无该字段，仅部分图在 attach_debug.auto_split "
                               "记结果（4392 为 NOT_READY_NO_LABEL）"),
                "confidence": ("落库态真实字段名为 binding_confidence，已映射到"
                               "统一键名 confidence；重算态用 bind_figures.confidence"),
                "binding_method": ("落库态字段名即 binding_method；重算态由"
                                   "bind_figures.method 映射"),
                "page_bbox": ("老师手工挂的图（4392 printed=5）page/bbox 为 "
                              "null，如实保留，不回退到题目页/坐标"),
                "persisted_missing": missing,
            },
            "issues": list(issues or [])[:20],
        },
        "items": out_items,
    }


# ══════════════════════════════════════════════════════════════════
#  比对
# ══════════════════════════════════════════════════════════════════


def _attaches(item: dict, field: str) -> list[str]:
    return [f.get("attach_point") or "" for f in item.get(field) or []]


def vs_golden(now: dict, golden: dict | None) -> int:
    """★ 当前判据 **直接对账人工金标准**（不依赖任何历史基线）。

    为什么需要这条路：`--diff` 的三行数字要一份「改之前」的基线，
    而那份基线一旦丢失（实测：被 `--diff` 自己覆盖，且未入 git），
    三行数字就**永远算不出来** —— 而配图判据还得继续改。
    金标准（人工判定表）是**独立**于代码与基线的第三份真值，
    拿它直接对账不需要历史，任何时候都能跑。

    输出的是「现在错几题」，不是「变错几题」—— 两者不可混称。
    """
    if golden is None:
        print("★★ 对账算不出来：缺金标准 "
              f"{GOLDEN_PATH}（不许默认 0）")
        return 0
    gold_by = {c["key"]: c for c in golden.get("questions", [])}
    wrong: list[str] = []
    right = 0
    review = 0
    for it in now["items"]:
        key = it["key"]
        case = gold_by.get(key)
        review += sum(1 for f in it["figures_recomputed"]
                      if f.get("needs_review"))
        if case is None:
            continue
        expect = list(case.get("expect") or [])
        got = _attaches(it, "figures_recomputed")
        if got == expect:
            right += 1
        else:
            wrong.append(f"{key}: 期望 {'/'.join(expect) or '—'}，"
                         f"实得 {'/'.join(got) or '—'}")
    total = right + len(wrong)
    print("=" * 76)
    print(f"当前判据 vs 人工金标准 · 批次 {now['meta']['batch']}")
    print("-" * 76)
    print(f"  与金标准一致 = {right} / {total} 题")
    if wrong:
        print(f"  不一致 {len(wrong)} 题：")
        for w in wrong[:40]:
            print(f"    · {w}")
        if len(wrong) > 40:
            print(f"    …另有 {len(wrong) - 40} 题")
    print(f"  标待确认的图 = {review} 张")
    print("-" * 76)
    print("  ── 三行数字（改前基线已不可得，按金标准直接对账）──")
    print(f"     变错       = —（无改前基线，算不出来，不许填 0）")
    print(f"     变对       = —（同上）")
    print(f"     现在错     = {len(wrong)}")
    print(f"     新增待确认 = {review}")
    print("=" * 76)
    return 1 if wrong else 0


def diff(base: dict, now: dict, golden: dict | None) -> int:
    now_by = {i["key"]: i for i in now["items"]}
    gold_by = {c["key"]: c for c in (golden or {}).get("questions", [])}

    changed: list[str] = []
    broke: list[str] = []
    fixed: list[str] = []
    new_review = 0

    for it in base["items"]:
        key = it["key"]
        cur = now_by.get(key)
        if cur is None:
            changed.append(f"{key} 现在没有这一题")
            continue
        a0, a1 = _attaches(it, "figures_recomputed"), _attaches(
            cur, "figures_recomputed")
        q0 = it.get("qtype") or ""
        q1 = cur.get("qtype") or ""
        if a0 == a1 and q0 == q1:
            continue
        changed.append(
            f"{key}: 题型 {q0 or '—'}→{q1 or '—'}；"
            f"归属 {'/'.join(a0) or '—'} → {'/'.join(a1) or '—'}")
        case = gold_by.get(key)
        if case is None:
            continue
        expect = list(case.get("expect") or [])
        if a0 == expect and a1 != expect:
            broke.append(f"{key}: {'/'.join(expect)} → {'/'.join(a1) or '—'}")
        elif a0 != expect and a1 == expect:
            fixed.append(f"{key}: {'/'.join(a0) or '—'} → {'/'.join(expect)}")

    for cur in now["items"]:
        cnt = sum(1 for f in cur["figures_recomputed"] if f.get("needs_review"))
        b = next((i for i in base["items"] if i["key"] == cur["key"]), None)
        if b is None:
            continue
        bcnt = sum(1 for f in b["figures_recomputed"] if f.get("needs_review"))
        if cnt > bcnt:
            new_review += cnt - bcnt

    print("=" * 76)
    print(f"基线 {base['meta']['exported_at']}  现在 "
          f"{now['meta']['exported_at']}  批次 {now['meta']['batch']}")
    print("-" * 76)
    if changed:
        print(f"变化 {len(changed)} 处：")
        for c in changed[:40]:
            print(f"  · {c}")
        if len(changed) > 40:
            print(f"  …另有 {len(changed) - 40} 处")
    else:
        print("变化 0 处：判据输出逐题一致。")
    print("-" * 76)
    if golden is None:
        print("★★ 三行数字算不出来：缺金标准 "
              f"{GOLDEN_PATH}（不许默认 0）")
        return 0
    print("  ── 金标准三行数字 ──")
    print(f"     变错       = {len(broke)}")
    print(f"     变对       = {len(fixed)}")
    print(f"     新增待确认 = {new_review}")
    for b in broke:
        print(f"       ✗变错 {b}")
    print("=" * 76)
    return 1 if broke else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=2688)
    ap.add_argument("--out", default="")
    ap.add_argument(
        "--legacy-empty-options", action="store_true",
        help=("把选择题选项强制当空（复现 1103 旧基线的输入）。"
              "只为等输入对照，产物名请带 legacyinput"))
    ap.add_argument("--diff", default="", help="与指定的基线文件比对")
    ap.add_argument(
        "--vs-golden", action="store_true",
        help="不比历史基线，直接用人工金标准对账（基线丢失时用它）")
    ap.add_argument(
        "--golden", default="",
        help="金标准路径（默认按批次推导 case_{batch}.json）")
    args = ap.parse_args()

    # ★ R3：GOLDEN_PATH 参数化 —— 4392 不再误用 2688 的人工表对账。
    global GOLDEN_PATH
    GOLDEN_PATH = golden_path_for(args.batch, args.golden)

    snap = collect(args.batch, legacy_empty_options=args.legacy_empty_options)

    if args.vs_golden:
        golden = (json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
                  if GOLDEN_PATH.exists() else None)
        return vs_golden(snap, golden)

    # ★★ `--diff` 时**不写**基线文件（2026-11-03 修）：
    #   原实现是先导出到默认路径、再拿刚写的文件当基线比对 ——
    #   而默认路径正是 `--diff` 通常指向的那一份，于是
    #   「基线」被本次运行自己覆盖，diff 永远是「变化 0 处 · 三行数字全 0」。
    #   这不是数字好看，是**比了个寂寞**：真改坏了也照样报 0。
    #   实测踩到：2688 的 18:15 基线被这次命令覆盖，且未入 git、无副本，
    #   改前那一份**再也拿不回来**。
    #   ★ 要导出就显式给 `--out`（或什么都不给，走默认路径）；
    #     要比对就只给 `--diff`，脚本只读不写。
    if args.diff and not args.out:
        base = json.loads(Path(args.diff).read_text(encoding="utf-8"))
        golden = (json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
                  if GOLDEN_PATH.exists() else None)
        return diff(base, snap, golden)

    if args.out:
        out = Path(args.out)
    else:
        day = datetime.now().strftime("%Y%m%d")
        out = ROOT / "artifacts" / str(args.batch) / f"baseline-{day}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snap, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"已导出 → {out}")
    print(f"  题 {snap['meta']['item_count']} 道，"
          f"图 {snap['meta']['figure_total']} 张")
    print(f"  双口径：重算态 {snap['meta']['figure_count']['recomputed']['value']} 张 / "
          f"落库态 {snap['meta']['figure_count']['persisted']['value']} 张"
          f"（来源见 meta.figure_count）")

    if args.diff:
        base = json.loads(Path(args.diff).read_text(encoding="utf-8"))
        golden = (json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
                  if GOLDEN_PATH.exists() else None)
        return diff(base, snap, golden)
    return 0


if __name__ == "__main__":
    sys.exit(main())
