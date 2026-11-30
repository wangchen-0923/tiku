# -*- coding: utf-8 -*-
"""主观题逐评分点建议分（P1-6）专项验证。

★★ 这个功能的**唯一不可妥协的边界**：建议分不落分。

   `ScoreResult.score_points` 里同时住着两样东西：
     · `subs`        —— 教师已确认的小问得分（唯一真分）
     · `ai_suggest`  —— AI 的建议（**本模块新增的独立键**）

   学情（`analytics/item_analysis`）与统计（`selectors._sub_scores_of`）
   都无条件把 `subs` 当真分读。建议分一旦混进 `subs`，学生就凭空得到
   得分率，而接口全部 200、没有任何报错。所以本脚本把这条边界
   写成能红的判据，而不是靠 review。

覆盖：
  A 组 · AI 层解析：越界/编号不存在/ null / 非数组 / 无评分点；
  B 组 · 服务层护栏：非主观题跳过、已定稿跳过、force 可重跑、
        失败不动分、建议写完 score/state/method/is_correct 全不变、
        `subs` 一个键都不出现、总分以各点之和为准（不信模型的总分）；
  C 组 · 采纳链路：`enter_manual_score(ai_adopted=True)` → subs 才出现、
        `ai_suggest` 仍在（P2 校准的样本）、`ai_adopted` 留痕、审计可查；
  D 组 · 真实模型（可选）：机构 1 DeepSeek 对一段明显答案给得出合规建议。

★ 全程一个 `transaction.atomic()` + `set_rollback(True)`：自建数据不落库。
"""
from __future__ import annotations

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

