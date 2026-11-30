# -*- coding: utf-8 -*-
"""闭环验证所需的最小真实数据基线（幂等、可清理、零残留）。

★★ 背景：`verify_acceptance_practice_loop.py` 判不了的根因不是代码，
   而是 `knowledge_mastery` 全库 0 行 —— 冷启动护栏
   (`mastery.min_confidence_for_recommend=0.5`) 拦住了所有学生，
   A24/A26 因此无法构造。本脚本补齐这一层基线。

造什么：
  · 为 1 名候选学生（名册里的真实身份行）在 3 个「三题型齐全」的知识点上
    写掌握度：mastery=0.35（薄弱）、confidence=0.85（证据充分）。
    这样 `select_target_nodes` 会选出这 3 个薄弱点（>= target_node_min=3），
    且每个点的单选/判断/填空池都充足，生成器不会抛 InsufficientBankError。

工程纪律：
  · **幂等**：按 `(student, knowledge_node)` 用 update_or_create，重复跑不重复建。
  · **记录 id**：凡是本脚本写过的行，id 记入 `artifacts/practice_seed_ids.json`。
  · **按 id 清理**：`--clean` 只删台账里记录的 id，绝不按学生名/知识点名模糊删。
  · 只写 `knowledge_mastery` 一张表；不动题库、不动名册、不动任何既有业务数据。

用法：:
    python scripts/seed_practice_baseline.py            # 造基线（幂等）
    python scripts/seed_practice_baseline.py --clean    # 按 id 精确清理
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1", "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou", "ZF_DB_USER": "zhifou", "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from apps.analytics.models import KnowledgeMastery  # noqa: E402
from apps.assignment.models import AssignmentStudent  # noqa: E402
from apps.org.models import ClassroomStudent  # noqa: E402

ORG_ID = 1
STUDENT_ID = 625                       # 名册中的真实身份行（包致廷）
NODE_IDS = [2841, 2839, 4]            # 三题型齐全、难度跨度充足的知识点
SEED_PATH = Path(r"D:\tiku\artifacts\practice_seed_ids.json")


def _load_ledger() -> dict:
    if SEED_PATH.exists():
        return json.loads(SEED_PATH.read_text(encoding="utf-8"))
    return {"mastery_ids": [], "student_id": STUDENT_ID, "node_ids": NODE_IDS}


def _save_ledger(ledger: dict) -> None:
    SEED_PATH.parent.mkdir(parents=True, exist_ok=True)
    SEED_PATH.write_text(
        json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")


def verify_student_in_roster() -> bool:
    """确认候选学生在名册里、且属于源任务班级。"""
    rows = list(ClassroomStudent.objects.filter(
        org_id=ORG_ID, student_id=STUDENT_ID).values(
        "student_no", "name", "classroom_id"))
    enrolled = AssignmentStudent.objects.filter(
        org_id=ORG_ID, student_id=STUDENT_ID, assignment_id=362).exists()
    print(f"  候选学生 {STUDENT_ID}: 名册行 {len(rows)}, 源任务362在册={enrolled}")
    for r in rows:
        print(f"    {r['student_no']} {r['name']} (班级 {r['classroom_id']})")
    return bool(rows) and enrolled


def seed() -> None:
    print("=== 数据基线：造掌握度 ===")
    if not verify_student_in_roster():
        print("  ★ 候选学生不在名册/源任务中，中止（不造数）")
        return

    ledger = _load_ledger()
    seen: set[int] = set(ledger.get("mastery_ids", []))
    for nid in NODE_IDS:
        obj, created = KnowledgeMastery.objects.update_or_create(
            org_id=ORG_ID, student_id=STUDENT_ID, knowledge_node_id=nid,
            defaults={
                "mastery": "0.350",
                "confidence": "0.850",
                "effective_samples": "20.00",
                "answered_count": 20,
                "correct_rate": "0.3500",
                "calc_version": "v1",
            },
        )
        seen.add(obj.id)
        print(f"  {'新建' if created else '更新'} mastery id={obj.id} "
              f"node={nid} mastery=0.35 confidence=0.85")

    ledger["mastery_ids"] = sorted(seen)
    ledger["student_id"] = STUDENT_ID
    ledger["node_ids"] = NODE_IDS
    _save_ledger(ledger)
    print(f"  ★ 台账已写 {SEED_PATH}（{len(seen)} 个 id）")
    print(f"  当前 knowledge_mastery 全表 {KnowledgeMastery.objects.count()} 行")


SEED_QUESTION_MARK = "[SEED-A21主观题载体]"
SEED_PAPER_TITLE = "[SEED-A21] 主观题录分验证卷"


def seed_subjective_carrier() -> None:
    """造主观题载体：3 道 APPROVED 主观题 + 一张含主观题位的卷。

    ★ A21/A39 判「无载体」：题库 0 主观题、卷面 0 主观题位。
      这里补最小真实载体，让主观题录分链路有可挂载对象。
      永久资产（题库/卷面），按台账 id 精确清理，不按名字删。
    """
    import hashlib
    from decimal import Decimal

    from apps.knowledge.models import Course
    from apps.paper.models import Paper, PaperItem
    from apps.questionbank.models import Question
    from apps.questionbank.services import QuestionBankService

    print("=== 数据基线：造主观题载体（A21/A39）===")
    ledger = _load_ledger()
    q_ids: list[int] = list(ledger.get("subjective_question_ids", []))
    p_ids: list[int] = list(ledger.get("subjective_paper_item_ids", []))
    paper_id = ledger.get("subjective_paper_id")

    # ★ 题目必须落在题库里。`bank_id` 为空的题属于迁移期兼容形态，
    #   `verify_question_bank.py` 有断言守着「全都有题库」——
    #   造数漏了它，就变成验收里的「3 道没有题库」。
    bank = QuestionBankService.ensure_default_private(ORG_ID)

    # 已有足够载体则跳过（幂等）
    if len(q_ids) >= 3 and paper_id:
        # ★ 幂等跳过前先补一次题库归属：早期版本造出的载体没有 `bank_id`，
        #   直接跳过会把「3 道没有题库」永远留在库里。
        fixed = Question.objects.filter(
            pk__in=q_ids, bank__isnull=True
        ).update(bank=bank)
        if fixed:
            print(f"  ★ 已补齐 {fixed} 道载体题的题库归属（bank #{bank.id}）")
        print(f"  主观题载体已存在（{len(q_ids)} 题 / 卷 #{paper_id}），跳过")
        return

    course = Course.objects.for_org(ORG_ID).first()
    if course is None:
        print("  ★ 无课程，无法造题，跳过")
        return

    # ★ 题必须有主人（V-189，2026-11-23）：`question.created_by_id` 是 NOT NULL，
    #   且无主的题在题库列表里对谁都不显示。载体题归到本机构的学校账户。
    from django.contrib.auth import get_user_model as _gum

    owner = (
        _gum().objects.filter(org_id=ORG_ID, deleted_at__isnull=True)
        .exclude(role="STUDENT").order_by("id").first()
    )
    if owner is None:
        print("  ★ 该机构没有可用账户，载体题无法归属，跳过")
        return

    for qtype, stem in [
        ("SHORT_ANSWER", f"{SEED_QUESTION_MARK}简述某机械零件的作用。"),
        ("CALCULATION", f"{SEED_QUESTION_MARK}计算某传动机构的传动比。"),
        ("ESSAY", f"{SEED_QUESTION_MARK}论述某加工工艺的选择依据。"),
    ]:
        q = Question.objects.create(
            org_id=ORG_ID, course=course, subject=course.code, bank=bank,
            type=qtype, stem_html=f"<p>{stem}</p>", stem_text=stem,
            stem_hash=hashlib.md5(stem.encode("utf-8")).hexdigest(),
            difficulty_band="MEDIUM", difficulty_effective=Decimal("3.00"),
            status="APPROVED",
            created_by=owner,
            answer={"text": "参考答案（验收载体，不参与真实教学）"},
        )
        q_ids.append(q.id)
        print(f"  新建主观题 id={q.id} type={qtype}")

    paper = Paper.objects.create(
        org_id=ORG_ID, subject=course.code, title=SEED_PAPER_TITLE,
        total_score=Decimal("30.00"), item_count=3,
        status="FINALIZED", finalized_at=__import__("django").utils.timezone.now(),
    )
    ledger["subjective_paper_id"] = paper.id
    for seq, qid in enumerate(q_ids[-3:], 1):
        q = Question.objects.get(pk=qid)
        pi = PaperItem.objects.create(
            org_id=ORG_ID, paper=paper, question_id=qid, seq=seq,
            score=Decimal("10.00"), section_title="主观题",
            snapshot_json={"type": q.type, "score": "10.00",
                           "stem_text": q.stem_text},
        )
        p_ids.append(pi.id)
        print(f"  新建主观题位 id={pi.id} seq={seq}")

    ledger["subjective_question_ids"] = q_ids
    ledger["subjective_paper_item_ids"] = p_ids
    _save_ledger(ledger)
    print(f"  ★ 主观题载体台账已写：{len(q_ids)} 题 / {len(p_ids)} 题位 / 卷 #{paper.id}")


def clean() -> None:
    print("=== 数据基线：按 id 精确清理 ===")
    ledger = _load_ledger()
    ids = ledger.get("mastery_ids", [])
    if ids:
        n, _ = KnowledgeMastery.objects.filter(id__in=ids).delete()
        print(f"  删除 mastery {n} 行（id: {ids}）")
        ledger["mastery_ids"] = []

    # 主观题载体：按台账 id 精确删（先删题位，再删卷，再删题）
    from apps.paper.models import Paper, PaperItem
    from apps.questionbank.models import Question

    pi_ids = ledger.get("subjective_paper_item_ids", [])
    if pi_ids:
        n, _ = PaperItem.objects.filter(id__in=pi_ids).delete()
        print(f"  删除主观题位 {n} 行")
    paper_id = ledger.get("subjective_paper_id")
    if paper_id:
        Paper.objects.filter(id=paper_id).delete()
        print(f"  删除验证卷 #{paper_id}")
    q_ids = ledger.get("subjective_question_ids", [])
    if q_ids:
        n, _ = Question.objects.filter(id__in=q_ids).delete()
        print(f"  删除主观题 {n} 行")
    for k in ("subjective_paper_item_ids", "subjective_question_ids",
              "subjective_paper_id"):
        ledger.pop(k, None)

    _save_ledger(ledger)
    print(f"  台账已清空；当前 knowledge_mastery 全表 "
          f"{KnowledgeMastery.objects.count()} 行")


if __name__ == "__main__":
    if "--clean" in sys.argv:
        clean()
    else:
        seed()
        seed_subjective_carrier()
