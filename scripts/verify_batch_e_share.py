"""验收：批次 E · 公共题库体验（2026-11-23）。

★★ 这个脚本防的是「放开权限时忘了收窄范围」的四类事故，全都不会报错：

   1. **只看本校**变成「看全平台」：学校平台账户进了审核队列，
      看到的是别校提交的题（连同来源校名与提交备注）——
      用本校账号永远测不出来，因为那个账号本来就只有本校数据。
   2. **列表收窄、写端点不收**（V-177 同族）：队列里看不到别校的题，
      但拿 id 直接 POST `/public/{id}/review/` 依然 200 ——
      等于替别人的教学内容背书。
   3. **统计与列表不同源**（V-173 同族）：`stats` 按全局算、
      列表按本机构算，界面就会出现「待审 3、列表 0 条」。
   4. **「我的共享」看不见驳回理由**：教师只看到「已驳回」三个字，
      而理由是 `source_ref.reject_reason` 这个 JSON 键 ——
      键名写错不会抛错，读出来是空串，界面显示「（未填理由）」。

★ 硬约束：造数（第二个机构、账号、题目、公共副本）全在会回滚的事务里，
  跑完库里逐字段不变。

运行：

    python scripts/verify_batch_e_share.py
"""

from __future__ import annotations

import os
import sys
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


def data_of(resp):
    try:
        body = resp.json()
    except Exception:
        return {}
    return (body.get("data") or {}) if isinstance(body, dict) else {}