from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}" + (f"  → {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  [FAIL] {label}" + (f"  → {detail}" if detail else ""))


def section(t: str) -> None:
    print(f"\n【{t}】")


# ══════════════════════════════════════════════════════════════
#  A 组 · AI 层解析
# ══════════════════════════════════════════════════════════════

POINTS = [
    {"no": 1, "qtype": "SHORT_ANSWER", "max": "4", "answer_text": "打滑可恢复"},
    {"no": 2, "qtype": "SHORT_ANSWER", "max": "6", "answer_text": "疲劳不可恢复"},
]


def part_ai() -> None:
    from apps.ai import subjective_score as ai_subj
    from apps.ai.orchestrator import AIResult

    section("A 组 · AI 层解析（mock 模型输出）")

    def _call(data: dict):
        with patch.object(
            ai_subj.AIOrchestrator, "invoke",
            return_value=AIResult(status="SUCCESS", data=data),
        ):
            return ai_subj.judge(
                org_id=1, question_type="ANALYSIS", stem="分析打滑与疲劳",
                max_score="10", score_points=POINTS,
                student_answer="(1) 打滑\n(2) 断了",
                score_result_id=1,
            )

    out = _call({"subs": [
        {"no": 1, "suggest": 3, "confidence": 0.9, "reason": "命中"},
        {"no": 2, "suggest": 4, "confidence": 0.8, "reason": "部分"},
    ], "confidence": 0.85})
    check("A01 正常输出 → OK，两点都在",
          out["status"] == ai_subj.STATUS_OK and len(out["subs"]) == 2,
          f'{out["status"]}/{len(out["subs"])}')

    out = _call({"subs": [
        {"no": 1, "suggest": 3},
        {"no": 9, "suggest": 5},
    ], "confidence": 0.7})
    check("A02 编号不存在 → 剔除并记入 dropped（多编一个评分点不能落库）",
          len(out["subs"]) == 1
          and out["dropped"]
          and out["dropped"][0]["no"] == 9,
          str(out["dropped"]))

    out = _call({"subs": [{"no": 1, "suggest": None, "confidence": 0.3}],
                 "confidence": 0.3})
    check("A03 suggest=null → 原样保留 null（不当作 0 分落库）",
          out["subs"] and out["subs"][0]["suggest"] is None,
          str(out["subs"]))

    out = _call({"subs": "not-a-list", "confidence": 0.5})
    check("A04 subs 不是数组 → UNKNOWN（业务层拒收）",
          out["status"] == ai_subj.STATUS_UNKNOWN, out["status"])

    out = _call({"subs": [], "confidence": 0.5})
    check("A05 空 subs → UNKNOWN（不落一份空建议）",
          out["status"] == ai_subj.STATUS_UNKNOWN, out["status"])

    out = _call({"subs": [{"no": 1, "suggest": -2}], "confidence": 0.5})
    check("A06 负分 → 该点不可用（suggest=None 而非 -2）",
          out["subs"][0]["suggest"] is None, str(out["subs"]))

    # 无评分点
    out = ai_subj.judge(
        org_id=1, question_type="ANALYSIS", stem="x", max_score="10",
        score_points=[], student_answer="y",
    )
    check("A07 没有评分点 → FAILED（不硬编一个点出来）",
          out["status"] == ai_subj.STATUS_FAILED, out["status"])

    # 未作答且无图
    out = ai_subj.judge(
        org_id=1, question_type="ANALYSIS", stem="x", max_score="10",
        score_points=POINTS, student_answer="",
    )
    check("A08 未作答且无图 → UNSURE（有效结论，不是失败）",
          out["status"] == ai_subj.STATUS_UNSURE, out["status"])


# ══════════════════════════════════════════════════════════════
#  B/C 组 · 服务层护栏与采纳链路（真实库，回滚事务）
# ══════════════════════════════════════════════════════════════


def _make_fixture(org, course, stamp: str):
    from apps.assignment.models import Assignment, AssignmentStudent
    from apps.grading.models import ScoreResult
    from apps.org.models import Classroom
    from apps.paper.models import PaperItem
    from apps.paper.services import PaperService
    from apps.questionbank.models import Question
    from apps.response.models import Response

    subs = [
        {"no": 1, "qtype": "SHORT_ANSWER",
         "stem_text": "说明打滑的成因", "answer": {"text": "过载引起相对滑动，可恢复"},
         "score": 4},
        {"no": 2, "qtype": "SHORT_ANSWER",
         "stem_text": "说明疲劳失效", "answer": {"text": "反复应力导致断裂，不可恢复"},
         "score": 6},
    ]
    paper = PaperService.create_paper(
        org_id=org.id, course_id=course.id,
        title=f"TEST-SUBJ-SUGGEST-{stamp}")
    # ★ 题必须有主人（V-189）：`created_by_id` 是 NOT NULL。
    from django.contrib.auth import get_user_model as _gum

    _owner = _gum().objects.filter(
        org_id=org.id, deleted_at__isnull=True,
    ).order_by("id").first()
    if _owner is None:
        raise SystemExit(f"✗ 机构 #{org.id} 没有任何用户，无法造验收题")

    q = Question.objects.create(
        org=org, course=course, subject=course.code,
        type="ANALYSIS",
        stem_text=f"TEST 主观建议分 {stamp}（应随事务回滚）",
        status="APPROVED", answer={},
        sub_questions=subs, sub_count=2,
        created_by=_owner,
    )
    item = PaperItem.objects.create(
        org=org, paper=paper, question=q, seq=1,
        score=Decimal("10"),
        snapshot_json={"qtype": "ANALYSIS", "answer": {},
                       "sub_questions": [
                           {"no": 1, "qtype": "SHORT_ANSWER",
                            "answer": {"text": "过载引起相对滑动，可恢复"},
                            "score": "4"},
                           {"no": 2, "qtype": "SHORT_ANSWER",
                            "answer": {"text": "反复应力导致断裂，不可恢复"},
                            "score": "6"},
                       ]},
    )
    room = Classroom.objects.create(
        org=org, name=f"TEST-SUBJ-{stamp}", grade="验收年级",
        grade_band="SECONDARY_VOCATIONAL",
        academic_year="2026-2027", status="ACTIVE")
    a = Assignment.objects.create(
        org=org, paper=paper, classroom=room,
        title=f"TEST-SUBJ-{stamp}",
        start_at=timezone.now(),
        end_at=timezone.now() + timedelta(hours=2),
    )
    from apps.accounts.models import User

    stu = User._base_manager.filter(org_id=org.id).order_by("id").first()
    AssignmentStudent.objects.create(
        org=org, assignment=a, student_id=stu.id,
        student_no="TESTSUBJ01", student_name="验收学生",
        question_order=[item.id],
    )
    Response.objects.create(
        org=org, assignment=a, student=stu, paper_item=item,
        answer_json={"subs": {
            "1": {"text": "打滑就是皮带在轮子上打滑"},
            "2": {"text": "疲劳是带子断了"},
        }},
        answer_normalized="",
    )
    sr = ScoreResult.objects.create(
        org=org, assignment=a, student=stu, paper_item=item,
        score=Decimal("0"), max_score=Decimal("10"),
        method="MANUAL", state="PENDING",
    )
    return a, item, sr, stu


def part_service(org, course) -> None:
    from apps.ai import subjective_score as ai_subj
    from apps.audit.models import AuditLog
    from apps.grading.models import ScoreResult
    from apps.grading.selectors import _sub_scores_of
    from apps.grading.services import GradingService, SubjectiveScoreService

    section("B 组 · 服务层护栏（建议不落分）")
    stamp = timezone.now().strftime("%H%M%S")

    with transaction.atomic():
        a, item, sr, stu = _make_fixture(org, course, stamp)

        # ★ mock 模型：给 3+4，且**故意给一个错的总分 9**，
        #   验证服务层以各点之和（7）为准，不信模型的总分。
        fake = {
            "status": "OK",
            "subs": [
                {"no": 1, "suggest": "3", "confidence": 0.9,
                 "reason": "命中过载与可恢复", "error_point": ""},
                {"no": 2, "suggest": "4", "confidence": 0.8,
                 "reason": "只说了断裂，没说反复应力", "error_point": "缺成因"},
                {"no": 5, "suggest": "2", "confidence": 0.2,
                 "reason": "编出来的点", "error_point": ""},
            ],
            "dropped": [{"no": 5, "why": "评分点不存在"}],
            "confidence": 0.85,
            "reason": "整体尚可",
            "call_log_id": 999001,
            "provider": "openai_compat",
            "model": "deepseek-flash",
            "prompt_template": "jxzc.secondary_vocational.subjective_score_suggest",
            "prompt_version": 1,
            "cost_yuan": 0.002,
            "degraded_from": [],
            "from_cache": False,
            "error": "",
        }
        with patch.object(ai_subj, "judge", return_value=fake), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            res = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                max_cost_yuan=0.03,
            )

        sr.refresh_from_db()
        sug = sr.score_points.get("ai_suggest") if isinstance(
            sr.score_points, dict) else None

        check("B01 返回建议结果（含被剔除的编号 → PARTIAL 也正确）",
              res["status"] in ("OK", "PARTIAL") and bool(sug),
              res["status"])
        check("B02 ★ score 不变（仍是 0）", sr.score == Decimal("0.00"),
              str(sr.score))
        check("B03 ★ state 不变（仍是 PENDING）", sr.state == "PENDING", sr.state)
        check("B04 ★ method 不变（没被改成 AI 类）", sr.method == "MANUAL",
              sr.method)
        check("B05 ★ is_correct 仍是 null（没有替你判对错）",
              sr.is_correct is None, str(sr.is_correct))
        check("B06 ★★ `subs` 一个键都没出现（不污染学情真分）",
              "subs" not in (sr.score_points or {}),
              str(sorted((sr.score_points or {}).keys())))
        check("B07 小问分读取器仍返回空（建议不算已给分）",
              _sub_scores_of(sr) == {}, str(_sub_scores_of(sr)))
        check("B08 ★ 总分以各点之和为准（3+4=7），丢弃模型的总分",
              sug and sug.get("total") == "7", str(sug and sug.get("total")))
        check("B09 编号不存在的点被剔除",
              sug and all(s["no"] != 5 for s in sug.get("subs") or []),
              str([s["no"] for s in sug.get("subs") or []]))
        check("B10 每条建议带 max（教师能看出这点的满分）",
              sug and all(s.get("max") for s in sug.get("subs") or []),
              str([(s["no"], s.get("max")) for s in sug.get("subs") or []]))
        check("B11 建议里记了 model / call_log_id（可追溯）",
              sug and sug.get("model") == "deepseek-flash"
              and sug.get("call_log_id") == 999001,
              f'{sug and sug.get("model")}/{sug and sug.get("call_log_id")}')
        check("B12 审计记了 ai_suggest",
              AuditLog.objects.filter(
                  action="score_result.ai_suggest",
                  target_id=sr.id).exists())

        # ── 越界点必须被剔除，不能截断 ──
        fake_over = dict(fake)
        fake_over["subs"] = [
            {"no": 1, "suggest": "9", "confidence": 0.9,
             "reason": "超满分 4", "error_point": ""},
            {"no": 2, "suggest": "2", "confidence": 0.9,
             "reason": "正常", "error_point": ""},
        ]
        fake_over["dropped"] = []
        with patch.object(ai_subj, "judge", return_value=fake_over), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            res2 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                force=True,
            )
        sr.refresh_from_db()
        sug2 = sr.score_points.get("ai_suggest")
        check("B13 ★ 单点超满分 → 该点被剔除（不是悄悄截成 4 分）",
              sug2 and all(s["no"] != 1 for s in sug2.get("subs") or []),
              str([s["no"] for s in sug2.get("subs") or []]))
        check("B14 越界时状态为 PARTIAL 且 invalid 写清原因",
              res2["status"] == "PARTIAL"
              and any("超过" in (i.get("why") or "")
                      for i in (sug2.get("invalid") or [])),
              f'{res2["status"]}/{sug2.get("invalid")}')
        check("B15 越界那次 total 只算可用点（2 分）",
              sug2 and sug2.get("total") == "2", str(sug2 and sug2.get("total")))

        # ── 已定稿不覆盖 ──
        sr.state = "TEACHER_CONFIRMED"
        sr.save(update_fields=["state"])
        with patch.object(ai_subj, "judge", return_value=fake), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            res3 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id)
        check("B16 已定稿 → SKIPPED_FINAL（不覆盖教师结论）",
              res3["status"] == "SKIPPED_FINAL", res3["status"])

        # ── 失败不动任何东西 ──
        sr.state = "PENDING"
        sr.save(update_fields=["state"])
        before_pts = dict(sr.score_points)
        fake_fail = dict(fake)
        fake_fail["status"] = ai_subj.STATUS_FAILED
        fake_fail["error"] = "模型超时"
        with patch.object(ai_subj, "judge", return_value=fake_fail), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            res4 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                force=True,
            )
        sr.refresh_from_db()
        check("B17 调用失败 → status 透传，score_points 一字未动",
              res4["status"] == ai_subj.STATUS_FAILED
              and sr.score_points == before_pts,
              f'{res4["status"]}')

        # ── 非主观题跳过 ──
        from apps.grading.models import ScoreResult as SR
        from apps.paper.models import PaperItem as PI
        from apps.questionbank.models import Question as Q

        # ★ 题必须有主人（V-189）：`created_by_id` 是 NOT NULL。
        #   这里用的是别名 `Q.objects.create`，逐个扫脚本时容易漏。
        from django.contrib.auth import get_user_model as _gum

        _q_owner = (
            _gum().objects.filter(org_id=org.id, deleted_at__isnull=True)
            .exclude(role="STUDENT").order_by("id").first()
        )
        if _q_owner is None:
            raise SystemExit(f"✗ 机构 #{org.id} 没有可用账户，无法造题")

        q2 = Q.objects.create(
            org=org, course=course, subject=course.code, type="SINGLE_CHOICE",
            stem_text=f"TEST 客观题 {stamp}", status="APPROVED",
            answer={"value": "A"},
            created_by=_q_owner,
        )
        it2 = PI.objects.create(
            org=org, paper=item.paper, question=q2, seq=2,
            score=Decimal("2"), snapshot_json={"qtype": "SINGLE_CHOICE"},
        )
        sr2 = SR.objects.create(
            org=org, assignment=a, student=stu, paper_item=it2,
            score=Decimal("0"), max_score=Decimal("2"),
            method="MANUAL", state="PENDING",
        )
        res5 = SubjectiveScoreService.suggest_one(
            org_id=org.id, score_result_id=sr2.id, operator_id=stu.id)
        check("B18 客观题 → SKIPPED_NOT_SUBJECTIVE（不给客观题出建议）",
              res5["status"] == "SKIPPED_NOT_SUBJECTIVE", res5["status"])
        sr2.delete()

        # ── ★ 白卷：AI 层给 UNSURE，服务层必须**原样透传** ──
        #   曾经的缺陷：服务层只拦 FAILED/UNKNOWN，UNSURE 掉进
        #   「全部越界」分支被重贴成 UNKNOWN +
        #   「建议全部不可用（越界或编号不存在）」——白卷被说成模型越界，
        #   老师看不懂，而且会以为是模型坏了去重试。
        unsure = {
            "status": ai_subj.STATUS_UNSURE, "subs": [], "dropped": [],
            "confidence": None, "reason": "", "error": "",
            "note": "学生未作答且无卷面图，无从建议",
            "call_log_id": None, "provider": "", "model": "",
            "prompt_template": "", "prompt_version": None,
            "cost_yuan": 0.0, "degraded_from": [], "from_cache": False,
        }
        pts_before = dict(sr.score_points or {})
        with patch.object(ai_subj, "judge", return_value=unsure), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            res6 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id)
        check("B19 白卷 → UNSURE 原样透传（不重贴成 UNKNOWN）",
              res6["status"] == "UNSURE", f'{res6["status"]} / {res6["error"]}')
        check("B20 白卷不写建议（ai_suggest 保持原样，不塞空壳）",
              (sr.score_points or {}) == pts_before,
              str(sorted((sr.score_points or {}).keys())))
        check("B21 白卷没有任何评分点被「越界」误判",
              "越界" not in (res6.get("error") or ""),
              res6.get("error") or "")

        # ══ C 组 · 采纳链路 ══
        section("C 组 · 教师采纳（subs 这时才出现）")
        sr.state = "PENDING"
        sr.save(update_fields=["state"])
        with patch.object(ai_subj, "judge", return_value=fake), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                force=True)
        sr.refresh_from_db()
        sug_before = dict(sr.score_points.get("ai_suggest") or {})

        obj = GradingService.enter_manual_score(
            org_id=org.id, assignment_id=a.id, student_id=stu.id,
            paper_item_id=item.id, sub_scores={1: 3, 2: 4},
            operator_id=stu.id, reason="采纳 AI 建议",
            ai_adopted=True,
        )
        check("C01 采纳后 subs 才出现（3/4）",
              (obj.score_points or {}).get("subs")
              and [d["score"] for d in obj.score_points["subs"]] == ["3.00", "4.00"],
              str((obj.score_points or {}).get("subs")))
        check("C02 总分 = 各问之和（7）",
              obj.score == Decimal("7.00"), str(obj.score))
        check("C03 ★ ai_suggest 仍在（P2 校准的样本没被覆盖丢掉）",
              (obj.score_points or {}).get("ai_suggest") == sug_before,
              str(sorted((obj.score_points or {}).keys())))
        check("C04 ai_adopted 留痕（建议值 / 最终值 / 置信度）",
              ((obj.score_points or {}).get("ai_adopted") or {}).get("final")
              == "7.00"
              and ((obj.score_points or {}).get("ai_adopted") or {})
              .get("suggest_total") == "7",
              str((obj.score_points or {}).get("ai_adopted")))
        check("C05 审计记了 ai_adopt（与改分审计分开）",
              AuditLog.objects.filter(
                  action="score_result.ai_adopt", target_id=obj.id).exists())
        check("C06 小问分读取器这时才有值",
              _sub_scores_of(obj) == {"1": "3.00", "2": "4.00"},
              str(_sub_scores_of(obj)))
        check("C07 状态是 MANUAL_ENTERED（并经补边后可转 TEACHER_CONFIRMED）",
              obj.state == "MANUAL_ENTERED", obj.state)

        from apps.common.state import can_transition
        check("C08 MANUAL_ENTERED → TEACHER_CONFIRMED 合法（P1 补的状态边）",
              can_transition(obj, "TEACHER_CONFIRMED"))

        # ══ E 组 · 双评仲裁 ══
        section("E 组 · 双评仲裁（两模型独立评分 + 分歧处理）")

        old_cfg = dict(org.ai_config or {})
        org.ai_config = {
            **old_cfg,
            "grading_dual": {
                "models": ["deepseek-flash", "deepseek-v4-pro"],
                "provider": "openai_compat",
                "threshold_ratio": 0.2,     # 10 分题 → 阈值 2 分
                "merge": "lower",
                "third_arbitration": False,
            },
        }
        org.save(update_fields=["ai_config"])

        seen_models: list[str] = []

        def _fake_two(v1, v2, c1=0.9, c2=0.7):
            """按 routes 里的 model 返回不同建议（模拟两个模型）。"""
            def _f(**kw):
                m = (kw.get("routes") or [("", "")])[0][1]
                seen_models.append(m)
                vals = v1 if m == "deepseek-flash" else v2
                conf = c1 if m == "deepseek-flash" else c2
                return {
                    "status": "OK",
                    "subs": [
                        {"no": 1, "suggest": vals[0], "confidence": conf,
                         "reason": f"{m} 第1点", "error_point": ""},
                        {"no": 2, "suggest": vals[1], "confidence": conf,
                         "reason": f"{m} 第2点", "error_point": ""},
                    ],
                    "dropped": [], "confidence": conf, "reason": "ok",
                    "error": "", "call_log_id": 1, "provider": "openai_compat",
                    "model": m, "prompt_template": "t", "prompt_version": 1,
                    "cost_yuan": 0.001, "degraded_from": [],
                    "latency_ms": 100, "from_cache": False,
                }
            return _f

        # ① 两次接近（7 vs 6，差 1 ≤ 2）→ 不仲裁，取低分
        seen_models.clear()
        with patch.object(ai_subj, "judge",
                          side_effect=_fake_two(("3", "4"), ("2", "4"))), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            r1 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                force=True, dual=True)
        rv1 = r1.get("review") or {}
        check("E01 双评真的调了两次、两个不同模型",
              seen_models == ["deepseek-flash", "deepseek-v4-pro"],
              str(seen_models))
        check("E02 分差在阈值内 → 不仲裁",
              rv1.get("arbitrated") is False and rv1.get("disagreement") is False,
              str(rv1))
        check("E03 ★ merge=lower → 逐点取低分（3/4 vs 2/4 → 2/4=6）",
              r1["ai_suggest"]["total"] == "6",
              r1["ai_suggest"]["total"])
        check("E04 合并后置信度取最低（0.9 vs 0.7 → 0.7）",
              r1["ai_suggest"]["confidence"] == 0.7,
              str(r1["ai_suggest"]["confidence"]))
        check("E05 建议里记了两次调用的模型与总分",
              len(rv1.get("totals") or []) == 2
              and set(rv1.get("models") or []) == {
                  "deepseek-flash", "deepseek-v4-pro"},
              str(rv1.get("totals")))

        # ② 分差超阈值、未配第三模型 → 如实标分歧，不硬合并
        with patch.object(ai_subj, "judge",
                          side_effect=_fake_two(("4", "6"), ("0", "0"))), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            r2 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                force=True, dual=True)
        rv2 = r2.get("review") or {}
        check("E06 ★ 分差 10 > 阈值 2 且无第三模型 → disagreement=True",
              rv2.get("disagreement") is True and rv2.get("arbitrated") is False,
              str(rv2))
        check("E07 分歧时仍给出保守合并值（取低 0）但明确标记",
              r2["ai_suggest"]["total"] == "0"
              and rv2.get("spread") == "10",
              f'{r2["ai_suggest"]["total"]}/{rv2.get("spread")}')

        # ③ 开第三模型仲裁
        org.ai_config = {
            **old_cfg,
            "grading_dual": {
                "models": ["deepseek-flash", "deepseek-v4-pro", "qwen-plus"],
                "provider": "openai_compat",
                "threshold_ratio": 0.2,
                "merge": "lower",
                "third_arbitration": True,
            },
        }
        org.save(update_fields=["ai_config"])

        def _fake_three(**kw):
            m = (kw.get("routes") or [("", "")])[0][1]
            vals = {
                "deepseek-flash": ("4", "6"),   # 10
                "deepseek-v4-pro": ("0", "0"),  # 0
                "qwen-plus": ("3", "3"),        # 6
            }.get(m, ("0", "0"))
            return {
                "status": "OK",
                "subs": [
                    {"no": 1, "suggest": vals[0], "confidence": 0.8,
                     "reason": m, "error_point": ""},
                    {"no": 2, "suggest": vals[1], "confidence": 0.8,
                     "reason": m, "error_point": ""},
                ],
                "dropped": [], "confidence": 0.8, "reason": "ok",
                "error": "", "call_log_id": 1, "provider": "openai_compat",
                "model": m, "prompt_template": "t", "prompt_version": 1,
                "cost_yuan": 0.001, "degraded_from": [],
                "latency_ms": 100, "from_cache": False,
            }

        with patch.object(ai_subj, "judge", side_effect=_fake_three), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            r3 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                force=True, dual=True)
        rv3 = r3.get("review") or {}
        check("E08 分差超阈值 → 触发第三次仲裁",
              rv3.get("arbitrated") is True
              and len(rv3.get("rounds") or []) == 3,
              str(rv3.get("rounds")))
        check("E09 仲裁后取与中位数接近的结果（10/0/6 → 落在 6 附近）",
              r3["ai_suggest"]["total"] in ("6", "10"),
              r3["ai_suggest"]["total"])

        # ④ 未配置双评模型 → 显式退化，不假装双评
        org.ai_config = {**old_cfg, "grading_dual": {"models": ["only-one"]}}
        org.save(update_fields=["ai_config"])
        with patch.object(ai_subj, "judge",
                          side_effect=_fake_two(("3", "4"), ("3", "4"))), \
             patch("apps.grading.crop_vision.score_crop_images",
                   return_value=[]):
            r4 = SubjectiveScoreService.suggest_one(
                org_id=org.id, score_result_id=sr.id, operator_id=stu.id,
                force=True, dual=True)
        check("E10 ★ 只配了 1 个模型 → 退化单评并写明原因（不假装双评）",
              r4.get("review_mode") == "single"
              and "退化" in ((r4.get("review") or {}).get("degraded_reason") or ""),
              str(r4.get("review")))

        org.ai_config = old_cfg
        org.save(update_fields=["ai_config"])

        transaction.set_rollback(True)


