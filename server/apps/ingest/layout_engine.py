"""物理版面隔离、几何硬约束切图与改图工具纯函数库（无 DB 依赖）。

整合 Stage 1 离线验证通过的 5 层确定性引擎：
1. A3 自动拆单栏 + 扫描件白底漂白（含装订黑边/贯穿横折黑线擦除） + 答题卡屏蔽；
2. DocLayout-YOLO (ONNX) 图/表/正文物理隔离 + 表格嵌套包含去重；
3. 硬锚点提取（考生注意过滤、同排多图注、`A/B/C/D` 含无空格行首、共享材料断句拼接）；
4. 几何硬约束切图（1x4 三情形、2x2 双轴、2x2 图文混合象限、底部选项字母强清）；
5. 交互改图工具核心算法：`slice_by_dividers`（分割线微调切分）与 `erase_image_regions`（白色橡皮擦涂抹）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np

# DocStructBench 标准类别
CLS_TITLE = 0
CLS_TEXT = 1
CLS_ABANDON = 2
CLS_FIGURE = 3
CLS_FIG_CAP = 4
CLS_TABLE = 5
CLS_TAB_CAP = 6
CLS_TAB_FOOT = 7
CLS_FORMULA = 8
CLS_FORM_CAP = 9

_YOLO_SESS: Any = None
_OCR_INST: Any = None

_ANSWER_SHEET_KEYWORDS: tuple[str, ...] = (
    "贴条形码",
    "填涂样例",
    "缺考标记",
    "考生禁填",
    "超出黑色矩形边框",
    "请在各题目的答题区域内作答",
)

_NOTICE_KEYWORDS: tuple[str, ...] = (
    "考生注意",
    "电子阅卷",
    "注意事项",
    "答题说明",
    "答题须知",
    "考试须知",
    "考生须知",
    "作答须知",
    "作答说明",
    "试前须知",
    "答题注意",
)

FORMAL_SECTION_RE = re.compile(
    r"^[一二三四五六七八九十]\s*[、.．]\s*(?:单项选择|多项选择|选择|是非|判断|填空|作图|读图|业务分析|案例分析|材料分析|综合运用|综合应用|配对|连线|分析|计算|简答|解答|应用|证明|论述|阅读|操作|实验|绘图)"
)


def get_yolo_model_path() -> Path | None:
    """查找 DocLayout-YOLO ONNX 模型路径（支持环境变量覆盖）。"""
    env_p = os.environ.get("ZF_YOLO_ONNX_PATH", "").strip()
    if env_p:
        p = Path(env_p)
        if p.is_file():
            return p
    default_p = Path(__file__).resolve().parents[3] / ".cache" / "models" / "doclayout_yolo_docstructbench_imgsz1024.onnx"
    if default_p.is_file():
        return default_p
    return None


def _get_yolo_session() -> Any | None:
    global _YOLO_SESS
    if _YOLO_SESS is not None:
        return _YOLO_SESS
    model_path = get_yolo_model_path()
    if model_path is None:
        return None
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    opts.inter_op_num_threads = 1
    _YOLO_SESS = ort.InferenceSession(str(model_path), opts)
    return _YOLO_SESS


def get_ocr() -> Any:
    global _OCR_INST
    if _OCR_INST is None:
        from rapidocr_onnxruntime import RapidOCR

        _OCR_INST = RapidOCR()
    return _OCR_INST


def is_answer_sheet_page(
    full_text: str,
    *,
    head_text: str = "",
    foot_text: str = "",
) -> bool:
    """判断整页是否为答题卡 / 答题卷（应在切题前直接跳过）。

    注意：严防把第 1 页「答题须知：...填写在答题卡上」误判为答题卡。
    """
    txt = full_text or ""
    if any(kw in txt for kw in _ANSWER_SHEET_KEYWORDS):
        return True
    if re.search(r"(?:》|\s)答题卷\b", txt) is not None and "试题卷" not in txt:
        return True

    for seg in (head_text or "", foot_text or ""):
        for ln in seg.splitlines():
            s = ln.strip()
            if not s or len(s) > 36:
                continue
            if any(bad in s for bad in ("试题卷", "答题须知", "填写在答题卡上", "涂在答题卡上", "答题卡上作答")):
                continue
            if re.search(r"(?:答题卡|答题卷)\s*(?:第\s*\d+\s*页|$)", s) or re.fullmatch(
                r".*(?:》|\s)(?:答题卡|答题卷)", s
            ):
                return True
    return False


_ANSWER_KEY_TITLE_RE = re.compile(
    r"(?:参考答案|标准答案|评分标准|评分参考|答案及评分|答案与解析|答案解析|试题答案)"
)
_ANSWER_KEY_FOOT_RE = re.compile(
    r"(?:(?:参考答案|标准答案|评分标准|答案解析|答案)\s*第\s*\d+\s*页|第\s*\d+\s*页[^\n]{0,12}(?:参考答案|标准答案|评分标准))"
)
_SCORE_TAIL_RE = re.compile(r"(?:[-—–…·._]{2,}\s*\d+\s*分|\d+\s*分\s*$)")
_OPTION_LINE_RE = re.compile(r"^\s*[A-D]\s*[.．、]")


def is_answer_key_page(
    full_text: str,
    *,
    head_text: str = "",
    foot_text: str = "",
) -> tuple[bool, str]:
    """判断整页是否为内嵌参考答案 / 评分标准页。返回 (is_key, reason)。"""
    head = head_text or ""
    foot = foot_text or ""
    txt = full_text or ""

    # 1. 页顶强证据：短行标题含「参考答案 / 评分标准」等
    for ln in head.splitlines():
        s = re.sub(r"\s+", "", ln)
        if not s or len(s) > 50:
            continue
        if "见参考答案" in s or "附参考答案" in s:
            continue
        m_title = _ANSWER_KEY_TITLE_RE.search(s)
        if m_title:
            return True, f"页顶标题含「{m_title.group(0)}」"

    # 2. 页脚强证据：如「高一《数学》参考答案 第1页 共3页」
    m_foot = _ANSWER_KEY_FOOT_RE.search(re.sub(r"\s+", "", foot))
    if m_foot:
        return True, f"页脚含「{m_foot.group(0)}」"

    # 3. 文本行级结构分析（评分尾标 + 横向客观题答案表）
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    if not lines:
        return False, ""

    opt_lines = sum(1 for ln in lines if _OPTION_LINE_RE.match(ln))
    score_lines = sum(1 for ln in lines if _SCORE_TAIL_RE.search(ln))
    has_solution_kw = any(re.search(r"解法[一二三四\d]|解[:：]|评分", ln) for ln in lines)
    if score_lines >= 3 and opt_lines < 4 and has_solution_kw:
        return True, f"含 {score_lines} 处评分分值与解答过程"

    # 横向选择题答案表特征：连续整数题号行 + 相邻行 >= 5 个独立 A-H 字母
    for idx in range(len(lines) - 1):
        nums = [int(x) for x in re.findall(r"\b\d{1,2}\b", lines[idx])]
        if len(nums) >= 5 and nums == list(range(nums[0], nums[0] + len(nums))):
            next_letters = re.findall(r"\b[A-Ha-h]\b", lines[idx + 1])
            if len(next_letters) >= 5:
                return True, "含横向选择题答案表"

    return False, ""


_GARBLE_NOISE_CHARS = frozenset("$*{}[]<>=+;'\\^~|`@")


def is_garbled_text(text: str) -> bool:
    """判定 PDF 内嵌文本层是否为损坏的乱码 OCR 隐形层。

    命中时强制走 `bleach_scan + RapidOCR`，防止乱码欺骗 `len(raw_text) < 30`
    导致 `seq_y` 全空、切题框偏移以及向 VLM 注入乱码提示。
    """
    compact = re.sub(r"\s+", "", text or "")
    total = len(compact)
    if total < 10:
        return False

    cjk = sum(1 for ch in compact if "\u4e00" <= ch <= "\u9fff")
    noise = sum(1 for ch in compact if ch in _GARBLE_NOISE_CHARS)
    cjk_ratio = cjk / total
    noise_ratio = noise / total

    if total >= 30 and cjk_ratio < 0.12 and noise_ratio >= 0.12:
        return True

    if total >= 60 and cjk_ratio < 0.05:
        tokens = [t for t in re.split(r"\s+", (text or "").strip()) if t]
        alpha_words = [t for t in tokens if re.fullmatch(r"[A-Za-z]{3,}(?:[.,;:?!])?", t)]
        word_ratio = len(alpha_words) / max(1, len(tokens))
        if noise_ratio >= 0.08 or word_ratio < 0.35:
            return True

    return False


def bleach_scan(bgr: np.ndarray) -> np.ndarray:
    """扫描件自适应白底漂白 + 装订黑边与贯穿横折黑线清理。"""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    bg = cv2.GaussianBlur(gray, (51, 51), 0)
    norm = np.clip((gray.astype(np.float32) / np.maximum(bg.astype(np.float32), 1.0)) * 255.0, 0, 255).astype(np.uint8)
    norm = np.where(norm > 228, 255, np.clip((norm.astype(np.float32) - 20) * (255.0 / 208.0), 0, 255)).astype(np.uint8)

    h, w = norm.shape
    ink = norm < 185
    col_ratio = ink.mean(axis=0)
    for c in range(0, int(w * 0.035)):
        if col_ratio[c] > 0.25:
            norm[:, c] = 255
    for c in range(int(w * 0.975), w):
        if col_ratio[c] > 0.25:
            norm[:, c] = 255

    row_ratio = ink.mean(axis=1)
    for r in range(h):
        if row_ratio[r] > 0.72:
            norm[max(0, r - 1):min(h, r + 2), :] = 255
    return cv2.cvtColor(norm, cv2.COLOR_GRAY2BGR)


def find_a3_split_x(bgr: np.ndarray) -> int:
    """寻找 A3 双栏试卷中缝垂直投影最小且最宽空白区间的中心位置。"""
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    x0, x1 = int(w * 0.42), int(w * 0.58)
    y0, y1 = int(h * 0.06), int(h * 0.92)
    band = (gray[y0:y1, x0:x1] < 200).astype(np.int32)
    col_sum = band.sum(axis=0)
    smooth = np.convolve(col_sum, np.ones(9, dtype=np.int32), mode="same")
    thresh = int(smooth.min()) + 2
    mask = smooth <= thresh
    best_span: tuple[int, int] | None = None
    best_len = -1
    target_mid = (x1 - x0) // 2
    i = 0
    n = len(mask)
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        span_len = j - i
        span_mid = (i + j) // 2
        if span_len > best_len or (
            span_len == best_len and best_span is not None
            and abs(span_mid - target_mid) < abs(((best_span[0] + best_span[1]) // 2) - target_mid)
        ):
            best_len = span_len
            best_span = (i, j)
        i = j
    if best_span is None:
        return x0 + int(np.argmin(smooth))
    return x0 + (best_span[0] + best_span[1]) // 2


def dedup_layout_boxes(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同类别重叠与嵌套包含去重（表格优先保大框，消除附表 1+2 半张子框重复）。"""
    ordered = sorted(
        items,
        key=lambda x: (
            -((x["box"][2] - x["box"][0]) * (x["box"][3] - x["box"][1])) if x["cls"] == CLS_TABLE else 0,
            -float(x["conf"]),
        ),
    )
    kept: list[dict[str, Any]] = []
    for it in ordered:
        b = it["box"]
        dup = False
        th = 0.45 if it["cls"] == CLS_TABLE else 0.65
        for k in kept:
            if k["cls"] != it["cls"]:
                continue
            kb = k["box"]
            ix0, iy0 = max(b[0], kb[0]), max(b[1], kb[1])
            ix1, iy1 = min(b[2], kb[2]), min(b[3], kb[3])
            if ix1 > ix0 and iy1 > iy0:
                inter = float((ix1 - ix0) * (iy1 - iy0))
                area_a = float((b[2] - b[0]) * (b[3] - b[1]))
                area_b = float((kb[2] - kb[0]) * (kb[3] - kb[1]))
                if inter / max(1.0, min(area_a, area_b)) > th:
                    dup = True
                    break
        if not dup:
            kept.append(it)
    return kept


