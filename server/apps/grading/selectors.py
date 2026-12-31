"""批改（客观题、填空、主观题录分） · 只读查询。

★ 禁止写操作。返回 QuerySet 或 dataclass。
★ 取数必须带机构：`Model.objects.for_org(org_id)`。
"""

from __future__ import annotations

from typing import Any

from django.db.models import Count, QuerySet, Sum

from apps.common.constants import SCORE_FINAL_STATES, ScoreState
from apps.grading.models import ScoreResult


class GradingSelector:
    """批改查询。"""

    # ── 列表 ──
    @staticmethod
    def list_scores(
        org_id: int,
        *,
        assignment_id: int | None = None,
        student_id: int | None = None,
        paper_item_id: int | None = None,
        states: list[str] | None = None,
        methods: list[str] | None = None,
        only_needs_review: bool = False,
        only_final: bool = False,
    ) -> QuerySet[ScoreResult]:
        """评分列表。

        ★ 预取 `paper_item` / `student` / `paper_item__question` / `response`：
          列表要显示题号、学生名、题型，以及**学生答了什么**
          （`student_answer` 读 `response`）。不预取就是
          「45 人 × 25 题 = 1125 次查询」。

        ★★ `paper_item_id`（2026-11-22）：阅卷页的「批改记录」页签要按
          **当前这一题**取全部 AI 结果（含一键后台批改跑出来的那些）。
          前端 `listScores` 早就把 `paper_item_id` 发出去了，视图层却一直
          没接 —— 参数被静默丢弃、返回整卷记录，页签里就会出现
          「第 7 题的记录里夹着第 39 题的人」。
        """
        qs = (
            ScoreResult.objects.for_org(org_id)
            .select_related("paper_item", "paper_item__question", "student",
                            "response")
        )
        if assignment_id:
            qs = qs.filter(assignment_id=assignment_id)
        if student_id:
            qs = qs.filter(student_id=student_id)
        if paper_item_id:
            qs = qs.filter(paper_item_id=paper_item_id)
        if states:
            qs = qs.filter(state__in=states)
        if methods:
            qs = qs.filter(method__in=methods)
        if only_needs_review:
            qs = qs.filter(state="NEEDS_REVIEW")
        if only_final:
            qs = qs.filter(state__in=list(SCORE_FINAL_STATES))
        # ★ 按题号排序：老师是**顺着卷面**看的，不是按提交时间。
        return qs.order_by("paper_item__seq", "student_id")

    @staticmethod
    def get(org_id: int, score_id: int) -> ScoreResult | None:
        return (
            ScoreResult.objects.for_org(org_id)
            .filter(pk=score_id)
            .select_related("paper_item", "paper_item__question", "student",
                            "response")
            .first()
        )

    @staticmethod
    def for_student_item(
        org_id: int, *, assignment_id: int, student_id: int,
        paper_item_id: int,
    ) -> ScoreResult | None:
        """某生某题的评分（用于「单题重批」前的现状查询）。"""
        return (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id,
                    paper_item_id=paper_item_id)
            .select_related("paper_item__question")
            .first()
        )

    # ── 统计 ──
    @staticmethod
    def progress(org_id: int, assignment_id: int) -> dict[str, Any]:
        """批改进度（按状态分组）。★ 教师看板。"""
        rows = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .values("state")
            .annotate(n=Count("id"))
        )
        by_state = {r["state"]: r["n"] for r in rows}
        total = sum(by_state.values())
        # ★★ 「机器已判」必须按 `method` 数，**不能**用
        #   `by_state["AUTO_GRADED"]`：那个口径是「还没被教师确认的机器分」，
        #   教师点过一次批量确认（`AUTO_GRADED → TEACHER_CONFIRMED`）后
        #   就归零，界面会显示「已自动批改 0 题」——与事实正好相反。
        #   `method` 在确认/改分时不变，是这条事实的稳定载体。
        machine = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .auto_graded()
            .count()
        )
        done = sum(
            by_state.get(s, 0)
            for s in ("AUTO_GRADED", "MANUAL_ENTERED",
                      "TEACHER_CONFIRMED", "TEACHER_MODIFIED")
        )
        # ★★ 学生级计数只能从名单口径得出，不能由上面按状态分组反推：
        #   「某生还有 3 题没判」在按状态统计里根本不出现，而前端要靠
        #   `pending_auto` 决定「批改全班」按钮显不显示（2026-11-21）。
        #   直接复用 roster 的计数——两者服务的是同一个页面（批改工作台），
        #   不会多出一次无谓的重复扫描。
        try:
            counts = (GradingSelector.roster(org_id, assignment_id)
                      .get("counts") or {})
        except Exception:      # noqa: BLE001 —— 计数器算不出不该让进度 500
            counts = {}
        return {
            "total": total,
            "by_state": by_state,
            "done": done,
            "needs_review": by_state.get("NEEDS_REVIEW", 0),
            # 机器已落分的题数（与是否被教师确认无关）
            "machine": machine,
            "progress": round(done / total, 4) if total else 0.0,
            # 学生级（工作台按钮显隐与提示文案用）
            "submitted": counts.get("submitted", 0),
            "pending_auto": counts.get("pending_auto", 0),
            "pending_manual": counts.get("pending_manual", 0),
        }

    @staticmethod
    def review_queue(
        org_id: int, assignment_id: int, *, limit: int = 200
    ) -> QuerySet[ScoreResult]:
        """待人工确认队列。

        ★ 按**题号**排序而不是置信度：老师是顺着卷面逐题看的，
          按置信度排会让他在不同题之间跳来跳去。
        """
        return (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, state="NEEDS_REVIEW")
            .select_related("paper_item__question", "student")
            .order_by("paper_item__seq", "student_id")[:limit]
        )

    @staticmethod
    def state_summary(org_id: int, assignment_id: int) -> dict[str, Any]:
        """分数分布摘要（教师看板用）。"""
        agg = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .aggregate(total=Sum("score"), full=Sum("max_score"))
        )
        return {
            "sum_score": float(agg["total"] or 0),
            "sum_max_score": float(agg["full"] or 0),
        }

    # ── ★ 批改工作台的「学生名单」视图 ──
    @staticmethod
    def roster(org_id: int, assignment_id: int) -> dict[str, Any]:
        """按**学生**汇总交卷情况与批改进度（2026-10-17 新增）。

        ★★ 2026-10-19：新增 `grading_state`。老师真正要回答的是
        「这个人现在该我做什么」，而不是「有几条评分记录」：

          NOT_SUBMITTED   未交卷
          PENDING_AUTO    还有客观题没自动批
          PENDING_MANUAL  客观题批完了，但填空/主观题还没录分
          DONE            该自动批的都批了、该人工录的都录了

        ★★ 扫描来源与线上来源的「可自动批改题数」不同：

          扫描：只有选择题、判断题能自动判；填空题必须人工录分
                （卡上只有涂点，没有文字答案）。
          线上：填空题也有文本答案，可自动判。

        否则界面会出现「扫描卡填空题显示已批改，实际 0 分」的静默错误。
        """
        from apps.assignment.models import Assignment, AssignmentStudent
        from apps.paper.models import PaperItem
        from apps.response.models import Response, StudentTotalScore

        from apps.common.constants import (
            AUTO_GRADABLE_TYPES as ONLINE_AUTO_TYPES,
        )

        #: 扫描来源只能自动判这些；填空/简答/作文一律人工。
        scan_auto_types = frozenset({
            "SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE",
        })

        a = (Assignment.objects.for_org(org_id)
             .filter(pk=assignment_id).only("paper_id", "title").first())
        if a is None:
            return {"assignment_id": assignment_id, "item_count": 0,
                    "auto_item_count": 0, "subjective_item_count": 0,
                    "counts": {}, "items": []}

        rows = list(
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .order_by("student_no", "id")
        )

        qtype_rows = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=a.paper_id)
            .values("id", "seq", "question__type", "score", "section_title")
        )
        item_count = len(qtype_rows)
        online_auto_ids = {
            int(r["id"]) for r in qtype_rows
            if (r["question__type"] or "") in ONLINE_AUTO_TYPES
        }
        scan_auto_ids = {
            int(r["id"]) for r in qtype_rows
            if (r["question__type"] or "") in scan_auto_types
        }
        all_ids = {int(r["id"]) for r in qtype_rows}
        online_manual_ids = all_ids - online_auto_ids
        scan_manual_ids = all_ids - scan_auto_ids

        by_student: dict[int, dict[str, int]] = {}
        scored_items: dict[int, set[int]] = {}
        # ★★ 待自动批改的**分母**只能是「有生效作答」的客观题。
        #   OMR 未识别到涂点（NO_MARK / 老卡 UNCERTAIN）时 `_write_auto_responses`
        #   不写 Response，`auto_grade_item` 也刻意「无作答不建评分记录」——
        #   这类题不是「没批」，是「没得批」。若仍算进 auto_ids，老师把 29 题
        #   全 TEACHER_CONFIRMED 后，剩下这 1 题会让状态永远停在 PENDING_AUTO，
        #   点「批改」重跑还是同样结果（死循环）。测试1020(428) 陈嘉佑 seq6 /
        #   陈乙哲 seq25 就是这么卡的。口径与 auto_grade_item 取数一致：
        #   只看 superseded_by__isnull=True 的生效作答。
        answered_items: dict[int, set[int]] = {}
        for _sid, _pid in (Response.objects.for_org(org_id)
                           .filter(assignment_id=assignment_id,
                                   superseded_by__isnull=True)
                           .values_list("student_id", "paper_item_id")):
            if _sid is not None:
                answered_items.setdefault(int(_sid), set()).add(int(_pid))

        for r in (ScoreResult.objects.for_org(org_id)
                  .filter(assignment_id=assignment_id)
                  .values("student_id", "paper_item_id", "state")):
            sid = r["student_id"]
            if sid is None:
                continue
            by_student.setdefault(sid, {})[r["state"]] = (
                by_student.setdefault(sid, {}).get(r["state"], 0) + 1)
            # ★ VOID 不算「已产生有效评分」，否则作废后该题永远不再待批
            if r["state"] != "VOID":
                scored_items.setdefault(sid, set()).add(
                    int(r["paper_item_id"]))

        totals = {
            sid: str(total)
            for sid, total in (StudentTotalScore.objects.for_org(org_id)
                               .filter(assignment_id=assignment_id)
                               .values_list("student_id", "total_score"))
            if sid is not None
        }

        # ★ 扫描页：批改工作台左侧要显示"该生扫描图"。
        #   一次查询聚合，避免 45 人 × N 页的 N+1。
        from apps.omr.models import ScanCard

        scan_by_student: dict[int, list[dict[str, Any]]] = {}
        for c in (ScanCard.objects.for_org(org_id)
                  .filter(assignment_id=assignment_id)
                  .exclude(status="VOID")
                  .exclude(student__isnull=True)
                  .order_by("student_id", "page_no", "id")):
            scan_by_student.setdefault(c.student_id, []).append({
                "card_id": c.id,
                "page_no": c.page_no,
                "status": c.status,
                "status_label": _scan_status_label(c.status),
                "raw_asset_id": c.raw_asset_id,
                "display_asset_id": (
                    c.display_asset_id or c.rectified_asset_id
                    or c.raw_asset_id),
                "source_image_asset_id": c.source_image_asset_id,
                "group_key": c.group_key,
            })

        # 只按扫描卡归属不到的学生，用 Response 来源兜底（已归属的卡优先）
        scan_student_ids = set(scan_by_student)
        scan_student_ids |= {
            sid for sid in (
                Response.objects.for_org(org_id)
                .filter(assignment_id=assignment_id,
                        source="SCAN_UPLOAD")
                .values_list("student_id", flat=True)
                .distinct()
            ) if sid is not None
        }

        items: list[dict[str, Any]] = []
        for row in rows:
            sid = row.student_id or 0
            states = by_student.get(row.student_id or 0, {})
            scored = sum(states.values())
            needs_review = states.get("NEEDS_REVIEW", 0)
            confirmed = (states.get("TEACHER_CONFIRMED", 0)
                         + states.get("TEACHER_MODIFIED", 0))
            submitted = bool(
                row.submitted_at is not None
                or row.status in ("SUBMITTED", "SCANNED", "GRADED")
            )
            scan_pages = scan_by_student.get(sid, [])
            answer_source = (
                "SCAN" if (scan_pages or sid in scan_student_ids)
                else "ONLINE")
            auto_ids = scan_auto_ids if answer_source == "SCAN" \
                else online_auto_ids
            manual_ids = scan_manual_ids if answer_source == "SCAN" \
                else online_manual_ids
            scored_set = scored_items.get(sid, set())
            answered_set = answered_items.get(sid, set())
            # ★ 只对「有作答」的客观题计待批分母；无作答的客观题不产生评分
            #   是设计行为（见上），不能让它们永远挂在待批里。
            auto_pending_ids = auto_ids & answered_set
            scored_auto = len(scored_set & auto_pending_ids)
            scored_manual = len(scored_set & manual_ids)
            remaining_auto = max(0, len(auto_pending_ids) - scored_auto)
            remaining_manual = max(0, len(manual_ids) - scored_manual)

            if not submitted:
                grading_state = "NOT_SUBMITTED"
            elif remaining_auto > 0:
                grading_state = "PENDING_AUTO"
            elif remaining_manual > 0:
                grading_state = "PENDING_MANUAL"
            else:
                grading_state = "DONE"

            scan_status = ""
            if scan_pages:
                priority = {"NEEDS_REVIEW": 5, "FAILED": 4, "PENDING": 3,
                            "AUTO_OK": 2, "REVIEWED": 1}
                scan_status = max(
                    (p["status"] for p in scan_pages),
                    key=lambda s: priority.get(s, 0))

            items.append({
                #: ★ 学生身份行 id（前端所有「按学生」的调用都用它）
                "student_id": row.student_id,
                #: 名单行 id（单生详情接口用它）
                "row_id": row.id,
                "student_no": row.student_no,
                "student_name": row.student_name,
                "status": row.status,
                "status_label": _student_status_label(row.status),
                "submitted": submitted,
                "entered_at": row.entered_at,
                "submitted_at": row.submitted_at,
                "item_count": item_count,
                #: ★ 该生来源下「机器能批」的题数
                "auto_item_count": len(auto_ids),
                "subjective_item_count": len(manual_ids),
                "manual_item_count": len(manual_ids),
                "scored": scored,
                "scored_auto": scored_auto,
                "scored_manual": scored_manual,
                "remaining_auto": remaining_auto,
                "remaining_manual": remaining_manual,
                "auto_graded": states.get("AUTO_GRADED", 0),
                "needs_review": needs_review,
                "confirmed": confirmed,
                #: 兼容字段：至少产生过一条评分
                "graded": grading_state == "DONE",
                "has_scores": scored > 0,
                #: 机器能批的部分是否批完
                "auto_done": remaining_auto == 0,
                "grading_state": grading_state,
                "grading_state_label": _grading_state_label(grading_state),
                "total_score": totals.get(row.student_id or 0),
                # ★ 扫描图与识别状态
                "scan_pages": scan_pages,
                "scan_status": scan_status,
                "scan_status_label": (
                    _scan_status_label(scan_status) if scan_status else ""),
                "answer_source": answer_source,
            })

        submitted_n = sum(1 for i in items if i["submitted"])
        done_n = sum(1 for i in items if i["grading_state"] == "DONE")
        pending_auto = sum(
            1 for i in items if i["grading_state"] == "PENDING_AUTO")
        pending_manual = sum(
            1 for i in items if i["grading_state"] == "PENDING_MANUAL")
        # ★★ 「机器批完」的人数（2026-11-22）：
        #   四态里没有「客观题批完了、等着录主观题」这一态
        #   （那会让状态机多出一格，且 `DONE` 的语义必须保持
        #   「该批的批了、该录的录了」），但老师确实要看这个事实 ——
        #   扫描卷永远到不了 `DONE`，不单独给这个数，界面就只剩
        #   「已批改 0」可看，像是机器什么都没干。
        auto_done_n = sum(
            1 for i in items if i["submitted"] and i["remaining_auto"] == 0)
        #: 有「机器判不准」的评分的学生数（`needs_review` 是题数，不是人数）
        needs_review_students = sum(
            1 for i in items if i["needs_review"] > 0)
        return {
            "assignment_id": assignment_id,
            "title": a.title,
            "item_count": item_count,
            "auto_item_count": len(online_auto_ids),
            "subjective_item_count": len(online_manual_ids),
            "scan_auto_item_count": len(scan_auto_ids),
            "scan_manual_item_count": len(scan_manual_ids),
            "counts": {
                "total": len(items),
                "submitted": submitted_n,
                "not_submitted": len(items) - submitted_n,
                #: ★ 规格 1.1：已批改 = DONE
                "graded": done_n,
                #: ★ 规格 1.1：待批改 = 已交卷且 grading_state != DONE
                "pending_grade": pending_auto + pending_manual,
                "pending_auto": pending_auto,
                "pending_manual": pending_manual,
                #: 机器判不准的**题数**
                "needs_review": sum(i["needs_review"] for i in items),
                #: 机器判不准的**人数**
                "needs_review_students": needs_review_students,
                #: 客观题已批完的人数（未交卷的不算）
                "auto_done": auto_done_n,
            },
            "items": items,
        }

    # ── ★ 单生全量逐题（查看详情 / 主观题录分）──
    @staticmethod
    def student_items(
        org_id: int, assignment_id: int, student_id: int
    ) -> dict[str, Any]:
        """返回该生**全部卷面题**，未产生评分的题也返回（score=None）。

        ★ 批改详情的表格不能只显示已有 `score_result`：
          未批的填空/解答题根本没有评分记录，只查评分表会让老师
          以为「这份卷只有 7 道题」。
        """
        from apps.assignment.models import Assignment
        from apps.paper.models import PaperItem
        from apps.response.models import Response

        a = (Assignment.objects.for_org(org_id)
             .filter(pk=assignment_id).only("paper_id").first())
        if a is None:
            raise ValueError("任务不存在")

        items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=a.paper_id)
            .select_related("question")
            .order_by("seq")
        )
        responses = {
            r.paper_item_id: r
            for r in Response.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id,
                    superseded_by__isnull=True)
            .select_related("paper_item")
        }
        scores = {
            s.paper_item_id: s
            for s in ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id)
        }

        out: list[dict[str, Any]] = []
        for it in items:
            qtype = str(it.question.type or "")
            resp = responses.get(it.id)
            score = scores.get(it.id)
            snapshot = it.snapshot_json or {}
            answer_json = (resp.answer_json if resp else {}) or {}
            # ★★ 整题的逐问作答与逐问给分（2026-11-07）：
            #   工作台是「按人批」，一次看一份整卷；没有这两样，
            #   老师只能给整题一个总分，学情也就聚合不到小问。
            sub_list = _review_subs(it)
            given_subs = _sub_given_of(answer_json)
            if given_subs:
                # ★ 先判 `subs`、再判题型：`subs` 有内容是「这是整题」的
                #   决定性证据。反过来（先按题型走 FILL_BLANK 分支）时，
                #   一道父题型为填空的整题会去拼 `answer_json.blanks`，
                #   而整题的作答根本不在那个键里 —— 界面上显示「未作答」，
                #   学生其实答了，且不报错。
                #
                # ★ 整题的 `answer_normalized` 是 `json.dumps(subs)` 的原始
                #   JSON（`{"1": {"value": "A"}, ...}`）—— 直接摆进表格等于
                #   让老师读转义串。按小问拼成 `(1) A` 的行。
                student_answer = _subs_lines(
                    sub_list, given_subs, with_no=True)
            elif qtype == "FILL_BLANK":
                student_answer = "；".join(
                    str(x) for x in (answer_json.get("blanks") or [])
                ) or (resp.answer_normalized if resp else "")
            else:
                student_answer = (
                    resp.answer_normalized or resp.answer_raw if resp else "")
            out.append({
                "paper_item_id": it.id,
                "seq": it.seq,
                "section_title": str(it.section_title or ""),
                "question_type": qtype,
                "question_type_label": _question_type_label(qtype),
                "max_score": str(it.score),
                "score": str(score.score) if score else None,
                "is_correct": score.is_correct if score else None,
                "state": score.state if score else "PENDING",
                "state_label": _score_state_label(
                    score.state if score else "PENDING"),
                "method": score.method if score else "",
                "confidence": (
                    str(score.confidence) if score and score.confidence
                    is not None else None),
                "is_final": bool(score.is_final) if score else False,
                "student_answer": student_answer[:500],
                "correct_answer": str(
                    snapshot.get("answer_text") or "")[:500],
                "deduction_reasons": (
                    score.deduction_reasons if score else []),
                "needs_manual": qtype in (
                    "FILL_BLANK", "SHORT_ANSWER", "ANALYSIS",
                    "CALCULATION", "DRAWING", "ESSAY"),
                #: ★★ 整题的小问清单（独立题为空列表）。
                #:   与阅卷页同源（`_review_subs` → `_item_subs()`），
                #:   这里多给一个 `student_answer`：按人批时老师要
                #:   「这一问他写了什么」和「这一问给几分」并排看。
                "sub_questions": [
                    {
                        **sq,
                        "student_answer": _sub_answer_display(
                            given_subs.get(str(sq["no"])), sq["qtype"]),
                    }
                    for sq in sub_list
                ],
                #: 已录的小问分 `{"1": "3.00"}`；只给总分时为空对象。
                #: ★ 空对象**不等于**各问 0 分 —— 界面要能分开说这两种情形。
                "sub_scores": _sub_scores_of(score),
            })
        return {
            "assignment_id": assignment_id,
            "student_id": student_id,
            "item_count": len(out),
            "items": out,
        }

    @staticmethod
    def grading_board(
        org_id: int,
        visible_qs,
        *,
        scope: str = "todo",
        classroom_id: int | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        """跨班待批总控台聚合：汇总每份作业的待人工、机器存疑、AI 错因待核实、未归属扫描页。"""
        from django.db.models import Count
        from apps.assignment.models import AssignmentStudent
        from apps.common.constants import AssignmentStudentStatus
        from apps.grading import error_tags
        from apps.grading.models import ScoreResult
        from apps.omr.models import ScanCard, ScanCardStatus
        from apps.paper.models import PaperItem

        qs = visible_qs.filter(status__in=["PUBLISHED", "CLOSED"]).select_related(
            "classroom", "paper"
        ).order_by("-published_at", "-id")
        if classroom_id is not None:
            qs = qs.filter(classroom_id=int(classroom_id))

        candidates = list(qs[: max(limit * 2, 60)])
        if not candidates:
            return {
                "totals": {
                    "assignments_todo": 0,
                    "needs_review": 0,
                    "pending_manual": 0,
                    "pending_ai_tags": 0,
                    "unassigned_scans": 0,
                },
                "items": [],
            }

        aids = [a.id for a in candidates]
        pids = list({a.paper_id for a in candidates})

        # 1. 名单与已交人数
        stu_counts: dict[int, list[int]] = {aid: [0, 0] for aid in aids}
        for r in (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id__in=aids)
            .values("assignment_id", "status")
            .annotate(n=Count("id"))
        ):
            pair = stu_counts[r["assignment_id"]]
            n = int(r["n"])
            pair[0] += n
            if r["status"] in (
                AssignmentStudentStatus.SUBMITTED,
                AssignmentStudentStatus.SCANNED,
                "GRADED",
            ):
                pair[1] += n

        # 2. 试卷题数
        paper_item_counts: dict[int, int] = {
            r["paper_id"]: int(r["n"])
            for r in PaperItem.objects.for_org(org_id)
            .filter(paper_id__in=pids)
            .values("paper_id")
            .annotate(n=Count("id"))
        }

        # 3. 评分态统计（存疑 / 已定稿）
        score_stats: dict[int, list[int]] = {aid: [0, 0] for aid in aids}
        for r in (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id__in=aids)
            .values("assignment_id", "state")
            .annotate(n=Count("id"))
        ):
            pair = score_stats[r["assignment_id"]]
            n = int(r["n"])
            st = str(r["state"])
            if st == ScoreState.NEEDS_REVIEW:
                pair[0] += n
            elif st in SCORE_FINAL_STATES:
                pair[1] += n

        # 4. 待核实 AI 错因线索
        ai_tag_counts: dict[int, int] = {aid: 0 for aid in aids}
        for aid, reasons in (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id__in=aids)
            .exclude(deduction_reasons=[])
            .values_list("assignment_id", "deduction_reasons")
        ):
            if error_tags.pending_ai_tags(reasons) and not error_tags.has_teacher_tag(reasons):
                ai_tag_counts[aid] += 1

        # 5. 未归属扫描页
        unassigned_counts: dict[int, int] = {
            r["assignment_id"]: int(r["n"])
            for r in ScanCard.objects.for_org(org_id)
            .filter(assignment_id__in=aids, student_id__isnull=True)
            .exclude(status=ScanCardStatus.VOID)
            .values("assignment_id")
            .annotate(n=Count("id"))
        }

        rows: list[dict[str, Any]] = []
        totals = {
            "assignments_todo": 0,
            "needs_review": 0,
            "pending_manual": 0,
            "pending_ai_tags": 0,
            "unassigned_scans": 0,
        }

        for a in candidates:
            total_stu, submitted = stu_counts.get(a.id, [0, 0])
            item_cnt = paper_item_counts.get(a.paper_id, 0)
            needs_rev, final_cnt = score_stats.get(a.id, [0, 0])
            pending_manual = max(0, submitted * item_cnt - final_cnt - needs_rev)
            ai_cnt = ai_tag_counts.get(a.id, 0)
            unassigned = unassigned_counts.get(a.id, 0)
            pending_total = needs_rev + pending_manual + ai_cnt + unassigned

            if pending_total > 0:
                totals["assignments_todo"] += 1
                totals["needs_review"] += needs_rev
                totals["pending_manual"] += pending_manual
                totals["pending_ai_tags"] += ai_cnt
                totals["unassigned_scans"] += unassigned

            if scope == "todo" and pending_total <= 0:
                continue

            rows.append({
                "assignment_id": a.id,
                "title": a.title,
                "status": a.status,
                "classroom_id": a.classroom_id,
                "classroom_name": a.classroom.name if a.classroom else "",
                "paper_id": a.paper_id,
                "paper_title": a.paper.title if a.paper else "",
                "published_at": a.published_at.isoformat() if a.published_at else None,
                "total_students": total_stu,
                "submitted_count": submitted,
                "item_count": item_cnt,
                "pending_manual_count": pending_manual,
                "needs_review_count": needs_rev,
                "pending_ai_tags_count": ai_cnt,
                "unassigned_scan_count": unassigned,
                "pending_total": pending_total,
            })

        rows.sort(key=lambda r: (-int(r["pending_total"]), -(r["assignment_id"])))
        return {
            "totals": totals,
            "items": rows[:limit],
        }


