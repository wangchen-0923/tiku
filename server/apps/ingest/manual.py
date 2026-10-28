"""框选切题的识别层（P0-3）：把「老师画的一个框」变成「字段值」。

★★ 这个模块只做三件事，**不产生第二套解析**：

  1. `snap_rect()` —— 把框吸附到行 bbox（否则手抖 2px 就带进下一行）
  2. `lines_in()` —— 框住了哪几行（纵向看行中心、横向看重叠率）
  3. `recognize()` —— 按字段类型把行变成值（题号/选项/答案/分值）

  之后一律交给 `pipeline.normalize_item()` 与既有的 `patterns`：
  选项拆分用 `_resplit_options`、题号用 `match_question_number`、
  选项行用 `match_option`。**框选不发明新的解析规则** ——
  一旦发明，同一条题干走「自动切题」和「框选」会得到两个结果，
  而老师在两个页面上各看到一次，谁也说不清哪个对。

★ 坐标：入参与返回**一律图 px**（200dpi）。PDF 点在这之前就换算过了
  （`pages.lines_per_page`），本模块不认点。
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Sequence

from apps.ingest.patterns import (
    match_answer,
    match_explanation,
    match_option,
    match_question_number,
)

#: 支持逐项框选的字段。`OPTION_x` 由前端按题型模板生成（A~H）。
FIELD_ITEM = "ITEM"
FIELD_STEM = "STEM"
FIELD_OPTIONS = "OPTIONS"
FIELD_ANSWER = "ANSWER"
FIELD_ANALYSIS = "ANALYSIS"
FIELD_SCORE = "SCORE"

#: 横向重叠率门槛。低于它说明框只蹭到了这一行的边，不该算选中。
MIN_X_OVERLAP = 0.35

#: 双栏检测：一行内两段字的间隙超过「页宽的 8%」且总跨度 > 页宽 45%，
#: 基本可以断定是左右两栏被当成一行拼起来了。
TWO_COLUMN_GAP_RATIO = 0.08
TWO_COLUMN_SPAN_RATIO = 0.45

_SCORE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*分")

#: 小数开头：`12.5mm` / `1.5 倍`。★ 题号正则认不出这个 ——
#: `^(\d{1,2})[.、]` 会把 `12.5mm` 匹配成「题号 12，题干 5mm…」。
#: 而机械卷里尺寸、公差、倍数全是这种写法，剥错了等于把数字从题干里挖走。
_DECIMAL_HEAD_RE = re.compile(r"^\s*[(（]?\s*\d{1,2}\s*[.、．]\s*\d")


def _rect_of(line: dict[str, Any]) -> tuple[float, float, float, float]:
    bbox = line.get("bbox") or [0, 0, 0, 0]
    return (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))


def lines_in(
    lines: Sequence[dict[str, Any]],
    rect: Iterable[float],
    *,
    min_overlap: float = MIN_X_OVERLAP,
) -> list[dict[str, Any]]:
    """框选中了哪几行，按阅读顺序（y 再 x）返回。

    判据（和 10-25 方案一致，两处都不能省）：
      · **行中心纵向落在框内** —— 用行中心而不是"有交集就算"，
        否则框的上边缘蹭到上一行的底部两个字，上一行就被带进来了；
      · **横向重叠率 ≥ 0.35** —— 双栏排版时框左栏，右栏的行横向不重叠，
        靠这一条排除。
    """
    rx0, ry0, rx1, ry1 = [float(v) for v in rect]
    if rx0 > rx1:
        rx0, rx1 = rx1, rx0
    if ry0 > ry1:
        ry0, ry1 = ry1, ry0

    out: list[dict[str, Any]] = []
    for line in lines:
        x0, y0, x1, y1 = _rect_of(line)
        cy = (y0 + y1) / 2
        if not (ry0 <= cy <= ry1):
            continue
        overlap = min(x1, rx1) - max(x0, rx0)
        if overlap <= 0:
            continue
        if overlap / max(1.0, x1 - x0) < min_overlap:
            continue
        out.append(line)
    out.sort(key=lambda ln: (_rect_of(ln)[1], _rect_of(ln)[0]))
    return out


def snap_rect(
    lines: Sequence[dict[str, Any]], rect: Iterable[float]
) -> list[float]:
    """把框吸附成「选中行的并集」。

    ★ 返回的是**行 bbox 的并集**，不是原框：前端拿它重画框，
      老师会看到框自动贴齐到字的边界 —— 这就是"吸附"的可见反馈。
      一行都没选中时原样返回（框了个空白处，不该凭空变大或变小）。
    """
    picked = lines_in(lines, rect)
    if not picked:
        return [round(float(v), 2) for v in rect]
    xs0, ys0, xs1, ys1 = [], [], [], []
    for line in picked:
        x0, y0, x1, y1 = _rect_of(line)
        xs0.append(x0)
        ys0.append(y0)
        xs1.append(x1)
        ys1.append(y1)
    return [round(min(xs0), 2), round(min(ys0), 2),
            round(max(xs1), 2), round(max(ys1), 2)]


def looks_two_column(
    lines: Sequence[dict[str, Any]], page_width: float
) -> bool:
    """选中的行里是否存在"一行内左右两段隔得很开"——双栏被拼成一行。

    ★ 为什么必须报：按 y 聚行是**对的**，但双栏排版里左右两栏的行
      恰好同高，会被拼成一句「…则该传动比为（  ） 下列尺寸标注正确的」。
      老师看到的是一句读不通的话，而系统认为切题成功。
    """
    if page_width <= 0:
        return False
    for line in lines:
        x0, _y0, x1, _y1 = _rect_of(line)
        if (x1 - x0) < page_width * TWO_COLUMN_SPAN_RATIO:
            continue
        # 行内文本里出现「连续两个以上空格/全角空格」→ 两段拼接的痕迹
        text = str(line.get("text") or "")
        gap = "　" in text or "  " in text
        if gap:
            return True
    return False


def _join(lines: Sequence[dict[str, Any]]) -> str:
    """行拼成文本：**用换行**，与 `segmenter` 的题干拼接口径一致。

    ★ 不用空格：中文题干用空格拼会把「传动比 等于」这种断行痕迹永久留在
      原文里，而真题要照录原文（改写过就不能拿来算命题规范）。
    """
    return "\n".join(str(ln.get("text") or "").strip() for ln in lines).strip()


def _strip_labeled(text: str, kind: str) -> str:
    """去掉「答案：」「解析：」这类前缀，只留内容。"""
    first, _sep, rest = text.partition("\n")
    if kind == FIELD_ANSWER:
        v = match_answer(first)
        if v is not None:
            return "\n".join([v] + ([rest] if rest else [])).strip()
    if kind == FIELD_ANALYSIS:
        v = match_explanation(first)
        if v is not None:
            return "\n".join([v] + ([rest] if rest else [])).strip()
    return text


def _options_from_lines(
    lines: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[str]]:
    """把行拆成选项。返回 `(options, warnings)`。

    ★ 三条口径，全部来自已发生的真实情况：
      1. 卷面有字母（A. / A、/ ①）→ **原样保留**，不改写成 ABCD；
      2. 没字母但恰好 2~8 行 → 按行序补 A..，并**明确告警**
         （老师必须能看出"标签是系统补的"，补错了要能改）；
      3. 拆出来少于 2 项 → `OPTIONS_MISSING`（沿用既有文案）。

    ★★ 一行里挤着四个选项（`A. 20  B. 30  C. 40  D. 50`）在扫描件上极常见，
      必须交给 `pipeline._resplit_options` 拆 —— 它已经处理了
      「内容里出现下一期望字母才拆」这个边界，不另写一套。
    """
    from apps.ingest.pipeline import _resplit_options

    warnings: list[str] = []
    texts = [str(line.get("text") or "").strip() for line in lines]
    texts = [t for t in texts if t]
    has_label = any(match_option(t) is not None for t in texts)

    raw: list[dict[str, str]] = []
    if not has_label:
        # 整块都没有字母：**一行一项**，不要并成一项
        # （并了以后就成了「1 个选项的选择题」，而页面显示"选项齐全"）。
        raw = [{"label": "", "content_text": t} for t in texts]
    else:
        for text in texts:
            m = match_option(text)
            if m:
                raw.append({"label": m["label"], "content_text": m["content"]})
            elif raw:
                # 续行：上一项的内容被 OCR 断成两行
                raw[-1]["content_text"] += text
            else:
                raw.append({"label": "", "content_text": text})

    raw = _resplit_options(raw)

    labeled = [o for o in raw if o["label"]]
    if not labeled and 2 <= len(raw) <= 8:
        raw = [{"label": chr(ord("A") + i), "content_text": o["content_text"]}
               for i, o in enumerate(raw)]
        warnings.append(
            "OPTIONS_LABEL_GUESSED: 框内没有选项字母，标签按行序补的 A/B/C…，请核对"
        )
        labeled = raw

    if len(labeled) < 2:
        warnings.append("OPTIONS_MISSING: 未识别到选项，请在右侧补填（A.xxx B.yyy）")
    # ★★ 出厂前把键名统一成 `text`。
    #   `pipeline._resplit_options` 用的是题库口径 `content_text`，
    #   而真题（`exam_item.options`）与前端都是 `text`。不转这一下，
    #   前端读 `o.text` 全是 undefined → **选项全是空的，而接口 200**。
    #   这条坑在本项目已经发生过（方案 §18.2 记过一次），别再让它发生第二次。
    return ([{"label": o["label"], "text": o.get("content_text", "")}
             for o in labeled], warnings)


def recognize(
    *,
    lines: Sequence[dict[str, Any]],
    rect: Iterable[float],
    field: str,
    page_width: float = 0.0,
) -> dict[str, Any]:
    """识别一个框。返回 `{field, value, options, printed_seq, warnings, ...}`。

    `field=FIELD_ITEM`（整题）时，一次返回全部字段的预填值；
    逐项框选时只填对应那一个。
    """
    picked = lines_in(lines, rect)
    snapped = snap_rect(lines, rect)
    text = _join(picked)

    warnings: list[str] = []
    if not picked:
        warnings.append("EMPTY_RECT: 框内没有识别到文字（框到空白处了？）")
    if page_width and looks_two_column(picked, page_width):
        warnings.append(
            "TWO_COLUMN_SUSPECT: 框内像是左右两栏拼成一行，建议逐项框选"
        )

    result: dict[str, Any] = {
        "field": field,
        "bbox": snapped,
        "raw_text": text,
        "warnings": warnings,
        "line_count": len(picked),
    }

    if field == FIELD_STEM:
        seq, stem = _split_printed_seq(text)
        result.update({"value": stem, "printed_seq": seq})
        return result

    if field in (FIELD_OPTIONS,) or field.startswith("OPTION_"):
        options, ow = _options_from_lines(picked)
        if field.startswith("OPTION_") and field != FIELD_OPTIONS:
            want = field.split("_", 1)[1].upper()
            hit = next((o for o in options if o["label"] == want), None)
            if hit is None:
                ow = list(ow) + [
                    f"OPTION_NOT_FOUND: 框内没有找到 {want} 项（识别到 "
                    + "/".join(o["label"] for o in options) + "）"
                ]
            options = [hit] if hit else options
        result.update({"options": options,
                       "value": "\n".join(
                           f'{o["label"]}. {o["text"]}' for o in options),
                       "warnings": warnings + ow})
        return result

    if field == FIELD_ANSWER:
        result["value"] = _strip_labeled(text, FIELD_ANSWER)
        return result

    if field == FIELD_ANALYSIS:
        result["value"] = _strip_labeled(text, FIELD_ANALYSIS)
        return result

    if field == FIELD_SCORE:
        m = _SCORE_RE.search(text)
        result.update({
            "value": m.group(1) if m else "",
            "warnings": warnings + ([] if m else [
                "SCORE_NOT_FOUND: 框内没有「xx分」，可手填"
            ]),
        })
        return result

    # ── 整题：一次给全 ──
    opt_lines = [ln for ln in picked
                 if match_option(str(ln.get("text") or ""))]
    options, ow = _options_from_lines(opt_lines) if opt_lines else ([], [])
    # ★★ 题干只由「不是选项、不是答案、不是解析」的行组成。
    #   不扣的话 `A. 0.5  B. 1  C. 2  D. 4` 会被整行抄进题干 ——
    #   页面上「题干有内容、选项也有内容」，看起来一切正常，
    #   其实题干是脏的（多了一行选项），而没有任何告警。
    #   这是整题框选最容易出的错，因为它只在**内容**上错，不在形状上错。
    keep: list[str] = []
    for ln in picked:
        t = str(ln.get("text") or "").strip()
        if not t:
            continue
        if match_option(t) is not None:
            continue
        if match_answer(t) is not None:
            continue
        if match_explanation(t) is not None:
            continue
        keep.append(t)
    seq, stem = _split_printed_seq("\n".join(keep))
    ans = next((_strip_labeled(str(ln.get("text") or ""), FIELD_ANSWER)
                for ln in picked
                if match_answer(str(ln.get("text") or "")) is not None), "")
    ana = next((_strip_labeled(str(ln.get("text") or ""), FIELD_ANALYSIS)
                for ln in picked
                if match_explanation(str(ln.get("text") or "")) is not None), "")
    sm = _SCORE_RE.search(text)
    result.update({
        "value": stem,
        "printed_seq": seq,
        "options": options,
        "answer_text": ans,
        "analysis_text": ana,
        "score": sm.group(1) if sm else "",
        "warnings": warnings + ow,
    })
    return result


def _split_printed_seq(text: str) -> tuple[int | None, str]:
    """剥开头的题号。返回 `(seq, 剩余文本)`。

    ★ 交给 `patterns.match_question_number`，不在这里写第二套题号正则：
      它已经处理了「（  ）1.」这种答案括号在前的写法。

    ★★ 但必须自己挡住**小数**：`12.5mm` 会被题号正则匹配成
      「题号 12，题干 5mm…」。机械卷里尺寸/公差/倍数全是这种写法，
      剥错一次就把数字从题干里挖走了，而页面看着很正常。
    """
    if not text:
        return None, text
    if _DECIMAL_HEAD_RE.match(text):
        return None, text
    first, sep, rest = text.partition("\n")
    qm = match_question_number(first)
    if qm is None:
        return None, text
    head = f"{qm['rest']}{sep}{rest}".strip() if qm["rest"] else rest.strip()
    return int(qm["seq"]), head
