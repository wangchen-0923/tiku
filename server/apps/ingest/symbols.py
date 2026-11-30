"""行内**符号字典**（P5）：标注一次，全批复用。

★★ 为什么需要这一层（批次 2688 实测）：

    卷面上的 φ / ≤ / ▽ 这类符号是**内嵌位图**，不是文本。它们有三个特点，
    合起来使得「自动认」这条路走不通：

      ① 落在页面上的尺寸只有 5×8 pt，内在却是 45×69 px —— 用「图小就丢」
         的判据（`MIN_IMAGE_PX`）拦不住，用 `get_image_info` 又会把它当配图；
      ② RapidOCR 做的是**文字行**识别，单个被压到 5pt 的图形符号不在它的
         能力范围内：15 张实测 13 张空、2 张猜成 `1` 和 `m`；
      ③ 猜错的代价比认不出高 —— 老师看不出哪个字是模型猜的，而题干是
         命题规范的 ground truth。

    所以这里换一条路：**按位图指纹分组，老师标注一次**。同一个 φ 在一张
    卷子里出现十几次、下一份卷子还会再出现，而它的字节是不变的。
    标注结果落在 `ingest_symbol`（`org + symbol_key` 唯一），下次导入
    通过 `extract_lines(symbol_dict=...)` 直接命中，连 OCR 都不调。

★ 与 `apps/figure` 的关系：那边管的是「一张底图上标 A/B 两点」的
  **出题标注**（`FigureAnnotation`，坐标归一化 0~1）。符号字典是
  **识别用的词表**，与某张底图无关、与某次出题无关，所以不放那边。

★ 跨机构不共享：各校用的符号体系不同（机械 φ、电气 ▽、建筑 ⊥），
  共享会让「❑」在一个学校是「同一平面」、在另一个学校是「剖切」。
"""

from __future__ import annotations

import logging
from typing import Any

from apps.ingest.models import IngestPage, IngestSymbol

logger = logging.getLogger(__name__)

#: 符号文本上限。与 `IngestSymbol.text` 的 `max_length` 同值。
SYMBOL_TEXT_MAX = 32


def load_dict(org_id: int) -> dict[str, str]:
    """取本机构的符号字典（`symbol_key` → 文本），给 `extract_lines` 用。

    ★ 返回**普通 dict**、不惰性查库：一次导入只该查一次，逐个符号查库会在
      40 页的卷子上打出几百次 SELECT，而且没有任何一条能单独缓存。
    ★ 只取 `text` 非空的：空串代表「标过但标成了空」，等于没标，
      混进字典会让 `_ocr_inline_formulas` 判成命中然后给出空文本。
    """
    rows = (IngestSymbol.objects
            .filter(org_id=org_id)
            .exclude(text="")
            .values_list("symbol_key", "text"))
    return {str(k): str(v) for k, v in rows if k}


def _occurrences(batch) -> list[dict[str, Any]]:
    """把各页的 `symbols` 摊平成一个列表（带页码）。"""
    out: list[dict[str, Any]] = []
    for page in IngestPage.objects.filter(batch=batch).only("page_no", "symbols"):
        for s in (page.symbols or []):
            if not isinstance(s, dict):
                continue
            out.append({**s, "page": page.page_no})
    return out


