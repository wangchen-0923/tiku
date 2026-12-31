"""学情（掌握度、热力图、错误统计） · 视图层。

职责：参数校验、权限、调 Service/Selector、序列化。
★ 禁止业务计算、禁止直接 ORM 写。

★★ 学情接口的一条铁律：**必须同时返回 mastery 与 confidence**。

  设计文档 11.2 的原话：「只考过 1 次且答错」的知识点掌握度是 0，
  但那只代表没考过。若接口只给 `mastery`，前端热力图会把那个格子
  涂成深红，而老师会以为「全班这个知识点都很差」，
  于是一整节课都在讲学生其实没考过的内容。

  所以每个掌握度都必须带 `confidence`，且薄弱点要带 `verdict`
  （`CRITICAL` 要补练 / `SUSPECTED` 要再测）——两者的处置方式不同。
"""

from __future__ import annotations

import logging

from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.analytics.selectors import (
    ClassStatSelector,
    ErrorStatSelector,
    MasterySelector,
    MeasurementSelector,
    SnapshotSelector,
)
from apps.analytics.services import (
    recalc_student_node_mastery,
    recalc_students,
    take_diagnosis_snapshot,
)
from apps.common.exceptions import ErrorCode, ZfError
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import ok
from apps.common.scoping import (
    assert_assignment_scope,
    assert_classroom_scope,
    assert_student_scope,
    filter_students_in_scope,
)

logger = logging.getLogger(__name__)


class _StudentScopedView(APIView):
    """`students/{pk}/...` 学情视图基类。

    ★ 教师只能看**自己所教班级**里学生的学情。
      以前所有查询都走 `filter(org_id=...)`，于是任一教师
      都能看全校学生的掌握度与薄弱点 —— 这是学生隐私，不是界面问题。
    """

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        pk = kwargs.get("pk")
        if pk is not None:
            assert_student_scope(request.user, int(pk))


class _AssignmentScopedView(APIView):
    """`assignments/{pk}/...` 学情视图基类。判据落到作业所属班级。"""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        pk = kwargs.get("pk")
        if pk is not None:
            assert_assignment_scope(request.user, int(pk))


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


