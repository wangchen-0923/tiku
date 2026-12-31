"""题库编辑工作台（QuestionStudio）公共能力服务。

集中承接三类动作（全部复用到 `apps/ingest/` 与 `apps/questionbank/` 现有能力，不重复造轮子）：
1. 智能拆图（VLM 坐标识别 + 边缘吸附 + 预览与原子应用到题干/选项）
2. 局部精修（1x4 / 2x2 分割线微调切分、画笔/框选橡皮擦、手动框选裁剪）
3. AI 辅助（复用 `solve_raw_payload` 多 AI 求解、复用 `optimize_item` 润色、课程知识点/难度/认知层次推荐）
"""
from __future__ import annotations

import base64
import json
import logging
import re
import uuid
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
from django.db import transaction

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.ingest import ai_rewrite, ai_solver, layout_engine
from apps.media.models import AssetKind
from apps.media.services import MediaService
from apps.questionbank.figures import option_attach_point
from apps.questionbank.models import Question, QuestionImage, QuestionOption
from apps.questionbank.services import QuestionService

logger = logging.getLogger(__name__)

_OPT_PLACEHOLDER_RE = re.compile(
    r"^\s*(?:见\s*图[\s\w\-－—.．]*?(?:选项\s*)?[A-H]?|图\s*[A-H]?|选项\s*[A-H]?|[A-H])\s*$",
    re.IGNORECASE,
)


def _decode_asset_bgr(org_id: int, asset_id: int) -> tuple[bytes, np.ndarray]:
    """读取并解码资源图片为 BGR ndarray。"""
    raw_bytes = MediaService.read_bytes(org_id=org_id, asset_id=int(asset_id))
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None or bgr.size == 0:
        raise ValidationFailed(detail=f"资源 #{asset_id} 不是有效的图片文件")
    return raw_bytes, bgr


def _encode_png(bgr: np.ndarray) -> bytes:
    """将 BGR 图像编码为 PNG 字节。"""
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        raise ValidationFailed(detail="图片编码 PNG 失败")
    return bytes(buf)


def _to_data_url(png_bytes: bytes) -> str:
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _clamp_box(box: list[Any] | tuple[Any, ...], w: int, h: int) -> list[int]:
    """将框坐标裁剪到图像范围内，确保 x2 > x1 且 y2 > y1。"""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValidationFailed(detail="框坐标必须是长度为 4 的数组 [x1, y1, x2, y2]")
    x1, y1, x2, y2 = [int(round(float(v))) for v in box]
    x1 = max(0, min(w - 2, x1))
    y1 = max(0, min(h - 2, y1))
    x2 = max(x1 + 2, min(w, x2))
    y2 = max(y1 + 2, min(h, y2))
    return [x1, y1, x2, y2]


def _norm1000_to_px(box: list[Any], w: int, h: int) -> list[int]:
    """把 [0..1000] 归一化框转成像素坐标。"""
    x1, y1, x2, y2 = [float(v) for v in box]
    px = [
        x1 * w / 1000.0,
        y1 * h / 1000.0,
        x2 * w / 1000.0,
        y2 * h / 1000.0,
    ]
    return _clamp_box(px, w, h)


