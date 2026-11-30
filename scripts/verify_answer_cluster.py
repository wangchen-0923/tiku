# -*- coding: utf-8 -*-
"""同题答案聚类（P1-8）专项验证。

★★ 本模块的**唯一合规边界**：聚类只用于组织与复核，绝不套分。

   依据 `docs/AI阅卷升级-技术调研与方案储备.md` 5.2 章（arXiv:2606.28872）：
   embedding 相似度与分数相似度只有 modest 关系，聚类结果
   **score-enriched but not score-equivalent**。同一簇里既有满分也有零分
   是常见现象。所以这里把三件事写成判据：

     ① 归一化只做**可解释**的等价（去掉排版差异、数值化），不做同义替换；
     ② 短答案**不做**近邻合并（bigram 太少会把不同答案撞成一簇）；
     ③ 服务层**只读**：调用前后 `ScoreResult` 一个字段都不许变，
        返回体里也**没有**任何「套分」入口。

覆盖：
  A 组 · 归一化等价键（纯函数）
  B 组 · 聚类行为（纯函数：精确/近邻/空答/短答案不合并）
  C 组 · 服务层只读（真实库，回滚事务）
"""
from __future__ import annotations

import os
import sys
from datetime import timedelta
from decimal import Decimal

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
#  A 组 · 归一化
# ══════════════════════════════════════════════════════════════


def part_normalize() -> None:
    from apps.grading.answer_cluster import normalize_answer as nz

    section("A 组 · 归一化等价键（只做可解释的归一）")

    check("A01 0.5 与 1/2 归一为同一个键",
          nz("0.5") == nz("1/2"),
          f"{nz('0.5')} vs {nz('1/2')}")
    check("A02 全角数字 ０.５ 与半角同键",
          nz("０.５") == nz("0.5"), nz("０.５"))
    check("A03 空白与中文标点被忽略",
          nz(" 打滑 是过载，引起的 ") == nz("打滑是过载引起的"),
          nz(" 打滑 是过载，引起的 "))
    check("A04 全角括号被忽略",
          nz("（1）打滑") == nz("(1)打滑"), nz("（1）打滑"))
    check("A05 ★ 不做同义替换（屈服极限 ≠ ReL）",
          nz("屈服极限") != nz("ReL"),
          f"{nz('屈服极限')} vs {nz('ReL')}")
    check("A06 ★ 不做单位换算（1m ≠ 100cm）",
          nz("1m") != nz("100cm"), f"{nz('1m')} vs {nz('100cm')}")
    check("A07 空串与纯空白都归为空键",
          nz("") == "" and nz("   \n") == "", repr(nz("   \n")))
    check("A08 分数约分后同键（2/4 与 1/2）",
          nz("2/4") == nz("1/2"), f"{nz('2/4')} vs {nz('1/2')}")


# ══════════════════════════════════════════════════════════════
#  B 组 · 聚类
# ══════════════════════════════════════════════════════════════