def _int_list(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    out = []
    for p in str(raw).replace("，", ",").split(","):
        p = p.strip()
        if p:
            try:
                out.append(int(p))
            except ValueError:
                continue
    return out or None


# ══════════════════════════════════════════════════════════════
#  掌握度
# ══════════════════════════════════════════════════════════════


class StudentMasteryView(_StudentScopedView):
    """`GET /api/v1/analytics/students/{id}/mastery/` 某生掌握度。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        rows = list(MasterySelector.for_student(
            org_id, pk, node_ids=_int_list(request.query_params.get("node_id"))
        ))
        return ok({
            "student_id": pk,
            # ★ 一定返回 calc_version：换算法后新旧值不可比，
            #   前端看到版本号才知道这批数据的口径。
            "calc_version": rows[0].calc_version if rows else None,
            "count": len(rows),
            "items": [
                {
                    "node_id": m.knowledge_node_id,
                    "node_name": getattr(m.knowledge_node, "name", ""),
                    "node_code": getattr(m.knowledge_node, "code", ""),
                    "mastery": float(m.mastery),
                    "confidence": float(m.confidence),
                    "effective_samples": float(m.effective_samples),
                    "answered_count": m.answered_count,
                    "correct_rate": (
                        float(m.correct_rate)
                        if m.correct_rate is not None else None
                    ),
                    "calculated_at": m.calculated_at,
                }
                for m in rows
            ],
        })


class StudentWeakNodesView(_StudentScopedView):
    """`GET /api/v1/analytics/students/{id}/weak-nodes/` 薄弱点清单。

    ★ 含 `verdict`：`CRITICAL`（要补练）vs `SUSPECTED`（要再测）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        limit = request.query_params.get("limit")
        rows = MasterySelector.weak_for_student(
            org_id, pk, limit=int(limit) if limit else None)
        return ok({
            "student_id": pk,
            "count": len(rows),
            "critical": sum(1 for r in rows if r["verdict"] == "CRITICAL"),
            "suspected": sum(1 for r in rows if r["verdict"] == "SUSPECTED"),
            "items": rows,
        })


class StudentTrendView(_StudentScopedView):
    """`GET /api/v1/analytics/students/{id}/mastery-trend/` 趋势曲线。

    ★ 数据来自诊断快照，粒度受快照防抖影响（默认 10 分钟内合并）。
      所以曲线的点**不是**每次重算一个，而是每次「有意义的变化」一个。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        limit = int(request.query_params.get("limit") or 90)
        rows = SnapshotSelector.trend(org_id, pk, limit=limit)
        return ok({
            "student_id": pk,
            "count": len(rows),
            "points": rows,
        })


class MeasurementView(_AssignmentScopedView):
    """`GET /api/v1/analytics/assignments/{id}/measurement/` 试卷测量指标。

    ★★ 2026-10-17 新增（需求方口径：「学情中应该根据学生的作答情况，
       自动计算试卷难度、信度和效度」）。

    返回四块：

      | 块 | 内容 |
      | --- | --- |
      | `difficulty` | 全卷难度（得分率口径）+ 易/较易/中等/较难/难 |
      | `reliability` | Cronbach's α + 优/好/可接受/偏低；**样本不足时 `value=null` 并给出原因** |
      | `validity` | 内容效度（考点覆盖率、逐题挂点率）；★ 效标效度需外部效标，**不提供** |
      | `items` | 逐题的难度与区分度（高/低分组得分率），供「哪道题没有区分能力」判断 |

    ★ 只统计**有成绩的学生**：把缺考的人按 0 分算进来会把难度与信度一起拖低。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        return ok(MeasurementSelector.for_assignment(org_id, pk))


class ClassHeatmapView(APIView):
    """`GET /api/v1/analytics/heatmap/` 班级热力图。

    `student_ids` 必传（逗号分隔）或 `classroom_id`。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        sids = _int_list(request.query_params.get("student_ids"))
        if not sids and request.query_params.get("classroom_id"):
            cid = int(request.query_params["classroom_id"])
            assert_classroom_scope(request.user, cid)
            sids = _classroom_students(org_id, cid)
        # ★ 批量接口用**静默过滤**而不是逐条 403：
        #   老师勾了三个班的学生，其中几个刚好转出，整页报错没有意义。
        #   系统管理员在这里直接 403（明细不给，只给汇总）。
        sids = filter_students_in_scope(request.user, sids)
        if not sids:
            return ok({"students": [], "nodes": [], "cells": [],
                       "node_summary": [], "min_confidence": 0.5},
                      message="未指定学生或班级")
        return ok(MasterySelector.class_heatmap(org_id, sids))


def _classroom_students(org_id: int, classroom_id: int) -> list[int]:
    from apps.org.models import ClassroomStudent

    return [
        sid for sid in ClassroomStudent.objects.for_org(org_id)
        .filter(classroom_id=classroom_id, status="ACTIVE")
        .values_list("student_id", flat=True)
        if sid
    ]


def _classroom_roster_count(org_id: int, classroom_id: int) -> int:
    from apps.org.models import ClassroomStudent

    return (
        ClassroomStudent.objects.for_org(org_id)
        .filter(classroom_id=classroom_id, status="ACTIVE")
        .count()
    )


class ClassroomMasterySummaryView(APIView):
    """`GET /api/v1/analytics/classrooms/{pk}/mastery-summary/`

    班级画布首屏用：**每个学生一行**（均值 / 已掌握点数 / 薄弱点数 / 作答数）。

    ★ 与 `heatmap/` 的分工：热力图给"知识点 × 学生"全矩阵，用于右侧热力图面板；
      首屏座位画布只需要每人一个均值。实测 45 人班 931 个非空 cell 的矩阵是 88 KB、
      150–240 ms，而汇总只有 30 多行 —— 首屏没有理由拉全矩阵。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        assert_classroom_scope(request.user, int(pk))
        roster_count = _classroom_roster_count(org_id, int(pk))
        sids = filter_students_in_scope(
            request.user, _classroom_students(org_id, int(pk))
        )
        if not sids:
            return ok({
                "min_confidence": 0.5,
                "students": [],
                "class": {"student_count": roster_count, "measured_count": 0,
                          "avg_mastery": None},
            }, message="这个班还没有学生")
        return ok(MasterySelector.classroom_mastery_summary(
            org_id, sids, roster_count=roster_count
        ))


class ClassroomOverviewView(APIView):
    """`GET /api/v1/analytics/classrooms/{pk}/overview/`

    班级画布首屏**一次取齐**：
      `students` — 每人一行（座位格子着色）
      `tasks`    — 每任务一行（学业进度条）

    ★ 与另两个端点的关系：`mastery-summary/` 与 `task-progress/` 读的是
      同一批掌握度行，各查一次共 500–700 ms；本端点只查一次、聚合两次，
      实测 300 ms 上下。两个老端点保留（单独刷新某一侧时用）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        assert_classroom_scope(request.user, int(pk))
        roster_count = _classroom_roster_count(org_id, int(pk))
        sids = filter_students_in_scope(
            request.user, _classroom_students(org_id, int(pk))
        )
        if not sids:
            return ok({
                "min_confidence": 0.5,
                "required_samples": 5.0,
                "students": [],
                "tasks": [],
                "class": {"student_count": roster_count, "measured_count": 0,
                          "avg_mastery": None},
            }, message="这个班还没有学生")
        return ok(MasterySelector.classroom_overview(
            org_id, sids, roster_count=roster_count
        ))


class ClassroomTaskProgressView(APIView):
    """`GET /api/v1/analytics/classrooms/{pk}/task-progress/`

    班级**学业进度**：每个任务一行（全班均值 / 已掌握人数 / 薄弱人数）。

    ★ 与 `mastery-summary/` 的分工：
      `mastery-summary/` 回答「这个班每个学生怎么样」（座位画布上色）；
      `task-progress/`  回答「这个班学到哪、掌握到哪」（右栏进度条）。
      前者按**人**聚合，后者按**任务**聚合，两者都从同一批掌握度行算，
      口径必须同源（见 `MasterySelector.class_task_progress` 的注释）。

    ★ 界面上必须写清这是「考到哪、掌握到哪」，不是「教到哪」——
      我们**没有教学进度对象**（没有「本章讲到第几节」的录入）。
      字段名用 `task_progress` 而不是 `syllabus`，就是避免这个词被误读。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        assert_classroom_scope(request.user, int(pk))
        sids = filter_students_in_scope(
            request.user, _classroom_students(org_id, int(pk))
        )
        if not sids:
            return ok({
                "min_confidence": 0.5,
                "required_samples": 5.0,
                "tasks": [],
            }, message="这个班还没有学生")
        return ok(MasterySelector.class_task_progress(org_id, sids))


class ClassroomExamsView(APIView):
    """`GET /api/v1/analytics/classrooms/{pk}/exams/`

    班级**历次作业的成绩条**：学情页顶部的考试选择器 + 「需要关注」名单。

    ★ 与 `task-progress/` 的分工：
      `task-progress/`  掌握度口径（按任务聚合证据），回答「学到哪、掌握到哪」
      `exams/`          **分数**口径（按次作业的均分/得分率/名次），回答「考得怎么样」
      两者数据源不同、不互相推导 —— 掌握度不是分数，分数也不是掌握度。

    ★ 查 `?current=<assignment_id>` 时，那一场会带 `is_current=true`。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.analytics.exams import classroom_exams

        org_id = _org_id(request)
        assert_classroom_scope(request.user, int(pk))
        raw = request.query_params.get("current")
        try:
            cur = int(raw) if raw else None
        except (TypeError, ValueError):
            raise ValidationFailed(detail=f"current 必须是整数，收到 {raw!r}")
        return ok(classroom_exams(
            org_id, int(pk), current_assignment_id=cur))


class StudentTaskMasteryView(APIView):
    """`GET /api/v1/analytics/classrooms/{pk}/students/{sid}/task-mastery/`

    单个学生的任务级掌握度（座位抽屉里的「学业进度」用）。

    ★ `sid` 必须在该班名册内且在当前用户可见范围内，否则 404 ——
      不返回 403，避免通过「403 还是 404」探测别班学生是否属于某个班。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int, sid: int) -> Response:
        org_id = _org_id(request)
        assert_classroom_scope(request.user, int(pk))
        sids = filter_students_in_scope(
            request.user, _classroom_students(org_id, int(pk))
        )
        if int(sid) not in sids:
            # ★ 404 而非 403：403 会让人用「状态码不同」探测
            #   「某个学生是否属于某个班」。
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="该学生不在此班级")
        return ok(MasterySelector.student_task_mastery(org_id, int(sid)))


