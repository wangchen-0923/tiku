"""验收：配图入口（A31 / A33 / A34）· 真 HTTP + 全事务回滚。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_ENGINE=postgres ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_CACHE=locmem \
    <py3.12> scripts/verify_figure_entries.py

★★ 这个脚本补的是 `verify_acceptance_figures.py` 覆盖不到的那一层：

    那个脚本走**服务层**（直接调 `QuestionService.attach_figure`），
    所以「端点挂没挂对、错误码是不是 200 而不是 4xx、
    视图有没有把 `request.user` 传下去」它一条都验不到。
    而 A33 的整条缺口正是「服务层有、教师侧没有入口」。

    这里全部走真 HTTP，只验端点的契约与端到端效果。

★ 重点守的三件事（都是「不报错但不对」的形态）：

  1. **确认人丢了**：`handle_action` 只传 `operator_id` 时，`img.confirm(user=operator)`
     写不进 `confirmed_by` —— 界面上一切正常，「谁看的」永久为空。
  2. **换图后 ref_count 没动**：`delete_asset()` 的「有引用就拒删」全靠它，
     错了不报错，只在某天该拒的时候没拒，已发布试卷的配图变死链。
  3. **批量确认四类拒绝中有一类漏判**：漏判的表现是「整批成功」，
     而其中一张本该拒绝 —— 老师以为都过了一遍。

★ 全程 `transaction.atomic()` + `set_rollback(True)`：机构、课程、用户、题、
  配图、资产、审计、卷面题一行都不落库，跑完零残留。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

import uuid  # noqa: E402

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.common.constants import QuestionStatus, QuestionType  # noqa: E402
from apps.common.exceptions import ErrorCode  # noqa: E402
from apps.knowledge.models import Course  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    FigureConfirmMethod,
    FigureReviewStatus,
    Question,
    QuestionImage,
)
from apps.questionbank.services import QuestionService  # noqa: E402

RUN_ID = uuid.uuid4().hex[:8]

PASSED = 0
FAILED = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  [OK]   {name}" + (f"   —— {detail}" if detail else ""))
    else:
        FAILED += 1
        FAILS.append(f"{name}   —— {detail}")
        print(f"  [FAIL] {name}   —— {detail}")


def data(resp):
    return resp.json().get("data")


def err(resp) -> str:
    """错误码（不是 message）—— 判据一律对码，不对中文。"""
    try:
        return resp.json().get("code") or ""
    except Exception:  # noqa: BLE001
        return ""


# ══════════════════════════════════════════════════════════════
#  构造
# ══════════════════════════════════════════════════════════════


def mk_org(name: str) -> Org:
    return Org.objects.create(name=f"{name}-{RUN_ID}", type=OrgType.SCHOOL)


def mk_teacher(org: Org, tag: str) -> User:
    return User.objects.create_user(
        username=f"fig-{RUN_ID}-{tag}", password="x", org=org,
        real_name="验收老师", role=Role.TEACHER,
    )


def mk_course(org: Org) -> Course:
    return Course.objects.create(
        org=org, name=f"机械基础-{RUN_ID}", code=f"JXJC{RUN_ID[:4]}")


def mk_question(org: Org, course: Course, tag: str,
                owner: User | None = None) -> Question:
    return QuestionService.create_question(
        org_id=org.id,
        course_id=course.id,
        # ★ 必须写 `created_by_id`（2026-11-23）：挂图/改题都过
        #   `assert_content_writable()`，而它只认创建者（无主资产只给管理员）。
        #   不传就等于造了一条 `created_by IS NULL` 的题 —— 教师挂自己的图也 403，
        #   而真实链路上 `create_question` 一定带 `created_by_id=request.user`。
        created_by_id=owner.id if owner else None,
        question_type=QuestionType.SINGLE_CHOICE,
        stem_text=f"配图入口验收 {RUN_ID}-{tag}：销是标准件，主要用于定位。",
        answer={"value": "A"},
        options=[{"label": lb, "content_text": f"选项{lb}({RUN_ID})"}
                 for lb in "ABCD"],
        difficulty=3,
        status=QuestionStatus.APPROVED,
        check_duplicate=False,
    )


def mk_asset(org: Org, tag: str) -> Asset:
    return Asset.objects.create(
        org=org, kind="QUESTION_FIGURE",
        oss_key=f"zf/{org.id}/QUESTION_FIGURE/2026/10/{RUN_ID}-{tag}.png",
        mime="image/png", byte_size=2048,
        width=800, height=600, dpi=150, ref_count=0,
    )


def ref_count(a: Asset) -> int:
    a.refresh_from_db()
    return a.ref_count


def main() -> int:
    print("=" * 74)
    print(f"配图入口验收（A31 / A33 / A34）  运行标记 {RUN_ID}")
    print("=" * 74)

    with transaction.atomic():
        org = mk_org("柳市职校")
        other = mk_org("别的学校")
        course = mk_course(org)
        teacher = mk_teacher(org, "t1")
        stranger = mk_teacher(other, "t2")

        c = APIClient()
        c.force_authenticate(user=teacher)

        q = mk_question(org, course, "q1", teacher)
        a1 = mk_asset(org, "a1")
        a2 = mk_asset(org, "a2")

        QURL = f"/api/v1/questions/{q.id}/figures/"
        FIGS = "/api/v1/questions/figures/"
        BATCH = "/api/v1/questions/figures/batch-confirm/"

        # ── S1 挂图端点 ──
        print("\n── S1 挂图端点（A33 之前唯一的入口是「建题时带图」）──")
        r = c.post(QURL, {"asset_id": a1.id, "attach_point": "STEM"},
                   format="json")
        check("POST /questions/{id}/figures/ 建图返回 201",
              r.status_code == 201, str(r.status_code))
        fig1 = (data(r) or {}).get("id")
        check("新挂的图是 PENDING（不替老师跳过这一关）",
              (data(r) or {}).get("review_status") == "PENDING",
              str((data(r) or {}).get("review_status")))
        check("挂图同时加一次引用（ref_count=1）", ref_count(a1) == 1,
              f"ref_count={ref_count(a1)}")
        q.refresh_from_db()
        check("挂图同步题目计数（has_figure / figure_count）",
              q.has_figure is True and q.figure_count == 1,
              f"has_figure={q.has_figure}, count={q.figure_count}")

        r = c.post(QURL, {"asset_id": a1.id, "attach_point": "OPTION_Z"},
                   format="json")
        check("attach_point 白名单：OPTION_Z → 400",
              r.status_code == 400, str(r.status_code))

        r = c.post(QURL, {"asset_id": mk_asset(other, "x").id}, format="json")
        check("别的机构的 asset → 404（不确认它存在）",
              r.status_code == 404, str(r.status_code))

        c2 = APIClient()
        c2.force_authenticate(user=stranger)
        r = c2.post(QURL, {"asset_id": a2.id}, format="json")
        check("别的机构对这道题挂图 → 404", r.status_code == 404,
              str(r.status_code))

        # ── S2 六个动作 ──
        print("\n── S2 六个动作（含 MANUAL_CAPTURE / REPLACE）──")
        r = c.post(f"{FIGS}{fig1}/confirm/", {"action": "CONFIRM"},
                   format="json")
        check("CONFIRM 返回 200", r.status_code == 200, str(r.status_code))
        img1 = QuestionImage.objects.get(pk=fig1)
        check("★ 确认人落库（修前经 HTTP 确认恒为 NULL）",
              img1.confirmed_by_id == teacher.id, str(img1.confirmed_by_id))
        check("confirm_method 记 CLICK",
              img1.confirm_method == FigureConfirmMethod.CLICK,
              img1.confirm_method)

        r = c.post(f"{FIGS}{fig1}/confirm/",
                   {"action": "REPLACE", "asset_id": a1.id}, format="json")
        check("REPLACE 换成同一张 → 400（不产生假的「换过图」记录）",
              r.status_code == 400, str(r.status_code))
        check("被拒时引用计数没动", ref_count(a1) == 1,
              f"ref_count={ref_count(a1)}")

        r = c.post(f"{FIGS}{fig1}/confirm/",
                   {"action": "REPLACE", "asset_id": a2.id}, format="json")
        check("REPLACE 换成新图 → 200", r.status_code == 200,
              str(r.status_code))
        img1.refresh_from_db()
        check("换图后 asset_id 变了",
              img1.asset_id == a2.id, str(img1.asset_id))
        check("★ 换图后旧图 -1、新图 +1",
              ref_count(a1) == 0 and ref_count(a2) == 1,
              f"旧={ref_count(a1)}, 新={ref_count(a2)}")
        check("换图同时完成确认（confirm_method=REPLACE）",
              img1.confirm_method == FigureConfirmMethod.REPLACE
              and img1.review_status == FigureReviewStatus.CONFIRMED,
              f"{img1.confirm_method}/{img1.review_status}")
        check("换图留回源线索（source_ref.replaced_from_asset_id）",
              (img1.source_ref or {}).get("replaced_from_asset_id") == a1.id,
              str(img1.source_ref))

        r = c.post(f"{FIGS}{fig1}/confirm/",
                   {"action": "MANUAL_CAPTURE", "asset_id": a1.id},
                   format="json")
        check("MANUAL_CAPTURE 缺 crop → 400", r.status_code == 400,
              str(r.status_code))
        r = c.post(f"{FIGS}{fig1}/confirm/",
                   {"action": "MANUAL_CAPTURE", "asset_id": a1.id,
                    "crop": [0.1, 0.2, 0.3, 0.4]}, format="json")
        check("MANUAL_CAPTURE 带 crop → 200", r.status_code == 200,
              str(r.status_code))
        img1.refresh_from_db()
        check("手动截图记下裁切框",
              len(img1.crop_history or []) == 1, str(img1.crop_history))

        # ── S3 解挂 ──
        print("\n── S3 解挂（软删 + 释放引用）──")
        before_a1 = ref_count(a1)
        r = c.post(f"{FIGS}{fig1}/detach/", {"reason": "验收"}, format="json")
        check("POST /figures/{id}/detach/ → 200", r.status_code == 200,
              str(r.status_code))
        check("解挂后引用回落 1",
              ref_count(a1) == before_a1 - 1,
              f"{before_a1} → {ref_count(a1)}")
        img1.refresh_from_db()
        check("解挂是软删（deleted_at 非空）",
              img1.deleted_at is not None, str(img1.deleted_at))
        q.refresh_from_db()
        check("解挂后题目 figure_count 归零", q.figure_count == 0,
              str(q.figure_count))

        # ── S4 批量确认四类拒绝 ──
        print("\n── S4 批量确认：四类非法条件整批拒绝 ──")
        qb1 = mk_question(org, course, "qb1", teacher)
        qb2 = mk_question(org, course, "qb2", teacher)
        b1 = mk_asset(org, "b1")
        b2 = mk_asset(org, "b2")
        figb1 = data(c.post(f"/api/v1/questions/{qb1.id}/figures/",
                           {"asset_id": b1.id}, format="json"))["id"]
        figb2 = data(c.post(f"/api/v1/questions/{qb2.id}/figures/",
                           {"asset_id": b2.id}, format="json"))["id"]

        r = c.post(BATCH, {"figure_ids": []}, format="json")
        check("① 空列表 → 400", r.status_code == 400, str(r.status_code))

        r = c.post(BATCH, {"figure_ids": list(range(1, 100))}, format="json")
        check("① 超过上限 → 400", r.status_code == 400, str(r.status_code))

        r = c.post(BATCH, {"figure_ids": [99999999]}, format="json")
        # ★ 契约变更（2026-11-23）：不存在的图在**写前校验**就返回
        #   `404 COMMON.NOT_FOUND`（`_assert_figures_writable`：先确认都存在，
        #   再逐条判归属），不再落到 `batch_confirm()` 里报 400。
        #   与单图端点同口径，也不暴露「这个 id 存不存在」。
        check("② 不存在的图 → 404 且不暴露存在性",
              r.status_code == 404 and err(r) == ErrorCode.COMMON_NOT_FOUND,
              f"{r.status_code} {err(r)}")
        # ★ 归属判据在批量口径上也要有证据（原来这条 check 只覆盖 99999999）
        r = c2.post(BATCH, {"figure_ids": [figb1]}, format="json")
        check("② 别校教师批量确认本校题的图 → 403/404",
              r.status_code in (403, 404),
              f"{r.status_code} {err(r)}")

        qd = mk_question(org, course, "qd", teacher)
        figd = data(c.post(f"/api/v1/questions/{qd.id}/figures/",
                          {"asset_id": mk_asset(org, "d1").id},
                          format="json"))["id"]
        c.post(f"{FIGS}{figd}/confirm/", {"action": "REJECT"}, format="json")
        r = c.post(BATCH, {"figure_ids": [figb1, figd]}, format="json")
        check("③ 已判定为非配图的 → 400（自相矛盾）",
              r.status_code == 400, str(r.status_code))
        b1.refresh_from_db()
        check("③ 整批拒绝时同批那张**没被顺手确认**",
              QuestionImage.objects.get(pk=figb1).review_status
              == FigureReviewStatus.PENDING,
              QuestionImage.objects.get(pk=figb1).review_status)

        qf = mk_question(org, course, "qf", teacher)
        p_fin = Paper.objects.create(
            org=org, course_id=course.id, title=f"已定稿-{RUN_ID}",
            status="FINALIZED")
        PaperItem.objects.create(
            org=org, paper=p_fin, question=qf, seq=1, score=10)
        figf = data(c.post(f"/api/v1/questions/{qf.id}/figures/",
                          {"asset_id": mk_asset(org, "f1").id},
                          format="json"))["id"]
        r = c.post(BATCH, {"figure_ids": [figf]}, format="json")
        check("④ 已定稿卷上的配图 → 400",
              r.status_code == 400, str(r.status_code))

        # ── S5 批量确认的正例与留证 ──
        print("\n── S5 批量确认：留证 / 可疑速度 ──")
        r = c.post(BATCH, {"figure_ids": [figb1, figb2],
                           "viewed_seconds": 1.0}, format="json")
        check("两张图 1 秒 → 200", r.status_code == 200, str(r.status_code))
        body = data(r) or {}
        check("返回标可疑速度（每张 0.5s < 2s）",
              body.get("suspicious_speed") is True,
              str(body.get("suspicious_speed")))
        img_b1 = QuestionImage.objects.get(pk=figb1)
        ev = img_b1.confirm_evidence or {}
        check("confirm_evidence 落库（count / per_figure_seconds / criteria）",
              ev.get("count") == 2 and ev.get("per_figure_seconds") == 0.5
              and "criteria" in ev, str(ev))
        check("批量确认也写确认人",
              img_b1.confirmed_by_id == teacher.id,
              str(img_b1.confirmed_by_id))
        check("确认方式记 BATCH",
              img_b1.confirm_method == FigureConfirmMethod.BATCH,
              img_b1.confirm_method)

        # 不传 seconds → 不判可疑，但要能看出「没计时」
        qg = mk_question(org, course, "qg", teacher)
        figg = data(c.post(f"/api/v1/questions/{qg.id}/figures/",
                          {"asset_id": mk_asset(org, "g1").id},
                          format="json"))["id"]
        r = c.post(BATCH, {"figure_ids": [figg]}, format="json")
        ev_g = QuestionImage.objects.get(pk=figg).confirm_evidence or {}
        check("不传 viewed_seconds → evidence 记 None（不假装有证据）",
              ev_g.get("viewed_seconds") is None
              and ev_g.get("suspicious_speed") is False, str(ev_g))

        # ── S6 端到端：未确认的题进不了组卷池，确认后能进 ──
        print("\n── S6 端到端：组卷池是否受配图状态影响 ──")
        # ★ 顺序要紧：先建题，再取基线 —— 基线取在建题之前的话，
        #   `qe.id in pool_before` 恒为 False，这条判据看起来红，
        #   实际是脚本自己写错了（第一版就是这么错的）。
        qe = mk_question(org, course, "qe", teacher)
        pool_before = set(
            Question.objects.for_org(org.id).usable_for_paper()
            .values_list("id", flat=True))

        a_e = mk_asset(org, "e1")
        fig_e = data(c.post(f"/api/v1/questions/{qe.id}/figures/",
                           {"asset_id": a_e.id}, format="json"))["id"]
        pool_pending = set(
            Question.objects.for_org(org.id).usable_for_paper()
            .values_list("id", flat=True))
        check("★ 挂上 PENDING 配图后，该题被移出组卷池",
              qe.id not in pool_pending and qe.id in pool_before,
              f"挂图前在池中={qe.id in pool_before}，挂图后="
              f"{qe.id in pool_pending}")

        c.post(f"{FIGS}{fig_e}/confirm/", {"action": "CONFIRM"},
               format="json")
        pool_after = set(
            Question.objects.for_org(org.id).usable_for_paper()
            .values_list("id", flat=True))
        check("★ 确认配图后该题回到组卷池（门禁是可解的）",
              qe.id in pool_after, f"在池中={qe.id in pool_after}")

        transaction.set_rollback(True)

    print("\n" + "=" * 74)
    print(f"PASS {PASSED} / FAIL {FAILED}")
    if FAILS:
        for f in FAILS:
            print(f"  ✗ {f}")
    print("=" * 74)
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