def group_for_batch(batch) -> list[dict[str, Any]]:
    """按 `key` 分组，附上字典里的写法。给校对页的「符号」卡片用。

    返回 `[{key, count, text, source, annotated, occurrences:[{page,bbox}]}]`。

    ★ 按 `count` 降序：出现十几次的那个符号值得老师先处理，
      只出现一次的可能只是某个装饰字符（不值得为它建字典条目）。
    ★ `annotated` 取自**字典表**而不是页上的 `text`：页上的 `text` 是
      上一次导入时的快照，字典才是当下的真值。两者不一致时以字典为准，
      `stale=True` 提示这一批是标注之前导入的（重新导入才会补字）。
    """
    text_map = load_dict(batch.org_id)
    buckets: dict[str, dict[str, Any]] = {}
    for occ in _occurrences(batch):
        key = str(occ.get("key") or "")
        if not key:
            # 取不到指纹的（`_symbol_key` 返回空串）：不按空串合并，
            # 否则全卷「无法分组」的符号会变成一个 30 处的假分组。
            continue
        b = buckets.setdefault(key, {
            "key": key, "count": 0, "text": "", "source": "",
            "annotated": key in text_map, "stale": False,
            "occurrences": [],
        })
        b["count"] += 1
        unit = str(occ.get("unit") or "")
        if not unit:
            # ★ 存量页表（本次改造之前导入的）没有 unit 字段。不能悄悄当 px：
            #   那条 bbox 可能是 PDF 点，按 px 换算会把定位算到别处去。
            #   显式标 unknown + 日志写清缺什么证据，界面按 unknown 处理。
            unit = "unknown"
            logger.warning(
                "符号位图缺坐标口径 batch=%s page=%s key=%s："
                "按 unknown 处理，不按 px 换算（存量页表）",
                batch.pk, occ.get("page"), key[:8])
        b["occurrences"].append({
            "page": occ.get("page"), "bbox": occ.get("bbox"),
            "text": occ.get("text") or "",
            "unit": unit,
        })
        if not b["text"] and occ.get("text"):
            b["text"] = str(occ["text"])
            b["source"] = str(occ.get("source") or "")
    for b in buckets.values():
        if b["annotated"]:
            b["text"] = text_map[b["key"]]
            # 页上快照与字典不一致 = 这批是标注前导入的，字还没补进题干
            b["stale"] = any(o["text"] != b["text"] for o in b["occurrences"])
    return sorted(buckets.values(), key=lambda x: (-x["count"], x["key"]))


#: 允许「按定位直接改写」的字段白名单。★ 新增字段必须登记：
#:   不登记 = 明明有 slot 也读不到文本，静默变成「位置落空」，不报错。
_SLOT_FIELDS = ("stem_text", "explanation", "group_title")


def _iter_slot_text(raw: dict[str, Any]):
    """产出 `(field, option_index, text)`；选项用下标定位，不拼字符串路径。"""
    for f in _SLOT_FIELDS:
        yield f, None, str(raw.get(f) or "")
    for i, opt in enumerate(raw.get("options") or []):
        if isinstance(opt, dict):
            yield "options", i, str(opt.get("content_text") or "")


def _slot_get(raw: dict[str, Any], field: str,
              option_index: int | None) -> str | None:
    if field == "options":
        opts = raw.get("options") or []
        i = int(option_index or 0)
        if 0 <= i < len(opts) and isinstance(opts[i], dict):
            return str(opts[i].get("content_text") or "")
        return None
    return str(raw.get(field) or "")


def _slot_set(raw: dict[str, Any], field: str,
              option_index: int | None, text: str) -> None:
    if field != "options":
        raw[field] = text
        return
    opts = list(raw.get("options") or [])
    i = int(option_index or 0)
    if not (0 <= i < len(opts) and isinstance(opts[i], dict)):
        raise ValueError(f"符号定位指向不存在的选项下标 {i}")
    opt = dict(opts[i])
    opt["content_text"] = text
    opts[i] = opt
    raw["options"] = opts


def assign_slots(raw_items: list[dict[str, Any]],
                 slots: list[dict[str, Any]]) -> tuple[list[list[dict]], int]:
    """把切题阶段算出的插入点分配到**具体 item 的具体字段**（E 组）。

    返回 `(per_item, unmapped)`：`per_item[i]` 落到第 i 个 raw item。

    ★ 分配判据是「锚文本在全批文本字段里**唯一命中**」，不是 `line_index`：
      题组材料摘除、分栏重排之后行号会漂，锚文本不会。
    ★ 命中 0 处 / 命中多处 / 同一字段里出现两次 → 一律不分配，计
      `unmapped`。宁可让界面标「位置待确认」，也不许猜一个位置把字
      插进别的题里（猜错而且不报错，是最贵的一族）。
    ★ 落库结构：`{key, page, bbox, unit, field, option_index, start,
      before, after, applied}`。`start` 是**插入点**字符偏移（符号位图
      本身不占字符，所以不是替换区间）。
    """
    per_item: list[list[dict]] = [[] for _ in raw_items]
    unmapped = 0
    for s in slots:
        before = str(s.get("before") or "")
        after = str(s.get("after") or "")
        anchor = before + after
        if not anchor:
            unmapped += 1
            continue
        hits: list[tuple | None] = []
        for idx, raw in enumerate(raw_items):
            for field, oi, text in _iter_slot_text(raw):
                pos = text.find(anchor)
                if pos < 0:
                    continue
                # 同一字段里出现两次也算歧义，不许取第一个
                hits.append(None if text.find(anchor, pos + 1) >= 0
                            else (idx, field, oi, pos + len(before)))
        real = [h for h in hits if h is not None]
        if len(hits) != 1 or len(real) != 1:
            unmapped += 1
            continue
        idx, field, oi, start = real[0]
        per_item[idx].append({
            "key": str(s.get("key") or ""),
            "page": s.get("page"),
            "bbox": s.get("bbox"),
            "unit": str(s.get("unit") or "unknown"),
            "field": field,
            "option_index": oi,
            "start": start,
            "before": before,
            "after": after,
            "applied": False,
        })
    return per_item, unmapped