# ══════════════════════════════════════════════════════════════
#  错题与错因
# ══════════════════════════════════════════════════════════════


class QuestionErrorView(APIView):
    """`GET /api/v1/analytics/question-errors/` 高频错题。

    ★ `min_answered` 默认 5：**「只有 1 个人做，他错了」不是高频错题，
      是样本不足**。默认值给 5 是刻意的——给 1 会让新任务的每道题
      都上榜，把真正的共性错误淹掉。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        rows = ErrorStatSelector.question_errors(
            org_id,
            assignment_id=int(q["assignment_id"]) if q.get("assignment_id")
            else None,
            scope_type=q.get("scope_type") or None,
            scope_id=int(q["scope_id"]) if q.get("scope_id") else None,
            min_answered=int(q.get("min_answered") or 5),
            order_by=q.get("order_by") or "-wrong_count",
            limit=int(q.get("limit") or 50),
        )
        return ok({"count": len(rows), "items": rows})


class ErrorTagView(APIView):
    """`GET /api/v1/analytics/error-tags/` 错因分布（**正式统计**）。

    ★★ 这张表里的数字**全部经过老师确认**（或者本来就是机器客观可算的
      「空白未答」）。AI 判的线索一条都不在里面 —— 它们要在
      `GET /grading/assignments/{id}/error-tag-candidates/` 里单独看。

    ★ 所以响应用两个字段把这件事**说清楚**，而不是靠前端记得：

        `pending_ai`  还有多少条线索没核对（明确标注：不计入本表）
        `note`        本表口径的一句话

      不把它们放在一起，就会出现「报表上概念混淆 12 次，而老师只确认了
      3 次」这种没人能解释的差异 —— 那正是方案 B 要避免的。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        scope_type = q.get("scope_type") or None
        scope_id = int(q["scope_id"]) if q.get("scope_id") else None
        rows = ErrorStatSelector.error_tags(
            org_id,
            scope_type=scope_type,
            scope_id=scope_id,
            limit=int(q.get("limit") or 50),
        )

        # ★ 待核实线索数只在「按某次任务收窄」时才算：
        #   跨任务汇总时它没有单一分母，给个数反而会被误读成
        #   「全校还有 N 条待核实」。
        pending_ai = 0
        if scope_type == "ASSIGNMENT" and scope_id:
            from apps.grading.services import ErrorTagService

            try:
                pending_ai = ErrorTagService.pending_count(
                    org_id=org_id, assignment_id=scope_id)
            except Exception:      # noqa: BLE001 —— 计数失败不该让报表 500
                logger.warning(
                    "错因待核实计数失败 org=%s assignment=%s",
                    org_id, scope_id)

        return ok({
            "count": len(rows),
            "items": rows,
            "pending_ai": pending_ai,
            "pending_included": False,
            "note": (
                "本表只统计「空白未答」与教师确认过的错因；"
                "AI 判定的线索不计入"
            ),
        })


