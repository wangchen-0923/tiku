"""导入题目一键求解、多 AI 交叉复核、多模态看图解题与作图草图渲染（2026-12-24）。

核心职责：
1. `get_solver_config()` / `save_solver_config()`：读写机构级 `Org.ai_config["ingest_ai_solver"]`，
   支持单 AI / 多 AI 交叉复核开关、主解与最多 2 个复核模型（支持跨凭证或同凭证自定义模型名）、
   作图题 SVG 草图开关。
2. `_build_item_images()`：把题干图、`group_shared_figure` 共用零件图与 `OPTION_A..D` 选项图合成为
   带清晰标签的高清视觉输入，彻底解决带图题「盲猜」问题。
3. `render_svg_to_png()`：安全解析模型返回的工程矢量 `<svg>` 并用 Pillow 渲染为白底高清 PNG
   作为作图题参考草图（路线 B）。
4. `solve_item()` / `adopt_review_choice()`：单题/批量一键生成答案与解析、复核已有答案、
   多模型独立作答交叉比对、分歧标红提示及一键采纳。
"""

from __future__ import annotations

import base64
import copy
import io
import logging
import re
import uuid
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import STATUS_SUCCESS, AIOrchestrator, CallContext
from apps.ai.providers import ModelRoute
from apps.billing import credentials as creds
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.media.models import Asset, AssetKind
from apps.media.services import MediaService
from apps.media.storage import get_backend
from apps.org.models import Org
from apps.questionbank.explain_service import clean_explanation_markdown

logger = logging.getLogger(__name__)

SOLVER_CONFIG_KEY = "ingest_ai_solver"

DEFAULT_SOLVER_CONFIG: dict[str, Any] = {
    "multi_ai_enabled": False,
    "primary": {"credential_id": None, "model": ""},
    "reviewers": [],
    "drawing_svg_enabled": True,
}

_SOLVER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["explanation", "confidence"],
    "properties": {
        "answer": {"type": "string"},
        "explanation": {"type": "string"},
        "confidence": {"type": "number"},
        "insufficient_evidence": {"type": "boolean"},
        "sketch_svg": {"type": "string"},
    },
}


# ══════════════════════════════════════════════════════════════
#  配置读写
# ══════════════════════════════════════════════════════════════


def _normalize_slot(raw: Any, *, org_id: int, user_id: int | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"credential_id": None, "model": ""}
    cid = raw.get("credential_id")
    model = str(raw.get("model") or "").strip()[:100]
    if cid in (None, "", 0):
        return {"credential_id": None, "model": model}
    try:
        cid_int = int(cid)
    except (TypeError, ValueError) as exc:
        raise ValidationFailed(detail="credential_id 必须为整数") from exc
    creds.resolve_by_id(org_id=org_id, user_id=user_id, credential_id=cid_int)
    return {"credential_id": cid_int, "model": model}


def get_solver_config(*, org_id: int, user_id: int | None) -> dict[str, Any]:
    """读取机构级 AI 求解/复核配置与当前可用凭证列表。"""
    org = Org.objects.filter(pk=org_id).first()
    if org is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="机构不存在")
    raw = (org.ai_config or {}).get(SOLVER_CONFIG_KEY)
    cfg = copy.deepcopy(DEFAULT_SOLVER_CONFIG)
    if isinstance(raw, dict):
        cfg["multi_ai_enabled"] = bool(raw.get("multi_ai_enabled", False))
        cfg["drawing_svg_enabled"] = bool(raw.get("drawing_svg_enabled", True))
        if isinstance(raw.get("primary"), dict):
            cfg["primary"] = {
                "credential_id": raw["primary"].get("credential_id"),
                "model": str(raw["primary"].get("model") or ""),
            }
        revs = raw.get("reviewers") or []
        if isinstance(revs, list):
            cfg["reviewers"] = [
                {
                    "credential_id": r.get("credential_id"),
                    "model": str(r.get("model") or ""),
                }
                for r in revs[:2]
                if isinstance(r, dict)
            ]
    return {
        "config": cfg,
        "credentials": creds.list_usable(org_id=org_id, user_id=user_id),
    }


