"""Phase 3–4 组卷 AI 辅助与等值/去重/细目表升级端到端验证脚本。"""

from __future__ import annotations

import json
import os
import sys
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.billing import services as billing  # noqa: E402
from apps.ai.models import AICallLog  # noqa: E402
from apps.ai import prompts as P  # noqa: E402
from apps.ai.prompts import PROMPT_SCENES, scene_key  # noqa: E402
from apps.ai.providers import EchoProvider, clear_registry, register  # noqa: E402
from apps.analytics.models import KnowledgeMastery  # noqa: E402
from apps.common.constants import (  # noqa: E402
    Difficulty,
    QuestionRelationType,
    QuestionSourceType,
    QuestionStatus,
    QuestionType,
)
from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from apps.org.models import Classroom, ClassroomStudent, Org  # noqa: E402

User = get_user_model()
from apps.paper.ai_assist import (  # noqa: E402
    audit_paper_semantics,
    compute_blueprint_table,
    explain_paper_design,
    generate_variant_question,
    plan_paper_blueprint,
)
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.paper.selectors import PaperSelector  # noqa: E402
from apps.paper.services import PaperService  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionKnowledge,
    QuestionOption,
    QuestionRelation,
)

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name} -- {detail}")


def main() -> int:
    uid = uuid.uuid4().hex[:8]
    org = None
    try:
        org = Org.objects.create(name=f"P34验证机构-{uid}")
        teacher = User.objects.create_user(
            username=f"p34_t_{uid}", password="x", role="TEACHER", org=org
        )
        student = User.objects.create_user(
            username=f"p34_s_{uid}", password="x", role="STUDENT", org=org
        )
        cls = Classroom.objects.create(org=org, name=f"机加工1班-{uid}")
        ClassroomStudent.objects.create(org=org, classroom=cls, student=student)

        course = Course.objects.create(org=org, name=f"机械基础-{uid}", code=f"JX-{uid}")
        chap = Chapter.objects.create(org=org, course=course, name="第一章", seq=1, code="C1", subject=course.name)
        task = Task.objects.create(org=org, course=course, chapter=chap, name="任务一", seq=1, code="T1")
        node_a = KnowledgeNode.objects.create(
            org=org, course=course, task=task, code=f"N1-{uid}", name="齿轮啮合"
        )
        node_b = KnowledgeNode.objects.create(
            org=org, course=course, task=task, code=f"N2-{uid}", name="键连接"
        )

        # 造 12 道可用单选题（各 6 道挂 node_a / node_b），其中 1 道 DRAFT（归因可见）
        import hashlib
        qs = []
        for idx in range(12):
            stem = f"P34测试题{idx}"
            q = Question.objects.create(
                org=org,
                course=course,
                subject=course.name,
                type=QuestionType.SINGLE_CHOICE,
                stem_html=f"<p>{stem}</p>",
                stem_text=stem,
                stem_hash=hashlib.md5(stem.encode("utf-8")).hexdigest(),
                answer={"correct": ["A"]},
                answer_text="A",
                explanation_text="解析",
                difficulty_band=Difficulty.MEDIUM,
                difficulty_effective=3.0,
                status=QuestionStatus.APPROVED,
                created_by=teacher,
            )
            QuestionOption.objects.create(
                org=org, question=q, label="A", content_html="对", content_text="对", sort_order=1, is_correct=True
            )
            QuestionOption.objects.create(
                org=org, question=q, label="B", content_html="错", content_text="错", sort_order=2, is_correct=False
            )
            QuestionKnowledge.objects.create(
                org=org, question=q, knowledge_node=node_a if idx < 6 else node_b, is_primary=True
            )
            qs.append(q)

        # 1 道 DRAFT 私有题用于沉睡题库归因
        Question.objects.create(
            org=org, course=course, subject=course.name,
            type=QuestionType.SINGLE_CHOICE, stem_html="<p>草稿</p>", stem_text="草稿",
            stem_hash=hashlib.md5("草稿".encode("utf-8")).hexdigest(),
            answer={"correct": ["A"]}, status=QuestionStatus.DRAFT, created_by=teacher,
        )

        # 学情掌握度：node_a 极弱（0.25），node_b 良好（0.85）
        KnowledgeMastery.objects.create(
            org=org, student=student, knowledge_node=node_a,
            mastery=0.25, confidence=0.8, effective_samples=5,
        )
        KnowledgeMastery.objects.create(
            org=org, student=student, knowledge_node=node_b,
            mastery=0.85, confidence=0.8, effective_samples=5,
        )

        # 给教师个人账户充值（AIOrchestrator 扣个人账户）
        from decimal import Decimal
        billing.ensure_account(org.id, teacher.id)
        billing.adjust(
            org_id=org.id, user_id=teacher.id, delta=Decimal("100.00"),
            remark="P34测试充值", idempotency_key=f"p34_grant:{org.id}:{teacher.id}",
        )

        # 1. 沉睡题库归因
        summ = PaperSelector.candidates_summary(org.id, course_id=course.id)
        check(
            "candidates_summary 含新归因字段",
            summ["blocked_summary"].get("draft_count", 0) >= 1
            and "unconfirmed_figure_count" in summ["blocked_summary"]
            and "unmarked_difficulty_count" in summ["blocked_summary"],
            str(summ["blocked_summary"]),
        )

        # 2. 4 个新 Prompt 模板零缺失变量渲染
        from apps.ai.models import AIPromptTemplate, PromptTemplateStatus
        P.invalidate()
        for task_name, payload in [
            ("plan_paper_blueprint", {
                "subject": course.name, "purpose": "QUIZ", "intent": "期中测验",
                "total_count": 6, "total_score": 12, "supply_context": "单选12", "mastery_context": "无",
            }),
            ("audit_paper_semantics", {
                "title": "测试卷", "subject": course.name, "purpose": "QUIZ", "items_text": "1. 题干",
            }),
            ("generate_variant_question", {
                "subject": course.name, "question_type": "SINGLE_CHOICE", "difficulty": "MEDIUM",
                "knowledge_nodes": "齿轮啮合", "stem": "原题", "options": "A. 1", "answer": "A", "analysis": "解",
            }),
            ("explain_paper_design", {
                "title": "测试卷", "subject": course.name, "purpose": "QUIZ", "blueprint_summary": "10题100分",
            }),
        ]:
            tpl = AIPromptTemplate.objects.get(
                org__isnull=True, status=PromptTemplateStatus.ACTIVE, key=scene_key(task_name)
            )
            ctx_vars = P.build_context(
                task=task_name,
                payload_data=payload,
                output_schema=tpl.output_schema,
                glossary=tpl.glossary,
                few_shot=tpl.few_shot,
                extra={"org_name": org.name, "grade_band": tpl.grade_band, "subject": course.name},
            )
            rendered = P.render_template(tpl, ctx_vars)
            check(f"Prompt 模板 {task_name} 渲染无缺失变量", not rendered.missing, str(rendered.missing))

        # 3. DIAGNOSIS 学情加权 + exclude_recent_days 软去重
        p1 = PaperService.create_paper(
            org_id=org.id, course_id=course.id, title="诊断卷A",
            compose_mode="DIAGNOSIS",
            compose_config={
                "sections": [{"type": "SINGLE_CHOICE", "title": "单选", "count": 4, "score_each": 5, "difficulty_range": [1, 5]}],
                "classroom_id": cls.id,
                "kp_max": 4,
            },
            created_by_id=teacher.id,
        )
        res1 = PaperService.compose_by_rule(org_id=org.id, paper_id=p1.id, operator_id=teacher.id)
        p1.refresh_from_db()
        check(
            "DIAGNOSIS 组卷写回 classroom target_nodes",
            len((p1.compose_rationale or {}).get("target_nodes", [])) >= 1,
            str(p1.compose_rationale),
        )
        p1_qids = set(PaperItem.objects.filter(paper=p1).values_list("question_id", flat=True))

        p2 = PaperService.create_paper(
            org_id=org.id, course_id=course.id, title="去重卷",
            compose_mode="RULE",
            compose_config={
                "sections": [{"type": "SINGLE_CHOICE", "title": "单选", "count": 4, "score_each": 5, "difficulty_range": [1, 5]}],
                "exclude_recent_days": 30,
            },
            created_by_id=teacher.id,
        )
        PaperService.compose_by_rule(org_id=org.id, paper_id=p2.id, operator_id=teacher.id)
        p2_qids = set(PaperItem.objects.filter(paper=p2).values_list("question_id", flat=True))
        check("exclude_recent_days=30 避开近期已出题", len(p1_qids & p2_qids) < 4, f"overlap={p1_qids & p2_qids}")

        # 4. 等值 B 卷生成
        b_res = PaperService.generate_variant_paper(
            org_id=org.id, paper_id=p1.id, variant_label="B", created_by_id=teacher.id
        )
        check(
            "generate_variant_paper 成功生成 B 卷且尽量替换",
            b_res["paper_id"] != p1.id and b_res["replaced_count"] >= 1,
            str(b_res),
        )

        # 5. 注入 EchoProvider 测试 AI 辅助函数（含层级范围识别与范围内余量钳位）
        clear_registry()
        register(EchoProvider(script=[
            # 5a: plan_paper_blueprint（整门课）
            json.dumps({
                "type_counts": {"SINGLE_CHOICE": 4, "CALCULATION": 99},
                "difficulty_mix": {"easy": 0.2, "medium": 0.6, "hard": 0.2},
                "focus_node_ids": [node_a.id, 99999999],
                "exclude_recent_days": 14,
                "rationale": "聚焦齿轮啮合薄弱点",
            }, ensure_ascii=False),
            # 5a-2: plan_paper_blueprint（通过 focus_chapter_ids 自动展开整章）
            json.dumps({
                "type_counts": {"SINGLE_CHOICE": 10},
                "difficulty_mix": {"easy": 0.3, "medium": 0.5, "hard": 0.2},
                "focus_chapter_ids": [chap.id],
                "focus_node_ids": [],
                "exclude_recent_days": 30,
                "rationale": "针对第一章进行全面测试",
            }, ensure_ascii=False),
            # 5a-3: plan_paper_blueprint（前端预选 node_a，仅6题可用）
            json.dumps({
                "type_counts": {"SINGLE_CHOICE": 10},
                "difficulty_mix": {"easy": 0.3, "medium": 0.5, "hard": 0.2},
                "focus_node_ids": [],
                "exclude_recent_days": 30,
                "rationale": "仅在预选知识点内出题",
            }, ensure_ascii=False),
            # 5b: audit_paper_semantics
            json.dumps({
                "overall_score": 92,
                "summary": "整体结构均衡，无明显前后泄密。",
                "findings": [
                    {
                        "severity": "LOW",
                        "issue_type": "DUPLICATE",
                        "item_orders": [1, 2],
                        "message": "前两题表述略接近",
                        "suggestion": "可微调第2题条件",
                    }
                ],
            }, ensure_ascii=False),
            # 5c: generate_variant_question
            json.dumps({
                "stem": "变式：某标准直齿圆柱齿轮 m=3mm，求分度圆齿距（ ）",
                "options": {"A": "9.42mm", "B": "6mm", "C": "3mm", "D": "12mm"},
                "answer": "A",
                "analysis": "p = pi * m = 9.42mm",
                "figure_spec": "",
            }, ensure_ascii=False),
            # 5d: explain_paper_design
            json.dumps({
                "design_summary": "本卷共4题20分，重点覆盖齿轮啮合与键连接。",
                "teaching_suggestions": ["讲评重点强调模数与分度圆计算"],
            }, ensure_ascii=False),
        ]))

        bp_plan = plan_paper_blueprint(
            org_id=org.id, course_id=course.id, intent="期中测验",
            classroom_id=cls.id, operator_id=teacher.id,
        )
        check(
            "AI 蓝图钳位题库配额与课程知识点",
            bp_plan["type_counts"].get("SINGLE_CHOICE") == 4
            and "CALCULATION" not in bp_plan["type_counts"]
            and bp_plan["focus_node_ids"] == [node_a.id],
            str(bp_plan),
        )

        bp_chap = plan_paper_blueprint(
            org_id=org.id, course_id=course.id, intent="对第一章进行测试",
            operator_id=teacher.id,
        )
        check(
            "AI 蓝图识别 focus_chapter_ids 并展开整章知识点",
            bp_chap["focus_chapter_ids"] == [chap.id]
            and set(bp_chap["focus_node_ids"]) == {node_a.id, node_b.id}
            and bp_chap["type_counts"].get("SINGLE_CHOICE") == 10,
            str(bp_chap),
        )

        bp_preset = plan_paper_blueprint(
            org_id=org.id, course_id=course.id, intent="仅测预选范围",
            node_ids=[node_a.id], operator_id=teacher.id,
        )
        check(
            "AI 蓝图按预选 node_ids 范围内真实余量钳位（10->6）",
            bp_preset["focus_node_ids"] == [node_a.id]
            and bp_preset["type_counts"].get("SINGLE_CHOICE") == 6,
            str(bp_preset),
        )

        # 语义审卷 + 指纹幂等（第二次不增加 AICallLog）
        logs_before = AICallLog.objects.filter(org_id=org.id, task="audit_paper_semantics").count()
        audit1 = audit_paper_semantics(org_id=org.id, paper_id=p1.id, operator_id=teacher.id)
        audit2 = audit_paper_semantics(org_id=org.id, paper_id=p1.id, operator_id=teacher.id)
        logs_after = AICallLog.objects.filter(org_id=org.id, task="audit_paper_semantics").count()
        check(
            "AI 语义审卷返回且同指纹幂等命中不重复扣费",
            audit1["source"] == "AI" and audit1["fingerprint"] == audit2["fingerprint"] and (logs_after - logs_before) == 1,
            f"before={logs_before} after={logs_after}",
        )

        # AI 变式题生成 + DRAFT 落库 + VARIANT 关系 + 审定后替换
        first_item = PaperItem.objects.filter(paper=p1).order_by("seq").first()
        var_res = generate_variant_question(
            org_id=org.id, paper_id=p1.id, item_id=first_item.id, operator_id=teacher.id
        )
        new_q = Question.objects.get(pk=var_res["new_question_id"])
        rel_exists = QuestionRelation.objects.filter(
            org=org, from_question=first_item.question, to_question=new_q, relation=QuestionRelationType.VARIANT
        ).exists()
        check(
            "AI 变式题严格 DRAFT + AI_GENERATED + VARIANT",
            new_q.status == QuestionStatus.DRAFT
            and new_q.source_type == QuestionSourceType.AI_GENERATED
            and rel_exists,
            f"status={new_q.status} src={new_q.source_type} rel={rel_exists}",
        )

        new_q.status = QuestionStatus.APPROVED
        new_q.save(update_fields=["status"])
        rep_res = PaperService.replace_item(
            org_id=org.id, paper_id=p1.id, item_id=first_item.id,
            operator_id=teacher.id, target_question_id=new_q.id, match_reason_override="AI 变式替换",
        )
        check("审定后 target_question_id 精准替换入卷", rep_res["new_question_id"] == new_q.id, str(rep_res))

        # 双向细目表 + AI 命题说明
        bp_tbl = compute_blueprint_table(org_id=org.id, paper_id=p1.id)
        des_res = explain_paper_design(org_id=org.id, paper_id=p1.id, operator_id=teacher.id)
        p1.refresh_from_db()
        check(
            "双向细目表与 AI 命题说明写回 compose_rationale",
            bp_tbl["total_items"] == 4
            and abs(bp_tbl["total_score"] - 20.0) < 0.01
            and bool((p1.compose_rationale or {}).get("ai_design_summary", {}).get("design_summary")),
            str(des_res),
        )

        # 6. DRF API 冒烟（blueprint-table GET）
        client = APIClient()
        client.force_authenticate(user=teacher)
        r = client.get(f"/api/v1/papers/{p1.id}/blueprint-table/")
        check("GET /api/v1/papers/{id}/blueprint-table/ 返回 200", r.status_code == 200, str(r.status_code))

        # 7. 填空题按每空定分（2空 + 3空按 score_each=2 => 4.00 + 6.00 = 10.00）
        from apps.paper.serializers import PaperItemSerializer

        fb1 = Question.objects.create(
            org=org, course=course, subject=course.name, type=QuestionType.FILL_BLANK,
            stem_html="<p>填空1____和____</p>", stem_text="填空1____和____",
            stem_hash=hashlib.md5("fb1".encode()).hexdigest(),
            answer={"blanks": [{"index": 1, "accepted": ["a"]}, {"index": 2, "accepted": ["b"]}]},
            status=QuestionStatus.APPROVED, created_by=teacher,
        )
        fb2 = Question.objects.create(
            org=org, course=course, subject=course.name, type=QuestionType.FILL_BLANK,
            stem_html="<p>填空2____、____、____</p>", stem_text="填空2____、____、____",
            stem_hash=hashlib.md5("fb2".encode()).hexdigest(),
            answer={"blanks": [
                {"index": 1, "accepted": ["x"]},
                {"index": 2, "accepted": ["y"]},
                {"index": 3, "accepted": ["z"]},
            ]},
            status=QuestionStatus.APPROVED, created_by=teacher,
        )
        QuestionKnowledge.objects.create(org=org, question=fb1, knowledge_node=node_a, is_primary=True)
        QuestionKnowledge.objects.create(org=org, question=fb2, knowledge_node=node_b, is_primary=True)
        p_fb = PaperService.create_paper(
            org_id=org.id, course_id=course.id, title="填空按空计分卷",
            compose_mode="RULE",
            compose_config={
                "sections": [{"type": "FILL_BLANK", "title": "填空", "count": 2, "score_each": 2, "difficulty_range": [1, 5]}],
            },
            created_by_id=teacher.id,
        )
        fb_res = PaperService.compose_by_rule(org_id=org.id, paper_id=p_fb.id, operator_id=teacher.id)
        fb_items = list(PaperItem.objects.filter(paper=p_fb).order_by("seq"))
        fb_scores = sorted(float(it.score) for it in fb_items)
        fb_blanks = sorted(PaperItemSerializer(it).data["blank_count"] for it in fb_items)
        alloc = PaperService.score_allocation(org_id=org.id, paper_id=p_fb.id, target_total=10)
        check(
            "填空题按每空定分（2空=4分、3空=6分、总空=5空）",
            fb_scores == [4.0, 6.0]
            and fb_blanks == [2, 3]
            and float(fb_res["total_score"]) == 10.0
            and alloc["allocations"][0]["unit"] == "空"
            and alloc["allocations"][0]["count"] == 5,
            f"scores={fb_scores} blanks={fb_blanks} alloc={alloc.get('allocations')}",
        )

        # 8. 填空题按大题总分 + 每空分值弹性凑空（参考 5 题，但只有 4 题=2+2+3+3=10 空）
        fb3 = Question.objects.create(
            org=org, course=course, subject=course.name, type=QuestionType.FILL_BLANK,
            stem_html="<p>填空3____和____</p>", stem_text="填空3____和____",
            stem_hash=hashlib.md5("fb3".encode()).hexdigest(),
            answer={"blanks": [{"index": 1, "accepted": ["p"]}, {"index": 2, "accepted": ["q"]}]},
            status=QuestionStatus.APPROVED, created_by=teacher,
        )
        fb4 = Question.objects.create(
            org=org, course=course, subject=course.name, type=QuestionType.FILL_BLANK,
            stem_html="<p>填空4____、____、____</p>", stem_text="填空4____、____、____",
            stem_hash=hashlib.md5("fb4".encode()).hexdigest(),
            answer={"blanks": [
                {"index": 1, "accepted": ["u"]},
                {"index": 2, "accepted": ["v"]},
                {"index": 3, "accepted": ["w"]},
            ]},
            status=QuestionStatus.APPROVED, created_by=teacher,
        )
        QuestionKnowledge.objects.create(org=org, question=fb3, knowledge_node=node_a, is_primary=True)
        QuestionKnowledge.objects.create(org=org, question=fb4, knowledge_node=node_b, is_primary=True)

        p_fb_flex = PaperService.create_paper(
            org_id=org.id, course_id=course.id, title="填空总分优先弹性卷",
            compose_mode="RULE",
            compose_config={
                "sections": [{
                    "type": "FILL_BLANK", "title": "三、填空题",
                    "count": 5, "score_each": 2, "target_score": 20,
                    "difficulty_range": [1, 5],
                }],
            },
            created_by_id=teacher.id,
        )
        p_fb_flex.target_total_score = Decimal("20.00")
        p_fb_flex.save(update_fields=["target_total_score"])

        flex_res = PaperService.compose_by_rule(org_id=org.id, paper_id=p_fb_flex.id, operator_id=teacher.id)
        flex_ids_1 = list(PaperItem.objects.filter(paper=p_fb_flex).order_by("seq").values_list("question_id", flat=True))
        PaperService.compose_by_rule(org_id=org.id, paper_id=p_fb_flex.id, operator_id=teacher.id)
        flex_ids_2 = list(PaperItem.objects.filter(paper=p_fb_flex).order_by("seq").values_list("question_id", flat=True))
        check(
            "填空题优先凑准总分 20 分（10 空）并弹性抽 4 题（非 5 题）且同 seed 可复现",
            flex_res["item_count"] == 4
            and float(flex_res["total_score"]) == 20.0
            and flex_res["sections"][0]["total_blanks"] == 10
            and any("实抽 4 题" in w["message"] for w in flex_res["warnings"])
            and flex_ids_1 == flex_ids_2,
            f"res={flex_res}",
        )

        # 不整除校验
        from apps.paper.composer import ComposeConfigError, parse_config
        bad_raised = False
        try:
            parse_config({"sections": [{"type": "FILL_BLANK", "count": 3, "score_each": 2, "target_score": 9}]})
        except ComposeConfigError:
            bad_raised = True
        check("填空题总分不能被每空分值整除时抛出 ComposeConfigError", bad_raised)

        # 配合 B-TOTAL 阻断顺利定稿
        finalized = PaperService.finalize_paper(org_id=org.id, paper_id=p_fb_flex.id, operator_id=teacher.id)
        check("总分精确凑准后 B-TOTAL 顺利通过并定稿成功", finalized.status == "FINALIZED", finalized.status)

    finally:
        clear_registry()
        if org is not None:
            with transaction.atomic():
                PaperItem.objects.filter(org=org).delete()
                Paper.objects.filter(org=org).delete()
                QuestionRelation.objects.filter(org=org).delete()
                QuestionKnowledge.objects.filter(org=org).delete()
                QuestionOption.objects.filter(org=org).delete()
                Question.objects.filter(org=org).delete()
                KnowledgeMastery.objects.filter(org=org).delete()
                KnowledgeNode.objects.filter(org=org).delete()
                Task.objects.filter(org=org).delete()
                Chapter.objects.filter(org=org).delete()
                Course.objects.filter(org=org).delete()
                ClassroomStudent.objects.filter(org=org).delete()
                Classroom.objects.filter(org=org).delete()
                AICallLog.objects.filter(org=org).delete()
                from apps.billing.models import CreditAccount, CreditHold, CreditLedger
                CreditHold._base_manager.filter(account__org=org).delete()
                CreditLedger._base_manager.filter(account__org=org).delete()
                CreditAccount._base_manager.filter(org=org).delete()
                User.objects.filter(org=org).delete()
                org.delete()

    print(f"\nSUMMARY: PASS={PASS} FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