class ClassScoreDistributionView(_AssignmentScopedView):
    """`GET /api/v1/analytics/assignments/{id}/distribution/` 分数分布。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        return ok(ClassStatSelector.score_distribution(org_id, pk))


# ══════════════════════════════════════════════════════════════
#  重算（人工触发）
# ══════════════════════════════════════════════════════════════


class RecomputeMasteryView(APIView):
    """`POST /api/v1/analytics/recompute/` 手动触发掌握度重算。

    `student_ids` 不传时，范围是「**该机构有作答记录的学生**」。

    ★★ 这里有个真实的先有鸡还是先有蛋问题：

        我第一版把默认范围写成 `students_with_mastery()`——
        「已有掌握度记录的学生」。但在**全新系统**上这个集合是空的：
        老师刚批改完第一次作业、正想看学情，点「重算」
        却什么也没发生，而界面上不报错（返回「暂无学情数据」）。
        他会以为功能坏了，或者以为学生没做对。

        正确的默认范围是**有作答记录的学生**——他们才有东西可算。
        `calc_version` 对齐场景下这个范围是超集，不会漏。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        body = request.data or {}
        sids = body.get("student_ids")
        if not sids:
            sids = _students_with_evidence(org_id)
        if not sids:
            return ok({"total": 0, "ok": 0, "failed": 0, "failures": []},
                      message="该机构暂无作答数据可重算")
        res = recalc_students(org_id=org_id, student_ids=list(sids))
        msg = f"已重算 {res['ok']} 名学生，写入 {res['updated']} 条掌握度"
        if res["failed"]:
            msg += f"，{res['failed']} 名失败"
        if not res["updated"]:
            # ★ 不能只说「已重算 N 名学生」：没有评分时每人都会 ok，
            #   写入却是 0 行。老师会以为算完了，回头看到热力图空白。
            msg += "。这些学生的作答还没有评分，因此没有可计算的掌握度"
        return ok(res, message=msg)


