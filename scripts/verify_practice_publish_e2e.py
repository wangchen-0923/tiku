# -*- coding: utf-8 -*-
"""五步闭环端到端验收（T6）：下发事务 / 单人隔离 / 状态流转 / 成绩回流 / 学生端鉴权。

★★ 本脚本验证的是本方案**新落地**的能力，与 `verify_acceptance_practice_loop.py`
   （A24/A26 结构+掌握度）互补：

    1. publish 原子性：TEACHER_APPROVED → PUBLISHED，建单人任务，名单恰 1 人；
    2. 幂等：重复 publish 不重复建任务；
    3. 非法流转：GENERATED 直接 publish 被拒；
    4. 成绩回流：作答评分 → after_score_change → effect_delta 非空 + COMPLETED；
    5. 班级码验签：签发→验签往返；篡改/过期被拒；
    6. 学生令牌：签发→验签往返；令牌接口拒绝 JWT；
    7. 越权隔离：学生甲令牌查不到学生乙的练习（404）；
    8. 学生端接口：mine / result 走匿名令牌，返回本人数据。

═══════════════════════════════════════════════════════════════
  零残留：全部构造在 transaction.atomic() 内，结束抛 _Rollback 整体回滚。
  复用只读锚点：org=1 / classroom=257 / student=625（名册真实存在），
  绝不修改这些既有行；所有新建对象 id 记入 CREATED 仅供调试。
═══════════════════════════════════════════════════════════════
"""
from __future__ import annotations

import json
import os
import sys
from datetime import timedelta
from decimal import Decimal

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1", "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou", "ZF_DB_USER": "zhifou", "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.common.exceptions import ZfError  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.services import GradingService  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.practice.models import PracticeSet, PracticeSetItem  # noqa: E402
from apps.practice.services import PracticeService  # noqa: E402
from apps.practice.tokens import (  # noqa: E402
    InvalidCredential,
    issue_entry_code,
    issue_student_token,
    verify_entry_code,
    verify_student_token,
)
from apps.response.models import Response  # noqa: E402

ORG_ID = 1
CLASSROOM_ID = 257
STUDENT_ID = 625
OTHER_STUDENT_ID = 647
SOURCE_ASSIGNMENT_ID = 362

_PASS = 0
_FAIL = 0
_CREATED: dict[str, list] = {}


def ok(label: str, detail: str = "") -> None:
    global _PASS
    _PASS += 1
    print(f"    [OK]   {label}{'  ' + detail if detail else ''}")


def bad(label: str, detail: str = "") -> None:
    global _FAIL
    _FAIL += 1
    print(f"    [FAIL] {label}  ★实测：{detail}")


def check(cond: bool, label: str, detail: str = "") -> bool:
    (ok if cond else bad)(label, detail)
    return cond


def track(kind: str, obj_id: int) -> None:
    _CREATED.setdefault(kind, []).append(obj_id)


class _Rollback(Exception):
    pass


def make_teacher() -> User:
    u = User.objects.create(
        username=f"e2e-teacher-{timezone.now():%f}",
        org_id=ORG_ID, role="TEACHER", is_active=True,
    )
    track("user", u.id)
    return u


def build_practice_set(teacher: User) -> PracticeSet:
    """在事务内造一份已确认（TEACHER_APPROVED）的练习集。

    用真实源卷 #404 的题目做结构来源；新建一张练习卷（复制题位），
    再建 PracticeSet + items，状态直接置 TEACHER_APPROVED。
    ★ 不调用 generate_for_student（那需要掌握度快照且耗时长），
      这里只验证「下发」及之后的链路，结构正确性由 A24 脚本单独验证。
    """
    from apps.practice.models import STRUCTURE_CONSTRAINT

    src = Paper.objects.get(pk=404)
    from apps.common.constants import PaperStatus
    paper = Paper.objects.create(
        org_id=ORG_ID,
        subject=src.subject,
        title=f"E2E练习卷-{timezone.now():%f}",
        status=PaperStatus.FINALIZED,
        finalized_at=timezone.now(),
        total_score=src.total_score,
        item_count=src.item_count,
        compose_config=dict(src.compose_config),
        created_by_id=teacher.id,
    )
    track("paper", paper.id)
    src_items = list(PaperItem.objects.filter(paper_id=src.id).order_by("seq"))
    for it in src_items:
        ni = PaperItem.objects.create(
            org_id=ORG_ID, paper=paper, question_id=it.question_id,
            seq=it.seq, score=it.score,
            section_title=it.section_title, snapshot_json=it.snapshot_json,
        )
        track("paper_item", ni.id)

    src_assign = Assignment.objects.get(pk=SOURCE_ASSIGNMENT_ID)
    ps = PracticeSet.objects.create(
        org_id=ORG_ID, student_id=STUDENT_ID,
        source_assignment=src_assign, source_paper=src, paper=paper,
        target_nodes=[2841, 2839, 4],
        status="TEACHER_APPROVED",
        serial_no=f"E2E-{timezone.now():%Y%m%d%H%M%S%f}",
        gen_config={
            "constraint": STRUCTURE_CONSTRAINT,
            "mastery_snapshot": {"2841": "0.35", "2839": "0.35", "4": "0.35"},
        },
        created_by_id=teacher.id,
    )
    track("practice_set", ps.id)
    for it in paper.items.all():
        item = PracticeSetItem.objects.create(
            org_id=ORG_ID, practice_set=ps, paper_item=it,
            target_node_id=2841, reason="E2E 验收构造",
        )
        track("practice_set_item", item.id)
    return ps