def _scan_status_label(code: str | None) -> str:
    from apps.common.labels import scan_card_status_label

    return scan_card_status_label(code)


def _student_status_label(code: str | None) -> str:
    from apps.common.labels import student_status_label

    return student_status_label(code)


def _grading_state_label(code: str | None) -> str:
    from apps.common.labels import grading_state_label

    return grading_state_label(code)


def _score_state_label(code: str | None) -> str:
    from apps.common.labels import score_state_label

    return score_state_label(code)


def _question_type_label(code: str | None) -> str:
    from apps.common.constants import QuestionType

    if not code:
        return ""
    try:
        return QuestionType(str(code)).label
    except ValueError:
        from apps.common.labels import unknown_label

        return unknown_label(code)


class ScoreResultSelector:
    """（别名）保持与 01 文档命名一致。"""

    list_scores = staticmethod(GradingSelector.list_scores)
    get = staticmethod(GradingSelector.get)
    progress = staticmethod(GradingSelector.progress)


# ══════════════════════════════════════════════════════════════
#  ★ 主观题阅卷（21 文档任务一 · 2.4）
# ══════════════════════════════════════════════════════════════
#
#  与「批改工作台」的区别（两个入口，不要混）：
#
#     批改工作台  `/grading/assignments/{id}/roster/`
#                 **按学生**看：谁交了、谁批完了。落点是「这个人」。
#     主观题阅卷  `/grading/assignments/{id}/review/items/`
#                 **按题**看：第 11 题 45 个人批了几份。落点是「这道题」。
#
#  老师批主观题的姿势是前者做不完的：他要知道「第 11 题还剩 15 份」，
#  而不是「张三还剩 3 题」。

