"""验收：批次 D · 教师积分配置（2026-11-23）。

★★ 这个脚本防的是「配额设了但没生效」，而且四种失效方式都**静默**：

   1. **`monthly_quota or quota_for_role(...)`** —— 这是本批次最容易写的一行。
      `Decimal("0")` 是 falsy，管理员把某人额度设成 0（「这学期不给」），
      发放时却照发角色默认值。界面上那个 0 一直显示着，没人会发现它没生效。
      → 判空必须 `is None`，本脚本用「设 0 后发放必须 skipped」钉死。
   2. **配额改的是余额**：配额只影响下一次发放，不能碰 `balance`、
      不能写流水（写了账本与余额就对不上，对账脚本立刻红）。
   3. **只改单人不改批量**：单人一路、批量一路各写一份校验，
      迟早分叉。两条都必须落到同一个 `set_monthly_quota`。
   4. **改完不刷新**：PATCH 返回旧行，前端表格还显示 100。

★ 硬约束：造数与非幂等写入全在会回滚的事务里，跑完库里逐字段不变。

运行：

    python scripts/verify_batch_d_quota.py
"""

from __future__ import annotations

import os
import sys
import uuid
from decimal import Decimal

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\scripts")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402
from django.db.models import Sum  # noqa: E402

PASS = 0
FAIL: list[str] = []
SKIP: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✓ {label}" + (f"（{detail}）" if detail else ""))
    else:
        FAIL.append(f"{label} —— {detail}")
        print(f"  ✗ {label} —— {detail}")


