"""统一页面级角色分类与导入前预检模块。

职责：
1. 定义页面角色单一事实源：PAPER（试卷正文）、ANSWER_SHEET（答题卡）、ANSWER_KEY（参考答案）；
2. 提供三态顺序分类状态机 `classify_pages_sequence()`，支持「试卷 → 答题卡 → 参考答案」或「试卷 → 参考答案 → 答题卡」等任意组合；
3. 提供导入前极速预检 `inspect_document_pages()`，返回逐页角色、理由与缩略图（7 页扫描 PDF 控制在 1.5~3 秒内）；
4. 提供 `normalize_page_roles_override()` 严格校验人工覆盖参数；
5. 提供 `build_embedded_answer_txt()` 将提取的内嵌答案序列化为规范文本用于归档。
"""

from __future__ import annotations

import base64
import json
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import cv2
import numpy as np

from apps.ingest import layout_engine

_FAST_OCR_INST: Any = None
_FAST_OCR_LOCK = threading.Lock()
_INSPECT_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ingest-inspect")
_INSPECT_CACHE_TTL = 600

ROLE_PAPER = "PAPER"
ROLE_ANSWER_SHEET = "ANSWER_SHEET"
ROLE_ANSWER_KEY = "ANSWER_KEY"
VALID_PAGE_ROLES: tuple[str, ...] = (ROLE_PAPER, ROLE_ANSWER_SHEET, ROLE_ANSWER_KEY)

_PAGE_FOOTER_NUM_RE = re.compile(r"第\s*(\d{1,3})\s*页(?:\s*[,，/]?\s*共\s*(\d{1,3})\s*页)?")
_NEW_PAPER_SIGNAL_RE = re.compile(
    r"(?:试题卷|测试题库|考试卷|模拟卷|一\s*[、.．]\s*(?:单项选择|多项选择|选择|判断|填空))"
)
_OPT_CONTENT_RE = re.compile(r"^\s*[A-D]\s*[.．、]\s*\S", re.MULTILINE)


def normalize_page_roles_override(raw: Any) -> dict[int, str]:
    """严格校验前端传入的 `page_roles` 覆盖映射。

    接受 None / JSON 字符串 / `[{"page_no": 1, "role": "PAPER"}]` / `{"1": "PAPER"}`。
    非法页码或未知角色一律显式抛 ValueError，绝不静默忽略。
    """
    if raw in (None, "", [], {}):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"page_roles 不是合法 JSON：{exc}") from exc

    out: dict[int, str] = {}
    if isinstance(raw, dict):
        items = raw.items()
    elif isinstance(raw, list):
        pairs: list[tuple[Any, Any]] = []
        for idx, row in enumerate(raw):
            if not isinstance(row, dict) or "page_no" not in row or "role" not in row:
                raise ValueError(f"page_roles[{idx}] 必须包含 page_no 和 role")
            pairs.append((row["page_no"], row["role"]))
        items = pairs
    else:
        raise ValueError("page_roles 必须是列表或对象")

    for k, v in items:
        try:
            pno = int(k)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"page_roles 页码非法：{k!r}") from exc
        if pno < 1:
            raise ValueError(f"page_roles 页码必须 >= 1：{pno}")
        role = str(v or "").strip().upper()
        if role not in VALID_PAGE_ROLES:
            raise ValueError(f"page_roles[{pno}] 角色非法：{role!r}，允许值为 {VALID_PAGE_ROLES}")
        out[pno] = role
    return out


def _extract_footer_page_nums(foot_text: str) -> tuple[int | None, int | None]:
    m = _PAGE_FOOTER_NUM_RE.search(foot_text or "")
    if not m:
        return None, None
    cur = int(m.group(1))
    tot = int(m.group(2)) if m.group(2) else None
    return cur, tot


