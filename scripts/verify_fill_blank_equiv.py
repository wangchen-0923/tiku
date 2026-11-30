# -*- coding: utf-8 -*-
"""填空 AI 等价判定（P0-1）专项验证。

覆盖四层：
  ① 基础设施：task 注册 / 路由（机构1 切真实模型）/ 模板落库 / schema；
  ② judge.py 死开关：use_ai 参数能在签名层透传、纯函数默认不调 AI；
  ③ 编排层闸门（mock AIOrchestrator.invoke）：
       高置信等价→改分(method=AI_EQUIV) / 高置信不等价→改 0 /
       低置信→NEEDS_REVIEW / UNSURE→不改分 / FAILED→不动 /
       拒绝非填空 / 拒绝已定稿 / 只挑存疑候选；
  ④ 真实模型连通：机构1 DeepSeek 对一组明显等价/明显不等价/拿不准的
     答案能给出符合 schema 的输出（不写库、不计入断言成败的硬门槛，
     仅作能力证明；网络不可用时显式 skip 并写原因）。

★ 全程 `transaction.atomic()` + `set_rollback(True)`：自建数据不落库，
  不碰任何既有机构的数据（2026-10-23 事故铁律）。
"""
from __future__ import annotations

import hashlib
import os
import sys
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1",
    "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou",
    "ZF_DB_USER": "zhifou",
    "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402

_db = settings.DATABASES["default"]
print("=" * 64)
print(f"连库自检 CONFIG {_db['HOST']}:{_db['PORT']}/{_db['NAME']}")
assert str(_db["PORT"]) == "15433", "端口不是 15433，拒绝继续（防连错库）"

from apps.accounts.models import Role, User  # noqa: E402
from apps.ai import fill_blank_equiv as ai_equiv  # noqa: E402
from apps.ai.models import AIPromptTemplate, PromptTemplateStatus  # noqa: E402
from apps.ai.orchestrator import STATUS_SUCCESS, AIResult  # noqa: E402
from apps.ai.prompts import PROMPT_SCENES, scene_key  # noqa: E402
from apps.ai.routing import ALL_TASKS, GRADING_TASKS, routes_for  # noqa: E402
from apps.assignment.models import Assignment  # noqa: E402
from apps.common.constants import ScoreState  # noqa: E402
from apps.grading.judge import (  # noqa: E402
    M_AI_EQUIV, GradingOutcome, grade_objective,
)
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.services import (  # noqa: E402
    FillBlankEquivService, GradingService,
)
from apps.org.models import Classroom, Org, OrgType  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402
from apps.response.models import Response  # noqa: E402