def save_solver_config(
    *, org_id: int, user_id: int | None, data: dict[str, Any]
) -> dict[str, Any]:
    """保存机构级 AI 求解/复核配置。"""
    org = Org.objects.filter(pk=org_id).first()
    if org is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="机构不存在")
    if not isinstance(data, dict):
        raise ValidationFailed(detail="配置格式无效")

    primary = _normalize_slot(data.get("primary") or {}, org_id=org_id, user_id=user_id)
    raw_revs = data.get("reviewers") or []
    if not isinstance(raw_revs, list):
        raise ValidationFailed(detail="reviewers 必须为数组")
    reviewers = [
        _normalize_slot(r, org_id=org_id, user_id=user_id)
        for r in raw_revs[:2]
    ]
    # 过滤掉未配置凭证也未填模型的空槽位
    reviewers = [r for r in reviewers if r["credential_id"] or r["model"]]

    cfg = {
        "multi_ai_enabled": bool(data.get("multi_ai_enabled", False)),
        "drawing_svg_enabled": bool(data.get("drawing_svg_enabled", True)),
        "primary": primary,
        "reviewers": reviewers,
    }
    ai_cfg = dict(org.ai_config or {})
    ai_cfg[SOLVER_CONFIG_KEY] = cfg
    org.ai_config = ai_cfg
    org.save(update_fields=["ai_config"])
    return get_solver_config(org_id=org_id, user_id=user_id)


# ══════════════════════════════════════════════════════════════
#  多模态图片组装（题干图 + 共用图 + A/B/C/D 选项网格拼图）
# ══════════════════════════════════════════════════════════════


def _bytes_to_jpeg_data_url(raw_bytes: bytes, *, max_side: int = 1400) -> str:
    im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    w, h = im.size
    if max(w, h) > max_side:
        r = max_side / float(max(w, h))
        im = im.resize((max(1, int(w * r)), max(1, int(h * r))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _load_asset_bytes(asset_id: int | None) -> bytes | None:
    if not asset_id:
        return None
    asset = Asset.objects.filter(pk=asset_id).first()
    if asset is None or not asset.oss_key:
        return None
    try:
        return get_backend().get(asset.oss_key)
    except Exception:  # noqa: BLE001
        logger.warning("读取配图失败 asset_id=%s", asset_id)
        return None


def _compose_option_montage(opt_imgs: list[tuple[str, bytes]]) -> str | None:
    """将多个选项图拼成带大号『选项 A/B/C/D』角标的 2x2 白底高清对比图。"""
    if not opt_imgs:
        return None
    parsed: list[tuple[str, Image.Image]] = []
    for lbl, b in opt_imgs:
        try:
            im = Image.open(io.BytesIO(b)).convert("RGB")
            parsed.append((lbl, im))
        except Exception:  # noqa: BLE001
            continue
    if not parsed:
        return None

    cell_w, cell_h = 560, 420
    pad, header_h = 16, 44
    cols = 2 if len(parsed) > 1 else 1
    rows = (len(parsed) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * cell_w + (cols + 1) * pad, rows * cell_h + (rows + 1) * pad), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("msyh.ttc", 26)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()

    for idx, (lbl, im) in enumerate(parsed):
        r, c = divmod(idx, cols)
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + pad)
        draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], outline=(180, 190, 210), width=2)
        draw.rectangle([x0, y0, x0 + cell_w, y0 + header_h], fill=(239, 246, 255))
        draw.text((x0 + 14, y0 + 8), f"Option {lbl}", fill=(29, 78, 216), font=font)

        avail_w = cell_w - 20
        avail_h = cell_h - header_h - 16
        iw, ih = im.size
        scale = min(avail_w / max(1, iw), avail_h / max(1, ih))
        nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
        resized = im.resize((nw, nh), Image.Resampling.LANCZOS)
        ox = x0 + (cell_w - nw) // 2
        oy = y0 + header_h + (avail_h - nh) // 2
        canvas.paste(resized, (ox, oy))

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _build_item_images(raw: dict[str, Any]) -> list[str]:
    """提取本题全部题干图/共用零件图与选项拼接图，返回 data URL 列表。"""
    urls: list[str] = []
    figs = [f for f in (raw.get("figures") or []) if isinstance(f, dict)]
    opt_imgs: list[tuple[str, bytes]] = []

    for f in figs:
        pt = str(f.get("attach_point") or "STEM").upper()
        if pt == "ANSWER_SKETCH" or f.get("is_ai_sketch"):
            continue
        b = _load_asset_bytes(f.get("asset_id"))
        if not b:
            continue
        if pt.startswith("OPTION_"):
            lbl = pt.removeprefix("OPTION_")
            opt_imgs.append((lbl, b))
        else:
            urls.append(_bytes_to_jpeg_data_url(b))

    shared = raw.get("group_shared_figure")
    if isinstance(shared, dict) and shared.get("asset_id") and not urls:
        sb = _load_asset_bytes(shared.get("asset_id"))
        if sb:
            urls.append(_bytes_to_jpeg_data_url(sb))

    if opt_imgs:
        opt_imgs.sort(key=lambda x: x[0])
        montage = _compose_option_montage(opt_imgs)
        if montage:
            urls.append(montage)

    return urls[:4]