#: 阅卷范围：只有**已交卷**的学生参与（含扫描）
REVIEWABLE_STUDENT_STATUS = ("SUBMITTED", "SCANNED", "GRADED")


def objective_types() -> frozenset[str]:
    """客观题题型：不进阅卷清单。"""
    return frozenset({"SINGLE_CHOICE", "MULTIPLE_CHOICE", "TRUE_FALSE"})


def subjective_paper_items(org_id: int, assignment_id: int):
    """该任务的**主观题**卷面题（按 seq 升序）。"""
    from apps.assignment.models import Assignment
    from apps.paper.models import PaperItem

    a = Assignment.objects.for_org(org_id).filter(
        pk=assignment_id).only("paper_id").first()
    if a is None:
        return PaperItem.objects.none()
    return (
        PaperItem.objects.for_org(org_id)
        .filter(paper_id=a.paper_id)
        .exclude(question__type__in=list(objective_types()))
        .select_related("question")
        .order_by("seq")
    )


def reviewable_students(org_id: int, assignment_id: int):
    """参与阅卷的学生行（已交卷、且已绑账号）。

    ★ 未绑账号（`student_id IS NULL`）的行**排除**：
      `score_result.student` 是必填外键，给不出分数；
      这类学生要在「名单」页先绑账号。
    """
    from apps.assignment.models import AssignmentStudent

    return (
        AssignmentStudent.objects.for_org(org_id)
        .filter(assignment_id=assignment_id,
                status__in=list(REVIEWABLE_STUDENT_STATUS),
                student__isnull=False)
        .order_by("student_no", "id")
    )