def part_cluster() -> None:
    from apps.grading.answer_cluster import cluster_texts

    section("B 组 · 聚类行为")

    items = [
        {"student_id": 1, "text": "打滑是过载引起的相对滑动，可恢复"},
        {"student_id": 2, "text": "打滑是过载引起的相对滑动,可恢复"},
        {"student_id": 3, "text": "疲劳失效是反复应力导致带体断裂，不可恢复"},
        {"student_id": 4, "text": ""},
    ]
    res = cluster_texts(items)
    blank = [c for c in res if c["method"] == "blank"]
    exact = [c for c in res if c["size"] == 2]
    check("B01 仅排版不同的两份答案落进同一簇",
          len(exact) == 1, str([(c["method"], c["size"]) for c in res]))
    check("B02 空作答单独成 blank 簇且为 1 人",
          len(blank) == 1 and len(blank[0]["members"]) == 1,
          str([(c["method"], c["size"]) for c in res]))
    check("B03 内容不同的答案不合并",
          any(c["size"] == 1 and "疲劳" in c["sample"] for c in res),
          str([(c["method"], c["sample"][:12]) for c in res]))
    check("B04 簇总数 = 3（同簇 2 人 + 不同 1 人 + 空白 1 人）",
          len(res) == 3, str(len(res)))

    # ★ 短答案不做近邻：这两个只差一个字，但都不是长文
    short = [
        {"student_id": 1, "text": "过载"},
        {"student_id": 2, "text": "过流"},
    ]
    res2 = cluster_texts(short)
    check("B05 ★ 短答案不做近邻合并（bigram 太少会造出假簇）",
          len(res2) == 2, str([(c["method"], c["size"]) for c in res2]))

    # 长文近邻：只差一个词，应该被合并
    long_a = "打滑是带传动在过载时带与带轮之间发生的相对滑动现象，卸载后可以恢复"
    long_b = "打滑是带传动在过载时带与带轮之间产生相对滑动的现象，卸载后可恢复"
    res3 = cluster_texts([
        {"student_id": 1, "text": long_a},
        {"student_id": 2, "text": long_b},
    ])
    check("B06 长文近似（只差个别词）被合并为一簇",
          len(res3) == 1 and res3[0]["size"] == 2,
          str([(c["method"], c["size"]) for c in res3]))
    check("B07 近邻合并的 method 标为 near",
          res3 and res3[0]["method"] == "near", str(res3 and res3[0]["method"]))

    res4 = cluster_texts([])
    check("B08 空输入返回空列表（不抛错）", res4 == [], str(res4))


# ══════════════════════════════════════════════════════════════
#  C 组 · 服务层只读（真实库，回滚）
# ══════════════════════════════════════════════════════════════