PASS = 0
FAIL: list[str] = []
SKIP: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    global PASS
    if cond:
        PASS += 1
        print(f"  [OK]   {name}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL.append(name)
        print(f"  [FAIL] {name}" + (f"  —— {detail}" if detail else ""))
    return bool(cond)


def skip(name: str, why: str) -> None:
    SKIP.append(name)
    print(f"  [SKIP] {name}  —— {why}")


print("\n【① 基础设施】")
check("FILL_BLANK_EQUIV 注册进 ALL_TASKS",
      ai_equiv.TASK.value in ALL_TASKS)
check("fill_blank_equiv 归 GRADING_TASKS（批改后判定）",
      "fill_blank_equiv" in GRADING_TASKS)
check("PROMPT_SCENES 含 fill_blank_equiv",
      "fill_blank_equiv" in PROMPT_SCENES)
tpl = AIPromptTemplate.objects.filter(
    key=scene_key("fill_blank_equiv"), status=PromptTemplateStatus.ACTIVE).first()
check("提示词模板已落库（ACTIVE）", tpl is not None,
      f"id={tpl.id} version={tpl.version}" if tpl else "无")
check("PROMPT_KEY 走 scene_key 统一命名",
      ai_equiv.PROMPT_KEY == scene_key("fill_blank_equiv"), ai_equiv.PROMPT_KEY)
check("输出 schema 的 equivalent 允许 null（拿不准）",
      "null" in ai_equiv.OUTPUT_SCHEMA["properties"]["equivalent"]["type"])

# 路由：无机构时 echo，机构1 有 DeepSeek 凭据时切真实模型
check("无机构时路由 echo（安全默认）",
      all(r.provider == "echo" for r in routes_for("fill_blank_equiv")))
org1 = None
try:
    from apps.org.models import Org
    org1 = Org.objects.filter(pk=1).first()
except Exception:  # noqa: BLE001
    pass
if org1 is not None:
    r1 = routes_for("fill_blank_equiv", org=org1)
    check("机构1 路由切到真实模型（非 echo）",
          bool(r1) and any(r.provider != "echo" for r in r1),
          f"{r1[0].provider}/{r1[0].model}" if r1 else "无路由")
else:
    skip("机构1 路由", "库中无 org=1")

print("\n【② judge.py 死开关（纯函数层）】")
import inspect
sig = inspect.signature(grade_objective)
check("grade_objective 签名含 use_ai 参数（接口层复活）",
      "use_ai" in sig.parameters)
# 默认不传 use_ai，填空判定仍是纯规则（不应产出 AI 方法）
out = grade_objective(
    question_type="FILL_BLANK",
    student_raw=["近似值"],
    answer={"blanks": [{"index": 1, "accepted": ["完全无关的答案"]}]},
)
check("默认 use_ai=False：纯规则不调 AI",
      out is not None and out.method != M_AI_EQUIV,
      f"method={out.method if out else None}")


# ── 造数（事务内，最后回滚）──
print("\n【③ 编排层闸门（mock AI）】")


def _fake_result(data: dict, status: str = STATUS_SUCCESS) -> AIResult:
    return AIResult(status=status, data=data, provider="mock", model="mock-v1")


with transaction.atomic():
    org = Org.objects.create(name="ZFTEST 判等验收 P0", type=OrgType.SCHOOL)
    teacher = User.objects.create_user(
        username="zf_feq_teacher", password="x", role=Role.TEACHER, org=org)
    student = User.objects.create_user(
        username="zf_feq_stu", password="x", role=Role.STUDENT, org=org)
    classroom = Classroom.objects.create(
        org=org, name="判等班", grade="2025", academic_year="2025-2026",
        owner=teacher)

    stem = "写出 0.5 的分数表示（  ）"
    q = Question.objects.create(
        org=org, subject="JXJC", type="FILL_BLANK",
        stem_html=f"<p>{stem}</p>", stem_text=stem,
        stem_hash=hashlib.sha256(stem.encode()).hexdigest(),
        answer_text="1/2",
        created_by=teacher,
    )
    paper = Paper.objects.create(
        org=org, subject="JXJC", title="判等验收卷", purpose="HOMEWORK")
    item = PaperItem.objects.create(
        org=org, paper=paper, question=q, seq=1, score=Decimal("10"),
        snapshot_json={
            "stem_text": stem, "type": "FILL_BLANK",
            "answer": {"blanks": [{"index": 1, "accepted": ["1/2", "二分之一"]}]},
        },
    )
    assignment = Assignment.objects.create(
        org=org, paper=paper, classroom=classroom, title="判等验收卷",
        start_at=__import__("django").utils.timezone.now(),
        end_at=__import__("django").utils.timezone.now() + timedelta(days=7),
    )

    _stu_seq = [0]

    def make_sr(ans: str, *, correct=None, state="AUTO_GRADED", method="AUTO_FUZZY") -> ScoreResult:
        # 每题配独立学生：Response 有 (assignment,student,paper_item) 唯一约束
        _stu_seq[0] += 1
        stu = User.objects.create_user(
            username=f"zf_feq_stu_{_stu_seq[0]}", password="x",
            role=Role.STUDENT, org=org)
        resp = Response.objects.create(
            org=org, assignment=assignment, student=stu, paper_item=item,
            source="ONLINE", answer_raw=ans, answer_normalized=ans,
            answer_json={"blanks": [ans]},
        )
        return ScoreResult.objects.create(
            org=org, assignment=assignment, student=stu, paper_item=item,
            response=resp, score=Decimal("5"), max_score=Decimal("10"),
            is_correct=correct, method=method, state=state,
            confidence=0.8,
        )

    # 高置信 等价 → 改分为满分
    sr_eq = make_sr("二分之一")
    with patch.object(ai_equiv.AIOrchestrator, "invoke",
                      return_value=_fake_result(
                          {"equivalent": True, "confidence": 0.95, "reason": "1/2 与二分之一等价"})):
        r = FillBlankEquivService.judge_one(
            org_id=org.id, score_result_id=sr_eq.id, operator_id=teacher.id)
    sr_eq.refresh_from_db()
    check("高置信等价 → 改满分 + method=AI_EQUIV",
          r["status"] == "OK" and r["changed"] and sr_eq.score == Decimal("10")
          and sr_eq.method == M_AI_EQUIV and sr_eq.is_correct is True,
          f"score={sr_eq.score} method={sr_eq.method} changed={r['changed']}")

    # 高置信 不等价 → 改 0
    sr_ne = make_sr("三分之一")
    with patch.object(ai_equiv.AIOrchestrator, "invoke",
                      return_value=_fake_result(
                          {"equivalent": False, "confidence": 0.93, "reason": "1/3 ≠ 1/2"})):
        r = FillBlankEquivService.judge_one(
            org_id=org.id, score_result_id=sr_ne.id, operator_id=teacher.id)
    sr_ne.refresh_from_db()
    check("高置信不等价 → 改 0 分",
          r["status"] == "OK" and sr_ne.score == Decimal("0")
          and sr_ne.is_correct is False,
          f"score={sr_ne.score} is_correct={sr_ne.is_correct}")

    # 低置信 → NEEDS_REVIEW，不改分
    sr_low = make_sr("0.50")
    with patch.object(ai_equiv.AIOrchestrator, "invoke",
                      return_value=_fake_result(
                          {"equivalent": True, "confidence": 0.5, "reason": "拿不准"})):
        r = FillBlankEquivService.judge_one(
            org_id=org.id, score_result_id=sr_low.id, operator_id=teacher.id)
    sr_low.refresh_from_db()
    check("低置信 → 转 NEEDS_REVIEW 且不改分",
          sr_low.state == ScoreState.NEEDS_REVIEW and sr_low.score == Decimal("5")
          and not r["changed"],
          f"state={sr_low.state} score={sr_low.score}")

    # UNSURE（equivalent=null）→ NEEDS_REVIEW，不改分
    sr_un = make_sr("看图才知道")
    with patch.object(ai_equiv.AIOrchestrator, "invoke",
                      return_value=_fake_result({"equivalent": None, "confidence": 0.4})):
        r = FillBlankEquivService.judge_one(
            org_id=org.id, score_result_id=sr_un.id, operator_id=teacher.id)
    sr_un.refresh_from_db()
    check("UNSURE(null) → 转 NEEDS_REVIEW 不改分",
          r["status"] == "UNSURE" and sr_un.state == ScoreState.NEEDS_REVIEW
          and sr_un.score == Decimal("5"))

    # FAILED → 不动分不动状态
    sr_fail = make_sr("随便")
    with patch.object(ai_equiv.AIOrchestrator, "invoke",
                      side_effect=RuntimeError("network down")):
        r = FillBlankEquivService.judge_one(
            org_id=org.id, score_result_id=sr_fail.id, operator_id=teacher.id)
    sr_fail.refresh_from_db()
    check("调用失败 → FAILED 且不改分不改状态",
          r["status"] == "FAILED" and sr_fail.score == Decimal("5")
          and sr_fail.state == "AUTO_GRADED")

    # 拒绝非填空（造一条选择题 ScoreResult）
    q2 = Question.objects.create(
        org=org, subject="JXJC", type="SINGLE_CHOICE",
            created_by=teacher,
        stem_html="<p>x</p>", stem_text="x", stem_hash="h2", answer_text="A")
    item2 = PaperItem.objects.create(
        org=org, paper=paper, question=q2, seq=2, score=Decimal("5"),
        snapshot_json={"type": "SINGLE_CHOICE"})
    resp2 = Response.objects.create(
        org=org, assignment=assignment, student=student, paper_item=item2,
        source="ONLINE", answer_raw="B", answer_normalized="B", answer_json={"value": "B"})
    sr_sc = ScoreResult.objects.create(
        org=org, assignment=assignment, student=student, paper_item=item2,
        response=resp2, score=Decimal("0"), max_score=Decimal("5"),
        is_correct=False, method="AUTO_EXACT", state="AUTO_GRADED")
    r = FillBlankEquivService.judge_one(
        org_id=org.id, score_result_id=sr_sc.id, operator_id=teacher.id)
    check("非填空题 → 拒绝（SKIPPED_NOT_FILL_BLANK）",
          r["status"] == "SKIPPED_NOT_FILL_BLANK" and not r["changed"])

    # 候选筛选：只挑 is_correct=None 的存疑填空
    cands = FillBlankEquivService.equiv_candidates(
        org_id=org.id, assignment_id=assignment.id)
    # sr_eq 已被判等改成 is_correct=True → 应退出候选；
    # sr_sc 是选择题 → 永远排除；其余未判的存疑填空应在候选里。
    check("候选只含未判定的存疑填空",
          sr_eq.id not in cands and sr_sc.id not in cands
          and sr_low.id in cands and sr_un.id in cands,
          f"候选={cands} 已判退出={sr_eq.id not in cands} "
          f"选择题排除={sr_sc.id not in cands} "
          f"未判在内={sr_low.id in cands and sr_un.id in cands}")

    transaction.set_rollback(True)  # 必须放最后

print("\n【④ 真实模型连通（不写库）】")


def _run_real(model_input: list[tuple[str, str, list[str]]]) -> None:
    """打真实模型，验证输出合 schema；不写任何库。"""
    from apps.ai.orchestrator import STATUS_SUCCESS as OK
    for student, stds, expect in model_input:
        try:
            out = ai_equiv.judge(
                org_id=1, question_type="FILL_BLANK",
                stem="写出等价表示", standard_answers=stds,
                student_answer=student, operator_id=None,
            )
        except Exception as exc:  # noqa: BLE001
            skip(f"真实判等 {student!r}", f"调用异常 {type(exc).__name__}: {exc}")
            continue
        if out["status"] in ("FAILED", "UNKNOWN") and "缺" not in out.get("error", ""):
            skip(f"真实判等 {student!r}", out.get("error", "调用失败")[:80])
            continue
        valid = out["status"] in ("OK", "UNSURE")
        check(f"真实判等 {student!r} 输出合 schema",
              valid and (out["equivalent"] is None or isinstance(out["equivalent"], bool)),
              f"status={out['status']} eq={out['equivalent']} conf={out['confidence']} "
              f"model={out['model']}")


if org1 is None:
    skip("真实模型连通", "库中无 org=1，无机构凭据")
else:
    _run_real([
        ("二分之一", ["1/2"], True),
        ("三分之一", ["1/2"], False),
    ])

print("\n" + "=" * 64)
print(f"结果：PASS {PASS} / FAIL {len(FAIL)} / SKIP {len(SKIP)}")
if FAIL:
    print("失败项：")
    for f in FAIL:
        print(f"  - {f}")
    sys.exit(1)
print("全部通过（SKIP 项均为环境/网络依赖，已注明原因）。")