# ══════════════════════════════════════════════════════════════
#  作图题 SVG → 白底高清 PNG 安全渲染（路线 B）
# ══════════════════════════════════════════════════════════════


def _parse_num(v: Any, default: float = 0.0) -> float:
    if v is None:
        return default
    s = re.sub(r"[^0-9.\-+eE]", "", str(v))
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    x1: float, y1: float, x2: float, y2: float,
    *, color: tuple[int, int, int], width: int, dashed: bool,
) -> None:
    if not dashed:
        draw.line([(x1, y1), (x2, y2)], fill=color, width=width)
        return
    dx, dy = x2 - x1, y2 - y1
    dist = (dx * dx + dy * dy) ** 0.5
    if dist < 1:
        return
    dash_len, gap_len = 10.0, 6.0
    step = dash_len + gap_len
    ux, uy = dx / dist, dy / dist
    cur = 0.0
    while cur < dist:
        end = min(dist, cur + dash_len)
        draw.line(
            [(x1 + ux * cur, y1 + uy * cur), (x1 + ux * end, y1 + uy * end)],
            fill=color,
            width=width,
        )
        cur += step


def render_svg_to_png(svg_text: str) -> bytes | None:
    """安全解析白名单 SVG 基本几何图元并渲染为 900x600 白底工程草图 PNG。"""
    src = str(svg_text or "").strip()
    if "<svg" not in src.lower():
        return None
    m = re.search(r"<svg[\s\S]*?</svg>", src, re.IGNORECASE)
    if not m:
        return None
    try:
        root = ET.fromstring(m.group(0))
    except ET.ParseError:
        return None

    vb = str(root.attrib.get("viewBox") or "").replace(",", " ").split()
    if len(vb) == 4:
        vx, vy, vw, vh = [_parse_num(x) for x in vb]
        if vw <= 0 or vh <= 0:
            vx, vy, vw, vh = 0.0, 0.0, 600.0, 400.0
    else:
        vx, vy = 0.0, 0.0
        vw = max(100.0, _parse_num(root.attrib.get("width"), 600.0))
        vh = max(100.0, _parse_num(root.attrib.get("height"), 400.0))

    out_w, out_h = 900, 600
    pad = 36
    scale = min((out_w - 2 * pad) / vw, (out_h - 2 * pad) / vh)
    ox = pad + (out_w - 2 * pad - vw * scale) / 2.0
    oy = pad + (out_h - 2 * pad - vh * scale) / 2.0

    def tx(x: float) -> float:
        return ox + (x - vx) * scale

    def ty(y: float) -> float:
        return oy + (y - vy) * scale

    img = Image.new("RGB", (out_w, out_h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("msyh.ttc", 18)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()

    # 右上角轻量「AI 参考草图」水印标，提醒教师人工核对
    draw.text((16, 12), "AI Sketch (Ref)", fill=(130, 145, 165), font=font)

    drawn_count = 0
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag in ("script", "foreignobject", "image", "iframe"):
            continue
        stroke_attr = str(elem.attrib.get("stroke") or "#111827").lower()
        color = (220, 38, 38) if ("red" in stroke_attr or "#e" in stroke_attr or "#d" in stroke_attr or "#f" in stroke_attr) else (17, 24, 39)
        sw = max(1, min(6, int(round(_parse_num(elem.attrib.get("stroke-width"), 2.0) * min(1.8, scale)))))
        dashed = bool(elem.attrib.get("stroke-dasharray"))

        if tag == "line":
            x1, y1 = tx(_parse_num(elem.attrib.get("x1"))), ty(_parse_num(elem.attrib.get("y1")))
            x2, y2 = tx(_parse_num(elem.attrib.get("x2"))), ty(_parse_num(elem.attrib.get("y2")))
            _draw_dashed_line(draw, x1, y1, x2, y2, color=color, width=sw, dashed=dashed)
            drawn_count += 1
        elif tag == "rect":
            x, y = tx(_parse_num(elem.attrib.get("x"))), ty(_parse_num(elem.attrib.get("y")))
            w, h = _parse_num(elem.attrib.get("width")) * scale, _parse_num(elem.attrib.get("height")) * scale
            if w > 0 and h > 0:
                pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
                for a, b in zip(pts, pts[1:]):
                    _draw_dashed_line(draw, a[0], a[1], b[0], b[1], color=color, width=sw, dashed=dashed)
                drawn_count += 1
        elif tag == "circle":
            cx, cy = tx(_parse_num(elem.attrib.get("cx"))), ty(_parse_num(elem.attrib.get("cy")))
            r = _parse_num(elem.attrib.get("r")) * scale
            if r > 0:
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=sw)
                drawn_count += 1
        elif tag == "ellipse":
            cx, cy = tx(_parse_num(elem.attrib.get("cx"))), ty(_parse_num(elem.attrib.get("cy")))
            rx, ry = _parse_num(elem.attrib.get("rx")) * scale, _parse_num(elem.attrib.get("ry")) * scale
            if rx > 0 and ry > 0:
                draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], outline=color, width=sw)
                drawn_count += 1
        elif tag in ("polyline", "polygon"):
            nums = [float(n) for n in re.findall(r"[-+]?\d*\.?\d+", elem.attrib.get("points") or "")]
            pts = [(tx(nums[i]), ty(nums[i + 1])) for i in range(0, len(nums) - 1, 2)]
            if len(pts) >= 2:
                if tag == "polygon":
                    pts.append(pts[0])
                for a, b in zip(pts, pts[1:]):
                    _draw_dashed_line(draw, a[0], a[1], b[0], b[1], color=color, width=sw, dashed=dashed)
                drawn_count += 1
        elif tag == "text":
            content = (elem.text or "").strip()
            if content:
                x, y = tx(_parse_num(elem.attrib.get("x"))), ty(_parse_num(elem.attrib.get("y")))
                draw.text((x, max(0.0, y - 14)), content[:40], fill=color, font=font)
                drawn_count += 1

    if drawn_count == 0:
        return None
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════
#  答案归一化比对与提示词构建
# ══════════════════════════════════════════════════════════════


