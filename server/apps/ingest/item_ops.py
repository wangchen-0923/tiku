"""导入校对高频纠偏操作：合并上一题、拆分单题、快捷贴答案串、批量修改。"""

from __future__ import annotations

import re
from typing import Any

from django.db import transaction
from django.db.models import F

from apps.common.constants import QuestionType
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.ingest.models import IngestBatch, IngestItem, IngestItemStatus

_RANGE_TOKEN_RE = re.compile(
    r"(\d{1,3})\s*[-~—至]\s*(\d{1,3})\s*[:：.\s]\s*([A-Za-z对错√×TFtf]+)"
)
_SINGLE_TOKEN_RE = re.compile(
    r"(?:^|[\s,;，；])(\d{1,3})\s*[.、:：)\]]\s*([^\n\r]+?)(?=(?:\s+\d{1,3}\s*[.、:：)\]])|$)"
)


def _resequence_batch(batch_id: int) -> None:
    """将批次内所有条目重新按 1..N 连续编号（先偏移避免唯一约束冲突）。"""
    items = list(IngestItem.objects.filter(batch_id=batch_id).order_by("seq", "id"))
    if not items:
        return
    offset = 100000
    IngestItem.objects.filter(batch_id=batch_id).update(seq=F("seq") + offset)
    for idx, it in enumerate(items, start=1):
        IngestItem.objects.filter(pk=it.pk).update(seq=idx)


@transaction.atomic
def merge_item_with_prev(*, org_id: int, user, item_id: int) -> dict[str, Any]:
    """将当前题干、选项与配图合并到上一道题，并重排批次序号。"""
    cur = (
        IngestItem.objects.for_org(org_id)
        .select_related("batch")
        .filter(pk=item_id)
        .first()
    )
    if cur is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
    if cur.question_id:
        raise ValidationFailed(detail="已入库的题目不能合并")

    prev = (
        IngestItem.objects.filter(batch_id=cur.batch_id, seq__lt=cur.seq)
        .order_by("-seq")
        .first()
    )
    if prev is None:
        raise ValidationFailed(detail="已经是第一题，无法向上合并")
    if prev.question_id:
        raise ValidationFailed(detail="上一题已入库，无法合并")

    prev_raw = dict(prev.raw_segment or {})
    cur_raw = dict(cur.raw_segment or {})

    p_stem = str(prev_raw.get("stem_text") or "").rstrip()
    c_stem = str(cur_raw.get("stem_text") or "").lstrip()
    prev_raw["stem_text"] = f"{p_stem}\n{c_stem}".strip() if c_stem else p_stem

    if not prev_raw.get("options") and cur_raw.get("options"):
        prev_raw["options"] = cur_raw["options"]
    if not prev_raw.get("answer_raw") and cur_raw.get("answer_raw"):
        prev_raw["answer_raw"] = cur_raw["answer_raw"]
        prev_raw["answer"] = cur_raw.get("answer")
    if cur_raw.get("figures"):
        prev_raw["figures"] = [*(prev_raw.get("figures") or []), *cur_raw["figures"]]

    prev.raw_segment = prev_raw
    prev.save(update_fields=["raw_segment", "updated_at"])

    batch_id = cur.batch_id
    cur.delete()
    _resequence_batch(batch_id)

    remaining = IngestItem.objects.filter(batch_id=batch_id).count()
    IngestBatch.objects.filter(pk=batch_id).update(detected_count=remaining)

    return {"merged_into_id": prev.id, "batch_id": batch_id, "detected_count": remaining}


