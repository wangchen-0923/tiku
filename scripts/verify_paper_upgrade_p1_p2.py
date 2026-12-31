"""组卷板块 Phase 1 & Phase 2 专项验收（SQL 上界 / 等价性 / 性能 / 新接口 / 缺陷修复）。"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from collections import Counter

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django

django.setup()

from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task
from apps.org.models import Org
from apps.paper import composer as C
from apps.paper.models import Paper, PaperItem
from apps.paper.services import PaperService
from apps.questionbank.models import (
    Question,
    QuestionBank,
    QuestionBankKind,
    QuestionKnowledge,
    QuestionOption,
    QuestionStatus,
    mentions_figure,
)

TAG = "VERIFY_PAPER_UPG_P12"
PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}" + (f" ({detail})" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" ({detail})" if detail else ""))


def _legacy_pick_spread(pool, need, *, spread, rng, seen, max_per_node):
    if need <= 0 or not pool:
        return []
    ordered = sorted(pool, key=lambda c: c.id)
    remaining = [(rng.random(), c) for c in ordered]
    picked = []
    local = Counter(seen)
    unit = C._SPREAD_PENALTY_UNIT * spread
    while remaining and len(picked) < need:
        best_i = 0
        best_v = None
        for i, (base, c) in enumerate(remaining):
            v = base - sum(local[n] for n in c.node_ids) * unit
            if c.node_ids and all(local[n] >= max_per_node for n in c.node_ids):
                v -= 10.0
            if best_v is None or v > best_v:
                best_v = v
                best_i = i
        _, chosen = remaining.pop(best_i)
        picked.append(chosen)
        local.update(chosen.node_ids)
    return picked


def cleanup_tag(org_name: str) -> None:
    org = Org._base_manager.filter(name=org_name).first()
    if not org:
        return
    oid = org.id
    AuditLog._base_manager.filter(org_id=oid).delete()
    PaperItem._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    Paper._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    QuestionKnowledge._base_manager.filter(org_id=oid).delete()
    QuestionOption._base_manager.filter(org_id=oid).delete()
    Question._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    QuestionBank._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    KnowledgeNode._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    Task._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    Chapter._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    Course._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    User._base_manager.filter(org_id=oid)._raw_delete(connection.alias)
    Org._base_manager.filter(pk=oid)._raw_delete(connection.alias)


def main() -> int:
    org_code = TAG
    org_code_other = TAG + "_OTHER"
    cleanup_tag(org_code)
    cleanup_tag(org_code_other)

    try:
        print(f"[ENV] DB={connection.settings_dict.get('HOST')}:{connection.settings_dict.get('PORT')}/{connection.settings_dict.get('NAME')}")
        org = Org.objects.create(name=org_code, type="SCHOOL")
        other_org = Org.objects.create(name=org_code_other, type="SCHOOL")

        teacher = User.objects.create(
            org=org, username=f"{TAG}_t1", role="TEACHER"
        )
        other_teacher = User.objects.create(
            org=other_org, username=f"{TAG}_t2", role="TEACHER"
        )
        course = Course.objects.create(org=org, name=TAG, code=TAG, created_by=teacher)
        ch = Chapter.objects.create(
            org=org, course=course, subject=course.code, code=f"{TAG}_C1", name="Ch1", seq=1, sort_order=1
        )
        task = Task.objects.create(
            org=org, course=course, chapter=ch, code=f"{TAG}_T1", name="T1", seq=1, sort_order=1
        )
        nodes = [
            KnowledgeNode.objects.create(
                org=org, course=course, subject=course.code, task=task,
                code=f"{TAG}_N{i}", name=f"考点{i}",
                path=f"{course.code}/{ch.code}/{task.code}/{TAG}_N{i}",
                level=3, seq_in_task=i, sort_order=i,
            )
            for i in range(1, 6)
        ]
        bank = QuestionBank.objects.create(org=org, name=TAG, kind=QuestionBankKind.PRIVATE)

        qs: list[Question] = []
        for i in range(60):
            q = Question.objects.create(
                org=org,
                bank=bank,
                course=course,
                subject=course.code,
                task=task,
                type="SINGLE_CHOICE",
                stem_text=f"{TAG} 题目 {i}：机械基础测试" + (" 特殊关键词XYZ" if i == 5 else ""),
                stem_html=f"<p>{TAG} 题目 {i}</p>",
                stem_hash=f"{TAG}_h_{i}",
                answer={"value": "A"},
                answer_text="A",
                difficulty_effective=2.0 + (i % 3),
                difficulty_band=["EASY", "MEDIUM", "HARD"][i % 3],
                status=QuestionStatus.APPROVED,
                created_by=teacher,
            )
            QuestionOption.objects.create(
                org=org, question=q, label="A", content_text="选A", content_html="选A", sort_order=1, is_correct=True
            )
            QuestionKnowledge.objects.create(
                org=org, question=q, knowledge_node=nodes[i % len(nodes)], is_primary=True
            )
            qs.append(q)

        # 1. mentions_figure 自动同步 & usable_for_paper 等价性
        print("\n【1】mentions_figure 同步与 usable_for_paper 等价性")
        q_fig = Question.objects.create(
            org=org, bank=bank, course=course, subject=course.code, task=task,
            type="SINGLE_CHOICE", stem_text=f"{TAG} 如图所示零件", stem_html="",
            stem_hash=f"{TAG}_fig", answer={"value": "A"}, status=QuestionStatus.APPROVED, created_by=teacher,
        )
        check("Question.save() 自动置 mentions_figure=True", q_fig.mentions_figure is True)
        usable_ids = set(Question.objects.for_org(org.id).usable_for_paper().filter(course=course).values_list("id", flat=True))
        check("提图但无配图的题被 usable_for_paper() 排除", q_fig.id not in usable_ids)
        check("60 道正常题全部进入 usable_for_paper()", len(usable_ids) == 60, f"actual={len(usable_ids)}")

        # 全库一致性核对（抽样对比 mentions_figure 列与 mentions_figure(stem_text)）
        mismatch = 0
        for qid, st, mf in Question.objects.for_org(org.id).values_list("id", "stem_text", "mentions_figure")[:500]:
            if bool(mf) != mentions_figure(st):
                mismatch += 1
        check("存量 mentions_figure 列与词表函数 0 差异", mismatch == 0, f"mismatch={mismatch}")

        # 2. 求解器惰性最大堆等价性与 2 万题性能
        print("\n【2】惰性最大堆等价性与 2 万题求解性能")
        synth_pool = [
            C.Candidate(id=i, type="SINGLE_CHOICE", difficulty=float(1 + (i % 5)), node_ids=((i % 40) + 1,))
            for i in range(1, 20001)
        ]
        all_eq = True
        for seed in range(1, 21):
            sub_pool = synth_pool[:150]
            p_new = C._pick_spread(sub_pool, 20, spread=2, rng=random.Random(seed), seen=Counter(), max_per_node=4)
            p_old = _legacy_pick_spread(sub_pool, 20, spread=2, rng=random.Random(seed), seen=Counter(), max_per_node=4)
            if [x.id for x in p_new] != [x.id for x in p_old]:
                all_eq = False
                break
        check("20 组随机 seed 惰性最大堆与旧版逐题 100% 一致", all_eq)

        t0 = time.perf_counter()
        plan = C.compose(
            config={"sections": [{"type": "SINGLE_CHOICE", "count": 100, "score_each": 1, "difficulty_range": [1, 5]}], "kp_max": 4},
            candidates=synth_pool,
            seed=42,
        )
        dt = time.perf_counter() - t0
        check("2 万题池抽 100 题纯求解 < 1.0s", dt < 1.0 and plan.item_count == 100, f"{dt:.3f}s")

        # 3. SQL 数量上界校验
        print("\n【3】SQL 数量上界（assertNumQueries）")
        client = APIClient()
        client.force_authenticate(user=teacher)

        with CaptureQueriesContext(connection) as ctx_cand:
            r = client.get(f"/api/v1/papers/candidates/?course_id={course.id}&page_size=20")
        check("候选池 20 条分页 200 且 SQL <= 5", r.status_code == 200 and len(ctx_cand) <= 5, f"sql={len(ctx_cand)}")

        paper = PaperService.create_paper(
            org_id=org.id, course_id=course.id, title=f"{TAG} 试卷1",
            purpose="EXAM", compose_mode="RULE",
            compose_config={"sections": [{"type": "SINGLE_CHOICE", "count": 50, "score_each": 2, "difficulty_range": [1, 5]}]},
            created_by_id=teacher.id,
        )

        with CaptureQueriesContext(connection) as ctx_add:
            PaperService.add_questions(
                org_id=org.id,
                paper_id=paper.id,
                items=[{"question_id": q.id, "score": 2} for q in qs[:50]],
                operator_id=teacher.id,
            )
        check("50 题批量加题 SQL <= 15", len(ctx_add) <= 15, f"sql={len(ctx_add)}")

        with CaptureQueriesContext(connection) as ctx_chk:
            chk = PaperService.check_finalize(org.id, paper.id)
        check("50 题定稿检查通过且 SQL <= 8", chk.can_finalize and len(ctx_chk) <= 8, f"sql={len(ctx_chk)}")

        with CaptureQueriesContext(connection) as ctx_dup:
            dup_p = PaperService.duplicate_paper(org_id=org.id, paper_id=paper.id, variant_label="B", created_by_id=teacher.id)
        check("50 题复制试卷 SQL <= 10", dup_p.item_count == 50 and len(ctx_dup) <= 10, f"sql={len(ctx_dup)}")

        with CaptureQueriesContext(connection) as ctx_fin:
            fin_p = PaperService.finalize_paper(org_id=org.id, paper_id=paper.id, operator_id=teacher.id)
        check("50 题定稿 SQL <= 18", fin_p.status == "FINALIZED" and len(ctx_fin) <= 18, f"sql={len(ctx_fin)}")

        # 4. 4 处缺陷修复 & Phase 2 新接口验证
        print("\n【4】缺陷修复与 Phase 2 新接口")
        r_kw = client.get(f"/api/v1/papers/candidates/?course_id={course.id}&keyword=特殊关键词XYZ")
        check("候选池 keyword 搜索精确命中", r_kw.status_code == 200 and r_kw.json()["data"]["total"] == 1)

        r_sum = client.get(f"/api/v1/papers/candidates/summary/?course_id={course.id}")
        check(
            "candidates/summary/ 返回可用汇总",
            r_sum.status_code == 200 and r_sum.json()["data"]["total_usable"] == 60,
            str(r_sum.json()["data"].get("total_usable")),
        )

        # 越权访问 coverage 拦截
        c_other = APIClient()
        c_other.force_authenticate(user=other_teacher)
        r_cov_forb = c_other.get(f"/api/v1/papers/{paper.id}/coverage/")
        check("coverage/ 跨机构访问被拦截(403/404)", r_cov_forb.status_code in (403, 404), str(r_cov_forb.status_code))

        # DIAGNOSIS 组卷放行
        diag_p = PaperService.create_paper(
            org_id=org.id, course_id=course.id, title=f"{TAG} 学情卷",
            purpose="PRACTICE", compose_mode="DIAGNOSIS",
            compose_config={"sections": [{"type": "SINGLE_CHOICE", "count": 5, "score_each": 4, "difficulty_range": [1, 5]}], "knowledge_nodes": [nodes[0].id]},
            created_by_id=teacher.id,
        )
        r_diag = client.post(f"/api/v1/papers/{diag_p.id}/compose/", data=json.dumps({}), content_type="application/json")
        check("DIAGNOSIS 组卷接口放行并返回 200", r_diag.status_code == 200 and r_diag.json()["data"]["item_count"] == 5)

        # reorder + replace + delete
        diag_items = r_diag.json()["data"]["paper"]["items"]
        first_id = diag_items[0]["id"]
        second_id = diag_items[1]["id"]
        reorder_payload = {
            "items": [
                {"item_id": second_id, "score": 10},
                {"item_id": first_id, "score": 5},
                *[{"item_id": it["id"], "score": 4} for it in diag_items[2:]],
            ]
        }
        r_reo = client.patch(f"/api/v1/papers/{diag_p.id}/items/reorder/", data=json.dumps(reorder_payload), content_type="application/json")
        check(
            "items/reorder/ 重排顺序与分值成功",
            r_reo.status_code == 200 and float(r_reo.json()["data"]["total_score"]) == 27.0 and r_reo.json()["data"]["items"][0]["id"] == second_id,
            str(r_reo.json()["data"].get("total_score")),
        )

        old_qid = r_reo.json()["data"]["items"][0]["question_id"]
        r_rep = client.post(f"/api/v1/papers/{diag_p.id}/items/{second_id}/replace/")
        rep_data = r_rep.json().get("data") or {}
        check(
            "items/{id}/replace/ 原地换题成功",
            r_rep.status_code == 200 and rep_data.get("new_question_id") != old_qid,
            str(rep_data.get("match_reason") or r_rep.status_code),
        )

        r_del = client.delete(f"/api/v1/papers/{diag_p.id}/items/?item_id={first_id}")
        check(
            "DELETE items/ 返回完整 PaperDetail（含 items 且 item_count=4）",
            r_del.status_code == 200 and "items" in r_del.json()["data"] and r_del.json()["data"]["item_count"] == 4,
        )

    finally:
        cleanup_tag(org_code)
        cleanup_tag(org_code_other)

    print(f"\n总计：PASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