def detect_layout(bgr: np.ndarray, conf_th: float = 0.25) -> tuple[list[dict[str, Any]], list[str]]:
    """使用 DocLayout-YOLO ONNX 检测版面元素，返回 (items, warnings)。"""
    sess = _get_yolo_session()
    if sess is None:
        return [], ["YOLO_MODEL_MISSING"]

    h, w = bgr.shape[:2]
    scale = min(1024.0 / h, 1024.0 / w)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((1024, 1024, 3), 114, dtype=np.uint8)
    dw, dh = (1024 - nw) // 2, (1024 - nh) // 2
    canvas[dh:dh + nh, dw:dw + nw] = resized
    blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).transpose(2, 0, 1)[None].astype(np.float32) / 255.0
    out = sess.run(None, {sess.get_inputs()[0].name: blob})[0]
    rows = out[0] if out.ndim == 3 else out

    items: list[dict[str, Any]] = []
    for r in rows:
        conf = float(r[4])
        if conf < conf_th:
            continue
        x0 = max(0, min(w, int(round((float(r[0]) - dw) / scale))))
        y0 = max(0, min(h, int(round((float(r[1]) - dh) / scale))))
        x1 = max(0, min(w, int(round((float(r[2]) - dw) / scale))))
        y1 = max(0, min(h, int(round((float(r[3]) - dh) / scale))))
        if x1 > x0 + 6 and y1 > y0 + 6:
            items.append({"cls": int(r[5]), "conf": conf, "box": (x0, y0, x1, y1)})
    return dedup_layout_boxes(items), []


