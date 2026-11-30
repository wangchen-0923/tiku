"""把「无主」的题库与试卷归到学校账户名下（2026-11-22）。

═══════════════════════════════════════════════════════════════════
 为什么需要它
═══════════════════════════════════════════════════════════════════

本项目的口径（见 `apps/common/scoping.py` 模块头，2026-10-21 定稿）是：

    **教师是「数据的主人」，不是「学校数据的使用者」**
    —— 试卷、题目只看 `created_by=自己`。

但库里 1947 道已审核题与 38 道草稿题的 `created_by` 是 **NULL**
（早期脚本导入，没有创建者）。收窄到「只看自己的」之后，
这些题**谁都看不见**：教师看不到（不是他建的），
学校账户也看不到（不是他建的）。结果是题库整片空掉、组卷无题可选。

所以必须先把这批内容落到一个明确的主人名下 —— 学校账户
（`ORG_ADMIN`）。之后：

  · 学校账户能看见、能维护它们（离职移交、纠错本来就该他管）
  · 教师看不见，但需要时从「公共题库」下载到本校私有库
    （上传 → 审核 → 全校可见，那条路可追溯、可下架）

═══ 与 `scope_owned_or_public` 的关系 ═══

那个函数把「无主」当公共放行，所以这批题以前是全校可见的 ——
但它同时把「可写」也放开了（写端点当时不校验 created_by）。
本脚本是该函数退役的**数据前提**：先把归属补齐，再收窄可见性。

═══════════════════════════════════════════════════════════════════
 用法
═══════════════════════════════════════════════════════════════════

    # 先看会改什么（不改库）
    python scripts/migrate_content_to_school_account.py --dry-run

    # 真正执行
    python scripts/migrate_content_to_school_account.py

    # 指定机构与接收人（默认 org=1、该机构第一个 ORG_ADMIN）
    python scripts/migrate_content_to_school_account.py --org 1 \\
        --to-username admin

★★ 三条硬约束（踩过坑，别简化）：

  1. **幂等**：只动 `created_by IS NULL` 的行。跑第二次是 0 条，
     不会把教师个人的题也划走。
  2. **不猜接收人**：机构里没有 `ORG_ADMIN` 就**直接报错退出**，
     不退回「随便找个管理员」。归错人的后果是教师永远看不到、
     而学校账户以为没事。
  3. **不按名字找既有实体再批量删**：本脚本只做 UPDATE 归属，
     不删任何东西。软删的行也一起归（否则恢复后又变成无主）。
"""

from __future__ import annotations

import argparse
import os
import sys

