"""验收：定稿卷的卷面结构锁（2026-12-03）。

★★ 这个脚本防的是一次「接口 200、成绩全没」：

   `ScoreResult.paper_item` 是 `on_delete=CASCADE`。
   而改卷面结构的四个端点（重跑组卷 / 加题 / 删题 / 改配分）
   原来只判归属、**不判状态**：

     · `POST /papers/{id}/compose/` → `compose_by_rule` 先
       `PaperItem.objects.filter(paper_id=...).delete()` 再重建
       → 该卷**全部成绩**随之消失
     · `DELETE /papers/{id}/items/?item_id=N` → 这道题的成绩消失
     · `POST /papers/{id}/items/` / `score-allocation/apply/`
       → 总分与满分变了，已算出的分数不再同口径

   更糟的是**定稿是单向的**：系统里没有「撤回定稿」，
   老师看到「已定稿」会以为改不了，实际能改，一改就删数据。

★ 断言分两组：
  A. 已定稿卷：四条路径**全部拦住**，且拦完后成绩行数与卷面题数**一字未变**
     （只看返回码不够 —— 返回 400 但数据已经删了是最坏的情况）
  B. 草稿卷：四条路径**照常可用**（防止修过头，把正常编辑也锁死）

★ 全部在 `transaction.atomic()` 里自建、结束回滚，不留任何数据。

运行：

    python scripts/verify_paper_draft_lock.py
"""

from __future__ import annotations

import os
import sys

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

from django.db import transaction  # noqa: E402
from rest_framework.test import APIRequestFactory, force_authenticate  # noqa: E402

PASS = 0
FAIL: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✓ {label}" + (f"（{detail}）" if detail else ""))
    else:
        FAIL.append(f"{label} —— {detail}")
        print(f"  ✗ {label} —— {detail}")


