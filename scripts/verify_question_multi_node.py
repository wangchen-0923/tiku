"""一题多知识点（2026-12-01）——验收：写入语义、权重保护、统计口径。

★ 全部在**必定回滚**的事务里自建机构/课程/章/任务/知识点/题目：
  不拿活库的题来改（那会把老师的标注冲掉，且不可复现）。
★ 重点防的是「不报错但数字不对」的几类：
  · 取消勾选后关联还在（全量替换缺失）
  · 只改题干就把历史精细权重冲成默认档（掌握度分摊随之变）
  · 一题多点导致覆盖率 share 之和 > 100%
  · 主知识点跨任务（题会跑到别的章里）
"""

from __future__ import annotations

import os
import sys
import traceback
from types import SimpleNamespace

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from decimal import Decimal  # noqa: E402

from django.db import transaction  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.analytics.mastery import KnowledgeRow, build_allocation  # noqa: E402
from apps.audit.models import AuditLog  # noqa: E402
from apps.common.exceptions import ZfError  # noqa: E402
from apps.knowledge.models import Chapter, Course, KnowledgeNode, Task  # noqa: E402
from apps.org.models import Org  # noqa: E402
from apps.paper.coverage import _knowledge_check  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionKnowledge,
    QuestionStatus,
)
from apps.questionbank.selectors import QuestionSelector  # noqa: E402
from apps.questionbank.services import QuestionEditService, QuestionService  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []
SKIP: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'[OK]  ' if ok else '[FAIL]'} {name}"
          + (f"  —— {detail}" if detail else ""))


def skip(name: str, why: str) -> None:
    SKIP.append(f"{name}（{why}）")
    print(f"  [SKIP] {name}  —— {why}")


def _nodes_of(q) -> dict[int, tuple[bool, Decimal]]:
    return {
        x.knowledge_node_id: (x.is_primary, Decimal(str(x.weight)))
        for x in q.knowledge_links.all()
    }