def final_score_map(
    org_id: int, assignment_id: int, paper_item_id: int,
) -> dict[int, "ScoreResult"]:
    """某题的评分，`{student_id: ScoreResult}`。"""
    rows = (
        ScoreResult.objects.for_org(org_id)
        .filter(assignment_id=assignment_id, paper_item_id=paper_item_id)
        .select_related("paper_item")
    )
    return {r.student_id: r for r in rows if r.student_id}


def review_item_progress(
    org_id: int, assignment_id: int,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """按题汇总批改进度。返回 `(items, overall)`。

    ★ 只统计 `SUBMITTED / SCANNED`：未交卷的人**不该出现在分母里**，
      否则「45 人只交了 40 份」时进度永远到不了 100%，
      老师会以为系统漏批了 5 份。
    """
    from django.db.models import Q

    items_qs = list(subjective_paper_items(org_id, assignment_id))
    students = list(
        reviewable_students(org_id, assignment_id).values_list(
            "student_id", flat=True)
    )
    total_students = len(students)
    sid_set = set(students)

    #: 一次聚合出「每题已批数 / 待复核数」，避免 N 题 N 次查询。
    #: ★ 两类一起取（同一条 SQL），在 Python 里分开数 —— 分母只有一个 `state` 列，
    #:   多查一次只为拿 `NEEDS_REVIEW` 是白花一次往返。
    graded_by_item: dict[int, int] = {}
    review_by_item: dict[int, int] = {}
    if items_qs and sid_set:
        rows = (
            ScoreResult.objects.for_org(org_id)
            .filter(
                assignment_id=assignment_id,
                paper_item_id__in=[i.id for i in items_qs],
                student_id__in=list(sid_set),
                # ★★ 只数**终态 + 待复核**：`PENDING` 是「还没批」的占位行
                #   （P1 出建议前会建它），把它算成已批会让左栏显示
                #   「已批 4/8」而实际只批了 3 份。以前用
                #   `.exclude(state="VOID")`，那条口径把 PENDING 也算进去了。
                #
                # ★★ `NEEDS_REVIEW` **必须单独数**（2026-11-21）：
                #   它不是终态，混进「未批」之后左栏的「7/23」看不出
                #   「有 2 份批过但不敢定稿」—— 而这 2 份恰恰是老师
                #   唯一需要动脑的地方。它也不进 `graded`：
                #   进了会让「已批」虚高，老师以为全班都批完了。
                state__in=list(
                    set(SCORE_FINAL_STATES) | {ScoreState.NEEDS_REVIEW}),
            )
            .values("paper_item_id", "student_id", "state")
        )
        seen: dict[int, set[int]] = {}
        seen_review: dict[int, set[int]] = {}
        for r in rows:
            pid = int(r["paper_item_id"])
            sid = int(r["student_id"])
            if str(r["state"]) == str(ScoreState.NEEDS_REVIEW):
                seen_review.setdefault(pid, set()).add(sid)
            else:
                seen.setdefault(pid, set()).add(sid)
        graded_by_item = {k: len(v) for k, v in seen.items()}
        review_by_item = {k: len(v) for k, v in seen_review.items()}

    items: list[dict[str, Any]] = []
    for it in items_qs:
        graded = graded_by_item.get(it.id, 0)
        needs_review = review_by_item.get(it.id, 0)
        items.append({
            "paper_item_id": it.id,
            "seq": it.seq,
            "type": str(it.question.type or ""),
            "type_label": _question_type_label(it.question.type),
            "section_title": str(it.section_title or ""),
            "stem_text": str((it.snapshot_json or {}).get("stem_text") or
                             (it.snapshot_json or {}).get("stem") or "")[:2000],
            "max_score": str(it.score),
            # ★ 冗余给前端：不用再按 paper_item_id 反查
            "part_hint": _part_hint(it),
            "total_students": total_students,
            "graded": graded,
            #: ★ 「批过但不敢定稿」的份数。与 `pending` **并列**，
            #:   不进 `pending` 的语义（见 `serializers` 里的同名字段）。
            "needs_review": needs_review,
            "pending": max(0, total_students - graded - needs_review),
        })

    overall = {
        "graded": sum(i["graded"] for i in items),
        "needs_review": sum(i["needs_review"] for i in items),
        "total": sum(i["total_students"] for i in items),
    }
    return items, overall


def review_item_progress_one(
    org_id: int, assignment_id: int, paper_item_id: int,
) -> dict[str, int]:
    """**单题**进度（`graded / needs_review / pending / total`）。

    ★ 与 `review_item_progress()` 同一个口径，只是限定到一道题：
      AI 每批完一份都要把这个数字回给前端，让左栏标签**逐份**变，
      而不是等整题跑完再整表刷新（老师看到的是「延时」）。

    ★ 为什么不复用 `review_item_progress()`：那个要遍历整卷所有题、
      算 section/part_hint 等展示字段，单份批改每份调一次太亏。
      两条路径共用 `SCORE_FINAL_STATES ∪ {NEEDS_REVIEW}` 这一个判据，
      口径只有一处定义。
    """
    students = list(
        reviewable_students(org_id, assignment_id)
        .values_list("student_id", flat=True)
    )
    total = len({int(s) for s in students if s})
    graded = reviews = 0
    if total:
        rows = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id,
                    paper_item_id=paper_item_id,
                    student_id__in=students,
                    state__in=list(
                        set(SCORE_FINAL_STATES) | {ScoreState.NEEDS_REVIEW}))
            .values("student_id", "state")
        )
        seen: set[int] = set()
        seen_review: set[int] = set()
        for r in rows:
            sid = int(r["student_id"])
            if str(r["state"]) == str(ScoreState.NEEDS_REVIEW):
                seen_review.add(sid)
            else:
                seen.add(sid)
        graded = len(seen)
        reviews = len(seen_review)
    return {
        "paper_item_id": paper_item_id,
        "graded": graded,
        "needs_review": reviews,
        "pending": max(0, total - graded - reviews),
        "total": total,
    }