def collect_page_anchors(
    lines: list[tuple[int, int, int, int, str]],
    width: int,
    height: int,
) -> dict[str, Any]:
    """从整页行列表中提取题号起点、大题标题、材料块、页脚、附表及选项字母坐标。"""
    _material_head_re = re.compile(
        r"^(?:[（(][一二三四五六七八九十][)）]\s*[^)）]{4,}|(?:资料|材料|背景资料)\s*[一二三四五六七八九十\d]|(?:案例背景|背景材料|情境材料|案例|材料)\s*[:：]|阅读下列(?:材料|案例|资料))"
    )
    has_notice = any(
        kw in ln[4]
        for ln in lines
        for kw in _NOTICE_KEYWORDS
    )
    first_sec_y = 0
    first_sec1_y = 0
    for ln in lines:
        clean_hd = re.sub(r"^[（(]\s*[▲△]\s*[)）]\s*", "", ln[4]).strip()
        if FORMAL_SECTION_RE.search(clean_hd):
            if first_sec_y == 0:
                first_sec_y = int(ln[1])
            if first_sec1_y == 0 and re.match(r"^一\s*[、.．]", clean_hd) and int(ln[1]) < height * 0.65:
                first_sec1_y = int(ln[1])
                break

    section_y = 0
    if has_notice:
        section_y = first_sec_y if first_sec_y > 0 else int(height * 0.28)
    # 第二重结构保护：第一大题标题（如「一、选择题」）之上的须知/说明序号一律不得抢占 seq_y
    if first_sec1_y > 0:
        section_y = max(section_y, first_sec1_y)

    seq_y: dict[int, int] = {}
    captions: list[dict[str, Any]] = []
    table_caps: list[dict[str, Any]] = []
    table_units: list[dict[str, Any]] = []
    shared_prompts: list[dict[str, Any]] = []
    letter_boxes: list[dict[str, Any]] = []
    section_headers: list[dict[str, Any]] = []
    material_headers: list[dict[str, Any]] = []
    footer_y: int | None = None

    for x0, y0, x1, y1, txt in lines:
        clean = re.sub(r"^[（(]\s*[▲△]\s*[)）]\s*", "", txt).strip()
        if not clean:
            continue
        if FORMAL_SECTION_RE.search(clean):
            section_headers.append({"y0": y0, "y1": y1, "text": clean})
        if _material_head_re.search(clean):
            material_headers.append({"y0": y0, "y1": y1, "text": clean})
        if y0 > height * 0.88 and re.search(r"第\s*\d+\s*页|共\s*\d+\s*页", clean):
            footer_y = y0 if footer_y is None else min(footer_y, y0)

        if y0 >= section_y and x0 < width * 0.35:
            m_seq = re.match(r"^(\d{1,2})\s*[.．、]", clean)
            if not m_seq and x0 < width * 0.22:
                m_seq = re.match(r"^(\d{1,2})\s+[\u4e00-\u9fff（(]", clean)
            if m_seq and not re.match(r"^[（(]\s*\d{1,2}\s*[)）]", clean):
                seq_y.setdefault(int(m_seq.group(1)), y0)

        m_sp = re.search(r"第\s*(\d{1,2})\s*题?\s*[～~\-—至]\s*第?\s*(\d{1,2})\s*题", clean)
        is_paren_cap = bool(re.fullmatch(r"[（(]\s*第?\s*\d{1,2}\s*[～~\-—至]\s*\d{1,2}\s*题图?\s*[)）]", clean))
        if m_sp and not re.match(r"^\d{1,2}\s*[.．、]", clean) and not is_paren_cap:
            full_sp_txt = clean
            sp_x0, sp_y0, sp_x1, sp_y1 = x0, y0, x1, y1
            if clean[0] in (",", "，"):
                left_parts = [ln for ln in lines if abs(ln[1] - y0) <= 20 and ln[2] <= x0 + 8 and ln[0] < x0]
                if left_parts:
                    left_parts.sort(key=lambda z: z[0])
                    full_sp_txt = "".join(z[4] for z in left_parts) + clean
                    sp_x0 = min(sp_x0, *(z[0] for z in left_parts))
                    sp_y0 = min(sp_y0, *(z[1] for z in left_parts))
                    sp_y1 = max(sp_y1, *(z[3] for z in left_parts))
            shared_prompts.append({
                "start": int(m_sp.group(1)),
                "end": int(m_sp.group(2)),
                "box": (sp_x0, sp_y0, sp_x1, sp_y1),
                "text": full_sp_txt,
            })

        nlen = max(1, len(clean))
        for m_cap in re.finditer(r"第\s*(\d{1,2})\s*题\s*图", clean):
            cx0 = int(x0 + (x1 - x0) * (m_cap.start() / nlen))
            cx1 = int(x0 + (x1 - x0) * (m_cap.end() / nlen))
            captions.append({"seq": int(m_cap.group(1)), "box": (cx0, y0, cx1, y1), "text": m_cap.group(0)})

        if re.search(r"(?:附\s*)?表\s*\d+|第\s*\d{1,2}\s*题\s*表", clean) and len(clean) <= 45:
            if not re.match(r"^(?:\d{1,2}|[A-D])\s*[.．、:：]", clean):
                table_caps.append({"box": (x0, y0, x1, y1), "text": clean})
        elif (
            len(clean) <= 40
            and not re.search(r"[。？！?!]$", clean)
            and not re.match(r"^(?:\d{1,2}|[A-D])\s*[.．、:：]", clean)
            and re.search(r"(?:数据表结构|数据表|部分记录|信息表|表结构)$", clean)
        ):
            table_caps.append({"box": (x0, y0, x1, y1), "text": clean})

        if re.match(r"^单位\s*[:：]", clean):
            table_units.append({"box": (x0, y0, x1, y1), "text": clean})

        # 同时匹配独立选项字母与行首紧跟中文的「A.内径百分表...」（修复温州 Q26）
        if (y1 - y0) < 48:
            matched_spans: list[tuple[int, int, str]] = []
            for m_opt in re.finditer(r"(?:^|\s)([A-D])\s*[.．、:：]?(?=\s|$)", clean):
                matched_spans.append((m_opt.start(1), m_opt.end(1), m_opt.group(1)))
            if not matched_spans:
                m_head = re.match(r"^([A-D])\s*[.．、:：](?=[\u4e00-\u9fffA-Za-z0-9])", clean)
                if m_head:
                    matched_spans.append((m_head.start(1), m_head.end(1), m_head.group(1)))
            for s_idx, _e_idx, lbl in matched_spans:
                ratio = (s_idx + 0.5) / nlen
                lx = int(x0 + (x1 - x0) * ratio)
                letter_boxes.append({"label": lbl, "cx": lx, "box": (lx - 10, y0, lx + 12, y1)})

    # 合并同一行被 OCR 拆段的表名片段（如「第40题表」+「books数据表部分记录」）
    if len(table_caps) >= 2:
        row_tol = int(25 * max(1.0, height / 2120.0))
        table_caps.sort(key=lambda c: (c["box"][1], c["box"][0]))
        merged_tcaps: list[dict[str, Any]] = []
        for tc in table_caps:
            if merged_tcaps:
                prev = merged_tcaps[-1]
                pb = prev["box"]
                cb = tc["box"]
                if abs(cb[1] - pb[1]) <= row_tol and cb[0] <= pb[2] + int(320 * max(1.0, width / 1600.0)):
                    prev["box"] = (min(pb[0], cb[0]), min(pb[1], cb[1]), max(pb[2], cb[2]), max(pb[3], cb[3]))
                    prev["text"] = f"{prev['text']} {tc['text']}".strip()
                    continue
            merged_tcaps.append(dict(tc))
        table_caps = merged_tcaps

    return {
        "lines": lines,
        "text_boxes": [(x0, y0, x1, y1, txt) for x0, y0, x1, y1, txt in lines if not re.match(r"^[A-D][.．、]?$", txt.strip())],
        "seq_y": seq_y,
        "captions": captions,
        "table_caps": table_caps,
        "table_units": table_units,
        "shared_prompts": shared_prompts,
        "letter_boxes": letter_boxes,
        "section_headers": section_headers,
        "material_headers": material_headers,
        "footer_y": footer_y,
    }