def _fallback_split_boxes(bgr: np.ndarray, expected_options: list[str]) -> dict[str, Any]:
    """当 VLM 不可用时，基于宽高比与墨迹分布提供几何切分初稿。"""
    h, w = bgr.shape[:2]
    n = len(expected_options)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    ink = (gray < 235).astype(np.uint8)

    # 寻找明显竖直空白谷作为“左题干图 + 右选项图”分界（仅当宽足够且左右都有墨迹）
    stem_box: list[int] | None = None
    opt_region = [0, 0, w, h]
    layout_hint = "1x4" if w >= h * 2.2 else "2x2"

    if w >= h * 1.45 and n >= 4:
        col_ink = ink.sum(axis=0)
        # 在 [0.28W, 0.62W] 区间找最宽连续空白带
        lo, hi = int(w * 0.28), int(w * 0.62)
        zero_cols = [c for c in range(lo, hi) if col_ink[c] <= max(2, int(h * 0.01))]
        if len(zero_cols) >= max(8, int(w * 0.015)):
            split_x = zero_cols[len(zero_cols) // 2]
            left_ink = int(ink[:, :split_x].sum())
            right_ink = int(ink[:, split_x:].sum())
            if left_ink > 50 and right_ink > 50:
                stem_box = list(layout_engine.snap_box_to_ink(bgr, (0, 0, split_x, h), max_expand=12))
                opt_region = [split_x, 0, w, h]
                layout_hint = "stem_left_options_right"

    ox1, oy1, ox2, oy2 = opt_region
    ow = max(16, ox2 - ox1)
    oh = max(16, oy2 - oy1)
    option_boxes: dict[str, list[int]] = {}

    if n == 4 and (ow / oh) >= 2.3:
        step = ow / 4.0
        for idx, lbl in enumerate(expected_options):
            bx = (int(ox1 + idx * step), oy1, int(ox1 + (idx + 1) * step), oy2)
            option_boxes[lbl] = list(layout_engine.snap_box_to_ink(bgr, bx, max_expand=10))
    elif n == 4:
        mx = ox1 + ow // 2
        my = oy1 + oh // 2
        grid = [
            (ox1, oy1, mx, my),
            (mx, oy1, ox2, my),
            (ox1, my, mx, oy2),
            (mx, my, ox2, oy2),
        ]
        for lbl, bx in zip(expected_options, grid):
            option_boxes[lbl] = list(layout_engine.snap_box_to_ink(bgr, bx, max_expand=10))
    else:
        step = ow / max(1, n)
        for idx, lbl in enumerate(expected_options):
            bx = (int(ox1 + idx * step), oy1, int(ox1 + (idx + 1) * step), oy2)
            option_boxes[lbl] = list(layout_engine.snap_box_to_ink(bgr, bx, max_expand=10))

    return {
        "mode": "stem_plus_options" if stem_box else "options_only",
        "layout_hint": layout_hint,
        "labels_inside_boxes": True,
        "stem_box": stem_box,
        "option_boxes": option_boxes,
    }


def _call_vlm_split_detector(
    *,
    org_id: int,
    user,
    png_bytes: bytes,
    w: int,
    h: int,
    expected_options: list[str],
    stem_text: str = "",
) -> dict[str, Any]:
    """调用 VLM 识别合成配图中的题干图与各选项子图归一化坐标 [0..1000]。"""
    from apps.ai.base import AIRequest
    from apps.ai.masking import sanitize
    from apps.ai.models import AITask
    from apps.ai.orchestrator import STATUS_SUCCESS, AIOrchestrator, CallContext
    from apps.ai.providers import ModelRoute
    from apps.billing import credentials as creds

    cfg = ai_solver.get_solver_config(org_id=org_id, user_id=getattr(user, "id", None))["config"]
    primary_cfg = cfg.get("primary") or {}
    cred = None
    route_override: list[ModelRoute] = []
    respect_route = False
    cid = primary_cfg.get("credential_id")
    custom_model = str(primary_cfg.get("model") or "").strip()
    if cid:
        cred = creds.resolve_by_id(org_id=org_id, user_id=getattr(user, "id", None), credential_id=int(cid))
        route_override = [ModelRoute(provider=cred.provider, model=custom_model or cred.model)]
        respect_route = True

    opts_str = ", ".join(expected_options)
    schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string"},
            "layout_hint": {"type": "string"},
            "labels_inside_boxes": {"type": "boolean"},
            "stem_box": {"type": ["array", "null"], "items": {"type": "number"}},
            "option_boxes": {"type": "object"},
        },
        "required": ["mode", "option_boxes"],
    }
    sys_prompt = (
        "你是高精度试卷图像版面分割专家。请识别给定机械/电工/通用学科配图中的题干主图与选项子图区域。\n"
        "坐标使用 [0, 1000] 归一化像素框 [x1, y1, x2, y2]，左上为 (0,0)，右下为 (1000,1000)。\n"
        "规则：\n"
        "1. 如果图中既有题干插图又有选项（例如左侧是题目原理图/公差图，右侧是 2x2 的 A/B/C/D 选项图），则 mode='stem_plus_options'，给出 stem_box 与 option_boxes。\n"
        "2. 如果整张图只包含几个选项图（例如 1x4 横排，且可能没有印 A/B/C/D 字母），则 mode='options_only'，stem_box=null，按从左到右或从上到下依次分配给 "
        f"{opts_str}。\n"
        "3. option_boxes 的每个框要紧密包住对应选项的图形（可包含选项字母，也可略留白，绝对不要把相邻选项的图形框进来，也不要把题干主图框进选项）。\n"
        "4. 只输出合法 JSON 对象。"
    )
    user_prompt = (
        f"图片尺寸：{w}x{h}。期望拆出的选项键：{opts_str}。"
        + (f"\n题干参考文字：{stem_text[:300]}" if stem_text else "")
    )
    data_url = _to_data_url(png_bytes)
    payload, mapping, field_names = sanitize(
        {"prompt_text": user_prompt},
        org_id=org_id,
        persist_mapping=False,
        images=[data_url],
    )
    req = AIRequest(
        task=AITask.GEN_EXPLANATION,
        prompt_template_key="smart_figure_split.v1",
        payload=payload,
        org_id=org_id,
        teacher_id=getattr(user, "id", None),
        idempotency_key=f"{AITask.GEN_EXPLANATION}:smart_split:{uuid.uuid4().hex[:12]}",
        output_schema=schema,
        options={"temperature": 0.1},
        max_cost_yuan=0.15,
        timeout_override=60,
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=getattr(user, "id", None),
        business_type="question_studio_split",
        business_id=0,
        system_prompt=sys_prompt,
        mapping=mapping,
        field_names=field_names,
        uses_own_key=cred is not None,
        credential=cred,
        route_override=route_override,
        respect_route_model=respect_route,
    )
    res = AIOrchestrator.invoke(req, ctx=ctx)
    if res.status != STATUS_SUCCESS:
        raise ValidationFailed(detail=res.error_message or "AI 拆图识图失败")

    raw_text = str(res.raw_text or "").strip()
    m = re.search(r"\{[\s\S]*\}", raw_text)
    if not m:
        raise ValidationFailed(detail="AI 拆图未返回有效 JSON 坐标")
    parsed = json.loads(m.group(0))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("option_boxes"), dict):
        raise ValidationFailed(detail="AI 拆图返回的 option_boxes 格式无效")
    return parsed


