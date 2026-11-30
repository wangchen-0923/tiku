# -*- coding: utf-8 -*-
"""知识点导入后的**逐条对账**（不是看总数）。

用法：
    python scripts/migrate/verify_knowledge_load.py \
        --pack "docs/教材/零件测量-知识体系包.json" --org-id 1

★★ 为什么不用「行数对不对」做判据：
   行数相等但内容错位是最常见的导入事故——`task.seq` 在章内重排，
   一旦某步 `update_or_create` 用了错的主键，任务会**互相覆盖**，
   总数看上去没变（甚至更"整齐"），只有逐个 code 比才能发现。
   所以这里对章/任务/知识点**逐 code 比对名称与序号**，
   对 681 条依据**逐字比对正文**。

★ 判据全部来自数据包（`--pack`），不看活库的行数口径，
  因此可重复跑、可在任意环境的库上跑。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
# ★ 5432 是另一个项目的库（同名同密码，连错不报错），本项目固定 15433
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()
logging.disable(logging.DEBUG)

from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
    Task,
    TaskKnowledge,
)
from apps.org.models import Org  # noqa: E402


class Checker:
    def __init__(self) -> None:
        self.fails: list[str] = []
        self.n = 0

    def chk(self, cond: bool, msg: str) -> None:
        self.n += 1
        if not cond:
            self.fails.append(msg)
            print(f"  [FAIL] {msg}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True, help="知识体系包路径")
    ap.add_argument("--org-id", type=int, default=1, help="目标机构 id")
    args = ap.parse_args()

    pack = json.loads(Path(args.pack).read_text(encoding="utf-8"))
    code = pack["course"]["code"]
    ck = Checker()

    print("=" * 70)
    print(f"对账 {Path(args.pack).name} → 课程 {code}")
    print("=" * 70)

    org = Org.objects.filter(id=args.org_id).first()
    if org is None:
        print(f"✗ 机构 id={args.org_id} 不存在")
        return 1
    course = Course.objects.filter(org=org, code=code).first()
    ck.chk(course is not None, f"课程 {code} 存在于 org={org.id}")
    if course is None:
        return 1

    ck.chk(course.name == pack["course"]["name"], f"课程名 {course.name}")
    ck.chk(course.grade_band == pack["course"]["grade_band"],
           f"grade_band {course.grade_band}")
    ck.chk(course.level == pack["course"]["level"], f"level {course.level}")
    ck.chk(course.status == "ACTIVE", f"status {course.status}")
    if pack["course"].get("level"):
        ck.chk(course.major_id is not None,
               "课程已挂专业（major 为空会让按专业筛选时看不到课程）")

    # ── 章 / 任务 / 知识点：逐 code 比对 ──
    chaps = {c.seq: c for c in Chapter.objects.filter(course=course)}
    ck.chk(len(chaps) == len(pack["chapters"]),
           f"章数 {len(chaps)} == {len(pack['chapters'])}")
    n_nodes = 0
    for ch_d in pack["chapters"]:
        ch = chaps.get(ch_d["seq"])
        ck.chk(ch is not None and ch.code == ch_d["code"]
               and ch.name == ch_d["name"],
               f"章 {ch_d['seq']} {ch_d['code']} {ch_d['name']}")
        if ch is None:
            continue
        tasks = {t.seq: t for t in Task.objects.filter(course=course, chapter=ch)}
        ck.chk(len(tasks) == len(ch_d["tasks"]),
               f"  {ch_d['code']} 任务数 {len(tasks)} == {len(ch_d['tasks'])}")
        for t_d in ch_d["tasks"]:
            t = tasks.get(t_d["seq"])
            ck.chk(t is not None and t.code == t_d["code"]
                   and t.name == t_d["name"],
                   f"  任务 {t_d['code']} {t_d['name']}")
            if t is None:
                continue
            nodes = list(KnowledgeNode.objects.filter(course=course, task=t)
                         .order_by("seq_in_task"))
            exp = t_d["knowledge"]
            ck.chk(len(nodes) == len(exp),
                   f"    {t_d['code']} 知识点数 {len(nodes)} == {len(exp)}")
            for kn, k_d in zip(nodes, exp):
                n_nodes += 1
                ck.chk(kn.code == k_d["code"] and kn.name == k_d["name"]
                       and kn.seq_in_task == k_d["seq"],
                       f"    节点 {k_d['code']} name/seq 不一致")

    # ── 依据条目：title + 正文逐字比对 ──
    pool: dict[int, dict[str, str]] = {}
    for e in KnowledgeEntry.objects.filter(course=course):
        pool.setdefault(e.chapter_id, {})[e.title] = e.content
    exp_entries = sum(len(k["entries"]) for c in pack["chapters"]
                      for t in c["tasks"] for k in t["knowledge"])
    ck.chk(sum(len(v) for v in pool.values()) == exp_entries,
           f"条目数 {sum(len(v) for v in pool.values())} == {exp_entries}")

    miss, wrong = [], []
    for ch_d in pack["chapters"]:
        ch = chaps.get(ch_d["seq"])
        if ch is None:
            continue
        got = pool.get(ch.id, {})
        for t_d in ch_d["tasks"]:
            for k_d in t_d["knowledge"]:
                for i, content in enumerate(k_d["entries"], 1):
                    title = f"{k_d['name']}#{i}"
                    if title not in got:
                        miss.append(f"{k_d['code']}#{i}")
                    elif got[title] != content:
                        wrong.append(f"{k_d['code']}#{i}")
    ck.chk(not miss, f"依据全部落库（缺 {len(miss)}）{miss[:3]}")
    ck.chk(not wrong, f"正文逐字一致（不一致 {len(wrong)}）{wrong[:3]}")

    # ── 关联与主归属 ──
    links = KnowledgeEntryNode.objects.filter(entry__course=course).count()
    ck.chk(links == exp_entries, f"条目↔知识点关联 {links} == {exp_entries}")
    tk = TaskKnowledge.objects.filter(knowledge_node__course=course)
    ck.chk(tk.count() == n_nodes, f"任务↔知识点 {tk.count()} == {n_nodes}")
    bad = [x.knowledge_node.code for x in tk if not x.is_primary]
    ck.chk(not bad, f"全部 is_primary=True（异常 {len(bad)}）{bad[:3]}")
    # ★ 一个知识点只能挂一个任务（撞 uq_task_knowledge_primary 会整事务回滚）
    multi = [c for c in KnowledgeNode.objects.filter(course=course)
             .values_list("code", flat=True)
             if TaskKnowledge.objects.filter(knowledge_node__code=c).count() != 1]
    ck.chk(not multi, f"每点恰好一个归属任务（异常 {len(multi)}）{multi[:3]}")

    # ── 无串挂 ──
    ck.chk(KnowledgeNode.objects.filter(code__startswith=f"{code}-")
           .exclude(course=course).count() == 0,
           f"编码前缀 {code}- 的节点全都挂在本课程下")
    ck.chk(KnowledgeEntry.objects.filter(
        title__contains="#").filter(chapter__course=course)
        .exclude(course=course).count() == 0,
        "本章条目没有挂到别的课程")

    print()
    print(f"结论：检查 {ck.n} 项，" + ("全部通过" if not ck.fails
                                     else f"{len(ck.fails)} 项失败"))
    return 0 if not ck.fails else 1


if __name__ == "__main__":
    sys.exit(main())
