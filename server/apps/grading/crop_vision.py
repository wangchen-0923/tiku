# -*- coding: utf-8 -*-
"""P0.5：把模板精确题块图送进视觉模型，产出「学生写了什么」的转录线索。

★★ 口径（不要越界）：

   · 图只从**本机构** `SubjectiveCrop.asset_id` 读，走 `MediaService.read_bytes`
     的 org 隔离；跨机构读图闸门只放行 QUESTION_FIGURE，不放行切图。
   · 只读不改：不落分、不改状态、不写统计，转录是给老师看的线索。
   · 大题上下文图用模板 `section_box` ∪ 切图外接框裁出来——
     这就是方案里「section_rect 作为 AI 输入图」的落点。
"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
from typing import Any

from django.conf import settings

from apps.ai.grading_crop_vision import transcribe
from apps.grading.selectors import _page_mm, _reference_answer_text, _template_section_box
from apps.media.services import MediaService
from apps.omr.models import SubjectiveCrop

logger = logging.getLogger(__name__)

MAX_IMAGES = 3
MAX_SECTION_SIDE_MM = 220.0

#: 送模型前把图缩到长边这么多像素（2026-11-21）。
#:
#: ★★ 为什么必须缩：图是视觉 token 的唯一来源，模型按 patch 收费也按 patch
#:   推理。300dpi 的题块切图常见 1800–2600px 宽，缩到 1600 后 token 数
#:   降 40–60%，首字延迟与总时长同步下降；而手写字在 1600px 下仍然清晰
#:   （A4 宽 210mm → 1600px 约 7.6px/mm，12px 字高约 91px）。
#: ★ 只在「超了」时才动：小图重编码一次反而更糊，且白花 CPU。
MODEL_MAX_SIDE = 1600
MODEL_JPEG_QUALITY = 82
#: 体积闸门：长边没超但文件特别大（PNG 截屏）也重编码一次。
MODEL_MAX_BYTES = 1_200_000

#: 大题上下文图的进程内缓存（key = 资产 id + 矩形）。
#:
#: ★ 同一学生的同一道题在一次批改里会被读两次（转录 + 判分），
#:   而这张图要「读整页 + 裁剪 + 重新编码」，是单份耗时里少数几个
#:   我们自己能省掉的部分。缓存只放 base64 小图，不放大图二进制。
_SECTION_CACHE: dict[tuple, str] = {}
_SECTION_CACHE_MAX = 128


def b64_for_model(b64: str, *, max_side: int = MODEL_MAX_SIDE) -> str:
    """把 base64 图缩到长边 `max_side` 以内再交给模型。

    ★★ 这是**唯一**的送模型前缩放口径：填空题（`transcribe_score`）与
      主观题（`score_crop_images`）都走它。分头各写一遍的后果是
      「两种题型的速度差」被归因到模型差异，而其实是图不一样大。

    ★ 失败原样返回：缩图是提速手段，不是正确性前提。
      缩不了也要能批 —— 让一次 PIL 异常把整份判成失败是最差的选择。
    """
    from PIL import Image

    try:
        raw = base64.b64decode(b64, validate=False)
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            if max(w, h) <= max_side and len(raw) <= MODEL_MAX_BYTES:
                return b64
            scale = max_side / float(max(w, h))
            size = (max(1, int(w * scale)), max(1, int(h * scale)))
            # ★ 先 crop/convert 再 resize：convert 整页再缩会多复制一份全尺寸位图
            out = im.convert("RGB").resize(size, Image.LANCZOS)
            buf = io.BytesIO()
            out.save(buf, format="JPEG", quality=MODEL_JPEG_QUALITY,
                     optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:      # noqa: BLE001
        logger.warning("送模型前缩图失败，按原图送：%s", exc)
        return b64


class CropVisionService:
    """卷面题块转录的编排层（取图 → 脱敏调用 → 原样返回，不落分）。"""

    @staticmethod
    def transcribe_score(
        *,
        org_id: int,
        score_result_id: int,
        operator_id: int | None = None,
        max_cost_yuan: float | None = None,
    ) -> dict[str, Any]:
        from apps.grading.models import ScoreResult

        sr = (ScoreResult.objects.for_org(org_id)
              .select_related("paper_item__question")
              .filter(pk=score_result_id).first())
        if sr is None:
            raise ValueError("评分记录不存在或不属于本机构")

        crops = list(
            SubjectiveCrop.objects.for_org(org_id)
            .filter(assignment_id=sr.assignment_id,
                    student_id=sr.student_id,
                    paper_item_id=sr.paper_item_id,
                    asset__isnull=False)
            .select_related("scan_card__sheet_template")
            .order_by("page_no", "part_index")[:MAX_IMAGES]
        )
        if not crops:
            return {
                "status": "FAILED",
                "transcription": None, "legible": False,
                "confidence": None, "note": "",
                "error": "该学生这道题没有可用的精确题块切图",
                "images": [],
            }

        images: list[str] = []
        images_meta: list[dict[str, Any]] = []
        for c in crops:
            blob = MediaService.read_bytes(org_id=org_id, asset_id=c.asset_id)
            # ★ 送模型前统一缩放（见 `b64_for_model`）：显存/延迟都省一半
            images.append(b64_for_model(
                base64.b64encode(blob).decode("ascii")))
            images_meta.append({
                "asset_id": c.asset_id,
                "kind": "题块",
                "page_no": c.page_no,
                "part_index": c.part_index,
                "rect": dict(c.rect_json or {}),
            })

        # ★ 大题上下文：模板精确框 ∪ 同页切图外接框（与「看整体」同一口径）
        section = _section_box_with_ink(crops)
        if section:
            try:
                card = crops[0].scan_card
                display_id = (card.display_asset_id
                              or card.rectified_asset_id
                              or card.raw_asset_id)
                if display_id:
                    page_w_mm, page_h_mm = _page_mm(crops[0])
                    # ★ 先用缓存（同一份重批、或转录+判分两趟都读它）
                    ckey = (
                        int(display_id),
                        round(float(section.get("x_mm") or 0), 1),
                        round(float(section.get("y_mm") or 0), 1),
                        round(float(section.get("w_mm") or 0), 1),
                        round(float(section.get("h_mm") or 0), 1),
                    )
                    section_b64 = _SECTION_CACHE.get(ckey)
                    if section_b64 is None:
                        blob = MediaService.read_bytes(
                            org_id=org_id, asset_id=display_id)
                        section_b64 = _crop_section_b64(
                            blob, section, page_w_mm, page_h_mm) or ""
                        if section_b64:
                            if len(_SECTION_CACHE) >= _SECTION_CACHE_MAX:
                                _SECTION_CACHE.clear()
                            _SECTION_CACHE[ckey] = section_b64
                    if section_b64:
                        images.append(section_b64)
                        images_meta.append({
                            "asset_id": display_id, "kind": "大题上下文",
                            "rect": section,
                        })
            except Exception as exc:  # noqa: BLE001 —— 上下文图失败不阻断题块
                logger.warning("大题上下文图读取失败 score=%s: %s",
                               score_result_id, exc)

        item = sr.paper_item
        snap = item.snapshot_json or {} if item else {}
        stem = str(snap.get("stem_text") or "")[:800]
        answer_text = _reference_answer_text(item) if item else ""
        digest = hashlib.sha1(
            "|".join(str(m.get("asset_id")) for m in images_meta).encode("utf-8")
        ).hexdigest()[:12]

        out = transcribe(
            org_id=org_id,
            images=images,
            stem=stem,
            standard_answers=[a for a in [answer_text] if a],
            question_type=str(
                getattr(getattr(item, "question", None), "type", "") or ""),
            course_code="",
            grade_band=getattr(settings, "ZF_GRADE_BAND", "SECONDARY_VOCATIONAL"),
            score_result_id=score_result_id,
            image_digest=digest,
            operator_id=operator_id,
            max_cost_yuan=max_cost_yuan,
        )
        out["images"] = images_meta
        out["score_result_id"] = score_result_id
        return out


def score_crop_images(
    *, org_id: int, score_result, max_images: int = 3
) -> list[str]:
    """取一条评分记录的**精确题块图**（纯 base64，不含 data URL 前缀）。

    ★ 与 `CropVisionService.transcribe_score()` **同一取图口径**
      （同一批 `SubjectiveCrop`、同一顺序）。抽成函数而不是各写一遍：
      取图口径分叉的后果是「转录看的是一块、建议分看的是另一块」，
      两处都不报错，只是结论对不上。

    ★ 只返回图，不读整页、不裁大题上下文：建议分已有一份完整文本
      作答，图的作用是补「看不清写了什么」，不需要再给模型一次版面。
      少一张图就少一份 token 成本。

    ★ 取不到图返回空列表（不是错误）：文本仍在，调用方降级为纯文本。
    """
    from apps.omr.models import SubjectiveCrop

    crops = list(
        SubjectiveCrop.objects.for_org(org_id)
        .filter(
            assignment_id=score_result.assignment_id,
            student_id=score_result.student_id,
            paper_item_id=score_result.paper_item_id,
            asset__isnull=False,
        )
        .order_by("page_no", "part_index")[:max_images]
    )
    out: list[str] = []
    for c in crops:
        try:
            blob = MediaService.read_bytes(org_id=org_id, asset_id=c.asset_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "读取题块图失败 asset=%s score=%s: %s",
                c.asset_id, getattr(score_result, "id", None), exc)
            continue
        # ★ 与 `transcribe_score` 同一个缩放口径（见 `b64_for_model`）：
        #   两条链路送进模型的图必须一样大，否则「填空比主观题快」
        #   会被误读成模型差异。
        out.append(b64_for_model(base64.b64encode(blob).decode("ascii")))
    return out


def _section_box_with_ink(crops: list[Any]) -> dict[str, float] | None:
    first = crops[0]
    box = _template_section_box(first, first.sheet_seq)
    rects: list[dict[str, float]] = []
    for c in crops:
        if c.page_no != first.page_no or not c.rect_json:
            continue
        r = c.rect_json
        if all(k in r for k in ("x_mm", "y_mm", "w_mm", "h_mm")):
            rects.append({k: float(r[k]) for k in
                          ("x_mm", "y_mm", "w_mm", "h_mm")})
    if not rects:
        return box
    xs1 = [r["x_mm"] for r in rects]
    ys1 = [r["y_mm"] for r in rects]
    xs2 = [r["x_mm"] + r["w_mm"] for r in rects]
    ys2 = [r["y_mm"] + r["h_mm"] for r in rects]
    ink = {
        "x_mm": min(xs1), "y_mm": min(ys1),
        "w_mm": max(xs2) - min(xs1), "h_mm": max(ys2) - min(ys1),
    }
    if not box:
        return ink
    sx = min(box["x_mm"], ink["x_mm"])
    sy = min(box["y_mm"], ink["y_mm"])
    ex = max(box["x_mm"] + box["w_mm"], ink["x_mm"] + ink["w_mm"])
    ey = max(box["y_mm"] + box["h_mm"], ink["y_mm"] + ink["h_mm"])
    return {"x_mm": sx, "y_mm": sy, "w_mm": ex - sx, "h_mm": ey - sy}


def _crop_section_b64(
    blob: bytes, box: dict[str, float], page_w_mm: float, page_h_mm: float,
) -> str | None:
    """从整页图裁出「大题区域」并编码成 JPEG base64。

    ★★ 三个顺序细节都会明显影响耗时（2026-11-21）：

      1. **`draft()` 在算 scale 之前**：JPEG 可以在解码时就按 1/2、1/4
         降采样，300dpi 的 A4 页图（约 2480×3508）解码从 ~120ms 降到
         ~30ms。而 `draft()` 会改 `im.width`，所以 scale 必须在它之后算，
         否则裁出来的框会整体偏移一倍。
      2. **`crop()` 在 `convert()` 之前**：反过来是「复制整页 RGB 再裁」，
         多一次全尺寸复制（几十 MB），而裁出来的区域常常只有整页的 1/8。
      3. **输出也过一遍 `b64_for_model`**：region 仍可能有 220mm×页宽，
         不缩就白省了题块图那一半。
    """
    from PIL import Image

    with Image.open(io.BytesIO(blob)) as im:
        # ★ 大图先让解码器降采样（不改纵横比），后面所有坐标都按新宽度算
        if im.width > 2400:
            im.draft("RGB", (im.width // 2, im.height // 2))
        scale = im.width / float(page_w_mm or 210.0)
        x1 = max(0, int(float(box["x_mm"]) * scale))
        y1 = max(0, int(float(box["y_mm"]) * scale))
        x2 = min(im.width, int((float(box["x_mm"]) + float(box["w_mm"]))
                               * scale))
        y2 = min(im.height, int((float(box["y_mm"]) + float(box["h_mm"]))
                                * scale))
        if x2 - x1 < 20 or y2 - y1 < 20:
            return None
        # 成本闸门：大题框异常大时只取前 220mm，不让一张图吃掉整个视觉预算。
        if (x2 - x1) / scale > MAX_SECTION_SIDE_MM:
            x2 = min(x2, x1 + int(MAX_SECTION_SIDE_MM * scale))
        # ★ 先 crop 后 convert：只转换裁剪出来的那一块
        patch = im.crop((x1, y1, x2, y2)).convert("RGB")
        buf = io.BytesIO()
        patch.save(buf, format="JPEG", quality=85)
        return b64_for_model(base64.b64encode(buf.getvalue()).decode("ascii"))