def _part_hint(item) -> dict[str, Any]:
    """该题的作答需求（写几行 / 多少字）——阅卷页用来提示老师看哪里。"""
    snap = item.snapshot_json or {}
    hint: dict[str, Any] = {}
    for key in ("lines", "total_chars", "min_chars", "blanks", "sub_count"):
        if snap.get(key) is not None:
            hint[key] = snap.get(key)
    return hint


def _reference_answer_json(item) -> dict[str, Any]:
    """参考答案的**结构化** JSON（阅卷页「更正答案」弹窗的预填值）。

    ★ 为什么不从 `answer_text` 反解析：填空题的 `；` / `/` 是**展示**
      分隔符，老师完全可能在某一空里写含 `/` 的答案文本；反解析会把
      一条答案劈成两条。结构只认入库的那份 JSON。

    ★ 优先级与 `_reference_answer_text()` / `_std_answer()` 完全一致：
      快照 `answer` → 题库 `answer`。
    """
    snap = item.snapshot_json or {}
    ans = snap.get("answer")
    if isinstance(ans, dict) and ans:
        return ans
    q = getattr(item, "question", None)
    fallback = getattr(q, "answer", None) if q is not None else None
    return fallback if isinstance(fallback, dict) else {}


def _reference_answer_text(item) -> str:
    """参考答案（人可读纯文本）。

    ★ 三级回退，优先级与 `GradingService._std_answer()` 一致：
      快照 `answer_text` → 快照 `answer` 派生 → 实时题库派生。
      **快照优先是刻意的**：试卷定稿时答案已固化，题库事后更正
      不应改变已考过的卷子。

    ★★ 派生**只走** `answer_text_of()`，不在前端或这里另写拼法：
      填空题多空（`；`）/ 同空多可接受答案（`/`）的口径必须唯一，
      否则会出现「阅卷页写 A、答案页写 AC」这类对不上的事故
      （见 `apps/questionbank/answer_text.py` 模块注释）。
    """
    snap = item.snapshot_json or {}
    text = str(snap.get("answer_text") or "").strip()
    if text:
        return text[:4000]

    from apps.questionbank.answer_text import answer_text_of

    qtype = str(snap.get("type") or "")
    answer = snap.get("answer")
    if not answer:
        q = getattr(item, "question", None)
        if q is not None:
            qtype = qtype or str(q.type or "")
            answer = q.answer or {}
    return answer_text_of(qtype, answer).strip()[:4000]


def _reference_explanation_text(item) -> str:
    """答案解析（纯文本）。

    ★ 快照 `explanation_text` 常为空、但 `explanation_html` 有内容
      （导入链路按题型只落其中一种），所以必须再回退一层 HTML 转文本，
      否则阅卷页会显示「暂无解析」，而题库里其实有。
    """
    snap = item.snapshot_json or {}
    text = str(snap.get("explanation_text") or "").strip()
    if text:
        return text[:4000]
    html = str(snap.get("explanation_html") or "").strip()
    if html:
        from apps.paper.textutil import html_to_text

        return html_to_text(html).strip()[:4000]

    q = getattr(item, "question", None)
    if q is not None:
        t = str(getattr(q, "explanation_text", "") or "").strip()
        if t:
            return t[:4000]
    return ""