def apply_text(*, batch, key: str, text: str, user=None) -> dict[str, Any]:
    """标注一个符号：写字典 + 回填页表 + **按定位直接改写本批题干**（E 组）。

    返回 `{key, text, created, occurrences, pages, needs_reimport,
    applied_items, applied_slots, stale_slots, legacy_batch}`。

    ★★ E 组（2026-11-03）改了原有语义。以前只回填页表、明确回
      `needs_reimport=true` 让老师重新导入；现在切题阶段已把每个符号的
      插入点落到 `IngestItem.source_ref.symbol_slots`（字段 + 字符偏移 +
      左右锚文本），标注时按这个定位**直接改写对应那一处**，不用重新导入。
    ★ 改写带两道保护，与 OCR 校对「过期建议 → 409」同族：
      · 只改定位到的那一处，不做全文替换；同一字段多处按 `start` 降序插入，
        避免前面的插入把后面的偏移挪走；
      · 当前文本在插入点左右的锚与落库时不一致 → 标 `stale`，
        **一个字都不改**，并让响应明确说「N 处位置已变，未改字」。
    ★ 存量兼容：老批次 `source_ref` 里没有 `symbol_slots`，不许猜位置。
      保留原语义 `needs_reimport=true`，并在响应里标 `legacy_batch=1`。
    ★ `uses` 是累加，不是覆盖（「标注一次帮到 N 处」要能一直累上去）。
    """
    clean = (text or "").strip()[:SYMBOL_TEXT_MAX]
    if not clean:
        raise ValueError("符号文本不能为空")
    if not key:
        raise ValueError("缺少符号指纹")

    obj, created = IngestSymbol.objects.update_or_create(
        org_id=batch.org_id, symbol_key=key,
        defaults={"text": clean,
                  "created_by": user if getattr(user, "pk", None) else None},
    )

    # 回填本批页表里同 key 的出现处的 `text`（不改题干，见 docstring）
    pages_hit = 0
    occ_hit = 0
    for page in IngestPage.objects.filter(batch=batch):
        marks = page.symbols or []
        changed = False
        for s in marks:
            if isinstance(s, dict) and str(s.get("key") or "") == key:
                s["text"] = clean
                s["source"] = "DICT"
                occ_hit += 1
                changed = True
        if changed:
            page.symbols = marks
            page.save(update_fields=["symbols"])
            pages_hit += 1

    if occ_hit:
        IngestSymbol.objects.filter(pk=obj.pk).update(
            uses=obj.uses + occ_hit)

    # ══════════════════════════════════════════════════════════
    #  E 组：按切题时落库的插入点直接改写本批题干（带 stale 闸门）
    # ══════════════════════════════════════════════════════════
    from apps.ingest.models import IngestItem

    applied_items = 0
    applied_slots = 0
    stale_slots = 0
    has_locator = False
    for item in IngestItem.objects.filter(batch=batch).only(
            "id", "raw_segment", "source_ref"):
        ref = dict(item.source_ref or {})
        item_slots = ref.get("symbol_slots")
        if not isinstance(item_slots, list):
            # 存量批次：没有定位信息。不猜、不改字，只标记（见 legacy_batch）。
            continue
        has_locator = has_locator or bool(item_slots)
        targets = [s for s in item_slots
                   if isinstance(s, dict)
                   and str(s.get("key") or "") == key
                   and not s.get("applied")]
        if not targets:
            continue
        raw = dict(item.raw_segment or {})
        changed = False
        # ★★ 先在**原始文本**上把每个 slot 的锚校验完，再统一插入：
        #   边插边校验会让后面插入的字混进前面 slot 的右锚，把本来
        #   正确的位置误判成 stale（不报错，只是少补一个字）。
        checked: list[tuple[dict, str, int | None, int]] = []
        for s in targets:
            field = str(s.get("field") or "")
            oi = s.get("option_index")
            cur = _slot_get(raw, field, oi)
            start = int(s.get("start") or 0)
            before = str(s.get("before") or "")
            after = str(s.get("after") or "")
            ok = (cur is not None and 0 <= start <= len(cur)
                  and cur[max(0, start - len(before)):start] == before
                  and cur[start:start + len(after)] == after)
            if not ok:
                s["stale"] = True
                stale_slots += 1
                continue
            checked.append((s, field, oi, start))
        # ★ 降序插入：前面的插入不会挪动后面插入点的偏移
        for s, field, oi, start in sorted(
                checked, key=lambda x: x[3], reverse=True):
            cur = _slot_get(raw, field, oi)
            _slot_set(raw, field, oi, cur[:start] + clean + cur[start:])
            s["applied"] = True
            s["applied_text"] = clean
            applied_slots += 1
            changed = True
        if changed or any(s.get("stale") for s in targets):
            item.raw_segment = raw
            item.source_ref = ref
            item.save(update_fields=["raw_segment", "source_ref",
                                     "updated_at"])
        if changed:
            applied_items += 1

    # ★ legacy_batch：本批页表里有这个符号，却一个定位都没有（存量批次）。
    #   不许把「没定位」说成「补好了」；保留重新导入的提示。
    legacy_batch = int(bool(occ_hit) and not has_locator)
    needs_reimport = bool(stale_slots or legacy_batch
                          or (occ_hit and applied_slots == 0))
    logger.info(
        "符号标注 org=%s key=%s text=%s 命中 %s 处/%s 页；"
        "直写 %s 题/%s 处，过期 %s 处，存量批次 %s",
        batch.org_id, key[:8], clean, occ_hit, pages_hit,
        applied_items, applied_slots, stale_slots, legacy_batch)
    return {
        "key": key,
        "text": clean,
        "created": created,
        "occurrences": occ_hit,
        "pages": pages_hit,
        "needs_reimport": needs_reimport,
        "applied_items": applied_items,
        "applied_slots": applied_slots,
        "stale_slots": stale_slots,
        "legacy_batch": legacy_batch,
    }