@transaction.atomic
def split_item(
    *,
    org_id: int,
    user,
    item_id: int,
    split_at: int | None = None,
    second_stem: str = "",
) -> dict[str, Any]:
    """将一道粘连的题目一分为二。"""
    cur = (
        IngestItem.objects.for_org(org_id)
        .select_related("batch")
        .filter(pk=item_id)
        .first()
    )
    if cur is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")
    if cur.question_id:
        raise ValidationFailed(detail="已入库的题目不能拆分")

    raw = dict(cur.raw_segment or {})
    stem = str(raw.get("stem_text") or "")

    part2 = second_stem.strip()
    if part2:
        if split_at is not None and 0 < split_at < len(stem):
            part1 = stem[:split_at].strip()
        else:
            part1 = stem.replace(part2, "", 1).strip() or stem
    else:
        if split_at is None or split_at <= 0 or split_at >= len(stem):
            # 默认按中间换行拆分
            lines = [ln.strip() for ln in stem.splitlines() if ln.strip()]
            if len(lines) < 2:
                raise ValidationFailed(detail="请指定拆分位置或提供第二题题干")
            mid = len(lines) // 2
            part1 = "\n".join(lines[:mid]).strip()
            part2 = "\n".join(lines[mid:]).strip()
        else:
            part1 = stem[:split_at].strip()
            part2 = stem[split_at:].strip()

    if not part1 or not part2:
        raise ValidationFailed(detail="拆分后的两段题干均不能为空")

    raw["stem_text"] = part1
    cur.raw_segment = raw
    cur.save(update_fields=["raw_segment", "updated_at"])

    # 为新题腾出 seq+1 位置
    offset = 100000
    IngestItem.objects.filter(batch_id=cur.batch_id, seq__gt=cur.seq).update(
        seq=F("seq") + offset
    )
    new_raw = {
        "stem_text": part2,
        "qtype": raw.get("qtype") or QuestionType.SHORT_ANSWER,
        "options": [],
        "answer": None,
        "answer_raw": "",
        "explanation": "",
        "node_id": raw.get("node_id"),
        "difficulty": raw.get("difficulty"),
        "warnings": [],
    }
    new_item = IngestItem.objects.create(
        org_id=org_id,
        batch_id=cur.batch_id,
        seq=cur.seq + 1,
        raw_segment=new_raw,
        source_ref=cur.source_ref or {},
        status=IngestItemStatus.PENDING,
    )
    _resequence_batch(cur.batch_id)

    total = IngestItem.objects.filter(batch_id=cur.batch_id).count()
    IngestBatch.objects.filter(pk=cur.batch_id).update(detected_count=total)

    return {"first_id": cur.id, "second_id": new_item.id, "detected_count": total}


def _parse_answer_map(raw_text: str) -> dict[int, str]:
    """从类似 `1-5 ACBDA 6. 对 7. B` 中提取 {题号: 答案文本}。"""
    ans_map: dict[int, str] = {}
    text = (raw_text or "").strip()
    if not text:
        return ans_map

    # 先扫区间紧凑格式: 1-5 ACBDA 或 6-10 对错对对错
    used_spans: list[tuple[int, int]] = []
    for m in _RANGE_TOKEN_RE.finditer(text):
        start_no = int(m.group(1))
        end_no = int(m.group(2))
        chars = list(m.group(3).strip())
        if end_no >= start_no and len(chars) == (end_no - start_no + 1):
            for idx, ch in enumerate(chars):
                ans_map[start_no + idx] = ch.upper() if ch.isascii() else ch
            used_spans.append(m.span())

    # 移除已识别区间再扫单题号格式: 11. A  12、错误
    cleaned = text
    for s, e in reversed(used_spans):
        cleaned = cleaned[:s] + " " + cleaned[e:]

    for m in _SINGLE_TOKEN_RE.finditer(cleaned):
        no = int(m.group(1))
        val = m.group(2).strip()
        if val and no not in ans_map:
            ans_map[no] = val
    return ans_map


def _to_structured_answer(qtype: str, ans_raw: str) -> dict[str, Any] | None:
    s = ans_raw.strip()
    if qtype == QuestionType.SINGLE_CHOICE:
        m = re.search(r"[A-Ha-h]", s)
        return {"value": m.group(0).upper()} if m else None
    if qtype == QuestionType.MULTIPLE_CHOICE:
        letters = sorted(set(re.findall(r"[A-Ha-h]", s.upper())))
        return {"values": letters} if letters else None
    if qtype == QuestionType.TRUE_FALSE:
        if s in ("对", "正确", "T", "t", "True", "true", "√"):
            return {"value": True}
        if s in ("错", "错误", "F", "f", "False", "false", "×"):
            return {"value": False}
        return None
    if qtype == QuestionType.FILL_BLANK:
        parts = [p.strip() for p in re.split(r"[；;|]", s) if p.strip()]
        return {"blanks": [{"accepted": [p]} for p in parts]} if parts else None
    return {"text": s} if s else None