def preview_smart_split_figure(
    *,
    org_id: int,
    user,
    asset_id: int,
    question_id: int | None = None,
    expected_options: list[str] | None = None,
    strip_labels: bool = True,
) -> dict[str, Any]:
    """识别合成图中的题干图与各选项子图区域，返回可微调坐标与即时裁剪预览。"""
    raw_bytes, bgr = _decode_asset_bgr(org_id, asset_id)
    h, w = bgr.shape[:2]
    opts = [str(o).strip().upper() for o in (expected_options or ["A", "B", "C", "D"]) if str(o).strip()]
    if not opts:
        opts = ["A", "B", "C", "D"]

    stem_text = ""
    if question_id:
        q = Question.objects.for_org(org_id).filter(pk=int(question_id)).first()
        if q is not None:
            stem_text = q.stem_text or ""

    warnings: list[str] = []
    detector = "vlm"
    mode = "options_only"
    layout_hint = "2x2"
    labels_inside = True
    stem_box: list[int] | None = None
    option_boxes: dict[str, list[int]] = {}

    try:
        vlm_res = _call_vlm_split_detector(
            org_id=org_id,
            user=user,
            png_bytes=_encode_png(bgr),
            w=w,
            h=h,
            expected_options=opts,
            stem_text=stem_text,
        )
        mode = str(vlm_res.get("mode") or "options_only")
        layout_hint = str(vlm_res.get("layout_hint") or "custom")
        labels_inside = bool(vlm_res.get("labels_inside_boxes", True))

        raw_stem = vlm_res.get("stem_box")
        if isinstance(raw_stem, (list, tuple)) and len(raw_stem) == 4:
            px_stem = _norm1000_to_px(list(raw_stem), w, h)
            stem_box = list(layout_engine.snap_box_to_ink(bgr, tuple(px_stem), max_expand=14))

        raw_opts = vlm_res.get("option_boxes") or {}
        for lbl in opts:
            box_val = raw_opts.get(lbl) or raw_opts.get(lbl.lower())
            if isinstance(box_val, (list, tuple)) and len(box_val) == 4:
                px_opt = _norm1000_to_px(list(box_val), w, h)
                option_boxes[lbl] = list(layout_engine.snap_box_to_ink(bgr, tuple(px_opt), max_expand=12))
    except Exception as exc:  # noqa: BLE001
        logger.warning("VLM 智能拆图识别降级为几何切分 asset=%s err=%s", asset_id, exc)
        detector = "fallback_grid"
        warnings.append(f"AI 视觉识别暂不可用（{str(exc)[:80]}），已按版面几何结构生成初稿框，请拖动微调")

    if len(option_boxes) < len(opts):
        fb = _fallback_split_boxes(bgr, opts)
        if detector == "vlm":
            warnings.append("部分选项框未识别完整，已用几何网格补齐")
        if stem_box is None and fb["stem_box"] is not None and mode == "stem_plus_options":
            stem_box = fb["stem_box"]
        for lbl in opts:
            if lbl not in option_boxes and lbl in fb["option_boxes"]:
                option_boxes[lbl] = fb["option_boxes"][lbl]
        if detector != "vlm":
            mode = fb["mode"]
            layout_hint = fb["layout_hint"]
            stem_box = fb["stem_box"]

    # 生成预览图（不写数据库 / 不污染媒体库）
    preview_crops: dict[str, str] = {}
    if stem_box is not None:
        x1, y1, x2, y2 = _clamp_box(stem_box, w, h)
        preview_crops["STEM"] = _to_data_url(_encode_png(bgr[y1:y2, x1:x2]))
    for lbl, box in option_boxes.items():
        x1, y1, x2, y2 = _clamp_box(box, w, h)
        sub = bgr[y1:y2, x1:x2]
        if strip_labels:
            sub = layout_engine.strip_option_label_footer(sub, use_ocr=True)
        preview_crops[lbl] = _to_data_url(_encode_png(sub))

    return {
        "asset_id": int(asset_id),
        "image_url": f"/api/v1/media/assets/{int(asset_id)}/file",
        "width": w,
        "height": h,
        "detector": detector,
        "mode": mode,
        "layout_hint": layout_hint,
        "labels_inside_boxes": labels_inside,
        "stem_box": stem_box,
        "option_boxes": option_boxes,
        "preview_crops": preview_crops,
        "warnings": warnings,
    }


