"""批次 B 验收：资产管理（D1）+ 课程共享审核（B5 / D3）。

★★ 这个脚本防的是两类「接口 200 但内容是错的」：

   1. **资产页的计数**。`teachers/` 里的 `question_count` 与
      `teachers/{id}/questions/` 的 `total` 是两条代码路径
      （一个 `Coalesce(Subquery)`、一个 `paginate_queryset`）。
      一旦漂移，页面只是「数字对不上」，没有任何报错。

   2. **跨机构审核的死路**。系统管理员（`org` 为空）在待审队列里
      能看到跨校提交，但审核接口若直接用 `_org_id(request)`，
      点「通过」会 403「当前账号未绑定机构」——
      报的还是跟他正在做的事毫不相干的错。

★ 硬约束：**不写脏数据**。所有造数都在一个会 `set_rollback(True)` 的
  事务里完成，跑完库里与跑之前逐字段相同。资产页那部分全是 GET，
  本来就不落库。

运行（后端在线、与后端同库）：

    python scripts/verify_batch_b_assets.py
"""

from __future__ import annotations

import json
import os
import sys
import types
import urllib.error
import urllib.request
import uuid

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

from _devcreds import admin_login, sysadmin_login  # noqa: E402

BASE = os.environ.get("ZF_API_BASE", "http://127.0.0.1:8001")
PASS = 0
FAIL: list[str] = []
SKIP: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL.append(label)
        print(f"  ✗ {label}{('  —— ' + detail) if detail else ''}")


def skip(label: str, why: str) -> None:
    """★ 前提不具备就**显式跳过并写原因**，不许 `check(True)` 顶替。"""
    SKIP.append(label)
    print(f"  [SKIP] {label} —— {why}")


def call(path: str, *, method: str = "GET", body=None, token: str = ""):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Accept", "application/json")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, data, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, {"raw": raw[:300]}


def login(creds: dict[str, str]) -> tuple[int, str]:
    st, data = call("/api/v1/auth/login/", method="POST", body=creds)
    tok = (data.get("data") or {}).get("access_token", "")
    return st, tok


# ══════════════════════════════════════════════════════════════
#  一、资产页（只读，全部 GET）
# ══════════════════════════════════════════════════════════════
def part_assets(admin_token: str, teacher_token: str) -> None:
    from apps.accounts.models import Role, User
    from apps.common.scoping import Scope, scope_of

    print("\n[一] 资产管理（D1）：只列教师、只读、计数与列表同源")

    st, _ = call("/api/v1/admin/assets/teachers/")
    check("未登录访问教师资产列表 → 401", st == 401, f"实际 {st}")

    if teacher_token:
        st, body = call("/api/v1/admin/assets/teachers/", token=teacher_token)
        check("教师访问资产页 → 403", st == 403,
              f"实际 {st}：{body.get('message') or body.get('code')}")
    else:
        skip("教师访问资产页 → 403", "缺少教师账号口令，无法登录")

    st, body = call("/api/v1/admin/assets/teachers/?page_size=50",
                    token=admin_token)
    rows = (body.get("data") or {}).get("items") or []
    check("管理员访问教师资产列表 → 200", st == 200, f"实际 {st}")
    if not rows:
        skip("计数与列表同源", "本校没有教师账号")
        return

    # ★ 五个计数都必须是**数字**。null 的表现是前端整列「—」，
    #   而接口 200 —— 这个坑踩过（Subquery 无行时返回 NULL）。
    nulls = [r["username"] for r in rows
             if any(r.get(k) is None for k in (
                 "question_count", "paper_count", "assignment_count",
                 "course_count", "classroom_count"))]
    check("每行五个计数都不是 null", not nulls, f"为 null 的行：{nulls[:5]}")

    # 挑一位有题的教师，核对「列表行里的计数 == 明细接口的 total」
    target = next((r for r in rows if r.get("question_count")), None)
    if target is None:
        skip("计数与列表同源", "没有一位教师名下有题目")
        return

    st, body = call(
        f"/api/v1/admin/assets/teachers/{target['id']}/questions/?page_size=1",
        token=admin_token)
    total = (body.get("data") or {}).get("total")
    check(f"「{target['username']}」列表计数 == 题目接口 total",
          total == target["question_count"],
          f"列表 {target['question_count']} / 明细 {total}")

    st, body = call(f"/api/v1/admin/assets/teachers/{target['id']}/",
                    token=admin_token)
    data = body.get("data") or {}
    check("单教师汇总 → 200 且 readonly=true",
          st == 200 and data.get("readonly") is True, f"实际 {st} / {data}")
    check("汇总里的题目数与列表一致",
          (data.get("counts") or {}).get("questions") == target["question_count"],
          f"{data.get('counts')} vs {target['question_count']}")

    # 只允许指向**教师**：管理员自己不行（404，不暴露「存在」）
    org_id = User._base_manager.filter(pk=target["id"]).values_list(
        "org_id", flat=True).first()
    admin_row = User._base_manager.filter(
        org_id=org_id, role=Role.ORG_ADMIN, deleted_at__isnull=True).first()
    if admin_row is not None:
        st, _ = call(f"/api/v1/admin/assets/teachers/{admin_row.pk}/",
                     token=admin_token)
        check("指向管理员账号 → 404（只允许教师）", st == 404, f"实际 {st}")
    else:
        skip("指向管理员账号 → 404", "本校没有 ORG_ADMIN 账号")

    # 只读：资产页不该有任何写入口。写一下看它是不是 405。
    st, _ = call("/api/v1/admin/assets/teachers/", method="POST",
                 body={"x": 1}, token=admin_token)
    check("资产列表不接受 POST → 405", st == 405, f"实际 {st}")

    # 系统管理员没有机构：带 org 的接口对它应当 403（不是 500 / 空列表）
    st, sys_tok = login(sysadmin_login())
    if st == 200 and sys_tok:
        st, body = call("/api/v1/admin/assets/teachers/", token=sys_tok)
        check("系统管理员（无机构）访问资产页 → 403", st == 403,
              f"实际 {st}：{body.get('message') or body.get('code')}")
    else:
        skip("系统管理员访问资产页 → 403", "系统管理员登录失败")

    _ = (Scope, scope_of)