def _students_with_evidence(org_id: int) -> list[int]:
    """有作答记录的学生。

    ★ 判据是「有 `Response` 行」而不是「有掌握度行」——
      见 `RecomputeMasteryView` 的 docstring。
      `VOID` 的评分不影响：`Response` 是原始作答，它与评分状态无关。
    """
    from apps.response.models import Response as _R

    # ★★ 必须先 `order_by()` 清掉默认排序再 `distinct()`。
    #   `Response.Meta.ordering = ["-created_at"]`，Django 会把排序列一起塞进
    #   `SELECT DISTINCT student_id, created_at` —— 于是**一条作答一行**，
    #   去重完全失效：一个 45 人班、每人 10 题，这里会返回 450 个 id，
    #   重算就把同一名学生算 10 遍（实测单生 0.5 秒，整批直接卡死接口）。
    return list(
        _R.objects.for_org(org_id)
        .order_by()
        .values_list("student_id", flat=True)
        .distinct()
    )


class RecomputeStudentView(_StudentScopedView):
    """`POST /api/v1/analytics/students/{id}/recompute/` 单生全量重算。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        res = recalc_student_node_mastery(org_id=org_id, student_id=pk)
        return ok({"student_id": pk, **res}, message="已重算")


class SnapshotView(_StudentScopedView):
    """`POST /api/v1/analytics/students/{id}/snapshot/` 手动写诊断快照。

    ★ `force=True` 可绕过防抖——用于「老师主动想留一个存档点」。
      正常链路不要传它（那会让防抖失效、快照表暴涨）。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        body = request.data or {}
        d = take_diagnosis_snapshot(
            org_id=org_id, student_id=pk,
            assignment_id=body.get("assignment_id"),
            trigger=body.get("trigger") or "SCHEDULED",
            force=bool(body.get("force")),
        )
        return ok({"write": d.write, "reason": d.reason},
                  message=("已写入快照" if d.write else f"未写入（{d.reason}）"))


# ══════════════════════════════════════════════════════════════
#  ★ 题目分析报表（21 文档任务四）
# ══════════════════════════════════════════════════════════════