def _upload_cropped_sub(
    *,
    org_id: int,
    user,
    sub_bgr: np.ndarray,
    filename: str,
) -> dict[str, Any]:
    png_bytes = _encode_png(sub_bgr)
    sh, sw = sub_bgr.shape[:2]
    asset = MediaService.upload_directly(
        org_id=org_id,
        kind=AssetKind.QUESTION_FIGURE,
        filename=filename,
        data=png_bytes,
        mime="image/png",
        created_by_id=getattr(user, "id", None),
        width=sw,
        height=sh,
    )
    return {
        "asset_id": asset.id,
        "url": f"/api/v1/media/assets/{asset.id}/file",
        "width": sw,
        "height": sh,
        "filename": filename,
    }


@transaction.atomic
def apply_smart_split_figure(
    *,
    org_id: int,
    user,
    source_asset_id: int,
    stem_box: list[int] | None,
    option_boxes: dict[str, list[int]],
    strip_labels: bool = True,
    question_id: int | None = None,
    source_image_id: int | None = None,
    clear_placeholder_options: bool = True,
) -> dict[str, Any]:
    """应用智能拆图框：裁出题干图与各选项图上传为新 Asset；传入 question_id 时原子写回题库。"""
    if not option_boxes and not stem_box:
        raise ValidationFailed(detail="至少需要保留一个题干框或选项框")

    _raw_bytes, bgr = _decode_asset_bgr(org_id, source_asset_id)
    h, w = bgr.shape[:2]

    stem_asset: dict[str, Any] | None = None
    if stem_box is not None:
        x1, y1, x2, y2 = _clamp_box(stem_box, w, h)
        stem_asset = _upload_cropped_sub(
            org_id=org_id,
            user=user,
            sub_bgr=bgr[y1:y2, x1:x2],
            filename=f"split_stem_{source_asset_id}.png",
        )

    option_assets: dict[str, dict[str, Any]] = {}
    for raw_lbl, box in (option_boxes or {}).items():
        lbl = str(raw_lbl).strip().upper()
        if not lbl:
            continue
        x1, y1, x2, y2 = _clamp_box(box, w, h)
        sub = bgr[y1:y2, x1:x2]
        if strip_labels:
            sub = layout_engine.strip_option_label_footer(sub, use_ocr=True)
        option_assets[lbl] = _upload_cropped_sub(
            org_id=org_id,
            user=user,
            sub_bgr=sub,
            filename=f"split_opt_{lbl}_{source_asset_id}.png",
        )

    detached_image_id: int | None = None
    created_figures: list[dict[str, Any]] = []

    if question_id is not None:
        q = Question.objects.for_org(org_id).private_only().filter(pk=int(question_id)).first()
        if q is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在或无权编辑")

        # 1. 解挂原合成图（若指定 source_image_id 且归属本题）
        if source_image_id is not None:
            old_img = (
                QuestionImage.objects.for_org(org_id)
                .filter(pk=int(source_image_id), question_id=q.id)
                .first()
            )
            if old_img is not None:
                QuestionService.detach_figure(
                    org_id=org_id,
                    image_id=old_img.id,
                    operator_id=getattr(user, "id", None),
                    reason="智能拆图替换原合成图",
                )
                detached_image_id = old_img.id

        # 2. 挂载并确认新题干图
        if stem_asset is not None:
            seq = (
                QuestionImage.objects.for_org(org_id)
                .filter(question_id=q.id, attach_point="STEM")
                .count()
                + 1
            )
            img = QuestionService.attach_figure(
                org_id=org_id,
                question_id=q.id,
                asset_id=stem_asset["asset_id"],
                attach_point="STEM",
                seq_in_question=seq,
                src_path="CROPPED",
                source_ref={"split_from_asset_id": int(source_asset_id)},
            )
            QuestionService.confirm_figure(
                org_id=org_id,
                image_id=img.id,
                method="TEACHER",
                operator_id=getattr(user, "id", None),
                operator=user,
            )
            created_figures.append({"id": img.id, "attach_point": "STEM", **stem_asset})

        # 3. 挂载并确认各选项图（解挂同挂载点旧图 + 清理占位文字）
        for idx, (lbl, o_asset) in enumerate(sorted(option_assets.items()), start=1):
            ap = option_attach_point(lbl)
            existing_opt_imgs = list(
                QuestionImage.objects.for_org(org_id).filter(question_id=q.id, attach_point=ap)
            )
            for old_oimg in existing_opt_imgs:
                QuestionService.detach_figure(
                    org_id=org_id,
                    image_id=old_oimg.id,
                    operator_id=getattr(user, "id", None),
                    reason=f"智能拆图替换选项 {lbl} 配图",
                )
            img = QuestionService.attach_figure(
                org_id=org_id,
                question_id=q.id,
                asset_id=o_asset["asset_id"],
                attach_point=ap,
                seq_in_question=idx,
                src_path="CROPPED",
                source_ref={"split_from_asset_id": int(source_asset_id), "option": lbl},
            )
            QuestionService.confirm_figure(
                org_id=org_id,
                image_id=img.id,
                method="TEACHER",
                operator_id=getattr(user, "id", None),
                operator=user,
            )
            created_figures.append({"id": img.id, "attach_point": ap, **o_asset})

            if clear_placeholder_options:
                opt_obj = QuestionOption.objects.for_org(org_id).filter(question=q, label=lbl).first()
                if opt_obj is not None and _OPT_PLACEHOLDER_RE.match(opt_obj.content_text or ""):
                    opt_obj.content_text = ""
                    opt_obj.content_html = ""
                    opt_obj.save(update_fields=["content_text", "content_html"])

        q.sync_figure_counters(save=True)

    return {
        "stem_asset": stem_asset,
        "option_assets": option_assets,
        "detached_image_id": detached_image_id,
        "created_figures": created_figures,
    }