# ══════════════════════════════════════════════════════════════
#  二、提交 → 审核（事务内造数，跑完回滚）
# ══════════════════════════════════════════════════════════════
def part_review() -> None:
    from apps.accounts.models import Role, User
    from apps.knowledge.models import (
        Course, KnowledgeReviewStatus, KnowledgeScope,
    )
    from apps.knowledge.mount import (
        pending_review_qs, review_course_public, submit_course_to_public,
    )
    from apps.knowledge.services import KnowledgeTreeService
    from apps.knowledge.views import _course_counts, _review_org_id

    print("\n[二] 课程提交公共库 → 审核（造数在事务内，结束回滚）")

    teacher = User._base_manager.filter(
        org_id=1, role=Role.TEACHER, deleted_at__isnull=True).first()
    admin = User._base_manager.filter(
        org_id=1, role=Role.ORG_ADMIN, deleted_at__isnull=True).first()
    sysadmin = User._base_manager.filter(
        role=Role.PLATFORM_ADMIN, deleted_at__isnull=True).first()
    if teacher is None or admin is None:
        skip("提交/审核全流程", "缺少机构 1 的教师或 ORG_ADMIN 账号")
        return

    org_id = int(teacher.org_id)
    tag = uuid.uuid4().hex[:6].upper()

    def build_course(code: str) -> Course:
        c = KnowledgeTreeService.create_course(
            org_id=org_id, name=f"验收自建课 {tag}", code=code,
            created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        ch = KnowledgeTreeService.create_chapter(
            org_id=org_id, course_id=c.pk, seq=1, name="验收项目一")
        tk = KnowledgeTreeService.create_task(
            org_id=org_id, chapter_id=ch.pk, seq=1, name="验收任务一")
        KnowledgeTreeService.create_node(
            org_id=org_id, task_id=tk.pk, name="验收知识点一", seq_in_task=1)
        return c

    with transaction.atomic():
        # ── 0. 计数子查询 == 直接 count（资产页那五个数就是这么来的）──
        from apps.common.views_assets import _course_count_subquery

        src0 = build_course(f"ZFV{tag}0")
        annotated = (
            User._base_manager.filter(pk=teacher.pk)
            .annotate(c=_course_count_subquery(org_id))
            .values_list("c", flat=True).first()
        )
        direct = Course._base_manager.filter(
            org_id=org_id, created_by_id=teacher.pk,
            deleted_at__isnull=True).count()
        check("计数子查询 == 直接 count（含 Coalesce 不为 null）",
              annotated == direct and annotated is not None,
              f"子查询 {annotated} / 直接 {direct}")
        # ★ 不删 src0：整段事务会回滚，删它反而可能触发软删的额外语义。
        _ = src0

        # ── 1. 教师提交 ──
        src = build_course(f"ZFV{tag}A")
        submitted = submit_course_to_public(
            org_id=org_id, course_id=src.pk, user=teacher)
        check("提交后状态 = PENDING",
              submitted.review_status == KnowledgeReviewStatus.PENDING,
              submitted.review_status)
        check("提交后出现在待审队列",
              pending_review_qs(org_id).filter(pk=src.pk).exists())
        # 幂等：再提交一次不报错、不刷新状态
        again = submit_course_to_public(
            org_id=org_id, course_id=src.pk, user=teacher)
        check("重复提交幂等（仍是 PENDING）",
              again.review_status == KnowledgeReviewStatus.PENDING)

        # ── 2. 学校平台账户审核通过 ──
        res = review_course_public(
            org_id=org_id, course_id=src.pk, reviewer=admin, approve=True)
        pub_id = res.get("public_course_id")
        check("审核通过后产生了公共副本", bool(pub_id) and res.get("approved") is True,
              str(res))
        check("公共副本复制了整棵树（1 项目 / 1 任务 / 1 知识点）",
              (res.get("chapters"), res.get("tasks"), res.get("nodes")) == (1, 1, 1),
              f"实际 {res.get('chapters')}/{res.get('tasks')}/{res.get('nodes')}")

        if pub_id:
            pub = Course.objects.filter(pk=pub_id).first()
            check("公共副本 kind=PUBLIC 且已审核",
                  pub is not None
                  and pub.kind == KnowledgeScope.PUBLIC
                  and pub.review_status == KnowledgeReviewStatus.APPROVED,
                  f"{getattr(pub, 'kind', None)} / "
                  f"{getattr(pub, 'review_status', None)}")
            check("公共副本记录了来源课程",
                  pub is not None and pub.source_id == src.pk,
                  f"source_id={getattr(pub, 'source_id', None)} vs {src.pk}")
            check("原课仍归教师（未被改成公共课）",
                  Course.objects.filter(pk=src.pk).values_list(
                      "created_by_id", flat=True).first() == teacher.pk)
        res2 = review_course_public(
            org_id=org_id, course_id=src.pk, reviewer=admin, approve=True)
        check("重复审核幂等（already_published=true）",
              res2.get("already_published") is True, str(res2))

        # ── 3. 系统管理员跨机构审核口径 ──
        if sysadmin is None:
            skip("系统管理员审核口径（_review_org_id）", "没有 PLATFORM_ADMIN 账号")
        else:
            src2 = build_course(f"ZFV{tag}B")
            submit_course_to_public(
                org_id=org_id, course_id=src2.pk, user=teacher)
            fake_req = types.SimpleNamespace(user=sysadmin)
            resolved = _review_org_id(fake_req, src2.pk)
            check("系统管理员审核时机构取自课程本身（不再 403）",
                  resolved == org_id, f"解析出 {resolved}，应为 {org_id}")

            res3 = review_course_public(
                org_id=resolved, course_id=src2.pk, reviewer=sysadmin,
                approve=True)
            check("系统管理员可以通过审核", res3.get("approved") is True,
                  str(res3))
            # ★ 队列里的计数：平台口径下不能是 0/0/0
            counts = _course_counts(None, [int(res3["public_course_id"])])
            got = counts.get(int(res3["public_course_id"]), {})
            check("系统管理员视角的公共课计数不为 0（_course_counts(None)）",
                  got.get("nodes", 0) >= 1, str(got))

        # ★★ 关键：整段回滚。库里与跑之前逐字段相同。
        transaction.set_rollback(True)


def main() -> int:
    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("✗ 本脚本必须连真实 PostgreSQL。")
        return 2
    db = connection.settings_dict
    print(f"库：{db['HOST']}:{db['PORT']}/{db['NAME']}")

    st, admin_token = login(admin_login())
    if st != 200 or not admin_token:
        print(f"✗ 学校平台账户登录失败（HTTP {st}）—— 检查 scripts/.devcreds.local")
        return 1

    # 教师 token：有口令才测「教师访问资产页 403」
    teacher_token = ""
    tname = os.environ.get("ZF_DEV_TEACHER_USERNAME", "")
    tpass = os.environ.get("ZF_DEV_TEACHER_PASSWORD", "")
    if tname and tpass:
        st, teacher_token = login({"username": tname, "password": tpass})
        if st != 200:
            teacher_token = ""

    part_assets(admin_token, teacher_token)
    part_review()

    print()
    print(f"通过 {PASS} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
    for f in FAIL:
        print(" - 失败：", f)
    for s in SKIP:
        print(" - 跳过：", s)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