def review_students(
    org_id: int,
    assignment_id: int,
    paper_item_id: int,
    *,
    only_pending: bool = False,
    page: int = 1,
    page_size: int = 50,
    ensure_crops: bool = True,
) -> dict[str, Any]:
    """某题的**学生逐份**清单（阅卷页右栏 + 中栏数据源）。

    返回 `{items, total, page, page_size, item, stem_text, answer_text, explanation_text}`。

    ★ `ensure_crops=True` 时会为**当前页**缺切图的学生现生成切图。
      这是刻意的「按需」：历史卡没跑过 backfill，老师点开一道题
      不该看到 45 个「无切图」。代价是每页最多 50 次读整页图。
    """
    from apps.omr.models import SubjectiveCrop

    items = subjective_paper_items(org_id, assignment_id)
    item = next((i for i in items if i.id == paper_item_id), None)
    if item is None:
        raise ValueError("该卷面题不存在，或不是主观题")

    rows = list(reviewable_students(org_id, assignment_id))
    scores = final_score_map(org_id, assignment_id, paper_item_id)

    #: ★★ 大题区域（「看整体」放大到整道大题）：找同大题的所有卷面题。
    #    填空题有 10 道小题（seq31~40），批第 31 题点「看整体」要看的是
    #    **整道填空题**的答题区，而不是只有第 31 题这一行。
    #    分组优先级：section_title（大题标题）> group_key（材料题）> 当前题。
    section_title = (item.section_title or "").strip()
    group_key = (item.group_key or "").strip()
    if section_title:
        section_item_ids = {i.id for i in items
                            if (i.section_title or "").strip() == section_title}
    elif group_key:
        section_item_ids = {i.id for i in items
                            if (i.group_key or "").strip() == group_key}
    else:
        section_item_ids = {paper_item_id}

    #: 切图按 (student, paper_item) 聚合，一次查完
    crops_by_student: dict[int, list[Any]] = {}
    #: 大题所有小题的切图，按 student 聚合（算 section_rect 用）
    section_crops_by_student: dict[int, list[Any]] = {}
    section_qs = (
        SubjectiveCrop.objects.for_org(org_id)
        .filter(assignment_id=assignment_id,
                paper_item_id__in=section_item_ids,
                asset__isnull=False)
        # ★ 带上答题卡模板：切图矩形是 mm，前端把 mm 换成百分比要用页面尺寸。
        .select_related("scan_card__sheet_template")
        .order_by("page_no", "part_index")
    )
    for c in section_qs:
        if not c.student_id:
            continue
        section_crops_by_student.setdefault(c.student_id, []).append(c)
        if c.paper_item_id == paper_item_id:
            crops_by_student.setdefault(c.student_id, []).append(c)

    if ensure_crops:
        _ensure_crops_for_page(
            org_id=org_id, assignment_id=assignment_id,
            paper_item_id=paper_item_id,
            student_ids=[r.student_id for r in rows],
            crops_by_student=crops_by_student,
        )

    # ★ 线上作答原文（按学生）。
    #   扫描卷这里是空的 —— 那种情况老师的「答案」就是切图本身。
    #   但纯线上作业**没有切图也没有扫描件**，右侧只剩题干与参考答案，
    #   老师根本看不到学生写了什么，只能盲给分。
    answers = _online_answer_map(
        org_id, assignment_id, paper_item_id, [r.student_id for r in rows])

    out: list[dict[str, Any]] = []
    for row in rows:
        sid = int(row.student_id)
        sr = scores.get(sid)
        # ★★ 「有没有评分行」不等于「批过没有」：`PENDING` 是 P1 出建议前
        #   建的空行（`score=0` 只是字段默认值）。以前这里只排除 VOID，
        #   于是它被当成「已批、得 0 分」，界面把未批的学生显示成 0 分，
        #   老师看到有分就不再批了——与「PENDING 首次录分撞非法状态迁移」
        #   是同一个坑的两种表现。
        graded = sr is not None and str(sr.state) in SCORE_FINAL_STATES
        #: 「有结论」= 不是空行、也没作废。`NEEDS_REVIEW` 算有结论：
        #: 机器判过但拿不准，界面上必须如实显示状态与暂记分。
        has_verdict = (
            sr is not None
            and str(sr.state) not in (ScoreState.PENDING, ScoreState.VOID)
        )
        if only_pending and graded:
            continue
        crops = crops_by_student.get(sid, [])
        first = crops[0] if crops else None
        pw, ph = _page_mm(first)

        # ★★ 整题合并矩形（「看整体」用）：同一页上的所有分段取外接框。
        #   跨页的坐标不能合并（每页 y 从 0 重算），所以只合并 first 所在页。
        #   多行填空拆成 N 段后，老师点「看整体」要高亮**整道大题**而不是
        #   第 1 段——旧实现 `row.rect = crops[0].rect` 只框第一行。
        overall_rect: dict[str, float] = (dict(first.rect_json) if first else {})
        if first is not None and len(crops) > 1:
            same_page = [c for c in crops
                         if c.page_no == first.page_no and c.rect_json]
            if same_page:
                xs1 = [float(c.rect_json.get("x_mm") or 0) for c in same_page]
                ys1 = [float(c.rect_json.get("y_mm") or 0) for c in same_page]
                xs2 = [float(c.rect_json.get("x_mm") or 0)
                       + float(c.rect_json.get("w_mm") or 0) for c in same_page]
                ys2 = [float(c.rect_json.get("y_mm") or 0)
                       + float(c.rect_json.get("h_mm") or 0) for c in same_page]
                overall_rect = {
                    "x_mm": min(xs1), "y_mm": min(ys1),
                    "w_mm": max(xs2) - min(xs1),
                    "h_mm": max(ys2) - min(ys1),
                }

        # ★★ 大题外接矩形（「看整体」放大裁切到大题答题区）：
        #    同大题所有小题、同一学生、**当前页**的切图取外接框。
        #    跨页不混算（每页 y 从 0 重算）；某学生缺题时退化为已有小题的外接框。
        if first:
            # 合并「大题切图」+「按需生成的当前题切图」，按 id 去重。
            seen_ids: set[int] = set()
            sec_crops: list[Any] = []
            for c in (section_crops_by_student.get(sid, [])
                      + crops_by_student.get(sid, [])):
                if c.id in seen_ids:
                    continue
                seen_ids.add(c.id)
                if c.page_no == first.page_no and c.rect_json:
                    sec_crops.append(c)
        else:
            sec_crops = []

        # ★★ 大题外框 = 模板精确框 ∪ 切图外接框，两个都要：
        #    · 模板 section_box 含表格边框/题号列/行间空白 → 补上被切掉的边缘；
        #    · 切图外接框含自适应扩张出去的墨迹（学生字顶越界时 y 会小于模板框顶）
        #      → 补上被模板框切掉的字顶。
        #    取并集（min/max）才既完整又不切断任何笔画。
        template_box = _template_section_box(first, item.seq)
        crops_box = _outer_rect(sec_crops) if sec_crops else {}
        if template_box and crops_box:
            sx = min(template_box["x_mm"], crops_box["x_mm"])
            sy = min(template_box["y_mm"], crops_box["y_mm"])
            ex = max(template_box["x_mm"] + template_box["w_mm"],
                     crops_box["x_mm"] + crops_box["w_mm"])
            ey = max(template_box["y_mm"] + template_box["h_mm"],
                     crops_box["y_mm"] + crops_box["h_mm"])
            section_rect = {"x_mm": sx, "y_mm": sy,
                            "w_mm": ex - sx, "h_mm": ey - sy}
            section_rect_source = "template+ink"
        elif template_box:
            section_rect = template_box
            section_rect_source = "template"
        else:
            section_rect = crops_box
            section_rect_source = "crops"

        out.append({
            "student_id": sid,
            "student_no": row.student_no,
            "student_name": row.student_name,
            "submitted_at": row.submitted_at,
            "crop_asset_id": first.asset_id if first else None,
            "rect": (first.rect_json if first else {}) or {},
            #: ★ 「看整体」：整题所有同页分段的外接矩形（mm）
            "overall_rect": overall_rect,
            #: ★★ 「看整体」放大目标：整道大题外框（mm）——首选模板 section_box
            "section_rect": section_rect,
            #: 大题外框来源：template（模板精确框）/ crops（切图外接框回退）
            "section_rect_source": section_rect_source,
            #: 当前大题标题（前端提示用）
            "section_title": section_title,
            "page_no": first.page_no if first else None,
            "part_index": first.part_index if first else 1,
            "part_count": first.part_count if first else 0,
            #: ★ 页面尺寸（mm）——前端把 rect（mm）换算成整页高亮的百分比
            "page_width_mm": pw,
            "page_height_mm": ph,
            #: ★ 多段（跨页作文）全部切图；前端按顺序竖向拼起来看
            "crops": [
                {"asset_id": c.asset_id, "part_index": c.part_index,
                 "page_no": c.page_no, "rect": c.rect_json}
                for c in crops
            ],
            "has_crop": bool(crops),
            #: ★ 线上作答原文（扫描卷为空串）。
            #:   纯线上作业没有切图也没有扫描件，界面必须让学生写的字
            #:   出现在老师眼前——否则只能靠 AI 建议里的引述判分。
            "student_answer": answers.get(sid, ""),
            # ★★ 这里必须分成两个概念，混用会把界面骗两次：
            #
            #   `graded`     = 进了**终态**（可参与统计、左栏计数用它）
            #   `has_verdict`= 机器/人**给过结论**（含 NEEDS_REVIEW 这种
            #                  「判了但不敢定稿」）
            #
            #   只用 `graded` 管显示，`NEEDS_REVIEW` 的行会变成
            #   「没分数、没状态、也没法判等」——而它恰恰是最需要老师
            #   看一眼的那一行。扫描填空的「已批改，转人工复核」就是这样
            #   整行看起来空白的（截图验收抓到的）。
            "score": str(sr.score) if has_verdict else None,
            "score_state": sr.state if has_verdict else "",
            "comment": _comment_of(sr) if has_verdict else "",
            "graded": graded,
            # ★ P0-1 填空判等：单条判等端点的入参 + 判断按钮是否适用。
            #   多出的字段对老前端完全兼容（忽略即可）。
            "score_id": sr.id if sr else None,
            "question_type": str(
                getattr(getattr(item, "question", None), "type", "") or ""),
            "is_correct": sr.is_correct if has_verdict else None,
            #: ★ 整题逐问给分：该学生**已录**的小问得分（`{"1": "3.00"}`）。
            #:   只给总分的录法这里是空字典，界面据此显示「未按小问给分」，
            #:   而不是把各问显示成 0 分（那会让老师以为已经批过了）。
            "sub_scores": _sub_scores_of(sr) if has_verdict else {},
            #: ★ P1 主观题建议分：`{total, max, confidence, summary,
            #:   subs:[{no,suggest,confidence,reason,error_point}], invalid}`。
            #:   **与 `sub_scores` 严格分开**：前者是 AI 建议，后者是已确认分。
            "ai_suggest": _ai_suggest_of(sr),
            #: ★ 这一份最终是不是「看了 AI 建议后填的」（`ai_adopted` 留痕）。
            #:   只认终态行：`PENDING` 空行上不可能有采纳记录。
            "ai_adopted": bool(graded and _ai_adopted_of(sr)),
        })

    total = len(out)
    start = max(0, (page - 1) * page_size)
    window = out[start:start + page_size]
    snap = item.snapshot_json or {}
    return {
        "items": window,
        "total": total,
        "page": page,
        "page_size": page_size,
        "paper_item_id": paper_item_id,
        "seq": item.seq,
        "max_score": str(item.score),
        "stem_text": str(snap.get("stem_text") or "")[:4000],
        # ★★ B 组（2026-11-04）：题组小题的**材料**必须一起给。
        #   卷面快照里材料是独立字段（`group_stem_text`），这个接口以前
        #   只回 `stem_text` —— 老师批改时看到的是「(1) 该传动机构是由
        #   带传动、___ 传动…」，没有任何上下文，只能靠记忆想起材料。
        #   ★ 材料只在**第一道小题**印一次（`group_is_first`），
        #     前端据此决定是否重复渲染，不在后端拼进 stem_text
        #     —— 拼进去会污染「学生答案对应哪段材料」的定位。
        "group_stem_text": str(snap.get("group_stem_text") or "")[:4000],
        "group_stem_html": str(snap.get("group_stem_html") or ""),
        "group_seq": snap.get("group_seq") or 0,
        "group_is_first": bool(snap.get("group_is_first")),
        # ★ 阅卷时对照用：参考答案与解析（右栏「答案与解析」窗口）
        "answer_text": _reference_answer_text(item),
        # ★ 结构化答案（与 answer_text 同源同优先级）：阅卷页「更正答案」
        #   弹窗要拿它预填。只给文本的话前端只能反解析，而反解析会把
        #   含 `/` 的单条答案劈成两条。
        "answer": _reference_answer_json(item),
        "explanation_text": _reference_explanation_text(item),
        "graded": sum(1 for i in out if i["graded"]),
        #: ★★ 整题的小问清单（独立题为空列表）。
        #:   阅卷页「逐问给分」的**唯一**数据源：
        #:   序号 / 题型 / 配分 / 参考答案都从这里来，前端不自己拼。
        #:   与小问有关的任何口径（排序、快照优先）必须与判分、录分一致，
        #:   否则「界面显示第 (2) 问、写进去的是第 3 问」不会报错。
        "sub_questions": _review_subs(item),
    }