@transaction.atomic
def paste_answers_batch(
    *,
    org_id: int,
    user,
    batch_id: int,
    raw_text: str,
    apply: bool = True,
) -> dict[str, Any]:
    """快捷粘贴答案串批量回填。"""
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    ans_map = _parse_answer_map(raw_text)
    if not ans_map:
        raise ValidationFailed(detail="未识别出有效答案格式（支持如 1-5 ACBDA 或 6. 对）")

    items_by_seq = {
        it.seq: it
        for it in batch.items.order_by("seq")
        if (it.raw_segment or {}).get("kind") != "group"
    }

    matched: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    unmatched: list[int] = []
    updated = 0

    for seq, ans_str in sorted(ans_map.items()):
        it = items_by_seq.get(seq)
        if it is None:
            unmatched.append(seq)
            continue
        raw = dict(it.raw_segment or {})
        old_raw = str(raw.get("answer_raw") or "").strip()
        if old_raw and old_raw != ans_str:
            conflicts.append({"seq": seq, "old": old_raw, "new": ans_str})
        qtype = str(raw.get("qtype") or QuestionType.SHORT_ANSWER)
        structured = _to_structured_answer(qtype, ans_str)
        matched.append({"seq": seq, "answer_raw": ans_str, "valid": structured is not None})
        if apply:
            raw["answer_raw"] = ans_str
            if structured is not None:
                raw["answer"] = structured
            raw["answer_source"] = "MANUAL"
            it.raw_segment = raw
            it.save(update_fields=["raw_segment", "updated_at"])
            updated += 1

    return {
        "parsed_count": len(ans_map),
        "matched_count": len(matched),
        "updated": updated,
        "conflicts": conflicts,
        "unmatched": unmatched,
        "matched": matched,
    }


@transaction.atomic
def batch_patch_items(
    *,
    org_id: int,
    user,
    batch_id: int,
    item_ids: list[int],
    qtype: str | None = None,
    node_id: int | None = None,
    difficulty: int | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """批量修改导入题目的题型、知识点、难度或确认状态。"""
    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")
    if not item_ids:
        raise ValidationFailed(detail="请选择要修改的题目")

    rows = list(IngestItem.objects.filter(batch_id=batch.id, pk__in=item_ids))
    if len(rows) != len(set(item_ids)):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="部分题目不存在于当前批次")

    updated = 0
    for it in rows:
        raw = dict(it.raw_segment or {})
        if qtype is not None:
            raw["qtype"] = qtype
        if node_id is not None:
            raw["node_id"] = node_id
            raw["node_confidence"] = 1.0
        if difficulty is not None:
            raw["difficulty"] = difficulty
            raw["difficulty_source"] = "MANUAL"
        it.raw_segment = raw
        fields = ["raw_segment", "updated_at"]
        if status is not None and status in (
            IngestItemStatus.PENDING,
            IngestItemStatus.CONFIRMED,
            IngestItemStatus.DISCARDED,
        ):
            it.status = status
            fields.append("status")
        it.save(update_fields=fields)
        updated += 1

    return {"updated": updated}


def _read_asset_bytes(org_id: int, asset_id: int) -> bytes:
    from apps.media.models import Asset
    from apps.media.storage import get_backend

    asset = Asset.objects.filter(pk=asset_id, org_id=org_id).first()
    if asset is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图资源不存在")
    data = get_backend().get(asset.oss_key)
    if not data:
        raise ValidationFailed(detail="无法读取配图源文件")
    return bytes(data)


