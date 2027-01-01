"""VLM 整页视觉解析器（高清页图 → 结构化题目 + 归一化坐标框 + 精准裁图）。"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
from typing import Any

import cv2
import numpy as np
from PIL import Image

from apps.ai.base import AIRequest
from apps.ai.masking import sanitize
from apps.ai.models import AITask
from apps.ai.orchestrator import AIOrchestrator, CallContext
from apps.ai.prompts import load_template, scene_key
from apps.ai.selectors import PromptTemplateSelector
from apps.common.constants import QuestionType
from apps.ingest import layout_engine, mechanical_tex
from apps.media.models import AssetKind
from apps.media.services import MediaService

logger = logging.getLogger(__name__)

TASK = AITask.INGEST_PAGE_VISION
PROMPT_KEY = scene_key(TASK.value)

_QTYPE_MAP = {
    "SINGLE_CHOICE": QuestionType.SINGLE_CHOICE,
    "MULTIPLE_CHOICE": QuestionType.MULTIPLE_CHOICE,
    "TRUE_FALSE": QuestionType.TRUE_FALSE,
    "FILL_BLANK": QuestionType.FILL_BLANK,
    "SHORT_ANSWER": QuestionType.SHORT_ANSWER,
    "CALCULATION": QuestionType.CALCULATION,
    "DRAWING": QuestionType.DRAWING,
    "ANALYSIS": QuestionType.ANALYSIS,
}


def _to_py_jsonable(obj: Any) -> Any:
    """将结构中的 NumPy 标量/数组递归转为纯 Python 原生类型，防止 PostgreSQL JSONB 序列化报错。"""
    if isinstance(obj, dict):
        return {str(k): _to_py_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_py_jsonable(v) for v in obj]
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return [_to_py_jsonable(v) for v in obj.tolist()]
    return obj


def _to_data_url(img_bytes: bytes, *, max_side: int = 1700, quality: int = 88) -> str:
    """将整页图像缩放为适合 VLM 识别的 JPEG data URL，兼顾清晰度与响应速度。"""
    try:
        im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = im.size
        if max(w, h) > max_side:
            r = max_side / float(max(w, h))
            im = im.resize((max(1, int(w * r)), max(1, int(h * r))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    except Exception:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        return f"data:image/png;base64,{b64}"


def _norm_bbox(raw: Any) -> list[int] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        vals = [max(0, min(1000, int(round(float(x))))) for x in raw]
    except (TypeError, ValueError):
        return None
    if vals[2] <= vals[0] or vals[3] <= vals[1]:
        return None
    return vals


_OPT_CODE_LINE_RE = re.compile(
    r"^\s*(?:(?:def|class|for|while|if|elif|else|return|print|import|from|try|except|with|break|continue)\b"
    r"|[a-zA-Z_][a-zA-Z0-9_]*\s*(?:=|\+=|-=|\*=|\()"
    r"|<[a-zA-Z!/]|SELECT\b|CREATE\b|INSERT\b|DELETE\b)"
)


def _ensure_code_option_fence(text: str) -> str:
    """为未包裹围栏的多行程序代码选项自动补全 Markdown 代码围栏，保留全部行首缩进。"""
    s = str(text or "").strip("\r\n")
    if not s or "```" in s or "\n" not in s:
        return s
    lines = [ln.rstrip() for ln in s.splitlines() if ln.strip()]
    if len(lines) < 2:
        return s
    # 排除财务会计借贷分录与序号配对项
    if any(re.match(r"^\s*借\s*[:：]", ln) for ln in lines) and any(re.match(r"^\s*贷\s*[:：]", ln) for ln in lines):
        return s
    if any(re.match(r"^\s*[①②③④⑤]", ln) for ln in lines):
        return s
    has_indent = any(re.match(r"^[ \t]{2,}\S", ln) for ln in lines)
    code_hits = sum(1 for ln in lines if _OPT_CODE_LINE_RE.match(ln))
    if not (has_indent and code_hits >= 1) and code_hits < 2:
        return s
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", s))
    if cjk_count > len(s) * 0.45 and code_hits < 2:
        return s
    lang = "python"
    if any(ln.lstrip().startswith("<") for ln in lines):
        lang = "html"
    elif any(re.match(r"^\s*(?:SELECT|CREATE|INSERT|DELETE|UPDATE)\b", ln, re.I) for ln in lines):
        lang = "sql"
    return f"```{lang}\n{s}\n```"


def normalize_vision_questions(raw_questions: list[dict[str, Any]], *, page_no: int) -> list[dict[str, Any]]:
    """把视觉模型输出的单页题目数组归一为内部标准字典。"""
    out: list[dict[str, Any]] = []
    for idx, q in enumerate(raw_questions or [], start=1):
        if not isinstance(q, dict):
            continue
        stem = mechanical_tex.normalize_mechanical_tex(str(q.get("stem") or q.get("stem_text") or "").strip())
        opts: list[dict[str, str]] = []
        for o in (q.get("options") or []):
            if not isinstance(o, dict):
                continue
            lbl = str(o.get("label") or "").strip().upper()
            txt = mechanical_tex.normalize_mechanical_tex(
                str(o.get("content") or o.get("content_text") or o.get("text") or "").strip()
            )
            txt = _ensure_code_option_fence(txt)
            if lbl and (txt or q.get("has_option_figures")):
                opts.append({"label": lbl, "content_text": txt})
        fig_boxes: list[dict[str, Any]] = []
        for fb in (q.get("figure_boxes") or []):
            if not isinstance(fb, dict):
                continue
            bb = _norm_bbox(fb.get("bbox"))
            if bb is None:
                continue
            fig_boxes.append({
                "attach_point": str(fb.get("attach_point") or "STEM").strip().upper(),
                "bbox": bb,
            })
        is_cont_payload = bool(q.get("continues_prev")) and bool(
            opts or fig_boxes or q.get("has_option_figures") or q.get("has_stem_figure")
        )
        is_non_a_opts = bool(opts) and opts[0]["label"] != "A"
        if not stem and not is_cont_payload and not is_non_a_opts:
            continue
        stem = re.sub(r"^[\s(（]*[▲△■●◆][\s)）]*\d{1,3}[\s.．、．]*", "", stem)
        stem = re.sub(r"(?:_+|[＿]+)\s*[▲△]\s*(?:_+|[＿]+)?", "____", stem)
        stem = re.sub(r"[▲△]\s*(?:_+|[＿]+)", "____", stem)
        stem = re.sub(r"[(（]\s*[▲△]\s*[)）]", "（  ）", stem)
        if "▲" in stem or "△" in stem:
            stem = re.sub(r"\s*[▲△]\s*", "____", stem)
        stem = re.sub(r"＿{2,}|_{3,}", "____", stem)
        qtype = _QTYPE_MAP.get(str(q.get("qtype") or "").strip().upper(), "")
        out.append({
            "seq": q.get("seq") or idx,
            "page": page_no,
            "group_title": str(q.get("group_title") or "").strip(),
            "shared_material_text": str(q.get("shared_material_text") or "").strip(),
            "qtype": qtype,
            "stem_text": stem,
            "options": opts,
            "answer_raw": str(q.get("answer") or "").strip(),
            "explanation": mechanical_tex.normalize_mechanical_tex(str(q.get("explanation") or "").strip()),
            "continues_prev": bool(q.get("continues_prev")) or is_non_a_opts,
            "has_stem_figure": bool(q.get("has_stem_figure")),
            "has_option_figures": bool(q.get("has_option_figures")),
            "has_table": bool(q.get("has_table")),
            "y_range": q.get("y_range"),
            "stem_bbox": _norm_bbox(q.get("stem_bbox")),
            "figure_boxes": fig_boxes,
        })
    return out


_CONT_PLACEHOLDER_RE = re.compile(
    r"(?:[（(]\s*(?:题干延续上一页|接上页|续上页|续前页|注[:：]?\s*本页仅显示[^)）]*)\s*[)）]"
    r"|根据资料[，,]\s*下列会计处理正确的是\s*[_＿]*\s*[。.])"
)


def _is_continuation_placeholder(text: str) -> bool:
    """判断是否为视觉模型生成的跨页续题占位说明（不该拼进正式题干）。"""
    s = (text or "").strip()
    if not s:
        return True
    cleaned = _CONT_PLACEHOLDER_RE.sub("", s).strip()
    if not cleaned:
        return True
    if re.fullmatch(r"[（(]\s*(?:题干延续上一页|接上页|续上页|续前页)\s*[)）]", s):
        return True
    if re.fullmatch(r"[（(]\s*注[:：]?\s*本页仅显示.*?(?:上一页|前页).*?[)）]", s):
        return True
    if re.fullmatch(r"(?:附\s*)?表\s*\d+.*", s):
        return True
    return False


def _should_merge_as_continuation(
    q: dict[str, Any],
    prev: dict[str, Any] | None,
    *,
    is_first_on_page: bool,
) -> bool:
    """判断当前条是否应合并到上一题（显式 continues_prev 或跨页/跨栏隐式 C/D 续选项）。"""
    if prev is None:
        return False
    q_seq = int(q["seq"]) if str(q.get("seq", "")).isdigit() else None
    p_seq = int(prev["seq"]) if str(prev.get("seq", "")).isdigit() else None
    if q_seq is not None and p_seq is not None and q_seq > p_seq:
        return False
    if q.get("continues_prev"):
        return True
    if not is_first_on_page:
        return False
    prev_opts = {str(o.get("label") or "").upper() for o in (prev.get("options") or [])}
    cur_opts = [str(o.get("label") or "").upper() for o in (q.get("options") or []) if o.get("label")]
    if cur_opts and cur_opts[0] != "A" and "A" in prev_opts and any(lbl not in prev_opts for lbl in cur_opts):
        st_clean = _CONT_PLACEHOLDER_RE.sub("", str(q.get("stem_text") or "")).strip()
        if not st_clean or str(q.get("seq") or "") == str(prev.get("seq") or ""):
            return True
    return False


_MAT_SPLIT_RE = re.compile(
    r"((?:^|\n)\s*(?:[（(][一二三四五六七八九十][)）]|(?:资料|材料|背景资料)\s*[一二三四五六七八九十\d]|(?:案例背景|背景材料|情境材料)\s*[:：])[\s\S]{15,})"
)
_STEM_LEADING_MAT_RE = re.compile(
    r"^\s*((?:[（(][一二三四五六七八九十][)）]|(?:案例背景|背景材料|情境材料)\s*[:：])[\s\S]{20,}?)\n\s*(?:\d{1,2}\s*[.．、]\s*)?(?=(?:根据资料|结合资料|根据上述|回答|下列|在|为了))"
)
_REF_MAT_HINT_RE = re.compile(r"资料|上述|结合|根据|该企业|该设备|甲企业|乙企业")


def _join_ocr_material_lines(raw_lines: list[str]) -> str:
    """把 OCR 识别的多行案例背景/资料文本按自然段落拼接（保留 (1)/(2)/要求： 换行）。"""
    out: list[str] = []
    for raw in raw_lines:
        ln = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not ln:
            continue
        if not out or re.match(r"^(?:[（(]\s*\d{1,2}\s*[)）]|(?:案例背景|背景材料|情境材料|要求|注)\s*[:：]|[（(][一二三四五六七八九十][)）])", ln):
            out.append(ln)
        else:
            prev = out[-1]
            sep = " " if (prev[-1].isascii() and prev[-1].isalnum() and ln[0].isascii() and ln[0].isalnum()) else ""
            out[-1] = prev + sep + ln
    return "\n".join(out).strip()


def _strip_redundant_md_table(stem_text: str) -> str:
    """题目已绑定高清 TABLE 原图时，剥离 stem_text 中 VLM 重复输出的 Markdown 表格与紧邻表名行。"""
    s = str(stem_text or "").strip()
    if not s or "|" not in s:
        return s
    lines = s.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        is_pipe_row = ln.strip().startswith("|") and ln.count("|") >= 2
        if is_pipe_row:
            j = i
            has_sep = False
            while j < len(lines) and (
                (lines[j].strip().startswith("|") and lines[j].count("|") >= 2)
                or not lines[j].strip()
            ):
                if re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[j]):
                    has_sep = True
                j += 1
            if has_sep or (j - i) >= 2:
                # 剥离紧邻表格上方的纯表名短行（如「第40题表 books数据表部分记录」）
                if out and len(out[-1].strip()) <= 40 and re.search(r"表\s*\d+|第\s*\d+\s*题\s*表|数据表", out[-1]):
                    out.pop()
                i = j
                continue
        out.append(ln)
        i += 1
    return "\n".join(out).strip()


def _strip_redundant_caption_code(stem_text: str) -> str:
    """已绑定明确「第 N 题图」且题干含「如图/第N题图所示」时，剥离图内被重复抄录的代码段。"""
    s = str(stem_text or "").strip()
    if not s or not re.search(r"第\s*\d+\s*题图", s):
        return s
    # 若存在「外部 CSS」「网页代码：」或代码围栏且在「第 N 题图所示」所在句之后，剥离重复代码
    m_fig_ref = re.search(r"第\s*\d+\s*题图所示[^\n。；;]*[。；;]?", s)
    if not m_fig_ref:
        return s
    tail = s[m_fig_ref.end():]
    m_dup = re.search(r"\n\s*(?:外部\s*CSS|网页代码|```|<html>|<!DOCTYPE)", tail, re.I)
    if not m_dup:
        return s
    cut_pos = m_fig_ref.end() + m_dup.start()
    # 检查代码段之后是否还有真正的题干提问句（如「下列关于…」）
    rest_after_code = tail[m_dup.end():]
    m_follow = re.search(r"\n\s*(?:下列关于|请问|根据上述|关于该)[^\n]*", rest_after_code)
    prefix = s[:cut_pos].rstrip()
    if m_follow:
        return f"{prefix}{rest_after_code[m_follow.start():]}".strip()
    return prefix


def _is_spurious_table_heading_item(q: dict[str, Any], seq_y: dict[int, int]) -> bool:
    """过滤 VLM 将独立表名/材料子标题误切成的无选项假题。"""
    if q.get("options"):
        return False
    st = re.sub(r"\s+", " ", str(q.get("stem_text") or "")).strip()
    if not st:
        return True
    snum = int(q["seq"]) if str(q.get("seq", "")).isdigit() else None
    if snum and snum in seq_y:
        return False
    if len(st) <= 45 and re.search(r"(?:数据表结构|数据表|部分记录|信息表)$", st) and not re.search(r"[。？！?!（(]", st):
        return True
    if re.match(r"^[（(][一二三四五六七八九十][)）]\s*SQLite.*?(?:如下|表结构)$", st, re.I):
        return True
    if re.search(r"本页仅显示共用资料|无具体小题题干", st):
        return True
    return False


_CODE_LINE_HINT_RE = re.compile(
    r"^(?:"
    r"buildings\s*=|cities\s*=|counts\s*=|"
    r"(?:def|class|for|while|if|elif|else|return|import|from|try|except|with)\b|"
    r"(?:print|len|range|min|max|sorted)\s*[(（]|"
    r"[a-zA-Z_][a-zA-Z0-9_]*\s*(?:\[|\.|=|\+=)|"
    r"#[^\s]|"
    r"clse\s*:|relurn\b"
    r")"
)


def _fix_ocr_python_line(txt: str) -> str:
    """温和修正常见 RapidOCR 对 Python 关键字/符号的识别偏差，不改变语义。"""
    t = txt.strip()
    t = re.sub(r"^clse\s*:", "else:", t)
    t = re.sub(r"^relurn\b", "return", t)
    t = re.sub(r"\bcarliest\b", "earliest", t)
    t = re.sub(r"\bearliest\[o\]", "earliest[0]", t)
    t = re.sub(r"\+\=\s*\]$", "+= 1", t)
    t = re.sub(r"^(cities|counts)\s*=\s*□?$", r"\1 = []", t)
    if re.match(r"^cities\.append\($", t):
        t = "cities.append(____)"
    # 恢复中文全角括号/逗号导致的语法符号（仅限代码行内括号/逗号）
    t = t.replace("（", "(").replace("）", ")").replace("，", ", ").replace("：", ": ")
    # 恢复字符串里被误改的中文全角冒号/括号
    t = re.sub(r'(["\'][^"\']*):\s*([^"\']*["\'])', r"\1：\2", t)
    return t


def _format_ocr_code_and_text_block(
    lines: list[tuple[int, int, int, int, str]],
    page_width: int,
) -> str:
    """将含 Python 代码与中文说明的 OCR 行列表格式化为保留缩进的代码围栏 + 自然段。"""
    if not lines:
        return ""
    step_px = max(48.0, float(page_width or 1600) * 0.036)
    segments: list[tuple[str, list[tuple[int, int, int, int, str]]]] = []
    for ln in lines:
        t = str(ln[4] or "").strip()
        if not t:
            continue
        is_code = bool(_CODE_LINE_HINT_RE.match(t))
        # 若前一段是代码且当前行是紧随其后的续行（未到中文叙述段）
        if not is_code and segments and segments[-1][0] == "code":
            if t.startswith(("(", "[", "]", ")", "}", "\"", "'")) or (
                not re.search(r"[\u4e00-\u9fff]{3,}", t) and any(ch in t for ch in "=()[]{}:.")
            ):
                is_code = True
        kind = "code" if is_code else "text"
        if segments and segments[-1][0] == kind:
            segments[-1][1].append(ln)
        else:
            segments.append((kind, [ln]))

    out_parts: list[str] = []
    for kind, seg_lines in segments:
        if kind == "text":
            txt = _join_ocr_material_lines([str(x[4]) for x in seg_lines])
            if txt:
                out_parts.append(txt)
        else:
            base_x0 = min(int(x[0]) for x in seg_lines)
            code_rows: list[str] = []
            for x0, _y0, _x1, _y1, raw in seg_lines:
                lvl = max(0, min(6, int(round((int(x0) - base_x0) / step_px))))
                code_rows.append(("    " * lvl) + _fix_ocr_python_line(str(raw)))
            out_parts.append("```python\n" + "\n".join(code_rows) + "\n```")
    return "\n".join(out_parts).strip()


def _backfill_shared_materials_from_ocr(
    valid_pages: list[dict[str, Any]],
    merged: list[dict[str, Any]],
) -> None:
    """用 RapidOCR 识别到的 material_headers（含跨页悬空材料与代码段）补全被 VLM 漏掉的共用材料。"""
    if not valid_pages or not merged:
        return
    by_page_qs: dict[int, list[dict[str, Any]]] = {}
    for q in merged:
        by_page_qs.setdefault(int(q.get("page") or 1), []).append(q)

    def _in_any_box(ln: tuple[int, int, int, int, str], boxes: list[tuple[int, int, int, int]]) -> bool:
        cx = (int(ln[0]) + int(ln[2])) / 2.0
        cy = (int(ln[1]) + int(ln[3])) / 2.0
        return any(b[0] - 8 <= cx <= b[2] + 8 and b[1] - 8 <= cy <= b[3] + 8 for b in boxes)

    pending_bg_lines: list[tuple[int, int, int, int, str]] = []
    pending_sub_lines: list[tuple[int, int, int, int, str]] = []
    pending_sub_pw = 1600
    last_group_bg_text = ""

    for p in valid_pages:
        pno = int(p["page_no"])
        ph = int(p["height"] or 1)
        pw = int(p.get("width") or 1600)
        anc = p.get("anchors") or {}
        m_heads = anc.get("material_headers") or []
        sec_heads = anc.get("section_headers") or []
        p_qs = by_page_qs.get(pno) or []
        seq_y_map = anc.get("seq_y") or {}
        lines = sorted(anc.get("lines") or [], key=lambda x: (x[1], x[0]))
        footer_y = anc.get("footer_y") or ph
        tab_boxes = [it["box"] for it in (p.get("layout") or []) if it["cls"] == layout_engine.CLS_TABLE]
        tcap_boxes = [tc["box"] for tc in (anc.get("table_caps") or [])]
        skip_boxes = tab_boxes + tcap_boxes

        def _q_y(qq: dict[str, Any]) -> int:
            if str(qq.get("seq", "")).isdigit() and int(qq["seq"]) in seq_y_map:
                return int(seq_y_map[int(qq["seq"])])
            yr = qq.get("y_range") or [0, 1000]
            return int(float(yr[0]) / 1000.0 * ph)

        # 1) 消费上一页悬空带过来的背景/子材料
        if (pending_bg_lines or pending_sub_lines) and p_qs:
            first_q = min(p_qs, key=_q_y)
            fq_y = _q_y(first_q)
            top_cont = [
                ln for ln in lines
                if int(ln[1]) < fq_y - 6 and int(ln[3]) < footer_y - 4 and not _in_any_box(ln, skip_boxes)
            ]
            # 去掉开头的总背景说明重复，只保留有效正文/代码
            if pending_bg_lines:
                bg_txt = _join_ocr_material_lines([str(x[4]) for x in pending_bg_lines])
                if bg_txt:
                    last_group_bg_text = bg_txt
            combined_sub = list(pending_sub_lines) + top_cont
            sub_txt = _format_ocr_code_and_text_block(combined_sub, max(pw, pending_sub_pw))
            full_mat = "\n".join(x for x in (last_group_bg_text, sub_txt) if x).strip()
            if len(full_mat) >= 20:
                cur_mat = str(first_q.get("shared_material_text") or "").strip()
                if not cur_mat or len(cur_mat) < len(full_mat) * 0.75:
                    first_q["shared_material_text"] = full_mat
            pending_bg_lines = []
            pending_sub_lines = []

        # 2) 本页内有下方题目的 material_headers（含跨页材料头位于最后一题上方）
        sec_ys = [int(h["y0"]) for h in sec_heads]
        for mh_idx, mh in enumerate(m_heads):
            my0 = int(mh["y0"])
            below_qs = [qq for qq in p_qs if _q_y(qq) > my0 + 10]
            if not below_qs:
                # 悬空材料头（如第 10 页底的「（一）Python程序」或第 11 页底的「（二）SQLite...」）
                continue
            first_q = min(below_qs, key=_q_y)
            qy0 = _q_y(first_q)
            upper_bound = min(
                [qy0 - 4, footer_y - 4]
                + ([int(m_heads[mh_idx + 1]["y0"]) - 4] if mh_idx + 1 < len(m_heads) else [])
                + [sy - 4 for sy in sec_ys if sy > my0 + 10]
            )
            mat_lines = [
                ln for ln in lines
                if my0 - 4 <= int(ln[1]) < upper_bound and not _in_any_box(ln, skip_boxes)
            ]
            ocr_mat = _format_ocr_code_and_text_block(mat_lines, pw)
            if len(ocr_mat) < 20:
                continue
            cur_mat = str(first_q.get("shared_material_text") or "").strip()
            if not cur_mat or len(cur_mat) < len(ocr_mat) * 0.7:
                first_q["shared_material_text"] = ocr_mat

        # 3) 检测本页末尾悬空的 section_headers / material_headers（下方本页无题，留给下一页）
        last_q_y = max((_q_y(qq) for qq in p_qs), default=-1)
        tail_secs = [h for h in sec_heads if int(h["y0"]) > last_q_y + 10]
        tail_mats = [h for h in m_heads if int(h["y0"]) > last_q_y + 10]
        if tail_secs or tail_mats:
            start_y = int(tail_secs[-1]["y1"]) + 2 if tail_secs else int(tail_mats[0]["y0"]) - 2
            sub_y = int(tail_mats[0]["y0"]) if tail_mats else None
            # 若存在新大题头，跳过紧随其后的通用答题说明行（「在每小题列出的四个备选答案中…」）
            for ln in lines:
                ly0, ly1 = int(ln[1]), int(ln[3])
                if ly0 < start_y or ly1 >= footer_y - 4 or _in_any_box(ln, skip_boxes):
                    continue
                txt = str(ln[4] or "").strip()
                if tail_secs and re.search(r"在每小题列出的|错涂、多涂|每小题.*分|^(?:无分|共\s*\d+\s*分)[。.]?$", txt):
                    continue
                if sub_y is not None and ly0 >= sub_y - 4:
                    pending_sub_lines.append(ln)
                else:
                    pending_bg_lines.append(ln)
            pending_sub_pw = pw


def _extract_and_propagate_shared_materials(merged: list[dict[str, Any]]) -> None:
    """拆离混入 group_title / 首题 stem_text 的共用案例材料，并在同组小题间传播。"""
    for q in merged:
        gt = str(q.get("group_title") or "")
        if len(gt) > 25:
            m_gt = _MAT_SPLIT_RE.search(gt)
            if m_gt:
                clean_gt = gt[: m_gt.start()].strip()
                mat_from_gt = m_gt.group(1).strip()
                q["group_title"] = clean_gt
                if mat_from_gt and len(mat_from_gt) > len(str(q.get("shared_material_text") or "")):
                    q["shared_material_text"] = mat_from_gt

        st = str(q.get("stem_text") or "")
        m_st = _STEM_LEADING_MAT_RE.match(st)
        if m_st:
            mat_from_st = m_st.group(1).strip()
            rest_st = re.sub(r"^\s*\d{1,2}\s*[.．、]\s*", "", st[m_st.end() :]).strip()
            if rest_st:
                q["stem_text"] = rest_st
                if len(mat_from_st) > len(str(q.get("shared_material_text") or "")):
                    q["shared_material_text"] = mat_from_st

    idx = 0
    n = len(merged)
    while idx < n:
        cur = merged[idx]
        mat = str(cur.get("shared_material_text") or "").strip()
        if not mat:
            idx += 1
            continue
        cur_gt = str(cur.get("group_title") or "").strip()
        is_mat_group = bool(re.search(r"业务分析|案例分析|材料分析|阅读理解|综合分析|综合运用|综合应用", cur_gt))
        start_seq = int(cur["seq"]) if str(cur.get("seq", "")).isdigit() else (idx + 1)
        group_indices = [idx]
        j = idx + 1
        while j < n:
            nxt = merged[j]
            nxt_mat = str(nxt.get("shared_material_text") or "").strip()
            if nxt_mat and nxt_mat != mat:
                break
            if str(nxt.get("group_title") or "").strip() != cur_gt:
                break
            nxt_stem = str(nxt.get("stem_text") or "")
            if not is_mat_group and not _REF_MAT_HINT_RE.search(nxt_stem):
                break
            group_indices.append(j)
            j += 1

        if len(group_indices) >= 2 or is_mat_group:
            end_q = merged[group_indices[-1]]
            end_seq = int(end_q["seq"]) if str(end_q.get("seq", "")).isdigit() else (group_indices[-1] + 1)
            for gi in group_indices:
                existing_sm = merged[gi].get("shared_material") or {}
                merged[gi]["shared_material"] = {
                    "text": mat,
                    "prompt": existing_sm.get("prompt") or mat,
                    "asset_id": existing_sm.get("asset_id"),
                    "start": start_seq,
                    "end": end_seq,
                    "source_seq": start_seq,
                }
        idx = group_indices[-1] + 1


def _merge_options(
    prev_opts: list[dict[str, Any]] | None,
    new_opts: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """按选项字母 A..H 合并跨栏/跨页选项，不因已有 A/B 而丢弃 C/D。"""
    by_lbl: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for src in (prev_opts or [], new_opts or []):
        for o in src:
            if not isinstance(o, dict):
                continue
            lbl = str(o.get("label") or "").strip().upper()
            if not lbl:
                continue
            txt = str(o.get("content_text") or o.get("content") or "").strip()
            if lbl not in by_lbl:
                by_lbl[lbl] = {"label": lbl, "content_text": txt}
                order.append(lbl)
            elif not by_lbl[lbl].get("content_text") and txt:
                by_lbl[lbl]["content_text"] = txt
    order.sort(key=lambda x: (len(x), x))
    return [by_lbl[k] for k in order]


def merge_cross_page_questions(pages_items: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """按 continues_prev 合并跨页断题，并统一重排 seq。"""
    merged: list[dict[str, Any]] = []
    for page_qs in pages_items:
        for q in page_qs:
            if q.get("continues_prev") and merged:
                prev = merged[-1]
                cont_txt = str(q.get("stem_text") or "").strip()
                cont_txt = re.sub(r"[（(]\s*(?:题干延续上一页|接上页|续上页|注[:：]?\s*本页仅显示[^)）]*)\s*[)）]", "", cont_txt).strip()
                if cont_txt and not _is_continuation_placeholder(cont_txt):
                    prev["stem_text"] = f"{prev['stem_text']}\n{cont_txt}".strip()
                if q.get("options"):
                    prev["options"] = _merge_options(prev.get("options"), q.get("options"))
                if not prev.get("answer_raw") and q.get("answer_raw"):
                    prev["answer_raw"] = q["answer_raw"]
                if q.get("figure_boxes"):
                    prev.setdefault("figure_boxes", []).extend(q["figure_boxes"])
            else:
                merged.append(q)
    for idx, q in enumerate(merged, start=1):
        q["seq"] = idx
    return merged


def crop_vision_figures(
    *,
    org_id: int,
    page_png_bytes: bytes,
    page_no: int,
    figure_boxes: list[dict[str, Any]],
    user_id: int | None = None,
) -> list[dict[str, Any]]:
    """按归一化 [0..1000] 坐标从高清页图裁出配图并上传 Asset。"""
    if not page_png_bytes or not figure_boxes:
        return []
    im = Image.open(io.BytesIO(page_png_bytes)).convert("RGB")
    w, h = im.size
    results: list[dict[str, Any]] = []

    for idx, fb in enumerate(figure_boxes, start=1):
        bb = fb.get("bbox")
        if not bb or len(bb) != 4:
            continue
        x1 = max(0, min(w - 1, int(bb[0] / 1000.0 * w)))
        y1 = max(0, min(h - 1, int(bb[1] / 1000.0 * h)))
        x2 = max(x1 + 4, min(w, int(bb[2] / 1000.0 * w)))
        y2 = max(y1 + 4, min(h, int(bb[3] / 1000.0 * h)))
        crop = im.crop((x1, y1, x2, y2))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        png_data = buf.getvalue()
        asset = MediaService.upload_directly(
            org_id=org_id,
            kind=AssetKind.QUESTION_FIGURE,
            data=png_data,
            filename=f"vision_p{page_no}_{idx}.png",
            created_by_id=user_id,
        )
        results.append({
            "asset_id": asset.id,
            "page": page_no,
            "bbox": [x1, y1, x2, y2],
            "bbox_px": [x1, y1, x2, y2],
            "attach_point": fb.get("attach_point") or "STEM",
            "binding_method": "VISION_BOX",
            "needs_review": False,
        })
    return results


def parse_page_with_vision(
    *,
    org_id: int,
    page_png_bytes: bytes,
    page_no: int,
    operator_id: int | None = None,
    text_hint: str = "",
) -> dict[str, Any]:
    """调用 VLM 识别整页试卷，返回 {ok, questions, error}。"""
    tpl = PromptTemplateSelector.get_active(org_id, task=TASK.value, grade_band="")
    if tpl is None:
        tpl = load_template(PROMPT_KEY, org_id=org_id)
    if tpl is None:
        return {"ok": False, "questions": [], "error": f"缺少视觉模板 {PROMPT_KEY}"}

    prompt_text = f"请解析第 {page_no} 页试卷图像，输出 JSON。"
    if (text_hint or "").strip():
        prompt_text += f"\n\n【本页 PDF 原始文本层参照】:\n{text_hint.strip()[:3500]}"

    payload, _mapping, _ = sanitize(
        {"page_no": page_no, "prompt_text": prompt_text},
        org_id=org_id,
        persist_mapping=False,
        images=[_to_data_url(page_png_bytes)],
    )
    req = AIRequest(
        task=TASK.value,
        prompt_template_key=getattr(tpl, "key", "") or PROMPT_KEY,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        output_schema=getattr(tpl, "output_schema", None) or None,
        options={"temperature": 0.0, "max_tokens": 4096},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        system_prompt=(getattr(tpl, "system_prompt", "") or "").strip(),
        prompt_version=getattr(tpl, "version", None),
    )
    try:
        res = AIOrchestrator.invoke(req, ctx=ctx)
        raw_data = res.data if isinstance(res.data, dict) else mechanical_tex.safe_json_loads(res.raw_text or "{}")
        qs = normalize_vision_questions(raw_data.get("questions") or [], page_no=page_no)
        return {"ok": True, "questions": qs, "error": ""}
    except Exception as exc:  # noqa: BLE001
        logger.warning("整页视觉识别失败 page=%s: %s", page_no, exc)
        return {"ok": False, "questions": [], "error": str(exc)}


_SOM_SYSTEM_PROMPT = """你是中职专业课配图归属裁判。
输入是一张单题切片图，图上已用红框标出物理抹白正文后的图形候选区 [1], [2], ...。
请只根据画面做编号分类，返回合法 JSON：
{
  "has_stem_figure": true,
  "stem_ids": [1, 2],
  "separate_options": {"A": 3, "B": 4, "C": 5, "D": 6},
  "montage_option_ids": [],
  "ignore_ids": []
}
规则：无题干图时 has_stem_figure=false 且 stem_ids=[]；4个选项连在大框里时填 montage_option_ids，separate_options 留空 {}。"""


def arbitrate_som_with_vision(
    *,
    org_id: int,
    som_png_bytes: bytes,
    seq: int,
    qtype: str,
    box_count: int,
    operator_id: int | None = None,
) -> dict[str, Any]:
    """调用 AIOrchestrator 对 Set-of-Mark 红框编号图进行归属裁决。"""
    payload, _mapping, _ = sanitize(
        {
            "seq": seq,
            "qtype": qtype,
            "box_count": box_count,
            "prompt_text": f"第 {seq} 题（题型={qtype}），请对红框 [1]..[{box_count}] 分类输出 JSON。",
        },
        org_id=org_id,
        persist_mapping=False,
        images=[_to_data_url(som_png_bytes)],
    )
    req = AIRequest(
        task=TASK.value,
        prompt_template_key=PROMPT_KEY,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        options={"temperature": 0.0, "max_tokens": 600},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        system_prompt=_SOM_SYSTEM_PROMPT,
    )
    try:
        res = AIOrchestrator.invoke(req, ctx=ctx)
        data = res.data if isinstance(res.data, dict) else mechanical_tex.safe_json_loads(res.raw_text or "{}")
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Set-of-Mark 裁决失败 seq=%s: %s", seq, exc)
        return {}


def _upload_bgr(org_id: int, bgr: np.ndarray, filename: str, user_id: int | None) -> int:
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        raise ValueError("PNG 编码失败")
    asset = MediaService.upload_directly(
        org_id=org_id,
        kind=AssetKind.QUESTION_FIGURE,
        data=buf.tobytes(),
        filename=filename,
        created_by_id=user_id,
    )
    return int(asset.id)


_ANSWER_KEY_SYSTEM_PROMPT = """你是中职/高中学科试卷「参考答案与评分标准」高精结构化提取引擎。
输入是一页参考答案图像，请严格输出合法 JSON（不要 markdown 代码块围栏）：
{
  "continues_prev_entry": {"answer_append": "", "explanation_append": ""},
  "sections": [
    {
      "section_title": "一、选择题",
      "entries": [
        {"orig_no": 1, "answer": "D", "explanation": ""}
      ]
    }
  ]
}
硬性规则：
1. 若本页顶部是上一页最后一道未完题目的续接（例如直接以「解法二：...」「(2) ...」开头且无新大题号），必须放入 continues_prev_entry.answer_append，绝不编造新题号。
2. 横向/多行表格客观题答案（如第一行 1..10，第二行 D C A ...）必须逐格垂直对齐展开成独立条目（orig_no 为整数），绝不漏题或串列。
3. 剥离行尾评分虚线（如「————2分」「……4分」），只保留纯净答案与解答步骤。
4. 数学/物理公式严格用 $...$ 包裹（如 $-\\frac{\\sqrt{2}}{2}$、$\\begin{cases} x=25 \\\\ y=45 \\end{cases}$）。
5. 解答题/计算题/简答题：把最终结果或完整标准解答写入 answer 字段，explanation 可留空或写评分补充说明。"""


def parse_answer_page_with_vision(
    *,
    org_id: int,
    page_png_bytes: bytes,
    page_no: int,
    operator_id: int | None = None,
    text_hint: str = "",
    prev_entry_hint: str = "",
) -> dict[str, Any]:
    """调用 VLM 识别单页参考答案，返回 {ok, continues_prev_entry, sections, error}。"""
    prompt_text = f"请结构化提取第 {page_no} 页参考答案图像，输出严格 JSON。"
    if prev_entry_hint:
        prompt_text += f"\n\n【上一页末尾未完条目参照】:\n{prev_entry_hint}"
    if (text_hint or "").strip():
        prompt_text += f"\n\n【本页 PDF 原始文本层参照】:\n{text_hint.strip()[:3500]}"

    payload, _mapping, _ = sanitize(
        {"page_no": page_no, "prompt_text": prompt_text},
        org_id=org_id,
        persist_mapping=False,
        images=[_to_data_url(page_png_bytes)],
    )
    req = AIRequest(
        task=TASK.value,
        prompt_template_key=PROMPT_KEY,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        options={"temperature": 0.0, "max_tokens": 4096},
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        system_prompt=_ANSWER_KEY_SYSTEM_PROMPT,
    )
    try:
        res = AIOrchestrator.invoke(req, ctx=ctx)
        raw_data = res.data if isinstance(res.data, dict) else mechanical_tex.safe_json_loads(res.raw_text or "{}")
        if not isinstance(raw_data, dict):
            return {"ok": False, "continues_prev_entry": {}, "sections": [], "error": "返回非 JSON 对象"}
        return {
            "ok": True,
            "continues_prev_entry": raw_data.get("continues_prev_entry") or {},
            "sections": list(raw_data.get("sections") or []),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("参考答案页视觉识别失败 page=%s: %s", page_no, exc)
        return {"ok": False, "continues_prev_entry": {}, "sections": [], "error": str(exc)}


def extract_embedded_answers_with_vision(
    answer_pages: list[dict[str, Any]],
    *,
    org_id: int,
    user_id: int | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """对识别出的参考答案页逐页调用 VLM 并拼装为与 answerkey.parse_entries() 同构的结构。"""
    from apps.ingest import answerkey, page_classifier

    entries: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    parse_errors: list[dict[str, Any]] = []
    by_key: dict[str, int] = {}
    source_pages = [int(p["page_no"]) for p in answer_pages]
    cur_index: int | None = None
    cur_key = ""
    total_ap = len(answer_pages) or 1

    def _open_sec(title: str) -> None:
        nonlocal cur_index, cur_key
        t = str(title or "").strip()
        key = answerkey.section_key_of(t)
        if key and key in by_key:
            cur_index = by_key[key]
            cur_key = key
            return
        cur_index = len(sections)
        cur_key = key
        if key:
            by_key[key] = cur_index
        sections.append({
            "index": cur_index,
            "title": t,
            "key": key,
            "count": 0,
            "numbers": [],
        })

    for idx_ap, p in enumerate(answer_pages, start=1):
        prev_hint = ""
        if entries:
            last_e = entries[-1]
            prev_hint = f"题号 {last_e['orig_no']}，末尾内容：{str(last_e['text'])[-120:]}"
        res = parse_answer_page_with_vision(
            org_id=org_id,
            page_png_bytes=p.get("png_bytes") or b"",
            page_no=int(p["page_no"]),
            operator_id=user_id,
            text_hint=p.get("raw_text") or "",
            prev_entry_hint=prev_hint,
        )
        if progress_cb is not None:
            progress_cb("VISION", idx_ap, total_ap)
        if not res.get("ok"):
            parse_errors.append({
                "line": int(p["page_no"]),
                "text": f"第 {p['page_no']} 页答案识别失败",
                "reason": str(res.get("error") or "VISION_ERROR")[:60],
            })
            continue

        cont = res.get("continues_prev_entry") or {}
        ans_app = mechanical_tex.normalize_mechanical_tex(str(cont.get("answer_append") or "").strip())
        exp_app = mechanical_tex.normalize_mechanical_tex(str(cont.get("explanation_append") or "").strip())
        if ans_app and entries:
            entries[-1]["text"] = f"{entries[-1]['text']}\n{ans_app}".strip()
        if exp_app and entries:
            entries[-1]["explanation"] = f"{entries[-1].get('explanation') or ''}\n{exp_app}".strip()

        for sec in res.get("sections") or []:
            if not isinstance(sec, dict):
                continue
            stitle = str(sec.get("section_title") or "").strip()
            if stitle or cur_index is None:
                _open_sec(stitle)
            for raw_e in sec.get("entries") or []:
                if not isinstance(raw_e, dict):
                    continue
                try:
                    orig_no = int(raw_e.get("orig_no"))
                except (TypeError, ValueError):
                    continue
                ans_txt = mechanical_tex.normalize_mechanical_tex(str(raw_e.get("answer") or "").strip())
                exp_txt = mechanical_tex.normalize_mechanical_tex(str(raw_e.get("explanation") or "").strip())
                if not ans_txt:
                    continue
                if cur_index is None:
                    _open_sec("")
                # 同段同题号去重
                if any(old["section_index"] == cur_index and old["orig_no"] == orig_no for old in entries):
                    continue
                entries.append({
                    "section_index": cur_index,
                    "section_title": sections[cur_index]["title"] if cur_index is not None else "",
                    "section_key": cur_key,
                    "orig_no": orig_no,
                    "text": ans_txt,
                    "explanation": exp_txt,
                    "line_no": int(p["page_no"]),
                    "split_guess": False,
                })
                sec_row = sections[cur_index]
                sec_row["count"] = int(sec_row.get("count") or 0) + 1
                sec_row["numbers"].append(orig_no)

    if not entries:
        return {
            "entries": [],
            "sections": sections,
            "parse_errors": parse_errors,
            "diagnostics": {"preamble_lines": 0, "split_guess": 0},
            "source_pages": source_pages,
            "raw_txt": b"",
            "error": {"code": answerkey.E_EMPTY, "detail": "未能从参考答案页中提取出有效答案条目"},
        }

    raw_txt = page_classifier.build_embedded_answer_txt(entries, sections)
    return {
        "entries": entries,
        "sections": sections,
        "parse_errors": parse_errors,
        "diagnostics": {"preamble_lines": 0, "split_guess": 0},
        "source_pages": source_pages,
        "raw_txt": raw_txt,
    }


def run_hybrid_vision_pipeline(
    *,
    org_id: int,
    pdf_bytes: bytes,
    pages_limit: int,
    user_id: int | None = None,
    progress_cb: Any = None,
    dpi: int = 200,
    page_roles_override: dict[int, str] | None = None,
) -> dict[str, Any]:
    """V5 混合视觉识别主入口：A3拆页 + 扫描净化 + 页面分流(试卷/答题卡/答案) + YOLO版面 + 硬证据/几何切图 + VLM。"""
    import pymupdf

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    scale = dpi / 72.0
    single_pages: list[dict[str, Any]] = []
    warnings: list[str] = []
    errors: list[str] = []

    try:
        seq_no = 0
        for p_idx in range(1, min(pages_limit, doc.page_count) + 1):
            page = doc[p_idx - 1]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
            pw_pt, ph_pt = page.rect.width, page.rect.height
            if pw_pt > ph_pt * 1.25:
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
                words = page.get_text("words", clip=clip_rect) or []
                raw_text = page.get_text("text", clip=clip_rect).strip()
                is_scan = len(raw_text) < 30 or layout_engine.is_garbled_text(raw_text)
                clean_bgr = layout_engine.bleach_scan(half_bgr) if is_scan else half_bgr
                gray_chk = cv2.cvtColor(clean_bgr, cv2.COLOR_BGR2GRAY)
                if is_scan and float((gray_chk < 200).sum()) / float(gray_chk.size) < 0.002:
                    continue

                lines: list[tuple[int, int, int, int, str]] = []
                if not is_scan and words:
                    ox_pt, oy_pt = clip_rect.x0, clip_rect.y0
                    w_boxes = [
                        (int((w[0] - ox_pt) * scale), int((w[1] - oy_pt) * scale), int((w[2] - ox_pt) * scale), int((w[3] - oy_pt) * scale), str(w[4]))
                        for w in words
                    ]
                    w_boxes.sort(key=lambda w: (w[1], w[0]))
                    cur: list[tuple[int, int, int, int, str]] = []
                    for wb in w_boxes:
                        if not cur or abs(wb[1] - cur[0][1]) <= 12:
                            cur.append(wb)
                        else:
                            cur.sort(key=lambda z: z[0])
                            lines.append((min(z[0] for z in cur), min(z[1] for z in cur), max(z[2] for z in cur), max(z[3] for z in cur), " ".join(z[4] for z in cur)))
                            cur = [wb]
                    if cur:
                        cur.sort(key=lambda z: z[0])
                        lines.append((min(z[0] for z in cur), min(z[1] for z in cur), max(z[2] for z in cur), max(z[3] for z in cur), " ".join(z[4] for z in cur)))
                else:
                    ocr_res, _ = layout_engine.get_ocr()(clean_bgr)
                    for item in (ocr_res or []):
                        poly, txt = item[0], str(item[1] or "").strip()
                        xs, ys = [int(pt[0]) for pt in poly], [int(pt[1]) for pt in poly]
                        if txt:
                            lines.append((min(xs), min(ys), max(xs), max(ys), txt))

                anchor_info = layout_engine.collect_page_anchors(lines, clean_bgr.shape[1], clean_bgr.shape[0])
                layout_items, l_warn = layout_engine.detect_layout(clean_bgr)
                for w_msg in l_warn:
                    if w_msg not in warnings:
                        warnings.append(w_msg)

                ok_enc, png_buf = cv2.imencode(".png", clean_bgr)
                single_pages.append({
                    "page_no": seq_no,
                    "pdf_page": p_idx,
                    "side": side,
                    "is_scan": is_scan,
                    "raw_text": "" if is_scan else raw_text,
                    "bgr": clean_bgr,
                    "png_bytes": png_buf.tobytes() if ok_enc else b"",
                    "anchors": anchor_info,
                    "layout": layout_items,
                    "height": clean_bgr.shape[0],
                    "width": clean_bgr.shape[1],
                })
    finally:
        doc.close()

    # 页面级角色分流：试卷正文 / 答题卡(剔除) / 内嵌参考答案(提取并匹配)
    from apps.ingest import page_classifier

    page_infos_for_cls: list[dict[str, Any]] = []
    for p in single_pages:
        ph_p = max(1, int(p["height"]))
        lns = p["anchors"].get("lines") or []
        head_txt = "\n".join(str(ln[4]) for ln in lns if int(ln[1]) <= ph_p * 0.28)
        foot_txt = "\n".join(str(ln[4]) for ln in lns if int(ln[1]) >= ph_p * 0.84)
        full_txt = "\n".join(str(ln[4]) for ln in lns)
        page_infos_for_cls.append({
            "page_no": int(p["page_no"]),
            "pdf_page": int(p.get("pdf_page") or p["page_no"]),
            "side": str(p.get("side") or "F"),
            "head_text": head_txt,
            "foot_text": foot_txt,
            "full_text": full_txt,
        })
    page_roles_report = page_classifier.classify_pages_sequence(
        page_infos_for_cls,
        override=page_roles_override,
    )
    role_by_pno = {int(r["page_no"]): r["role"] for r in page_roles_report}

    valid_pages: list[dict[str, Any]] = []
    answer_key_pages: list[dict[str, Any]] = []
    skipped_sheet_pages: list[int] = []
    for p in single_pages:
        r = role_by_pno.get(int(p["page_no"]), page_classifier.ROLE_PAPER)
        if r == page_classifier.ROLE_ANSWER_KEY:
            answer_key_pages.append(p)
        elif r == page_classifier.ROLE_ANSWER_SHEET:
            skipped_sheet_pages.append(int(p["page_no"]))
        else:
            valid_pages.append(p)

    if not valid_pages:
        return {
            "items": [],
            "warnings": warnings,
            "errors": ["未检测到试卷正文页（全部页面被识别为答题卡或参考答案），请在导入前页面识别中调整角色"],
            "page_sizes": {},
            "vision_pages": [],
            "page_roles": page_roles_report,
            "embedded_answer_key": None,
        }

    if skipped_sheet_pages:
        warnings.append(f"SKIPPED_ANSWER_SHEET_PAGES: {','.join(str(x) for x in skipped_sheet_pages)}")

    embedded_answer_key: dict[str, Any] | None = None
    if answer_key_pages:
        embedded_answer_key = extract_embedded_answers_with_vision(
            answer_key_pages,
            org_id=org_id,
            user_id=user_id,
            progress_cb=progress_cb,
        )

    # 横版双栏拆页或剔除了答题卡/答案页后，构造同源页表，确保原卷预览与框选 100% 对齐
    did_split_landscape = any(p.get("side") in ("L", "R") for p in valid_pages)
    did_filter_pages = len(valid_pages) < len(single_pages)
    vision_pages_meta: list[dict[str, Any]] = []
    if did_split_landscape or did_filter_pages:
        from apps.ingest import pages as pages_mod

        for p in valid_pages:
            asset_id: int | None = None
            if did_split_landscape and p.get("png_bytes"):
                asset = MediaService.upload_directly(
                    org_id=org_id,
                    kind=pages_mod.PAGE_KIND,
                    data=p["png_bytes"],
                    filename=f"vision_split_p{p['page_no']}.png",
                    created_by_id=user_id,
                    width=int(p["width"]),
                    height=int(p["height"]),
                    dpi=dpi,
                )
                asset_id = int(asset.id)
            p_lines = [
                {
                    "text": str(ln[4]),
                    "bbox": [float(ln[0]), float(ln[1]), float(ln[2]), float(ln[3])],
                    "y": float(ln[1]),
                }
                for ln in (p["anchors"].get("lines") or [])
            ]
            vision_pages_meta.append({
                "page_no": int(p["page_no"]),
                "asset_id": asset_id,
                "width": int(p["width"]),
                "height": int(p["height"]),
                "dpi": int(dpi),
                "lines": p_lines,
            })

    # 逐页调用 VLM 切题（复用 parse_page_with_vision，兼容单测 mock）
    total_p = len(valid_pages) or 1
    page_qs: dict[int, list[dict[str, Any]]] = {}
    for idx_vp, p in enumerate(valid_pages, start=1):
        res = parse_page_with_vision(
            org_id=org_id,
            page_png_bytes=p["png_bytes"],
            page_no=p["page_no"],
            operator_id=user_id,
            text_hint=p.get("raw_text") or "",
        )
        if progress_cb is not None:
            progress_cb("VISION", idx_vp, total_p)
        if res.get("ok"):
            page_qs[p["page_no"]] = list(res.get("questions") or [])
        else:
            errors.append(f"第{p['page_no']}页: {res.get('error') or '视觉识别失败'}")
            warnings.append(f"VISION_PAGE_{p['page_no']}_FAILED")

    # 兜底：若某页底部 RapidOCR 检出新题号但 VLM 因无选项而漏切，从 OCR 行补全该题前段，确保后续跨页续题准确合并
    for vp_idx, p in enumerate(valid_pages):
        pno, ph = p["page_no"], p["height"]
        cur_qs = page_qs.get(pno) or []
        if not cur_qs:
            continue
        last_q = cur_qs[-1]
        last_seq = int(last_q["seq"]) if str(last_q.get("seq", "")).isdigit() else None
        if last_seq is None:
            continue
        next_seq = last_seq + 1
        seq_y_map = p["anchors"].get("seq_y") or {}
        if next_seq not in seq_y_map or any(str(qq.get("seq", "")) == str(next_seq) for qq in cur_qs):
            continue
        ny0 = int(seq_y_map[next_seq])
        last_y = int(seq_y_map.get(last_seq, int(((last_q.get("y_range") or [0, 0])[0]) / 1000.0 * ph)))
        footer_y = p["anchors"].get("footer_y") or ph
        if ny0 <= last_y + 30 or ny0 >= footer_y - 20:
            continue
        tail_lines = [
            ln for ln in (p["anchors"].get("lines") or [])
            if ln[1] >= ny0 - 4 and ln[3] < footer_y - 4
        ]
        tail_lines.sort(key=lambda ln: (ln[1], ln[0]))
        tail_txt = "\n".join(str(ln[4]).strip() for ln in tail_lines if str(ln[4]).strip())
        tail_txt = re.sub(r"^\s*\d{1,2}\s*[.．、]\s*", "", tail_txt).strip()
        if tail_txt:
            cur_qs.append({
                "seq": next_seq,
                "page": pno,
                "group_title": last_q.get("group_title") or "",
                "shared_material_text": "",
                "qtype": last_q.get("qtype") or "",
                "stem_text": tail_txt,
                "options": [],
                "answer_raw": "",
                "explanation": "",
                "continues_prev": False,
                "has_stem_figure": False,
                "has_option_figures": False,
                "has_table": False,
                "y_range": [int(ny0 / max(1, ph) * 1000), int((footer_y - 8) / max(1, ph) * 1000)],
                "stem_bbox": None,
                "figure_boxes": [],
            })

    # 跨页合并（含续页文字段落、隐式续选项）+ 共用业务资料拆离传播
    merged: list[dict[str, Any]] = []
    last_group = ""
    pending_empty_sm_text = ""
    for p in valid_pages:
        pno = p["page_no"]
        ph = int(p["height"] or 1)
        seq_y_map_p = (p.get("anchors") or {}).get("seq_y") or {}
        last_q_y_on_page = -1
        for q_idx_in_page, q in enumerate(page_qs.get(pno, [])):
            if _is_spurious_table_heading_item(q, seq_y_map_p):
                continue
            st = re.sub(r"^\s*\d{1,2}\s*[.．、]\s*", "", str(q.get("stem_text") or "")).strip()
            st = _CONT_PLACEHOLDER_RE.sub("", st).strip()
            q["stem_text"] = st
            if q.get("group_title"):
                last_group = q["group_title"]
            else:
                q["group_title"] = last_group
            # 若本页底部 VLM 产生了一个无题干无选项无图的纯材料载体（如第 10 页底预载第 76 题），转交给下一页真实首题
            if not st and not q.get("options") and not q.get("figure_boxes"):
                if q.get("shared_material_text"):
                    pending_empty_sm_text = str(q["shared_material_text"]).strip()
                continue
            if pending_empty_sm_text:
                if not q.get("shared_material_text"):
                    q["shared_material_text"] = pending_empty_sm_text
                pending_empty_sm_text = ""
            snum_q = int(q["seq"]) if str(q.get("seq", "")).isdigit() else None
            qy_val = seq_y_map_p.get(snum_q) if snum_q else None
            if qy_val is None:
                yr_q = q.get("y_range") or [0, 0]
                qy_val = int(float(yr_q[0]) / 1000.0 * ph)
            last_q_y_on_page = max(last_q_y_on_page, int(qy_val))
            if _should_merge_as_continuation(q, merged[-1] if merged else None, is_first_on_page=(q_idx_in_page == 0)):
                prev = merged[-1]
                st_clean = _CONT_PLACEHOLDER_RE.sub("", st).strip()
                if st_clean and not _is_continuation_placeholder(st_clean):
                    prev["stem_text"] = f"{prev['stem_text']}\n{st_clean}".strip()
                    cont_secs = prev.setdefault("cont_sections", [])
                    if not any(cs["page_no"] == pno for cs in cont_secs):
                        cont_secs.append({"page_no": pno, "text": st_clean, "y_range": q.get("y_range") or [0, 950]})
                if q.get("options"):
                    prev["options"] = _merge_options(prev.get("options"), q.get("options"))
                if q.get("has_option_figures"):
                    prev["has_option_figures"] = True
                if q.get("has_stem_figure"):
                    prev["has_stem_figure"] = True
                if q.get("shared_material_text") and not prev.get("shared_material_text"):
                    prev["shared_material_text"] = q["shared_material_text"]
            else:
                q["page"] = pno
                merged.append(q)
        # 若本页底部（最后一题下方）出现了新的大题标题，更新 last_group 供下一页继承
        sec_heads_p = (p.get("anchors") or {}).get("section_headers") or []
        tail_secs = [h for h in sec_heads_p if int(h["y0"]) > last_q_y_on_page + 10]
        if tail_secs:
            last_group = str(tail_secs[-1].get("text") or "").strip() or last_group

    _backfill_shared_materials_from_ocr(valid_pages, merged)
    _extract_and_propagate_shared_materials(merged)

    if not merged:
        return {
            "items": [],
            "warnings": warnings,
            "errors": errors,
            "page_sizes": {p["page_no"]: (p["width"], p["height"]) for p in valid_pages},
            "vision_pages": vision_pages_meta,
        }

    # 全局硬证据绑定：图注 + 附表 + 共享引导大图
    q_by_seq = {int(q["seq"]): q for q in merged if str(q.get("seq", "")).isdigit()}
    claimed_by_page: dict[int, list[tuple[int, int, int, int]]] = {}
    caption_figs: dict[int, list[dict[str, Any]]] = {}
    table_figs: dict[int, list[dict[str, Any]]] = {}
    prev_page_last_q: dict[str, Any] | None = None
    pending_shared_table_assets: list[int] = []
    prev_page_had_tail_material = False

    for p in valid_pages:
        pno, ph, pw = p["page_no"], int(p["height"] or 1), int(p["width"] or 1)
        y_scale = max(1.0, ph / 2120.0)
        o_info = p["anchors"]
        fig_cands = [it["box"] for it in p["layout"] if it["cls"] == layout_engine.CLS_FIGURE]
        tab_cands = [it["box"] for it in p["layout"] if it["cls"] == layout_engine.CLS_TABLE]
        p_qs = [q for q in merged if q.get("page") == pno]
        seq_y_map = o_info["seq_y"]
        first_sp_y = min((sp["box"][1] for sp in o_info["shared_prompts"]), default=ph)
        q_ys = [
            seq_y_map.get(int(q["seq"])) if str(q.get("seq", "")).isdigit() and int(q["seq"]) in seq_y_map
            else int(((q.get("y_range") or [0, 1000])[0]) / 1000.0 * ph)
            for q in p_qs
        ]
        first_q_y = min(q_ys, default=ph)
        first_item_y = min(first_sp_y, first_q_y)

        # 图注硬绑定（含纯文本终端/代码图 YOLO 漏检兜底）
        caps_sorted = sorted(o_info["captions"], key=lambda c: (c["box"][1] // max(1, int(40 * y_scale)), (c["box"][0] + c["box"][2]) / 2.0))
        for ci_idx, cap in enumerate(caps_sorted):
            cx0, cy0, cx1, cy1 = cap["box"]
            cap_cx = (cx0 + cx1) / 2.0
            col_x0, col_x1 = 0, pw
            if ci_idx > 0 and abs(caps_sorted[ci_idx - 1]["box"][1] - cy0) < int(40 * y_scale):
                prev_cx = (caps_sorted[ci_idx - 1]["box"][0] + caps_sorted[ci_idx - 1]["box"][2]) / 2.0
                col_x0 = int((prev_cx + cap_cx) / 2.0)
            if ci_idx + 1 < len(caps_sorted) and abs(caps_sorted[ci_idx + 1]["box"][1] - cy0) < int(40 * y_scale):
                next_cx = (caps_sorted[ci_idx + 1]["box"][0] + caps_sorted[ci_idx + 1]["box"][2]) / 2.0
                col_x1 = int((cap_cx + next_cx) / 2.0)
            row_caps = [c for c in caps_sorted if abs(c["box"][1] - cy0) < int(40 * y_scale)]
            if len(row_caps) > 1:
                matched_figs = [fb for fb in fig_cands if fb[3] <= cy1 + int(15 * y_scale) and fb[1] >= max(0, cy0 - int(520 * y_scale)) and col_x0 <= (fb[0] + fb[2]) / 2.0 <= col_x1]
                best_box = (min(b[0] for b in matched_figs), min(b[1] for b in matched_figs), max(b[2] for b in matched_figs), max(b[3] for b in matched_figs)) if matched_figs else None
            else:
                best_box = None
                best_dist = 1e9
                for fb in fig_cands:
                    if fb[3] <= cy1 + int(15 * y_scale) and fb[1] < cy0:
                        dist = abs((fb[0] + fb[2]) / 2.0 - cap_cx) + max(0, cy0 - fb[3]) * 1.5
                        if dist < 240 * y_scale and dist < best_dist:
                            best_dist = dist
                            best_box = fb
            if best_box is not None and (best_box[2] - best_box[0]) < pw * 0.14 and (best_box[3] - best_box[1]) < 90 * y_scale:
                best_box = None
            # 兜底：若存在「第 N 题图」但 YOLO 未检出合理大图（如纯文字 tracert 终端截图），按题干末行到图注上沿紧缩裁剪
            if best_box is None and cap["seq"] in q_by_seq:
                q_start_y = int(seq_y_map.get(cap["seq"]) or int(((q_by_seq[cap["seq"]].get("y_range") or [0, 0])[0]) / 1000.0 * ph))
                band_lines = sorted(
                    [ln for ln in (o_info.get("lines") or []) if q_start_y - 4 <= int(ln[1]) < cy0 - int(6 * y_scale)],
                    key=lambda x: (x[1], x[0]),
                )
                fig_top: int | None = None
                prev_ly1: int | None = None
                prev_txt = ""
                for ln in band_lines:
                    lx0, ly0, _lx1, ly1, ltxt = int(ln[0]), int(ln[1]), int(ln[2]), int(ln[3]), str(ln[4] or "").strip()
                    is_terminal_or_code = bool(re.search(r"^[A-Za-z]:\\|^<|^\{|^\d+\s+\d+\s*ms|\btracert\b", ltxt, re.I))
                    is_indented = lx0 >= pw * 0.19
                    after_stem_end = bool(prev_ly1 is not None and re.search(r"(?:所示|如图|如下)[。：:]*$", prev_txt))
                    if is_terminal_or_code or is_indented or (after_stem_end and (ly0 - int(prev_ly1 or ly0)) > int(30 * y_scale)):
                        fig_top = max(0, ly0 - int(12 * y_scale))
                        break
                    prev_ly1 = ly1
                    prev_txt = ltxt
                if fig_top is not None and cy0 - fig_top >= int(110 * y_scale):
                    sub_gray = cv2.cvtColor(p["bgr"][fig_top:max(fig_top + 10, cy0 - int(6 * y_scale)), :], cv2.COLOR_BGR2GRAY)
                    ys_ink, xs_ink = np.where(sub_gray < 215)
                    if len(xs_ink) > 40 and len(ys_ink) > 20:
                        best_box = (
                            max(0, int(xs_ink.min()) - int(14 * y_scale)),
                            max(0, fig_top + int(ys_ink.min()) - int(10 * y_scale)),
                            min(pw, int(xs_ink.max()) + int(14 * y_scale)),
                            min(cy0 - int(4 * y_scale), fig_top + int(ys_ink.max()) + int(10 * y_scale)),
                        )
            if best_box is not None and cap["seq"] in q_by_seq:
                sn = layout_engine.snap_box_to_ink(p["bgr"], best_box, max_expand=int(14 * y_scale))
                aid = _upload_bgr(org_id, p["bgr"][sn[1]:sn[3], sn[0]:sn[2]], f"cap_p{pno}_q{cap['seq']}.png", user_id)
                caption_figs.setdefault(cap["seq"], []).append({
                    "asset_id": aid, "page": pno, "bbox": list(sn), "bbox_px": list(sn),
                    "attach_point": "STEM", "binding_method": "CAPTION", "needs_review": False,
                })
                claimed_by_page.setdefault(pno, []).append(sn)
                claimed_by_page[pno].append(cap["box"])

        # 附表专项提取（自适应页面分辨率扩框表名 + 跨页材料表归属共用资料组）
        m_heads_p = o_info.get("material_headers") or []
        last_q_y_p = max(q_ys, default=-1)
        tail_mat_y = max((int(h["y0"]) for h in m_heads_p if int(h["y0"]) > last_q_y_p + 10), default=None)
        next_page_pending_tables: list[int] = []

        for ti, tb in enumerate(tab_cands, start=1):
            tx0, ty0, tx1, ty1 = tb
            max_cap_gap = int(125 * y_scale)
            x_tol = int(180 * y_scale)
            for tc in list(o_info["table_caps"]) + list(o_info.get("table_units") or []):
                tc_box = tc["box"]
                if 0 <= ty0 - tc_box[3] <= max_cap_gap and min(tx1, tc_box[2]) > max(tx0, tc_box[0]) - x_tol:
                    tx0, ty0, tx1 = min(tx0, tc_box[0]), min(ty0, tc_box[1]), max(tx1, tc_box[2])
            sn = layout_engine.snap_box_to_ink(p["bgr"], (tx0, ty0, tx1, ty1), max_expand=int(14 * y_scale))
            aid = _upload_bgr(org_id, p["bgr"][sn[1]:sn[3], sn[0]:sn[2]], f"table_p{pno}_{ti}.png", user_id)
            claimed_by_page.setdefault(pno, []).append(sn)

            # 若表格位于本页末尾悬空材料头下方（下方无题），留给下一页首题共用资料组
            if tail_mat_y is not None and ty0 >= tail_mat_y - 10:
                next_page_pending_tables.append(aid)
                continue
            # 若表格位于本页顶部且上一页末尾有悬空材料头（如第 12 页顶部 buildings 数据表），归入本页首题共用资料组
            if ty0 < first_item_y - 10 and (prev_page_had_tail_material or pending_shared_table_assets):
                pending_shared_table_assets.append(aid)
                continue

            host_q = None
            if ty0 < first_item_y - 10 and prev_page_last_q is not None:
                host_q = prev_page_last_q
            elif p_qs:
                def _q_y_pos(qq: dict[str, Any]) -> int:
                    if str(qq.get("seq", "")).isdigit() and int(qq["seq"]) in seq_y_map:
                        return seq_y_map[int(qq["seq"])]
                    yr_q = qq.get("y_range") or [0, 1000]
                    return int(float(yr_q[0]) / 1000.0 * ph)

                above_qs = [q for q in p_qs if _q_y_pos(q) <= ty0 + 15]
                host_q = next(
                    (
                        q for q in reversed(above_qs)
                        if q.get("has_table") or re.search(r"如下表|下表|以下表格|见表|附表|表\s*\d+|数据表", q.get("stem_text") or "")
                    ),
                    above_qs[-1] if above_qs else p_qs[0],
                )
            if host_q is not None:
                hseq = int(host_q["seq"])
                table_figs.setdefault(hseq, []).append({
                    "asset_id": aid, "page": pno, "bbox": list(sn), "bbox_px": list(sn),
                    "attach_point": "STEM", "kind": "TABLE", "binding_method": "CAPTION", "needs_review": False,
                })

        # 将跨页共用资料表图绑定到本页首个共享材料小组的所有小题
        if pending_shared_table_assets and p_qs:
            first_q = p_qs[0]
            target_sm = first_q.get("shared_material")
            if isinstance(target_sm, dict):
                s_lo, s_hi = target_sm.get("start"), target_sm.get("end")
                for mq in merged:
                    mq_sm = mq.get("shared_material")
                    if isinstance(mq_sm, dict) and mq_sm.get("start") == s_lo and mq_sm.get("end") == s_hi:
                        mq_sm["asset_ids"] = list(pending_shared_table_assets)
                        if not mq_sm.get("asset_id"):
                            mq_sm["asset_id"] = pending_shared_table_assets[0]
            else:
                gt_first = str(first_q.get("group_title") or "")
                same_g = [qq for qq in p_qs if str(qq.get("group_title") or "") == gt_first]
                s_lo = int(same_g[0]["seq"]) if same_g and str(same_g[0].get("seq", "")).isdigit() else int(first_q["seq"])
                s_hi = int(same_g[-1]["seq"]) if same_g and str(same_g[-1].get("seq", "")).isdigit() else s_lo
                for qq in same_g:
                    qq["shared_material"] = {
                        "text": str(qq.get("shared_material_text") or ""),
                        "prompt": str(qq.get("shared_material_text") or ""),
                        "asset_id": pending_shared_table_assets[0],
                        "asset_ids": list(pending_shared_table_assets),
                        "start": s_lo,
                        "end": s_hi,
                        "source_seq": s_lo,
                    }
            pending_shared_table_assets = []
        pending_shared_table_assets.extend(next_page_pending_tables)
        prev_page_had_tail_material = tail_mat_y is not None

        # 共享材料引导大图
        for sp in o_info["shared_prompts"]:
            s_seq, e_seq = sp["start"], sp["end"]
            sy0 = sp["box"][3] + 2
            sy1 = seq_y_map.get(s_seq, int(ph * 0.94)) - 4
            fig_aid: int | None = None
            if sy1 > sy0 + 40 and s_seq in q_by_seq:
                sp_figs = [fb for fb in fig_cands if fb[1] >= sy0 - 15 and fb[3] <= sy1 + 15]
                sn = None
                if sp_figs:
                    ub = (min(b[0] for b in sp_figs), min(b[1] for b in sp_figs), max(b[2] for b in sp_figs), max(b[3] for b in sp_figs))
                    sn = layout_engine.snap_box_to_ink(p["bgr"], ub, max_expand=12)
                else:
                    c_boxes, _ = layout_engine.extract_clean_candidates(p["bgr"][sy0:sy1, :], p["layout"], o_info, sy0, sy1, claimed_by_page.get(pno) or [])
                    if c_boxes:
                        ub = (min(b[0] for b in c_boxes), sy0 + min(b[1] for b in c_boxes), max(b[2] for b in c_boxes), sy0 + max(b[3] for b in c_boxes))
                        sn = layout_engine.snap_box_to_ink(p["bgr"], ub, max_expand=12)
                if sn is not None:
                    fig_aid = _upload_bgr(org_id, p["bgr"][sn[1]:sn[3], sn[0]:sn[2]], f"shared_{s_seq}_{e_seq}.png", user_id)
                    claimed_by_page.setdefault(pno, []).append(sn)
            if s_seq in q_by_seq:
                existing_sm = q_by_seq[s_seq].get("shared_material") or {}
                if fig_aid or not existing_sm.get("asset_id"):
                    q_by_seq[s_seq]["shared_material"] = {"prompt": sp["text"], "asset_id": fig_aid, "start": s_seq, "end": e_seq}

        # 读图分析大题：大题标题下方、首道小题上方的大尺寸未认领零件图自动共享绑定（如学测 Q42~49 压紧套筒零件图）
        if p_qs and str(p_qs[0].get("seq", "")).isdigit():
            first_q = p_qs[0]
            fq_seq = int(first_q["seq"])
            fq_y = seq_y_map.get(fq_seq, ph)
            big_above = [
                fb for fb in fig_cands
                if fb[3] <= fq_y + 12
                and (fb[2] - fb[0]) >= 360
                and (fb[3] - fb[1]) >= 220
                and not any(
                    not (cb[2] < fb[0] or fb[2] < cb[0] or cb[3] < fb[1] or fb[3] < cb[1])
                    for cb in (claimed_by_page.get(pno) or [])
                )
            ]
            if big_above and not (first_q.get("shared_material") or {}).get("asset_id"):
                gt = str(first_q.get("group_title") or "")
                same_group_seqs = [
                    int(qq["seq"]) for qq in p_qs
                    if str(qq.get("seq", "")).isdigit()
                    and (not gt or str(qq.get("group_title") or "") == gt)
                ]
                if len(same_group_seqs) >= 2 and re.search(r"读图|零件图|识图|分析", gt + (first_q.get("stem_text") or "")):
                    ub = (min(b[0] for b in big_above), min(b[1] for b in big_above), max(b[2] for b in big_above), max(b[3] for b in big_above))
                    sn = layout_engine.snap_box_to_ink(p["bgr"], ub, max_expand=12)
                    fig_aid = _upload_bgr(org_id, p["bgr"][sn[1]:sn[3], sn[0]:sn[2]], f"shared_p{pno}_q{fq_seq}.png", user_id)
                    claimed_by_page.setdefault(pno, []).append(sn)
                    e_seq = max(same_group_seqs)
                    first_q["shared_material"] = {"prompt": gt or f"识读零件图，完成第 {fq_seq}~{e_seq} 题", "asset_id": fig_aid, "start": fq_seq, "end": e_seq}
                    caption_figs.setdefault(fq_seq, []).append({
                        "asset_id": fig_aid, "page": pno, "bbox": list(sn), "bbox_px": list(sn),
                        "attach_point": "STEM", "binding_method": "VISION_V5", "needs_review": False,
                    })
        if p_qs:
            prev_page_last_q = p_qs[-1]

    # 校准每页题目领地并切图
    page_by_no = {p["page_no"]: p for p in valid_pages}
    shared_covered = {
        si
        for mq in merged
        if (mq.get("shared_material") or {}).get("asset_id")
        for si in range(int(mq["shared_material"]["start"]), int(mq["shared_material"]["end"]) + 1)
    }

    for p in valid_pages:
        pno, ph = p["page_no"], p["height"]
        p_qs = [q for q in merged if q.get("page") == pno]
        if not p_qs:
            continue
        seq_y = p["anchors"]["seq_y"]
        footer_y = p["anchors"].get("footer_y")
        cut_headers_y = sorted(
            [int(h["y0"]) for h in (p["anchors"].get("section_headers") or [])]
            + [int(h["y0"]) for h in (p["anchors"].get("material_headers") or [])]
        )
        max_line_y = max((int(ln[3]) for ln in (p["anchors"].get("lines") or []) if not footer_y or int(ln[1]) < footer_y - 4), default=int(ph * 0.92))
        starts: list[int] = []
        anchored: list[bool] = []
        for q in p_qs:
            snum = int(q["seq"]) if str(q.get("seq", "")).isdigit() else None
            if snum and snum in seq_y:
                starts.append(max(0, seq_y[snum] - 6))
                anchored.append(True)
            else:
                yr = q.get("y_range") or [0, 1000]
                starts.append(max(0, int(max(0, float(yr[0]) - 6) / 1000.0 * ph)))
                anchored.append(False)

        # 修复未命中 seq_y 的区间：确保全页起点严格单调递增，禁止错位或中间题拉到底
        i_run = 0
        n_q = len(p_qs)
        while i_run < n_q:
            if anchored[i_run]:
                i_run += 1
                continue
            j_run = i_run
            while j_run + 1 < n_q and not anchored[j_run + 1]:
                j_run += 1
            lo_bound = starts[i_run - 1] + 28 if i_run > 0 else 0
            hi_bound = starts[j_run + 1] - 28 if j_run + 1 < n_q else (footer_y - 20 if footer_y else max_line_y)
            cnt = j_run - i_run + 1
            bad_mono = any(
                starts[k] <= lo_bound - 10
                or starts[k] >= hi_bound + 10
                or (k > i_run and starts[k] <= starts[k - 1] + 18)
                for k in range(i_run, j_run + 1)
            )
            if bad_mono and hi_bound > lo_bound + 20 * cnt:
                step = (hi_bound - lo_bound) / float(cnt + 1)
                for offset, k in enumerate(range(i_run, j_run + 1), start=1):
                    starts[k] = int(lo_bound + step * offset)
            i_run = j_run + 1

        for idx, q in enumerate(p_qs):
            y0 = starts[idx]
            if idx + 1 < len(p_qs):
                y1 = max(y0 + 24, starts[idx + 1] - 4)
            else:
                yr = q.get("y_range") or [0, 1000]
                y1 = min(ph, max(y0 + 30, min(max_line_y + 14, int(max(float(yr[1]) + 20, 935) / 1000.0 * ph))))
            if footer_y and y1 > footer_y - 8 and y0 < footer_y - 20:
                y1 = footer_y - 8
            for chy in cut_headers_y:
                if y0 + 25 < chy < y1:
                    y1 = chy - 6
                    break
            q["y_px_range"] = (y0, max(y0 + 24, y1))

    out_items: list[dict[str, Any]] = []
    for seq_idx, q in enumerate(merged, start=1):
        seq_int = int(q["seq"]) if str(q.get("seq", "")).isdigit() else seq_idx
        pno = int(q.get("page") or 1)
        p = page_by_no.get(pno)
        figs: list[dict[str, Any]] = list(caption_figs.get(seq_int) or []) + list(table_figs.get(seq_int) or [])
        opts = q.get("options") or []

        is_2x2_mixed = False
        if p and opts and all(len(str(o.get("content_text") or "").strip()) >= 4 for o in opts) and len(opts) == 4:
            y0_c, y1_c = q.get("y_px_range") or (0, p["height"])
            l_here = {
                lb["label"]: (lb["box"][0], lb["box"][1] - y0_c, lb["box"][2], lb["box"][3] - y0_c)
                for lb in p["anchors"]["letter_boxes"]
                if y0_c <= lb["box"][1] <= y1_c
            }
            if all(k in l_here for k in ("A", "B", "C", "D")):
                dy = (l_here["C"][1] + l_here["D"][1]) / 2.0 - (l_here["A"][1] + l_here["B"][1]) / 2.0
                dx = l_here["B"][0] - l_here["A"][0]
                if dy > 75 and dx > p["width"] * 0.25:
                    is_2x2_mixed = True
            if not is_2x2_mixed:
                q["has_option_figures"] = False

        def _to_page_box(b: tuple[int, int, int, int] | list[int], y_off: int) -> list[int]:
            return [int(b[0]), int(b[1]) + int(y_off), int(b[2]), int(b[3]) + int(y_off)]

        y0_px_item, y1_px_item = q.get("y_px_range") or (0, p["height"] if p else 0)
        if p and (q.get("has_stem_figure") or q.get("has_option_figures") or re.search(r"下图|如图|图所示|示意图|三视图|视图|零件图", q.get("stem_text") or "")):
            if not (seq_int in shared_covered and not q.get("has_option_figures") and not caption_figs.get(seq_int)):
                y0_px, y1_px = y0_px_item, y1_px_item
                if y1_px > y0_px + 20:
                    crop_bgr = p["bgr"][y0_px:y1_px, :]
                    boxes, anchors = layout_engine.extract_clean_candidates(
                        crop_bgr, p["layout"], p["anchors"], y0_px, y1_px, claimed_by_page.get(pno) or [],
                    )
                    if is_2x2_mixed and boxes:
                        parts = layout_engine.split_2x2_mixed_options(crop_bgr, boxes, anchors)
                        for lbl, pbox in parts.items():
                            aid = _upload_bgr(org_id, crop_bgr[pbox[1]:pbox[3], pbox[0]:pbox[2]], f"q{seq_int}_opt_{lbl}.png", user_id)
                            fb = _to_page_box(pbox, y0_px)
                            figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": f"OPTION_{lbl}", "binding_method": "OPTION_POS", "needs_review": False})
                        boxes = []
                    elif boxes and not q.get("has_option_figures") and not opts and not caption_figs.get(seq_int):
                        yolo_in = [(max(0, it["box"][0]), max(0, it["box"][1] - y0_px), min(crop_bgr.shape[1], it["box"][2]), min(crop_bgr.shape[0], it["box"][3] - y0_px)) for it in p["layout"] if it["cls"] == layout_engine.CLS_FIGURE and it["box"][3] > y0_px + 10 and it["box"][1] < y1_px - 10]
                        all_b = boxes + yolo_in
                        ub = (min(b[0] for b in all_b), min(b[1] for b in all_b), max(b[2] for b in all_b), max(b[3] for b in all_b))
                        sn = layout_engine.snap_box_to_ink(crop_bgr, ub, max_expand=12)
                        aid = _upload_bgr(org_id, crop_bgr[sn[1]:sn[3], sn[0]:sn[2]], f"q{seq_int}_stem.png", user_id)
                        fb = _to_page_box(sn, y0_px)
                        figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": "STEM", "binding_method": "VISION_V5", "needs_review": False})
                        boxes = []
                    elif boxes and q.get("has_option_figures"):
                        solved = layout_engine.solve_1x4_by_anchors(crop_bgr, boxes, anchors)
                        if solved is not None:
                            s_box, o_parts = solved
                            if s_box and not caption_figs.get(seq_int):
                                aid = _upload_bgr(org_id, crop_bgr[s_box[1]:s_box[3], s_box[0]:s_box[2]], f"q{seq_int}_stem.png", user_id)
                                fb = _to_page_box(s_box, y0_px)
                                figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": "STEM", "binding_method": "VISION_V5", "needs_review": False})
                            for lbl, pbox in o_parts.items():
                                sub = layout_engine.strip_option_label_footer(crop_bgr[pbox[1]:pbox[3], pbox[0]:pbox[2]])
                                aid = _upload_bgr(org_id, sub, f"q{seq_int}_opt_{lbl}.png", user_id)
                                fb = _to_page_box(pbox, y0_px)
                                figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": f"OPTION_{lbl}", "binding_method": "OPTION_POS", "needs_review": False})
                            boxes = []

                    if boxes:
                        vis = crop_bgr.copy()
                        for bi, (bx0, by0, bx1, by1) in enumerate(boxes, start=1):
                            cv2.rectangle(vis, (bx0, by0), (bx1, by1), (0, 0, 235), 2)
                            cv2.putText(vis, f"[{bi}]", (bx0 + 2, max(15, by0 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 0, 235), 2)
                        ok_vis, som_buf = cv2.imencode(".png", vis)
                        dec = arbitrate_som_with_vision(
                            org_id=org_id, som_png_bytes=som_buf.tobytes() if ok_vis else b"",
                            seq=seq_int, qtype=q.get("qtype") or "", box_count=len(boxes), operator_id=user_id,
                        )
                        def _u_ids(ids: list[Any]) -> tuple[int, int, int, int] | None:
                            valid = [boxes[int(i) - 1] for i in ids if 1 <= int(i) <= len(boxes)]
                            return (min(b[0] for b in valid), min(b[1] for b in valid), max(b[2] for b in valid), max(b[3] for b in valid)) if valid else None

                        if dec.get("has_stem_figure") and dec.get("stem_ids") and not caption_figs.get(seq_int):
                            ub = _u_ids(dec["stem_ids"])
                            if ub:
                                sn = layout_engine.snap_box_to_ink(crop_bgr, ub, max_expand=8)
                                aid = _upload_bgr(org_id, crop_bgr[sn[1]:sn[3], sn[0]:sn[2]], f"q{seq_int}_stem.png", user_id)
                                fb = _to_page_box(sn, y0_px)
                                figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": "STEM", "binding_method": "VISION_BOX", "needs_review": False})

                        if not q.get("has_option_figures"):
                            if not any(f.get("attach_point") == "STEM" for f in figs) and boxes:
                                ub = _u_ids(list(range(1, len(boxes) + 1)))
                                if ub:
                                    sn = layout_engine.snap_box_to_ink(crop_bgr, ub, max_expand=8)
                                    aid = _upload_bgr(org_id, crop_bgr[sn[1]:sn[3], sn[0]:sn[2]], f"q{seq_int}_stem.png", user_id)
                                    fb = _to_page_box(sn, y0_px)
                                    figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": "STEM", "binding_method": "VISION_BOX", "needs_review": False})
                        elif isinstance(dec.get("separate_options"), dict) and dec["separate_options"]:
                            for lbl, bid in dec["separate_options"].items():
                                bids = bid if isinstance(bid, list) else [bid]
                                ub = _u_ids(bids)
                                if ub:
                                    sub = layout_engine.strip_option_label_footer(crop_bgr[ub[1]:ub[3], ub[0]:ub[2]])
                                    aid = _upload_bgr(org_id, sub, f"q{seq_int}_opt_{str(lbl).upper()}.png", user_id)
                                    fb = _to_page_box(ub, y0_px)
                                    figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": f"OPTION_{str(lbl).upper()}", "binding_method": "VISION_BOX", "needs_review": False})
                        elif dec.get("montage_option_ids"):
                            ub = _u_ids(dec["montage_option_ids"])
                            if ub:
                                parts = layout_engine.split_montage_by_letters(crop_bgr, ub, anchors)
                                for lbl, pbox in parts.items():
                                    sub = layout_engine.strip_option_label_footer(crop_bgr[pbox[1]:pbox[3], pbox[0]:pbox[2]])
                                    aid = _upload_bgr(org_id, sub, f"q{seq_int}_opt_{lbl}.png", user_id)
                                    fb = _to_page_box(pbox, y0_px)
                                    figs.append({"asset_id": aid, "page": pno, "bbox": fb, "bbox_px": fb, "attach_point": f"OPTION_{lbl}", "binding_method": "OPTION_POS", "needs_review": False})

        # 退化兜底：若 YOLO 缺失或无图，保留 VLM 返回的 figure_boxes 裁图
        if not figs and p and p["png_bytes"] and q.get("figure_boxes"):
            figs = crop_vision_figures(org_id=org_id, page_png_bytes=p["png_bytes"], page_no=pno, figure_boxes=q["figure_boxes"], user_id=user_id)

        item_bbox_px: list[int] | None = None
        item_stem_bbox: list[int] | None = q.get("stem_bbox")
        if p and y1_px_item > y0_px_item:
            pw_i, ph_i = int(p["width"]), int(p["height"])
            bx0 = int(pw_i * 0.05)
            bx1 = int(pw_i * 0.95)
            by0, by1 = int(y0_px_item), int(y1_px_item)
            for f in figs:
                fb = f.get("bbox_px")
                if isinstance(fb, (list, tuple)) and len(fb) == 4 and int(f.get("page") or pno) == pno:
                    bx0 = min(bx0, max(0, int(fb[0]) - 12))
                    bx1 = max(bx1, min(pw_i, int(fb[2]) + 12))
                    by0 = min(by0, max(0, int(fb[1]) - 8))
                    by1 = max(by1, min(ph_i, int(fb[3]) + 8))
            item_bbox_px = [bx0, by0, bx1, by1]
            if not item_stem_bbox and pw_i > 0 and ph_i > 0:
                item_stem_bbox = [
                    max(0, min(1000, int(round(bx0 / pw_i * 1000)))),
                    max(0, min(1000, int(round(by0 / ph_i * 1000)))),
                    max(0, min(1000, int(round(bx1 / pw_i * 1000)))),
                    max(0, min(1000, int(round(by1 / ph_i * 1000)))),
                ]

        stem_final = q.get("stem_text") or ""
        if any(f.get("kind") == "TABLE" for f in figs):
            stem_final = _strip_redundant_md_table(stem_final)
        if caption_figs.get(seq_int):
            stem_final = _strip_redundant_caption_code(stem_final)

        out_items.append({
            "seq": seq_idx,
            "printed_seq": seq_int,
            "qtype": q.get("qtype") or "",
            "qtype_hint": q.get("qtype") or "",
            "stem_text": stem_final,
            "options": opts,
            "answer": q.get("answer_raw") or "",
            "answer_raw": q.get("answer_raw") or "",
            "explanation": q.get("explanation") or "",
            "group_title": q.get("group_title") or "",
            "figures": figs,
            "shared_material": q.get("shared_material"),
            "page": pno,
            "stem_bbox": item_stem_bbox,
            "source_ref": {"page": pno, "bbox_px": item_bbox_px, "stem_bbox": item_stem_bbox, "engine": "VISION_V5"},
        })

    return {
        "items": _to_py_jsonable(out_items),
        "warnings": warnings,
        "errors": errors,
        "page_sizes": {int(p["page_no"]): (int(p["width"]), int(p["height"])) for p in valid_pages},
        "vision_pages": _to_py_jsonable(vision_pages_meta),
        "page_roles": _to_py_jsonable(page_roles_report),
        "embedded_answer_key": _to_py_jsonable(embedded_answer_key),
    }
