"""整题（一道题 N 个小问）的组卷快照与判分 · 回归（2026-11-07）。

为什么单独一个脚本
------------------
整题化之后，「一道分析题 = 1 条 `PaperItem` + N 个小问」有两个**新的**
算错方向，而两者都不会抛异常：

  ① 快照里没有小问的**标准答案与分值** → 判分时按 `answer_text` 那段文字
     去比，或者直接少算一问，学生白丢分；
  ② 小问里只要有一问判不了（作图/简答），若仍按「能判的先给分」落库，
     这个半成品分数会被当成最终成绩，而且没有任何提示。

所以这里两头都验：纯逻辑（不碰库）+ 落库契约（**在必定回滚的事务里**自建，
不留痕）。判据全是结构性对账，不读活库里任何一行的既有数据。

运行：
    $env:PYTHONPATH="D:\\tiku\\.devdeps;D:\\tiku\\server"
    python scripts/verify_paper_multi_scoring.py
"""

from __future__ import annotations

import json
import os
import sys
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

sys.path.insert(0, r"D:\tiku\server")
sys.path.append(r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.grading.judge import MultiChoiceConfig  # noqa: E402
from apps.grading.services import GradingService  # noqa: E402
from apps.paper.services import PaperService  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {label}" + (f"  → {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  FAIL {label}" + (f"  → {detail}" if detail else ""))


def section(t: str) -> None:
    print(f"\n【{t}】")


# ══════════════════════════════════════════════════════════════
#  纯逻辑：快照与小问判分（不碰库，不需要造任何数据）
# ══════════════════════════════════════════════════════════════


def _item(subs: list[dict], *, qtype: str = "CALCULATION"):
    """假 item：`_auto_grade_multi` 只读 `snapshot_json` 与 `question`。"""
    return SimpleNamespace(
        snapshot_json={"type": qtype, "sub_questions": subs},
        question=SimpleNamespace(type=qtype, sub_questions=[], subject=None),
    )


def _resp(subs: dict | None):
    """假作答：`answer_json.subs` 是学生按小问提交的内容。"""
    return SimpleNamespace(
        answer_json={"subs": subs} if subs is not None else {},
        answer_normalized="", answer_raw="",
    )


#: 两道能自动判的小问：判断题 3 分 + 单选题 5 分
SUBS_OK = [
    {"no": 1, "qtype": "TRUE_FALSE", "answer": {"value": True}, "score": "3"},
    {"no": 2, "qtype": "SINGLE_CHOICE", "answer": {"value": "B"}, "score": "5"},
]


def part_pure() -> None:
    section("S 组 · 快照里的小问")
    q = SimpleNamespace(sub_questions=[
        {"no": 3, "qtype": "SHORT_ANSWER", "answer": {"text": "丙"}, "score": 4},
        {"no": 1, "qtype": "TRUE_FALSE", "answer": {"value": True}, "score": "2"},
        # ★ 非 dict 元素（历史脏数据）必须跳过，不能让整题炸掉
        "garbage",
        {"no": 2, "qtype": "SINGLE_CHOICE", "answer": {"value": "A"}, "score": 3},
    ])
    rows = PaperService._snapshot_subs(q)
    check("S01 快照小问按 no 升序（不按编辑顺序）",
          [r["no"] for r in rows] == [1, 2, 3], str([r["no"] for r in rows]))
    check("S02 非 dict 元素被跳过（4 条进、3 条出）",
          len(rows) == 3, f"{len(rows)} 条")
    check("S03 分值统一成字符串（Decimal 进 JSONField 会炸）",
          all(isinstance(r["score"], str) for r in rows),
          str([r["score"] for r in rows]))
    check("S04 标准答案随快照固化（缺了就没法按小问判）",
          rows[0]["answer"] == {"value": True} and rows[2]["answer"] == {"text": "丙"},
          f"{rows[0]['answer']} / {rows[2]['answer']}")
    # ★ 快照必须是**拷贝**：直接引用题库里的 dict，后面谁改了题库，
    #   已发布卷子的快照会跟着变（历史成绩就不稳定了）。
    before = rows[0]["answer"]["value"]
    q.sub_questions[1]["answer"]["value"] = False
    check("S05 快照里的答案与题库对象解耦（不是同一个 dict）",
          rows[0]["answer"]["value"] is before,
          f"题库改成 False 后快照仍是 {rows[0]['answer']['value']}")
    sub_scores = {str(r["no"]): r["score"] for r in rows}
    check("S06 `sub_scores` 逐问分值可查", sub_scores == {"1": "2", "2": "3", "3": "4"},
          str(sub_scores))

    section("J 组 · 逐小问判分与累加")
    out = GradingService._auto_grade_multi(
        item=_item(SUBS_OK),
        resp=_resp({"1": {"value": True}, "2": {"value": "B"}}),
    )
    check("J01 两问全对 → 整题满分（3+5=8）",
          out is not None and out[0].ratio == 1,
          f"ratio={out[0].ratio if out else '-'}")
    check("J02 明细逐问给分，且 max 之和 = 各问配分",
          out is not None
          and [d["score"] for d in out[1]["subs"]] == ["3.00", "5.00"]
          and out[1]["sub_total"] == "8",
          f"{out[1] if out else '-'}")

    out = GradingService._auto_grade_multi(
        item=_item(SUBS_OK),
        resp=_resp({"1": {"value": True}, "2": {"value": "A"}}),
    )
    check("J03 第 2 问选错 → 3/8 分，不是「全错 0 分」",
          out is not None and out[1]["sub_got"] == "3.00",
          f"got={out[1]['sub_got'] if out else '-'}")
    check("J04 3/8 缩放到卷面 8 分仍是 3 分（比例口径）",
          out is not None and out[0].score_of(Decimal("8")) == Decimal("3.00"),
          str(out[0].score_of(Decimal("8"))) if out else "-")

    # ★★ 核心否决：有一个小问判不了 → **整题**交人工，不许给半成品分
    mixed = SUBS_OK + [
        {"no": 3, "qtype": "DRAWING", "answer": {"text": ""}, "score": "4"},
    ]
    out = GradingService._auto_grade_multi(
        item=_item(mixed),
        resp=_resp({"1": {"value": True}, "2": {"value": "B"}, "3": {"text": ""}}),
    )
    check("J05 混入作图小问 → 返回 None（整题交人工，不判半成品分）",
          out is None, str(out))

    out = GradingService._auto_grade_multi(
        item=_item(SUBS_OK), resp=_resp(None))
    check("J06 学生没按小问作答（答题卡只有涂点）→ 交人工而不是判 0 分",
          out is None, str(out))

    zero = [{"no": 1, "qtype": "TRUE_FALSE", "answer": {"value": True}, "score": "0"}]
    out = GradingService._auto_grade_multi(
        item=_item(zero), resp=_resp({"1": {"value": True}}))
    check("J07 某问配分为 0 → 交人工（比例为 0 无从谈起）",
          out is None, str(out))

    out = GradingService._auto_grade_multi(
        item=_item(SUBS_OK),
        resp=_resp({"1": {"value": True}}),
    )
    check("J08 学生漏答一问 → 该问 0 分、其余照判（不是整题作废）",
          out is not None and out[1]["sub_got"] == "3.00",
          f"got={out[1]['sub_got'] if out else '-'}")

    multi = [
        {"no": 1, "qtype": "MULTIPLE_CHOICE",
         "answer": {"value": ["A", "B", "C"]}, "score": "4"},
    ]
    out_off = GradingService._auto_grade_multi(
        item=_item(multi), resp=_resp({"1": {"value": ["A", "B"]}}))
    out_on = GradingService._auto_grade_multi(
        item=_item(multi), resp=_resp({"1": {"value": ["A", "B"]}}),
        multi_cfg=MultiChoiceConfig(allow_partial=True, partial_factor=0.5))
    check("J09 多选部分分关闭 → 漏选 0 分（默认不替学校决定）",
          out_off is not None and out_off[1]["sub_got"] == "0.00",
          f"got={out_off[1]['sub_got'] if out_off else '-'}")
    # ★ 1.32 而不是 1.33：`grade_multi_choice()` 先把比例量化到 2 位
    #   （2/3×0.5 → 0.33），再乘配分 4 → 1.32。这与**单题多选**的口径
    #   完全一致 —— 小问必须复用同一套判分，不能自己另算一遍。
    check("J10 部分分开启 → 2/3×0.5 给 1.32 分（与单题多选同口径）",
          out_on is not None and out_on[1]["sub_got"] == "1.32",
          f"got={out_on[1]['sub_got'] if out_on else '-'}")

    doubt = [{"no": 1, "qtype": "SINGLE_CHOICE",
              "answer": {"value": "A"}, "score": "5"}]
    out = GradingService._auto_grade_multi(
        item=_item(doubt), resp=_resp({"1": {"value": ["A", "C"]}}))
    check("J11 某问多涂 → 整题 needs_review（不替学生选一个）",
          out is not None and out[0].needs_review,
          f"needs_review={out[0].needs_review if out else '-'}")

    section("A 组 · 学生作答的形态归一")
    check("A01 裸值也能用（'A' / true，不带 value 壳）",
          GradingService._sub_student_answer("A", "SINGLE_CHOICE") == "A"
          and GradingService._sub_student_answer(True, "TRUE_FALSE") is True,
          "裸字符串与裸布尔")
    check("A02 填空落库是列表（不猜分隔符）",
          GradingService._sub_student_answer(
              {"blanks": ["甲", "乙"]}, "FILL_BLANK") == ["甲", "乙"],
          "['甲', '乙']")
    check("A03 填空只给一个字符串时也包成列表",
          GradingService._sub_student_answer(
              {"value": "甲"}, "FILL_BLANK") == ["甲"], "['甲']")
    check("A04 `{text: …}` 形态能取到值（主观小问的作答）",
          GradingService._sub_student_answer(
              {"text": "因为……"}, "SHORT_ANSWER") == "因为……", "因为……")


# ══════════════════════════════════════════════════════════════
#  落库契约：按小问录分（**在必定回滚的事务里**自建数据）
# ══════════════════════════════════════════════════════════════


def part_db(org, course) -> None:
    from apps.assignment.models import Assignment
    from apps.grading.models import ScoreResult
    from apps.org.models import Classroom
    from apps.paper.models import PaperItem
    from apps.questionbank.models import Question

    section("M 组 · 按小问录分的落库契约")
    stamp = timezone.now().strftime("%H%M%S")
    # ★ 全程一个事务，末尾 `set_rollback(True)`：本段造的数据一条都不留在库里。
    with transaction.atomic():
        # ★ 题必须有主人（V-189）：`created_by_id` 是 NOT NULL。
        from django.contrib.auth import get_user_model as _gum

        _owner = _gum().objects.filter(
            org_id=org.id, deleted_at__isnull=True,
        ).order_by("id").first()
        if _owner is None:
            raise SystemExit(f"✗ 机构 #{org.id} 没有任何用户，无法造验收题")

        paper = PaperService.create_paper(
            org_id=org.id, course_id=course.id,
            title=f"TEST-MULTI-SCORE-{stamp}")
        q = Question.objects.create(
            org=org, course=course, subject=course.code,
            type="CALCULATION",
            stem_text=f"TEST 整题录分 {stamp}（应随事务回滚）",
            status="APPROVED", answer={},
            sub_questions=[
                {"no": 1, "qtype": "TRUE_FALSE",
                 "answer": {"value": True}, "score": 3},
                {"no": 2, "qtype": "SHORT_ANSWER",
                 "answer": {"text": "略"}, "score": 5},
            ],
            sub_count=2,
            created_by=_owner,
        )
        item = PaperItem.objects.create(
            org=org, paper=paper, question=q, seq=1,
            score=Decimal("8"),
            snapshot_json={"answer": {}, "sub_questions": [
                {"no": 1, "qtype": "TRUE_FALSE",
                 "answer": {"value": True}, "score": "3"},
                {"no": 2, "qtype": "SHORT_ANSWER",
                 "answer": {"text": "略"}, "score": "5"},
            ]},
        )
        room = Classroom.objects.create(
            org=org, name=f"TEST-MULTI-{stamp}", grade="验收年级",
            grade_band="SECONDARY_VOCATIONAL",
            academic_year="2026-2027", status="ACTIVE")
        a = Assignment.objects.create(
            org=org, paper=paper, classroom=room,
            title=f"TEST-MULTI-{stamp}",
            start_at=timezone.now(),
            end_at=timezone.now() + timedelta(hours=2),
        )
        stu_id = _any_student_id(org.id)
        # ★ `record_online` 走的是「按学生卷面顺序定位原题」，
        #   所以这个人必须在**任务名单**里（否则报「该学生不在本任务名单里」）。
        #   不造名单行就只能绕过学生端、直接写 Response ——
        #   那样 R 组验的就不是「学生提交」这条链路了。
        from apps.assignment.models import AssignmentStudent

        AssignmentStudent.objects.create(
            org=org, assignment=a, student_id=stu_id,
            student_no="TESTMULTI01", student_name="验收学生",
            # ★ 卷面顺序必须写：发布时会写，这里自建名单行得自己给，
            #   否则 `ordering_for_row` 报「该生的卷面顺序为空」。
            question_order=[item.id],
        )

        obj = GradingService.enter_manual_score(
            org_id=org.id, assignment_id=a.id, student_id=stu_id,
            paper_item_id=item.id, sub_scores={1: 3, 2: 4},
        )
        check("M01 逐问给分 → 总分 = 各问之和（3+4=7）",
              obj.score == Decimal("7.00"), str(obj.score))
        subs = (obj.score_points or {}).get("subs") or []
        check("M02 明细落 `score_points.subs`，逐问带 score/max",
              [d["score"] for d in subs] == ["3.00", "4.00"]
              and [d["max"] for d in subs] == ["3", "5"],
              str(subs))
        check("M03 明细里记下「没填的小问」而不是静默按 0",
              (obj.score_points or {}).get("subs_missing") == [],
              str((obj.score_points or {}).get("subs_missing")))

        obj2 = GradingService.enter_manual_score(
            org_id=org.id, assignment_id=a.id, student_id=stu_id,
            paper_item_id=item.id, sub_scores={2: 5},
        )
        check("M04 漏给第 1 问 → 按 0 计分，但 `subs_missing` 点名",
              obj2.score == Decimal("5.00")
              and (obj2.score_points or {}).get("subs_missing") == [1],
              f"score={obj2.score} missing="
              f"{(obj2.score_points or {}).get('subs_missing')}")

        try:
            GradingService.enter_manual_score(
                org_id=org.id, assignment_id=a.id, student_id=stu_id,
                paper_item_id=item.id, sub_scores={1: 9},
            )
        except Exception as e:  # noqa: BLE001
            # ★ `ZfError` 的错误码在 `zf_code`（`code` 是 DRF 的通用字段），
            #   取错属性会得到类名 —— 那等于没验错误码。
            code = str(getattr(e, "zf_code", "") or type(e).__name__)
            check("M05 某问超配分被拒（9 > 3），错误码不是泛化 400",
                  "EXCEED_MAX" in code, code)
        else:
            check("M05 某问超配分被拒（9 > 3），错误码不是泛化 400",
                  False, "没报错")

        try:
            GradingService.enter_manual_score(
                org_id=org.id, assignment_id=a.id, student_id=stu_id,
                paper_item_id=item.id, sub_scores={1: 3, 2: 4},
                score=Decimal("8"),
            )
        except Exception as e:  # noqa: BLE001
            check("M06 整题分与小问和不一致 → 报错（不许两处分数分叉）",
                  "不一致" in str(e), str(e)[:60])
        else:
            check("M06 整题分与小问和不一致 → 报错（不许两处分数分叉）",
                  False, "没报错")

        try:
            GradingService.enter_manual_score(
                org_id=org.id, assignment_id=a.id, student_id=stu_id,
                paper_item_id=item.id, sub_scores={9: 1},
            )
        except Exception as e:  # noqa: BLE001
            check("M07 给小问序号不存在 → 报错并说清有哪几问",
                  "第 9 问不存在" in str(e), str(e)[:60])
        else:
            check("M07 给小问序号不存在 → 报错并说清有哪几问",
                  False, "没报错")

        # ══════════════════════════════════════════════════
        #  P 组 · 题目分析按小问聚合（`analytics/item_analysis`）
        # ══════════════════════════════════════════════════
        #  ★ 顺序有讲究：先验「只给总分时**没有**小问明细」，
        #    再验「逐问给分时明细齐全」。反过来做就验不出前者
        #    （明细会被后一次写入覆盖掉）。
        from apps.analytics.item_analysis import compute_item_stats

        GradingService.enter_manual_score(
            org_id=org.id, assignment_id=a.id, student_id=stu_id,
            paper_item_id=item.id, score=Decimal("6"),
        )
        stats = compute_item_stats(org.id, a.id, persist=False)
        row = next(
            (r for r in stats["items"] if r["paper_item_id"] == item.id),
            None,
        )
        subs_stat = (row or {}).get("sub_items") or []
        check("P05 整题只给总分 → 小问明细为空（不按配分比例摊，那是编数据）",
              len(subs_stat) == 2
              and all(s["p"] is None and s["n"] == 0 for s in subs_stat),
              str([(s["no"], s["p"], s["n"]) for s in subs_stat]))
        check("P06 只给总分时如实报样本缺口（missing = 已批人次）",
              bool(subs_stat)
              and all(s["missing"] == 1 for s in subs_stat),
              str([s["missing"] for s in subs_stat]))

        GradingService.enter_manual_score(
            org_id=org.id, assignment_id=a.id, student_id=stu_id,
            paper_item_id=item.id, sub_scores={1: 2, 2: 4},
        )
        stats = compute_item_stats(org.id, a.id, persist=False)
        row = next(
            (r for r in stats["items"] if r["paper_item_id"] == item.id),
            None,
        )
        subs_stat = (row or {}).get("sub_items") or []
        check("P01 题目分析对整题给出逐小问明细（2 问）",
              len(subs_stat) == 2, f"{len(subs_stat)} 问")
        if len(subs_stat) == 2:
            check("P02 第 (1) 问得分率 = 2/3（口径同 `difficulty_index`）",
                  subs_stat[0]["p"] == 0.6667, str(subs_stat[0]["p"]))
            check("P03 第 (2) 问得分率 = 4/5",
                  subs_stat[1]["p"] == 0.8, str(subs_stat[1]["p"]))
            check("P04 小问 n 与 missing 按明细如实统计（1 人已批、0 缺明细）",
                  subs_stat[0]["n"] == 1 and subs_stat[0]["missing"] == 0,
                  f"n={subs_stat[0]['n']} missing={subs_stat[0]['missing']}")

        # ══════════════════════════════════════════════════
        #  R 组 · 学生端提交整题作答 → 落 `answer_json.subs`
        # ══════════════════════════════════════════════════
        #  ★ 这一条把「学生作答」与「判分读 subs」接起来：
        #    两边各自的键名对不上时不报错，只表现为整题判 0 分。
        from apps.response.services import ResponseService

        resp = ResponseService.record_online(
            org_id=org.id, assignment_id=a.id, student_id=stu_id,
            sheet_seq=1,
            subs={"1": {"value": True}, "2": {"text": "略"}},
        )
        subs_json = (resp.answer_json or {}).get("subs") or {}
        check("R01 学生逐问作答落 `answer_json.subs`（键是小问序号）",
              subs_json.get("1") == {"value": True}
              and subs_json.get("2") == {"text": "略"},
              str(subs_json))

        verdict = GradingService._auto_grade_multi(
            item=item, resp=resp,
        )
        check("R02 该作答被判成「整题交人工」（含主观小问，不给半成品分）",
              verdict is None, str(verdict))

        # ★ 只有客观小问的整题才自动判得动：换成两问都能判的快照
        item.snapshot_json = {
            "type": "CALCULATION",
            "answer": {},
            "sub_questions": [
                {"no": 1, "qtype": "TRUE_FALSE",
                 "answer": {"value": True}, "score": "3",
                 "options": [{"label": "A", "content_text": "正确"},
                             {"label": "B", "content_text": "错误"}]},
                {"no": 2, "qtype": "SINGLE_CHOICE",
                 "answer": {"value": "B"}, "score": "5",
                 "options": [{"label": "A", "content_text": "甲"},
                             {"label": "B", "content_text": "乙"}]},
            ],
        }
        resp2 = ResponseService.record_online(
            org_id=org.id, assignment_id=a.id, student_id=stu_id,
            sheet_seq=1,
            subs={"1": {"value": True}, "2": {"value": "B"}},
        )
        verdict2 = GradingService._auto_grade_multi(
            item=item, resp=resp2,
        )
        check("R03 全客观小问 → 能自动判（3+5 满分 → 比例 1）",
              verdict2 is not None
              and str(verdict2[0].ratio) in ("1", "1.0000"),
              str(verdict2[0].ratio) if verdict2 else "None")

        # ══════════════════════════════════════════════════
        #  W 组 · 批改工作台（按人批）能不能拿到逐问口径
        # ══════════════════════════════════════════════════
        #  ★ 工作台与阅卷页是两条轴：阅卷页 `review/…/students/` 按题批，
        #    工作台 `students/{sid}/items/` 按人批。前者早就有小问清单，
        #    后者此前**一个小问都不下发** —— 老师只能给整题一个总分，
        #    学情于是永远聚合不到小问，而且界面上看不出少了什么。
        from apps.grading.selectors import GradingSelector

        # 一道**独立题**（无小问）做对照：不加这条，「所有题都弹逐问对话框」
        # 这种错法验不出来。
        from django.contrib.auth import get_user_model as _gum2

        _owner2 = _gum2().objects.filter(
            org_id=org.id, deleted_at__isnull=True,
        ).order_by("id").first()
        if _owner2 is None:
            raise SystemExit(f"✗ 机构 #{org.id} 没有任何用户，无法造验收题")

        q_plain = Question.objects.create(
            org=org, course=course, subject=course.code,
            type="SINGLE_CHOICE",
            stem_text=f"TEST 独立题 {stamp}（应随事务回滚）",
            status="APPROVED", answer={"value": "A"},
            sub_questions=[], sub_count=0,
            created_by=_owner2,
        )
        item_plain = PaperItem.objects.create(
            org=org, paper=paper, question=q_plain, seq=2,
            score=Decimal("5"),
            snapshot_json={"answer": {"value": "A"}, "answer_text": "A"},
        )

        rows = GradingSelector.student_items(org.id, a.id, stu_id)["items"]
        by_id = {r["paper_item_id"]: r for r in rows}
        row_multi = by_id.get(item.id) or {}
        row_plain = by_id.get(item_plain.id) or {}

        check("W01 独立题不下发小问（否则界面会给所有题都弹逐问对话框）",
              row_plain.get("sub_questions") == []
              and row_plain.get("sub_scores") == {},
              f"sub_questions={row_plain.get('sub_questions')}")
        check("W02 整题下发小问清单（2 问，带配分与参考答案）",
              [s["no"] for s in row_multi.get("sub_questions") or []]
              == [1, 2]
              and [s["score"] for s in row_multi["sub_questions"]]
              == ["3", "5"]
              and row_multi["sub_questions"][0]["answer_text"] == "正确",
              str(row_multi.get("sub_questions"))[:120])
        check("W03 逐问学生作答按题型转成中文（判断题不是 `true`）",
              [s["student_answer"]
               for s in row_multi.get("sub_questions") or []]
              == ["正确", "B"],
              str([s.get("student_answer")
                   for s in row_multi.get("sub_questions") or []]))
        check("W04 整题级学生答案按小问拼行，不是原始 JSON",
              row_multi.get("student_answer") == "(1) 正确\n(2) B",
              repr(row_multi.get("student_answer"))[:80])
        check("W05 已录的小问分如实下发（P 组录的 2 + 4）",
              row_multi.get("sub_scores") == {"1": "2.00", "2": "4.00"},
              str(row_multi.get("sub_scores")))

        # ★ 只给总分时 `sub_scores` 必须是**空对象**（不能补 0）：
        #   界面据此显示「仅总分」，而不是替老师编一份明细。
        GradingService.enter_manual_score(
            org_id=org.id, assignment_id=a.id, student_id=stu_id,
            paper_item_id=item.id, score=Decimal("6"),
        )
        rows = GradingSelector.student_items(org.id, a.id, stu_id)["items"]
        row_multi = next(
            (r for r in rows if r["paper_item_id"] == item.id), {})
        check("W06 整题只给总分 → `sub_scores` 为空（不把总分摊成各问）",
              row_multi.get("sub_scores") == {},
              str(row_multi.get("sub_scores")))

        # ★ 显式回滚：本段造的数据一条都不留。
        #   ★ 用 `set_rollback(True)` 而不是「抛个哨兵异常再捕获」：
        #     `verify_api_contracts.py` 的清理判据认「`finally:` 或
        #     `set_rollback(True)` + `atomic()`」两种保证 —— 那是机械判据，
        #     哨兵异常等效但字面上不算。与其放宽判据，不如用标准写法：
        #     它也确实更直白（不用为一个控制流造一个异常类）。
        transaction.set_rollback(True)

    left = (ScoreResult.objects.filter(paper_item__paper__title__startswith=
                                       f"TEST-MULTI-SCORE-{stamp}").count()
            + PaperItem.objects.filter(
                paper__title__startswith=f"TEST-MULTI-SCORE-{stamp}").count()
            + Question.objects.filter(
                stem_text__contains=f"TEST 整题录分 {stamp}").count()
            + Question.objects.filter(
                stem_text__contains=f"TEST 独立题 {stamp}").count())
    check("M08 事务回滚后一行都没留（自建数据不留痕）", left == 0, f"{left} 行")


# ══════════════════════════════════════════════════════════════
#  学生端：逐问作答（下发 / 提交归一）—— 纯逻辑，不碰库
# ══════════════════════════════════════════════════════════════


def _expect_raise(label: str, fn, needle: str) -> None:
    """断言「必须报错，且报错说清了原因」。"""
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        check(label, needle in str(e), str(e)[:90])
    else:
        check(label, False, "没报错")


SUBS_SNAP = {
    "sub_questions": [
        {"no": 1, "qtype": "TRUE_FALSE", "stem_text": "壁厚大于 10 mm。",
         "answer": {"value": True}, "answer_text": "正确", "score": 2,
         "options": [{"label": "A", "content_text": "正确"},
                     {"label": "B", "content_text": "错误"}]},
        {"no": 2, "qtype": "MULTIPLE_CHOICE", "stem_text": "选出两个。",
         "answer": {"value": ["A", "C"]}, "answer_text": "AC", "score": 4,
         "options": [{"label": "A", "content_text": "甲"},
                     {"label": "B", "content_text": "乙"},
                     {"label": "C", "content_text": "丙"},
                     {"label": "D", "content_text": "丁"}]},
        {"no": 3, "qtype": "FILL_BLANK", "stem_text": "____ 与 ____",
         "answer": {"blanks": [{"accepted": ["甲"]}, {"accepted": ["乙"]}]},
         "answer_text": "甲；乙", "score": 4},
        {"no": 4, "qtype": "CALCULATION", "stem_text": "求 F。",
         "answer": {"text": "F=ma"}, "answer_text": "F=ma", "score": 6},
        {"no": 5, "qtype": "SINGLE_CHOICE", "stem_text": "选一个。",
         "answer": {"value": "B"}, "answer_text": "B", "score": 4,
         "options": [{"label": "A", "content_text": "甲"},
                     {"label": "B", "content_text": "乙"}]},
    ],
}


def part_student() -> None:
    """学生端能不能真正逐问作答 —— 这是整题化链路的最后一环。

    ★ 不下发小问 → 学生端只有一个大文本框 → 交上来的 `answer_json`
      里没有 `subs` → `_auto_grade_multi()` 整题交人工。
      也就是说：**没有这一环，整题自动判分永远不会发生**。
    """
    section("K 组 · 学生端逐问作答")

    from apps.assignment.views import _student_sub_questions
    from apps.response.services import normalize_sub_answers

    down = _student_sub_questions(SUBS_SNAP)
    check("K01 小问按下发按 no 升序（判分按序号对位）",
          [s["no"] for s in down] == [1, 2, 3, 4, 5],
          str([s["no"] for s in down]))
    check("K02 下发只有作答必需字段（answer / answer_text 一个字节都不出站）",
          all(set(s) == {"no", "type", "score", "stem_html", "stem_text",
                         "options"} for s in down),
          str(sorted(down[0])))
    check("K03 小问选项转成学生端契约（position_label = 题库 label）",
          down[0]["options"][0]["position_label"] == "A"
          and down[0]["options"][0]["sheet_label"] == "A",
          str(down[0]["options"][0]))
    check("K04 下发的内容里没有答案文本",
          "正确" not in down[1]["stem_text"] + down[1]["stem_html"],
          down[1]["stem_text"])

    item = SimpleNamespace(
        snapshot_json=SUBS_SNAP,
        question=SimpleNamespace(sub_questions=[]),
    )

    got = normalize_sub_answers(item, {
        "1": {"value": "T"},
        "2": {"value": ["C", "A"]},
        "3": {"blanks": ["甲", "乙"]},
        "4": {"text": "F=ma"},
        "5": {"value": "B"},
    })
    check("K05 判断题作答归一成布尔（'T' → True）",
          got["1"] == {"value": True}, str(got["1"]))
    check("K06 多选归一成字母串并按字母序（['C','A'] → 'AC'）",
          got["2"] == {"value": "AC"}, str(got["2"]))
    check("K07 填空按空给列表（顺序即空的顺序）",
          got["3"] == {"blanks": ["甲", "乙"]}, str(got["3"]))
    check("K08 主观小问存原文", got["4"] == {"text": "F=ma"}, str(got["4"]))
    check("K09 单选归一成单个字母", got["5"] == {"value": "B"}, str(got["5"]))

    _expect_raise(
        "K10 单选给两个选项 → 报错（不替学生挑一个）",
        lambda: normalize_sub_answers(item, {"5": {"value": "AB"}}),
        "单选")
    _expect_raise(
        "K11 小问序号不存在 → 报错并说清有哪几问",
        lambda: normalize_sub_answers(item, {"9": {"text": "x"}}),
        "第 9 问不存在")
    _expect_raise(
        "K12 判断题作答无法归一 → 报错（不许静默判 0 分）",
        lambda: normalize_sub_answers(item, {"1": {"value": "也许"}}),
        "判断题")
    _expect_raise(
        "K13 填空题传成 text（键名不对）→ 报错，而不是静默判 0 分",
        lambda: normalize_sub_answers(item, {"3": {"text": "甲"}}),
        "填空题")
    _expect_raise(
        "K14 没有小问的题按小问提交 → 报错",
        lambda: normalize_sub_answers(
            SimpleNamespace(snapshot_json={},
                            question=SimpleNamespace(sub_questions=[])),
            {"1": {"text": "x"}}),
        "没有小问")


def _any_student_id(org_id: int) -> int:
    """取一个本机构的学生 id（只读，不建账号）。

    ★ 不在此处新建学生账号：`enter_manual_score` 只做 FK 落库，
      `student_id` 指向谁不影响本次判据，而建账号要连带清名册（见
      `verify_grading_services.py` 里那一大段 cleanup 的由来）。
    """
    from apps.accounts.models import User

    u = User._base_manager.filter(org_id=org_id).order_by("id").first()
    return u.id if u else 1


def part_layout() -> None:
    """L 组：整题在**卷面上**必须把每个小问连排出来。

    ★ 这是「整题化」最容易漏的一层：题库结构与判分都对了，但排版层不认
      `sub_questions`，印出来的卷子只剩一段材料、一个问题都没有 ——
      而且排版不报错，老师要到打印出来才发现。
    """
    from apps.paper import layout as L

    section("L 组 · 卷面上的小问连排")
    subs = [
        {"no": 1, "qtype": "TRUE_FALSE",
         "stem_text": "该零件的最小壁厚大于 10 mm。",
         "options": [{"label": "A", "content_text": "正确"},
                     {"label": "B", "content_text": "错误"}],
         "score": "2"},
        {"no": 2, "qtype": "DRAWING",
         "stem_text": "在图上标注基准面 A。", "options": [], "score": "4"},
    ]
    lines = L.sub_question_lines(subs, 165.0, 10.5)
    check("L01 每个小问一行，序号是全角 （n）",
          lines and lines[0].startswith("（1）") and lines[1].startswith("（2）"),
          str(lines))
    check("L02 判断小问把选项印在题干后面（不另起一列）",
          "A. 正确" in lines[0] and "B. 错误" in lines[0], lines[0])
    check("L03 没有小问时不产行（不许插空行）",
          L.sub_question_lines([], 165.0, 10.5) == []
          and L.sub_question_lines([{"no": 1, "stem_text": ""}],
                                   165.0, 10.5) == [], "[]")

    lay = L.plan_layout(title="T", sections=[{
        "order": 1, "title": "三、分析题", "type": "CALCULATION",
        "seqs": [1], "types": {1: "CALCULATION"},
        "stems": {1: "如图所示的机构，回答下列问题。"},
        "scores": {1: 8.0}, "subs_by_seq": {1: subs},
    }])
    body: list[str] = []
    for p in lay.pages:
        for b in p.blocks:
            body.extend(getattr(b, "stem_lines", None)
                        or getattr(b, "lines", None) or [])
    text = "\n".join(body)
    check("L04 `plan_layout` 把材料与小问排进同一题块（材料在前）",
          "回答下列问题" in text and "（1）" in text and "（2）" in text,
          text.replace("\n", " / ")[:80])
    check("L05 小问紧跟材料之后，中间不夹别的块",
          text.index("（1）") > text.index("回答下列问题"), "顺序正确")


def main() -> int:
    part_pure()
    part_layout()
    part_student()

    from apps.knowledge.models import Course
    from apps.org.models import Org

    org = Org._base_manager.filter(name="测试学校").first()
    course = None
    if org is not None:
        course = Course.objects.for_org(org.id).filter(code="JXJC").first()
    if org is None or course is None:
        print("\n  SKIP M 组：找不到「测试学校」或课程 JXJC —— "
              "落库契约需要真库真机构，**不拿假 org 顶上**。")
    else:
        part_db(org, course)

    print("\n" + "-" * 60)
    print(f"PASS {PASS} / FAIL {FAIL}")
    if FAILED:
        print("失败项：" + "；".join(FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