def slice_figure_by_dividers(
    *,
    org_id: int,
    user,
    asset_id: int,
    layout: str,
    x_splits: list[float],
    y_split: float | None = None,
    strip_labels: bool = True,
) -> dict[str, Any]:
    """按分割线（1x4 或 2x2）切出 A/B/C/D 四张新图片资源。"""
    raw_bytes = MediaService.read_bytes(org_id=org_id, asset_id=int(asset_id))
    parts = layout_engine.slice_by_dividers(
        raw_bytes,
        layout=layout,
        x_splits=x_splits,
        y_split=y_split,
        strip_labels=strip_labels,
    )
    options: dict[str, dict[str, Any]] = {}
    for lbl, png_bytes in parts.items():
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        sub_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        sh, sw = sub_bgr.shape[:2] if sub_bgr is not None else (0, 0)
        asset = MediaService.upload_directly(
            org_id=org_id,
            kind=AssetKind.QUESTION_FIGURE,
            filename=f"sliced_{lbl}_{asset_id}.png",
            data=png_bytes,
            mime="image/png",
            created_by_id=getattr(user, "id", None),
            width=sw,
            height=sh,
        )
        options[lbl] = {
            "asset_id": asset.id,
            "url": f"/api/v1/media/assets/{asset.id}/file",
            "width": sw,
            "height": sh,
        }
    return {"options": options}