def classify_pages_sequence(
    page_infos: list[dict[str, Any]],
    *,
    override: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """三态顺序分类状态机：识别试卷正文、答题卡、内嵌参考答案。

    `page_infos` 每项需包含：`page_no`, `head_text`, `foot_text`, `full_text`。
    """
    ordered = sorted(page_infos, key=lambda x: int(x["page_no"]))
    total = len(ordered)
    state = ROLE_PAPER
    paper_declared_total: int | None = None
    results: list[dict[str, Any]] = []

    for info in ordered:
        pno = int(info["page_no"])
        head = str(info.get("head_text") or "")
        foot = str(info.get("foot_text") or "")
        full = str(info.get("full_text") or "")
        combined_hf = "\n".join(x for x in (head, foot) if x)
        scan_txt = full or combined_hf

        f_cur, f_tot = _extract_footer_page_nums(foot)
        if state == ROLE_PAPER and f_tot and paper_declared_total is None and pno <= f_tot:
            paper_declared_total = f_tot

        is_key, key_reason = layout_engine.is_answer_key_page(scan_txt, head_text=head, foot_text=foot)
        is_sheet = layout_engine.is_answer_sheet_page(scan_txt, head_text=head, foot_text=foot)

        # 页脚页码重置辅助信号（如 1~4 页共4页，第 5/6 页页脚重启第 1/2 页且无选择题选项）
        footer_reset_key = False
        if (
            not is_key
            and not is_sheet
            and paper_declared_total is not None
            and pno > paper_declared_total
            and f_cur is not None
            and f_cur < pno
            and not _OPT_CONTENT_RE.search(scan_txt)
        ):
            if re.search(r"解法|评分|参考答案|答案|解[:：]|答[:：]|方法[一二]", scan_txt):
                footer_reset_key = True

        if is_key:
            state = ROLE_ANSWER_KEY
            role = ROLE_ANSWER_KEY
            reason = key_reason
        elif footer_reset_key:
            state = ROLE_ANSWER_KEY
            role = ROLE_ANSWER_KEY
            reason = "页脚页码重置且含解答评分特征"
        elif is_sheet:
            state = ROLE_ANSWER_SHEET
            role = ROLE_ANSWER_SHEET
            reason = "命中答题卡/答题卷特征"
        elif state == ROLE_ANSWER_KEY:
            has_new_paper = bool(_NEW_PAPER_SIGNAL_RE.search(head) and _OPT_CONTENT_RE.search(scan_txt))
            if has_new_paper:
                state = ROLE_PAPER
                role = ROLE_PAPER
                reason = "检测到新试卷正文"
            else:
                role = ROLE_ANSWER_KEY
                reason = "承接前页参考答案"
        elif state == ROLE_ANSWER_SHEET and pno > total * 0.45:
            role = ROLE_ANSWER_SHEET
            reason = "承接前页答题卡"
        else:
            state = ROLE_PAPER
            role = ROLE_PAPER
            reason = "试卷正文"

        results.append({
            "page_no": pno,
            "pdf_page": int(info.get("pdf_page") or pno),
            "side": str(info.get("side") or "F"),
            "role": role,
            "reason": reason,
            "preview_head": _preview_snippet(head or scan_txt),
        })

    if override:
        for row in results:
            ov = override.get(int(row["page_no"]))
            if ov:
                row["role"] = ov
                row["reason"] = "人工指定"
    return results


def _preview_snippet(text: str, limit: int = 44) -> str:
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (text or "").splitlines() if ln.strip()]
    joined = " / ".join(lines[:2])
    return joined[:limit]


def _encode_thumb_data_url(bgr: np.ndarray, target_w: int = 180) -> str:
    h, w = bgr.shape[:2]
    if w <= 0 or h <= 0:
        return ""
    scale = min(1.0, float(target_w) / float(w))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    small = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr
    ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 72])
    if not ok:
        return ""
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _get_fast_ocr() -> Any:
    """预检专用的高速轻量 OCR 实例（关闭方向分类器，耗时降半）。"""
    global _FAST_OCR_INST
    if _FAST_OCR_INST is not None:
        return _FAST_OCR_INST
    with _FAST_OCR_LOCK:
        if _FAST_OCR_INST is None:
            from rapidocr_onnxruntime import RapidOCR

            _FAST_OCR_INST = RapidOCR(use_cls=False)
    return _FAST_OCR_INST


def _ocr_page_top_bottom(bgr: np.ndarray) -> tuple[str, str]:
    """将页顶 24% 与页底 13% 拼成窄条单次调用轻量 OCR，按 y 拆回 head/foot。"""
    h, w = bgr.shape[:2]
    if h < 16 or w < 16:
        return "", ""
    top_h = max(1, int(h * 0.24))
    bot_y0 = max(top_h, int(h * 0.87))
    top_band = bgr[:top_h, :]
    bot_band = bgr[bot_y0:, :]
    gap = 12
    sep = np.full((gap, w, 3), 255, dtype=np.uint8)
    strip = np.vstack([top_band, sep, bot_band]) if bot_band.size > 0 else top_band

    ocr_res, _ = _get_fast_ocr()(strip)
    head_lines: list[str] = []
    foot_lines: list[str] = []
    split_y = top_h + gap // 2
    for item in (ocr_res or []):
        poly, txt = item[0], str(item[1] or "").strip()
        if not txt:
            continue
        cy = sum(float(pt[1]) for pt in poly) / max(1, len(poly))
        if cy < split_y:
            head_lines.append(txt)
        else:
            foot_lines.append(txt)
    return "\n".join(head_lines), "\n".join(foot_lines)