@transaction.atomic
def split_figure_by_dividers(
    *,
    org_id: int,
    user,
    item_id: int,
    layout: str,
    x_splits: list[float],
    y_split: float | None = None,
    source_index: int | None = None,
    source_asset_id: int | None = None,
    page: int | None = None,
    rect: list[float] | None = None,
    strip_labels: bool = True,
    attach: bool = True,
) -> dict[str, Any]:
    """按用户微调的 1x4 / 2x2 分割线裁剪 A/B/C/D 选项图，可选直接覆盖绑定。"""
    import io

    from PIL import Image

    from apps.ingest import layout_engine, pages as pages_mod, pipeline
    from apps.media.models import AssetKind
    from apps.media.services import MediaService

    item = IngestItem.objects.select_related("batch").filter(pk=item_id, org_id=org_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="导入题目不存在")

    src_bytes: bytes | None = None
    figs_existing = list((item.raw_segment or {}).get("figures") or [])
    if source_index is not None:
        if source_index < 0 or source_index >= len(figs_existing):
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="指定的配图序号不存在")
        aid = int(figs_existing[source_index].get("asset_id") or 0)
        src_bytes = _read_asset_bytes(org_id, aid)
    elif source_asset_id is not None:
        src_bytes = _read_asset_bytes(org_id, int(source_asset_id))
    elif page is not None and rect is not None:
        crop_res = pages_mod.crop_page_figure(item.batch, int(page), list(rect), user=user)
        src_bytes = bytes(crop_res["png_bytes"])
    else:
        raise ValidationFailed(detail="请提供 source_index、source_asset_id 或 page+rect 作为待切分源图")

    try:
        sliced = layout_engine.slice_by_dividers(
            src_bytes,
            layout=str(layout or "").strip(),
            x_splits=[float(x) for x in (x_splits or [])],
            y_split=float(y_split) if y_split is not None else None,
            strip_labels=bool(strip_labels),
        )
    except ValueError as exc:
        raise ValidationFailed(detail=str(exc)) from exc

    user_id = getattr(user, "id", None)
    out_figs: list[dict[str, Any]] = []
    attach_payload: list[dict[str, Any]] = []
    for lbl in ("A", "B", "C", "D"):
        png_bytes = sliced[lbl]
        im = Image.open(io.BytesIO(png_bytes))
        asset = MediaService.upload_directly(
            org_id=org_id,
            kind=AssetKind.QUESTION_FIGURE,
            data=png_bytes,
            filename=f"split_{item.id}_{lbl}.png",
            created_by_id=user_id,
        )
        out_figs.append({
            "label": lbl,
            "attach_point": f"OPTION_{lbl}",
            "asset_id": int(asset.id),
            "width": im.width,
            "height": im.height,
        })
        attach_payload.append({
            "asset_id": int(asset.id),
            "attach_point": f"OPTION_{lbl}",
        })

    if attach:
        res = pipeline.attach_figures(
            org_id=org_id,
            user=user,
            item_id=item.id,
            figures=attach_payload,
            replace_by_attach_point=True,
        )
        return {"item": res["item"], "figures": out_figs, "attached": True}

    return {"figures": out_figs, "attached": False}


