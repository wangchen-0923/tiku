"""验收：知识点缺口 / 补标 / 健康度必须只算「自己的树」（V-173）。

★★ 这个脚本防的是「数字没错、口径错了」：

   一人一棵树之后，`KnowledgeNode.objects.for_org(org_id)` 拿到的仍然是
   **全校所有树**。于是教师打开「知识点批量补标」看到的是平台账户名下
   公共课程库的 465 个知识点（每个都 0 题），首页「无题知识点」卡写着
   465，健康度写着 465 个知识点 —— 全部 200、页面完整、数字真实，
   但那不是他的资产，他也一道题都补不进去。

   旧前端还有第二层：补标页把课程写死成 `courseId = 1`。课程 1 恰好是
   平台账户的公共课程，于是左栏整屏都是别人的知识点。

★ 六条断言（前四条是新口径，后两条防「收窄过头」）：
   1. 教师缺口 = 自己树的 2 个节点（1 个有题、1 个没题）；
   2. 拿公共课程 id 问，教师口径下是 0 / 0（不是 262）；
   3. 首页 `question_gap` 卡 == 1（与自己树一致）；
   4. 健康度（不传 course_id）只算自己树；
   5. 不传 `scope_user` 时**仍然**是全校口径（兼容旧调用，证明收窄是显式的）；
   6. 候选池对「别人树上的知识点」403，并且文案说清是课程归属问题。

★ 硬约束：造数在会回滚的事务里，跑完库里逐字段不变。

运行：

    python scripts/verify_kp_scope_fix.py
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


def main() -> int:
    from apps.accounts.models import Role, User
    from apps.common.workbench import count_cards
    from apps.knowledge.models import (Chapter, Course, KnowledgeNode,
                                       KnowledgeScope, Task)
    from apps.knowledge.selectors import KnowledgeEntrySelector
    from apps.questionbank.models import (Question, QuestionBank,
                                          QuestionKnowledge)
    from apps.questionbank.selectors import QuestionSelector

    db = connection.settings_dict
    print(f"库：{db['HOST']}:{db['PORT']}/{db['NAME']}")

    teacher = (
        User._base_manager.filter(
            role=Role.TEACHER, org_id=1, deleted_at__isnull=True)
        .order_by("id").first()
    )
    if teacher is None:
        print("✗ 库中没有可用的教师账号（org=1）")
        return 1
    print(f"教师：{teacher.username}（id={teacher.pk}）")

    pub = (
        Course.objects.filter(kind=KnowledgeScope.PUBLIC).order_by("id").first()
    )
    if pub is None:
        print("✗ 库里没有公共课程，无法验证「别人的树不计入」")
        return 1
    pub_nodes = KnowledgeNode.objects.filter(course_id=pub.pk).count()
    print(f"公共课程：{pub.name}（id={pub.pk}，{pub_nodes} 个知识点）")

    bank = QuestionBank.objects.filter(org_id=1, kind="PRIVATE").first()
    if bank is None:
        print("✗ 库里没有本机构私有题库")
        return 1

    tag = uuid.uuid4().hex[:8].upper()

    with transaction.atomic():
        # ★ 基线：这位教师身上可能已经有自己的课（本地演示数据），
        #   所以断言一律用「增量 + 与自有节点数对账」，不写死 2。
        before_gap = QuestionSelector.kp_gap(1, scope_user=teacher)
        before_card = next(
            c for c in count_cards(teacher, 1) if c["key"] == "question_gap"
        )["count"]
        before_health = KnowledgeEntrySelector.health(
            1, scope_user=teacher).total_nodes

        # ── 造一棵属于该教师的小树：2 个知识点，1 个有题、1 个没题 ──
        course = Course.objects.create(
            org_id=1, code=f"V173{tag}", name=f"验收课 {tag}",
            created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        chapter = Chapter.objects.create(
            org_id=1, course=course, subject=course.code, seq=1,
            name="验收章", created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        task = Task.objects.create(
            org_id=1, course=course, chapter=chapter, seq=1,
            name="验收任务", code=f"V173T{tag}",
            created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        n_has = KnowledgeNode.objects.create(
            org_id=1, course=course, task=task,
            code=f"V173K1{tag}", name="有题知识点", seq_in_task=1,
            created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        n_zero = KnowledgeNode.objects.create(
            org_id=1, course=course, task=task,
            code=f"V173K2{tag}", name="无题知识点", seq_in_task=2,
            created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        q = Question.objects.create(
            org_id=1, bank=bank, course=course, task=task,
            subject=course.code, type="SINGLE_CHOICE",
            stem_html="<p>验收题</p>", stem_text="验收题",
            stem_hash=uuid.uuid4().hex, created_by=teacher,
        )
        QuestionKnowledge.objects.create(
            org_id=1, question=q, knowledge_node=n_has,
            is_primary=True, source="TEACHER", weight=1.0,
        )

        # ── 1. 教师缺口：只数自己名下的节点（与库内 count 对账） ──
        mine = KnowledgeNode.objects.for_org(1).filter(
            created_by=teacher).count()
        gap = QuestionSelector.kp_gap(1, scope_user=teacher)
        check(
            "教师缺口分母 == 自己名下节点数（不是全校 729）",
            gap["total_nodes"] == mine,
            f"分母={gap['total_nodes']} / 自有节点={mine}",
        )
        check(
            "新增 2 个节点、其中 1 个没题",
            gap["total_nodes"] == before_gap["total_nodes"] + 2
            and gap["zero_nodes"] == before_gap["zero_nodes"] + 1,
            f"before {before_gap['total_nodes']}/{before_gap['zero_nodes']} "
            f"→ after {gap['total_nodes']}/{gap['zero_nodes']}",
        )

        # ── 2. 拿公共课程 id 问：教师口径下 0 / 0 ──
        gap_pub = QuestionSelector.kp_gap(
            1, scope_user=teacher, course_id=pub.pk)
        check(
            "公共课程不在教师的缺口分母里",
            gap_pub["total_nodes"] == 0 and gap_pub["zero_nodes"] == 0,
            f"total={gap_pub['total_nodes']}（公共课程实际 {pub_nodes} 个点）",
        )

        # ── 3. 首页卡片与自己树一致 ──
        cards = count_cards(teacher, 1)
        gap_card = next(
            (c for c in cards if c["key"] == "question_gap"), None)
        check(
            "首页「无题知识点」卡与补标缺口同源",
            gap_card is not None
            and gap_card["count"] == before_card + 1
            and gap_card["count"] == gap["zero_nodes"],
            f"卡={gap_card['count'] if gap_card else '缺卡'} / "
            f"缺口={gap['zero_nodes']} / before={before_card}",
        )

        # ── 4. 健康度（不传 course_id）只算自己树 ──
        h = KnowledgeEntrySelector.health(1, scope_user=teacher)
        check(
            "健康度总知识点 == 自己名下节点数",
            h.total_nodes == mine and h.total_nodes == before_health + 2,
            f"total_nodes={h.total_nodes} / 自有节点={mine} / "
            f"before={before_health}",
        )

        # ── 5. 不传 scope_user 仍是全校口径（兼容） ──
        gap_all = QuestionSelector.kp_gap(1)
        check(
            "不传 scope_user 时保持全校口径",
            gap_all["total_nodes"] > pub_nodes,
            f"全校 total={gap_all['total_nodes']}（公共课程 {pub_nodes}）",
        )

        # ── 6. 候选池对别人树上的知识点 403 ──
        from rest_framework.test import APIClient

        other_node = KnowledgeNode.objects.filter(course_id=pub.pk).first()
        c = APIClient()
        c.force_authenticate(teacher)
        r = c.get(
            "/api/v1/questions/kp-candidates/",
            {"knowledge_node_id": other_node.pk},
            HTTP_HOST="127.0.0.1",
        )
        body = getattr(r, "data", {}) or {}
        msg = str(body.get("message") or body.get("detail") or body)
        check(
            "别人的知识点取候选 → 403 且文案指向课程归属",
            r.status_code == 403 and "课程" in msg,
            f"HTTP {r.status_code} · {msg[:60]}",
        )

        # ── 7. 自己的知识点取候选 → 200 ──
        r2 = c.get(
            "/api/v1/questions/kp-candidates/",
            {"knowledge_node_id": n_zero.pk},
            HTTP_HOST="127.0.0.1",
        )
        check(
            "自己的知识点取候选 → 200",
            r2.status_code == 200,
            f"HTTP {r2.status_code}",
        )

        # ── 8. 接口层：kp-queue 的 gap 与接口层收窄一致 ──
        r3 = c.get(
            "/api/v1/questions/kp-queue/",
            {"limit": 1, "course_id": course.pk},
            HTTP_HOST="127.0.0.1",
        )
        b3 = (getattr(r3, "data", {}) or {}).get("data") or {}
        g3 = b3.get("gap") or {}
        check(
            "kp-queue 接口 gap 按课程 + 按人",
            r3.status_code == 200
            and g3.get("total_nodes") == 2
            and g3.get("zero_nodes") == 1,
            f"HTTP {r3.status_code} · {g3}",
        )

        # ── 9. 接口层：健康度不传 course_id 也只算自己 ──
        r4 = c.get("/api/v1/knowledge/health/", HTTP_HOST="127.0.0.1")
        b4 = (getattr(r4, "data", {}) or {}).get("data") or {}
        check(
            "健康度接口不传 course_id 只算自己树",
            r4.status_code == 200 and b4.get("total_nodes") == mine,
            f"HTTP {r4.status_code} · total_nodes={b4.get('total_nodes')} "
            f"/ 自有节点={mine}",
        )

        # ── 10. 覆盖率报表：分母只算自己的私有题 ──
        from apps.knowledge.tagging import KnowledgeCoverageService

        cov = KnowledgeCoverageService.coverage_report(1, scope_user=teacher)
        my_q = Question.objects.for_org(1).private_only().filter(
            created_by=teacher).count()
        cov_all = KnowledgeCoverageService.coverage_report(1)
        check(
            "覆盖率报表分母 == 自己的私有题（不是全校）",
            cov["total_questions"] == my_q
            and cov_all["total_questions"] >= my_q,
            f"自己={cov['total_questions']} / 自有题={my_q} / "
            f"全校={cov_all['total_questions']}",
        )

        # ── 11. 待确认标注队列：只列自己的题 ──
        rq = KnowledgeCoverageService.review_queue(
            1, review_state="PENDING", limit=50, scope_user=teacher)
        mine_pending = QuestionKnowledge.objects.for_org(1).filter(
            review_state="PENDING", question__created_by=teacher).count()
        check(
            "待确认标注队列只列自己的题",
            rq["total"] == mine_pending,
            f"队列={rq['total']} / 自有待确认={mine_pending}",
        )

        transaction.set_rollback(True)

    print()
    print(f"通过 {PASS} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
    for f in FAIL:
        print(" - 失败：", f)
    for s in SKIP:
        print(" - 跳过：", s)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