def main() -> int:
    from rest_framework.test import APIClient

    from apps.accounts.models import Role, User
    from apps.billing import services
    from apps.billing.models import CreditAccount, CreditLedger
    from apps.billing.pricing import QUANT, quota_for_role
    from apps.billing.selectors import account_list, month_usage_map
    from apps.common.exceptions import ValidationFailed

    db = connection.settings_dict
    print(f"库：{db['HOST']}:{db['PORT']}/{db['NAME']}")

    admin = (
        User._base_manager.filter(
            role=Role.ORG_ADMIN, org_id=1, deleted_at__isnull=True
        ).order_by("id").first()
    )
    if admin is None:
        print("✗ 没有机构管理员账号（org=1）")
        return 1
    teacher = (
        User._base_manager.filter(
            role=Role.TEACHER, org_id=1, deleted_at__isnull=True
        ).exclude(pk=admin.pk).order_by("id").first()
    )
    if teacher is None:
        print("✗ 没有教师账号（org=1）")
        return 1
    print(f"管理员：{admin.username}（id={admin.pk}）"
          f" / 教师：{teacher.username}（id={teacher.pk}）")

    role_default = quota_for_role(Role.TEACHER, org=admin.org)
    print(f"角色默认月配额：{role_default}")

    before = {
        "accounts": CreditAccount.objects.count(),
        "ledgers": CreditLedger.objects.count(),
        "users": User._base_manager.count(),
    }

    ca = APIClient()
    ca.force_authenticate(user=admin)
    ct = APIClient()
    ct.force_authenticate(user=teacher)

    # ══════════════════════════════════════════════════════════
    #  1. 配额三态：未设 / 0 / 正数
    # ══════════════════════════════════════════════════════════
    print("\n── 配额三态（未设 / 0 / 200） ──")

    with transaction.atomic():
        uname = f"zf_d_{uuid.uuid4().hex[:8]}"
        u = User._base_manager.create(
            org_id=1, username=uname, real_name="配额验收临时教师",
            role=Role.TEACHER, is_active=True,
        )
        # 给一个可识别的初始余额：证明改配额不动余额
        acc = services.set_monthly_quota(
            org_id=1, user_id=u.pk, quota=None, operator_id=admin.pk
        )
        check("新建账户 monthly_quota 为空（= 按角色默认）",
              acc.monthly_quota is None, str(acc.monthly_quota))

        eff0 = services.effective_quota(acc, Role.TEACHER, org=admin.org)
        check("未设配额时 effective_quota == 角色默认",
              eff0 == role_default, f"{eff0} vs {role_default}")

        acc = services.set_monthly_quota(
            org_id=1, user_id=u.pk, quota=Decimal("200"), operator_id=admin.pk
        )
        check("设 200 后 monthly_quota 落库", acc.monthly_quota == Decimal("200"),
              str(acc.monthly_quota))
        check("设 200 后 effective_quota == 200",
              services.effective_quota(acc, Role.TEACHER, org=admin.org)
              == Decimal("200"))
        check("改配额不写流水（账本只记真实变动）",
              CreditLedger.objects.for_org(1).filter(user_id=u.pk).count() == 0,
              f"{CreditLedger.objects.for_org(1).filter(user_id=u.pk).count()} 条")

        # ★★ 本批次最关键的一条：0 不能被 `or` 吃掉
        acc = services.set_monthly_quota(
            org_id=1, user_id=u.pk, quota=Decimal("0"), operator_id=admin.pk
        )
        eff_zero = services.effective_quota(acc, Role.TEACHER, org=admin.org)
        check("设 0 后 effective_quota 真的是 0（不回落到角色默认）",
              eff_zero == Decimal("0"),
              f"实际 {eff_zero}，角色默认 {role_default}")

        # ══════════════════════════════════════════════════════
        #  2. 发放：按配额，不按角色默认
        # ══════════════════════════════════════════════════════
        print("\n── 发放月配额（grant_monthly） ──")

        period = "2099-01"

        r_zero = services.grant_monthly(
            org_id=1, period=period, user_ids=[u.pk], operator_id=admin.pk
        )
        check("配额 0 时发放被跳过（不按角色默认发）",
              r_zero["granted_users"] == 0 and r_zero["skipped_users"] == 1,
              f"发 {r_zero['granted_users']} / 跳 {r_zero['skipped_users']}")
        check("配额 0 时账本没有 GRANT 行",
              CreditLedger.objects.for_org(1)
              .filter(user_id=u.pk, direction="GRANT").count() == 0)

        services.set_monthly_quota(
            org_id=1, user_id=u.pk, quota=Decimal("200"), operator_id=admin.pk
        )
        r_ok = services.grant_monthly(
            org_id=1, period=period, user_ids=[u.pk], operator_id=admin.pk
        )
        check("配额 200 时发放金额是 200（不是角色默认）",
              r_ok["granted_users"] == 1
              and r_ok["total_credits"] == "200.0000",
              f"发 {r_ok['total_credits']}，角色默认 {role_default}")
        check("发放明细标注 quota_source=CUSTOM",
              bool(r_ok["details"]) and r_ok["details"][0]["quota_source"] == "CUSTOM",
              str(r_ok["details"][:1]))

        grant_row = (
            CreditLedger.objects.for_org(1)
            .filter(user_id=u.pk, direction="GRANT").first()
        )
        check("余额只由 GRANT 增加 200",
              grant_row is not None
              and grant_row.delta == Decimal("200")
              and grant_row.balance_after == Decimal("200"),
              f"{grant_row.delta if grant_row else None} / "
              f"{grant_row.balance_after if grant_row else None}")

        # 恢复按角色默认
        services.set_monthly_quota(
            org_id=1, user_id=u.pk, quota=None, operator_id=admin.pk
        )
        acc = CreditAccount.objects.for_org(1).get(user_id=u.pk)
        check("设回 null 后 effective 回到角色默认",
              services.effective_quota(acc, Role.TEACHER, org=admin.org)
              == role_default)
        check("配额来回改，余额一直是 200（改配额不碰余额）",
              acc.balance == Decimal("200"), str(acc.balance))

        # ══════════════════════════════════════════════════════
        #  3. 校验：负数 / 别校用户
        # ══════════════════════════════════════════════════════
        print("\n── 参数与归属校验 ──")

        neg_rejected = False
        try:
            services.set_monthly_quota(
                org_id=1, user_id=u.pk, quota=Decimal("-1"), operator_id=admin.pk
            )
        except ValidationFailed:
            neg_rejected = True
        except Exception as exc:  # noqa: BLE001
            neg_rejected = False
            print(f"    （负数抛的不是 ValidationFailed：{type(exc).__name__}）")
        check("负数配额被拒（不夹到 0）", neg_rejected)

        other_user = (
            User._base_manager.filter(org_id__isnull=False)
            .exclude(org_id=1).order_by("id").first()
        )
        if other_user is None:
            SKIP.append("库里没有第二个机构的账号，跳过「别校用户」一条")
        else:
            other_rejected = False
            try:
                services.set_monthly_quota(
                    org_id=1, user_id=other_user.pk,
                    quota=Decimal("1"), operator_id=admin.pk,
                )
            except ValidationFailed:
                other_rejected = True
            check("给别机构的账号设配额 → 拒", other_rejected,
                  f"目标 org={other_user.org_id}")

        # ══════════════════════════════════════════════════════
        #  4. 接口：权限 + 返回新值
        # ══════════════════════════════════════════════════════
        print("\n── 接口（PATCH） ──")

        r = ct.patch(
            f"/api/v1/billing/org/accounts/{u.pk}/",
            {"monthly_quota": "300"}, format="json",
        )
        check("教师调 PATCH 配额 → 403", r.status_code == 403,
              f"HTTP {r.status_code}")

        r = ca.patch(
            f"/api/v1/billing/org/accounts/{u.pk}/",
            {"monthly_quota": "300"}, format="json",
        )
        body = r.json() if r.status_code < 400 else {}
        row = (body.get("data") or {}) if isinstance(body, dict) else {}
        check("管理员 PATCH 单人 → 200", r.status_code == 200,
              f"HTTP {r.status_code} {str(body)[:120]}")
        check("PATCH 返回的是**新**配额（不是旧值）",
              row.get("monthly_quota") == "300.0000"
              and row.get("effective_quota") == "300.0000",
              f"monthly={row.get('monthly_quota')} "
              f"effective={row.get('effective_quota')}")

        r = ca.patch(
            "/api/v1/billing/org/accounts/",
            {"monthly_quota": None}, format="json",
        )
        check("批量 PATCH 不给范围 → 400（不猜「全部」）",
              r.status_code == 400, f"HTTP {r.status_code}")

        # ★ 批量只动 TEACHER，不能把 ORG_ADMIN 也改了
        admin_acc_before = CreditAccount.objects.for_org(1).filter(
            user_id=admin.pk).values_list("monthly_quota", flat=True).first()

        r = ca.patch(
            "/api/v1/billing/org/accounts/",
            {"monthly_quota": "150", "user_ids": [u.pk]}, format="json",
        )
        body = r.json() if r.status_code < 400 else {}
        data = (body.get("data") or {}) if isinstance(body, dict) else {}
        check("批量 PATCH 指定 user_ids → 200 且 count=1",
              r.status_code == 200 and data.get("updated_count") == 1,
              f"HTTP {r.status_code} {str(data)[:120]}")

        r = ca.patch(
            "/api/v1/billing/org/accounts/",
            {"monthly_quota": "150", "apply_all_teachers": True}, format="json",
        )
        body = r.json() if r.status_code < 400 else {}
        data = (body.get("data") or {}) if isinstance(body, dict) else {}
        admin_acc_after = CreditAccount.objects.for_org(1).filter(
            user_id=admin.pk).values_list("monthly_quota", flat=True).first()
        check("apply_all_teachers 只改教师，管理员配额不变",
              r.status_code == 200 and admin_acc_before == admin_acc_after,
              f"管理 {admin_acc_before} → {admin_acc_after}")
        check("apply_all_teachers 至少改了 1 个教师",
              (data.get("updated_count") or 0) >= 1,
              f"count={data.get('updated_count')}")

        # ══════════════════════════════════════════════════════
        #  5. 账户列表：四件事齐了，且已用与账本同源
        # ══════════════════════════════════════════════════════
        print("\n── 账户概览（余额 / 配额 / 来源 / 已用） ──")

        rows = account_list(1, period=period)
        mine = next((x for x in rows if x["user_id"] == u.pk), None)
        check("账户列表包含该教师", mine is not None)
        if mine is not None:
            check("列表带 monthly_quota / effective_quota / quota_source / month_used",
                  all(k in mine for k in (
                      "monthly_quota", "effective_quota",
                      "quota_source", "month_used")),
                  str(sorted(mine.keys())))
            check("列表里 quota_source=CUSTOM（有人手动设过）",
                  mine["quota_source"] == "CUSTOM", str(mine["quota_source"]))
            check("quota_source 与「是否显式设过」一致（不是猜的）",
                  (mine["quota_source"] == "CUSTOM")
                  == (mine["monthly_quota"] is not None))

        # 本月已用 == 账本净额的负数（同源），且不算 GRANT
        usage = month_usage_map(1, period).get(u.pk, Decimal("0"))
        net = (
            CreditLedger.objects.for_org(1)
            .filter(user_id=u.pk, period=period,
                    direction__in=["HOLD", "SETTLE", "REFUND"])
            .aggregate(s=Sum("delta"))
        )["s"] or Decimal("0")
        check("本月已用 == 账本三段式净额取负（同源）",
              usage == max(-net, Decimal("0")),
              f"已用 {usage} / 净额 {net}")

        # 池账户（user 为空）不应有配额语义
        pool = next((x for x in rows if x["user_id"] is None), None)
        if pool is None:
            SKIP.append("没有机构池账户，跳过「池账户无配额」一条")
        else:
            check("机构池账户 effective_quota 为 None（不参与月配额）",
                  pool["effective_quota"] is None,
                  str(pool["effective_quota"]))

        # ── 回滚 ──
        transaction.set_rollback(True)

    after = {
        "accounts": CreditAccount.objects.count(),
        "ledgers": CreditLedger.objects.count(),
        "users": User._base_manager.count(),
    }
    check("事务回滚：账户/流水/账号数量不变", before == after,
          f"{before} → {after}")

    print()
    print(f"通过 {PASS} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
    for f in FAIL:
        print(" - 失败：", f)
    for s in SKIP:
        print(" - 跳过：", s)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