def _extract_pages_fast(
    data: bytes,
    filename: str,
    *,
    include_thumbs: bool = True,
    max_pages: int = 80,
    dpi: int = 72,
) -> dict[str, Any]:
    """0.3s 级抽取 PDF/DOCX 每页 72dpi 缩略图与电子版顶底文本。"""
    ext = (filename.rsplit(".", 1)[-1].lower() if "." in (filename or "") else "")
    if ext not in ("pdf", "docx", "doc"):
        return {
            "supported": False,
            "reason": "仅 PDF / Word 支持分页面识别",
            "total_pages": 0,
            "did_split_landscape": False,
            "raw_pages": [],
        }

    pdf_bytes = data
    if ext in ("docx", "doc"):
        from apps.ingest import docx_convert

        pdf_bytes = docx_convert.docx_to_pdf(data, filename)

    import pymupdf

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    scale = dpi / 72.0
    raw_pages: list[dict[str, Any]] = []
    did_split_landscape = False

    try:
        seq_no = 0
        for p_idx in range(1, min(max_pages, doc.page_count) + 1):
            page = doc[p_idx - 1]
            pw_pt, ph_pt = page.rect.width, page.rect.height
            is_landscape = pw_pt > ph_pt * 1.25
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)

            if is_landscape:
                did_split_landscape = True
                sx_px = layout_engine.find_a3_split_x(bgr)
                sx_pt = sx_px / scale
                halves = [
                    ("L", pymupdf.Rect(0, 0, sx_pt, ph_pt), bgr[:, :sx_px]),
                    ("R", pymupdf.Rect(sx_pt, 0, pw_pt, ph_pt), bgr[:, sx_px:]),
                ]
            else:
                halves = [("F", page.rect, bgr)]

            for side, clip_rect, half_bgr in halves:
                seq_no += 1
                h_px = half_bgr.shape[0]
                raw_text = (page.get_text("text", clip=clip_rect) or "").strip()
                is_scan = len(raw_text) < 30 or layout_engine.is_garbled_text(raw_text)

                head_txt = ""
                foot_txt = ""
                full_txt = ""
                if not is_scan:
                    words = page.get_text("words", clip=clip_rect) or []
                    ox_pt, oy_pt = clip_rect.x0, clip_rect.y0
                    head_lines: list[str] = []
                    foot_lines: list[str] = []
                    if words:
                        w_boxes = [
                            ((w[1] - oy_pt) * scale, (w[0] - ox_pt) * scale, str(w[4]))
                            for w in words
                        ]
                        w_boxes.sort(key=lambda z: (z[0], z[1]))
                        cur_y: float | None = None
                        cur_ws: list[str] = []
                        for wy, _, wt in w_boxes:
                            if cur_y is None or abs(wy - cur_y) <= 8:
                                cur_ws.append(wt)
                                cur_y = wy if cur_y is None else cur_y
                            else:
                                line_str = " ".join(cur_ws)
                                if cur_y <= h_px * 0.28:
                                    head_lines.append(line_str)
                                if cur_y >= h_px * 0.85:
                                    foot_lines.append(line_str)
                                cur_y = wy
                                cur_ws = [wt]
                        if cur_ws and cur_y is not None:
                            line_str = " ".join(cur_ws)
                            if cur_y <= h_px * 0.28:
                                head_lines.append(line_str)
                            if cur_y >= h_px * 0.85:
                                foot_lines.append(line_str)
                    head_txt = "\n".join(head_lines)
                    foot_txt = "\n".join(foot_lines)
                    full_txt = raw_text

                raw_pages.append({
                    "page_no": seq_no,
                    "pdf_page": p_idx,
                    "side": side,
                    "is_scan": is_scan,
                    "bgr": half_bgr if is_scan else None,
                    "head_text": head_txt,
                    "foot_text": foot_txt,
                    "full_text": full_txt,
                    "thumb_data_url": _encode_thumb_data_url(half_bgr) if include_thumbs else "",
                })
    finally:
        doc.close()

    return {
        "supported": True,
        "total_pages": len(raw_pages),
        "did_split_landscape": did_split_landscape,
        "raw_pages": raw_pages,
    }