def normalize_answer_for_compare(qtype: str, answer_text: str) -> str:
    """归一化答案用于多模型交叉比对，消除大小写/空格/尾随零差异。"""
    s = str(answer_text or "").strip()
    if not s:
        return ""
    qt = (qtype or "").upper()
    if qt in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
        letters = sorted(set(re.findall(r"[A-H]", s.upper())))
        return "".join(letters) if letters else s.upper()
    if qt == "TRUE_FALSE":
        low = s.lower()
        if low in ("对", "正确", "t", "true", "√", "yes", "a"):
            return "TRUE"
        if low in ("错", "错误", "f", "false", "×", "no", "b"):
            return "FALSE"
        return s.upper()
    # 填空/计算：先尝试数值等价归一（如 0.050 -> 0.05），否则去多余空白
    compact = re.sub(r"\s+", "", s)
    try:
        dec = Decimal(compact)
        return str(dec.normalize())
    except InvalidOperation:
        return compact.lower()


def _build_solve_prompts(
    raw: dict[str, Any], *, has_images: bool, existing_answer: str, drawing_svg_enabled: bool
) -> tuple[str, str]:
    qtype = str(raw.get("qtype") or "SINGLE_CHOICE").upper()
    stem = str(raw.get("stem_text") or "").strip()
    sm = raw.get("shared_material")
    if isinstance(sm, dict):
        mat_txt = str(sm.get("text") or sm.get("prompt") or "").strip()
        if mat_txt and mat_txt not in stem:
            stem = f"【共用业务资料】\n{mat_txt}\n\n【本题问题】\n{stem}"
    opts = raw.get("options") or []

    extra_rules: list[str] = [
        "排版禁令：严禁输出 **加粗**、### 标题、- 列表、反引号等 Markdown 符号；全部采用纯文本换行与【标题】分段。",
        "公式规范：所有数学/机械符号和上下标公差使用标准 KaTeX（$...$）；JSON 字符串中的 LaTeX 反斜杠必须双写（如 \\\\frac{1}{2}、\\\\times、\\\\text{Ω}），严禁单反斜杠导致转义破坏。",
    ]
    if has_images:
        extra_rules.append(
            "看图要求：本题附带原卷配图或带「Option A/B/C/D」角标的选项对比图，必须先仔细辨识图中的元件标注、尺寸、投影与虚实线特征再推导结论。"
        )
    if qtype in ("CALCULATION", "ANALYSIS"):
        extra_rules.append(
            "计算题规范：explanation 必须按以下四段输出：\n"
            "【已知条件】列出题目给出的全部已知量与单位\n"
            "【选用公式】写出所依据的公式（KaTeX）\n"
            "【代入计算】写出分步代值演算过程\n"
            "【最终结果】给出最终数值与单位"
        )
    elif qtype == "DRAWING":
        extra_rules.append(
            "作图题规范：answer 简明写「见作图步骤与参考草图」；explanation 按【视图分析】【补线/作图步骤】【核查要点】分步写清需要补画的可见轮廓线（粗实线）与不可见轮廓线（细虚线）。"
        )
        if drawing_svg_enabled:
            extra_rules.append(
                "额外输出 sketch_svg 字段：提供一份简洁、规范的 SVG 工程参考草图（viewBox=\"0 0 600 400\"，仅使用 <line><rect><circle><polyline><polygon><text>，虚线加 stroke-dasharray=\"6,4\"，新补线可用 stroke=\"#dc2626\"）。"
            )
    else:
        extra_rules.append(
            "选择题/判断题/填空题规范：先说明考查知识点与正确依据，再逐项简析错误选项错在何处。"
        )

    if existing_answer:
        extra_rules.append(
            f"本题原参考答案为：{existing_answer}。请独立推导本题答案填在 answer 字段（单选填单个字母如 C，多选填如 AC，判断填「对」或「错」），并在 explanation 中给出完整严谨的解析。"
        )
    else:
        extra_rules.append(
            "answer 字段规范：单选只填单个大写字母（如 C），多选填字母串（如 AC），判断填「对」或「错」，填空填标准答案（多空用分号隔开）。"
        )

    sys_prompt = (
        "你是资深中国职业教育专业课教研专家（涵盖机械制图、机械基础、电子电工、财会等学科）。"
        "请只输出合法 JSON 对象，包含 answer、explanation、confidence（0~1）、insufficient_evidence（布尔）"
        + ("、sketch_svg（字符串）" if (qtype == "DRAWING" and drawing_svg_enabled) else "")
        + "。\n"
        + "\n".join(f"- {r}" for r in extra_rules)
    )

    lines = [f"题型：{qtype}", f"题干：{stem}"]
    if opts:
        lines.append("选项：")
        for o in opts:
            if isinstance(o, dict):
                lbl = str(o.get("label") or "").strip()
                txt = str(o.get("content_text") or "").strip()
                lines.append(f"{lbl}. {txt or '（见附图中 Option ' + lbl + '）'}")
    user_prompt = "\n".join(lines)
    return sys_prompt, user_prompt