def persist_pages(*, runs: list[dict[str, Any]], pages_present: set[int]
                  ) -> dict[int, list[dict[str, Any]]]:
    """把 `formula_runs` 转成**页级** `symbols`（图 px），供 `IngestPage` 落库。

    ★ 必须在导入时就落：`formula_runs` 只活在 `extract_lines` 的返回值里，
      批次落库之后就没有第二处能拿到「这个符号在哪一页的哪个位置」了。
      不落的话，老师在页面上根本看不到有符号要标（2688 就是这样：
      15 个 φ 谁都不知道）。

    ★ 口径：`bbox` 从 **PDF 点**换成**图 px**（与 `IngestPage.lines` 一致）。
      这一页没有行表（`pages_present` 里没有）时**照原样（点）落**并标
      `unit="pt"` —— 存一个错口径比存一个标了口径的更危险，前端按 `unit` 换算。
    """
    from apps.ingest.pages import rect_pts_to_px

    out: dict[int, list[dict[str, Any]]] = {}
    for run in runs:
        page = int(run.get("page") or 0)
        if page <= 0:
            continue
        bbox = [float(v) for v in (run.get("bbox") or [0, 0, 0, 0])]
        unit = "px"
        if page in pages_present:
            bbox = rect_pts_to_px(bbox)
        else:
            unit = "pt"
        out.setdefault(page, []).append({
            "key": str(run.get("symbol_key") or ""),
            "bbox": [round(v, 2) for v in bbox],
            "w": round(bbox[2] - bbox[0], 2),
            "h": round(bbox[3] - bbox[1], 2),
            "text": str(run.get("text") or ""),
            "source": str(run.get("source") or ""),
            "placed": bool(run.get("placed")),
            "unit": unit,
        })
    return out