def erase_figure(
    *,
    org_id: int,
    user,
    asset_id: int,
    strokes: list[dict[str, Any]] | None = None,
    rects: list[list[float]] | None = None,
    auto_trim: bool = False,
) -> dict[str, Any]:
    """画笔/矩形橡皮擦涂白图片局部，上传新图片资源并返回。"""
    raw_bytes = MediaService.read_bytes(org_id=org_id, asset_id=int(asset_id))
    cleaned_bytes = layout_engine.erase_image_regions(
        raw_bytes,
        strokes=strokes,
        rects=rects,
        auto_trim=auto_trim,
    )
    arr = np.frombuffer(cleaned_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    sh, sw = bgr.shape[:2] if bgr is not None else (0, 0)
    asset = MediaService.upload_directly(
        org_id=org_id,
        kind=AssetKind.QUESTION_FIGURE,
        filename=f"erased_{asset_id}.png",
        data=cleaned_bytes,
        mime="image/png",
        created_by_id=getattr(user, "id", None),
        width=sw,
        height=sh,
    )
    return {
        "asset_id": asset.id,
        "url": f"/api/v1/media/assets/{asset.id}/file",
        "width": sw,
        "height": sh,
    }


def crop_figure(
    *,
    org_id: int,
    user,
    asset_id: int,
    box: list[Any],
    normalized: bool = False,
) -> dict[str, Any]:
    """对图片按框选区域裁剪，上传新图片资源并返回。"""
    _raw_bytes, bgr = _decode_asset_bgr(org_id, asset_id)
    h, w = bgr.shape[:2]
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValidationFailed(detail="crop box 必须是 [x1, y1, x2, y2]")
    if normalized:
        # 兼容 [0..1] 与 [0..1000] 两种归一化坐标
        max_v = max(float(v) for v in box)
        scale = (w, h) if max_v <= 1.001 else (w / 1000.0, h / 1000.0)
        px_box = _clamp_box(
            [box[0] * scale[0], box[1] * scale[1], box[2] * scale[0], box[3] * scale[1]],
            w,
            h,
        )
    else:
        px_box = _clamp_box(box, w, h)
    x1, y1, x2, y2 = px_box
    if (x2 - x1) < 8 or (y2 - y1) < 8:
        raise ValidationFailed(detail="裁剪区域过小（至少 8x8 像素）")

    return _upload_cropped_sub(
        org_id=org_id,
        user=user,
        sub_bgr=bgr[y1:y2, x1:x2],
        filename=f"cropped_{asset_id}.png",
    )


def _draft_to_raw_segment(payload: dict[str, Any]) -> dict[str, Any]:
    """将题库编辑抽屉草稿转成与 `ingest` 同构的 `raw_segment`。"""
    qtype = str(payload.get("type") or payload.get("qtype") or "SINGLE_CHOICE").upper()
    stem_text = str(payload.get("stem_text") or "").strip()
    explanation = str(payload.get("explanation") or "").strip()
    options_in = payload.get("options") or []
    options: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []

    for fig in payload.get("figures") or []:
        if not isinstance(fig, dict):
            continue
        aid = fig.get("asset_id")
        if aid:
            figures.append({
                "asset_id": int(aid),
                "attach_point": str(fig.get("attach_point") or "STEM").upper(),
                "url": fig.get("url") or f"/api/v1/media/assets/{int(aid)}/file",
            })

    for opt in options_in:
        if not isinstance(opt, dict):
            continue
        lbl = str(opt.get("label") or "").strip().upper()
        if not lbl:
            continue
        options.append({
            "label": lbl,
            "content_text": str(opt.get("content_text") or "").strip(),
        })
        aid = opt.get("image_asset_id")
        if aid:
            ap = option_attach_point(lbl)
            if not any(f.get("attach_point") == ap and f.get("asset_id") == int(aid) for f in figures):
                figures.append({
                    "asset_id": int(aid),
                    "attach_point": ap,
                    "url": f"/api/v1/media/assets/{int(aid)}/file",
                })

    ans_obj = payload.get("answer")
    answer_raw = str(payload.get("answer_raw") or "").strip()
    if not answer_raw and isinstance(ans_obj, dict):
        if "value" in ans_obj and ans_obj["value"] not in (None, ""):
            val = ans_obj["value"]
            if isinstance(val, bool):
                answer_raw = "对" if val else "错"
            else:
                answer_raw = str(val)
        elif isinstance(ans_obj.get("values"), list) and ans_obj["values"]:
            answer_raw = "".join(str(x) for x in ans_obj["values"])
        elif isinstance(ans_obj.get("blanks"), list) and ans_obj["blanks"]:
            answer_raw = "；".join(str(b.get("value") or "") for b in ans_obj["blanks"])
        elif ans_obj.get("text"):
            answer_raw = str(ans_obj["text"])

    return {
        "qtype": qtype,
        "stem_text": stem_text,
        "options": options,
        "figures": figures,
        "answer": ans_obj,
        "answer_raw": answer_raw,
        "explanation": explanation,
        "sub_questions": payload.get("sub_questions") or [],
    }


def ai_solve_question_draft(
    *,
    org_id: int,
    user,
    payload: dict[str, Any],
    mode: str = "all",
    override_multi: bool | None = None,
    force_explanation: bool = False,
) -> dict[str, Any]:
    """对编辑抽屉中的草稿载荷调用共用 AI 求解与交叉复核。"""
    raw = _draft_to_raw_segment(payload)
    qid = payload.get("question_id") or "draft"
    res = ai_solver.solve_raw_payload(
        org_id=org_id,
        user=user,
        raw=raw,
        entity_id=qid,
        mode=mode,
        override_multi=override_multi,
        force_explanation=force_explanation,
    )
    out_raw = res["raw"]
    return {
        "answer": out_raw.get("answer"),
        "answer_raw": out_raw.get("answer_raw") or "",
        "explanation": out_raw.get("explanation") or "",
        "review": res.get("review"),
        "warnings": out_raw.get("warnings") or [],
        "figures": out_raw.get("figures") or [],
        "skipped": res["skipped"],
    }


def ai_optimize_question_draft(
    *,
    org_id: int,
    user,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """复用导入阶段 `ai_rewrite.optimize_item()` 对草稿执行四段润色建议。"""
    raw = _draft_to_raw_segment(payload)
    course_id = payload.get("course_id") or 0
    qid = int(payload.get("question_id") or 0)
    pseudo_item = SimpleNamespace(
        id=qid,
        org_id=org_id,
        raw_segment=raw,
        batch=SimpleNamespace(course_id=course_id, org_id=org_id),
    )
    return ai_rewrite.optimize_item(
        org_id=org_id,
        teacher_id=getattr(user, "id", None),
        item=pseudo_item,
    )


def ai_suggest_question_meta(
    *,
    org_id: int,
    user,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """根据题干/选项/解析，在当前课程下推荐任务、知识点、难度与认知层次。"""
    from apps.ai.base import AIRequest
    from apps.ai.masking import sanitize
    from apps.ai.models import AITask
    from apps.ai.orchestrator import STATUS_SUCCESS, AIOrchestrator, CallContext
    from apps.knowledge.models import KnowledgeNode, Task

    course_id = payload.get("course_id")
    if not course_id:
        raise ValidationFailed(detail="请先选择课程再推荐知识点与属性")
    course_id = int(course_id)

    tasks = list(
        Task.objects.for_org(org_id)
        .filter(course_id=course_id)
        .order_by("sort_order", "id")
        .values("id", "name")
    )
    nodes = list(
        KnowledgeNode.objects.for_org(org_id)
        .filter(course_id=course_id)
        .order_by("id")
        .values("id", "code", "name", "task_id")[:180]
    )
    valid_task_ids = {t["id"] for t in tasks}
    valid_node_map = {n["id"]: n for n in nodes}

    raw = _draft_to_raw_segment(payload)
    tree_lines = [
        f"- task_id={n['task_id']} node_id={n['id']} [{n['code'] or ''}] {n['name']}"
        for n in nodes
    ]
    if not tree_lines and tasks:
        tree_lines = [f"- task_id={t['id']} {t['name']}" for t in tasks]

    schema = {
        "type": "object",
        "properties": {
            "task_id": {"type": ["integer", "null"]},
            "node_ids": {"type": "array", "items": {"type": "integer"}},
            "difficulty": {"type": "number"},
            "cognitive_level": {"type": "string", "enum": ["REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE"]},
            "reason": {"type": "string"},
        },
        "required": ["node_ids", "difficulty", "cognitive_level"],
    }
    sys_prompt = (
        "你是职业教育教研标引专家。请根据题目内容，从给定的课程任务/知识点列表中选出最匹配的 1~3 个知识点 ID，"
        "并评估题目难度（1.0~5.0）和认知层次（REMEMBER=识记，UNDERSTAND=理解，APPLY=应用，ANALYZE=分析）。只输出合法 JSON。"
    )
    opts_txt = "\n".join(f"{o['label']}. {o['content_text']}" for o in raw.get("options") or [])
    user_prompt = (
        f"题型：{raw['qtype']}\n"
        f"题干：{raw['stem_text']}\n"
        + (f"选项：\n{opts_txt}\n" if opts_txt else "")
        + (f"解析：{raw['explanation']}\n" if raw.get("explanation") else "")
        + "\n可选知识点列表：\n"
        + ("\n".join(tree_lines) if tree_lines else "（当前课程暂无知识点树）")
    )

    san_payload, mapping, field_names = sanitize(
        {"prompt_text": user_prompt},
        org_id=org_id,
        persist_mapping=False,
    )
    req = AIRequest(
        task=AITask.GEN_EXPLANATION,
        prompt_template_key="suggest_question_meta.v1",
        payload=san_payload,
        org_id=org_id,
        teacher_id=getattr(user, "id", None),
        idempotency_key=f"{AITask.GEN_EXPLANATION}:suggest_meta:{uuid.uuid4().hex[:12]}",
        output_schema=schema,
        options={"temperature": 0.1},
        max_cost_yuan=0.10,
        timeout_override=45,
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=getattr(user, "id", None),
        business_type="question_studio_meta",
        business_id=int(payload.get("question_id") or 0),
        system_prompt=sys_prompt,
        mapping=mapping,
        field_names=field_names,
    )
    res = AIOrchestrator.invoke(req, ctx=ctx)
    if res.status != STATUS_SUCCESS:
        raise ValidationFailed(detail=res.error_message or "AI 属性推荐失败")

    m = re.search(r"\{[\s\S]*\}", str(res.raw_text or ""))
    if not m:
        raise ValidationFailed(detail="AI 属性推荐返回格式无效")
    parsed = json.loads(m.group(0))

    picked_nodes = [int(nid) for nid in (parsed.get("node_ids") or []) if int(nid) in valid_node_map]
    picked_task = parsed.get("task_id")
    if picked_task is not None and int(picked_task) not in valid_task_ids:
        picked_task = None
    if picked_task is None and picked_nodes:
        picked_task = valid_node_map[picked_nodes[0]]["task_id"]

    diff = float(parsed.get("difficulty") or 3.0)
    diff = round(max(1.0, min(5.0, diff)), 1)
    cog = str(parsed.get("cognitive_level") or "UNDERSTAND").upper()
    if cog not in ("REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE"):
        cog = "UNDERSTAND"

    return {
        "task_id": picked_task,
        "node_ids": picked_nodes[:3],
        "difficulty": diff,
        "cognitive_level": cog,
        "reason": str(parsed.get("reason") or ""),
    }
