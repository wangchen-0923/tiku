"""单题重切（第六轮第 7 项）。

老师在核对页重新框住一块卷面 → 这里判「这块是什么」→ 返回**预览**。

★★ 为什么不写库：
   「框错一次」在人工录入里是常态，识别即写库会让一次手抖直接变成
   库里错一条。老师看到预览、确认、再走既有的 PATCH 保存 ——
   判据只有一份实现（`/ingest/items/{id}/` 的部分更新），这里不另开写路径。

★★ AI 与规则的分工：
   · 规则通道（`manual.recognize(field=ITEM)`）**永远先跑**：它给的是
     「框内文字的机械切分」，成本 0、结果稳定，是预览的基线；
   · AI 通道只在老师打开「AI 辅助」时跑，它回答规则做不到的那件事 ——
     「这块整体是不是一道题」「有没有更小的问」。

   ★ AI 失败时**不许**把规则结果冒充 AI 结果：返回值带
     `ai.attempted / ai.ok / ai.reason`，界面据此说「AI 这次没成，下面是
     按行切的结果」。静默降级会让老师以为 AI 看过一遍了。

★★ 2026-11-10 需求 4：AI 通道改成**视觉优先**
   · 先把框内区域从**源 PDF** 渲成 PNG（`pages.clip_png_for_vision`），
     和行表一起发给多模态模型（任务 `resegment_vision`）。
     行表只能给「这一块有哪些字」，公式在到模型之前就被拍平了 ——
     `φ80h7` 会变成 `φ80 h7`，上下偏差会掉到基线。要「精准识别公式格式」，
     模型必须看见图。
   · 视觉这条路**没有源文件 / 没接通视觉模型 / 视觉调用失败**时，退回行表识别
     （旧行为），并在 `ai.mode` 里写明 `text`、`ai.note` 说清为什么 ——
     悄悄退回文本、界面还写着「AI 增强识别」，是最坏的一种不一致。
   · `ai.mode` 取值：`vision` / `text` / `none`（两条都没成）。前端据此换提示语。
   · `ai.vision_attempted` 区分「没接通视觉」与「接通过但失败了」。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


#: 告警码 —— 前端 `ingestWarnings.ts` 里要有对应文案，否则界面显示原始码
W_EMPTY = "RESEGMENT_EMPTY"
W_MULTI_SUB = "RESEGMENT_MULTI_SUB"
W_NOT_QUESTION = "RESEGMENT_NOT_QUESTION"
W_AI_FAILED = "AI_RESEGMENT_FAILED"
#: 这次**没走视觉**（没有留档源文件 / 渲染失败 / 视觉模型没接通），
#: 退回按行表识别。★ 必须单独一条：老师点的是「AI 增强识别」，
#: 结果拿到的是文本重切时，他有权知道。
W_VISION_SKIPPED = "RESEGMENT_VISION_SKIPPED"


def _norm_options(raw: Any) -> list[dict[str, str]]:
    """模型给的选项 → 前端口径 `{label, text}`。

    ★ 键名是 `text`（真题与 `manual.recognize` 都是这个），
      不是题库侧的 `content_text`。两者混用不会报错，只会让选项全空
      —— 这个坑 V-78 已经踩过一次，这里显式转。
    """
    out: list[dict[str, str]] = []
    for o in (raw or []):
        if not isinstance(o, dict):
            continue
        label = str(o.get("label") or "").strip().upper()
        text = str(o.get("content") or o.get("text") or "").strip()
        if label and text:
            out.append({"label": label, "text": text})
    return out


def _from_model(data: dict[str, Any]) -> dict[str, Any]:
    """把模型输出整理成与 `manual.recognize` **同形**的字段块。

    ★ 同形是硬要求：前端只有一套预览渲染，两套形状必然长出两套判据。
    """
    qtype = str(data.get("qtype") or "").strip().upper()
    return {
        "value": str(data.get("stem") or "").strip(),
        "printed_seq": data.get("printed_seq"),
        "options": _norm_options(data.get("options")),
        "answer_text": str(data.get("answer") or "").strip(),
        "analysis_text": str(data.get("explanation") or "").strip(),
        "score": str(data.get("score") or "").strip(),
        "qtype": qtype,
        "sub_question_count": int(data.get("sub_question_count") or 0),
        "notes": str(data.get("notes") or "").strip(),
    }


def _enhance_formulas(result: dict[str, Any]) -> dict[str, Any]:
    """公式增强（第十轮第 3 项）：预览里就把无歧义写法换成规范符号。

    ★★ 为什么预览也要做：预览与导入必须**同一套文本**。
      只改导入时，老师在这里看到 `x`、采纳后变成 `×`，
      会以为「系统又自作主张改了一遍」—— 而它其实只改了一次。
    ★ 有歧义的（`O`/`0`、`l`/`1`、单位上标）**不改**，只记进
      `formula_suspects`，由界面提示「这里可能是认错了」。

    ★★ 2026-11-10（P0/P1）：本函数是重切结果**唯一的出口**，所以公式
      语法检查与数字守恒都挂在这里 —— 挂别处必然漏掉某条 return。
      · 语法（`formula_gate`）：模型把 TeX 写坏（`\\varphi` 漂在 `$` 外、
        `$` 不配对）时 `render-service` 会静默渲染红字，**只有这里能发现**。
      · 数字（`digits_of`）：模型看图重写时可能补/漏数字。改对了是好事
        （OCR 本就不准），所以**只提醒不拦截**，让老师知道该核哪一处。
    """
    from apps.ingest import formula, formula_gate

    fields: dict[str, str] = {
        "value": str(result.get("value") or ""),
        "answer_text": str(result.get("answer_text") or ""),
        "analysis_text": str(result.get("analysis_text") or ""),
    }
    opts = result.get("options") or []
    for i, o in enumerate(opts):
        if isinstance(o, dict):
            fields[f"opt_{i}"] = str(o.get("text") or "")
    new, fixes, marks = formula.enhance_fields(fields)

    # ── P0：语法闸门（每条都带字段名，前端才能定位到那个框）──
    issues: list[dict[str, Any]] = []
    for key, val in new.items():
        for item in formula_gate.check(val):
            issues.append({"field": key, **item})
    if issues:
        result["formula_issues"] = issues
        # ★★ `warnings` 是 `list[str]`、格式 `CODE: 详情`（前端
        #   `parseWarnings()` 按第一个冒号切）。这里推 dict 进去不会抛错，
        #   只会让 `parseWarning()` 返回 null —— **界面上一条都不显示**。
        #   本轮第一版就是这么写的，被自己的验收脚本 E 组抓到（断言用
        #   `w.get("code")` 正好绕过了这个错，说明断言也跟着错了）。
        result["warnings"] = list(result.get("warnings") or []) + [
            f"TEX_INVALID: {it['field']} {it['detail']}" for it in issues
        ]

    # ── P1：数字守恒（只对模型产物有意义；规则通道是从原文来的）──
    if result.get("source") == "ai":
        src = formula.digits_of(str(result.get("raw_text") or ""))
        out = formula.digits_of(str(new.get("value") or ""))
        if src and out and src != out:
            # ★ 只说「数字不一样」没用 —— 老师要判断的是「改对了还是认错了」。
            #   位数差是唯一能给他方向的信息：少一位多半是漏认，
            #   位数相同而个别不同才是「认错了一位」。
            delta = len(out) - len(src)
            if delta > 0:
                hint = f"识别结果多了 {delta} 位数字"
            elif delta < 0:
                hint = f"识别结果少了 {-delta} 位数字"
            else:
                hint = "位数相同，但有个别数字不同"
            result["warnings"] = list(result.get("warnings") or []) + [
                f"RESEGMENT_DIGITS_CHANGED: {hint}：原图 {src} → 识别 {out}。"
                f"OCR 本就不准，AI 可能修正了，也可能认错了，请核对"
            ]

    if not fixes and not marks:
        return result
    result["value"] = new.get("value", result.get("value") or "")
    result["answer_text"] = new.get("answer_text", result.get("answer_text") or "")
    result["analysis_text"] = new.get(
        "analysis_text", result.get("analysis_text") or "")
    for i, o in enumerate(opts):
        if isinstance(o, dict):
            o["text"] = new.get(f"opt_{i}", o.get("text") or "")
    result["formula_fixes"] = fixes
    result["formula_suspects"] = marks
    return result


def _vision_image(page, rect: list[float]) -> tuple[str | None, str]:
    """把框内区域渲成 base64 PNG。返回 `(b64, "")` 或 `(None, 原因)`。

    ★ 走 `pages.clip_png_for_vision`（源 PDF、长边压到 `VISION_MAX_SIDE`），
      不复用 200dpi 页图：页图已经是一次降采样，`φ` 的开口、上下偏差的
      小数位就在那一步丢掉了 —— 而「公式识别不准」正是这条路要解决的。
    ★ 失败**不抛**：视觉拿不到图是常态（老批次没留源文件），
      调用方要能带着原因退回行表识别。
    """
    import base64

    from apps.ingest import pages

    batch = getattr(page, "batch", None)
    page_no = int(getattr(page, "page_no", 0) or 0)
    try:
        png = pages.clip_png_for_vision(batch, page_no, rect)
    except Exception as exc:  # noqa: BLE001 - 取不到图就退回文本
        logger.info("视觉取图失败 page=%s：%s", page_no, exc)
        return None, str(exc) or type(exc).__name__
    if not png:
        return None, "框内图像渲染为空"
    return base64.b64encode(png).decode("ascii"), ""


def _vision_route(org_id: int) -> tuple[bool, str]:
    """视觉任务这一刻有没有**真**模型可用。返回 `(ok, 原因)`。

    ★ 两道判据缺一不可：
      1. `pick_route` 不抛错 —— 候选列表里至少有一个已注册 provider；
      2. 挑中 / 能挑到的候选里**不全是** `echo`。
         平台默认路由全是 echo（不联网的回声适配器），它不看图、
         只会把 payload 回显成一段假 JSON。让它在 `ai.mode` 里被记成
         `vision`，等于告诉老师「模型看过图了」—— 这正是本项目
         最贵的一条教训（静默降级）在视觉上的翻版。
    """
    from apps.ai.routing import pick_route

    try:
        from apps.org.models import Org

        org = Org.objects.filter(pk=org_id).first()
    except Exception:  # noqa: BLE001 - 取机构失败不该阻断识别
        org = None
    try:
        # 图的 token 估算与编排层同口径（`orchestrator` 按 800/张算）
        decision = pick_route(
            "resegment_vision", org=org,
            est_input_tokens=1600, est_output_tokens=1200,
        )
    except Exception as exc:  # noqa: BLE001 - 没有视觉模型是配置状态，不是异常
        return False, f"没有可用的视觉模型：{exc}"
    provider = str(getattr(decision.route, "provider", "") or "")
    if provider in ("", "echo"):
        return False, "视觉模型未接通（当前路由是本地回声适配器，看不见图）"
    return True, ""


def preview(
    *,
    org_id: int,
    teacher_id: int | None,
    item,
    page,
    rect: list[float],
    use_ai: bool = False,
    course_name: str = "",
) -> dict[str, Any]:
    """识别一个重框区域。**不写库**。

    `rect` 是页图 px（与 `ingest/recognize` 同口径）。
    """
    from apps.ingest import ai_assist, manual

    lines = list(getattr(page, "lines", None) or [])
    base = manual.recognize(
        lines=lines,
        rect=rect,
        field=manual.FIELD_ITEM,
        page_width=float(getattr(page, "width", 0) or 0),
    )
    picked = manual.lines_in(lines, rect)

    warnings: list[str] = list(base.get("warnings") or [])
    if not picked:
        # 规则通道自己已经会给 `EMPTY_RECT`，这里不重复报；只保证前端
        # 无论走哪条通道都能看到「框到空白处了」这一句。
        if W_EMPTY not in warnings:
            warnings.append(W_EMPTY)

    result: dict[str, Any] = {
        "field": manual.FIELD_ITEM,
        "bbox": base.get("bbox") or [float(v) for v in rect],
        "raw_text": base.get("raw_text") or "",
        "line_count": base.get("line_count") or 0,
        "page_no": int(getattr(page, "page_no", 0) or 0),
        "warnings": warnings,
        # 规则通道的结果始终给出，作为对照基线
        "value": base.get("value") or "",
        "printed_seq": base.get("printed_seq"),
        "options": base.get("options") or [],
        "answer_text": base.get("answer_text") or "",
        "analysis_text": base.get("analysis_text") or "",
        "score": base.get("score") or "",
        "qtype": "",
        "sub_question_count": 0,
        "notes": "",
        "source": "rules",
        "ai": {"attempted": False, "ok": False, "reason": ""},
    }

    if not use_ai:
        return _enhance_formulas(result)

    if not picked:
        # 框内没字就别花钱了：给模型的空行表只会换回一段编造内容。
        result["ai"] = {"attempted": False, "ok": False, "mode": "none",
                        "reason": "框内没有识别到文字，未调用 AI"}
        return _enhance_formulas(result)

    numbered = [
        {"line_no": i + 1, "text": str(ln.get("text") or "")}
        for i, ln in enumerate(picked)
    ]
    payload = {
        # ★ 模板里写了 `{{course_name}}`：不给这个键，模板体检会判「变量缺失」
        #   并整条回退到硬编码兜底 —— 那意味着模板中心对这条场景永远不生效。
        "course_name": course_name or "",
        "page": int(getattr(page, "page_no", 0) or 0),
        "rect": [round(float(v), 1) for v in (base.get("bbox") or rect)],
        "lines": numbered,
        "truncated": False,
    }

    # ── 通道选择：视觉优先，退化必须留痕 ──────────────────────
    from apps.ai.prompts import scene_key
    from apps.ai.prompt_baseline import RESEGMENT_QUESTION, RESEGMENT_VISION

    def _call_once(channel: str, images: list[str]) -> dict[str, Any]:
        """按通道打一次 AI。`channel` 只能是 `vision` / `text`。"""
        task = "resegment_vision" if channel == "vision" else "resegment_question"
        baseline = RESEGMENT_VISION if channel == "vision" else RESEGMENT_QUESTION
        return ai_assist._call(  # noqa: SLF001 - 与其它 ingest 场景共用同一条包装
            org_id=org_id,
            teacher_id=teacher_id,
            task=task,
            prompt_key=scene_key(task),
            payload=payload,
            schema=baseline["output_schema"],
            system_prompt=baseline["system_prompt"],
            business_id=getattr(item, "id", None),
            images=images,
        )

    image_b64, why_no_image = _vision_image(page, rect)
    degrade_note = ""
    vision_tried = False
    if image_b64:
        ok_route, why_no_route = _vision_route(org_id)
        if not ok_route:
            degrade_note = why_no_route
    else:
        degrade_note = f"取不到框内图像（{why_no_image}）"
        ok_route = False

    res: dict[str, Any]
    mode = "none"
    if ok_route:
        vision_tried = True
        res = _call_once("vision", [image_b64])
        if res.get("ok"):
            mode = "vision"
        else:
            # ★★ 视觉失败了才退回文本，且**只退回一次**。
            #   为什么允许这一次重试：视觉调用已经失败、老师手上什么都没拿到；
            #   而它失败的原因极可能是「配的凭据不是多模态模型」（照原样发图 →
            #   厂商 400）—— 这种情况文本那条恰好能成。
            #   为什么只退一次：成功了就不再打第二条，绝不出现「一次点击扣两次费、
            #   两个结果取其中一个」。
            degrade_note = "视觉通道调用失败：" + str(
                res.get("error") or res.get("status") or "")
            logger.info("视觉增强识别失败，退回行表识别 item=%s：%s",
                        getattr(item, "id", None), degrade_note)
            res = _call_once("text", [])
            mode = "text" if res.get("ok") else "none"
    else:
        res = _call_once("text", [])
        mode = "text" if res.get("ok") else "none"

    if mode != "vision":
        # ★ 拿到的不是「看图识别」就报这条：老师点的是「AI 增强识别」，
        #   结果只按文字重切时，他有权知道，也必须知道为什么。
        warnings.append(W_VISION_SKIPPED)

    result["ai"] = {
        "attempted": True,
        "ok": bool(res.get("ok")),
        # `mode` 是**这次实际拿到结果**的通道，不是「想用的通道」：
        # 前端据它换文案（"已按图像增强识别" / "这次只按文字重切" / "两次都没成"）。
        "mode": mode,
        # 视觉这条有没有真的试过（配了多模态模型才会为 True）：
        # 用它区分「没接通视觉」与「接通过但没成」。
        "vision_attempted": vision_tried,
        "reason": "" if res.get("ok") else str(res.get("error") or res.get("status") or ""),
        # 降级说明：ok 时是「为什么没走视觉」，不 ok 时是「视觉那条怎么挂的」。
        "note": degrade_note,
        "prompt_source": res.get("prompt_source"),
        "prompt_fallback": res.get("prompt_fallback"),
        "model": res.get("model"),
        "cost_yuan": res.get("cost_yuan"),
    }

    if not res.get("ok"):
        # ★ 不覆盖规则结果、不谎称成功：界面会明说「AI 没成」。
        warnings.append(W_AI_FAILED)
        result["warnings"] = warnings
        return _enhance_formulas(result)

    data = res.get("data") or {}
    got = _from_model(data if isinstance(data, dict) else {})
    result.update(got)
    result["source"] = "ai"

    if got["qtype"] == "NONE":
        warnings.append(W_NOT_QUESTION)
    if got["sub_question_count"] >= 2:
        # ★ 不合并、不拆题：整题化改造（第 4 项）未完成前，一条 IngestItem
        #   装不下多个小问。这里如实上报个数，让老师知道「这块其实有 N 问」，
        #   而不是悄悄压成一问 —— 压了之后题干会缺内容，且没有任何提示。
        warnings.append(W_MULTI_SUB)
    if not got["value"] and got["qtype"] != "NONE":
        # 模型给了题型却没给题干：多半只框到了选项或答案
        warnings.append(W_EMPTY)
    result["warnings"] = warnings
    return _enhance_formulas(result)
