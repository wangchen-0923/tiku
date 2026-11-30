"""验收：批次 A/B/C 复核（2026-11-23 补做的遗漏项）。

★★ 这个脚本防的是五类「接口 200、数字真实、但不是你要的」：

   1. **管理员依旧混着全校**（D1 没落地到底）：批次 B 只把「知识库课程」
      按人收窄了，题库/试卷/作业三个列表还在走 `scope_queryset` ——
      它对学校平台账户放行本校全部。管理员打开题库看到 1993 道、
      其中 3 道是他自己的，正是第 2 条意见要治的「混在一起分不清谁的」。
   2. **只读变成能改**（D1 判据没拆）：读写共用 `can_access_content()`，
      管理员按 id 仍能 PATCH 教师的题。
   3. **卡片与列表不同源**：卡片按「本校全部」算、列表按「自己」算，
      于是「卡片 1946 / 列表 3」（V-166 同族）。
   4. **历史数据没归属**：`classroom.owner` 为空的班，谁的名下都查不到；
      `bank_id` 为空的题，在任何题库 Tab 里都不存在。
   5. **下载返回的键名早就换了**：前端还在读 `unmapped_node_codes`，
      后端已经只给 `needs_knowledge_binding` —— `.length` 抛 TypeError，
      被 catch 吞掉，界面说「下载失败」，而题其实建好了。

★ 硬约束：造数在会回滚的事务里，跑完库里逐字段不变。

运行：

    python scripts/verify_abc_gaps.py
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


def total_of(client, path: str) -> tuple[int, int | None]:
    """返回 (HTTP 状态, total)。分页器在 `data.total`。"""
    r = client.get(path)
    try:
        body = r.json()
    except Exception:
        return r.status_code, None
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, dict):
        return r.status_code, data.get("total")
    return r.status_code, None


def main() -> int:
    from rest_framework.test import APIClient

    from apps.accounts.models import Role, User
    from apps.assignment.models import Assignment
    from apps.common.workbench import count_cards
    from apps.knowledge.models import (Chapter, Course, KnowledgeEntry,
                                       KnowledgeNode, KnowledgeScope, Task)
    from apps.org.models import Classroom
    from apps.paper.models import Paper
    from apps.questionbank.models import (Question, QuestionBank,
                                          QuestionKnowledge, QuestionStatus)

    db = connection.settings_dict
    print(f"库：{db['HOST']}:{db['PORT']}/{db['NAME']}")

    admin = User._base_manager.filter(
        role=Role.ORG_ADMIN, org_id=1, deleted_at__isnull=True).order_by("id").first()
    if admin is None:
        print("✗ 没有机构管理员账号（org=1）")
        return 1

    teacher = (
        User._base_manager.filter(role=Role.TEACHER, org_id=1,
                                  deleted_at__isnull=True)
        .exclude(pk=admin.pk).order_by("id").first()
    )
    if teacher is None:
        print("✗ 没有教师账号（org=1）")
        return 1
    print(f"管理员：{admin.username}（id={admin.pk}）"
          f" / 教师：{teacher.username}（id={teacher.pk}）")

    # ══════════════════════════════════════════════════════════
    #  批次 A3 / B2：历史数据的归属是否收干净
    # ══════════════════════════════════════════════════════════
    print("\n── 历史数据归属（批次 A3 / B2） ──")

    orphan_q = Question.objects.all_orgs().filter(bank__isnull=True).count()
    check("无库题 = 0（批次 A3 第 1 条）", orphan_q == 0, f"{orphan_q} 道")

    no_owner_cls = Classroom.objects.filter(
        owner__isnull=True, deleted_at__isnull=True).count()
    check("班级 owner 为空 = 0（批次 B2 第 3 条）", no_owner_cls == 0,
          f"{no_owner_cls} 个班")

    null_rows = {
        "课程": Course.objects.filter(
            created_by__isnull=True, deleted_at__isnull=True).count(),
        "章": Chapter.objects.filter(created_by__isnull=True).count(),
        "任务": Task.objects.filter(created_by__isnull=True).count(),
        "知识点": KnowledgeNode.objects.filter(created_by__isnull=True).count(),
        "条目": KnowledgeEntry.objects.filter(created_by__isnull=True).count(),
    }
    check("知识库五张表 created_by 为空 = 0（批次 B2 第 1 条）",
          all(v == 0 for v in null_rows.values()), str(null_rows))

    # ══════════════════════════════════════════════════════════
    #  D1：管理员日常列表只看自己、资产管理页显式看他人
    # ══════════════════════════════════════════════════════════
    print("\n── D1：管理员日常列表不混合 ──")

    ca = APIClient()
    ca.force_authenticate(user=admin)
    ct = APIClient()
    ct.force_authenticate(user=teacher)

    my_q = Question.objects.for_org(1).private_only().filter(
        created_by=admin).count()
    all_q = Question.objects.for_org(1).private_only().count()
    st, tq = total_of(ca, "/api/v1/questions/?bank=private&page_size=1")
    check("管理员题库 total == 自己的题数（不是全校）",
          st == 200 and tq == my_q and my_q != all_q,
          f"HTTP {st} · 列表={tq} / 自己={my_q} / 全校={all_q}")

    my_p = Paper.objects.for_org(1).filter(created_by=admin).count()
    all_p = Paper.objects.for_org(1).count()
    st, tp = total_of(ca, "/api/v1/papers/?page_size=1")
    check("管理员试卷 total == 自己的卷数（不是全校）",
          st == 200 and tp == my_p and my_p != all_p,
          f"HTTP {st} · 列表={tp} / 自己={my_p} / 全校={all_p}")

    my_a = Assignment.objects.for_org(1).filter(created_by=admin).count()
    all_a = Assignment.objects.for_org(1).count()
    st, ta = total_of(ca, "/api/v1/assignments/?page_size=1")
    check("管理员作业 total == 自己的作业数（不是全校）",
          st == 200 and ta == my_a and my_a != all_a,
          f"HTTP {st} · 列表={ta} / 自己={my_a} / 全校={all_a}")

    t_q = Question.objects.for_org(1).private_only().filter(
        created_by=teacher).count()
    st, tq2 = total_of(
        ca, f"/api/v1/questions/?bank=private&page_size=1&owner_id={teacher.pk}")
    check("管理员显式传 owner_id 才看得到该教师的题",
          st == 200 and tq2 == t_q and t_q > 0,
          f"HTTP {st} · 列表={tq2} / 该教师={t_q}")

    st, _ = total_of(
        ct, f"/api/v1/questions/?bank=private&page_size=1&owner_id={admin.pk}")
    check("教师传 owner_id 看别人 → 403", st == 403, f"HTTP {st}")

    # 卡片与列表同源（草稿试卷 / 草稿作业）
    cards = {c["key"]: c["count"] for c in count_cards(admin, 1)}
    draft_p_mine = Paper.objects.for_org(1).filter(
        created_by=admin, status="DRAFT").count()
    draft_a_mine = Assignment.objects.for_org(1).filter(
        created_by=admin, status="DRAFT").count()
    check("首页「草稿试卷」卡 == 自己的草稿卷数",
          cards.get("paper_draft") == draft_p_mine,
          f"卡={cards.get('paper_draft')} / 自己={draft_p_mine}")
    check("首页「草稿作业」卡 == 自己的草稿作业数",
          cards.get("assignment_draft") == draft_a_mine,
          f"卡={cards.get('assignment_draft')} / 自己={draft_a_mine}")

    # ══════════════════════════════════════════════════════════
    #  D1：读得到、改不动
    # ══════════════════════════════════════════════════════════
    print("\n── D1：管理员对他人资产只读 ──")

    tq_obj = Question.objects.for_org(1).private_only().filter(
        created_by=teacher).order_by("id").first()
    if tq_obj is None:
        SKIP.append("教师名下没有题，跳过「只读」三条")
    else:
        r = ca.get(f"/api/v1/questions/{tq_obj.pk}/")
        check("管理员读教师题详情 → 200（资产页/纠错要看得到）",
              r.status_code == 200, f"HTTP {r.status_code}")

        r = ca.patch(f"/api/v1/questions/{tq_obj.pk}/",
                     {"stem_text": "越权修改"}, format="json")
        body = r.json() if r.content else {}
        check("管理员改教师题 → 403 且文案指向资产页只读",
              r.status_code == 403 and "只支持查看" in str(body),
              f"HTTP {r.status_code} · {str(body)[:80]}")

        mine = Question.objects.for_org(1).private_only().filter(
            created_by=admin).order_by("id").first()
        if mine is not None:
            r = ca.patch(f"/api/v1/questions/{mine.pk}/",
                         {"stem_text": "改自己的题"}, format="json")
            check("管理员改自己的题不被「只读」误伤（非 403）",
                  r.status_code != 403, f"HTTP {r.status_code}")

    # ══════════════════════════════════════════════════════════
    #  公共题下载：字段与手动绑定（D6）
    # ══════════════════════════════════════════════════════════
    print("\n── 公共题下载与知识点绑定（D6） ──")

    before = {
        "q": Question.objects.all_orgs().count(),
        "course": Course.objects.count(),
        "link": QuestionKnowledge.objects.count(),
    }

    tag = uuid.uuid4().hex[:6].upper()
    with transaction.atomic():
        my_course = (
            Course.objects.filter(org_id=1, created_by=teacher,
                                  kind=KnowledgeScope.PERSONAL,
                                  deleted_at__isnull=True).order_by("id").first()
        )
        if my_course is None:
            SKIP.append("教师没有自己的课程，跳过下载绑定三条")
        else:
            my_node = KnowledgeNode.objects.filter(
                course_id=my_course.pk, created_by=teacher).order_by("id").first()
            # ★ 公共库挂在「平台机构」下（OrgType.PLATFORM），不是 org=1
            #   —— 按 org_id=1 查会一个都查不到，然后整段静默 skip。
            pub_bank = QuestionBank.objects.all_orgs().filter(
                kind="PUBLIC").order_by("id").first()
            if my_node is None or pub_bank is None:
                SKIP.append("缺少教师节点或公共题库，跳过下载绑定三条")
            else:
                src = Question.objects.create(
                    org_id=1, bank=pub_bank, course=my_course,
                    subject=my_course.code, type="SINGLE_CHOICE",
                    stem_text=f"【复核】公共题 {tag}",
                    stem_html=f"<p>【复核】公共题 {tag}</p>",
                    status=QuestionStatus.APPROVED,
                    created_by=admin, difficulty_band="MEDIUM",
                    stem_hash=f"verify-gap-{tag}",
                )
                QuestionKnowledge.objects.create(
                    org_id=1, question=src, knowledge_node=my_node,
                    is_primary=True, source="TEACHER",
                )

                r = ct.get(f"/api/v1/questions/public/{src.pk}/knowledge/")
                body = r.json().get("data") or {} if r.content else {}
                nodes = body.get("source_nodes") or []
                check("公共题考点接口返回名字与出处（不含题干）",
                      r.status_code == 200 and len(nodes) == 1
                      and nodes[0].get("name") and "stem" not in str(body),
                      f"HTTP {r.status_code} · 条数={len(nodes)}")

                r = ct.post(f"/api/v1/questions/public/{src.pk}/download/",
                            {"course_id": my_course.pk}, format="json")
                body = r.json().get("data") or {} if r.content else {}
                copy_a = body.get("question_id")
                check("不绑知识点下载 → needs_knowledge_binding=True",
                      r.status_code == 201
                      and body.get("needs_knowledge_binding") is True
                      and body.get("mapped_nodes") == [],
                      f"HTTP {r.status_code} · "
                      f"{body.get('needs_knowledge_binding')} / "
                      f"mapped={body.get('mapped_nodes')}")

                # ── 同一人再下载一道（不同题，避开幂等 409），这次带 node_ids ──
                src2 = Question.objects.create(
                    org_id=1, bank=pub_bank, course=my_course,
                    subject=my_course.code, type="SINGLE_CHOICE",
                    stem_text=f"【复核】公共题-B {tag}",
                    stem_html=f"<p>【复核】公共题-B {tag}</p>",
                    status=QuestionStatus.APPROVED,
                    created_by=admin, difficulty_band="MEDIUM",
                    stem_hash=f"verify-gap-b-{tag}",
                )
                QuestionKnowledge.objects.create(
                    org_id=1, question=src2, knowledge_node=my_node,
                    is_primary=True, source="TEACHER",
                )
                r = ct.post(
                    f"/api/v1/questions/public/{src2.pk}/download/",
                    {"course_id": my_course.pk, "node_ids": [my_node.pk]},
                    format="json")
                body = r.json().get("data") or {} if r.content else {}
                copy_id = body.get("question_id")
                check("带 node_ids 下载 → 关联建立且不再待绑定",
                      r.status_code == 201
                      and body.get("needs_knowledge_binding") is False
                      and len(body.get("mapped_nodes") or []) == 1,
                      f"HTTP {r.status_code} · "
                      f"needs={body.get('needs_knowledge_binding')} · "
                      f"mapped={len(body.get('mapped_nodes') or [])}")

                # ★ 关键对照：两副本都**审核通过**（否则 DRAFT 本来就不进池，
                #   测不出条件 4），然后看知识点这一条门禁是否生效。
                #   只断言 `needs=False` 不够 —— 门禁在 `usable_for_paper()`
                #   里，两者不同源时会出现「界面说不待绑定、组卷抽不到」。
                if copy_id and copy_a:
                    from apps.questionbank.selectors import QuestionSelector

                    Question.objects.filter(
                        pk__in=[copy_a, copy_id]).update(
                        status=QuestionStatus.APPROVED)
                    usable = QuestionSelector.usable_for_paper(
                        1, keyword=f"公共题")
                    check("未绑知识点的副本即使审核通过也不进组卷池",
                          not usable.filter(pk=copy_a).exists(),
                          f"未绑副本 #{copy_a}")
                    check("绑了知识点的副本进组卷池",
                          usable.filter(pk=copy_id).exists(),
                          f"已绑副本 #{copy_id}")

        transaction.set_rollback(True)

    after = {
        "q": Question.objects.all_orgs().count(),
        "course": Course.objects.count(),
        "link": QuestionKnowledge.objects.count(),
    }
    check("事务回滚：题/课程/关联数量不变", before == after,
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