def part_service(org, course) -> None:
    from apps.accounts.models import User
    from apps.assignment.models import Assignment, AssignmentStudent
    from apps.grading.answer_cluster import AnswerClusterService
    from apps.grading.models import ScoreResult
    from apps.org.models import Classroom
    from apps.paper.models import PaperItem
    from apps.paper.services import PaperService
    from apps.questionbank.models import Question
    from apps.response.models import Response

    section("C 组 · 服务层（只读，不写任何数据）")
    stamp = timezone.now().strftime("%H%M%S")

    with transaction.atomic():
        # ★ 题必须有主人（V-189）：`question.created_by_id` 是 NOT NULL，
        #   无主的题在题库列表里对谁都不显示。
        from django.contrib.auth import get_user_model as _gum

        _owner = _gum().objects.filter(
            org_id=org.id, deleted_at__isnull=True
        ).order_by("id").first()
        if _owner is None:
            raise SystemExit(f"✗ 机构 #{org.id} 没有任何用户，无法造聚类验收题")

        subs = [{"no": 1, "qtype": "SHORT_ANSWER",
                 "stem_text": "说明打滑成因",
                 "answer": {"text": "过载引起的相对滑动"}, "score": 10}]
        paper = PaperService.create_paper(
            org_id=org.id, course_id=course.id,
            title=f"TEST-CLUSTER-{stamp}")
        q = Question.objects.create(
            org=org, course=course, subject=course.code, type="ANALYSIS",
            stem_text=f"TEST 聚类 {stamp}", status="APPROVED", answer={},
            sub_questions=subs, sub_count=1,
            created_by=_owner,
        )
        item = PaperItem.objects.create(
            org=org, paper=paper, question=q, seq=1, score=Decimal("10"),
            snapshot_json={"qtype": "ANALYSIS", "answer": {},
                           "sub_questions": subs},
        )
        room = Classroom.objects.create(
            org=org, name=f"TEST-CLUSTER-{stamp}", grade="验收年级",
            grade_band="SECONDARY_VOCATIONAL",
            academic_year="2026-2027", status="ACTIVE")
        a = Assignment.objects.create(
            org=org, paper=paper, classroom=room,
            title=f"TEST-CLUSTER-{stamp}", start_at=timezone.now(),
            end_at=timezone.now() + timedelta(hours=2),
        )
        students = list(
            User._base_manager.filter(org_id=org.id).order_by("id")[:5])
        if len(students) < 3:
            print("  [SKIP] 机构学生不足 3 人，C 组无法造数")
            transaction.set_rollback(True)
            return

        answers = [
            "打滑是过载引起的相对滑动，可以恢复",
            "打滑是过载引起的相对滑动,可以恢复",     # 与上同簇
            "疲劳失效是反复应力导致带体断裂",
            "",                                       # 空答
        ]
        created_scores = []
        for idx, stu in enumerate(students[:len(answers)]):
            AssignmentStudent.objects.create(
                org=org, assignment=a, student_id=stu.id,
                student_no=f"TC{idx:02d}", student_name=f"验收学生{idx}",
                question_order=[item.id],
                submitted_at=timezone.now(),
            )
            Response.objects.create(
                org=org, assignment=a, student=stu, paper_item=item,
                answer_json={"subs": {"1": {"text": answers[idx]}}},
                answer_normalized="",
            )
            # 前两名给不同的分，用于验证「同簇分数分散度」是只展示的
            sr = ScoreResult.objects.create(
                org=org, assignment=a, student=stu, paper_item=item,
                score=Decimal("8") if idx == 0 else Decimal("3"),
                max_score=Decimal("10"), method="MANUAL",
                state="MANUAL_ENTERED",
            )
            created_scores.append(sr)

        before = {
            s.id: (str(s.score), s.state, s.method, str(s.is_correct))
            for s in ScoreResult.objects.filter(
                id__in=[s.id for s in created_scores])
        }

        res = AnswerClusterService.clusters(
            org_id=org.id, assignment_id=a.id, paper_item_id=item.id)

        after = {
            s.id: (str(s.score), s.state, s.method, str(s.is_correct))
            for s in ScoreResult.objects.filter(
                id__in=[s.id for s in created_scores])
        }

        check("C01 返回了簇与统计",
              res["total_students"] == len(answers)
              and len(res["clusters"]) >= 3,
              f'{res["total_students"]}人/{len(res["clusters"])}簇')
        check("C02 ★★ 调用前后 ScoreResult 一个字段都没变（只读）",
              before == after, str(before) + " vs " + str(after))
        check("C03 同簇内分数分散度被如实统计（8 与 3）",
              any(c["graded_count"] == 2
                  and c["score_min"] == "3.00"
                  and c["score_max"] == "8.00"
                  for c in res["clusters"]),
              str([(c["index"], c["graded_count"], c["score_min"],
                    c["score_max"]) for c in res["clusters"]]))
        check("C04 空答案成簇且标注 method=blank",
              any(c["method"] == "blank" and c["size"] == 1
                  for c in res["clusters"]),
              str([(c["method"], c["size"]) for c in res["clusters"]]))
        check("C05 返回体里**没有**任何套分入口（无 apply/set-score 字段）",
              not any(
                  k in res for k in ("apply", "apply_score", "set_score",
                                     "bulk_score", "assign_score")
              ),
              str(sorted(res.keys())))
        check("C06 note 明确写了「不套分」并给了依据",
              "不提供" in (res.get("note") or "")
              and "等价" in (res.get("note") or ""),
              (res.get("note") or "")[:60])
        check("C07 簇按人数降序（教师先看大片人怎么写）",
              [c["size"] for c in res["clusters"]]
              == sorted([c["size"] for c in res["clusters"]], reverse=True),
              str([c["size"] for c in res["clusters"]]))

        transaction.set_rollback(True)


def main() -> int:
    from apps.org.models import Org

    print("=" * 72)
    print("同题答案聚类（P1-8）· 只组织不套分")
    print("=" * 72)

    part_normalize()
    part_cluster()

    org = Org.objects.filter(pk=1).first()
    if org is None:
        print("  [SKIP] 机构 1 不存在，C 组跳过")
    else:
        from apps.knowledge.models import Course

        course = Course.objects.filter(org_id=org.id).order_by("id").first()
        if course is None:
            print("  [SKIP] 机构 1 没有课程，C 组跳过")
        else:
            part_service(org, course)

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
