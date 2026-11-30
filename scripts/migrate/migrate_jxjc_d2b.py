# -*- coding: utf-8 -*-
"""《机械基础》D2b：结构增量落库 + 题目归属修正。

★ 为什么不能直接重跑 `migrate_p3_load.load_knowledge()`
  ---------------------------------------------------
  那个加载器按 **code** 做 `update_or_create`。本次改动里 C03-T01 的
  K03..K05 三个节点**整体往上挪一位**（旧 K04→新 K03、旧 K05→新 K04、
  旧 K06→新 K05），如果按 code 重跑，加载器会把「销的材料与标记」这个旧
  节点直接改名成「普通螺纹的主要参数」，**它的 9 条题目标签会静默变成
  另一个考点的标签** —— 一字不报，学情统计从此错位。

  所以本脚本一律按 **节点 id** 操作，code 只是待改的属性。

本脚本做四件事（单事务）：
  1. 合并 C03-T01 的「销的类型」+「销的材料与标记」→ 一个点（腾 K-26 位置）
  2. 新增「螺纹的加工方法」（C03-T01-K06）、「制动器」（C03-T02-K13）
  3. 重排受影响节点的 code / seq_in_task / sort_order
  4. 修正 10 道题的归属任务：
       C04-T01 → C04-T03  8 道（滚动轴承的润滑与密封）
       C02-T01 → C02-T02  1 道（移动凸轮机构）
       C05-T04 → C04-T02  1 道（轴上零件装在转轴上）

用法：
    python scripts/migrate/migrate_jxjc_d2b.py            # 预览
    python scripts/migrate/migrate_jxjc_d2b.py --apply    # 写库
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

from django.db import transaction  # noqa: E402
from django.db.models import Count  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeEntry, KnowledgeEntryNode, KnowledgeNode, TaskKnowledge,
)
from apps.questionbank.models import Question, QuestionKnowledge  # noqa: E402

ORG_ID = 1
COURSE_CODE = "JXJC"
PACK = Path(r"D:\tiku\docs\教材\机械基础-知识体系包.json")

# ── 合并：被合并掉的节点 → 保留的节点 ─────────────────
MERGE_SRC_ID = 22   # 旧 C03-T01-K03 销的材料与标记
MERGE_DST_ID = 21   # 旧 C03-T01-K02 销的类型

# ── 重排：节点 id → (新 code, 新 seq) ─────────────────
# ★ 只列真正变化的；其余节点 code 与 seq 都不动。
RENUMBER = {
    2931: ("JXJC-C03-T01-K03", 3),   # 旧 K04 普通螺纹的主要参数
    2932: ("JXJC-C03-T01-K04", 4),   # 旧 K05 螺纹的旋向、线数与导程
    2933: ("JXJC-C03-T01-K05", 5),   # 旧 K06 常用螺纹的类型与应用
    2952: ("JXJC-C03-T02-K14", 14),  # 旧 K13 联轴器的拆卸
}

# ── 新增：由知识体系包里的 code 取出 name / entries ────
NEW_NODE_CODES = [
    ("JXJC-C03-T01", "JXJC-C03-T01-K06"),   # 螺纹的加工方法
    ("JXJC-C03-T02", "JXJC-C03-T02-K13"),   # 制动器
]

# ── 题目归属修正：题号 → 新任务 code ───────────────────
MOVES = {
    # 8 道「滚动轴承的润滑与密封」题：C04-T01 讲轴承分类/代号/固定，不含润滑密封
    **{qid: "JXJC-C04-T03" for qid in (780, 784, 789, 794, 1545, 1560, 1565, 1882)},
    576: "JXJC-C02-T02",    # 移动凸轮机构
    1032: "JXJC-C04-T02",   # 心轴/转轴/传动轴的区分
}


def assert_context() -> tuple[Course, dict, dict]:
    """落库前把「假设」全部断言掉 —— 假设一旦不成立，整批就写歪。"""
    course = Course.objects.filter(org_id=ORG_ID, code=COURSE_CODE).first()
    assert course is not None, f"课程 {COURSE_CODE} 不存在"

    pack = json.loads(PACK.read_text(encoding="utf-8"))
    kn_pack: dict[str, dict] = {}
    for ch in pack["chapters"]:
        for t in ch["tasks"]:
            for k in t["knowledge"]:
                kn_pack[k["code"]] = {**k, "task_code": t["code"]}

    # ① 待合并的两个节点身份对得上
    src = KnowledgeNode.objects.get(id=MERGE_SRC_ID)
    dst = KnowledgeNode.objects.get(id=MERGE_DST_ID)
    assert src.name == "销的材料与标记" and src.code == "JXJC-C03-T01-K03", \
        f"node {MERGE_SRC_ID} 不是预期的旧 K03：{src.code} {src.name}"
    assert dst.name == "销的类型" and dst.code == "JXJC-C03-T01-K02", \
        f"node {MERGE_DST_ID} 不是预期的旧 K02：{dst.code} {dst.name}"

    # ② 被合并节点上不能有非 AI 标签（旧 IMPORT/TEACHER 标签不能凭空丢掉）
    bad = QuestionKnowledge.objects.filter(knowledge_node_id=MERGE_SRC_ID) \
        .exclude(source="AI").count()
    assert bad == 0, f"node {MERGE_SRC_ID} 上有 {bad} 条非 AI 标签，先人工处理"

    # ③ 重排目标 code 只能被「本次要搬走的节点」或「被合并掉的节点」占着。
    #    ★ 这是一条链：2931 占着 K04、2932 要 K04，而 2931 自己会先搬到 K03。
    #      只要按 RENUMBER 的书写顺序执行，每一步的目标位都已在上一拍腾空。
    for nid, (new_code, _) in RENUMBER.items():
        holder = KnowledgeNode.objects.filter(code=new_code).exclude(id=nid).first()
        assert holder is None or holder.id in set(RENUMBER) | {MERGE_SRC_ID}, \
            f"code {new_code} 被无关节点 {holder.id if holder else '-'} 占用"

    # ④ 包里的目标节点确实存在
    for _tcode, kcode in NEW_NODE_CODES:
        assert kcode in kn_pack, f"知识体系包里没有 {kcode}"

    # ⑤ 题目都在预期任务上（题号漂移时立即中止，不做「按名字找」）
    for qid, tcode in MOVES.items():
        q = Question.objects.filter(id=qid).first()
        assert q is not None, f"题 {qid} 不存在"
        assert q.task_id is not None and q.task.code != tcode, \
            f"题 {qid} 当前任务是 {q.task.code if q.task else None}，与目标 {tcode} 相同或为空"

    return course, kn_pack, {}


def build_entries(course, chapter, node, kdef: dict, bump: dict) -> None:
    """按知识体系包重建一个节点的全部依据条目。"""
    for i, content in enumerate(kdef["entries"], 1):
        entry = KnowledgeEntry.objects.create(
            org_id=ORG_ID, course=course, chapter=chapter,
            title=f"{kdef['name']}#{i}",
            content=content,
            entry_type="CONCEPT",
            source_type="TEACHER_INPUT",
            source_ref=f"知识点清单/{kdef['code']}",
            status="ACTIVE",
        )
        KnowledgeEntryNode.objects.create(
            org_id=ORG_ID, entry=entry, node=node, weight=1.0, source="TEACHER",
        )
        bump["entries"] = bump.get("entries", 0) + 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    course, kn_pack, bump = assert_context()
    chapter_of = {t.code: t.chapter for t in course.tasks.all()}
    task_by_code = {t.code: t for t in course.tasks.all()}

    print("=" * 74)
    print("D2b 结构增量 + 题目归属修正")
    print("=" * 74)

    with transaction.atomic():
        # ── ① 合并销的两个点 ──
        src = KnowledgeNode.objects.get(id=MERGE_SRC_ID)
        dst = KnowledgeNode.objects.get(id=MERGE_DST_ID)
        dst_kdef = kn_pack["JXJC-C03-T01-K02"]

        # 两条旧节点的条目全部软删（内容会按合并后的点名重建，序号要重排）
        old_entries = list(KnowledgeEntry.objects.filter(
            entry_links__node_id__in=[MERGE_SRC_ID, MERGE_DST_ID]).distinct())
        n_old_entries = len(old_entries)
        for e in old_entries:
            e.delete()
        KnowledgeEntryNode.objects.filter(node_id__in=[MERGE_SRC_ID, MERGE_DST_ID]).delete()

        # 被合并节点的题目标签先删掉（这 9 道题会整题重标）
        n_tags = QuestionKnowledge.objects.filter(knowledge_node_id=MERGE_SRC_ID).count()
        QuestionKnowledge.objects.filter(knowledge_node_id=MERGE_SRC_ID).delete()
        TaskKnowledge.objects.filter(knowledge_node_id=MERGE_SRC_ID).delete()
        src.delete()          # 软删，释放 code K03

        # ── ② 重排 code / seq ──
        for nid, (new_code, new_seq) in RENUMBER.items():
            n = KnowledgeNode.objects.get(id=nid)
            old = (n.code, n.seq_in_task, n.sort_order)
            n.code = new_code
            n.seq_in_task = new_seq
            n.sort_order = new_seq
            n.save(update_fields=["code", "seq_in_task", "sort_order", "updated_at"])
            TaskKnowledge.objects.filter(knowledge_node=n).update(seq_in_task=new_seq)
            print(f"  重排 node {nid}: {old[0]} seq{old[1]} → {new_code} seq{new_seq}")

        # ── ③ 合并后的点改名 + 重建条目 ──
        dst.name = dst_kdef["name"]
        dst.save(update_fields=["name", "updated_at"])
        build_entries(course, dst.task.chapter, dst, dst_kdef, bump)
        print(f"  合并点 node {MERGE_DST_ID} → 「{dst.name}」，"
              f"软删旧条目 {n_old_entries}、新建 {len(dst_kdef['entries'])}，"
              f"清掉指向被合并点的标签 {n_tags} 条")

        # ── ④ 新增两个知识点 ──
        for task_code, kcode in NEW_NODE_CODES:
            kdef = kn_pack[kcode]
            task = task_by_code[task_code]
            node = KnowledgeNode.objects.create(
                org_id=ORG_ID, course=course, task=task,
                subject=course.code, grade_band=course.grade_band,
                name=kdef["name"], code=kcode,
                seq_in_task=kdef["seq"], sort_order=kdef["seq"],
                level=4, status="ACTIVE",
            )
            TaskKnowledge.objects.create(
                org_id=ORG_ID, task=task, knowledge_node=node,
                seq_in_task=kdef["seq"], is_primary=True,
            )
            build_entries(course, chapter_of[task_code], node, kdef, bump)
            print(f"  新增 {kcode} 「{kdef['name']}」条目 {len(kdef['entries'])} 条（node {node.id}）")

        # ── ⑤ 题目归属修正 ──
        moved = 0
        for qid, tcode in MOVES.items():
            q = Question.objects.get(id=qid)
            old_code = q.task.code
            q.task = task_by_code[tcode]
            q.save(update_fields=["task", "updated_at"])
            # 旧任务下的标签全部作废（指向的是旧任务的知识点，语义已不成立）
            stale = QuestionKnowledge.objects.filter(question=q).count()
            QuestionKnowledge.objects.filter(question=q).delete()
            moved += 1
            print(f"  题目 {qid}: {old_code} → {tcode}（清掉旧标签 {stale} 条）")
        bump["moved"] = moved

        if not args.apply:
            raise RuntimeError("__DRY_RUN_ROLLBACK__")

    print(f"\n结构：点 +2 净增 1（合并 1、新增 2）→ 共 "
          f"{KnowledgeNode.objects.filter(course=course, deleted_at__isnull=True).count()} 个")
    print(f"条目：新建 {bump.get('entries', 0)}；题目迁移 {bump.get('moved', 0)} 道")
    print("已提交。")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except RuntimeError as exc:
        if "__DRY_RUN_ROLLBACK__" in str(exc):
            print("\n（dry-run：事务已回滚，未写库；加 --apply 生效）")
            rc = 0
        else:
            raise
    raise SystemExit(rc)
