"""把「没有题库归属」的题挂回本机构默认私有库（2026-11-22）。

═══════════════════════════════════════════════════════════════════
 为什么需要它
═══════════════════════════════════════════════════════════════════

`Question.bank_id` 语义上非空，但库里存在**空的**（早期演示数据与
脚本生成时没带题库）。服务器实测：活跃题 1988 道，默认题库 1985 道，
**2 道题不在任何题库里**（`19246`【演示·整题】、`19247`【演示·独立题】）。

它们造成的现象很隐蔽：

  · 题库页按「题库」筛选时**看不到**（`bank_id` 不匹配任何库）；
  · 总数却把它们算进去了 —— `QuestionQuerySet.private_only()` 里有一句
    `Q(bank__isnull=True) | Q(bank__kind=PRIVATE)`，空题库被**当作私有**；
  · 于是「题目总数 1988、默认题库 1985、公共库 1」永远差 2 道，找不到。

那句 `bank__isnull=True` 是迁移期的兼容分支，注释里写着
「回填后不该再出现空 `bank_id`」。本脚本就是补这个回填。

═══════════════════════════════════════════════════════════════════
 用法
═══════════════════════════════════════════════════════════════════

    # 先看会改什么（不改库）
    python scripts/fix_orphan_question_bank.py --dry-run

    # 真正执行
    python scripts/fix_orphan_question_bank.py --apply

    # 指定机构
    python scripts/fix_orphan_question_bank.py --org 1 --apply

★★ 三条硬约束：

  1. **幂等**：只动 `bank_id IS NULL` 的行。跑第二次是 0 条。
  2. **连软删的一起补**：只补活跃行的话，恢复一条已删的题又会变回无主。
  3. **不猜主人**：`created_by` 也为空时，机构里必须**恰好一个**平台管理员，
     否则报错退出 —— 归错人的后果是教师看不见、管理员以为没问题。
"""

from __future__ import annotations

import argparse
import os
import sys

BASE = os.environ.get("ZF_PROJECT_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))
# ★ 容器里代码根就是 /app（没有 server/ 子目录），本机是 <项目根>/server。
SERVER = os.path.join(BASE, "server")
if not os.path.isdir(SERVER):
    SERVER = BASE
sys.path.insert(0, SERVER)
sys.path.insert(0, os.path.join(BASE, ".devdeps"))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.accounts.models import Role, User  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionBank,
    QuestionBankKind,
)


def _default_bank(org_id: int) -> QuestionBank:
    """取本机构默认私有库。没有就报错 —— 不替它建一个。"""
    bank = (
        QuestionBank.objects.for_org(org_id)
        .filter(kind=QuestionBankKind.PRIVATE, is_default=True)
        .first()
    )
    if bank is None:
        raise SystemExit(
            f"✗ 机构 {org_id} 没有默认私有库（kind=PRIVATE, is_default=True）。\n"
            f"  该库通常由 `QuestionBankService.ensure_default_bank()` 在首次建题时创建；\n"
            f"  请先确认机构配置，脚本不会替你新建题库。"
        )
    return bank


def _platform_admin(org_id: int) -> User | None:
    """`created_by` 为空时需要的接收人：必须唯一，否则返回 None 由调用方报错。"""
    users = list(
        User.objects.filter(
            org_id=org_id,
            deleted_at__isnull=True,
            role__in=[Role.ORG_ADMIN, Role.PLATFORM_ADMIN],
        ).order_by("id")[:2]
    )
    if len(users) != 1:
        return None
    return users[0]


def main() -> int:
    ap = argparse.ArgumentParser(description="把无题库归属的题挂回默认私有库")
    ap.add_argument("--org", type=int, default=None,
                    help="只处理某机构（默认处理全部机构）")
    ap.add_argument("--apply", action="store_true",
                    help="真正写库；不加只报告")
    # ★ `--dry-run` 与「不加 --apply」等价，只为让习惯写它的调用方（与本项目
    #   其它迁移脚本）不必记两套参数；`--apply --dry-run` 同时给时报错。
    ap.add_argument("--dry-run", action="store_true",
                    help="只报告不改库（默认行为，显式写出亦可）")
    args = ap.parse_args()
    if args.apply and args.dry_run:
        ap.error("--apply 与 --dry-run 不能同时给")

    orgs = (
        [args.org] if args.org
        else sorted(set(
            # ★ 必须 `.order_by()` 清掉 `Question.Meta.ordering` 再 `distinct()`：
            #   否则 SQL 会带上排序列（`SELECT DISTINCT org_id, id ...`），
            #   去重失效、同一机构返回多行，脚本会把同一批题处理两遍。
            #   这正是缺陷 V-165 的同一族（`distinct()` 与 `Meta.ordering` 冲突，
            #   两边都不报错，只是"多"）。
            Question._base_manager.filter(bank__isnull=True)
            .order_by().values_list("org_id", flat=True).distinct()
        ))
    )
    if not orgs:
        print("✓ 没有 `bank_id` 为空的题，无需处理")
        return 0

    total_fixed = 0
    for org_id in orgs:
        if not org_id:
            print("! 存在 org_id 为空的题，跳过（无法确定默认题库）")
            continue

        bank = _default_bank(int(org_id))
        qs = Question._base_manager.filter(org_id=org_id, bank__isnull=True)
        rows = list(
            qs.order_by("id").values_list(
                "id", "created_by_id", "status", "stem_text", "deleted_at")
        )
        if not rows:
            continue

        print(f"\n机构 {org_id} → 默认私有库 #{bank.id}「{bank.name}」")
        print(f"  待挂接 {len(rows)} 道：")
        for qid, owner_id, status, stem, deleted in rows:
            flag = "（已删）" if deleted else ""
            head = (stem or "").replace("\n", " ")[:40]
            print(f"    #{qid} owner={owner_id} {status} {flag} {head}")

        need_owner = [r for r in rows if r[1] is None]
        owner = None
        if need_owner:
            owner = _platform_admin(int(org_id))
            if owner is None:
                raise SystemExit(
                    f"✗ 机构 {org_id} 有 {len(need_owner)} 道题的 `created_by` 为空，"
                    f"但该机构的平台管理员不是恰好一个。\n"
                    f"  请先定下接收账号再重跑；脚本不会替你猜归属。"
                )
            print(f"  其中 {len(need_owner)} 道无创建人 → 归 {owner.username}"
                  f"（id={owner.id}）")

        if not args.apply:
            print("  （dry-run，未写库）")
            continue

        updated = qs.update(bank_id=bank.id)
        if owner is not None:
            updated_owner = Question._base_manager.filter(
                org_id=org_id, bank_id=bank.id, created_by__isnull=True,
            ).update(created_by=owner)
            print(f"  已挂接 {updated} 道，其中 {updated_owner} 道补了创建人")
        else:
            print(f"  已挂接 {updated} 道")
        total_fixed += updated

    if args.apply:
        left = Question._base_manager.filter(bank__isnull=True).count()
        print(f"\n✓ 本次处理 {total_fixed} 道；库内剩余 `bank_id` 为空：{left} 道")
        if left:
            return 1
    else:
        print("\n（dry-run 结束；确认无误后加 --apply）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
