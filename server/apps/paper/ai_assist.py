"""知否 · 组卷板块 AI 辅助服务（方案 64 Phase 3–4）。

硬边界（C5）：
  1. AI 绝不介入确定性抽题循环（`composer.py`）或算分逻辑（`scoring.py`）。
  2. AI 变式题永远以 `DRAFT + AI_GENERATED` 落库，必须经教师审定后才能替换入卷。
  3. AI 绝不生成工程位图（仅可返回文字 `figure_spec`）。
  4. AI 语义审卷仅作非阻断参考（`source="AI"`），不阻断试卷定稿。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Avg

from apps.ai.masking import sanitize
from apps.ai.orchestrator import AIOrchestrator, AIRequest, CallContext
from apps.ai.prompts import load_template, scene_key
from apps.common.constants import (
    QuestionRelationType,
    QuestionSourceType,
    QuestionStatus,
    QuestionType,
)
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.paper.models import Paper, PaperItem
from apps.paper.selectors import PaperSelector


_SECTION_TYPE_ORDER: tuple[tuple[str, str, int], ...] = (
    (QuestionType.SINGLE_CHOICE.value, "一、单选题", 2),
    (QuestionType.MULTIPLE_CHOICE.value, "二、多选题", 4),
    (QuestionType.TRUE_FALSE.value, "三、判断题", 2),
    (QuestionType.FILL_BLANK.value, "四、填空题", 3),
    (QuestionType.SHORT_ANSWER.value, "五、简答题", 8),
    (QuestionType.CALCULATION.value, "六、计算题", 12),
    (QuestionType.ANALYSIS.value, "七、分析题", 15),
    (QuestionType.DRAWING.value, "八、作图题", 12),
    (QuestionType.ESSAY.value, "九、论述题", 15),
)
_VALID_TYPE_SET = {t for t, _, _ in _SECTION_TYPE_ORDER}
_DEFAULT_TYPE_LABELS = {t: label for t, label, _ in _SECTION_TYPE_ORDER}
_DEFAULT_TYPE_SCORE = {t: sc for t, _, sc in _SECTION_TYPE_ORDER}


def _invoke_paper_ai(
    *,
    task: str,
    org_id: int,
    operator_id: int | None,
    raw_data: dict[str, Any],
    idempotency_key: str,
    max_cost_yuan: Decimal = Decimal("1.50"),
    business_type: str | None = None,
    business_id: int | None = None,
) -> dict[str, Any]:
    """统一脱敏 + 取模板 + 调 AIOrchestrator.invoke 的共享入口。"""
    key = scene_key(task)
    tpl = load_template(key, org_id=org_id)
    if tpl is None:
        raise ValidationFailed(detail=f"缺少提示词模板 {key}，请先运行 seed_prompt_templates")

    payload, mapping, field_names = sanitize(
        raw_data,
        org_id=org_id,
        persist_mapping=False,
    )
    req = AIRequest(
        task=task,
        prompt_template_key=getattr(tpl, "key", "") or key,
        payload=payload,
        org_id=org_id,
        teacher_id=operator_id,
        idempotency_key=idempotency_key,
        output_schema=getattr(tpl, "output_schema", None) or None,
        max_cost_yuan=max_cost_yuan,
    )
    ctx = CallContext(
        org_id=org_id,
        teacher_id=operator_id,
        business_type=business_type,
        business_id=business_id,
        system_prompt=(getattr(tpl, "system_prompt", "") or "").strip(),
        prompt_version=getattr(tpl, "version", None),
        mapping=mapping,
        field_names=field_names,
    )
    res = AIOrchestrator.invoke(req, ctx=ctx)
    return _extract_json_data(res)


def _paper_fingerprint(paper: Paper, items: list[PaperItem]) -> str:
    parts = [
        f"{it.seq}:{it.question_id}:{float(it.score)}:{it.updated_at.isoformat() if it.updated_at else ''}"
        for it in items
    ]
    raw = f"{paper.id}|{paper.title}|{paper.purpose}|" + ";".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _extract_json_data(res: Any) -> dict[str, Any]:
    if not res.ok:
        raise ZfError(
            ErrorCode.AI_PROVIDER_ERROR if hasattr(ErrorCode, "AI_PROVIDER_ERROR") else ErrorCode.COMMON_VALIDATION_ERROR,
            detail=res.error or f"AI 调用失败（{res.status}）",
        )
    data = res.data or {}
    if not isinstance(data, dict):
        raise ValidationFailed(detail="AI 返回格式异常，期望 JSON 对象")
    return data


def plan_paper_blueprint(
    *,
    org_id: int,
    course_id: int,
    intent: str,
    purpose: str = "QUIZ",
    total_count: int = 20,
    total_score: float = 100.0,
    classroom_id: int | None = None,
    node_ids: list[int] | None = None,
    operator_id: int | None = None,
) -> dict[str, Any]:
    """AI 规划组卷蓝图：结合课程章节目录、题库供给、考纲热度与可选班级薄弱点，返回可执行配置。"""
    from django.db.models import Count
    from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task

    course = Course.objects.for_org(org_id).filter(pk=course_id).first()
    if course is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"课程 {course_id} 不存在")

    intent_clean = (intent or "").strip()
    if not intent_clean:
        raise ValidationFailed(detail="请填写组卷教学意图")

    # 校验前端预选知识点（如有）
    raw_preset = [int(x) for x in (node_ids or []) if str(x).isdigit()]
    preset_node_ids = sorted(set(
        KnowledgeNode.objects.for_org(org_id)
        .filter(course_id=course_id, id__in=raw_preset)
        .values_list("id", flat=True)
    )) if raw_preset else []

    summary = PaperSelector.candidates_summary(
        org_id, course_id=course_id, node_ids=preset_node_ids or None
    )
    by_type = summary.get("by_type") or {}
    supply_lines = [
        f"- {_DEFAULT_TYPE_LABELS.get(qt, qt)} ({qt}): 可用 {int(info.get('total', 0) if isinstance(info, dict) else info)} 道"
        for qt, info in sorted(by_type.items())
    ]

    # 构建课程章节与任务目录，供 AI 精确识别“项目一 / 第一章 / 任务二”等范围要求
    chapters = list(
        Chapter.objects.for_org(org_id)
        .filter(course_id=course_id)
        .order_by("seq", "id")
        .values("id", "name", "code")
    )
    tasks = list(
        Task.objects.for_org(org_id)
        .filter(course_id=course_id)
        .annotate(node_cnt=Count("knowledge_nodes"))
        .order_by("chapter_id", "seq", "id")
        .values("id", "chapter_id", "name", "code", "node_cnt")
    )
    tasks_by_ch: dict[int, list[dict[str, Any]]] = {}
    for t in tasks:
        tasks_by_ch.setdefault(t["chapter_id"], []).append(t)

    catalog_lines: list[str] = []
    for ch in chapters[:30]:
        ch_tasks = tasks_by_ch.get(ch["id"], [])
        ch_ncnt = sum(t["node_cnt"] for t in ch_tasks)
        catalog_lines.append(f"- [chapter_id={ch['id']}] {ch['name']}（{len(ch_tasks)} 任务 / {ch_ncnt} 知识点）")
        for t in ch_tasks[:12]:
            catalog_lines.append(f"  - [task_id={t['id']}] {t['name']}（{t['node_cnt']} 知识点）")

    # 可选读取考纲热度
    heat_lines: list[str] = []
    try:
        from apps.exam.selectors import ExamProfile

        heat_rows = ExamProfile.course_heat(org_id, course_id=course_id)
        for hr in (heat_rows or [])[:8]:
            name = hr.get("node_name") or hr.get("name") or ""
            nid = hr.get("node_id") or hr.get("id") or ""
            cnt = hr.get("count") or hr.get("freq") or 0
            if name:
                heat_lines.append(f"- [{nid}] {name} (考频 {cnt})")
    except Exception:
        heat_lines = []

    supply_context = ""
    if preset_node_ids:
        supply_context += f"【教师已预选范围】已锁定 {len(preset_node_ids)} 个知识点，仅在已选范围内规划题型与分值。\n"
    supply_context += "可用题型：\n" + ("\n".join(supply_lines) if supply_lines else "暂无可用题目")
    if catalog_lines:
        supply_context += "\n【课程章节与任务目录】\n" + "\n".join(catalog_lines)
    if heat_lines:
        supply_context += "\n考纲高频知识点：\n" + "\n".join(heat_lines)

    # 可选读取班级薄弱点
    mastery_lines: list[str] = []
    if classroom_id:
        from apps.analytics.models import KnowledgeMastery
        from apps.org.models import ClassroomStudent

        stu_ids = list(
            ClassroomStudent.objects.filter(classroom_id=int(classroom_id))
            .values_list("student_id", flat=True)
        )
        if stu_ids:
            km_rows = (
                KnowledgeMastery.objects.for_org(org_id)
                .reliable()
                .filter(student_id__in=stu_ids, knowledge_node__course_id=course_id)
                .values("knowledge_node_id", "knowledge_node__name")
                .annotate(avg_m=Avg("mastery"))
                .order_by("avg_m")[:8]
            )
            for r in km_rows:
                mastery_lines.append(
                    f"- [{r['knowledge_node_id']}] {r['knowledge_node__name']} (掌握度 {float(r['avg_m'] or 0):.2f})"
                )
    mastery_context = "\n".join(mastery_lines) if mastery_lines else "未绑定班级学情数据"

    idem_hash = hashlib.sha256(
        f"{course_id}|{purpose}|{total_count}|{total_score}|{classroom_id}|{preset_node_ids}|{intent_clean}".encode("utf-8")
    ).hexdigest()[:12]

    raw = _invoke_paper_ai(
        task="plan_paper_blueprint",
        org_id=org_id,
        operator_id=operator_id,
        raw_data={
            "subject": course.name,
            "purpose": purpose,
            "intent": intent_clean,
            "total_count": int(total_count),
            "total_score": float(total_score),
            "supply_context": supply_context,
            "mastery_context": mastery_context,
        },
        idempotency_key=f"plan_paper_blueprint:{course_id}:{idem_hash}",
        max_cost_yuan=Decimal("1.00"),
        business_type="course",
        business_id=course_id,
    )

    # 校验并展开层级范围（chapter -> task -> node），再按实际范围可用余量钳位
    raw_cids = [int(x) for x in (raw.get("focus_chapter_ids") or []) if str(x).isdigit()]
    raw_tids = [int(x) for x in (raw.get("focus_task_ids") or []) if str(x).isdigit()]
    raw_nids = [int(x) for x in (raw.get("focus_node_ids") or []) if str(x).isdigit()]

    valid_cids = sorted(set(
        Chapter.objects.for_org(org_id)
        .filter(course_id=course_id, id__in=raw_cids)
        .values_list("id", flat=True)
    )) if raw_cids else []
    valid_tids = sorted(set(
        Task.objects.for_org(org_id)
        .filter(course_id=course_id, id__in=raw_tids)
        .values_list("id", flat=True)
    )) if raw_tids else []

    if preset_node_ids:
        resolved_node_ids = preset_node_ids
        matched_scope_summary = f"已按预选范围（{len(resolved_node_ids)} 个知识点）"
    else:
        expanded_nids: set[int] = set()
        if valid_cids:
            expanded_nids.update(
                KnowledgeNode.objects.for_org(org_id)
                .filter(course_id=course_id, task__chapter_id__in=valid_cids)
                .values_list("id", flat=True)
            )
        if valid_tids:
            expanded_nids.update(
                KnowledgeNode.objects.for_org(org_id)
                .filter(course_id=course_id, task_id__in=valid_tids)
                .values_list("id", flat=True)
            )
        if raw_nids:
            expanded_nids.update(
                KnowledgeNode.objects.for_org(org_id)
                .filter(course_id=course_id, id__in=raw_nids)
                .values_list("id", flat=True)
            )
        resolved_node_ids = sorted(expanded_nids)
        if resolved_node_ids:
            if valid_cids:
                matched_scope_summary = f"已锁定 {len(valid_cids)} 个章节（{len(resolved_node_ids)} 个知识点）"
            elif valid_tids:
                matched_scope_summary = f"已锁定 {len(valid_tids)} 个任务（{len(resolved_node_ids)} 个知识点）"
            else:
                matched_scope_summary = f"已锁定 {len(resolved_node_ids)} 个知识点"
        else:
            matched_scope_summary = ""

    # 若识别出具体范围且此前按全课程统计，则用该范围内真实题库余量重新钳位
    scoped_by_type = by_type
    if resolved_node_ids and not preset_node_ids:
        scoped_summary = PaperSelector.candidates_summary(
            org_id, course_id=course_id, node_ids=resolved_node_ids
        )
        scoped_by_type = scoped_summary.get("by_type") or {}

    # 校验并钳位题型配额（不得超出范围题库可用数）
    raw_counts = raw.get("type_counts") or {}
    clamped_counts: dict[str, int] = {}
    for qt, _, _ in _SECTION_TYPE_ORDER:
        if qt not in raw_counts:
            continue
        try:
            want = int(raw_counts[qt] or 0)
        except (TypeError, ValueError):
            continue
        info = scoped_by_type.get(qt, 0)
        avail = int(info.get("total", 0) if isinstance(info, dict) else info)
        val = max(0, min(want, avail))
        if val > 0:
            clamped_counts[qt] = val

    # 归一化 difficulty_mix
    raw_mix = raw.get("difficulty_mix") or {}
    mix_e = max(0.0, float(raw_mix.get("easy", 0.3) or 0.0))
    mix_m = max(0.0, float(raw_mix.get("medium", 0.5) or 0.0))
    mix_h = max(0.0, float(raw_mix.get("hard", 0.2) or 0.0))
    mix_sum = mix_e + mix_m + mix_h
    if mix_sum <= 0:
        diff_mix = {"easy": 0.3, "medium": 0.5, "hard": 0.2}
    else:
        diff_mix = {
            "easy": round(mix_e / mix_sum, 2),
            "medium": round(mix_m / mix_sum, 2),
            "hard": round(1.0 - round(mix_e / mix_sum, 2) - round(mix_m / mix_sum, 2), 2),
        }

    valid_nids = resolved_node_ids

    # 期望难度区间
    if diff_mix["hard"] >= 0.35:
        diff_range = [2.5, 4.5]
    elif diff_mix["easy"] >= 0.45:
        diff_range = [1.0, 3.0]
    else:
        diff_range = [2.0, 4.0]

    # 转为可直接用于 compose_config.sections 的结构
    target_total_score = float(raw.get("total_score") or total_score or 100.0)
    raw_sum_score = sum(cnt * _DEFAULT_TYPE_SCORE.get(qt, 2) for qt, cnt in clamped_counts.items())
    scale = (target_total_score / raw_sum_score) if raw_sum_score > 0 else 1.0

    sections: list[dict[str, Any]] = []
    for qt, label, default_sc in _SECTION_TYPE_ORDER:
        cnt = clamped_counts.get(qt, 0)
        if cnt <= 0:
            continue
        sc_each = max(0.5, round(default_sc * scale * 2) / 2)
        sections.append({
            "type": qt,
            "title": label,
            "count": cnt,
            "score_each": sc_each,
            "difficulty_range": diff_range,
        })

    return {
        "type_counts": clamped_counts,
        "difficulty_mix": diff_mix,
        "focus_chapter_ids": valid_cids,
        "focus_task_ids": valid_tids,
        "focus_node_ids": valid_nids,
        "matched_scope_summary": matched_scope_summary,
        "exclude_recent_days": int(raw.get("exclude_recent_days") or 30),
        "rationale": str(raw.get("rationale") or ""),
        "sections": sections,
        "total_questions": sum(clamped_counts.values()),
        "estimated_total_score": round(sum(s["count"] * s["score_each"] for s in sections), 1),
    }


def audit_paper_semantics(
    *,
    org_id: int,
    paper_id: int,
    operator_id: int | None = None,
) -> dict[str, Any]:
    """AI 语义审卷（手动触发 + 整卷指纹 24h 幂等，不阻断定稿）。"""
    paper = Paper.objects.for_org(org_id).filter(pk=paper_id).first()
    if paper is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"试卷 {paper_id} 不存在")

    items = list(
        PaperItem.objects.for_org(org_id)
        .filter(paper_id=paper_id)
        .order_by("seq")
    )
    if not items:
        raise ValidationFailed(detail="当前试卷暂无题目，无法进行语义审校")

    lines: list[str] = []
    for it in items:
        snap = it.snapshot_json or {}
        qtype = snap.get("type") or ""
        stem = str(snap.get("stem_text") or snap.get("stem_html") or "")[:300]
        opts = snap.get("options") or []
        opt_txt = " | ".join(
            f"{o.get('label', '')}.{str(o.get('content_text') or '')[:60]}"
            for o in opts
        )
        ans = snap.get("answer")
        ans_txt = json.dumps(ans, ensure_ascii=False) if ans is not None else ""
        lines.append(
            f"{it.seq}. [{qtype}] {stem}"
            + (f"\n   选项: {opt_txt}" if opt_txt else "")
            + (f"\n   参考答案: {ans_txt[:120]}" if ans_txt else "")
        )

    fp = _paper_fingerprint(paper, items)
    raw = _invoke_paper_ai(
        task="audit_paper_semantics",
        org_id=org_id,
        operator_id=operator_id,
        raw_data={
            "title": paper.title,
            "subject": paper.subject or (paper.course.name if paper.course else ""),
            "purpose": str(paper.purpose),
            "items_text": "\n".join(lines),
        },
        idempotency_key=f"audit_paper_semantics:{paper.id}:{fp}",
        max_cost_yuan=Decimal("1.50"),
        business_type="paper",
        business_id=paper.id,
    )

    findings = raw.get("findings") or []
    clean_findings = []
    for f in findings:
        if not isinstance(f, dict):
            continue
        clean_findings.append({
            "severity": str(f.get("severity") or "MEDIUM").upper(),
            "issue_type": str(f.get("issue_type") or "SEMANTIC"),
            "item_orders": [int(x) for x in (f.get("item_orders") or []) if str(x).isdigit()],
            "message": str(f.get("message") or ""),
            "suggestion": str(f.get("suggestion") or ""),
        })

    return {
        "source": "AI",
        "fingerprint": fp,
        "overall_score": float(raw.get("overall_score") or 0),
        "summary": str(raw.get("summary") or ""),
        "findings": clean_findings,
    }


@transaction.atomic
def generate_variant_question(
    *,
    org_id: int,
    paper_id: int,
    item_id: int,
    operator_id: int | None = None,
) -> dict[str, Any]:
    """为指定卷面题生成 1 道同考点同难度 AI 变式题（落库为 DRAFT + AI_GENERATED + VARIANT 关系）。"""
    from apps.questionbank.models import (
        Question,
        QuestionKnowledge,
        QuestionOption,
        QuestionRelation,
    )

    paper = Paper.objects.for_org(org_id).filter(pk=paper_id).first()
    if paper is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"试卷 {paper_id} 不存在")
    if paper.status != "DRAFT":
        raise ValidationFailed(detail="仅草稿状态的试卷支持生成变式题")

    item = (
        PaperItem.objects.for_org(org_id)
        .filter(pk=item_id, paper_id=paper_id)
        .select_related("question")
        .first()
    )
    if item is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="卷面题不存在")

    old_q = item.question
    old_opts = list(QuestionOption.objects.for_org(org_id).filter(question_id=old_q.id).order_by("sort_order", "id"))
    kp_links = list(
        QuestionKnowledge.objects.for_org(org_id)
        .filter(question_id=old_q.id, knowledge_node_id__isnull=False)
        .select_related("knowledge_node")
    )
    kp_names = "、".join(kl.knowledge_node.name for kl in kp_links if kl.knowledge_node) or "未标注知识点"
    opts_text = "\n".join(f"{o.label}. {o.content_text}" for o in old_opts) if old_opts else "无选项"

    raw = _invoke_paper_ai(
        task="generate_variant_question",
        org_id=org_id,
        operator_id=operator_id,
        raw_data={
            "subject": paper.subject or (paper.course.name if paper.course else ""),
            "question_type": str(old_q.type),
            "difficulty": str(old_q.difficulty_band or "MEDIUM"),
            "knowledge_nodes": kp_names,
            "stem": old_q.stem_text or old_q.stem_html,
            "options": opts_text,
            "answer": json.dumps(old_q.answer, ensure_ascii=False),
            "analysis": old_q.explanation_text or old_q.explanation_html or "",
        },
        idempotency_key=f"generate_variant_question:{item.id}:{uuid.uuid4().hex[:12]}",
        max_cost_yuan=Decimal("1.50"),
        business_type="paper_item",
        business_id=item.id,
    )

    new_stem = str(raw.get("stem") or "").strip()
    if not new_stem:
        raise ValidationFailed(detail="AI 未返回有效的变式题题干")

    new_answer = raw.get("answer")
    if not isinstance(new_answer, dict):
        new_answer = {"value": new_answer}
    new_answer_text = str(raw.get("answer") or "")
    new_analysis = str(raw.get("analysis") or "").strip()
    figure_spec = str(raw.get("figure_spec") or "").strip()

    new_q = Question.objects.create(
        org_id=org_id,
        course_id=old_q.course_id or paper.course_id,
        subject=old_q.subject or paper.subject,
        grade_band=old_q.grade_band or paper.grade_band,
        type=old_q.type,
        stem_html=f"<p>{new_stem}</p>",
        stem_text=new_stem,
        stem_hash=hashlib.md5(new_stem.encode("utf-8")).hexdigest(),
        answer=new_answer,
        answer_text=new_answer_text,
        explanation_html=f"<p>{new_analysis}</p>" if new_analysis else "",
        explanation_text=new_analysis,
        difficulty_band=old_q.difficulty_band,
        difficulty_manual=old_q.difficulty_manual,
        difficulty_effective=old_q.difficulty_effective,
        cognitive_level=old_q.cognitive_level,
        source_type=QuestionSourceType.AI_GENERATED,
        status=QuestionStatus.DRAFT,
        created_by_id=operator_id,
    )

    # 若为选择题且返回了 options，创建选项
    raw_opts = raw.get("options") or {}
    created_opts: list[dict[str, Any]] = []
    if isinstance(raw_opts, dict) and raw_opts:
        ans_val = str(raw.get("answer") or "").upper()
        for idx, (lbl, txt) in enumerate(raw_opts.items(), start=1):
            label_s = str(lbl).strip().upper()[:5]
            txt_s = str(txt or "").strip()
            is_corr = label_s in ans_val
            QuestionOption.objects.create(
                org_id=org_id,
                question=new_q,
                label=label_s,
                content_html=f"<p>{txt_s}</p>",
                content_text=txt_s,
                sort_order=idx,
                is_correct=is_corr,
            )
            created_opts.append({"label": label_s, "content_text": txt_s, "is_correct": is_corr})

    # 继承母题知识点
    if kp_links:
        QuestionKnowledge.objects.bulk_create([
            QuestionKnowledge(
                org_id=org_id,
                question=new_q,
                knowledge_node_id=kl.knowledge_node_id,
                weight=kl.weight,
                is_primary=kl.is_primary,
            )
            for kl in kp_links
        ])

    # 建立 VARIANT 关系
    QuestionRelation.objects.create(
        org_id=org_id,
        from_question=old_q,
        to_question=new_q,
        relation=QuestionRelationType.VARIANT,
    )

    return {
        "new_question_id": new_q.id,
        "status": str(new_q.status),
        "source_type": str(new_q.source_type),
        "question_type": str(new_q.type),
        "stem": new_stem,
        "options": created_opts,
        "answer": raw.get("answer"),
        "analysis": new_analysis,
        "figure_spec": figure_spec,
        "orig_question": {
            "id": old_q.id,
            "stem": old_q.stem_text or old_q.stem_html,
            "options": [{"label": o.label, "content_text": o.content_text} for o in old_opts],
            "answer": old_q.answer,
            "analysis": old_q.explanation_text or "",
        },
    }


def compute_blueprint_table(*, org_id: int, paper_id: int) -> dict[str, Any]:
    """纯确定性计算试卷双向细目表（知识点 × 题型 × 难度，多知识点按权重均分分值）。"""
    from apps.questionbank.models import QuestionKnowledge

    paper = Paper.objects.for_org(org_id).filter(pk=paper_id).first()
    if paper is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"试卷 {paper_id} 不存在")

    items = list(
        PaperItem.objects.for_org(org_id)
        .filter(paper_id=paper_id)
        .select_related("question")
        .order_by("seq")
    )
    qids = [it.question_id for it in items if it.question_id]
    q_nodes: dict[int, list[tuple[int, str]]] = {}
    if qids:
        for qid, nid, nname in (
            QuestionKnowledge.objects.for_org(org_id)
            .filter(question_id__in=qids, knowledge_node_id__isnull=False)
            .select_related("knowledge_node")
            .values_list("question_id", "knowledge_node_id", "knowledge_node__name")
        ):
            q_nodes.setdefault(qid, []).append((nid, nname or f"知识点#{nid}"))

    type_totals: dict[str, dict[str, Any]] = {}
    diff_totals: dict[str, dict[str, Any]] = {}
    node_matrix: dict[str, dict[str, Any]] = {}
    total_score = 0.0

    for it in items:
        snap = it.snapshot_json or {}
        qtype = str(snap.get("type") or (it.question.type if it.question else "OTHER"))
        sc = float(it.score or 0)
        total_score += sc
        diff_band = str((it.question.difficulty_band if it.question else "") or snap.get("difficulty_band") or "UNKNOWN")

        tt = type_totals.setdefault(qtype, {"type": qtype, "label": _DEFAULT_TYPE_LABELS.get(qtype, qtype), "count": 0, "score": 0.0})
        tt["count"] += 1
        tt["score"] = round(tt["score"] + sc, 2)

        dt = diff_totals.setdefault(diff_band, {"band": diff_band, "count": 0, "score": 0.0})
        dt["count"] += 1
        dt["score"] = round(dt["score"] + sc, 2)

        nodes = q_nodes.get(it.question_id) or [(0, "未标注知识点")]
        share = sc / len(nodes)
        for nid, nname in nodes:
            key = str(nid)
            row = node_matrix.setdefault(key, {
                "node_id": nid,
                "node_name": nname,
                "by_type": {},
                "total_count": 0,
                "total_score": 0.0,
            })
            cell = row["by_type"].setdefault(qtype, {"count": 0, "score": 0.0})
            cell["count"] += 1
            cell["score"] = round(cell["score"] + share, 2)
            row["total_count"] += 1
            row["total_score"] = round(row["total_score"] + share, 2)

    rows = sorted(node_matrix.values(), key=lambda r: (-r["total_score"], r["node_id"]))
    return {
        "paper_id": paper.id,
        "title": paper.title,
        "total_items": len(items),
        "total_score": round(total_score, 2),
        "type_totals": list(type_totals.values()),
        "difficulty_totals": list(diff_totals.values()),
        "rows": rows,
        "ai_design_summary": (paper.compose_rationale or {}).get("ai_design_summary"),
    }


def explain_paper_design(
    *,
    org_id: int,
    paper_id: int,
    operator_id: int | None = None,
) -> dict[str, Any]:
    """基于双向细目表生成《试卷命题说明与预期评价》，并持久化到 `compose_rationale`。"""
    paper = Paper.objects.for_org(org_id).filter(pk=paper_id).first()
    if paper is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=f"试卷 {paper_id} 不存在")

    bp = compute_blueprint_table(org_id=org_id, paper_id=paper_id)
    if bp["total_items"] == 0:
        raise ValidationFailed(detail="当前试卷暂无题目，无法生成命题说明")

    type_txt = "；".join(f"{t['label']} {t['count']} 题({t['score']} 分)" for t in bp["type_totals"])
    diff_txt = "；".join(f"{d['band']} {d['count']} 题({d['score']} 分)" for d in bp["difficulty_totals"])
    node_txt = "；".join(f"{r['node_name']}({r['total_score']} 分)" for r in bp["rows"][:8])
    summary_text = (
        f"总题数 {bp['total_items']} 题，总分 {bp['total_score']} 分。\n"
        f"题型分布：{type_txt}\n"
        f"难度分布：{diff_txt}\n"
        f"核心考点分布：{node_txt}"
    )

    fp = hashlib.sha256(summary_text.encode("utf-8")).hexdigest()[:16]
    raw = _invoke_paper_ai(
        task="explain_paper_design",
        org_id=org_id,
        operator_id=operator_id,
        raw_data={
            "title": paper.title,
            "subject": paper.subject or (paper.course.name if paper.course else ""),
            "purpose": str(paper.purpose),
            "blueprint_summary": summary_text,
        },
        idempotency_key=f"explain_paper_design:{paper.id}:{fp}",
        max_cost_yuan=Decimal("1.00"),
        business_type="paper",
        business_id=paper.id,
    )

    result_obj = {
        "source": "AI",
        "fingerprint": fp,
        "design_summary": str(raw.get("design_summary") or ""),
        "teaching_suggestions": [str(x) for x in (raw.get("teaching_suggestions") or [])],
    }
    rationale = dict(paper.compose_rationale or {})
    rationale["ai_design_summary"] = result_obj
    paper.compose_rationale = rationale
    paper.save(update_fields=["compose_rationale", "updated_at"])
    return result_obj
