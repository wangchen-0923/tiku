"""发布任务、逐生乱序映射 · 只读查询。

★ 禁止写操作。返回 QuerySet / 模型实例 / 只读字典。
★ 取数必须带机构：`Model.objects.for_org(org_id)`。
"""

from __future__ import annotations

from typing import Any

from django.db.models import Count, QuerySet

from apps.assignment.models import Assignment, AssignmentStudent
from apps.common.constants import AssignmentStudentStatus, HandInStatus
from apps.common.scoping import scope_assets


class AssignmentSelector:
    """作业领域只读查询入口（视图层与服务层共用单一事实源）。"""

    @staticmethod
    def get_assignment(org_id: int, assignment_id: int) -> Assignment | None:
        return (
            Assignment.objects.for_org(org_id)
            .filter(pk=assignment_id)
            .select_related("paper", "classroom", "sheet_template")
            .first()
        )

    @staticmethod
    def list_assignments(
        org_id: int,
        *,
        user: Any,
        status: str | None = None,
        classroom_id: int | None = None,
        paper_id: int | None = None,
        keyword: str = "",
        owner_id: str | None = None,
    ) -> QuerySet[Assignment]:
        qs = Assignment.objects.for_org(org_id).select_related(
            "paper", "classroom", "sheet_template"
        )
        if status:
            qs = qs.filter(status=status)
        if classroom_id is not None:
            qs = qs.filter(classroom_id=classroom_id)
        if paper_id is not None:
            qs = qs.filter(paper_id=paper_id)
        kw = (keyword or "").strip()
        if kw:
            qs = qs.filter(title__icontains=kw)
        qs = scope_assets(qs, user, owner_id=owner_id)
        return qs.order_by("-id")

    @staticmethod
    def hand_in_counts_for_assignments(
        org_id: int, assignment_ids: list[int]
    ) -> dict[int, tuple[int, int]]:
        if not assignment_ids:
            return {}
        counts: dict[int, list[int]] = {aid: [0, 0] for aid in assignment_ids}
        for r in (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id__in=assignment_ids)
            .values("assignment_id", "status", "hand_in")
            .annotate(n=Count("id"))
        ):
            pair = counts[r["assignment_id"]]
            n = int(r["n"])
            pair[1] += n
            if (
                r["status"]
                in (
                    AssignmentStudentStatus.SUBMITTED,
                    AssignmentStudentStatus.SCANNED,
                    "GRADED",
                )
                or r["hand_in"] == HandInStatus.HANDED
            ):
                pair[0] += n
        return {k: (v[0], v[1]) for k, v in counts.items()}

    @staticmethod
    def list_assignment_students(
        org_id: int, assignment_id: int, *, status: str | None = None
    ) -> QuerySet[AssignmentStudent]:
        qs = (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .select_related("student")
            .order_by("student_no", "id")
        )
        if status:
            qs = qs.filter(status=status)
        return qs

    @staticmethod
    def get_assignment_student(
        org_id: int, assignment_id: int, student_id: int
    ) -> AssignmentStudent | None:
        return (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id)
            .select_related("student")
            .first()
        )

    @staticmethod
    def hand_in_stats(org_id: int, assignment_id: int) -> dict[str, int]:
        """收交统计（教师看板 / 座位图层图例用）。"""
        rows = (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .values("status", "hand_in")
        )
        handed = missing = unknown = 0
        for r in rows:
            if r["status"] in (
                AssignmentStudentStatus.SUBMITTED,
                AssignmentStudentStatus.SCANNED,
            ) or r["hand_in"] == HandInStatus.HANDED:
                handed += 1
            elif r["hand_in"] == HandInStatus.MISSING:
                missing += 1
            else:
                unknown += 1
        unbound = (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id__isnull=True)
            .count()
        )
        return {
            "total": handed + missing + unknown,
            "handed": handed,
            "missing": missing,
            "unknown": unknown,
            "unbound": unbound,
        }

    @staticmethod
    def hand_in_map(org_id: int, assignment_id: int) -> dict[int, str]:
        """`{student_id: 已交/未交/未登记}` —— 座位收交图层上色用。"""
        out: dict[int, str] = {}
        for r in (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .values("student_id", "status", "hand_in")
        ):
            sid = r["student_id"]
            if sid is None:
                continue
            if r["status"] in (
                AssignmentStudentStatus.SUBMITTED,
                AssignmentStudentStatus.SCANNED,
            ) or r["hand_in"] == HandInStatus.HANDED:
                out[sid] = HandInStatus.HANDED
            elif r["hand_in"] == HandInStatus.MISSING:
                out[sid] = HandInStatus.MISSING
            else:
                out[sid] = HandInStatus.UNKNOWN
        return out

    @staticmethod
    def missing_list(org_id: int, assignment_id: int) -> list[dict[str, str]]:
        """未交名单（学号 + 姓名），供「复制发给课代表」。"""
        rows = (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .exclude(
                status__in=[
                    AssignmentStudentStatus.SUBMITTED,
                    AssignmentStudentStatus.SCANNED,
                ]
            )
            .filter(hand_in=HandInStatus.MISSING)
            .values("student_no", "student_name")
            .order_by("student_no")
        )
        return [
            {"student_no": r["student_no"] or "", "student_name": r["student_name"] or ""}
            for r in rows
        ]

    @staticmethod
    def submission_stats(org_id: int, assignment_id: int) -> dict[str, Any]:
        """交卷统计。★ 教师看板用。"""
        rows = (
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .values("status")
            .annotate(n=Count("id"))
        )
        by_status = {r["status"]: r["n"] for r in rows}
        total = sum(by_status.values())
        submitted = (
            by_status.get(AssignmentStudentStatus.SUBMITTED, 0)
            + by_status.get(AssignmentStudentStatus.SCANNED, 0)
            + by_status.get("GRADED", 0)
        )
        graded = pending_grade = 0
        try:
            from apps.grading.selectors import GradingSelector

            counts = GradingSelector.roster(org_id, assignment_id).get("counts") or {}
            graded = int(counts.get("graded") or 0)
            pending_grade = int(counts.get("pending_grade") or 0)
        except Exception:  # noqa: BLE001 —— 统计失败不阻断详情
            graded = pending_grade = 0
        return {
            "total": total,
            "by_status": by_status,
            "submitted": submitted,
            "absent": by_status.get(AssignmentStudentStatus.ABSENT, 0),
            "pending": total - submitted - by_status.get(AssignmentStudentStatus.ABSENT, 0),
            "graded": graded,
            "pending_grade": pending_grade,
            "submitted_ratio": round(submitted / total, 4) if total else 0.0,
        }