@transaction.atomic
def erase_figure_regions(
    *,
    org_id: int,
    user,
    item_id: int,
    index: int,
    strokes: list[dict[str, Any]] | None = None,
    rects: list[list[float]] | None = None,
    auto_trim: bool = False,
    revert: bool = False,
) -> dict[str, Any]:
    """魔术橡皮擦：白色擦除多余边缘元素（并保留 prev_asset_id 支持一键撤销）。"""
    from apps.ingest import layout_engine, pipeline
    from apps.media.models import AssetKind
    from apps.media.services import MediaService

    item = IngestItem.objects.filter(pk=item_id, org_id=org_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="导入题目不存在")

    raw = dict(item.raw_segment or {})
    figs = list(raw.get("figures") or [])
    if index < 0 or index >= len(figs):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="配图序号不存在")

    fig_entry = dict(figs[index])
    old_aid = int(fig_entry.get("asset_id") or 0)

    if revert:
        prev_aid = int(fig_entry.get("prev_asset_id") or 0)
        if not prev_aid:
            raise ValidationFailed(detail="当前配图没有可撤回的上一版本")
        _read_asset_bytes(org_id, prev_aid)
        fig_entry["asset_id"] = prev_aid
        fig_entry.pop("prev_asset_id", None)
        fig_entry["edited"] = False
        figs[index] = fig_entry
        raw["figures"] = figs
        item.raw_segment = raw
        item.save(update_fields=["raw_segment", "updated_at"])
        return {
            "item": pipeline.serialize_item(item),
            "figure": fig_entry,
            "asset_id": prev_aid,
            "prev_asset_id": old_aid,
        }

    src_bytes = _read_asset_bytes(org_id, old_aid)
    try:
        cleaned_png = layout_engine.erase_image_regions(
            src_bytes,
            strokes=strokes,
            rects=rects,
            auto_trim=bool(auto_trim),
        )
    except ValueError as exc:
        raise ValidationFailed(detail=str(exc)) from exc

    new_asset = MediaService.upload_directly(
        org_id=org_id,
        kind=AssetKind.QUESTION_FIGURE,
        data=cleaned_png,
        filename=f"erased_{item.id}_{index}.png",
        created_by_id=getattr(user, "id", None),
    )
    fig_entry["prev_asset_id"] = old_aid
    fig_entry["asset_id"] = int(new_asset.id)
    fig_entry["edited"] = True
    figs[index] = fig_entry
    raw["figures"] = figs
    item.raw_segment = raw
    item.save(update_fields=["raw_segment", "updated_at"])

    return {
        "item": pipeline.serialize_item(item),
        "figure": fig_entry,
        "asset_id": int(new_asset.id),
        "prev_asset_id": old_aid,
    }


_VALID_ATTACH_POINTS = {
    "STEM", "OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D",
    "OPTION_E", "OPTION_F", "OPTION_G", "OPTION_H",
}
_MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@transaction.atomic
def upload_figure_for_item(
    *,
    org_id: int,
    user,
    item_id: int,
    attach_point: str = "STEM",
    raw_bytes: bytes | None = None,
    data_url: str = "",
    replace_by_attach_point: bool = True,
) -> dict[str, Any]:
    """接收本地文件或剪贴板 base64 截图，校验并绑定到指定题目/选项。"""
    import base64
    import io

    from PIL import Image, UnidentifiedImageError

    from apps.ingest import pipeline
    from apps.media.models import AssetKind
    from apps.media.services import MediaService

    item = IngestItem.objects.filter(pk=item_id, org_id=org_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="导入题目不存在")

    ap = str(attach_point or "STEM").strip().upper()
    if ap not in _VALID_ATTACH_POINTS:
        raise ValidationFailed(detail=f"不支持的配图挂载点: {ap}")

    img_bytes = raw_bytes
    if not img_bytes and data_url:
        m = re.match(r"^data:image/[a-zA-Z0-9.+-]+;base64,(.+)$", data_url.strip(), re.DOTALL)
        if not m:
            raise ValidationFailed(detail="data_url 格式不合法")
        try:
            img_bytes = base64.b64decode(m.group(1), validate=True)
        except Exception as exc:
            raise ValidationFailed(detail="base64 图片解码失败") from exc

    if not img_bytes:
        raise ValidationFailed(detail="请上传图片文件或粘贴 base64 图片数据")
    if len(img_bytes) > _MAX_UPLOAD_BYTES:
        raise ValidationFailed(detail="图片大小不能超过 10MB")

    try:
        im = Image.open(io.BytesIO(img_bytes))
        im.verify()
        im2 = Image.open(io.BytesIO(img_bytes)).convert("RGBA" if im.mode in ("RGBA", "LA") else "RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValidationFailed(detail="上传文件不是有效的图片格式") from exc

    buf = io.BytesIO()
    im2.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    asset = MediaService.upload_directly(
        org_id=org_id,
        kind=AssetKind.QUESTION_FIGURE,
        data=png_bytes,
        filename=f"paste_{item.id}_{ap.lower()}.png",
        created_by_id=getattr(user, "id", None),
    )
    res = pipeline.attach_figures(
        org_id=org_id,
        user=user,
        item_id=item.id,
        figures=[{"asset_id": int(asset.id), "attach_point": ap}],
        replace_by_attach_point=bool(replace_by_attach_point),
    )
    return {
        "item": res["item"],
        "asset_id": int(asset.id),
        "attach_point": ap,
    }
