#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""清理测试残留（软删，可回滚）。

清单来源（2026-11-22 服务器实测）：
  ① 端到端测试账号 `e2e-teacher-*`（5 个）及其名下试卷/作业；
  ② 平台管理员（admin）名下标题含「测试」的作业，及其扫描批次与答题卡。

★ 一律**软删**（`deleted_at` 置时间），不做物理删除。
★ 幂等：重复执行只处理「还没删的」，第二次跑应全部跳过。
★ 默认 dry-run，必须显式 `--apply` 才写库。

★ 答题卡为什么不在本脚本里删：
  `ScanBatch` / `ScanCard` 没有软删字段，物理删不可回滚。
  作业软删后，`ScanCardSelector` 的取数口径必须排除「作业已删」的卡
  —— 这条口径本身就是缺陷（删了作业，卡还赖在待办里），已在 selector 修。

用法：
    python cleanup_test_residue.py                # 只看清单
    python cleanup_test_residue.py --apply        # 真删（软删）
    python cleanup_test_residue.py --apply --undo # 反向：把本脚本删过的恢复
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/app")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.assignment.models import Assignment  # noqa: E402
from apps.omr.models import ScanBatch, ScanCard  # noqa: E402
from apps.paper.models import Paper  # noqa: E402


# ★ 按用户名精确匹配，不按模糊规则批量——避免误伤后来新建的账号。
TEST_USERNAMES = [
    "e2e-teacher-735121",
    "e2e-teacher-380856",
    "e2e-teacher-180545",
    "e2e-teacher-340915",
    "e2e-teacher-049994",
]

# ★ 平台管理员名下标题带「测试」的作业。按 id 精确列出，
#   每一条都是 2026-11-22 实测确认的测试残留。
#   · 333/353/356/362 —— 早期空壳作业（0 批次 0 卡），只是列表里的噪音；
#   · 399/400/428     —— 「测试1019/10192/1020」，挂着 5 个 WAITING_REVIEW 批次
#                        （首页那 8 张待仲裁卡就来自这里）。
# ★ **3277 不在此列**：标题是「测试1020 · 新批改方案裁剪副本（验收专用）」，
#   是批改方案验收留下的对照数据，刻意保留。
ADMIN_TEST_ASSIGNMENT_IDS = [333, 353, 356, 362, 399, 400, 428]


def _print_db() -> None:
    s = connection.settings_dict
    print(f"DB: {s['HOST']}:{s['PORT']}/{s['NAME']}")


def _describe(users, papers, assignments) -> None:
    print("\n── ① 测试账号 ──")
    if not users:
        print("  （无）")
    for u in users:
        n_p = Paper._base_manager.filter(
            created_by=u, deleted_at__isnull=True).count()
        n_a = Assignment._base_manager.filter(
            created_by=u, deleted_at__isnull=True).count()
        print(f"  #{u.id:<6} {u.username:<22} 试卷 {n_p:>2}  作业 {n_a:>2}")

    print("\n── ② admin 名下测试作业 ──")
    if not assignments:
        print("  （无）")
    for a in assignments:
        n_b = ScanBatch.objects.filter(assignment=a).count()
        n_c = ScanCard.objects.filter(
            scan_batch__assignment=a).count()
        print(f"  #{a.id:<6} {a.title[:26]:<28} 批次 {n_b:>2}  卡 {n_c:>3}")

    print("\n── ③ 关联试卷 ──")
    if not papers:
        print("  （无）")
    for p in papers:
        print(f"  #{p.id:<6} {p.title[:26]:<28} 创建人 #{p.created_by_id}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库；不加只打印")
    ap.add_argument("--undo", action="store_true",
                    help="恢复：把本清单内的行 deleted_at 清空")
    args = ap.parse_args()

    _print_db()

    users = list(User._base_manager.filter(
        username__in=TEST_USERNAMES, deleted_at__isnull=True))
    # 这些账号名对应的 id 可能变过，用 username 定位、id 兜底打印
    user_ids = [u.id for u in users]

    assignments = list(Assignment._base_manager.filter(
        id__in=ADMIN_TEST_ASSIGNMENT_IDS, deleted_at__isnull=True))
    # ★ 只收平台管理员名下的，避免 id 复用撞上别人的数据
    assignments = [a for a in assignments if a.created_by_id == 1]

    papers = list(Paper._base_manager.filter(
        created_by_id__in=user_ids, deleted_at__isnull=True))
    # 测试账号的作业（不按 id 硬编码，因为 4 个账号各 1 份）
    user_assignments = list(Assignment._base_manager.filter(
        created_by_id__in=user_ids, deleted_at__isnull=True))

    _describe(users, papers, assignments)
    if user_assignments:
        print("\n── ④ 测试账号名下作业 ──")
        for a in user_assignments:
            n_c = ScanCard.objects.filter(scan_batch__assignment=a).count()
            print(f"  #{a.id:<6} {a.title[:26]:<28} 卡 {n_c:>3}")

    total_papers = papers + list(Paper._base_manager.filter(
        created_by__in=users, deleted_at__isnull=True))
    total_assignments = assignments + user_assignments

    print(f"\n合计：账号 {len(users)}，试卷 {len(papers)}，"
          f"作业 {len(total_assignments)}")

    if not args.apply:
        print("\n[dry-run] 未写入。确认无误后加 --apply。")
        return 0

    now = timezone.now()
    with transaction.atomic():
        if args.undo:
            Paper._base_manager.filter(
                id__in=[p.id for p in papers]).update(deleted_at=None)
            Assignment._base_manager.filter(
                id__in=[a.id for a in total_assignments]).update(deleted_at=None)
            User._base_manager.filter(
                id__in=[u.id for u in users]).update(deleted_at=None)
            print(f"\n[undo] 恢复 账号{len(users)} 试卷{len(papers)} "
                  f"作业{len(total_assignments)}")
            return 0

        n_p = Paper._base_manager.filter(
            id__in=[p.id for p in papers]).update(
                deleted_at=now, updated_at=now)
        n_a = Assignment._base_manager.filter(
            id__in=[a.id for a in total_assignments]).update(
                deleted_at=now, updated_at=now)
        # ★ 账号最后删：先删资产再删账号，避免中途失败留下「账号没了资产还在」
        ids = [u.id for u in users]
        # ★ 用逐条 save 而不是 update：User 的 deleted_at 变更要过
        #   `SoftDeleteModel.delete()` 的 update_fields 语义，
        #   批量 update 会漏掉 `updated_at`（auto_now 只在 save 时生效）。
        n_u = 0
        for u in users:
            u.delete()
            n_u += 1
        print(f"\n[apply] 软删 账号 {n_u}，试卷 {n_p}，作业 {n_a}")

    # 复验：清理后该清单应为空
    left_users = User._base_manager.filter(
        username__in=TEST_USERNAMES, deleted_at__isnull=True).count()
    left_assign = Assignment._base_manager.filter(
        id__in=ADMIN_TEST_ASSIGNMENT_IDS, deleted_at__isnull=True).count()
    print(f"[verify] 剩余未删：账号 {left_users}，测试作业 {left_assign}")
    if left_users or left_assign:
        print("!! 仍有残留，请检查")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