def _review_subs(item) -> list[dict[str, Any]]:
    """整题的小问清单：序号 / 题型 / 题干 / 配分 / 参考答案。

    ★ 直接调 `GradingService._item_subs()`，**不在这里另写一份取法**：
      判分、录分、阅卷三处必须认同一组小问（同为「快照优先 + 按 `no` 升序」）。
      另写一份的漂移后果是「阅卷页显示的第 (2) 问」与「录分写进第 2 问的配分」
      不是同一问，两边都不报错。
    ★ 参考答案 `answer_text` 优先用入库时已派生的值（`_normalize_sub_questions`
      落过），缺了才现派生 —— 派生口径唯一走 `answer_text_of()`。
    """
    from apps.grading.services import GradingService
    from apps.questionbank.answer_text import answer_text_of

    out: list[dict[str, Any]] = []
    for s in GradingService._item_subs(item):
        qtype = str(s.get("qtype") or "")
        text = str(s.get("answer_text") or "").strip()
        if not text:
            ans = s.get("answer")
            text = answer_text_of(qtype, ans if isinstance(ans, dict) else None)
        out.append({
            "no": int(s.get("no") or 0),
            "qtype": qtype,
            "type_label": _question_type_label(qtype),
            "stem_text": str(s.get("stem_text") or "")[:2000],
            "score": str(s.get("score") or 0),
            "answer_text": text.strip()[:2000],
        })
    return out


def _sub_given_of(answer_json: Any) -> dict[str, Any]:
    """学生「按小问」的作答（`answer_json["subs"]`），容错取法。

    ★ 三种情况都归成空字典而不是报错：
      · 独立题（本来就没有小问，键不存在）；
      · 扫描卷（答题卡上只有涂点，整题作答不在 `answer_json` 里）；
      · 历史脏行（`subs` 落成了列表/字符串）。
    但这三种在界面上**必须分得开**（前者是「不该有小问」，
    后两者是「有小问但没作答」），所以判据不看这里，
    看 `sub_questions` 是否有内容 —— 见工作台模板。
    """
    if not isinstance(answer_json, dict):
        return {}
    given = answer_json.get("subs")
    return given if isinstance(given, dict) else {}


def _subs_lines(
    sub_list: list[dict[str, Any]],
    given: dict[str, Any],
    *,
    with_no: bool = True,
) -> str:
    """把逐问作答拼成展示文本（`(1) A\\n(2) 3.5mm`）。

    ★ 空作答的小问**整行不输出**：拼成 `(2) ` 会让老师以为
      「这一问答了个空白」，而实际是没答。没答要有没答的样子。
    """
    lines: list[str] = []
    for sq in sub_list:
        text = _sub_answer_display(given.get(str(sq["no"])), sq["qtype"])
        if not text:
            continue
        lines.append(f"({sq['no']}) {text}" if with_no else text)
    return "\n".join(lines)


def _sub_answer_display(given: Any, qtype: str) -> str:
    """一个小问的学生作答 → 展示文本。

    ★★ 只做**格式转换**，不做任何判定。归一化的口径在
      `GradingService._sub_student_answer()`（判分侧唯一实现），
      这里不重复那套规则，只把三种壳（`value` / `blanks` / `text`）
      翻成人能读的字符串。两处若各写一套，某天会出现
      「界面显示 AC，判分拿到 A」而且不抛异常。
    ★ 判断题必须显式给「正确/错误」：裸的 `True` 渲染成 `true`，
      老师会以为是原始 JSON 没解析。
    """
    q = str(qtype or "").upper()
    raw: Any = given
    if isinstance(given, dict):
        if isinstance(given.get("blanks"), (list, tuple)):
            raw = given.get("blanks")
        elif "value" in given:
            raw = given.get("value")
        else:
            raw = given.get("text")

    if q == "TRUE_FALSE":
        if isinstance(raw, bool):
            return "正确" if raw else "错误"
        if isinstance(raw, str) and raw.strip():
            low = raw.strip().lower()
            if low in ("true", "t", "1", "对", "正确", "√"):
                return "正确"
            if low in ("false", "f", "0", "错", "错误", "×"):
                return "错误"
        return ""
    if q == "FILL_BLANK":
        if isinstance(raw, (list, tuple)):
            return "；".join("" if x is None else str(x) for x in raw).strip("；")
        return "" if raw is None else str(raw)
    if q in ("SINGLE_CHOICE", "MULTIPLE_CHOICE"):
        if isinstance(raw, (list, tuple, set)):
            return "".join(str(x) for x in raw)
        return "" if raw is None else str(raw)
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        return "；".join(str(x) for x in raw)
    return str(raw)


def _online_answer_map(
    org_id: int, assignment_id: int, paper_item_id: int,
    student_ids: list[int],
) -> dict[int, str]:
    """这道题的**线上作答原文**（按学生）。

    ★ 与 `_student_answer_text()` 分开：那个函数给「错因判定 / 填空核对」
      用，非填空只读 `answer_normalized or answer_raw`——对主观题来说
      `answer_raw` 常常是整串 JSON。阅卷页要给老师看的是**人话**，
      所以走与聚类同一个 `_answer_of()`（按小问拼 `(1) …`）。

    ★ 取不到就返回空字典，不抛错：扫描卷本来就没有线上作答。
    """
    if not student_ids:
        return {}
    from apps.grading.answer_cluster import _answer_of
    from apps.response.models import Response

    rows = (
        Response.objects.for_org(org_id)
        .filter(
            assignment_id=assignment_id,
            paper_item_id=paper_item_id,
            student_id__in=student_ids,
            superseded_by__isnull=True,
        )
        .only("student_id", "answer_json", "answer_raw")
    )
    out: dict[int, str] = {}
    for r in rows:
        text = _answer_of(getattr(r, "answer_json", None))
        if not text:
            text = str(getattr(r, "answer_raw", "") or "")
        text = text.strip()
        if text:
            out[int(r.student_id)] = text
    return out


def _ai_suggest_of(sr) -> dict[str, Any]:
    """该学生这道题的 AI **建议分**（P1），没有就是空字典。

    ★★ 只读 `score_points["ai_suggest"]`，**绝不读 `subs`**：
      `subs` 是教师已确认的小问得分。两者混读的后果是界面把
      「AI 猜的分」显示成「已经给过的分」——老师一看有分就不再判，
      而库里其实一分都没落。
    """
    if sr is None:
        return {}
    pts = sr.score_points
    if not isinstance(pts, dict):
        return {}
    sug = pts.get("ai_suggest")
    return dict(sug) if isinstance(sug, dict) else {}