def _invoke_slot(
    *,
    org_id: int,
    user_id: int | None,
    item_id: int,
    slot_name: str,
    slot_cfg: dict[str, Any] | None,
    sys_prompt: str,
    user_prompt: str,
    images: list[str],
    run_nonce: str,
) -> dict[str, Any]:
    """用指定模型槽位调用 AIOrchestrator（带多模态图片）。"""
    cred = None
    route_override: list[ModelRoute] = []
    respect_route = False
    model_label = "机构默认"

    cid = (slot_cfg or {}).get("credential_id")
    custom_model = str((slot_cfg or {}).get("model") or "").strip()
    if cid:
        cred = creds.resolve_by_id(org_id=org_id, user_id=user_id, credential_id=int(cid))
        chosen_model = custom_model or cred.model
        route_override = [ModelRoute(provider=cred.provider, model=chosen_model)]
        respect_route = True
        model_label = f"{cred.vendor}/{chosen_model}"
    elif custom_model:
        model_label = custom_model

    payload, mapping, field_names = sanitize(
        {"prompt_text": user_prompt},
        org_id=org_id,
        persist_mapping=False,
        images=images,
    )
    req = AIRequest(
        task=AITask.GEN_EXPLANATION,
        prompt_template_key="gen_explanation.v1",
        payload=payload,
        org_id=org_id,
        teacher_id=user_id,
        idempotency_key=f"{AITask.GEN_EXPLANATION}:ingest_item_{item_id}_{slot_name}:{run_nonce}",
        output_schema=_SOLVER_SCHEMA,
        options={"temperature": 0.15},
        max_cost_yuan=0.30,
        timeout_override=120,
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=user_id,
        business_type="ingest_item",
        business_id=item_id,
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
        return {
            "slot": slot_name,
            "model": model_label,
            "ok": False,
            "error": res.error_message or res.status,
            "answer": "",
            "explanation": "",
            "confidence": 0.0,
            "sketch_svg": "",
        }
    from apps.questionbank.explain_service import (
        clean_explanation_markdown,
        extract_claimed_choice_answer,
        repair_broken_latex,
    )

    data = res.restored_data(mapping) or res.data or {}
    ans = repair_broken_latex(str(data.get("answer") or "").strip())[:300]
    exp = clean_explanation_markdown(str(data.get("explanation") or ""))
    conf = max(0.0, min(1.0, float(data.get("confidence") or 0.7)))
    svg = str(data.get("sketch_svg") or "").strip()
    actual_model = f"{res.provider}/{res.model}" if res.model else model_label
    claimed_ans = extract_claimed_choice_answer(exp)
    return {
        "slot": slot_name,
        "model": actual_model,
        "ok": True,
        "error": "",
        "answer": ans,
        "explanation": exp,
        "claimed_answer": claimed_ans,
        "self_inconsistent": False,
        "confidence": conf,
        "sketch_svg": svg,
    }


# ══════════════════════════════════════════════════════════════
#  核心入口：单题一键求解与多 AI 交叉复核
# ══════════════════════════════════════════════════════════════


def solve_raw_payload(
    *,
    org_id: int,
    user,
    raw: dict[str, Any],
    entity_id: int | str = 0,
    mode: str = "all",
    override_multi: bool | None = None,
    force_explanation: bool = False,
) -> dict[str, Any]:
    """对单题 raw_segment 结构的载荷执行 AI 求解/补全解析/多 AI 交叉复核（不直接落库）。

    供导入校对 `solve_item()` 与题库编辑抽屉 `ai_solve_question_draft()` 共用，
    保证提示词、多模型并发、自洽性检查、参考答案冲突检测及作图题草图渲染唯一事实源。
    """
    from apps.ingest import pipeline
    from apps.media.models import AssetKind
    from apps.media.services import MediaService
    from apps.questionbank.explain_service import clean_explanation_markdown

    work_raw = dict(raw or {})
    if work_raw.get("kind") == "group":
        return {"raw": work_raw, "review": None, "skipped": True}

    qtype = str(work_raw.get("qtype") or "SINGLE_CHOICE").upper()
    existing_ans = str(work_raw.get("answer_raw") or "").strip()
    existing_exp = str(work_raw.get("explanation") or "").strip()

    if mode == "fill_missing" and existing_ans and existing_exp:
        return {"raw": work_raw, "review": work_raw.get("ai_review"), "skipped": True}
    if mode == "review_existing" and not existing_ans:
        return {"raw": work_raw, "review": work_raw.get("ai_review"), "skipped": True}

    cfg = get_solver_config(org_id=org_id, user_id=getattr(user, "id", None))["config"]
    use_multi = bool(cfg["multi_ai_enabled"]) if override_multi is None else bool(override_multi)
    drawing_svg = bool(cfg.get("drawing_svg_enabled", True))

    images = _build_item_images(work_raw)
    sys_prompt, user_prompt = _build_solve_prompts(
        work_raw,
        has_images=bool(images),
        existing_answer=existing_ans,
        drawing_svg_enabled=drawing_svg,
    )
    nonce = uuid.uuid4().hex[:10]

    slots: list[tuple[str, dict[str, Any] | None]] = [("primary", cfg.get("primary"))]
    if use_multi:
        for idx, rev in enumerate(cfg.get("reviewers") or [], start=1):
            slots.append((f"reviewer_{idx}", rev))

    def _run_slot(s_name: str, s_cfg: dict[str, Any] | None) -> dict[str, Any]:
        try:
            return _invoke_slot(
                org_id=org_id,
                user_id=getattr(user, "id", None),
                item_id=entity_id,
                slot_name=s_name,
                slot_cfg=s_cfg,
                sys_prompt=sys_prompt,
                user_prompt=user_prompt,
                images=images,
                run_nonce=nonce,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("AI 求解槽位失败 entity=%s slot=%s", entity_id, s_name)
            return {
                "slot": s_name,
                "model": str((s_cfg or {}).get("model") or s_name),
                "ok": False,
                "error": str(exc)[:200],
                "answer": "",
                "explanation": "",
                "confidence": 0.0,
                "sketch_svg": "",
            }

    if len(slots) <= 1:
        results = [_run_slot(slots[0][0], slots[0][1])]
    else:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=len(slots)) as pool:
            futs = [pool.submit(_run_slot, s_name, s_cfg) for s_name, s_cfg in slots]
            results = [f.result() for f in futs]

    ok_results = [r for r in results if r["ok"]]
    if not ok_results:
        err_msg = results[0].get("error") or "AI 调用失败"
        raise ValidationFailed(detail=f"AI 答案与解析生成失败：{err_msg}")

    if qtype == "SINGLE_CHOICE":
        for r in ok_results:
            claimed = str(r.get("claimed_answer") or "").strip()
            norm_r = normalize_answer_for_compare(qtype, r["answer"])
            if claimed and norm_r and claimed != norm_r:
                r["self_inconsistent"] = True
    any_self_inconsistent = any(bool(r.get("self_inconsistent")) for r in ok_results)

    primary_res = ok_results[0]
    norm_answers = [
        normalize_answer_for_compare(qtype, r["answer"])
        for r in ok_results
        if r["answer"]
    ]
    all_models_agree = len(set(norm_answers)) <= 1 if norm_answers else True

    # 1. 答案写回与告警清理
    warns = [str(w) for w in (work_raw.get("warnings") or []) if not str(w).startswith("AI_ANSWER_CONFLICT")]
    if not existing_ans and primary_res["answer"]:
        parsed, _w = pipeline._parse_answer(qtype, primary_res["answer"])  # noqa: SLF001
        if parsed is not None:
            work_raw["answer"] = parsed
        work_raw["answer_raw"] = primary_res["answer"]
        work_raw["answer_source"] = "AI"
    if str(work_raw.get("answer_raw") or "").strip() or work_raw.get("answer") not in (None, "", []):
        warns = [
            w for w in warns
            if not (w.startswith("ANSWER_MISSING") or w.startswith("NO_ANSWER") or w.startswith("AI_SUGGESTED_ANSWER"))
        ]

    # 2. 解析写回（原解析为空或单题显式重生成时更新；否则清洗旧解析中的 Markdown 星号）
    if (not existing_exp or force_explanation) and primary_res["explanation"]:
        work_raw["explanation"] = primary_res["explanation"]
    elif existing_exp:
        work_raw["explanation"] = clean_explanation_markdown(existing_exp)

    # 3. 作图题路线 B：SVG 转高清参考草图 PNG 并挂载 ANSWER_SKETCH
    if qtype == "DRAWING" and drawing_svg and primary_res.get("sketch_svg"):
        png_bytes = render_svg_to_png(primary_res["sketch_svg"])
        if png_bytes:
            asset = MediaService.upload_directly(
                org_id=org_id,
                kind=AssetKind.QUESTION_FIGURE,
                filename=f"ai_sketch_{entity_id}.png",
                data=png_bytes,
                mime="image/png",
                created_by_id=getattr(user, "id", None),
                width=900,
                height=600,
            )
            figs = [
                f for f in (work_raw.get("figures") or [])
                if isinstance(f, dict)
                and not (str(f.get("attach_point") or "").upper() == "ANSWER_SKETCH" or f.get("is_ai_sketch"))
            ]
            figs.append({
                "asset_id": asset.id,
                "url": f"/api/v1/media/assets/{asset.id}/file",
                "attach_point": "ANSWER_SKETCH",
                "binding_method": "AI_SKETCH",
                "is_ai_sketch": True,
                "needs_review": False,
                "filename": f"ai_sketch_{entity_id}.png",
                "width": 900,
                "height": 600,
            })
            work_raw["figures"] = figs

    # 4. 计算交叉复核状态
    review_status = "SINGLE"
    if existing_ans:
        norm_existing = normalize_answer_for_compare(qtype, existing_ans)
        mismatch_existing = bool(norm_answers and any(na != norm_existing for na in norm_answers))
        if mismatch_existing or not all_models_agree or any_self_inconsistent:
            review_status = "EXISTING_CONFLICT"
            warns.append(
                "AI_ANSWER_CONFLICT: 模型答案与解析结论不一致，请人工核对"
                if any_self_inconsistent
                else "AI_ANSWER_CONFLICT: AI 复核结果与原参考答案不一致，请人工核对"
            )
        else:
            review_status = "VERIFIED"
    else:
        if any_self_inconsistent:
            review_status = "CONFLICT"
            warns.append("AI_ANSWER_CONFLICT: 模型答案与解析结论不一致，请人工核对")
        elif len(ok_results) > 1:
            if all_models_agree:
                review_status = "AGREED"
            else:
                review_status = "CONFLICT"
                warns.append("AI_ANSWER_CONFLICT: 多模型给出的答案不一致，请人工选择")

    work_raw["warnings"] = list(dict.fromkeys(warns))
    work_raw["ai_review"] = {
        "status": review_status,
        "multi_ai": len(ok_results) > 1,
        "failed_count": sum(1 for r in results if not r["ok"]),
        "existing_answer": existing_ans,
        "models": [
            {
                "slot": r["slot"],
                "model": r["model"],
                "ok": r["ok"],
                "error": r["error"],
                "answer": r["answer"],
                "explanation": r["explanation"],
                "claimed_answer": r.get("claimed_answer", ""),
                "self_inconsistent": bool(r.get("self_inconsistent")),
                "confidence": r["confidence"],
            }
            for r in results
        ],
    }
    return {
        "raw": work_raw,
        "review": work_raw["ai_review"],
        "skipped": False,
    }


def solve_item(
    *,
    org_id: int,
    user,
    item_id: int,
    mode: str = "all",
    override_multi: bool | None = None,
    force_explanation: bool = False,
) -> dict[str, Any]:
    """对单题执行 AI 求解/补全解析/多 AI 交叉复核，并直接更新 raw_segment。"""
    from apps.ingest import pipeline
    from apps.ingest.models import IngestItem, IngestItemStatus

    item = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")
    if item.status == IngestItemStatus.DISCARDED:
        raise ValidationFailed(detail="已丢弃的题目不能执行 AI 求解")

    res = solve_raw_payload(
        org_id=org_id,
        user=user,
        raw=dict(item.raw_segment or {}),
        entity_id=item.id,
        mode=mode,
        override_multi=override_multi,
        force_explanation=force_explanation,
    )
    if res["skipped"]:
        return {
            "item": pipeline.serialize_item(item),
            "review": res["review"],
            "skipped": True,
        }

    item.raw_segment = res["raw"]
    if item.status == IngestItemStatus.PENDING:
        item.status = IngestItemStatus.EDITED
    item.reviewed_by = user
    item.save(update_fields=["raw_segment", "status", "reviewed_by"])
    return {
        "item": pipeline.serialize_item(item),
        "review": res["review"],
        "skipped": False,
    }


def adopt_review_choice(
    *,
    org_id: int,
    user,
    item_id: int,
    action: str,
    model_index: int | None = None,
    answer_raw: str | None = None,
    explanation: str | None = None,
) -> dict[str, Any]:
    """处理多 AI 复核分歧：保留原答案、一键采用指定模型或手动指定最终答案。"""
    from apps.ingest import pipeline
    from apps.ingest.models import IngestItem, IngestItemStatus
    from apps.questionbank.explain_service import clean_explanation_markdown, repair_broken_latex

    item = IngestItem.objects.for_org(org_id).filter(pk=item_id).first()
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="校对项不存在")

    raw = dict(item.raw_segment or {})
    review = dict(raw.get("ai_review") or {})
    models = list(review.get("models") or [])

    if action == "use_model":
        if model_index is None or model_index < 0 or model_index >= len(models):
            raise ValidationFailed(detail="选择的模型索引无效")
        chosen = models[model_index]
        ans_text = repair_broken_latex(str(chosen.get("answer") or "").strip())
        exp_text = clean_explanation_markdown(str(chosen.get("explanation") or ""))
        if ans_text:
            qtype = str(raw.get("qtype") or "SINGLE_CHOICE").upper()
            parsed, _w = pipeline._parse_answer(qtype, ans_text)  # noqa: SLF001
            if parsed is not None:
                raw["answer"] = parsed
            raw["answer_raw"] = ans_text
            raw["answer_source"] = "AI"
        if exp_text:
            raw["explanation"] = exp_text
    elif action == "manual":
        ans_text = repair_broken_latex(str(answer_raw or "").strip())
        if not ans_text:
            raise ValidationFailed(detail="手动指定答案时不能为空")
        qtype = str(raw.get("qtype") or "SINGLE_CHOICE").upper()
        parsed, _w = pipeline._parse_answer(qtype, ans_text)  # noqa: SLF001
        if parsed is not None:
            raw["answer"] = parsed
        raw["answer_raw"] = ans_text
        raw["answer_source"] = "MANUAL"
        if explanation is not None:
            raw["explanation"] = clean_explanation_markdown(str(explanation))
    elif action != "keep_existing":
        raise ValidationFailed(detail=f"不支持的操作：{action}")

    warns = [
        str(w) for w in (raw.get("warnings") or [])
        if not str(w).startswith("AI_ANSWER_CONFLICT")
        and not (action in ("use_model", "manual") and (str(w).startswith("ANSWER_MISSING") or str(w).startswith("NO_ANSWER") or str(w).startswith("AI_SUGGESTED_ANSWER")))
    ]
    raw["warnings"] = warns
    if review:
        review["status"] = "RESOLVED"
        raw["ai_review"] = review

    item.raw_segment = raw
    if item.status == IngestItemStatus.PENDING:
        item.status = IngestItemStatus.EDITED
    item.reviewed_by = user
    item.save(update_fields=["raw_segment", "status", "reviewed_by"])
    return {"item": pipeline.serialize_item(item), "review": raw.get("ai_review")}
