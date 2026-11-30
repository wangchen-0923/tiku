# -*- coding: utf-8 -*-
"""JXJC 语义冗余聚类：同一主知识点 + 等价答案 = 同考点同结论的重复题。

★ 为什么需要它（AI 批内判定不够）：

  AI 的 `dup_groups` 是**批内**判定（15 题一批）。C01-T06 有 183 题、分 13 批，
  同一考点的题往往分散在不同批里 —— 所以 AI 给出的组数是**下界**。

  但「同考点同结论」这件事，在 AI 标完之后可以**机械地全量算**：
  主知识点相同 + 正确答案等价 ⇒ 学生做其中任意一道，等于做过这一组。

★ 为什么用「主知识点 + 答案」而不是「题干相似度」：
  题干相似度只能抓文本重复（27 对），抓不到「换个场景说同一句话」
  （如「宝武集团造床身」与「机床床架造床身」都考抗压强度）。

用法：
    python scripts/migrate/cluster_jxjc_dups.py            # 出报告
    python scripts/migrate/cluster_jxjc_dups.py --out xxx.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402
django.setup()

from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question, QuestionKnowledge, QuestionOption,
)

ROOT = r"D:\tiku"
COURSE_CODE = "JXJC"

#: 同答案判等阈值（字符相似度）
SAME_ANSWER = 0.86

#: 判断题答案归一
_TF = {"A": "正确", "B": "错误", "T": "正确", "F": "错误", "对": "正确", "错": "错误"}


def norm(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = re.sub(r"[\s，,。．.；;：:、]+", "", s)
    s = s.replace("＋", "+").replace("～", "~")
    return s.strip()


def cluster_key(q: Question, opts: list[QuestionOption]) -> str:
    """聚类键 —— **按题型选，不能一律用「答案文本」**。

    ★★ 第一版对所有题型都取「正确答案文本」，结果把 7 道完全不同的
      判断题聚成一组：它们的答案都是「正确」，而「正确」两个字
      不含任何考点信息。判据必须是「**这道题问的那件事**」：

        TRUE_FALSE     → 题干（判断题的答案只有对/错，信息全在题干里）
        选择题         → 正确选项的文本（题干可以换场景，结论才是考点）
        填空/简答      → 题干 + 答案（答案是孤立词时，题干才是区分度）

    ★ 题型之间**不互相比较**：判断题和选择题聚到一起没有意义。
    """
    ans = (q.answer_text or "").strip()
    if q.type == "TRUE_FALSE":
        return f"TF|{norm(q.stem_text)}"
    if q.type in ("SINGLE_CHOICE", "MULTI_CHOICE") and opts:
        by_label = {o.label.upper(): (o.content_text or "") for o in opts}
        letters = [c for c in ans.upper() if c in by_label]
        if letters:
            return "MC|" + "｜".join(sorted(norm(by_label[c]) for c in letters))
        return "MC|" + norm(ans)
    return "FB|" + norm(q.stem_text) + "|" + norm(ans)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=rf"{ROOT}\docs\教材\机械基础-语义冗余清单-20261108.json")
    args = ap.parse_args()

    course = Course.objects.filter(code=COURSE_CODE).first()
    assert course is not None

    qs = list(Question.objects.filter(course=course, deleted_at__isnull=True)
              .select_related("task").order_by("id"))
    qmap = {q.id: q for q in qs}

    opts: dict[int, list[QuestionOption]] = defaultdict(list)
    for o in QuestionOption.objects.filter(question__in=qs).order_by("sort_order", "id"):
        opts[o.question_id].append(o)

    # 主知识点（没有主标签的题用第一条 AI 标签兜底）
    prim: dict[int, int] = {}
    for l in (QuestionKnowledge.objects
              .filter(question__course=course, review_state="PENDING")
              .values("question_id", "knowledge_node_id", "is_primary", "weight")
              .order_by("question_id", "-is_primary", "-weight")):
        prim.setdefault(l["question_id"], l["knowledge_node_id"])

    node_name = dict(KnowledgeNode.objects.filter(course=course)
                     .values_list("id", "name"))

    # 按 (主知识点, 归一化答案) 粗分组
    buckets: dict[int, list[tuple[int, str]]] = defaultdict(list)
    no_prim = []
    for q in qs:
        nid = prim.get(q.id)
        if nid is None:
            no_prim.append(q.id)
            continue
        buckets[nid].append((q.id, cluster_key(q, opts.get(q.id, []))))

    groups: list[dict] = []
    for nid, rows in buckets.items():
        # 组内按答案做二次聚类（相似度 ≥ SAME_ANSWER 视为同一结论）
        clusters: list[list[tuple[int, str]]] = []
        for qid, ans in rows:
            if not ans:
                continue
            placed = False
            for cl in clusters:
                if SequenceMatcher(None, cl[0][1], ans).ratio() >= SAME_ANSWER:
                    cl.append((qid, ans))
                    placed = True
                    break
            if not placed:
                clusters.append([(qid, ans)])
        for cl in clusters:
            if len(cl) < 2:
                continue
            groups.append({
                "node_id": nid,
                "node_name": node_name.get(nid, ""),
                "task": qmap[cl[0][0]].task.code if qmap[cl[0][0]].task else "",
                "size": len(cl),
                "answer": cl[0][1][:80],
                "qids": [c[0] for c in cl],
                "stems": [qmap[c[0]].stem_text[:90] for c in cl],
            })

    groups.sort(key=lambda g: (-g["size"], g["node_id"]))

    dup_questions = sum(g["size"] for g in groups)
    redundant = dup_questions - len(groups)   # 可精简的题数（每组留一题）

    print(f"活跃题 {len(qs)}　有主标签 {len(qs) - len(no_prim)}　无标签 {len(no_prim)}")
    print(f"语义冗余组 {len(groups)} 组，涉及 {dup_questions} 题；"
          f"每组保留一题后可精简 {redundant} 题（{redundant/max(len(qs),1)*100:.1f}%）")
    print("\n最大的 15 组：")
    for g in groups[:15]:
        print(f"\n[{g['size']} 题] {g['task']} · {g['node_name']}　答案：{g['answer'][:50]}")
        for qid, stem in zip(g["qids"], g["stems"]):
            print(f"    #{qid} {stem}")

    # 按任务汇总
    per_task: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for g in groups:
        per_task[g["task"]][0] += 1
        per_task[g["task"]][1] += g["size"] - 1
    print("\n按任务（组数 / 可精简题数）：")
    for t in sorted(per_task):
        print(f"  {t}  {per_task[t][0]:>3} 组  −{per_task[t][1]:>3} 题")

    payload = {
        "course": course.name, "total_questions": len(qs),
        "same_answer_threshold": SAME_ANSWER,
        "group_count": len(groups),
        "questions_in_groups": dup_questions,
        "redundant_if_keep_one": redundant,
        "no_tag": no_prim,
        "groups": groups,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n清单 → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