def part_live() -> None:
    """D 组 · 真实模型（机构 1 DeepSeek）。不通过不算失败，但必须打印原因。"""
    from apps.ai import subjective_score as ai_subj

    section("D 组 · 真实模型连通（不写库）")
    try:
        out = ai_subj.judge(
            org_id=1,
            question_type="ANALYSIS",
            stem="分析带传动中「打滑」与「疲劳失效」的区别。",
            max_score="10",
            score_points=[
                {"no": 1, "qtype": "SHORT_ANSWER", "max": "4",
                 "answer_text": "打滑是过载引起的带与轮之间的相对滑动，"
                                "卸载后可恢复，属于保护性失效。"},
                {"no": 2, "qtype": "SHORT_ANSWER", "max": "6",
                 "answer_text": "疲劳失效是带在交变应力反复作用下产生裂纹"
                                "直至断裂，不可恢复，是带传动的主要失效形式。"},
            ],
            student_answer="(1) 打滑就是皮带在带轮上空转，一般是负荷太大了。\n"
                           "(2) 疲劳就是带子用久了断掉。",
            course_code="JXJC",
            grade_band="SECONDARY_VOCATIONAL",
            score_result_id=None,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  [SKIP] 真实调用异常：{type(exc).__name__}: {exc}")
        return

    if out["status"] != ai_subj.STATUS_OK:
        print(f"  [SKIP] 真实调用未取到建议：{out['status']} / "
              f"{out.get('error') or out.get('reason')}")
        return

    subs = out["subs"]
    check("D01 真实模型返回了逐点建议",
          len(subs) >= 1 and all(s["no"] in (1, 2) for s in subs),
          str([(s["no"], s["suggest"]) for s in subs]))
    check("D02 每条建议都在配分内（1 点≤4，2 点≤6）",
          all(
              s["suggest"] is None
              or Decimal(str(s["suggest"])) <= (Decimal("4") if s["no"] == 1
                                               else Decimal("6"))
              for s in subs
          ),
          str([(s["no"], s["suggest"]) for s in subs]))
    check("D03 每条都给得出理由（不是空话）",
          all((s.get("reason") or "").strip() for s in subs),
          str([(s["no"], (s.get("reason") or "")[:20]) for s in subs]))
    print(f"  [INFO] 模型={out.get('model')} 置信度={out.get('confidence')} "
          f"建议={[(s['no'], s['suggest']) for s in subs]} "
          f"理由={[(s['no'], (s.get('reason') or '')[:24]) for s in subs]}")


def main() -> int:
    from apps.org.models import Org

    print("=" * 72)
    print("主观题逐评分点建议分（P1-6）")
    print("=" * 72)

    part_ai()

    org = Org.objects.filter(pk=1).first()
    if org is None:
        print("  [SKIP] 机构 1 不存在，B/C 组无法造数")
    else:
        course = (
            org.courses.order_by("id").first()
            if hasattr(org, "courses") else None
        )
        if course is None:
            from apps.questionbank.models import Course

            course = Course.objects.filter(org_id=org.id).order_by("id").first()
        if course is None:
            print("  [SKIP] 机构 1 没有课程，B/C 组无法造数")
        else:
            part_service(org, course)

    part_live()

    print()
    print("=" * 72)
    print(f"PASS {PASS} / FAIL {FAIL}")
    if FAILED:
        print("FAIL:")
        for n in FAILED:
            print(f"  - {n}")
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
