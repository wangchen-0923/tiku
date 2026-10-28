"""验收：真题库（P3 主链 · 表结构 + 考点画像 + 命题规范）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=postgres \
    <py3.12> scripts/verify_exam_library.py

★★ 这个脚本要拦住的是「数字错了但谁都看不出来」的一类故障。

  考点画像的产物是一句话：「这个点近 8 年考了 11 次，7 次考应用层，常配图」。
  它不会报错，只会**说错**。老师拿这句话去定出题深度，错了也发现不了。
  所以每一组都成对：一条钉「应该是这个数」，一条钉「另一种算法会给什么」：

  | 口径 | 算错的表现 |
  |---|---|
  | 只算已校卷 | 未校的残缺卷把次数抬高，「考了 11 次」里有 4 次来路不明 |
  | 窗口锚点 = 库里最新一年 | 用「今年」当锚点，早年真题库全部显示「近 3 年 0 次」 |
  | 一题挂多点各算一次 | 只认主考点 → 次要知识点永远显示「没考过」 |
  | 未归点的题单列 | 「考了 0 次」与「这题还没归点」长得一模一样 |
  | 层级四档 + 未标 | 未标塞进某一档 → 分布形状假，出题建议跟着反 |

★★ 全部在 `transaction.atomic()` 里跑并 `set_rollback(True)`：造的机构、
   用户、试卷、题目一行都不落库。**不在清理里删数据** —— 删不干净会留下
   「某课程下挂着一堆没主的真题」，第二次跑数字就不一样了。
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

from django.db import connection, transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.common.constants import CognitiveLevel, QuestionType  # noqa: E402
from apps.exam.models import (  # noqa: E402
    DEFAULT_SPEC_RULES,
    ExamItem,
    ExamSpec,
)
from apps.exam.selectors import ExamProfile  # noqa: E402
from apps.exam.services import (  # noqa: E402
    ExamItemService,
    ExamPaperService,
    ExamSpecService,
)
from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402

PASS = 0
FAIL = 0
TAG = "exv_"


def check(label: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}   {extra}")


def data(resp):
    d = getattr(resp, "data", None)
    if isinstance(d, dict) and "data" in d:
        return d["data"]
    return d


def code_of(resp) -> str:
    d = getattr(resp, "data", None)
    return str(d.get("code") or "") if isinstance(d, dict) else ""


def new_school(name: str) -> Org:
    return Org.objects.create(
        name=name, short_name=name[:6], type=OrgType.SCHOOL, status="ACTIVE",
        ai_config={}, grading_config={"student_no_default_digits": 8},
        quota_config={},
    )


def make_course(org: Org, code: str, name: str) -> Course:
    return Course.objects.create(org=org, name=name, code=code)


def make_user(org: Org, tag: str) -> User:
    return User.objects.create_user(
        username=f"{TAG}{tag}", password="x", org=org,
        real_name=f"验收{tag}", role=Role.TEACHER,
    )


def client_of(user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def main() -> int:
    print("=" * 74)
    print("  真题库验收（P3：表结构 / 考点画像 / 命题规范）")
    print("=" * 74)

    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("  [FAIL] 必须在 PostgreSQL 上跑（sqlite 是空壳副本）")
        return 2

    with transaction.atomic():
        # ══════════════════════════════════════════════════
        print("\n【A】结构：五张表 / 真题不进题库 / 画像不建表")
        # ══════════════════════════════════════════════════
        tables = set(connection.introspection.table_names())
        for t in ("exam_paper", "exam_item", "exam_item_node",
                  "exam_item_figure", "exam_spec"):
            check(f"★ 表 {t} 存在", t in tables)

        # ★ 真题一旦落进 question 表就会污染组卷池；这是唯一可机器判定的证据
        before_q = Question.objects.count()
        check("★★ 没有 node_exam_profile 表（画像现算，不存表）",
              "node_exam_profile" not in tables)

        fields = {f.name for f in ExamItem._meta.get_fields()}
        check("★★ exam_item 没有任何指向 question 的外键",
              not any(f for f in fields if f == "question"),
              str(sorted(fields))[:160])

        # ══════════════════════════════════════════════════
        print("\n【B】录卷闸门（四道）")
        # ══════════════════════════════════════════════════
        org = new_school(f"{TAG}甲校")
        course = make_course(org, "JXJC", "机械基础")
        other_course = make_course(org, "JXZT", "机械制图")
        n1 = KnowledgeNode.objects.create(
            org=org, course=course, name="带传动 · 传动比", subject="JXJC",
            code="JXJC-K01")
        n2 = KnowledgeNode.objects.create(
            org=org, course=course, name="螺纹连接 · 自锁", subject="JXJC",
            code="JXJC-K02")
        n_other = KnowledgeNode.objects.create(
            org=org, course=other_course, name="三视图", subject="JXZT",
            code="JXZT-K01")
        teacher = make_user(org, "甲")
        c = client_of(teacher)

        r = c.post("/api/v1/exams/papers/", {
            "course_id": course.id, "title": "2020 学年期末",
            "exam_type": "SCHOOL", "year": 2020, "item_count": 2,
        }, format="json")
        check("★ 建卷成功", r.status_code == 201, str(code_of(r)))
        pid = (data(r) or {}).get("id")

        r = c.post("/api/v1/exams/papers/", {
            "course_id": course.id, "title": "2020 学年期末",
            "exam_type": "SCHOOL", "year": 2020,
        }, format="json")
        check("★★ 同课程同年同名重复录 → 409 EXAM.PAPER_DUPLICATE",
              r.status_code == 409 and code_of(r) == "EXAM.PAPER_DUPLICATE",
              f"{r.status_code} {code_of(r)}")
        check("★ 重复回执带已有卷 id（老师能点过去核）",
              (data(r) or {}).get("paper_id") == pid, str(data(r)))

        r = c.post("/api/v1/exams/papers/", {
            "course_id": course.id, "title": "2020 学年期末",
            "exam_type": "SCHOOL", "year": 2019,
        }, format="json")
        check("★ 同名不同年不算重复", r.status_code == 201, str(code_of(r)))

        # ── 闸门 2：缺题不许标已校 ──
        def add_item(seq: int, **kw):
            payload = {
                "seq": seq, "question_type": QuestionType.SINGLE_CHOICE,
                "stem_text": f"第 {seq} 题：某车间一台带式输送机……",
                "options": [{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}],
                "answer_text": "A",
            }
            payload.update(kw)
            return c.post(f"/api/v1/exams/papers/{pid}/items/", payload, format="json")

        r = add_item(1)
        check("★ 录题成功", r.status_code == 201, str(code_of(r)))

        r = c.post(f"/api/v1/exams/papers/{pid}/verify/", {"verified": True},
                   format="json")
        check("★★ 卷面 2 题只录了 1 题 → 409 不许标已校",
              r.status_code == 409 and code_of(r) == "EXAM.PAPER_INCOMPLETE",
              f"{r.status_code} {code_of(r)}")
        check("★★ 回执说清「还差几题」",
              (data(r) or {}).get("missing") == 1, str(data(r)))

        r = c.patch(f"/api/v1/exams/papers/{pid}/", {"verified": True},
                    format="json")
        check("★★ verified 不能走 PATCH 改（否则闸门等于没有）",
              r.status_code == 400, f"{r.status_code} {str(data(r))[:80]}")

        # ── 闸门 3：题号冲突 ──
        r = add_item(1)
        check("★★ 卷内题号重复 → 409 EXAM.ITEM_SEQ_CONFLICT",
              r.status_code == 409 and code_of(r) == "EXAM.ITEM_SEQ_CONFLICT",
              f"{r.status_code} {code_of(r)}")

        # ── 闸门 4：跨课程挂点 ──
        r = add_item(2, node_ids=[n_other.id])
        check("★★ 挂别门课的知识点 → 400",
              r.status_code == 400 and "不属于本课程" in str(getattr(r, "data", "")),
              f"{r.status_code} {str(getattr(r, 'data', ''))[:80]}")

        r = add_item(2, node_ids=[n1.id], figure_asset_ids=[999999])
        check("★ 不存在的图片 → 404", r.status_code == 404, str(code_of(r)))

        # ══════════════════════════════════════════════════
        print("\n【C】考点画像口径")
        # ══════════════════════════════════════════════════
        img = Asset.objects.create(
            org=org, kind="QUESTION_FIGURE", oss_key=f"zf/{org.id}/exv-a.png",
            mime="image/png", byte_size=10)

        # 重录：2016 一题(APPLY/计算/配图) / 2018 三题 / 2020 两题 / 2019 未校十题
        def paper(year: int, *, title: str | None = None):
            return ExamPaperService.create(
                org_id=org.id, course_id=course.id, year=year,
                title=title or f"{year} 校考", exam_type="SCHOOL")

        def item(p, seq, *, level="", qtype=QuestionType.SINGLE_CHOICE,
                 nodes=(), figs=()):
            return ExamItemService.create(
                org_id=org.id, paper_id=p.id, seq=seq, question_type=qtype,
                stem_text=f"{seq}", cognitive_level=level,
                node_ids=[n.id for n in nodes],
                primary_node_id=nodes[0].id if nodes else None,
                figure_asset_ids=[f.id for f in figs])

        def finalize(p, *, verified=True):
            n = p.items.count()
            ExamPaperService.update(org_id=org.id, paper_id=p.id, item_count=n)
            if verified:
                ExamPaperService.set_verified(
                    org_id=org.id, paper_id=p.id, verified=True)

        p16 = paper(2016)
        item(p16, 1, level=CognitiveLevel.APPLY,
             qtype=QuestionType.CALCULATION, nodes=[n1], figs=[img])
        finalize(p16)

        p18 = paper(2018)
        item(p18, 1, level=CognitiveLevel.UNDERSTAND, nodes=[n1])
        item(p18, 2, level=CognitiveLevel.APPLY,
             qtype=QuestionType.CALCULATION, nodes=[n1])
        item(p18, 3, level=CognitiveLevel.UNDERSTAND, nodes=[n1, n2])
        finalize(p18)

        p20 = paper(2020)
        item(p20, 1, level=CognitiveLevel.APPLY,
             qtype=QuestionType.CALCULATION, nodes=[n1], figs=[img])
        item(p20, 2, level="", qtype=QuestionType.TRUE_FALSE, nodes=[n1])
        item(p20, 3, level=CognitiveLevel.REMEMBER)   # 谁都没挂
        finalize(p20)

        p19 = paper(2019)
        for i in range(1, 11):
            item(p19, i, level=CognitiveLevel.REMEMBER, nodes=[n1])
        ExamPaperService.update(org_id=org.id, paper_id=p19.id, item_count=10)

        prof = ExamProfile.node_profile(
            org_id=org.id, node_id=n1.id, course_id=course.id)
        check("★★ 只算已校卷：6 题（未校那 10 题不进）",
              prof["total"] == 6, f"total={prof['total']}")
        prof_all = ExamProfile.node_profile(
            org_id=org.id, node_id=n1.id, course_id=course.id, verified_only=False)
        check("★★ 显式关掉口径后才含未校卷（16 题）",
              prof_all["total"] == 16, f"total={prof_all['total']}")
        check("★ 回执带 scope.verified_only，前端能提示口径",
              prof["scope"]["verified_only"] is True
              and prof_all["scope"]["verified_only"] is False)

        check("★★ 近 3 年锚点 = 库里最新一年（2018–2020），不是今年",
              prof["years"]["last"] == 2020
              and prof["recent"] == {"from": 2018, "to": 2020, "count": 5,
                                     "by_year": {"2018": 3, "2019": 0, "2020": 2}},
              str(prof["recent"]))
        check("★★ 趋势用两个不重叠窗口（前 2015–2017 = 1，近 2018–2020 = 5）",
              prof["previous"]["count"] == 1 and prof["trend"] == "UP",
              f"prev={prof['previous']['count']} trend={prof['trend']}")
        check("★★ 未校那 10 题全是「识记」，漏算会让 top_level 变成 REMEMBER",
              prof["level_distribution"]["REMEMBER"] == 0
              and prof["top_level"] == "APPLY",
              f"{prof['level_distribution']} top={prof['top_level']}")
        check("★ 层级四档全列 + 未标单列（和等于总数）",
              prof["level_distribution"] == {
                  "REMEMBER": 0, "UNDERSTAND": 2, "APPLY": 3, "ANALYZE": 0}
              and prof["unlabeled_level"] == 1
              and sum(prof["level_distribution"].values())
              + prof["unlabeled_level"] == prof["total"],
              f"{prof['level_distribution']} unlabeled={prof['unlabeled_level']}")
        check("★ 题型分布只列出现过的（不多塞 9 个 0）",
              prof["type_distribution"] == {
                  "CALCULATION": 3, "SINGLE_CHOICE": 2, "TRUE_FALSE": 1},
              str(prof["type_distribution"]))
        check("★ 配图统计：2/6，比例 0.333，未达「常配图」阈值",
              prof["figure"]["with_figure"] == 2
              and abs(prof["figure"]["ratio"] - 0.333) < 0.001
              and prof["figure"]["hot"] is False, str(prof["figure"]))
        check("★★ 未归点的题单独报 1 道（「考了 0 次」与「没归点」不能混）",
              prof["unassigned_items"] == 1, str(prof["unassigned_items"]))
        check("★ 不给 course_id 时 unassigned_items 是 None 而不是 0",
              ExamProfile.node_profile(
                  org_id=org.id, node_id=n1.id)["unassigned_items"] is None)
        check("★★ 一题挂两点 → 两个点各算一次（次要知识点不是 0 次）",
              ExamProfile.node_profile(
                  org_id=org.id, node_id=n2.id, course_id=course.id)["total"] == 1)
        check("★ 出题建议是能从字段里核出来的规则句",
              "应用" in prof["hint"] and "计算" in prof["hint"], prof["hint"])

        heat = ExamProfile.course_heat(org_id=org.id, course_id=course.id)
        check("★ 热度榜按次数降序，榜首是主考点",
              heat["nodes"] and heat["nodes"][0]["node_id"] == n1.id
              and heat["nodes"][0]["total"] == 6, str(heat["nodes"])[:160])
        check("★ 热度榜同样报未归点题数", heat["unassigned_items"] == 1)

        r = c.get(f"/api/v1/exams/profile/nodes/{n1.id}/?course_id={course.id}")
        body = data(r) or {}
        check("★ 画像接口 200 且带知识点名",
              r.status_code == 200 and body.get("node", {}).get("name") == "带传动 · 传动比",
              str(body)[:120])
        r = c.get(f"/api/v1/exams/profile/nodes/{n1.id}/?verified=maybe")
        check("★★ 口径参数乱写 → 400（不许静默当默认值）",
              r.status_code == 400, f"{r.status_code} {str(data(r))[:80]}")

        # ══════════════════════════════════════════════════
        print("\n【D】机构隔离")
        # ══════════════════════════════════════════════════
        b_org = new_school(f"{TAG}乙校")
        b_course = make_course(b_org, "JXJC", "机械基础")
        b_node = KnowledgeNode.objects.create(
            org=b_org, course=b_course, name="别校知识点", subject="JXJC")
        c2 = client_of(make_user(b_org, "乙"))

        check("★★ 别校读卷子 → 404", c2.get(f"/api/v1/exams/papers/{pid}/").status_code == 404)
        check("★★ 别校读卷内题 → 404",
              c2.get(f"/api/v1/exams/papers/{pid}/items/").status_code == 404)
        check("★★ 别校改卷子 → 404",
              c2.patch(f"/api/v1/exams/papers/{pid}/", {"title": "改"},
                       format="json").status_code == 404)
        check("★★ 别校看本校知识点画像 → 404（不是给全 0）",
              c2.get(f"/api/v1/exams/profile/nodes/{n1.id}/").status_code == 404)
        check("★ 本校看别校知识点 → 404",
              c.get(f"/api/v1/exams/profile/nodes/{b_node.id}/").status_code == 404)
        r = c2.post(f"/api/v1/exams/papers/{pid}/items/", {
            "seq": 9, "question_type": QuestionType.SINGLE_CHOICE,
            "stem_text": "越权", "figure_asset_ids": [img.id],
        }, format="json")
        check("★★ 别校往本校卷子里塞题 → 404", r.status_code == 404,
              f"{r.status_code}")

        # ══════════════════════════════════════════════════
        print("\n【E】命题规范")
        # ══════════════════════════════════════════════════
        r = c.get(f"/api/v1/exams/specs/{course.id}/")
        body = data(r) or {}
        check("★ 没配过 → 返回默认 6 条且 is_default=True",
              r.status_code == 200 and body.get("is_default") is True
              and body.get("rules") == DEFAULT_SPEC_RULES, str(body)[:100])
        check("★ 默认规则确实是 6 组",
              set(body.get("rules") or {}) == {
                  "single_choice", "stem", "judge", "calc",
                  "cognitive_default", "avoid_repeat_window"})

        r = c.put(f"/api/v1/exams/specs/{course.id}/", {
            "rules": {"stem": {"max_chars": 100}},
            "derived_from": {"paper_ids": [pid], "item_count": 6},
        }, format="json")
        body = data(r) or {}
        check("★ 改规范后 is_default=False 且带回溯来源",
              r.status_code == 200 and body.get("is_default") is False
              and body.get("derived_from", {}).get("item_count") == 6,
              str(body)[:120])
        check("★ 再取一次是改过的版本（不是又回默认）",
              (data(c.get(f"/api/v1/exams/specs/{course.id}/")) or {})
              .get("rules") == {"stem": {"max_chars": 100}})

        r = c.put(f"/api/v1/exams/specs/{course.id}/", {"rules": {}}, format="json")
        check("★★ 提交空规则 → 400（不许被解释成「恢复默认」）",
              r.status_code == 400, f"{r.status_code}")

        r = c.post(f"/api/v1/exams/specs/{course.id}/reset/", {}, format="json")
        body = data(r) or {}
        check("★ 恢复默认后 rules 回到 6 条、is_default=True",
              r.status_code == 200 and body.get("rules") == DEFAULT_SPEC_RULES
              and body.get("is_default") is True)
        check("★★ 别校写本校课程的规范 → 404",
              c2.put(f"/api/v1/exams/specs/{course.id}/",
                     {"rules": {"x": 1}}, format="json").status_code == 404)
        check("★ 规范一门课只有一条行（upsert 不叠加）",
              ExamSpec.objects.for_org(org.id).filter(course=course).count() == 1)

        # ══════════════════════════════════════════════════
        print("\n【F】删卷后必须退出统计（题还留着，但不该再算）")
        # ══════════════════════════════════════════════════
        before_del = ExamProfile.node_profile(
            org_id=org.id, node_id=n1.id, course_id=course.id)["total"]
        ExamPaperService.remove(org_id=org.id, paper_id=p20.id)
        after_del = ExamProfile.node_profile(
            org_id=org.id, node_id=n1.id, course_id=course.id)
        check("★★ 软删一套 2 题的卷子后，画像少 2 次",
              after_del["total"] == before_del - 2,
              f"{before_del} → {after_del['total']}")
        check("★★ 卷内题仍在库里（可恢复），但不再被取到",
              ExamItem._base_manager.filter(paper=p20).count() == 3
              and ExamItem.objects.for_org(org.id).filter(paper=p20).count() == 0)
        check("★ 删卷同时把「未归点」那 1 道也带走",
              after_del["unassigned_items"] == 0,
              str(after_del["unassigned_items"]))

        # ══════════════════════════════════════════════════
        print("\n【G】真题不进题库（结构性）")
        # ══════════════════════════════════════════════════
        check("★★ 全程录了 18 道真题，question 表一行没长",
              Question.objects.count() == before_q,
              f"{Question.objects.count()} vs {before_q}")
        check("★ 还在统计里的题 = 15（18 道中删掉那套的 3 道不算）",
              ExamItem.objects.for_org(org.id)
              .filter(paper__course=course).count() == 15,
              str(ExamItem.objects.for_org(org.id)
                  .filter(paper__course=course).count()))
        check("★★ 别校数不到本校真题",
              ExamItem.objects.for_org(b_org.id).count() == 0)

        transaction.set_rollback(True)

    print("\n" + "=" * 74)
    print(f"  通过 {PASS} / 失败 {FAIL}")
    print("=" * 74)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