def main() -> None:
    print("=== 一题多知识点验收（事务内自建、结束回滚）===")
    with transaction.atomic():
        org = Org.objects.create(name="多知识点验收机构", short_name="多点")
        user, _ = User.objects.get_or_create(
            username="mn-teacher",
            defaults={"org": org, "real_name": "多点验收", "role": "TEACHER"},
        )
        if user.org_id != org.pk:
            user.org = org
            user.save(update_fields=["org"])

        course = Course.objects.create(
            org=org, name="多知识点验收课程", code="MN-COURSE", kind="CUSTOM")
        other_course = Course.objects.create(
            org=org, name="另一门课", code="MN-OTHER", kind="CUSTOM")
        chapter = Chapter.objects.create(
            org=org, course=course, subject=course.code, seq=1, name="第一章")
        task1 = Task.objects.create(
            org=org, course=course, chapter=chapter, seq=1,
            name="任务一", code="MN-T1")
        task2 = Task.objects.create(
            org=org, course=course, chapter=chapter, seq=2,
            name="任务二", code="MN-T2")

        def node(name: str, code: str, task, crs=course) -> KnowledgeNode:
            return KnowledgeNode.objects.create(
                org=org, course=crs, subject=crs.code, task=task,
                name=name, code=code, level=4, path="MN")

        k1 = node("基准制", "MN-K1", task1)
        k2 = node("配合公差", "MN-K2", task1)
        k3 = node("表面粗糙度", "MN-K3", task2)
        k4 = node("别的课的知识点", "MN-K4", None, other_course)

        q = QuestionService.create_question(
            org_id=org.pk, course_id=course.pk,
            question_type="SINGLE_CHOICE",
            stem_text="关于基准制与配合公差，下列说法正确的是________。",
            options=[
                {"label": "A", "content_text": "基孔制优先"},
                {"label": "B", "content_text": "基轴制优先"},
                {"label": "C", "content_text": "两者等价"},
                {"label": "D", "content_text": "按表面粗糙度选"},
            ],
            answer={"value": "A"},
            task_id=task1.pk,
            node_ids=[k1.pk, k2.pk, k3.pk],
            primary_node_id=k1.pk,
            source_type="TEST",
            created_by_id=user.pk,
        )

        # ══════════════ M1 · 多挂与主次 ══════════════
        print("\n【M1 · 一题挂 3 个点：1 主 + 2 次】")
        state = _nodes_of(q)
        check("M1 关联 3 条", len(state) == 3, str(state))
        check("M1 主知识点唯一",
              q.knowledge_links.filter(is_primary=True).count() == 1)
        check("M1 主知识点为指定点",
              state[k1.pk][0] is True, str(state))
        check("M1 主权重 1.0", state[k1.pk][1] == Decimal("1.00"),
              str(state[k1.pk][1]))
        check("M1 次权重 0.3",
              state[k2.pk][1] == Decimal("0.30")
              and state[k3.pk][1] == Decimal("0.30"), str(state))
        check("M1 次要可以跨任务（K3 在任务二）",
              state[k3.pk][0] is False and k3.task_id == task2.pk)

        # ══════════════ M2 · 只改题干不动归因 ══════════════
        print("\n【M2 · 只改题干（node_ids 全量回传）→ 权重不变】")
        # 先模拟历史精细权重（导入链路会给 0.7/0.2 这类比例）
        QuestionKnowledge.objects.filter(
            question=q, knowledge_node_id=k2.pk).update(weight=Decimal("0.70"))
        QuestionEditService.update_question(
            org_id=org.pk, question_id=q.pk,
            stem_text="关于基准制、配合公差与表面粗糙度，正确的是________。",
            node_ids=[k1.pk, k2.pk, k3.pk], operator_id=user.pk,
        )
        q.refresh_from_db()
        state2 = _nodes_of(q)
        check("M2 细权重未被冲掉（K2 仍 0.70）",
              state2[k2.pk][1] == Decimal("0.70"), str(state2))
        check("M2 主知识点未被挪走", state2[k1.pk][0] is True, str(state2))

        # ══════════════ M3 · 全量替换：取消即删 ══════════════
        print("\n【M3 · 取消勾选 K3 → 关联真的被删】")
        QuestionEditService.update_question(
            org_id=org.pk, question_id=q.pk,
            node_ids=[k1.pk, k2.pk], operator_id=user.pk,
        )
        q.refresh_from_db()
        state3 = _nodes_of(q)
        check("M3 关联剩 2 条", len(state3) == 2, str(state3))
        check("M3 被取消的 K3 已删除", k3.pk not in state3, str(state3))

        # ══════════════ M4 · 新增次要 ══════════════
        print("\n【M4 · 加一个新的次要知识点】")
        k5 = node("公差等级", "MN-K5", task1)
        QuestionEditService.update_question(
            org_id=org.pk, question_id=q.pk,
            node_ids=[k1.pk, k2.pk, k5.pk], operator_id=user.pk,
        )
        q.refresh_from_db()
        state4 = _nodes_of(q)
        check("M4 新点已挂", k5.pk in state4, str(state4))
        check("M4 新点为次要、权重 0.3",
              state4[k5.pk] == (False, Decimal("0.30")), str(state4[k5.pk]))
        check("M4 原有细权重仍保留（K2 0.70）",
              state4[k2.pk][1] == Decimal("0.70"), str(state4))

        # ══════════════ M5 · 改主 ══════════════
        print("\n【M5 · 显式改主（K2 升主，K1 降次）】")
        QuestionEditService.update_question(
            org_id=org.pk, question_id=q.pk,
            node_ids=[k1.pk, k2.pk, k5.pk], primary_node_id=k2.pk,
            operator_id=user.pk,
        )
        q.refresh_from_db()
        state5 = _nodes_of(q)
        check("M5 新主 K2", state5[k2.pk] == (True, Decimal("1.00")), str(state5))
        check("M5 旧主 K1 降次且权重压到 0.3",
              state5[k1.pk] == (False, Decimal("0.30")), str(state5))
        check("M5 仍只有一个主",
              q.knowledge_links.filter(is_primary=True).count() == 1)

        # ══════════════ M6 · 判据：跨任务 / 跨课程 ══════════════
        print("\n【M6 · 主点跨任务、点跨课程 → 400】")
        err_task = None
        try:
            QuestionEditService.update_question(
                org_id=org.pk, question_id=q.pk,
                node_ids=[k3.pk], primary_node_id=k3.pk, operator_id=user.pk)
        except ZfError as exc:
            err_task = exc
        check("M6 主点跨任务被拒", err_task is not None, "没有报错")
        check("M6 报错说明「只能次要」",
              err_task is not None and "次要" in str(err_task.detail),
              str(getattr(err_task, "detail", "")))

        err_course = None
        try:
            QuestionEditService.update_question(
                org_id=org.pk, question_id=q.pk,
                node_ids=[k2.pk, k4.pk], primary_node_id=k2.pk,
                operator_id=user.pk)
        except ZfError as exc:
            err_course = exc
        check("M6 跨课程点被拒", err_course is not None, "没有报错")
        check("M6 报错点名冲突课程",
              err_course is not None
              and (getattr(err_course, "extra", {}) or {}).get(
                  "conflict_course_ids") == [other_course.pk],
              str(getattr(err_course, "extra", {})))

        # 被拒后关联不能被改坏
        q.refresh_from_db()
        check("M6 被拒后关联未变",
              _nodes_of(q) == state5, str(_nodes_of(q)))

        # 跨任务作为**次要**允许
        QuestionEditService.update_question(
            org_id=org.pk, question_id=q.pk,
            node_ids=[k1.pk, k2.pk, k3.pk], primary_node_id=k2.pk,
            operator_id=user.pk,
        )
        q.refresh_from_db()
        check("M6 跨任务点作次要允许",
              _nodes_of(q).get(k3.pk, (None, None))[0] is False,
              str(_nodes_of(q)))

        # ══════════════ M6b · 未归任务的题：主点不受任务限制 ══════════════
        print("\n【M6b · 题目未归任务时，任意同课程点都能作主】")
        # ★ 云端有 43 道历史题 task_id 为空。这类题没有章节归属，
        #   主知识点自然不能按任务卡 —— 否则老师会看到「本任务 0 个候选」，
        #   只能把主点挂成次要。
        Question.objects.for_org(org.pk).filter(pk=q.pk).update(task_id=None)
        try:
            QuestionEditService.update_question(
                org_id=org.pk, question_id=q.pk,
                node_ids=[k3.pk], primary_node_id=k3.pk, operator_id=user.pk)
            allowed = True
        except ZfError:
            allowed = False
        check("M6b 未归任务时跨任务点可作主", allowed)
        q.refresh_from_db()
        check("M6b 主点已更新", _nodes_of(q).get(k3.pk, (None, None))[0] is True,
              str(_nodes_of(q)))

        # 恢复：把题归回任务一，主点回 K2（后续 M7 依赖 1 主 + 2 次）
        Question.objects.for_org(org.pk).filter(pk=q.pk).update(task_id=task1.pk)
        QuestionEditService.update_question(
            org_id=org.pk, question_id=q.pk,
            node_ids=[k1.pk, k2.pk, k3.pk], primary_node_id=k2.pk,
            operator_id=user.pk)
        q.refresh_from_db()

        # ══════════════ M7 · 覆盖率按权重分摊 ══════════════
        print("\n【M7 · 覆盖率：一题多点后 share 之和仍为 1】")
        # 当前：主 K2=1.0，次 K1=0.3、K3=0.3 → 归一化 0.625/0.1875/0.1875
        # ★ 桩必须带 `course_id`：`_knowledge_check` 会用它去取
        #   「本课程全部知识点」做超纲判定（缺了直接 AttributeError）。
        paper = SimpleNamespace(compose_config={}, course_id=course.pk)
        items = [SimpleNamespace(
            question_id=q.pk, score=Decimal("4.00"), seq=1)]
        cov = _knowledge_check(org.pk, paper, items)
        by_id = {row["node_id"]: row for row in cov["nodes"]}
        total_share = sum(row["share"] for row in cov["nodes"])
        check("M7 三个点都被统计", len(by_id) == 3, str(sorted(by_id)))
        check("M7 share 之和为 1（不放大）",
              abs(total_share - 1.0) < 1e-6, f"{total_share}")
        check("M7 主点分到最多（2.5 分）",
              abs(by_id[k2.pk]["score"] - 2.5) < 1e-6,
              str(by_id[k2.pk]["score"]))
        check("M7 次点各 0.75 分",
              abs(by_id[k1.pk]["score"] - 0.75) < 1e-6
              and abs(by_id[k3.pk]["score"] - 0.75) < 1e-6,
              f"{by_id[k1.pk]['score']} / {by_id[k3.pk]['score']}")

        # ══════════════ M8 · 掌握度分摊 ══════════════
        print("\n【M8 · 掌握度分摊：4 份权重归一化后和为 1】")
        weights = [
            (k1.pk, float(_nodes_of(q)[k1.pk][1])),
            (k2.pk, float(_nodes_of(q)[k2.pk][1])),
            (k3.pk, float(_nodes_of(q)[k3.pk][1])),
        ]
        alloc = build_allocation([
            KnowledgeRow(question_id=q.pk, knowledge_node_id=n, weight=w)
            for n, w in weights
        ])[q.pk]
        check("M8 分摊份数 == 挂点数", len(alloc) == 3, str(alloc))
        check("M8 分摊权重和为 1",
              abs(sum(w for _, w in alloc) - 1.0) < 1e-9,
              str(alloc))
        check("M8 主点分摊最多",
              max(alloc, key=lambda x: x[1])[0] == k2.pk, str(alloc))

        # ══════════════ M9 · 抽题：任一点都能取到，且只出现一次 ══════════════
        print("\n【M9 · 按任一挂点抽题：能取到且不重复】")
        # ★ `usable_for_paper` 只收 APPROVED 且无未确认配图的题；
        #   验收里新建的题是 DRAFT，不改成 APPROVED 会「一条都取不到」，
        #   那不是多知识点的问题。直接改库绕过审核流转（本事务回滚）。
        # ★ 只改 status：`referenced_figure_missing` 是派生属性不是列，
        #   写进 update() 会 FieldDoesNotExist（新建的题本来也没有图）。
        Question.objects.for_org(org.pk).filter(pk=q.pk).update(
            status=QuestionStatus.APPROVED)
        for label, nid in (("主点", k2.pk), ("次点", k3.pk)):
            qs = QuestionSelector.usable_for_paper(
                org.pk, node_ids=[nid]).order_by()
            ids = list(qs.values_list("id", flat=True))
            check(f"M9 按{label}能取到本题", ids.count(q.pk) == 1,
                  f"ids={ids[:6]}")

        # ══════════════ M10 · 审计与清空 ══════════════
        print("\n【M10 · 审计留痕；空列表 = 清空】")
        n_audit = AuditLog.objects.filter(
            action="question.knowledge_mark", target_id=q.pk,
            org_id=org.pk).count()
        check("M10 知识点变更留下了审计", n_audit >= 1, f"{n_audit} 条")

        # ★ M9 把题改成了 APPROVED 才能进组卷池；编辑只允许 DRAFT/REJECTED，
        #   所以清空前先撤回（真实界面点「编辑」也是自动撤回草稿）。
        Question.objects.for_org(org.pk).filter(pk=q.pk).update(
            status=QuestionStatus.DRAFT)
        QuestionEditService.update_question(
            org_id=org.pk, question_id=q.pk, node_ids=[], operator_id=user.pk)
        q.refresh_from_db()
        check("M10 空列表清空关联", q.knowledge_links.count() == 0,
              str(q.knowledge_links.count()))
        check("M10 清空后按点抽不到本题",
              not QuestionSelector.usable_for_paper(
                  org.pk, node_ids=[k2.pk]).filter(pk=q.pk).exists())

        transaction.set_rollback(True)

    print("\n" + "=" * 56)
    print(f"PASS {len(PASS)} / FAIL {len(FAIL)}"
          + (f" / SKIP {len(SKIP)}" if SKIP else ""))
    if FAIL:
        print("失败项：" + "；".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(2)