def _summarize_roles(classified: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "paper": sum(1 for r in classified if r["role"] == ROLE_PAPER),
        "answer_sheet": sum(1 for r in classified if r["role"] == ROLE_ANSWER_SHEET),
        "answer_key": sum(1 for r in classified if r["role"] == ROLE_ANSWER_KEY),
    }


def _inspect_cache_key(inspect_id: str) -> str:
    return f"ingest:inspect:{inspect_id}"


def start_inspect_pages(
    data: bytes,
    filename: str,
    *,
    org_id: int,
    user_id: int,
    include_thumbs: bool = True,
    max_pages: int = 80,
) -> dict[str, Any]:
    """导入前预检入口：0.3s 秒返缩略图；全电子版当场完成，含扫描页转后台渐进轮询。"""
    ext_res = _extract_pages_fast(
        data, filename, include_thumbs=include_thumbs, max_pages=max_pages, dpi=72
    )
    if not ext_res["supported"]:
        return {
            **{k: v for k, v in ext_res.items() if k != "raw_pages"},
            "status": "DONE",
            "inspect_id": None,
            "done": 0,
            "total": 0,
            "summary": {"paper": 0, "answer_sheet": 0, "answer_key": 0},
            "pages": [],
        }

    raw_pages = ext_res["raw_pages"]
    scan_pages = [p for p in raw_pages if p["is_scan"]]
    if not scan_pages:
        classified = classify_pages_sequence(raw_pages)
        thumb_by_no = {int(r["page_no"]): r["thumb_data_url"] for r in raw_pages}
        for row in classified:
            row["thumb_data_url"] = thumb_by_no.get(int(row["page_no"]), "")
            row["pending"] = False
        n = len(classified)
        return {
            "supported": True,
            "status": "DONE",
            "inspect_id": None,
            "done": n,
            "total": n,
            "total_pages": n,
            "did_split_landscape": ext_res["did_split_landscape"],
            "summary": _summarize_roles(classified),
            "pages": classified,
        }

    from django.core.cache import cache

    inspect_id = uuid.uuid4().hex
    total_n = len(raw_pages)
    initial_pages = [
        {
            "page_no": int(p["page_no"]),
            "pdf_page": int(p["pdf_page"]),
            "side": str(p["side"]),
            "role": ROLE_PAPER,
            "reason": "待扫描" if p["is_scan"] else "试卷正文",
            "preview_head": _preview_snippet(p["head_text"] or p["full_text"]),
            "thumb_data_url": p["thumb_data_url"],
            "pending": bool(p["is_scan"]),
        }
        for p in raw_pages
    ]
    state_pages = [
        {k: v for k, v in row.items() if k != "thumb_data_url"}
        for row in initial_pages
    ]
    done_init = sum(1 for p in raw_pages if not p["is_scan"])
    cache.set(
        _inspect_cache_key(inspect_id),
        {
            "org_id": int(org_id),
            "user_id": int(user_id),
            "status": "SCANNING",
            "done": done_init,
            "total": total_n,
            "summary": _summarize_roles(state_pages),
            "pages": state_pages,
        },
        _INSPECT_CACHE_TTL,
    )

    def _bg_worker() -> None:
        try:
            done_cnt = done_init
            pending_set = {int(p["page_no"]) for p in scan_pages}
            for p in raw_pages:
                if not p["is_scan"]:
                    continue
                bgr = p.get("bgr")
                p["bgr"] = None
                if bgr is not None:
                    h_txt, f_txt = _ocr_page_top_bottom(bgr)
                    p["head_text"] = h_txt
                    p["foot_text"] = f_txt
                    p["full_text"] = "\n".join(x for x in (h_txt, f_txt) if x)
                pending_set.discard(int(p["page_no"]))
                done_cnt += 1
                cls_rows = classify_pages_sequence(raw_pages)
                for cr in cls_rows:
                    cr["pending"] = int(cr["page_no"]) in pending_set
                cache.set(
                    _inspect_cache_key(inspect_id),
                    {
                        "org_id": int(org_id),
                        "user_id": int(user_id),
                        "status": "DONE" if not pending_set else "SCANNING",
                        "done": done_cnt,
                        "total": total_n,
                        "summary": _summarize_roles(cls_rows),
                        "pages": cls_rows,
                    },
                    _INSPECT_CACHE_TTL,
                )
        except Exception as exc:  # noqa: BLE001
            cur = cache.get(_inspect_cache_key(inspect_id)) or {}
            cache.set(
                _inspect_cache_key(inspect_id),
                {
                    "org_id": int(org_id),
                    "user_id": int(user_id),
                    "status": "FAILED",
                    "error": str(exc)[:200],
                    "done": cur.get("done", done_init),
                    "total": total_n,
                    "summary": cur.get("summary") or {"paper": total_n, "answer_sheet": 0, "answer_key": 0},
                    "pages": cur.get("pages") or state_pages,
                },
                _INSPECT_CACHE_TTL,
            )

    _INSPECT_EXECUTOR.submit(_bg_worker)
    return {
        "supported": True,
        "status": "SCANNING",
        "inspect_id": inspect_id,
        "done": done_init,
        "total": total_n,
        "total_pages": total_n,
        "did_split_landscape": ext_res["did_split_landscape"],
        "summary": _summarize_roles(initial_pages),
        "pages": initial_pages,
    }