def snap_box_to_ink(
    bgr: np.ndarray,
    box: tuple[int, int, int, int],
    max_expand: int = 16,
    limit_box: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """沿墨迹向四边微扩并紧缩贴合外轮廓。"""
    ch, cw = bgr.shape[:2]
    lx0, ly0, lx1, ly1 = limit_box if limit_box else (0, 0, cw, ch)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    ink = gray < 220
    x0, y0, x1, y1 = max(lx0, int(box[0])), max(ly0, int(box[1])), min(lx1, int(box[2])), min(ly1, int(box[3]))
    if x1 <= x0 + 6 or y1 <= y0 + 6:
        return x0, y0, x1, y1

    for _ in range(max_expand):
        if x0 > lx0 and ink[y0:y1, x0].any():
            x0 -= 1
        else:
            break
    for _ in range(max_expand):
        if x1 < lx1 and ink[y0:y1, x1 - 1].any():
            x1 += 1
        else:
            break
    for _ in range(max_expand):
        if y0 > ly0 and ink[y0, x0:x1].any():
            y0 -= 1
        else:
            break
    for _ in range(max_expand):
        if y1 < ly1 and ink[y1 - 1, x0:x1].any():
            y1 += 1
        else:
            break

    sub_ink = ink[y0:y1, x0:x1]
    if sub_ink.any():
        ys, xs = np.where(sub_ink)
        nx0 = max(lx0, x0 + int(xs.min()) - 6)
        nx1 = min(lx1, x0 + int(xs.max()) + 7)
        ny0 = max(ly0, y0 + int(ys.min()) - 6)
        ny1 = min(ly1, y0 + int(ys.max()) + 7)
        if nx1 > nx0 + 10 and ny1 > ny0 + 10:
            return nx0, ny0, nx1, ny1
    return x0, y0, x1, y1


def strip_option_label_footer(sub_bgr: np.ndarray, *, use_ocr: bool = True) -> np.ndarray:
    """清理单张独立选项图底部残留的 A./B./C./D. 字母。"""
    h, w = sub_bgr.shape[:2]
    if h < 40 or w < 30:
        return sub_bgr
    cleaned = sub_bgr.copy()
    gray = cv2.cvtColor(cleaned, cv2.COLOR_BGR2GRAY)
    row_ink = (gray < 215).sum(axis=1)

    y_scan_start = int(h * 0.65)
    in_band = False
    bands: list[tuple[int, int]] = []
    b_start = 0
    for y in range(y_scan_start, h):
        if row_ink[y] > 0 and not in_band:
            in_band = True
            b_start = y
        elif row_ink[y] == 0 and in_band:
            in_band = False
            bands.append((b_start, y))
    if in_band:
        bands.append((b_start, h))

    if bands:
        last_y0, last_y1 = bands[-1]
        band_h = last_y1 - last_y0
        has_gap_above = last_y0 >= y_scan_start + 3 and row_ink[max(0, last_y0 - 4):last_y0].sum() == 0
        cols_here = (gray[last_y0:last_y1, :] < 215).any(axis=0)
        xs = np.where(cols_here)[0]
        band_w = int(xs.max() - xs.min()) if len(xs) else 0
        if has_gap_above and 6 <= band_h <= 38 and 0 < band_w <= max(70, int(w * 0.45)):
            cleaned[max(0, last_y0 - 2):, :] = 255

    if use_ocr:
        bottom_y0 = int(h * 0.65)
        ocr_res, _ = get_ocr()(cleaned[bottom_y0:, :])
        for item in (ocr_res or []):
            poly, txt = item[0], str(item[1] or "").strip()
            if re.match(r"^[A-D][.．、:：]?$", txt):
                ys = [int(pt[1]) + bottom_y0 for pt in poly]
                xs = [int(pt[0]) for pt in poly]
                cv2.rectangle(
                    cleaned,
                    (max(0, min(xs) - 4), max(0, min(ys) - 3)),
                    (min(w, max(xs) + 4), min(h, max(ys) + 4)),
                    (255, 255, 255),
                    -1,
                )

    gray2 = cv2.cvtColor(cleaned, cv2.COLOR_BGR2GRAY)
    ys2, xs2 = np.where(gray2 < 220)
    if len(ys2):
        ny1 = min(h, int(ys2.max()) + 7)
        ny0 = max(0, int(ys2.min()) - 6)
        nx0 = max(0, int(xs2.min()) - 6)
        nx1 = min(w, int(xs2.max()) + 7)
        if ny1 > ny0 + 10 and nx1 > nx0 + 10:
            return cleaned[ny0:ny1, nx0:nx1]
    return cleaned


def extract_clean_candidates(
    crop_bgr: np.ndarray,
    layout: list[dict[str, Any]],
    ocr_info: dict[str, Any],
    y0_px: int,
    y1_px: int,
    claimed_boxes: list[tuple[int, int, int, int]],
) -> tuple[list[tuple[int, int, int, int]], dict[str, tuple[int, int, int, int]]]:
    """物理屏蔽正文长句、他题图区与选项字母，再提纯图形连通域。"""
    ch, cw = crop_bgr.shape[:2]
    masked = crop_bgr.copy()
    fig_boxes = [it["box"] for it in layout if it["cls"] == CLS_FIGURE]

    for tx0, ty0, tx1, ty1, txt in ocr_info.get("text_boxes") or []:
        if ty1 < y0_px or ty0 > y1_px:
            continue
        ry0, ry1 = max(0, ty0 - y0_px - 1), min(ch, ty1 - y0_px + 1)
        rx0, rx1 = max(0, tx0 - 1), min(cw, tx1 + 1)
        clean_t = str(txt or "").strip()
        zh_cnt = len(re.findall(r"[\u4e00-\u9fff]", clean_t))
        is_short_label = (len(clean_t) <= 6 and zh_cnt <= 2 and not re.match(r"^\d{1,2}\s*[.．、]", clean_t))
        is_under_fig_caption = (
            2 <= len(clean_t) <= 5
            and not re.match(r"^\d{1,2}\s*[.．、]", clean_t)
            and any(abs(ty0 - fb[3]) <= 36 and not (fb[2] < tx0 or tx1 < fb[0]) for fb in fig_boxes)
        )
        in_fig = is_short_label and any(
            not (fb[2] < tx0 or tx1 < fb[0] or fb[3] < ty0 or ty1 < fb[1])
            for fb in fig_boxes
        )
        if not in_fig and not is_under_fig_caption:
            cv2.rectangle(masked, (rx0, ry0), (rx1, ry1), (255, 255, 255), -1)

    for cb in claimed_boxes:
        if cb[3] < y0_px or cb[1] > y1_px:
            continue
        cv2.rectangle(
            masked,
            (max(0, cb[0] - 2), max(0, cb[1] - y0_px - 2)),
            (min(cw, cb[2] + 2), min(ch, cb[3] - y0_px + 2)),
            (255, 255, 255),
            -1,
        )

    anchors: dict[str, tuple[int, int, int, int]] = {}
    in_item_lbs: list[tuple[str, tuple[int, int, int, int]]] = []
    for lb in ocr_info.get("letter_boxes") or []:
        bx0, by0, bx1, by1 = lb["box"]
        if by1 < y0_px or by0 > y1_px:
            continue
        ax0, ay0 = max(0, bx0 - 4), max(0, by0 - y0_px - 3)
        ax1, ay1 = min(cw, bx1 + 8), min(ch, by1 - y0_px + 3)
        rel_box = (max(0, bx0), max(0, by0 - y0_px), min(cw, bx1), min(ch, by1 - y0_px))
        in_item_lbs.append((lb["label"], rel_box))
        cv2.rectangle(masked, (ax0, ay0), (ax1, ay1), (255, 255, 255), -1)

    y_rows: list[list[tuple[str, tuple[int, int, int, int]]]] = []
    for lbl, rbox in sorted(in_item_lbs, key=lambda z: (z[1][1], z[1][0])):
        if not y_rows or abs(rbox[1] - y_rows[-1][0][1][1]) > 32:
            y_rows.append([(lbl, rbox)])
        else:
            y_rows[-1].append((lbl, rbox))
    chosen_row: dict[str, tuple[int, int, int, int]] | None = None
    for row in reversed(y_rows):
        row_map = {lbl: rbox for lbl, rbox in row}
        if all(k in row_map for k in ("A", "B", "C", "D")):
            cxs = [(row_map[k][0] + row_map[k][2]) / 2.0 for k in ("A", "B", "C", "D")]
            if cxs == sorted(cxs):
                chosen_row = row_map
                break
    if chosen_row is not None:
        anchors = chosen_row
    else:
        for lbl, rbox in in_item_lbs:
            anchors[lbl] = rbox

    gray = cv2.cvtColor(masked, cv2.COLOR_BGR2GRAY)
    binary = (gray < 218).astype(np.uint8) * 255
    closed = cv2.dilate(binary, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 5)), iterations=1)
    num_lbl, _lbls, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)

    boxes: list[tuple[int, int, int, int]] = []
    for k in range(1, num_lbl):
        x, y, w, h, area = stats[k]
        if w < 24 or h < 22 or area < 260:
            continue
        if h < 34 and w > h * 3.5:
            continue
        boxes.append((max(0, x - 4), max(0, y - 4), min(cw, x + w + 4), min(ch, y + h + 4)))

    boxes.sort(key=lambda b: (b[1] // 45, b[0]))
    return boxes, anchors


def split_montage_by_letters(
    crop_bgr: np.ndarray,
    zone: tuple[int, int, int, int],
    anchors: dict[str, tuple[int, int, int, int]],
) -> dict[str, tuple[int, int, int, int]]:
    """双轴纯白通道投影切分 1x4 或 2x2 选项图。"""
    zx0, zy0, zx1, zy1 = zone
    zw, zh = zx1 - zx0, zy1 - zy0
    if zw < 40 or zh < 20:
        return {}
    sub_gray = cv2.cvtColor(crop_bgr[zy0:zy1, zx0:zx1], cv2.COLOR_BGR2GRAY)
    ink = sub_gray < 218

    is_2x2 = False
    if all(k in anchors for k in ("A", "B", "C", "D")):
        top_y = (anchors["A"][1] + anchors["B"][1]) / 2.0
        bot_y = (anchors["C"][1] + anchors["D"][1]) / 2.0
        if bot_y - top_y > 45:
            is_2x2 = True
    elif zh > zw * 0.42:
        row_ink = ink.sum(axis=1)
        mid0, mid1 = int(zh * 0.35), int(zh * 0.65)
        if mid1 > mid0 and row_ink[mid0:mid1].min() == 0:
            is_2x2 = True

    if is_2x2:
        if "A" in anchors and "B" in anchors:
            hy_abs = max(anchors["A"][3], anchors["B"][3]) + 4
            hy = max(int(zh * 0.28), min(int(zh * 0.72), hy_abs - zy0))
        else:
            row_ink = ink.sum(axis=1)
            m0, m1 = int(zh * 0.32), int(zh * 0.68)
            hy = m0 + int(np.argmin(row_ink[m0:m1])) if m1 > m0 else zh // 2
        row_ranges = [(zy0, zy0 + hy, ("A", "B")), (zy0 + hy, zy1, ("C", "D"))]
        out: dict[str, tuple[int, int, int, int]] = {}
        for ry0, ry1, (l1, l2) in row_ranges:
            col_ink = ink[ry0 - zy0:ry1 - zy0, :].sum(axis=0)
            c0, c1 = int(zw * 0.38), int(zw * 0.62)
            if l1 in anchors and l2 in anchors:
                c_mid = ((anchors[l1][0] + anchors[l1][2]) // 2 + (anchors[l2][0] + anchors[l2][2]) // 2) // 2 - zx0
                c0, c1 = max(10, c_mid - int(zw * 0.10)), min(zw - 10, c_mid + int(zw * 0.10))
            zero_cols = np.where(col_ink[c0:c1] == 0)[0]
            if len(zero_cols):
                vx = c0 + int(zero_cols[len(zero_cols) // 2])
            else:
                vx = c0 + int(np.argmin(col_ink[c0:c1])) if c1 > c0 else zw // 2
            out[l1] = snap_box_to_ink(crop_bgr, (zx0, ry0, zx0 + vx, ry1), max_expand=6, limit_box=(zx0, ry0, zx0 + vx, ry1))
            out[l2] = snap_box_to_ink(crop_bgr, (zx0 + vx, ry0, zx1, ry1), max_expand=6, limit_box=(zx0 + vx, ry0, zx1, ry1))
        return out

    col_ink = ink.sum(axis=0)
    cuts = [zx0]
    if all(k in anchors for k in ("A", "B", "C", "D")):
        centers = [((anchors[k][0] + anchors[k][2]) // 2) for k in ("A", "B", "C", "D")]
        if centers == sorted(centers):
            for i in range(3):
                mid = max(10, min(zw - 10, (centers[i] + centers[i + 1]) // 2 - zx0))
                s0, s1 = max(10, mid - int(zw * 0.08)), min(zw - 10, mid + int(zw * 0.08))
                zeros = np.where(col_ink[s0:s1] == 0)[0]
                best = s0 + int(zeros[len(zeros) // 2]) if len(zeros) else (s0 + int(np.argmin(col_ink[s0:s1])))
                cuts.append(zx0 + best)
    if len(cuts) == 1:
        for k in (1, 2, 3):
            nom = int(zw * k / 4)
            s0, s1 = max(10, nom - int(zw * 0.08)), min(zw - 10, nom + int(zw * 0.08))
            zeros = np.where(col_ink[s0:s1] == 0)[0]
            best = s0 + int(zeros[len(zeros) // 2]) if len(zeros) else (s0 + int(np.argmin(col_ink[s0:s1])))
            cuts.append(zx0 + best)
    cuts.append(zx1)
    out = {}
    for i, lbl in enumerate(("A", "B", "C", "D")):
        out[lbl] = snap_box_to_ink(crop_bgr, (cuts[i], zy0, cuts[i + 1], zy1), max_expand=6, limit_box=(cuts[i], zy0, cuts[i + 1], zy1))
    return out


def solve_1x4_by_anchors(
    crop_bgr: np.ndarray,
    boxes: list[tuple[int, int, int, int]],
    anchors: dict[str, tuple[int, int, int, int]],
) -> tuple[tuple[int, int, int, int] | None, dict[str, tuple[int, int, int, int]]] | None:
    """用 1x4 字母锚点硬判左图右选项 / 上图下选项 / 无题干图 4 列选项，返回 (stem_box, opt_boxes) 或 None。"""
    if not all(k in anchors for k in ("A", "B", "C", "D")):
        return None
    centers = [((anchors[k][0] + anchors[k][2]) / 2.0) for k in ("A", "B", "C", "D")]
    if centers != sorted(centers):
        return None
    top_y = (anchors["A"][1] + anchors["B"][1]) / 2.0
    bot_y = (anchors["C"][1] + anchors["D"][1]) / 2.0
    if bot_y - top_y > 45:
        return None

    y_letters_top = min(anchors[k][1] for k in ("A", "B", "C", "D"))
    valid_boxes = [b for b in boxes if b[1] < y_letters_top + 10]
    if not valid_boxes:
        return None

    step = max(40.0, (centers[3] - centers[0]) / 3.0)
    left_thresh = centers[0] - step * 0.28
    left_boxes = [b for b in valid_boxes if b[2] < left_thresh]

    stem_box: tuple[int, int, int, int] | None = None
    opt_boxes: list[tuple[int, int, int, int]] = []

    if left_boxes:
        stem_box = (
            min(b[0] for b in left_boxes),
            min(b[1] for b in left_boxes),
            max(b[2] for b in left_boxes),
            max(b[3] for b in left_boxes),
        )
        opt_boxes = [b for b in valid_boxes if b not in left_boxes]
    else:
        ux0, uy0 = min(b[0] for b in valid_boxes), min(b[1] for b in valid_boxes)
        ux1, uy1 = max(b[2] for b in valid_boxes), min(y_letters_top + 2, max(b[3] for b in valid_boxes))
        if uy1 > uy0 + 30:
            sub_gray = cv2.cvtColor(crop_bgr[uy0:uy1, ux0:ux1], cv2.COLOR_BGR2GRAY)
            row_ink = (sub_gray < 218).sum(axis=1)
            zero_rows = np.where(row_ink == 0)[0]
            gaps: list[tuple[int, int]] = []
            for idx_r in zero_rows:
                if not gaps or idx_r > gaps[-1][1] + 1:
                    gaps.append((int(idx_r), int(idx_r)))
                else:
                    gaps[-1] = (gaps[-1][0], int(idx_r))
            big_gaps = [g for g in gaps if (g[1] - g[0] + 1) >= 8 and 0.18 * (uy1 - uy0) < g[0] < 0.82 * (uy1 - uy0)]
            if big_gaps:
                best_gap = max(big_gaps, key=lambda g: g[1] - g[0])
                y_split = uy0 + (best_gap[0] + best_gap[1]) // 2
                upper = [b for b in valid_boxes if (b[1] + b[3]) / 2.0 < y_split]
                lower = [b for b in valid_boxes if (b[1] + b[3]) / 2.0 >= y_split]
                if upper and lower:
                    upper_rmax = max(b[2] for b in upper)
                    if upper_rmax < (centers[2] + centers[3]) / 2.0 or len(upper) <= 3:
                        stem_box = (
                            min(b[0] for b in upper),
                            min(b[1] for b in upper),
                            max(b[2] for b in upper),
                            max(b[3] for b in upper),
                        )
                        opt_boxes = lower
        if not opt_boxes:
            opt_boxes = valid_boxes

    snapped_stem = snap_box_to_ink(crop_bgr, stem_box, max_expand=8) if stem_box else None
    opt_parts: dict[str, tuple[int, int, int, int]] = {}
    if opt_boxes:
        opt_zone = (
            min(b[0] for b in opt_boxes),
            min(b[1] for b in opt_boxes),
            max(b[2] for b in opt_boxes),
            max(b[3] for b in opt_boxes),
        )
        opt_parts = split_montage_by_letters(crop_bgr, opt_zone, anchors)
    return snapped_stem, opt_parts


def split_2x2_mixed_options(
    crop_bgr: np.ndarray,
    boxes: list[tuple[int, int, int, int]],
    anchors: dict[str, tuple[int, int, int, int]],
) -> dict[str, tuple[int, int, int, int]]:
    """切分 2x2 图文混合选项（图在 A/B 与 C/D 文字行上方，如温州 Q26 量具读数）。"""
    if not boxes or not all(k in anchors for k in ("A", "B", "C", "D")):
        return {}
    cw = crop_bgr.shape[1]
    y_ab_top = min(anchors["A"][1], anchors["B"][1]) - 4
    y_ab_bot = max(anchors["A"][3], anchors["B"][3]) + 6
    y_cd_top = min(anchors["C"][1], anchors["D"][1]) - 4
    mid_x = int((anchors["A"][0] + anchors["B"][0] + anchors["C"][0] + anchors["D"][0]) / 4.0 + cw * 0.14)
    mid_x = max(int(cw * 0.38), min(int(cw * 0.62), mid_x))
    quads = [
        ("A", (0, 0, mid_x, max(20, y_ab_top))),
        ("B", (mid_x, 0, cw, max(20, y_ab_top))),
        ("C", (0, max(0, y_ab_bot), mid_x, max(y_ab_bot + 20, y_cd_top))),
        ("D", (mid_x, max(0, y_ab_bot), cw, max(y_ab_bot + 20, y_cd_top))),
    ]
    out: dict[str, tuple[int, int, int, int]] = {}
    for lbl, qbox in quads:
        in_q = [
            b for b in boxes
            if qbox[0] - 10 <= (b[0] + b[2]) / 2.0 <= qbox[2] + 10
            and qbox[1] - 10 <= (b[1] + b[3]) / 2.0 <= qbox[3] + 10
        ]
        if in_q:
            ub = (
                max(qbox[0], min(b[0] for b in in_q)),
                max(qbox[1], min(b[1] for b in in_q)),
                min(qbox[2], max(b[2] for b in in_q)),
                min(qbox[3], max(b[3] for b in in_q)),
            )
            out[lbl] = snap_box_to_ink(crop_bgr, ub, max_expand=6, limit_box=qbox)
    return out


# ══════════════════════════════════════════════════════════
#  交互改图工具核心算法（Stage 4 前端调用）
# ══════════════════════════════════════════════════════════


def _decode_png_bytes(img_bytes: bytes) -> np.ndarray:
    if not img_bytes:
        raise ValueError("图片字节流为空")
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError("无法解码图片数据")
    return bgr


def _encode_png_bytes(bgr: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        raise ValueError("PNG 编码失败")
    return buf.tobytes()


def slice_by_dividers(
    img_bytes: bytes,
    *,
    layout: str,
    x_splits: list[float],
    y_split: float | None = None,
    strip_labels: bool = True,
) -> dict[str, bytes]:
    """按前端分割线微调器传入的归一化分割线（[0..1]）切出 A/B/C/D 4 张子图。"""
    bgr = _decode_png_bytes(img_bytes)
    h, w = bgr.shape[:2]
    if layout not in ("1x4", "2x2"):
        raise ValueError(f"不支持的切分模式: {layout}")

    if layout == "1x4":
        if len(x_splits) != 3:
            raise ValueError("1x4 模式必须提供恰好 3 条垂直分割线")
        xs = [float(v) for v in x_splits]
        if not (0.0 < xs[0] < xs[1] < xs[2] < 1.0):
            raise ValueError("1x4 分割线必须满足 0 < x1 < x2 < x3 < 1")
        cuts = [0, int(round(xs[0] * w)), int(round(xs[1] * w)), int(round(xs[2] * w)), w]
        boxes = {
            lbl: (cuts[idx], 0, cuts[idx + 1], h)
            for idx, lbl in enumerate(("A", "B", "C", "D"))
        }
    else:
        if len(x_splits) != 1 or y_split is None:
            raise ValueError("2x2 模式必须提供 1 条垂直分割线和 1 条水平分割线")
        vx_n, hy_n = float(x_splits[0]), float(y_split)
        if not (0.0 < vx_n < 1.0 and 0.0 < hy_n < 1.0):
            raise ValueError("2x2 分割线必须在 (0, 1) 开区间内")
        vx, hy = int(round(vx_n * w)), int(round(hy_n * h))
        boxes = {
            "A": (0, 0, vx, hy),
            "B": (vx, 0, w, hy),
            "C": (0, hy, vx, h),
            "D": (vx, hy, w, h),
        }

    result: dict[str, bytes] = {}
    for lbl, limit in boxes.items():
        sn = snap_box_to_ink(bgr, limit, max_expand=4, limit_box=limit)
        sub = bgr[sn[1]:sn[3], sn[0]:sn[2]]
        if sub.size == 0:
            raise ValueError(f"选项 {lbl} 裁剪区域为空")
        if strip_labels:
            sub = strip_option_label_footer(sub, use_ocr=False)
        result[lbl] = _encode_png_bytes(sub)
    return result


def erase_image_regions(
    img_bytes: bytes,
    *,
    strokes: list[dict[str, Any]] | None = None,
    rects: list[list[float]] | None = None,
    auto_trim: bool = False,
) -> bytes:
    """用白色涂抹/矩形擦除配图中的多余边缘杂质（魔术橡皮擦后端内核）。"""
    bgr = _decode_png_bytes(img_bytes).copy()
    h, w = bgr.shape[:2]
    stroke_list = list(strokes or [])
    rect_list = list(rects or [])
    if not stroke_list and not rect_list:
        raise ValueError("必须至少提供一条擦除笔迹或矩形区域")

    short_side = float(min(w, h))
    for st in stroke_list:
        pts_raw = st.get("points") or []
        if not pts_raw:
            raise ValueError("笔迹缺少 points 坐标")
        rad_raw = float(st.get("radius") or 0.025)
        radius = max(1, int(round(rad_raw * short_side))) if rad_raw <= 1.0 else max(1, int(round(rad_raw)))
        px_pts: list[tuple[int, int]] = []
        for pt in pts_raw:
            nx, ny = float(pt[0]), float(pt[1])
            px = int(round(nx * w)) if 0.0 <= nx <= 1.0 else int(round(nx))
            py = int(round(ny * h)) if 0.0 <= ny <= 1.0 else int(round(ny))
            px_pts.append((max(0, min(w - 1, px)), max(0, min(h - 1, py))))
        if len(px_pts) == 1:
            cv2.circle(bgr, px_pts[0], radius, (255, 255, 255), -1)
        else:
            for idx in range(len(px_pts) - 1):
                cv2.line(bgr, px_pts[idx], px_pts[idx + 1], (255, 255, 255), radius * 2)
            for pt in px_pts:
                cv2.circle(bgr, pt, radius, (255, 255, 255), -1)

    for r in rect_list:
        if len(r) != 4:
            raise ValueError("矩形擦除框必须包含 4 个坐标值")
        rx0, ry0, rx1, ry1 = [float(v) for v in r]
        is_norm = max(rx0, ry0, rx1, ry1) <= 1.0
        x0 = max(0, int(round(rx0 * w if is_norm else rx0)))
        y0 = max(0, int(round(ry0 * h if is_norm else ry0)))
        x1 = min(w, int(round(rx1 * w if is_norm else rx1)))
        y1 = min(h, int(round(ry1 * h if is_norm else ry1)))
        if x1 <= x0 or y1 <= y0:
            raise ValueError("矩形擦除框宽高必须大于 0")
        cv2.rectangle(bgr, (x0, y0), (x1, y1), (255, 255, 255), -1)

    if auto_trim:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        ys, xs = np.where(gray < 235)
        if len(ys):
            ny0 = max(0, int(ys.min()) - 6)
            ny1 = min(h, int(ys.max()) + 7)
            nx0 = max(0, int(xs.min()) - 6)
            nx1 = min(w, int(xs.max()) + 7)
            if ny1 > ny0 + 8 and nx1 > nx0 + 8:
                bgr = bgr[ny0:ny1, nx0:nx1]

    return _encode_png_bytes(bgr)