def main() -> int:
    from rest_framework.test import APIClient

    from apps.accounts.models import Role, User
    from apps.org.models import Org, OrgType
    from apps.questionbank.models import (
        Question,
        QuestionBankKind,
        QuestionStatus,
    )
    from apps.questionbank.services import QuestionBankService

    db = connection.settings_dict
    print(f"库：{db['HOST']}:{db['PORT']}/{db['NAME']}")

    admin = (
        User._base_manager.filter(
            role=Role.ORG_ADMIN, org_id=1, deleted_at__isnull=True
        ).order_by("id").first()
    )
    teachers = list(
        User._base_manager.filter(
            role=Role.TEACHER, org_id=1, deleted_at__isnull=True
        ).order_by("id")[:2]
    )
    if admin is None or len(teachers) < 2:
        print("✗ 需要 1 个机构管理员 + 2 个教师账号（org=1）")
        return 1
    teacher, other_teacher = teachers[0], teachers[1]
    print(f"管理员：{admin.username} / 教师：{teacher.username} / "
          f"同校另一教师：{other_teacher.username}")

    sysadmin = (
        User._base_manager.filter(role=Role.PLATFORM_ADMIN, deleted_at__isnull=True)
        .order_by("id").first()
    )

    before = {
        "orgs": Org.objects.count(),
        "users": User._base_manager.count(),
        "questions": Question.objects.all_orgs().count(),
    }

    with transaction.atomic():
        # ══════════════════════════════════════════════════════
        #  造数：第二个机构 + 它的管理员；本校一道题
        # ══════════════════════════════════════════════════════
        other_org = Org.objects.create(
            name=f"验收临时学校{uuid.uuid4().hex[:6]}",
            short_name="验收", type=OrgType.SCHOOL,
        )
        other_admin = User._base_manager.create(
            org_id=other_org.pk,
            username=f"zf_e_other_{uuid.uuid4().hex[:8]}",
            real_name="别校管理员", role=Role.ORG_ADMIN, is_active=True,
        )

        bank = QuestionBankService.ensure_default_private(
            1, created_by_id=teacher.pk
        )
        stem = f"批次E验收题：齿轮传动的传动比怎么算 {uuid.uuid4().hex[:6]}"
        q = Question.objects.create(
            org_id=1, bank=bank, type="SHORT_ANSWER",
            stem_text=stem, stem_html=f"<p>{stem}</p>",
            stem_hash=uuid.uuid4().hex,
            status=QuestionStatus.DRAFT, created_by_id=teacher.pk,
        )

        sub = QuestionBankService.submit_to_public(
            org_id=1, question_id=q.pk, operator=teacher, note="验收提交",
        )
        pub_id = sub["public_question_id"]
        print(f"本校题 #{q.pk} → 公共副本 #{pub_id}")

        ca = APIClient()
        ca.force_authenticate(user=admin)
        ct = APIClient()
        ct.force_authenticate(user=teacher)
        c2 = APIClient()
        c2.force_authenticate(user=other_teacher)
        co = APIClient()
        co.force_authenticate(user=other_admin)

        # ══════════════════════════════════════════════════════
        #  1. 队列范围：本校看得到，别校看不到
        # ══════════════════════════════════════════════════════
        print("\n── 审核队列范围（D3：本校 / 全平台） ──")

        r = ca.get("/api/v1/questions/public/review-queue/?limit=200")
        ids = [x["id"] for x in data_of(r).get("items", [])]
        check("本校管理员队列里有刚提交的题", pub_id in ids,
              f"HTTP {r.status_code}，队列 {len(ids)} 条")
        check("队列返回的 scope_org_id 是本机构",
              data_of(r).get("scope_org_id") == 1,
              str(data_of(r).get("scope_org_id")))

        r = co.get("/api/v1/questions/public/review-queue/?limit=200")
        other_ids = [x["id"] for x in data_of(r).get("items", [])]
        check("别校管理员的队列里**没有**本校提交的题",
              r.status_code == 200 and pub_id not in other_ids,
              f"HTTP {r.status_code}，别校队列 {len(other_ids)} 条")

        # 别校管理员即使显式传 submitting_org_id=1 也不能越权
        r = co.get("/api/v1/questions/public/review-queue/?limit=200"
                   "&submitting_org_id=1")
        forced_ids = [x["id"] for x in data_of(r).get("items", [])]
        check("别校管理员传 submitting_org_id=1 也看不到（参数不能越权）",
              pub_id not in forced_ids,
              f"HTTP {r.status_code}，{len(forced_ids)} 条")

        # 教师不得进入审核队列
        r = ct.get("/api/v1/questions/public/review-queue/")
        check("教师进审核队列 → 403", r.status_code == 403,
              f"HTTP {r.status_code}")

        if sysadmin is None:
            SKIP.append("库里没有无机构的系统管理员，跳过「全平台队列」一条")
        else:
            cs = APIClient()
            cs.force_authenticate(user=sysadmin)
            r = cs.get("/api/v1/questions/public/review-queue/?limit=200")
            sids = [x["id"] for x in data_of(r).get("items", [])]
            check("系统管理员队列里有本校提交的题（全平台）",
                  r.status_code == 200 and pub_id in sids,
                  f"HTTP {r.status_code}，{len(sids)} 条")
            check("系统管理员 scope_org_id 为 None（不限机构）",
                  data_of(r).get("scope_org_id") is None,
                  str(data_of(r).get("scope_org_id")))

        # ══════════════════════════════════════════════════════
        #  2. 统计与列表同源
        # ══════════════════════════════════════════════════════
        print("\n── 统计与列表同源 ──")

        r = ca.get("/api/v1/questions/public/review-queue/?limit=200")
        d = data_of(r)
        pending_rows = [x for x in d.get("items", [])
                        if x["status"] == "PENDING_REVIEW"]
        check("stats.pending == 列表里 PENDING_REVIEW 的条数（同源）",
              d.get("stats", {}).get("pending") == len(pending_rows),
              f"stats={d.get('stats', {}).get('pending')} / "
              f"列表={len(pending_rows)}")

        # ══════════════════════════════════════════════════════
        #  3. 我的共享：谁能看谁的
        # ══════════════════════════════════════════════════════
        print("\n── 我的共享（教师只看自己 / 管理员看本校） ──")

        r = ct.get("/api/v1/questions/my-shares/")
        mine = data_of(r).get("items", [])
        check("提交人能看到自己的共享记录",
              r.status_code == 200 and any(x["id"] == pub_id for x in mine),
              f"HTTP {r.status_code}，{len(mine)} 条")
        row = next((x for x in mine if x["id"] == pub_id), {})
        check("共享记录状态是 PENDING_REVIEW",
              row.get("status") == "PENDING_REVIEW", str(row.get("status")))
        check("待审时驳回理由为空（不是「（未填）」那种假文案）",
              row.get("reject_reason") == "", repr(row.get("reject_reason")))
        check("共享记录带公共题 id 与本校原题 id 两个字段",
              row.get("id") == pub_id
              and row.get("source_question_id") == q.pk,
              f"public={row.get('id')} / source={row.get('source_question_id')}")

        r = c2.get("/api/v1/questions/my-shares/")
        others = data_of(r).get("items", [])
        check("同校另一位教师**看不到**别人的共享记录",
              r.status_code == 200
              and not any(x["id"] == pub_id for x in others),
              f"HTTP {r.status_code}，{len(others)} 条")

        r = ca.get("/api/v1/questions/my-shares/")
        admin_rows = data_of(r).get("items", [])
        check("本校管理员看得到本机构全部共享（含教师提交的）",
              r.status_code == 200
              and any(x["id"] == pub_id for x in admin_rows),
              f"HTTP {r.status_code}，{len(admin_rows)} 条")

        r = co.get("/api/v1/questions/my-shares/")
        org_rows = data_of(r).get("items", [])
        check("别校管理员的共享列表里没有本校提交的题",
              not any(x["id"] == pub_id for x in org_rows),
              f"HTTP {r.status_code}，{len(org_rows)} 条")

        # ══════════════════════════════════════════════════════
        #  4. 审核写端点：跨校必须 403
        # ══════════════════════════════════════════════════════
        print("\n── 审核权限（写端点，不只看列表） ──")

        r = co.post(f"/api/v1/questions/public/{pub_id}/review/",
                    {"action": "APPROVE"}, format="json")
        check("别校管理员按 id 审核本校题 → 403", r.status_code == 403,
              f"HTTP {r.status_code}")

        r = ct.post(f"/api/v1/questions/public/{pub_id}/review/",
                    {"action": "APPROVE"}, format="json")
        check("教师审核公共题 → 403", r.status_code == 403,
              f"HTTP {r.status_code}")

        # 详情：未审题的全文只有提交校与系统管理员能看
        r = co.get(f"/api/v1/questions/public/{pub_id}/")
        check("别校管理员看本校未审题全文 → 403", r.status_code == 403,
              f"HTTP {r.status_code}")
        r = ca.get(f"/api/v1/questions/public/{pub_id}/")
        check("本校管理员看本校未审题全文 → 200", r.status_code == 200,
              f"HTTP {r.status_code}")

        # 驳回必须带理由
        r = ca.post(f"/api/v1/questions/public/{pub_id}/review/",
                    {"action": "REJECT", "reason": ""}, format="json")
        check("空理由驳回 → 400（老师靠这条理由知道改什么）",
              r.status_code == 400, f"HTTP {r.status_code}")

        reason = "题干缺少单位，请补上传动比的量纲说明"
        r = ca.post(f"/api/v1/questions/public/{pub_id}/review/",
                    {"action": "REJECT", "reason": reason}, format="json")
        check("本校管理员驳回本校题 → 200", r.status_code == 200,
              f"HTTP {r.status_code} {str(data_of(r))[:80]}")

        # ══════════════════════════════════════════════════════
        #  5. 驳回理由回到教师那里
        # ══════════════════════════════════════════════════════
        print("\n── 驳回理由是教师唯一的反馈 ──")

        r = ct.get("/api/v1/questions/my-shares/?status=REJECTED")
        rejected = data_of(r).get("items", [])
        row = next((x for x in rejected if x["id"] == pub_id), {})
        check("被驳回的题出现在「已驳回」筛选里",
              bool(row), f"HTTP {r.status_code}，{len(rejected)} 条")
        check("驳回理由**逐字**回到教师端",
              row.get("reject_reason") == reason,
              repr(row.get("reject_reason")))
        check("驳回后 reviewed_at 有值", bool(row.get("reviewed_at")),
              str(row.get("reviewed_at")))

        # stats 是**全量**统计，不受筛选影响
        st = data_of(r).get("stats", {})
        check("筛选「已驳回」时 stats 仍是全量（待审数不会被筛没）",
              st.get("REJECTED", 0) >= 1 and "PENDING_REVIEW" in st,
              str(st))

        # ══════════════════════════════════════════════════════
        #  6. 通过后：已通过状态可见，另一教师能在公共库看到
        # ══════════════════════════════════════════════════════
        print("\n── 通过后（状态与公共库可见性） ──")

        Question.objects.filter(pk=pub_id).update(
            status=QuestionStatus.PENDING_REVIEW)
        r = ca.post(f"/api/v1/questions/public/{pub_id}/review/",
                    {"action": "APPROVE"}, format="json")
        check("本校管理员通过本校题 → 200", r.status_code == 200,
              f"HTTP {r.status_code} {str(data_of(r))[:80]}")

        r = ct.get("/api/v1/questions/my-shares/")
        row = next(
            (x for x in data_of(r).get("items", []) if x["id"] == pub_id), {})
        check("通过后共享记录状态变成 APPROVED",
              row.get("status") == "APPROVED", str(row.get("status")))

        pub = Question.objects.all_orgs().get(pk=pub_id)
        check("公共副本挂在平台机构的公共库里",
              pub.bank_id is not None and pub.bank.kind == QuestionBankKind.PUBLIC,
              f"bank={pub.bank_id}")

        # ══════════════════════════════════════════════════════
        #  7. 批量审核：别校的跳而不整体失败
        # ══════════════════════════════════════════════════════
        print("\n── 批量审核（别校的跳过，不整批失败） ──")

        Question.objects.filter(pk=pub_id).update(
            status=QuestionStatus.PENDING_REVIEW)
        r = co.post("/api/v1/questions/public/batch-review/",
                    {"question_ids": [pub_id], "action": "APPROVE"},
                    format="json")
        d = data_of(r)
        check("别校管理员批量审核本校题 → 请求成功但该题被跳过",
              r.status_code == 200
              and pub_id not in (d.get("done") or [])
              and any(x.get("id") == pub_id and x.get("why") == "OTHER_ORG"
                      for x in (d.get("skipped") or [])),
              f"HTTP {r.status_code} done={d.get('done')} "
              f"skipped={str(d.get('skipped'))[:90]}")

        # ── 回滚 ──
        transaction.set_rollback(True)

    after = {
        "orgs": Org.objects.count(),
        "users": User._base_manager.count(),
        "questions": Question.objects.all_orgs().count(),
    }
    check("事务回滚：机构/账号/题目数量不变", before == after,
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
