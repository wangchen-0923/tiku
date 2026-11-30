"""验收：知识点个性标签 + 按标签组卷（批次 C · 方案第 4 条）。

★★ 这个脚本防的是四类「看起来对、其实错」：

   1. **标签串人**：标签是个人口味，按 id 就能取别人的标签，
      等于开了个「按 id 窥探别人知识点范围」的口子；
   2. **空标签变全库**：标签挂了 0 个知识点时，如果实现写成
      `if node_ids:` 就跳过过滤 —— 「按标签出题」直接出全库的题，
      接口 200、题目一大堆，最坏的一种错；
   3. **覆盖式写成增量**：界面是多选框，提交的是最终结果；
      写成增量的话，取消勾选永远不生效；
   4. **删标签留关联**：`node_count` 说有 12 个知识点，点开是空的。

★ 断言清单（14 条）：
   1~3  建标签 / 重名 400 / 颜色格式 400
   4~6  打标 / 覆盖式 / node_count 跟着变
   7~9  按标签取题只出标签内节点的题 / 与 node_ids 取交集 / 空标签 0 题
   10   别人的标签 → 403
   11   公共课程节点不能打标 → 403（要先挂载）
   12   别人的标签打不到自己节点 → 403
   13   删标签连关联一起删
   14   列表只见自己的标签

★ 硬约束：造数在会回滚的事务里，跑完库里逐字段不变。

运行：

    python scripts/verify_batch_c_tags.py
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


def expect_err(fn, code: int, label: str, *, contains: str = "") -> None:
    """期望抛 ZfError 且状态码匹配（顺带检查文案关键词）。"""
    from apps.common.exceptions import ZfError

    try:
        fn()
    except ZfError as e:
        msg = str(getattr(e, "detail", "") or e)
        ok = int(getattr(e, "status_code", 0) or 0) == code
        if contains:
            ok = ok and contains in msg
        check(label, ok, f"HTTP {getattr(e, 'status_code', '?')} · {msg[:60]}")
        return
    check(label, False, "没有报错（期望拒绝）")


def main() -> int:
    from apps.accounts.models import Role, User
    from apps.common.exceptions import ZfError
    from apps.knowledge.models import (Chapter, Course, KnowledgeNode,
                                       KnowledgeNodeTag, KnowledgeScope,
                                       KnowledgeTag, Task)
    from apps.knowledge.tags import KnowledgeTagService
    from apps.questionbank.models import (Question, QuestionBank,
                                          QuestionKnowledge, QuestionStatus)
    from apps.questionbank.selectors import QuestionSelector

    db = connection.settings_dict
    print(f"库：{db['HOST']}:{db['PORT']}/{db['NAME']}")

    teachers = list(
        User._base_manager.filter(
            role=Role.TEACHER, org_id=1, deleted_at__isnull=True)
        .order_by("id")[:2]
    )
    if len(teachers) < 2:
        print("✗ 需要两个教师账号（org=1）才能验证「标签不串人」")
        return 1
    teacher, other = teachers[0], teachers[1]
    print(f"教师 A：{teacher.username}（id={teacher.pk}）"
          f" / 教师 B：{other.username}（id={other.pk}）")

    bank = QuestionBank.objects.filter(org_id=1, kind="PRIVATE").first()
    if bank is None:
        print("✗ 库里没有本机构私有题库")
        return 1

    pub = (
        Course.objects.filter(kind=KnowledgeScope.PUBLIC).order_by("id").first()
    )
    if pub is None:
        print("✗ 库里没有公共课程，无法验证「公共课节点不能打标」")
        return 1
    pub_node = KnowledgeNode.objects.filter(course_id=pub.pk).first()
    if pub_node is None:
        print("✗ 公共课程没有知识点")
        return 1

    before_tags = KnowledgeTag.objects.count()
    tag = uuid.uuid4().hex[:8].upper()

    with transaction.atomic():
        # ── 造一棵属于教师 A 的小树：3 个节点 ──
        course = Course.objects.create(
            org_id=1, code=f"VC{tag}", name=f"标签验收课 {tag}",
            created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        chapter = Chapter.objects.create(
            org_id=1, course=course, subject=course.code, seq=1,
            name="验收章", created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        task = Task.objects.create(
            org_id=1, course=course, chapter=chapter, seq=1,
            name="验收任务", code=f"VCT{tag}",
            created_by=teacher, kind=KnowledgeScope.PERSONAL,
        )
        nodes = [
            KnowledgeNode.objects.create(
                org_id=1, course=course, task=task,
                code=f"VCK{i}{tag}", name=f"验收知识点{i}", seq_in_task=i,
                created_by=teacher, kind=KnowledgeScope.PERSONAL,
            )
            for i in (1, 2, 3)
        ]
        n1, n2, n3 = nodes

        # 两道可用题：q1→n1、q2→n2；n3 故意没题
        qs = []
        for i, node in enumerate((n1, n2), start=1):
            q = Question.objects.create(
                org_id=1, bank=bank, course=course, task=task,
                subject=course.code, type="SINGLE_CHOICE",
                stem_html=f"<p>标签验收题{i}</p>", stem_text=f"标签验收题{i}",
                stem_hash=uuid.uuid4().hex, created_by=teacher,
                status=QuestionStatus.APPROVED,
            )
            QuestionKnowledge.objects.create(
                org_id=1, question=q, knowledge_node=node,
                is_primary=True, source="TEACHER", weight=1.0,
            )
            qs.append(q)
        q1, q2 = qs

        # ── 1. 建 3 个标签 + 1 个空标签 ──
        t_key = KnowledgeTagService.create_tag(
            1, teacher, name=f"重点{tag}", color="#C0392B")
        t_err = KnowledgeTagService.create_tag(
            1, teacher, name=f"易错{tag}", color="#D68910")
        t_pra = KnowledgeTagService.create_tag(
            1, teacher, name=f"实训必考{tag}")
        t_empty = KnowledgeTagService.create_tag(
            1, teacher, name=f"空标签{tag}")
        check(
            "教师可建多个标签（颜色可选）",
            all(x["id"] for x in (t_key, t_err, t_pra, t_empty))
            and t_key["color"] == "#C0392B" and t_pra["color"] == "",
            f"4 个 id={[x['id'] for x in (t_key, t_err, t_pra, t_empty)]}",
        )

        # ── 2. 重名 400 ──
        expect_err(
            lambda: KnowledgeTagService.create_tag(
                1, teacher, name=f"重点{tag}"),
            400, "同名标签 → 400 并指路「直接用它」",
            contains="已经有一个",
        )

        # ── 3. 颜色格式 400 ──
        expect_err(
            lambda: KnowledgeTagService.create_tag(
                1, teacher, name=f"坏颜色{tag}", color="red"),
            400, "颜色不是 #RRGGBB → 400（不静默改成默认色）",
            contains="#RRGGBB",
        )

        # ── 4. 打标 ──
        res = KnowledgeTagService.set_node_tags(
            1, teacher, n1.pk, [t_key["id"], t_err["id"]])
        res2 = KnowledgeTagService.set_node_tags(
            1, teacher, n2.pk, [t_key["id"]])
        check(
            "节点可挂多个标签",
            len(res["tags"]) == 2 and len(res2["tags"]) == 1,
            f"n1={[x['name'] for x in res['tags']]} "
            f"n2={[x['name'] for x in res2['tags']]}",
        )

        # ── 5. 覆盖式：n1 只留「易错」 ──
        res = KnowledgeTagService.set_node_tags(
            1, teacher, n1.pk, [t_err["id"]])
        names = [x["name"] for x in res["tags"]]
        check(
            "提交的是最终结果（覆盖式，不是增量）",
            names == [f"易错{tag}"],
            f"n1={names}",
        )

        # ── 6. node_count 跟着变 ──
        rows = {r["name"]: r["node_count"]
                for r in KnowledgeTagService.list_tags(1, teacher)}
        check(
            "标签列表的 node_count 与打标结果一致",
            rows.get(f"重点{tag}") == 1
            and rows.get(f"易错{tag}") == 1
            and rows.get(f"空标签{tag}") == 0,
            f"重点={rows.get(f'重点{tag}')} 易错={rows.get(f'易错{tag}')} "
            f"空={rows.get(f'空标签{tag}')}",
        )

        # ── 7. 按标签取题：只出标签内节点的题 ──
        got = list(
            QuestionSelector.usable_for_paper(
                1, tag_ids=[t_key["id"]], tag_owner=teacher)
            .values_list("id", flat=True)
        )
        allowed = {n2.pk}
        linked = set(
            QuestionKnowledge.objects.for_org(1)
            .filter(question_id__in=got)
            .values_list("knowledge_node_id", flat=True)
        )
        check(
            "按「重点」取题：q2 在、q1 不在，且取到的题知识点全在标签内",
            got == [q2.pk] and linked <= allowed,
            f"取到={got}（q2={q2.pk} q1={q1.pk}）知识点={sorted(linked)}",
        )

        # ── 8. 标签 + 知识点 → 交集 ──
        inter = list(
            QuestionSelector.usable_for_paper(
                1, tag_ids=[t_err["id"]], node_ids=[n2.pk], tag_owner=teacher)
            .values_list("id", flat=True)
        )
        check(
            "标签与知识点同时给 → 取交集（易错在 n1，与 n2 无交集）",
            inter == [],
            f"取到={inter}",
        )

        # ── 9. 空标签 → 0 题（不是全库）──
        empty_ids = list(
            QuestionSelector.usable_for_paper(
                1, tag_ids=[t_empty["id"]], tag_owner=teacher)
            .values_list("id", flat=True)
        )
        whole = QuestionSelector.usable_for_paper(1).count()
        check(
            "挂了 0 个知识点的标签 → 0 题，绝不回落成全库",
            empty_ids == [] and whole > 0,
            f"空标签={len(empty_ids)} 道 / 全库={whole} 道",
        )

        # ── 10. 别人的标签 → 403 ──
        expect_err(
            lambda: QuestionSelector.usable_for_paper(
                1, tag_ids=[t_key["id"]], tag_owner=other).count(),
            403, "按别人的标签取题 → 403",
            contains="不属于你",
        )

        # ── 11. 公共课程节点不能打标 ──
        expect_err(
            lambda: KnowledgeTagService.set_node_tags(
                1, teacher, pub_node.pk, [t_key["id"]]),
            403, "公共课程库的节点不能打标 → 403（要先挂载）",
            contains="公共课程库",
        )

        # ── 12. 别人的标签打不到自己节点 ──
        foreign = KnowledgeTagService.create_tag(
            1, other, name=f"别人的标签{tag}")
        expect_err(
            lambda: KnowledgeTagService.set_node_tags(
                1, teacher, n3.pk, [foreign["id"]]),
            403, "别人的标签打不到自己的节点 → 403",
            contains="只能用自己的标签",
        )
        check(
            "被拒绝后节点上不留脏关联",
            not KnowledgeNodeTag.objects.for_org(1)
            .filter(node_id=n3.pk).exists(),
            f"n3 关联数={KnowledgeNodeTag.objects.filter(node_id=n3.pk).count()}",
        )

        # ── 13. 删标签连关联一起删 ──
        n_before = KnowledgeNodeTag.objects.filter(
            tag_id=t_err["id"]).count()
        KnowledgeTagService.delete_tag(1, teacher, t_err["id"])
        n_after = KnowledgeNodeTag.objects.filter(
            tag_id=t_err["id"]).count()
        alive = KnowledgeTag.objects.for_org(1).filter(
            pk=t_err["id"]).exists()
        check(
            "删标签 → 关联物理删除、标签软删、列表里消失",
            n_before == 1 and n_after == 0 and not alive,
            f"关联 {n_before}→{n_after}，标签还在={alive}",
        )

        # ── 14. 列表只见自己的标签 ──
        mine = {r["name"] for r in KnowledgeTagService.list_tags(1, teacher)}
        others = {r["name"] for r in KnowledgeTagService.list_tags(1, other)}
        check(
            "两个教师的标签互不可见",
            f"别人的标签{tag}" in others
            and f"别人的标签{tag}" not in mine
            and f"重点{tag}" in mine,
            f"我的 {len(mine)} 个 / 他的 {len(others)} 个",
        )

        # ── 附加：节点详情带 tags（前端右栏直接用） ──
        detail_tags = KnowledgeTagService.tags_of_nodes(
            1, [n1.pk, n2.pk], user=teacher)
        # ★ n1 上一步刚被覆盖成空，所以这里**只应该有 n2**：
        #   如果 n1 还在 map 里，说明清空没生效。
        check(
            "批量取节点标签（列表/树渲染用）一次查完，清空的节点不出现",
            set(detail_tags) == {n2.pk}
            and [x["name"] for x in detail_tags[n2.pk]] == [f"重点{tag}"],
            f"{ {k: [x['name'] for x in v] for k, v in detail_tags.items()} }",
        )

        transaction.set_rollback(True)

    check(
        "事务回滚：标签总数不变",
        KnowledgeTag.objects.count() == before_tags,
        f"{before_tags} → {KnowledgeTag.objects.count()}",
    )

    print()
    print(f"通过 {PASS} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
    for f in FAIL:
        print(" - 失败：", f)
    for s in SKIP:
        print(" - 跳过：", s)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