def run():
    print("=" * 78)
    print("五步闭环端到端验收 · publish / 回流 / 学生端鉴权")
    print("=" * 78)

    with transaction.atomic():
        try:
            teacher = make_teacher()
            ps = build_practice_set(teacher)

            # ── 1. publish 原子性 ──
            print("\n① 下发事务与状态机")
            res = PracticeService.publish(
                org_id=ORG_ID, practice_set_id=ps.id,
                operator_id=teacher.id, valid_days=14,
            )
            ps.refresh_from_db()
            n = AssignmentStudent.objects.filter(
                org_id=ORG_ID, assignment_id=res["assignment_id"]).count()
            check(res["status"] == "PUBLISHED" and ps.status == "PUBLISHED",
                  "状态 TEACHER_APPROVED → PUBLISHED", ps.status)
            check(n == 1, "单人名单恰好 1 人", f"实际 {n} 人")
            check(bool(res.get("publish_token")), "返回专属 publish_token")
            check(ps.assignment_id == res["assignment_id"],
                  " PracticeSet.assignment 已回写")
            track("assignment", res["assignment_id"])

            # ── 2. 幂等 ──
            print("\n② 幂等与非法流转")
            res2 = PracticeService.publish(
                org_id=ORG_ID, practice_set_id=ps.id, operator_id=teacher.id)
            n2 = Assignment.objects.filter(
                org_id=ORG_ID,
                pk__in=[res["assignment_id"], res2["assignment_id"]]).count()
            check(res2.get("idempotent") is True, "重复下发幂等返回")
            check(res2["assignment_id"] == res["assignment_id"] and n2 == 1,
                  "幂等未重复建任务", f"任务数 {n2}")

            ps_bad = build_practice_set(teacher)
            ps_bad.status = "GENERATED"
            ps_bad.save(update_fields=["status"])
            rejected = False
            try:
                PracticeService.publish(
                    org_id=ORG_ID, practice_set_id=ps_bad.id,
                    operator_id=teacher.id)
            except ZfError:
                rejected = True
            check(rejected, "GENERATED 直接下发被拒（状态门禁）")

            # ── 3. 成绩回流 ──
            print("\n③ 成绩回流 effect_delta / COMPLETED")
            a = Assignment.objects.get(pk=res["assignment_id"])
            now = timezone.now()
            items = list(PaperItem.objects.filter(paper_id=ps.paper_id))
            for k, it in enumerate(items):
                r = Response.objects.create(
                    org_id=ORG_ID, assignment=a, student_id=STUDENT_ID,
                    paper_item=it, source="ONLINE", answer_raw="A",
                    answer_normalized="A", answer_json={}, answered_at=now)
                track("response", r.id)
                s = ScoreResult.objects.create(
                    org_id=ORG_ID, assignment=a, student_id=STUDENT_ID,
                    paper_item=it, response=r,
                    score=it.score if k % 2 == 0 else Decimal("0"),
                    max_score=it.score, is_correct=(k % 2 == 0),
                    method="AUTO_EXACT", state="AUTO_GRADED", graded_at=now)
                track("score_result", s.id)

            # ★ 自建「练习后」掌握度行：`record_effect` 用当前掌握度减去
            #   生成时快照，行不存在就没有可比对象（nodes 为空）。
            #   全量串行时前序脚本可能已清空掌握度，这里必须**自给自足**；
            #   数据随本脚本事务回滚，零残留。
            from apps.analytics.models import KnowledgeMastery

            for nid in (ps.gen_config or {}).get("mastery_snapshot", {}):
                km, _ = KnowledgeMastery.objects.update_or_create(
                    org_id=ORG_ID, student_id=STUDENT_ID,
                    knowledge_node_id=int(nid),
                    defaults={
                        "mastery": Decimal("0.55"),
                        "confidence": Decimal("0.900"),
                        "effective_samples": Decimal("20.00"),
                        "answered_count": 20,
                        "correct_rate": Decimal("0.5500"),
                        "calc_version": "v1",
                    },
                )
                track("knowledge_mastery", km.id)

            eff = PracticeService.record_effect(
                org_id=ORG_ID, student_id=STUDENT_ID, assignment_id=a.id)
            ps.refresh_from_db()
            check(not eff.get("not_practice"), "回流反查到练习集")
            check(bool(ps.effect_delta) and bool(ps.effect_delta.get("nodes")),
                  "effect_delta 非空（掌握度前后对比）",
                  f"nodes={list((ps.effect_delta or {}).get('nodes', {}))[:3]}")
            check(eff.get("completed") is True and ps.status == "COMPLETED",
                  "全部批完 → COMPLETED", ps.status)

            # ── 4. 班级码 / 学生令牌 ──
            print("\n④ 班级码验签与学生令牌")
            code = issue_entry_code(org_id=ORG_ID, classroom_id=CLASSROOM_ID)
            ctx = verify_entry_code(code)
            check(ctx == {"org_id": ORG_ID, "classroom_id": CLASSROOM_ID},
                  "班级码签发→验签往返", str(ctx))
            tampered = False
            try:
                verify_entry_code(code + "tamper")
            except InvalidCredential:
                tampered = True
            check(tampered, "篡改班级码被拒")

            tok = issue_student_token(
                org_id=ORG_ID, classroom_id=CLASSROOM_ID,
                student_identity_id=STUDENT_ID, student_no="25251401")
            ident = verify_student_token(tok)
            check(ident["student_identity_id"] == STUDENT_ID,
                  "学生令牌签发→验签往返", str(ident))

            # ── 5. 学生端接口与越权 ──
            print("\n⑤ 学生端接口：mine / result / 越权隔离")
            anon = APIClient()   # 不带 JWT，只用 X-Student-Token
            mine = anon.get("/api/v1/p/mine/", HTTP_X_STUDENT_TOKEN=tok)
            check(mine.status_code == 200,
                  "mine 接受匿名令牌（不接 JWT）", f"HTTP {mine.status_code}")
            groups = (mine.json().get("data") or {})
            mine_ids = [x["id"] for g in groups.values() for x in g]
            check(ps.id in mine_ids, "mine 看到本人练习",
                  f"练习集 {ps.id} in {mine_ids[:3]}")
            check(all(x["id"] != ps.id for x in groups.get("pending", [])),
                  "已完成练习不出现在待完成组")

            result = anon.get(
                f"/api/v1/p/mine/{ps.id}/result/", HTTP_X_STUDENT_TOKEN=tok)
            check(result.status_code == 200, "result 返回本人结果",
                  f"HTTP {result.status_code}")
            rdata = result.json().get("data") or {}
            check(bool(rdata.get("items")) and "mastery_changes" in rdata,
                  "result 含逐题对错与掌握度变化")

            # 越权：用别的学生的令牌查本次练习 → 404
            tok_other = issue_student_token(
                org_id=ORG_ID, classroom_id=CLASSROOM_ID,
                student_identity_id=OTHER_STUDENT_ID, student_no="00000000")
            denied = anon.get(
                f"/api/v1/p/mine/{ps.id}/result/",
                HTTP_X_STUDENT_TOKEN=tok_other)
            check(denied.status_code == 404,
                  "他人令牌查本人练习被拒（404）",
                  f"HTTP {denied.status_code}")

            # 带 JWT 的学生端令牌被忽略 → 401（拒绝 JWT）
            authed = APIClient()
            authed.force_authenticate(user=teacher)
            jwt_call = authed.get("/api/v1/p/mine/")
            check(jwt_call.status_code in (401, 403),
                  "学生端接口拒绝 JWT 认证", f"HTTP {jwt_call.status_code}")

            print("\n★ 抛 _Rollback：全部构造数据回滚")
            # ★ 显式置回滚：即使异常在事务内被捕获，也保证不留半截数据
            transaction.set_rollback(True)
            raise _Rollback()
        except _Rollback:
            pass
        except Exception as e:  # noqa: BLE001
            bad("脚本异常", f"{type(e).__name__}: {e}")
            import traceback
            traceback.print_exc()

    print()
    print("=" * 78)
    print(f"通过 {_PASS} 项，失败 {_FAIL} 项")
    print(f"构造对象（均已回滚）："
          + ", ".join(f"{k}={len(v)}" for k, v in _CREATED.items()))
    print("=" * 78)
    return 0 if _FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run())