BASE = os.environ.get("ZF_PROJECT_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))
# ★ 容器里代码根就是 server 本身（`/app`），没有 `server/` 子目录；
#   本机则是 `<项目根>/server`。两种都支持，否则同一个脚本
#   「本地能跑、进容器就 ImportError」——那种错要到线上才发现。
SERVER = os.path.join(BASE, "server")
if not os.path.isdir(SERVER):
    SERVER = BASE
sys.path.insert(0, SERVER)
sys.path.insert(0, os.path.join(BASE, ".devdeps"))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db.models import Count  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.paper.models import Paper  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402


def _pick_target(org_id: int, username: str | None) -> User:
    """找到接收归属的学校账户。找不到就报错，不猜。"""
    qs = User.objects.filter(
        org_id=org_id,
        deleted_at__isnull=True,
        role__in=[Role.ORG_ADMIN, Role.PLATFORM_ADMIN],
    )
    if username:
        qs = qs.filter(username=username)

    users = list(qs.order_by("id")[:2])
    if not users:
        raise SystemExit(
            f"✗ 机构 {org_id} 里没有 ORG_ADMIN/PLATFORM_ADMIN 账号"
            f"{f'（username={username}）' if username else ''}。\n"
            f"  先确认该机构的学校账户，再重跑；脚本不会替你猜一个接收人。"
        )
    if not username and len(users) > 1:
        names = ", ".join(u.username for u in users)
        print(f"! 机构 {org_id} 有多个学校账户（{names}），"
              f"取第一个 id 最小的；要指定请传 --to-username")
    return users[0]


def main() -> int:
    ap = argparse.ArgumentParser(description="把无主题/卷归到学校账户名下")
    ap.add_argument("--org", type=int, default=1, help="机构 id（默认 1）")
    ap.add_argument("--to-username", default=None,
                    help="接收归属的学校账户用户名（默认该机构第一个 ORG_ADMIN）")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不改库")
    args = ap.parse_args()

    target = _pick_target(args.org, args.to_username)
    print(f"接收归属：{target.username}（id={target.id}, role={target.role}, "
          f"org={target.org_id}）")

    # ★★ 必须走 `with_deleted()`（2026-11-23 实测踩到）：
    #
    #   本脚本的头注释承诺「软删的行也一起归（否则恢复后又变成无主）」，
    #   但原来用的是 `Question.objects`——`OrgScopedManager.get_queryset()`
    #   默认 `filter(deleted_at__isnull=True)`，**软删行一条都取不到**。
    #   结果：正文里 1992 条归得干净，剩下 69 条软删的重测题仍是 NULL，
    #   而后面的 `0015` 迁移要加 NOT NULL 约束，被这 69 条挡住才暴露。
    #
    #   ★ 这类「注释承诺 A、代码实现 B」的偏差不会报错：
    #     没加约束之前，谁也不会去看软删行的 created_by。
    q_orphan = Question.objects.with_deleted().filter(
        org_id=args.org, created_by__isnull=True)
    p_orphan = Paper.objects.with_deleted().filter(
        org_id=args.org, created_by__isnull=True)

    # 统计口径与 `*_orphan` 保持一致（都含软删），否则
    # 「共 2004 条，其中无主 1992 条」会让 69 条去向不明。
    q_total = Question.objects.with_deleted().filter(org_id=args.org).count()
    p_total = Paper.objects.with_deleted().filter(org_id=args.org).count()

    print(f"\n题目：共 {q_total} 条，其中无主 {q_orphan.count()} 条")
    print(f"试卷：共 {p_total} 份，其中无主 {p_orphan.count()} 份")

    # 按状态拆开打印：已审核和草稿混在一起看会误判影响面
    for status, n in (q_orphan.values("status").order_by()
                      .annotate(__c=Count("id"))
                      .values_list("status", "__c")):
        print(f"    · {status}: {n}")

    if args.dry_run:
        print("\n[dry-run] 未改动任何数据。去掉 --dry-run 才会执行。")
        return 0

    if not q_orphan.exists() and not p_orphan.exists():
        print("\n✓ 没有无主内容，无需迁移（脚本是幂等的，可以放心重跑）")
        return 0

    qn = q_orphan.update(created_by=target)
    pn = p_orphan.update(created_by=target)
    print(f"\n✓ 已迁移：题目 {qn} 条、试卷 {pn} 份 → {target.username}")

    # 迁移后必须复核：UPDATE 的返回值可能与预期不符（例如被软删过滤掉）
    # ★ 复核同样要 `with_deleted()`：用过滤后的 manager 复核，
    #   软删的残留永远查不出来，这条复核就成了假绿。
    left_q = Question.objects.with_deleted().filter(
        org_id=args.org, created_by__isnull=True).count()
    left_p = Paper.objects.with_deleted().filter(
        org_id=args.org, created_by__isnull=True).count()
    print(f"复核：剩余无主 题目 {left_q} 条 / 试卷 {left_p} 份")
    if left_q or left_p:
        print("✗ 仍有残留，请检查是否有其他机构的同名数据")
        return 1

    print(f"复核：{target.username} 名下现有题目 "
          f"{Question.objects.with_deleted().filter(created_by=target).count()} 条、"
          f"试卷 {Paper.objects.with_deleted().filter(created_by=target).count()} 份")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