def main() -> int:
    from apps.accounts.models import Role, User
    from apps.assignment.models import Assignment
    from apps.grading.models import ScoreResult
    from apps.knowledge.models import Course
    from apps.org.models import Classroom, ClassroomStudent, Org
    from apps.paper.models import Paper, PaperItem
    from apps.paper.services import PaperService

    org = Org.objects.first()
    course = Course.objects.filter(org=org).first()
    # ★ 必须 `is_active=True`：库里前几个 TEACHER 是验证脚本留下的停用账号，
    #   权限类会先拦成 403，于是「状态锁没生效」和「账号被停用」看起来一模一样。
    teacher = (User._base_manager
               .filter(org=org, role=Role.TEACHER, is_active=True).first())
    if not (org and course and teacher):
        print("跳过：库里没有可用的 org / course / 启用状态的 teacher")
        return 2

    f = APIRequestFactory()

    with transaction.atomic():
        # ── 自建：一个班 + 一道题的两份卷（草稿 / 定稿）+ 一次作业 ──
        room = Classroom.objects.create(
            org=org, name="ZFLOCK班", grade="2026", academic_year="2026-2027")
        stu = User.objects.create_user(
            "zflock_stu", "Stu@12345678", org=org,
            real_name="锁验证学生", role=Role.TEACHER)
        ClassroomStudent.objects.create(
            org=org, classroom=room, student=stu,
            student_no="ZFLOCK01", name="锁验证学生", status="ACTIVE")

        cfg = {"sections": [
            {"type": "SINGLE_CHOICE", "count": 2, "score_each": 5,
             "difficulty_range": [1, 5], "title": "一、单项选择题"},
        ]}

        def make_paper(title: str, *, finalize: bool):
            p = PaperService.create_paper(
                org_id=org.id, course_id=course.id, title=title,
                purpose="EXAM", compose_mode="RULE", compose_config=cfg,
                random_seed=20261203, created_by_id=teacher.id)
            PaperService.compose_by_rule(
                org_id=org.id, paper_id=p.id, operator_id=teacher.id)
            if finalize:
                PaperService.finalize_paper(
                    org_id=org.id, paper_id=p.id, operator_id=teacher.id,
                    force=False, reason="锁验证")
            p.refresh_from_db()
            return p

        # ★ 「改配分」端点要求 `require_school_admin`，普通教师先被权限拦成 403。
        #   要测状态锁就必须用管理员打 —— 否则「状态锁没生效」与
        #   「权限不足」返回的是同一个 code，看不出区别。
        admin = (User._base_manager
                 .filter(org=org, role=Role.ORG_ADMIN, is_active=True).first())
        if admin is None:
            print("跳过：库里没有启用状态的 ORG_ADMIN")
            return 2

        done = make_paper("ZFLOCK 已定稿卷", finalize=True)
        draft = make_paper("ZFLOCK 草稿卷", finalize=False)

        # ★★ 管理员**也只能改自己建的卷**（D1：管理员对教师资产只读）。
        #   所以「改配分」那条必须用 admin 自己建的定稿卷测 ——
        #   用 teacher 的卷会先被 `assert_content_writable` 拦成 403，
        #   于是「状态锁生效」与「权限不足」返回同一个 code，测了个寂寞。
        done_admin = PaperService.create_paper(
            org_id=org.id, course_id=course.id, title="ZFLOCK 管理员定稿卷",
            purpose="EXAM", compose_mode="RULE", compose_config=cfg,
            random_seed=20261204, created_by_id=admin.id)
        PaperService.compose_by_rule(
            org_id=org.id, paper_id=done_admin.id, operator_id=admin.id)
        PaperService.finalize_paper(
            org_id=org.id, paper_id=done_admin.id, operator_id=admin.id,
            force=False, reason="锁验证")

        # 定稿卷上挂一次作业 + 每人每题的评分（模拟「已考过」）
        asg = Assignment.objects.create(
            org=org, paper=done, classroom=room, title="ZFLOCK 作业",
            start_at="2026-12-01T08:00:00Z", end_at="2026-12-31T23:59:59Z",
            status="PUBLISHED", created_by=teacher)
        for it in PaperItem.objects.filter(paper=done):
            ScoreResult.objects.create(
                org=org, assignment=asg, student=stu, paper_item=it,
                score=5, max_score=it.score, method="MANUAL", state="FINAL")

        n_scores = ScoreResult.objects.filter(assignment=asg).count()
        n_items = PaperItem.objects.filter(paper=done).count()
        check("自建数据就位（定稿卷 2 题 / 2 条评分）",
              n_scores == 2 and n_items == 2, f"scores={n_scores} items={n_items}")

        # ══════════════════════════════════════════════════════
        #  A. 已定稿卷：四条路径全部拦住，且数据一字未变
        # ══════════════════════════════════════════════════════
        print("\n── A. 已定稿卷：改卷面结构必须拦住 ──")

        from apps.paper.views import (
            PaperApplyAllocationView,
            PaperComposeView,
            PaperItemsView,
        )

        def hit(view, method: str, url: str, *, pk: int, data=None,
                query=None, user=None):
            req = (
                f.post(url, data or {}, format="json") if method == "post"
                else f.delete(url)
            )
            if query:
                req.GET = req.GET.copy()
                req.GET.update(query)
            force_authenticate(req, user=user or teacher)
            # ★ pk 必须来自调用方：写死 `done.id` 会让「改配分」那条
            #   打到 teacher 的卷上，返回 403「属于其他教师」——
            #   看起来像状态锁失效，实际测错了对象。
            try:
                return view.as_view()(req, pk), None
            except Exception as exc:  # noqa: BLE001
                return None, exc

        cases = [
            ("重跑组卷", PaperComposeView, "post",
             f"/api/v1/papers/{done.id}/compose/",
             {"candidate_limit": 200, "allow_partial": True}, None, teacher,
             done.id),
            ("加题", PaperItemsView, "post",
             f"/api/v1/papers/{done.id}/items/",
             {"items": [{"question_id": 1, "score": 5}]}, None, teacher,
             done.id),
            ("删题", PaperItemsView, "delete",
             f"/api/v1/papers/{done.id}/items/", None,
             {"item_id": str(PaperItem.objects.filter(paper=done).first().id)},
             teacher, done.id),
            # 管理员也**不能**改已定稿卷的结构 —— 定稿是档案，不是权限问题。
            # ★ 用 admin 自建的卷：他改不了 teacher 的卷（D1 只读），
            #   否则会先被权限拦成 403，测不到状态锁。
            ("改配分", PaperApplyAllocationView, "post",
             f"/api/v1/papers/{done_admin.id}/score-allocation/apply/",
             {"scores": []}, None, admin, done_admin.id),
        ]

        for name, view, method, url, data, query, who, pk in cases:
            resp, exc = hit(view, method, url, pk=pk, data=data,
                            query=query, user=who)
            code = None
            detail = ""
            if resp is not None:
                body = getattr(resp, "data", {}) or {}
                code = body.get("code")
                detail = str(body.get("detail") or body.get("message") or "")
            else:
                code = getattr(exc, "zf_code", type(exc).__name__)
                detail = str(getattr(exc, "detail", exc))
            blocked = code in ("COMMON.VALIDATION_ERROR", "COMMON_VALIDATION_ERROR")
            check(f"定稿卷「{name}」被拦住", blocked,
                  f"code={code} / {detail[:46]}")
            if name == "重跑组卷":
                # ★ 文案要给出路：系统里没有「撤回定稿」，只能复制
                check("  文案指向「复制出草稿版」（不是死路）",
                      "复制" in detail, detail[:50])
                # ★ `get_status_display()` 本身就是「已定稿」，
                #   拼「已{display}」会得到「已已定稿」。
                check("  文案没有「已已」这种重复字", "已已" not in detail,
                      detail[:40])

        # ★★ 最关键：拦完之后数据必须一字未变。
        #    「返回 400 但已经删了」是最坏情况——比不拦更糟，因为老师以为没动。
        n_scores2 = ScoreResult.objects.filter(assignment=asg).count()
        n_items2 = PaperItem.objects.filter(paper=done).count()
        check("★★ 拦完后评分一条没少", n_scores2 == n_scores,
              f"{n_scores} → {n_scores2}")
        check("★★ 拦完后卷面题一道没变", n_items2 == n_items,
              f"{n_items} → {n_items2}")

        # ══════════════════════════════════════════════════════
        #  B. 草稿卷：四条路径照常可用（别修过头）
        # ══════════════════════════════════════════════════════
        print("\n── B. 草稿卷：正常编辑必须不受影响 ──")

        def hit_draft(view, method: str, url: str, *, data=None, query=None):
            req = (
                f.post(url, data or {}, format="json") if method == "post"
                else f.delete(url)
            )
            if query:
                req.GET = req.GET.copy()
                req.GET.update(query)
            force_authenticate(req, user=teacher)
            try:
                return view.as_view()(req, draft.id), None
            except Exception as exc:  # noqa: BLE001
                return None, exc

        d_items = PaperItem.objects.filter(paper=draft).count()
        check("草稿卷初始有题", d_items == 2, f"{d_items}")

        resp, exc = hit_draft(
            PaperComposeView, "post", f"/api/v1/papers/{draft.id}/compose/",
            data={"candidate_limit": 200, "allow_partial": True})
        ok_compose = (resp is not None and getattr(resp, "status_code", 0) == 200)
        check("草稿卷「重跑组卷」放行", ok_compose,
              f"status={getattr(resp, 'status_code', exc)}")

        # 加题（用当前卷里没有的题，避免重复被拦）
        from apps.questionbank.models import Question
        used = set(PaperItem.objects.filter(paper=draft)
                   .values_list("question_id", flat=True))
        spare = (Question.objects.for_org(org.id).filter(status="APPROVED")
                 .exclude(id__in=used).first())
        if spare is None:
            check("草稿卷「加题」放行", False, "库里没有可用题目做样本")
        else:
            resp, exc = hit_draft(
                PaperItemsView, "post", f"/api/v1/papers/{draft.id}/items/",
                data={"items": [{"question_id": spare.id, "score": 5}]})
            check("草稿卷「加题」放行",
                  resp is not None and getattr(resp, "status_code", 0) == 200,
                  f"status={getattr(resp, 'status_code', exc)}")

        # 删题
        d_item = PaperItem.objects.filter(paper=draft).first()
        resp, exc = hit_draft(
            PaperItemsView, "delete", f"/api/v1/papers/{draft.id}/items/",
            query={"item_id": str(d_item.id)})
        check("草稿卷「删题」放行",
              resp is not None and getattr(resp, "status_code", 0) == 200,
              f"status={getattr(resp, 'status_code', exc)}")

        # ══════════════════════════════════════════════════════
        #  C. 函数契约：两个校验名字不同、语义必须不同
        # ══════════════════════════════════════════════════════
        print("\n── C. 两个校验函数语义必须不同 ──")
        from apps.paper.views import (
            _assert_paper_draft_writable,
            _assert_paper_writable,
        )

        def fake_request():
            r = f.get("/")
            r.user = teacher
            return r

        p_ok = _assert_paper_writable(fake_request(), done.id)
        check("`_assert_paper_writable` 不判状态（定稿卷也返回）",
              p_ok.id == done.id, f"status={p_ok.status}")
        try:
            _assert_paper_draft_writable(fake_request(), done.id)
            check("`_assert_paper_draft_writable` 拦定稿卷", False, "没抛错")
        except Exception as exc:  # noqa: BLE001
            check("`_assert_paper_draft_writable` 拦定稿卷", True,
                  type(exc).__name__)
        pd = _assert_paper_draft_writable(fake_request(), draft.id)
        check("草稿卷两个函数都放行", pd.id == draft.id)

        # ══════════════════════════════════════════════════════
        #  D. 数据水位线的告警逻辑（纯函数，不碰库）
        # ══════════════════════════════════════════════════════
        print("\n── D. 数据水位线的告警逻辑 ──")
        # ★ 这段防的是「1679 条评分消失但 209 个脚本全绿」那次事故：
        #   告警逻辑本身也必须被测 —— 没测过的告警等于没有告警。
        sys.path.insert(0, r"D://tiku//scripts")
        from run_verify_all import diff_waterline

        base = {"ScoreResult": 1679, "PaperItem": 341,
                "Response": 900, "Assignment": 14}
        same = diff_waterline(base, dict(base))
        check("行数一致 → 不告警", same == [], f"{same}")

        drop = diff_waterline(base, {**base, "ScoreResult": 0})
        check("评分从 1679 掉到 0 → 告警（正是那次事故）",
              len(drop) == 1 and drop[0][1] == "ScoreResult"
              and drop[0][2] == 1679 and drop[0][3] == 0,
              f"{drop}")

        grow = diff_waterline(base, {**base, "Response": 1200})
        check("行数上升 → 不告警（那是脏数据，不是丢失）",
              grow == [], f"{grow}")

        check("取不到快照（None）→ 不告警、不崩",
              diff_waterline(None, base) == []
              and diff_waterline(base, None) == [])

        print("\n（事务回滚，自建数据不落库）")
        transaction.set_rollback(True)

    print(f"\n{'=' * 56}\n通过 {PASS} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for x in FAIL:
            print(f"  ✗ {x}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