def _ai_adopted_of(sr) -> dict[str, Any]:
    """该学生这道题「采纳 AI 建议」的留痕（P1），没有就是空字典。

    ★ 留痕内容由 `GradingService.enter_manual_score(ai_adopted=True)`
      写进 `score_points["ai_adopted"]`（含建议总分、置信度、模型调用 id、
      最终分与逐问终值）。这里只负责原样带出去，**不重新判断**。
    ★ 为什么要显示：一周后回头看「这个分是 AI 给的吗」只能查库；
      界面上有这个标记，老师才知道哪几份是自己独立判的。
    """
    if sr is None:
        return {}
    pts = sr.score_points
    if not isinstance(pts, dict):
        return {}
    adopted = pts.get("ai_adopted")
    return dict(adopted) if isinstance(adopted, dict) else {}


def _sub_scores_of(sr) -> dict[str, str]:
    """该学生这道题已录的**小问分**（`{"1": "3.00"}`）。

    ★ `score_points` 在只给总分时是空字典而非 `[]`（模型默认是 `list`，
      历史上有落成 `[]` 的行），所以两种都容忍但不猜。
    """
    if sr is None:
        return {}
    pts = sr.score_points
    if not isinstance(pts, dict):
        return {}
    rows = pts.get("subs")
    if not isinstance(rows, list):
        return {}
    out: dict[str, str] = {}
    for d in rows:
        if isinstance(d, dict) and d.get("no") is not None:
            out[str(d["no"])] = str(d.get("score") or "0")
    return out


#: A4 —— 找不到模板尺寸时的兜底（国内中职卷几乎都是 A4/A3，A4 更常见）
DEFAULT_PAGE_MM = (210.0, 297.0)


def _outer_rect(crops: list[Any]) -> dict[str, float]:
    """若干切图矩形的外接框（mm）——「看整体」放大到整道大题用。

    只保留 x/y/w/h 四个几何键，不复制 `_ink` 等扩张算法元信息
    （那是内部日志，前端不需要）。
    """
    rects = [c.rect_json for c in crops
             if c.rect_json and c.rect_json.get("w_mm")
             and c.rect_json.get("h_mm")]
    if not rects:
        return {}
    xs1 = [float(r.get("x_mm") or 0) for r in rects]
    ys1 = [float(r.get("y_mm") or 0) for r in rects]
    xs2 = [float(r.get("x_mm") or 0) + float(r.get("w_mm") or 0) for r in rects]
    ys2 = [float(r.get("y_mm") or 0) + float(r.get("h_mm") or 0) for r in rects]
    return {
        "x_mm": min(xs1), "y_mm": min(ys1),
        "w_mm": max(xs2) - min(xs1),
        "h_mm": max(ys2) - min(ys1),
    }


def _template_section_box(
    crop: Any, seq: int | None,
) -> dict[str, float] | None:
    """从答题卡模板读当前题所在**大题的精确外框**（mm）。

    ★ 这是「看整体」放大目标的**首选数据源**：模板在排版时就算好了每道大题
      的作答框（`pages[].section_boxes`），比用切图外接框拼出来的更完整——
      切图只覆盖下划线行，会把大题的表格边框、题号列、行间空白切掉。

    映射链：`layout.questions[seq].section_order` → `pages[page].section_boxes`
    按 section_order 找框。多页大题（continuation）按当前切图所在页取对应框。

    返回 `{x_mm, y_mm, w_mm, h_mm}`；模板缺失/无匹配/坐标非法时返回 None，
    由调用方回退到切图外接框。
    """
    if crop is None or seq is None:
        return None
    try:
        layout = crop.scan_card.sheet_template.layout_json or {}
        qmap = {int(q["seq"]): q.get("section_order")
                for q in layout.get("questions", [])
                if q.get("seq") is not None}
        order = qmap.get(int(seq))
        if order is None:
            return None
        pages = layout.get("pages") or []
        page_no = int(crop.page_no or 1)
        page = pages[page_no - 1] if 0 < page_no <= len(pages) else (
            pages[0] if pages else None)
        if not isinstance(page, dict):
            return None
        boxes = page.get("section_boxes") or []
        box = next((b for b in boxes if b.get("section_order") == order), None)
        if not box:
            return None
        x, y = float(box.get("x_mm") or 0), float(box.get("y_mm") or 0)
        w, h = float(box.get("w_mm") or 0), float(box.get("h_mm") or 0)
        if w <= 0 or h <= 0:
            return None
        return {"x_mm": x, "y_mm": y, "w_mm": w, "h_mm": h}
    except Exception:      # noqa: BLE001 —— 模板缺失/损坏不该阻断阅卷
        return None


def _page_mm(crop) -> tuple[float, float]:
    """切图所在页面的宽高（mm）。供前端把 `rect` 换算成百分比。

    ★ 取的是**该卡模板的 `layout_json`**，不是常量：
      同一个任务里可能有 A3 卡（大字号、大答题区）。
      假设成 A4 会让高亮框画到页外。
    """
    if crop is None:
        return DEFAULT_PAGE_MM
    try:
        tpl = crop.scan_card.sheet_template
        layout = tpl.layout_json or {}
    except Exception:      # noqa: BLE001 —— 模板/卡缺失不该阻断阅卷
        return DEFAULT_PAGE_MM
    w = layout.get("page_width_mm") or DEFAULT_PAGE_MM[0]
    h = layout.get("page_height_mm") or DEFAULT_PAGE_MM[1]
    try:
        return float(w), float(h)
    except (TypeError, ValueError):
        return DEFAULT_PAGE_MM


def _comment_of(sr) -> str:
    """评分里的评语。

    ★ 评语存在 `deduction_reasons` 的第一个 `reason` 上（见
      `GradingService.enter_manual_score`）。这里**不新增字段**：
      加一个 `comment` 列会让「评语」与「扣分原因」两套语义并存，
      而它们表达的是同一件事。
    """
    for r in sr.deduction_reasons or []:
        if isinstance(r, dict) and r.get("reason"):
            return str(r["reason"])
    return ""


def _ensure_crops_for_page(
    *,
    org_id: int,
    assignment_id: int,
    paper_item_id: int,
    student_ids: list[int],
    crops_by_student: dict[int, list[Any]],
    limit: int = 8,
) -> None:
    """给当前页缺切图的学生现生成（失败只告警）。

    ★★ `limit` 是硬保护（2026-11-21）：这个函数每人要读一张整页图
      （300dpi 的页图解码 + 裁剪 + 存储），几十人就以十秒计。
      以前前端一次要 200 份、后端把**全部**缺失都补，于是一道题
      首次打开要几十秒。现在默认根本不会走到这里
      （`ensure_crops` 默认 False），显式开启时也只补前 `limit` 份，
      剩下的按份补（批到谁补谁）。
    """
    import logging

    logger = logging.getLogger(__name__)

    missing = [sid for sid in student_ids if sid not in crops_by_student]
    if not missing:
        return
    if len(missing) > limit:
        logger.info(
            "按需切图限流：题 %s 缺 %s 份，本次只补 %s 份",
            paper_item_id, len(missing), limit)
        missing = missing[:limit]
    try:
        from apps.omr.crops import ensure_crops_for_student_item
    except Exception as exc:      # noqa: BLE001
        logger.warning("切图服务不可用：%s", exc)
        return
    for sid in missing:
        try:
            rows = ensure_crops_for_student_item(
                org_id, assignment_id, sid, paper_item_id)
            if rows:
                crops_by_student[sid] = rows
        except Exception as exc:      # noqa: BLE001 —— 缺切图不阻断阅卷
            logger.warning(
                "按需生成切图失败 assignment=%s student=%s item=%s: %s",
                assignment_id, sid, paper_item_id, exc)


def review_summary(org_id: int, assignment_id: int) -> dict[str, Any]:
    """整卷主观题完成情况（阅卷结束后的汇总页）。"""
    from apps.assignment.models import Assignment

    a = Assignment.objects.for_org(org_id).filter(
        pk=assignment_id).only("paper_id", "title").first()
    if a is None:
        raise ValueError("任务不存在")
    items, overall = review_item_progress(org_id, assignment_id)
    total = int(overall["total"])
    graded = int(overall["graded"])
    return {
        "assignment_id": assignment_id,
        "title": a.title,
        "items": items,
        "overall": overall,
        "progress": round(graded / total, 4) if total else 0.0,
        "finished": total > 0 and graded >= total,
        "students": reviewable_students(org_id, assignment_id).count(),
    }
