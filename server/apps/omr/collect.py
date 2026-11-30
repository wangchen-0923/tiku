"""手机扫码采集（2026-11-21）。

老师扫作业二维码 → H5 页面用摄像头自动识别答题卡四角 → 自动抓拍 →
上传挂到指定扫描批次。**学生自助不做**（方案 D1/D2 的口径）。

★★ 权限边界（一张 token 能做什么、不能做什么）：

    ✅ 往**一个指定批次**传图
    ✅ 查**自己那张卡**的识别状态
    ✅ 读**只含姓名学号**的名册，把认不出的卡指派给学生
    ❌ 读分数明细、改分、调 AI、跨批次上传、跨机构读任何东西

  这四条限制不是「以后再补」，是 `_scope()` 里逐条校验的：
  批次必须属于 token 里的作业，卡必须属于 token 里的批次。

★ token 用签名式（见 `apps.common.signing`）：零迁移、2 小时自动过期、
  不可提前撤销。对采集会话可接受。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from django.utils import timezone

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.signing import DEFAULT_MAX_AGE, TokenError, dumps, loads

logger = logging.getLogger(__name__)

#: 单张图上限（字节）。手机直出 3–8MB，留余量到 20MB；
#: 再大就不是手机拍的了，多半是误传了 PDF。
MAX_IMAGE_BYTES = 20 * 1024 * 1024

ALLOWED_MIME = {"image/jpeg", "image/png", "image/jpg", "image/webp"}

#: 纸张物理尺寸（宽×高，mm）。只用于算**长宽比**给手机端做倾斜校验，
#: 不参与任何识别坐标计算（那套在 `apps.sheet` 里）。
PAGE_MM = {"A3": (297.0, 420.0), "A4": (210.0, 297.0), "A5": (148.0, 210.0)}


def _page_aspect(batch) -> float | None:
    """**四个角标围成的四边形**应有的宽高比（已按方向与页边距换算）。

    ★ 手机端拿它判「是不是拍斜了」（方案 4.4 质检表：偏差 ≤12%）。

    ★★ 注意这里算的不是「纸张的宽高比」，而是「角标四边形的宽高比」：
      手机端量到的四个角点是角标的中心，它们比纸边各内缩一个页边距。
      拿纸张比例去比，A4 会先天差 7.7%（实测 0.653 vs 0.707），
      30mm 边距时差到 10.5% —— 只剩 1.5% 余量，正常斜一点就误报
      「角度太斜」，老师会一直重拍到放弃。
    """
    tpl_id = getattr(batch, "sheet_template_id", None)
    if not tpl_id:
        return None
    try:
        from apps.sheet.models import SheetTemplate

        tpl = (SheetTemplate.objects.filter(pk=tpl_id)
               .select_related("style").first())
        style = getattr(tpl, "style", None)
        if style is None:
            return None
        wh = PAGE_MM.get(str(style.page_size or "").upper())
        if wh is None:
            return None
        w, h = wh
        if str(style.orientation or "").upper() == "LANDSCAPE":
            w, h = h, w
        margin = float(style.margin_mm or 0)
        qw, qh = w - 2 * margin, h - 2 * margin
        if qw <= 1 or qh <= 1:
            return None
        return round(qw / qh, 4)
    except Exception:                     # noqa: BLE001 —— 只影响一项提示，不该中断会话
        logger.warning("取答题卡长宽比失败 batch=%s", tpl_id, exc_info=True)
        return None


@dataclass(frozen=True)
class CollectScope:
    """令牌解出来的作用域。**唯一真源**，视图不许自己再解析一次。"""

    org_id: int
    assignment_id: int
    batch_id: int
    operator_id: int | None

    @property
    def max_age(self) -> int:
        return DEFAULT_MAX_AGE


def _must_batch(org_id: int, batch_id: int):
    from apps.omr.models import ScanBatch

    b = ScanBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if b is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="扫描批次不存在")
    return b


def issue(
    *, org_id: int, assignment_id: int, batch_id: int,
    operator_id: int | None,
) -> dict[str, Any]:
    """建采集会话：校验批次归属，签发 token。"""
    b = _must_batch(org_id, batch_id)
    if int(b.assignment_id) != int(assignment_id):
        raise ValidationFailed(detail="这个批次不属于该作业")

    token = dumps({
        "o": int(org_id),
        "a": int(assignment_id),
        "b": int(batch_id),
        "u": int(operator_id) if operator_id else None,
    })
    return {
        "token": token,
        "batch_id": int(batch_id),
        "assignment_id": int(assignment_id),
        "expires_in": DEFAULT_MAX_AGE,
        "expires_at": (
            timezone.now() + timezone.timedelta(seconds=DEFAULT_MAX_AGE)
        ).isoformat(),
        "max_image_bytes": MAX_IMAGE_BYTES,
        # ★ 长宽比给手机端做倾斜校验；`None` = 模板没配页面设置，跳过这项检查
        "aspect": _page_aspect(b),
    }


def _scope(token: str) -> CollectScope:
    """验签并做**存在性**校验。

    ★ 只验签名不够：批次被删、作业被删、跨机构复用 token 都要挡住。
      这三件事签名都发现不了（签名只保证「内容没被改」）。
    """
    try:
        data = loads(token)
    except TokenError as exc:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail=str(exc)) from exc

    try:
        org_id = int(data.get("o"))
        assignment_id = int(data.get("a"))
        batch_id = int(data.get("b"))
    except (TypeError, ValueError) as exc:
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN, detail="令牌格式不正确") from exc

    b = _must_batch(org_id, batch_id)
    if int(b.assignment_id) != assignment_id:
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN, detail="令牌与批次不匹配")

    op = data.get("u")
    return CollectScope(
        org_id=org_id, assignment_id=assignment_id,
        batch_id=batch_id, operator_id=int(op) if op else None,
    )


def scope_from_token(token: str) -> CollectScope:
    return _scope(token)


def session_info(scope: CollectScope) -> dict[str, Any]:
    """手机端进场自检：令牌还有效吗、拍的是哪份作业、这张卡什么比例。

    ★ 没有这条，H5 只能靠「第一次上传报 403」才发现令牌过期——
      老师已经对着镜头摆好了卡，才知道白拍。所以进场先问一次。
    """
    from apps.assignment.models import Assignment
    from apps.omr.models import ScanBatch, ScanCard

    b = _must_batch(scope.org_id, scope.batch_id)
    a = (Assignment.objects.for_org(scope.org_id)
         .filter(pk=scope.assignment_id).select_related("classroom").first())

    total = (ScanCard.objects.for_org(scope.org_id)
             .filter(scan_batch_id=scope.batch_id)
             .exclude(status="VOID").count())
    return {
        "batch_id": int(scope.batch_id),
        "assignment_id": int(scope.assignment_id),
        "assignment_title": a.title if a else "",
        "classroom_name": (a.classroom.name
                           if getattr(a, "classroom", None) else ""),
        "batch_status": b.status,
        "cards_in_batch": total,
        "aspect": _page_aspect(b),
        "max_image_bytes": MAX_IMAGE_BYTES,
    }


def upload_card(
    scope: CollectScope, *, filename: str, data: bytes, mime: str,
) -> dict[str, Any]:
    """传一张卡。命中重复图时**不建新卡**。

    ★ 上传后立刻提交识别（不攒批）：老师拍完要马上看到「这张认出来了没」，
      攒 10 张再识别会让他在镜头前干等。批次级去重由
      `submit_recognize` 的 `SKIPPED` 兜住。
    """
    from apps.omr.scan_service import ScanCardService

    if not data:
        raise ValidationFailed(detail="上传的图片是空的")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValidationFailed(
            detail=f"图片超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB")
    mt = (mime or "").split(";")[0].strip().lower()
    if mt and mt not in ALLOWED_MIME:
        raise ValidationFailed(detail=f"不支持的图片格式：{mt}")

    res = ScanCardService.register_upload(
        org_id=scope.org_id, batch_id=scope.batch_id,
        filename=filename or "card.jpg",
        data=data,
        mime=mt or "image/jpeg",
        operator_id=scope.operator_id,
    )
    if not res.get("duplicate"):
        from apps.omr.views import _enqueue_batch

        res["recognition"] = _enqueue_batch(scope.org_id, scope.batch_id)
    else:
        res["recognition"] = "DUPLICATE"
    return res


def card_status(scope: CollectScope, card_id: int) -> dict[str, Any]:
    """查一张卡。**只允许本批次**。"""
    from apps.omr.models import ScanCard

    c = (ScanCard.objects.for_org(scope.org_id)
         .filter(pk=card_id, scan_batch_id=scope.batch_id)
         .select_related("student")
         .first())
    if c is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="这张卡不存在")

    stu = c.student
    return {
        "card_id": c.id,
        "status": c.status,
        "student_id": c.student_id,
        "student_no": c.recognized_student_no or "",
        # ★ `User` 的姓名字段叫 `real_name`，没有 `name`。
        #   第一版写 `getattr(stu, "name", "")` 恒为空串、一字不报，
        #   手机端指派成功后只显示学号——老师在镜头前没法确认拍对人了。
        "student_name": stu.real_name if stu else "",
        "page_no": c.page_no,
        "fail_reason": c.fail_reason or "",
        "student_no_flags": list(c.student_no_flags or []),
        "uncertain_count": len(c.uncertain_items or []),
    }


def roster(scope: CollectScope) -> dict[str, Any]:
    """名册。**只给姓名与学号**——手机端不需要分数。

    ★ 这是权限边界的最后一道：token 泄漏时，能拿到的信息仅此而已。
    """
    from apps.assignment.models import AssignmentStudent

    rows = (
        AssignmentStudent.objects.for_org(scope.org_id)
        .filter(assignment_id=scope.assignment_id)
        .order_by("student_no", "id")
    )
    items = [
        {"student_id": r.student_id, "student_no": r.student_no or "",
         "name": _name_of(r)}
        for r in rows
    ]
    return {"total": len(items), "items": items}


def _name_of(row) -> str:
    """名单行的姓名。

    ★ `AssignmentStudent` 存的是**快照**（交卷时的姓名学号），
      没有就回落到学生表。不要只读一处：转班/改名的学生会有一边为空。
    """
    name = row.student_name or ""
    if name:
        return name
    stu = row.student
    return stu.real_name if stu else ""


def assign_student(
    scope: CollectScope, *, card_id: int, student_id: int,
) -> dict[str, Any]:
    """学号认不出时，从名册手动指派。"""
    from apps.assignment.models import AssignmentStudent
    from apps.omr.models import ScanCard

    c = (ScanCard.objects.for_org(scope.org_id)
         .filter(pk=card_id, scan_batch_id=scope.batch_id).first())
    if c is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="这张卡不存在")

    row = (AssignmentStudent.objects.for_org(scope.org_id)
           .filter(assignment_id=scope.assignment_id,
                   student_id=student_id).first())
    if row is None:
        raise ValidationFailed(detail="这名学生不在这份作业的名册里")

    c.student_id = student_id
    c.recognized_student_no = row.student_no or ""
    c.save(update_fields=["student_id", "recognized_student_no", "updated_at"])
    return card_status(scope, card_id)