class ItemAnalysisView(_AssignmentScopedView):
    """`GET /api/v1/analytics/assignments/{id}/items/` 逐题指标。

    ★ `refresh=1` 时**现算并落库**，否则读 `item_stat` 快照。
      默认读快照的原因：学情页每次打开都重算 25 题 × 45 人，
      老师会等到放弃。批改定稿 / 手动刷新时才算。

    ★ 首次访问（没有快照）自动算一次：否则新考试点开是空表，
      而「空表」与「这道题没数据」看起来一模一样。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.analytics.item_analysis import compute_item_stats

        org_id = _org_id(request)
        refresh = request.query_params.get("refresh") in ("1", "true", "True")
        try:
            if not refresh:
                from apps.analytics.models import ItemStat

                has = ItemStat.objects.for_org(org_id).filter(
                    assignment_id=pk).exists()
                if has:
                    return ok(_item_stat_snapshot(org_id, pk))
            return ok(compute_item_stats(org_id, pk))
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=str(exc)) from exc


class StudySummaryView(APIView):
    """`GET /api/v1/analytics/assignments/{id}/summary/` 学情摘要。

    ★ 返回「3 条结论 + 3 条建议」，每条都带 `basis`（依据与数字）。
    ★ **不参与判分**：只读统计，不改分数、不改掌握度，响应里带
      `disclaimer` 明说这一点。
    ★ 同一响应带 `error_reasons`（按干扰项标注推断的错因分布）。
      未标注时显式返回 `NO_ANNOTATION`，不猜。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.analytics.summary import build_summary

        org_id = _org_id(request)
        # ★ 传的是 request.user，不是 request：`assert_assignment_scope`
        #   第一个参数是用户对象，传 request 会让 `scope_of()` 落到 SELF，
        #   于是任何账号访问摘要都 403（2026-11-22 实测）。
        assert_assignment_scope(request.user, pk)
        try:
            return ok(build_summary(org_id=org_id, assignment_id=pk))
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=str(exc)) from exc


def _item_stat_snapshot(org_id: int, assignment_id: int) -> dict:
    """读已落库的逐题指标（不重算）。"""
    from apps.assignment.models import Assignment
    from apps.analytics.measurement import (
        DIFFICULTY_BANDS,
        DISCRIMINATION_BANDS,
    )
    from apps.analytics.models import ItemStat

    a = Assignment.objects.for_org(org_id).filter(
        pk=assignment_id).only("title").first()
    rows = list(
        ItemStat.objects.for_org(org_id)
        .filter(assignment_id=assignment_id)
        .select_related("paper_item", "paper_item__question")
        .order_by("paper_item__seq")
    )
    items = []
    for r in rows:
        p = float(r.p) if r.p is not None else None
        d = float(r.d) if r.d is not None else None
        items.append({
            "paper_item_id": r.paper_item_id,
            "seq": r.paper_item.seq,
            "question_type": str(r.paper_item.question.type or ""),
            "section_title": str(r.paper_item.section_title or ""),
            "max_score": float(r.paper_item.score or 0),
            "n": r.n,
            "mean": float(r.mean or 0),
            "p": p,
            "p_label": _band_label(p, DIFFICULTY_BANDS),
            "d": d,
            "d_label": _band_label(d, DISCRIMINATION_BANDS),
            "point_biserial": (
                float(r.point_biserial) if r.point_biserial is not None
                else None),
            "option_counts": r.option_counts or {},
            "zero_choice_options": r.zero_choice_options,
            "avg_elapsed_ms": int(r.avg_elapsed_ms or 0),
            "sample_sufficient": r.sample_sufficient,
            "warnings": [] if r.sample_sufficient else ["样本不足"],
            "sub_items": [],
        })
    has_low = any(not it["sample_sufficient"] for it in items)
    return {
        "assignment_id": assignment_id,
        "title": a.title if a else "",
        "items": items,
        "summary": {
            "item_count": len(items),
            "cached": True,
            "min_samples": ItemStat.MIN_SAMPLES,
            "warning": f"部分题目样本不足 {ItemStat.MIN_SAMPLES} 份，区分度仅供参考" if has_low else "",
        },
    }


def _band_label(value, bands) -> str:
    if value is None:
        return ""
    for threshold, _code, label in bands:
        if value >= threshold:
            return label
    return ""


class QuestionStatView(APIView):
    """`GET /api/v1/analytics/questions/{id}/stats/` 题目历史校准。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from apps.analytics.item_analysis import question_stat_payload

        org_id = _org_id(request)
        return ok(question_stat_payload(org_id, pk))


class ItemAnalysisExportView(_AssignmentScopedView):
    """`GET /api/v1/analytics/assignments/{id}/items/export/` 导出 CSV。

    ★ 返回 `text/csv` + UTF-8 BOM，Excel 双击可正常显示中文表头。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        from django.http import HttpResponse

        from apps.analytics.item_analysis import export_items_csv

        org_id = _org_id(request)
        try:
            filename, text = export_items_csv(org_id, pk)
        except ValueError as exc:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail=str(exc)) from exc
        resp = HttpResponse(text, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp
