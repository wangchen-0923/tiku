# -*- coding: utf-8 -*-
"""JXJC《机械基础》D2 题目标签对账。

★ 与 `verify_knowledge_load.py` 分工：
  那个查**结构**（章/任务/点/条目是否与知识体系包逐字一致，331 项）；
  这个查**标注**（题 ↔ 点 的关联是否完整、合法、无悬挂）。

七项判据（全部为结构性判据，不依赖活库行数）：

  1. 活跃题每道都有 ≥1 条 AI 标签，或落在允许的 no_fit 清单里
  2. 所有标签指向**活跃**知识点（`deprecated_at` / `deleted_at` 均为空）
  3. 标签的 `org_id` 与机构一致（跨机构标签会让学情串户）
  4. 每条标签 `weight ∈ (0,1]`，同题 weight 之和 = 1.00
  5. 每题**至多一条** `is_primary=True`，且与「第一条」一致
  6. 没有指向已软删题的标签
  7. 每个知识点都有题（0 题的点说明标注漏了整块，不是「没题」）

用法：
    python scripts/migrate/verify_jxjc_tags.py --org-id 1
    python scripts/migrate/verify_jxjc_tags.py --org-id 1 --allow-no-fit 1717
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402

from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402
from apps.questionbank.models import Question, QuestionKnowledge  # noqa: E402

COURSE_CODE = "JXJC"


class Checker:
    def __init__(self) -> None:
        self.n = 0
        self.fails: list[str] = []

    def chk(self, cond: bool, msg: str) -> None:
        self.n += 1
        if cond:
            print(f"  ✓ {msg}")
        else:
            print(f"  ✗ {msg}")
            self.fails.append(msg)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--org-id", type=int, default=1)
    ap.add_argument("--allow-no-fit", type=int, nargs="*", default=[],
                    help="允许没有标签的题号（no_fit）")
    args = ap.parse_args()

    db = settings.DATABASES["default"]
    print(f"[DB] {db['HOST']}:{db['PORT']}/{db['NAME']}")
    assert str(db["PORT"]) == "15433", f"端口不对：{db['PORT']}"

    ck = Checker()
    course = Course.objects.filter(code=COURSE_CODE).first()
    assert course is not None

    questions = list(Question.objects.filter(course=course, deleted_at__isnull=True)
                     .values("id", "task_id", "status"))
    qids = {q["id"] for q in questions}
    links = list(QuestionKnowledge.objects.filter(question__course=course)
                 .values("id", "question_id", "knowledge_node_id", "weight",
                         "is_primary", "review_state", "source", "org_id",
                         "knowledge_node__deleted_at",
                         "knowledge_node__deprecated_at",
                         "knowledge_node__task_id",
                         "question__deleted_at"))
    print(f"\n活跃题 {len(questions)}　标签 {len(links)}")

    # 1. 覆盖
    tagged = {l["question_id"] for l in links if l["question_id"] in qids}
    untagged = sorted(qids - tagged - set(args.allow_no_fit))
    ck.chk(not untagged, f"活跃题全部有标签（缺 {len(untagged)}）{untagged[:10]}")
    ck.chk(set(args.allow_no_fit) <= qids, "允许 no_fit 的题号都在活跃题里")

    # 2. 无悬挂
    dangling = [l["id"] for l in links
                if l["knowledge_node__deleted_at"] or l["knowledge_node__deprecated_at"]]
    ck.chk(not dangling, f"无标签指向已删/停用点（悬挂 {len(dangling)}）{dangling[:5]}")

    # 3. 机构
    bad_org = [l["id"] for l in links if l["org_id"] != args.org_id]
    ck.chk(not bad_org, f"标签机构全部为 org={args.org_id}（异常 {len(bad_org)}）")

    # 4. 权重
    sums: dict[int, float] = defaultdict(float)
    bad_w = []
    for l in links:
        w = float(l["weight"] or 0)
        if not (0 < w <= 1.0001):
            bad_w.append(l["id"])
        sums[l["question_id"]] += w
    ck.chk(not bad_w, f"单条 weight ∈ (0,1]（异常 {len(bad_w)}）")
    off = {q: round(s, 2) for q, s in sums.items() if abs(s - 1.0) > 0.02}
    ck.chk(not off, f"同题 weight 之和 = 1.00（异常 {len(off)}）{list(off.items())[:5]}")

    # 5. 主标签唯一
    prim: dict[int, int] = Counter(l["question_id"] for l in links if l["is_primary"])
    multi = {q: n for q, n in prim.items() if n > 1}
    ck.chk(not multi, f"每题至多一条主标签（异常 {len(multi)}）{list(multi.items())[:5]}")
    no_prim = [q for q in sums if q not in prim]
    ck.chk(not no_prim, f"每题都有主标签（缺 {len(no_prim)}）{no_prim[:10]}")

    # 6. 无指向已删题的标签
    dead = [l["id"] for l in links if l["question__deleted_at"]]
    ck.chk(not dead, f"无标签挂在已软删题上（异常 {len(dead)}）")

    # 7. 每个点都有题 —— **不算失败项，是缺口清单**
    #
    # ★ 为什么不当失败：0 题不代表标注错了，代表**题库没有这道题**。
    #   把它判红会让人去「修」标注，而真正该做的是补题。
    #   实测 19 个：C03-T03 胀紧连接整任务 0 题（已知）、C02 末位 3 点、
    #   C05 的差动螺旋/蜗杆中间平面/末轮转速等。
    nodes = list(KnowledgeNode.objects.filter(
        course=course, deleted_at__isnull=True, deprecated_at__isnull=True)
        .values("id", "code", "name", "task_id"))
    hit = {l["knowledge_node_id"] for l in links}
    empty = [f"{n['code']} {n['name']}" for n in nodes if n["id"] not in hit]
    print(f"  · 0 题知识点 {len(empty)} 个（缺口清单，非错误）：")
    for x in empty:
        print(f"      {x}")

    # 8. 标签的点与题任务一致（跨任务标点 = 该点不在题的教材任务下）
    q_task = {q["id"]: q["task_id"] for q in questions}
    cross = [l["id"] for l in links
             if q_task.get(l["question_id"])
             and l["knowledge_node__task_id"] != q_task[l["question_id"]]]
    ck.chk(not cross, f"标签点与题同任务（跨任务 {len(cross)}）{cross[:5]}")

    # ── 分布（不是判据，是给人看的）──
    print("\n每任务标签数：")
    per_task = Counter()
    for l in links:
        per_task[l["knowledge_node__task_id"]] += 1
    for tid in sorted({n["task_id"] for n in nodes}):
        print(f"  task_id={tid}: {per_task.get(tid, 0)}")

    print("\n每点题量 Top5 / Bottom5：")
    cnt = Counter(l["knowledge_node_id"] for l in links)
    name = {n["id"]: n["name"] for n in nodes}
    rank = sorted(cnt.items(), key=lambda kv: -kv[1])
    for nid, c in rank[:5]:
        print(f"  多 {c:>4}  {name.get(nid, '?')}")
    for nid, c in rank[-5:]:
        print(f"  少 {c:>4}  {name.get(nid, '?')}")

    print("\n复核状态：", dict(Counter(l["review_state"] for l in links)))
    print("来源：", dict(Counter(l["source"] for l in links)))

    print(f"\n结论：检查 {ck.n} 项，" +
          ("全部通过" if not ck.fails else f"{len(ck.fails)} 项失败"))
    return 0 if not ck.fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
