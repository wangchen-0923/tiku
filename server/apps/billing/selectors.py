"""计费 · 查询层（只读）。"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.db.models import Sum
from django.utils import timezone

from apps.billing.models import (
    CreditAccount,
    CreditLedger,
    LedgerDirection,
)
from apps.billing.pricing import QUANT, quota_for_role

ZERO = Decimal("0")

#: 计入「本月已用」的流水方向。
#:
#: ★ 只算 AI 消耗三段式（HOLD / SETTLE / REFUND），**不算 GRANT 与 ADJUST**：
#:   GRANT 是发放（用掉多少与它无关），ADJUST 是管理员加减分
#:   （把「管理员扣了 50 分」算成「这位老师本月用掉 50 分」是错的）。
#:   HOLD 负、SETTLE 可正可负（多退少补）、REFUND 正 —— 净和取负即实际消耗。
USAGE_DIRECTIONS = (
    LedgerDirection.HOLD,
    LedgerDirection.SETTLE,
    LedgerDirection.REFUND,
)


def current_period() -> str:
    return timezone.localtime().strftime("%Y-%m")


def month_usage_map(org_id: int, period: str | None = None) -> dict[int, Decimal]:
    """本月各个人账户的 AI 消耗（正数）。机构池（user 为空）不计入。"""
    period = period or current_period()
    rows = (
        CreditLedger.objects.for_org(org_id)
        .filter(
            period=period,
            direction__in=USAGE_DIRECTIONS,
            user_id__isnull=False,
        )
        .values("user_id")
        .annotate(total=Sum("delta"))
    )
    out: dict[int, Decimal] = {}
    for r in rows:
        # 净和是负数（消耗），取负变正；若净为正（本月退多于扣）显示 0
        used = -(r["total"] or ZERO)
        out[int(r["user_id"])] = used if used > 0 else ZERO
    return out


def ledger_qs(
    org_id: int,
    *,
    user_id: int | None = None,
    direction: str | None = None,
    period: str | None = None,
):
    qs = CreditLedger.objects.for_org(org_id).select_related("user")
    if user_id is not None:
        qs = qs.filter(user_id=user_id)
    if direction:
        qs = qs.filter(direction=direction)
    if period:
        qs = qs.filter(period=period)
    return qs.order_by("-created_at", "-id")


def account_list(org_id: int, *, period: str | None = None) -> list[dict[str, Any]]:
    """全校账户概览（学校管理员用）。

    ★ 四件事一起给：「余额多少 / 本月配额多少 / 配额从哪来 / 本月用掉多少」。
      少一个都会让管理员算不明白 —— 只给余额，他会以为「余额 300」是这月的额度；
      只给配额，他看不出「发了 200，还剩 300」是因为上个月有留存。
    """
    period = period or current_period()
    rows = (
        CreditAccount.objects.for_org(org_id)
        .select_related("user", "org")
        .order_by("user_id")
    )
    usage = month_usage_map(org_id, period)
    out = []
    for a in rows:
        # ★ 直接属性访问，不用 `getattr(u, "real_name", "")`：
        #   后者在字段名写错时恒返回空串，列表整列空白而接口 200。
        user = a.user if a.user_id else None
        role = user.role if user is not None else None
        custom = a.monthly_quota
        if user is not None:
            effective = (
                custom.quantize(QUANT) if custom is not None
                else quota_for_role(role or "", org=a.org)
            )
        else:
            # ★ 机构池没有「月配额」概念：它是被调账的对象，不是被发放的对象。
            effective = None
        out.append({
            "account_id": a.id,
            "user_id": a.user_id,
            "username": user.username if user is not None else None,
            "real_name": user.real_name if user is not None else "",
            "role": role,
            "balance": str(a.balance),
            "frozen": str(a.frozen),
            "status": a.status,
            # ── 批次 D ──
            "monthly_quota": None if custom is None else str(custom),
            "effective_quota": None if effective is None else str(effective),
            # `CUSTOM` = 有人手动设过；`ROLE` = 按角色默认；池账户为 None
            "quota_source": (
                None if effective is None
                else ("CUSTOM" if custom is not None else "ROLE")
            ),
            "month_used": str(usage.get(a.user_id, ZERO)),
            "period": period,
        })
    return out
