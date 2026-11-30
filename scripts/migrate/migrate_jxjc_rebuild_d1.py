# -*- coding: utf-8 -*-
"""JXJC《机械基础》知识体系重建 —— D1：结构入库（不动题目标签）。

决策（2026-11-08 用户确认，按推荐处理）：
  A 章名/任务名按教材全量改；
  B 69 道 TESTAP 探针题软删（它们不是教学题，把课程题数虚报成 2014）；
  C 1984 条题目标签留档后清空重标 —— 留档已做（机械基础-旧题目标签留档-20261108.json），
    清空留到 D2，本脚本**不动 question_knowledge**；
  D 分两步：本脚本只建结构，验收后再 D2。

★ 零迁移手法：旧库第 4 章只有 T01/T02 两个任务，新体系要 T03，而旧 C06-T01
  （id=22，挂着 69 道润滑题）的内容正好就是新的 C04-T03。因此**就地改 code/chapter/seq/name**，
  不新建任务、不 UPDATE 任何 question.task_id —— 69 道题原地归属新任务。

★ 单事务：任一步失败整体回滚。回滚依据见
  `机械基础-重建前快照-20261108.json`（6 章 / 23 任务 / 44 点 / 110 条目 / 1984 标签 / 2014 题归属）。

用法：
    python scripts/migrate/migrate_jxjc_rebuild_d1.py --dry-run
    python scripts/migrate/migrate_jxjc_rebuild_d1.py --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402
django.setup()

from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    Chapter, Course, KnowledgeEntry, KnowledgeEntryNode,
    KnowledgeNode, Task, TaskKnowledge,
)
from apps.questionbank.models import Question  # noqa: E402

PACK = "docs/教材/机械基础-知识体系包.json"
COURSE_CODE = "JXJC"


def assert_port() -> None:
    """核对连的是哪台库。

    ★ 不能用 `inet_server_port()` 判断：15433 是宿主映射端口，进容器就是 4321/5432，
      `inet_server_port()` 永远报容器内端口，按它判会把正确的连接误杀（实测踩过）。
      正确判据是 **settings 里配置的 PORT**（即连接串端口）＋ **数据特征**。
    """
    from django.conf import settings
    cfg = settings.DATABASES["default"]
    print(f"数据库      {cfg['NAME']} @ {cfg['HOST']}:{cfg.get('PORT')}")
    if str(cfg.get("PORT")) != "15433":
        raise SystemExit(f"[FATAL] 配置端口 {cfg.get('PORT')} ≠ 15433，已中止")

    with connection.cursor() as c:
        c.execute("select count(*) from question where course_id=1 and deleted_at is null")
        n_q = c.fetchone()[0]
        c.execute("select count(*) from chapter where course_id=1 and deleted_at is null")
        n_ch = c.fetchone()[0]
    print(f"数据特征    JXJC 章 {n_ch} / 题 {n_q}")
    if n_q == 0 or n_ch == 0:
        raise SystemExit("[FATAL] 库内没有 JXJC 数据，可能连错了库")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库；缺省只做 dry-run")
    args = ap.parse_args()
    dry = not args.apply

    pack = json.load(open(PACK, encoding="utf-8"))
    print(f"知识包      {len(pack['chapters'])} 章 / "
          f"{sum(len(c['tasks']) for c in pack['chapters'])} 任务 / "
          f"{pack['meta']['counts']['knowledge_nodes']} 点 / "
          f"{pack['meta']['counts']['knowledge_entries']} 条")
    assert_port()
    print("模式        " + ("DRY-RUN（不写库）" if dry else "APPLY（单事务写库）"))

    course = Course.objects.filter(code=COURSE_CODE).first()
    if not course:
        raise SystemExit(f"[FATAL] 课程 {COURSE_CODE} 不存在")
    org = course.org
    print(f"课程        id={course.id} {course.name}（org={org.id}）")

    # ── 前置断言：确认零迁移的前提成立 ──
    t_old = Task.objects.filter(course=course, code="JXJC-C06-T01").first()
    if not t_old:
        # 二次运行时会已改名，退化为按新 code 找
        t_old = Task.objects.filter(course=course, code="JXJC-C04-T03").first()
        if not t_old:
            raise SystemExit("[FATAL] 找不到旧 C06-T01，也没有已迁好的 C04-T03")
        print("  说明：C06-T01 已迁移过，本次按新 code 处理")
    n_lube = Question.objects.filter(task=t_old, deleted_at__isnull=True).count()
    print(f"润滑任务    id={t_old.id} code={t_old.code} 题数={n_lube}")

    ch6 = Chapter.objects.filter(course=course, seq=6).first()
    t_seal = Task.objects.filter(course=course, code="JXJC-C06-T02").first()

    # 旧知识点里 code 不在新包的，需要软删（旧 44 点中 C06 的两个）
    new_node_codes = {k["code"] for c in pack["chapters"]
                      for t in c["tasks"] for k in t["knowledge"]}
    old_nodes = list(KnowledgeNode.objects.filter(course=course, deleted_at__isnull=True))
    stale_nodes = [n for n in old_nodes if n.code not in new_node_codes]
    print(f"旧知识点    {len(old_nodes)} 个，其中 code 不在新包需软删 {len(stale_nodes)} 个："
          f"{[n.code for n in stale_nodes]}")

    old_entry_count = KnowledgeEntry.objects.filter(course=course, deleted_at__isnull=True).count()
    print(f"旧条目      {old_entry_count} 条（将软删，快照已留）")

    # TESTAP 探针题
    #
    # ★ 识别特征不止 "TESTAP" 一个。实测 69 道无任务 DRAFT 题里只有 39 道写 TESTAP，
    #   另 30 道换成 entry_id 编号提问（「知识库条目 2354 的正文内容是…」
    #   「该条内容被说明用于通过哪一级闸门」）。两类都是知识库自检探针，
    #   不是教学题 —— 但它们混在本课程里，把课程题数虚报成 2014（真实教学题 1945）。
    #   判据：无任务 + DRAFT + 题干为元数据探针特征，三者同时成立才删。
    PROBE_MARKS = ("TESTAP", "entry_id", "知识库", "条目", "够长的知识库内容",
                   "L1 闸门", "用于测试")
    probes = list(Question.objects.filter(
        course=course, task__isnull=True, deleted_at__isnull=True
    ).values_list("id", "stem_text", "status"))
    probe_ids = [qid for qid, s, st in probes
                 if st == "DRAFT" and any(m in (s or "") for m in PROBE_MARKS)]
    n_mark = sum(1 for _, s, _ in probes if any(m in (s or "") for m in PROBE_MARKS))
    print(f"TESTAP 探针题 待软删 {len(probe_ids)} 道 / 无任务题共 {len(probes)} 道"
          f"（命中探针特征 {n_mark} 道）")
    if len(probe_ids) != len(probes):
        left = [q for q in probes if q[0] not in set(probe_ids)]
        raise SystemExit(f"[FATAL] 还有 {len(left)} 道无任务题不匹配探针特征，拒绝批量软删：\n"
                         + "\n".join(f"  [{i}] {st} {(s or '')[:70]}" for i, s, st in left))

    if dry:
        print("\n[DRY-RUN] 以上为计划动作，未写库。")
        return 0

    now = timezone.now()
    stats: dict[str, int] = {}

    def bump(k: str, n: int = 1) -> None:
        stats[k] = stats.get(k, 0) + n

    with transaction.atomic():
        # ── 1. 章：seq 1–5 按教材改名；第 6 章软删 ──
        for ch_d in pack["chapters"]:
            ch = Chapter.objects.filter(course=course, seq=ch_d["seq"], deleted_at__isnull=True).first()
            if not ch:
                raise SystemExit(f"[FATAL] 第 {ch_d['seq']} 章不存在")
            changed = []
            if ch.name != ch_d["name"]:
                changed.append(f"name {ch.name} → {ch_d['name']}")
                ch.name = ch_d["name"]
            if ch.code != ch_d["code"]:
                changed.append(f"code {ch.code} → {ch_d['code']}")
                ch.code = ch_d["code"]
            if changed:
                ch.save(update_fields=["name", "code"])
                bump("chapter_renamed")
                print(f"  章 C{ch_d['seq']:02d} " + "; ".join(changed))

        if ch6:
            n_tasks_in_ch6 = Task.objects.filter(chapter=ch6, deleted_at__isnull=True).count()
            # 先把 T02 软删（0 题），再看第 6 章是否已空
            if t_seal:
                n_seal_q = Question.objects.filter(task=t_seal, deleted_at__isnull=True).count()
                if n_seal_q:
                    raise SystemExit(f"[FATAL] C06-T02 下有 {n_seal_q} 道题，不能直接软删")
                t_seal.deleted_at = now
                t_seal.save(update_fields=["deleted_at"])
                bump("task_soft_deleted")
                print(f"  任务 C06-T02（密封，0 题）已软删")
                n_tasks_in_ch6 -= 1
            if n_tasks_in_ch6 == 0:
                ch6.deleted_at = now
                ch6.save(update_fields=["deleted_at"])
                bump("chapter_soft_deleted")
                print(f"  章 C06（润滑与密封）已并入 C04-T03，软删")
            else:
                print(f"  [WARN] 第 6 章仍有 {n_tasks_in_ch6} 个任务，暂不软删")

        # ── 2. 任务：C06-T01 → C04-T03（零迁移），其余改教材全名 ──
        ch4 = Chapter.objects.filter(course=course, seq=4, deleted_at__isnull=True).first()
        t03_def = None
        for ch_d in pack["chapters"]:
            for t_d in ch_d["tasks"]:
                if t_d["code"] == "JXJC-C04-T03":
                    t03_def = (ch_d, t_d)
        if not t03_def:
            raise SystemExit("[FATAL] 包内没有 C04-T03")

        # 先做“就地迁移”，再统一按 code 更新名字
        if t_old.code != "JXJC-C04-T03":
            other = Task.objects.filter(course=course, code="JXJC-C04-T03",
                                        deleted_at__isnull=True).exclude(pk=t_old.pk).first()
            if other:
                raise SystemExit(f"[FATAL] 已存在 C04-T03（id={other.id}），无法就地迁移")
            t_old.code = "JXJC-C04-T03"
            t_old.chapter = ch4
            t_old.seq = 3
            t_old.name = t03_def[1]["name"]
            t_old.save(update_fields=["code", "chapter", "seq", "name"])
            bump("task_migrated")
            print(f"  任务 id={t_old.id} C06-T01 → C04-T03（chapter=4, seq=3），"
                  f"{n_lube} 道题无需迁移")

        for ch_d in pack["chapters"]:
            ch = Chapter.objects.get(course=course, seq=ch_d["seq"], deleted_at__isnull=True)
            for t_d in ch_d["tasks"]:
                task = Task.objects.filter(course=course, code=t_d["code"],
                                           deleted_at__isnull=True).first()
                if not task:
                    task = Task.objects.create(
                        org=org, course=course, chapter=ch, seq=t_d["seq"],
                        code=t_d["code"], name=t_d["name"], status="ACTIVE")
                    bump("task_created")
                    print(f"  任务 新建 {t_d['code']}")
                elif task.name != t_d["name"]:
                    old_name = task.name
                    task.name = t_d["name"]
                    task.save(update_fields=["name"])
                    bump("task_renamed")
                    print(f"  任务 {t_d['code']} {old_name} → {t_d['name']}")

        # ── 3. 知识点 + 条目 + 关联 ──
        # 先清关联表（无 deleted_at，只能 delete）
        n_tk = TaskKnowledge.objects.filter(task__course=course).delete()[0]
        n_en = KnowledgeEntryNode.objects.filter(org=org,
                                                node__course=course).delete()[0]
        print(f"  关联  TaskKnowledge 删除 {n_tk} 条、KnowledgeEntryNode 删除 {n_en} 条")

        # 旧点里 code 不在新包的软删
        for n in stale_nodes:
            n.deleted_at = now
            n.save(update_fields=["deleted_at"])
            bump("node_soft_deleted")

        # 旧条目全软删（内容基于旧点，已被新体系取代；快照含全字段）
        n_ed = KnowledgeEntry.objects.filter(course=course,
                                            deleted_at__isnull=True).update(deleted_at=now)
        bump("entry_soft_deleted", n_ed)
        print(f"  条目  旧 {n_ed} 条已软删")

        for ch_d in pack["chapters"]:
            ch = Chapter.objects.get(course=course, seq=ch_d["seq"], deleted_at__isnull=True)
            for t_d in ch_d["tasks"]:
                task = Task.objects.get(course=course, code=t_d["code"], deleted_at__isnull=True)
                for k_d in t_d["knowledge"]:
                    node, created = KnowledgeNode.objects.update_or_create(
                        org=org, code=k_d["code"],
                        defaults={
                            "course": course, "task": task,
                            "subject": course.code, "grade_band": course.grade_band,
                            "name": k_d["name"],
                            "seq_in_task": k_d.get("seq"),
                            "sort_order": k_d.get("seq", 0),
                            "level": 4, "status": "ACTIVE",
                        },
                    )
                    bump("node_created" if created else "node_updated")
                    TaskKnowledge.objects.create(
                        org=org, task=task, knowledge_node=node,
                        seq_in_task=k_d.get("seq"), is_primary=True)
                    bump("task_knowledge")

                    for ei, content in enumerate(k_d["entries"], 1):
                        entry = KnowledgeEntry.objects.create(
                            org=org, course=course, chapter=ch,
                            title=f"{k_d['name']}#{ei}",
                            content=content, entry_type="CONCEPT",
                            source_type="TEACHER_INPUT",
                            source_ref=f"知识点清单/{k_d['code']}",
                            status="ACTIVE",
                        )
                        KnowledgeEntryNode.objects.create(
                            org=org, entry=entry, node=node, weight=1.0, source="TEACHER")
                        bump("entry_created")
                        bump("entry_node")

        # ── 4. 软删 69 道 TESTAP 探针题（决策 B）──
        n_probe = Question.objects.filter(id__in=probe_ids).update(deleted_at=now)
        bump("question_probe_removed", n_probe)
        print(f"  题目  TESTAP 探针题 soft-delete {n_probe} 道")

    print("\n===== 入库统计 =====")
    for k in sorted(stats):
        print(f"  {k:<24} {stats[k]}")
    print("\n[D1 完成] 题目标签未动（留待 D2）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