def get_inspect_pages_status(
    inspect_id: str,
    *,
    org_id: int,
    user_id: int,
) -> dict[str, Any] | None:
    """查询后台预检任务进度，校验 org_id 与 user_id 防止越权。"""
    from django.core.cache import cache

    row = cache.get(_inspect_cache_key(inspect_id))
    if not isinstance(row, dict):
        return None
    if int(row.get("org_id") or 0) != int(org_id) or int(row.get("user_id") or 0) != int(user_id):
        return None
    return {
        "supported": True,
        "inspect_id": inspect_id,
        "status": row.get("status") or "DONE",
        "done": int(row.get("done") or 0),
        "total": int(row.get("total") or 0),
        "total_pages": int(row.get("total") or 0),
        "summary": row.get("summary") or {"paper": 0, "answer_sheet": 0, "answer_key": 0},
        "pages": row.get("pages") or [],
        "error": row.get("error") or "",
    }


def inspect_document_pages(
    data: bytes,
    filename: str,
    *,
    include_thumbs: bool = True,
    max_pages: int = 80,
    dpi: int = 72,
) -> dict[str, Any]:
    """同步整卷页面分类入口（单测/脚本直调，扫描页采用 72dpi 顶底合并轻量 OCR）。"""
    ext_res = _extract_pages_fast(
        data, filename, include_thumbs=include_thumbs, max_pages=max_pages, dpi=dpi
    )
    if not ext_res["supported"]:
        return {
            **{k: v for k, v in ext_res.items() if k != "raw_pages"},
            "status": "DONE",
            "inspect_id": None,
            "summary": {"paper": 0, "answer_sheet": 0, "answer_key": 0},
            "pages": [],
        }

    raw_pages = ext_res["raw_pages"]
    for p in raw_pages:
        if p["is_scan"] and p.get("bgr") is not None:
            h_txt, f_txt = _ocr_page_top_bottom(p["bgr"])
            p["head_text"] = h_txt
            p["foot_text"] = f_txt
            p["full_text"] = "\n".join(x for x in (h_txt, f_txt) if x)
        p["bgr"] = None

    classified = classify_pages_sequence(raw_pages)
    thumb_by_no = {int(r["page_no"]): r["thumb_data_url"] for r in raw_pages}
    for row in classified:
        row["thumb_data_url"] = thumb_by_no.get(int(row["page_no"]), "")
        row["pending"] = False

    return {
        "supported": True,
        "status": "DONE",
        "inspect_id": None,
        "total_pages": len(classified),
        "did_split_landscape": ext_res["did_split_landscape"],
        "summary": _summarize_roles(classified),
        "pages": classified,
    }


def build_embedded_answer_txt(
    entries: list[dict[str, Any]],
    sections: list[dict[str, Any]] | None = None,
) -> bytes:
    """把提取出的内嵌参考答案结构化为规范 UTF-8 文本，用于归档 ROLE_ANSWER。"""
    sec_titles: dict[int, str] = {
        int(s["index"]): str(s.get("title") or "")
        for s in (sections or [])
        if "index" in s
    }
    lines: list[str] = []
    last_sec: int | None = None
    for e in entries:
        sidx = e.get("section_index")
        if sidx is not None and sidx != last_sec:
            title = sec_titles.get(int(sidx)) or str(e.get("section_title") or "")
            if title:
                if lines:
                    lines.append("")
                lines.append(title)
            last_sec = int(sidx)
        orig_no = e.get("orig_no")
        text = str(e.get("text") or "").strip()
        if orig_no is not None and text:
            lines.append(f"{orig_no}. {text}")
    return ("\n".join(lines).strip() + "\n").encode("utf-8")
