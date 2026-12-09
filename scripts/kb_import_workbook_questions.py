"""练习册题目包 → 题库（挂到指定课程，逐题绑知识点）。

    python scripts/kb_import_workbook_questions.py --course LJCL \
        --pack tmp/ljcl_pack.json [--apply] [--clean-only-status APPROVED]

与 `migrate_p3_load.load_questions()` 的区别（为什么另写一个）：

  · 那份把每道题都挂到「任务下第一个知识点」占位（存量题库只到任务级）；
    本次已有 203 个知识点 + 757 张卡，按**卡正文重合度**能真的绑到点上，
    所以这里做点级绑定，并只把绑不上的按占位处理且**记账**；
  · 需要「按题面清洁度分状态」：OCR 痕迹重的进 DRAFT 等老师审，
    干净的才 APPROVED，不在导入期把两者混成一样。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeEntry, KnowledgeEntryNode, KnowledgeNode, Task,
)
from apps.questionbank.models import (  # noqa: E402
    Question, QuestionBank, QuestionKnowledge, QuestionOption,
)

ORG_ID = 1
BANK_NAME = "默认题库"
PUNCT = re.compile(r"[\s\-—_·、,，。.;；:：!！?？\"'“”‘’()（）\[\]【】《》<>/\\|]+")
DUP_PAGE = re.compile(r"[·•]\s*\d{1,3}\s*[·•]?\s*$")


def norm_text(s: str) -> str:
    return unicodedata.normalize("NFKC", (s or "").strip())


def stem_hash(text: str) -> str:
    return hashlib.sha256(PUNCT.sub("", norm_text(text)).encode("utf-8")).hexdigest()


def bigrams(text: str) -> set[str]:
    t = PUNCT.sub("", text or "")
    return {t[i:i + 2] for i in range(len(t) - 1)}


def clean_stem(s: str, qtype: str = "") -> str:
    s = norm_text(s)
    s = DUP_PAGE.sub("", s)
    # ★ 填空里的 `______` 是题面本身，只有非填空题才把它当版面间距清掉。
    #   第一版没区分，23 道填空题的空全被抹平，题干变成一句不缺字的陈述（回报已修）。
    if qtype != "FILL_BLANK":
        # 选择题里的下划线是待填关键词，不能抹掉（抹掉后「我国以____制」变成「我国以制」）。
        s = re.sub(r"\s*_{3,}\s*", "（　）", s)
    s = re.sub(r"\s{2,}", " ", s)
    if qtype == "FILL_BLANK":
        return s.strip(" ，、")
    return s.strip(" ，、。")


def fix_choice_stem(s: str) -> str:
    """单选题题干没有「（ ）」时补上——扫描件里它被当成了空白。"""
    if re.search(r"[（(]\s*[)）]\s*$", s):
        return s
    if s.endswith(("？", "?", "。")):
        return s
    return s + "（　）"


def dirt(stem: str, q: dict) -> list[str]:
    """OCR 痕迹判据：命中任一 → DRAFT（不拦，只降状态）。"""
    flags = []
    if "______" in stem or "＿＿" in stem:
        if q["type"] != "FILL_BLANK":
            flags.append("题干带空")
    if re.search(r"[图]\s*\d", stem):
        flags.append("引用图号")
    if "币" in stem:
        flags.append("Φ被识别成币")
    if re.search(r"[A-Za-z],", stem):
        flags.append("半角逗号残留")
    if q["type"] == "SINGLE_CHOICE":
        for o in q.get("options") or []:
            if len(re.sub(r"\s*_{3,}\s*", "", o["text"]).strip()) < 2:
                flags.append("选项残缺")
                break
    if len(stem) > 160:
        flags.append("题干过长")
    return flags


def build_node_index(course: Course) -> dict[int, list[tuple[int, set[str], str]]]:
    """任务 id → [(节点 id, 卡正文 bigram 集合, 节点名)]。"""
    idx: dict[int, list] = defaultdict(list)
    links = (KnowledgeEntryNode.objects
             .filter(node__course=course, entry__deleted_at__isnull=True)
             .values("node_id", "node__task_id", "node__name", "entry__content"))
    for row in links.iterator(chunk_size=2000):
        idx[row["node__task_id"]].append(
            (row["node_id"], bigrams(row["entry__content"]), row["node__name"]))
    for task_id, items in idx.items():
        merged: dict[int, list] = {}
        for nid, grams, name in items:
            if nid not in merged:
                merged[nid] = [set(), name]
            merged[nid][0] |= grams
        idx[task_id] = [(nid, v[0], v[1]) for nid, v in merged.items()]
    return idx


def pick_node(stem: str, task_id: int, index) -> tuple[int | None, float]:
    grams = bigrams(stem)
    best, best_score = None, 0.0
    for nid, node_grams, name in index.get(task_id, []):
        if not grams or not node_grams:
            continue
        hit = len(grams & node_grams) / len(grams)
        if name and norm_text(name) and norm_text(name)[:6] in stem:
            hit += 0.25
        if hit > best_score:
            best, best_score = nid, hit
    return (best, best_score) if best_score >= 0.34 else (None, best_score)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", default="LJCL")
    ap.add_argument("--pack", default="tmp/ljcl_pack.json")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", default="tmp/ljcl_import_report.json")
    args = ap.parse_args()

    course = (Course.objects.filter(code=args.course, org_id=ORG_ID)
              .exclude(status="ARCHIVED").order_by("id").first())
    if course is None:
        raise SystemExit(f"课程 {args.course} 不存在")
    bank = QuestionBank.objects.filter(org_id=ORG_ID, is_default=True).first()
    if bank is None:
        raise SystemExit("没有默认题库（question_bank.is_default）")

    from apps.accounts.models import User
    admin = User.objects.filter(username="admin").first()
    if admin is None:
        raise SystemExit("缺少 admin 账号，无法满足 question.created_by 非空")
    pack = json.loads(Path(args.pack).read_text(encoding="utf-8"))
    tasks = {t.code: t for t in Task.objects.filter(course=course, deleted_at__isnull=True)}
    node_index = build_node_index(course)

    stats = Counter()
    by_status = Counter()
    unbound = []
    rows = []
    seen_hash = set()

    for q in pack["questions"]:
        task = tasks.get(q["task_code"])
        if task is None:
            stats["task_missing"] += 1
            continue
        stem = clean_stem(q["stem"], q["type"])
        if not stem or len(stem) < 6:
            stats["stem_too_short"] += 1
            continue
        h = stem_hash(stem)
        if h in seen_hash:
            stats["dup_in_pack"] += 1
            continue
        seen_hash.add(h)

        flags = dirt(stem, q)
        status = "DRAFT" if flags else "APPROVED"
        nid, score = pick_node(stem, task.id, node_index)
        if nid is None:
            unbound.append({"stem": stem[:50], "task": q["task_code"], "score": round(score, 2)})
        stats["questions"] += 1
        by_status[status] += 1
        rows.append({"q": q, "task": task, "stem": stem, "hash": h,
                     "status": status, "flags": flags, "node": nid, "score": score})

    print(f"课程 {course.code} 题 {stats['questions']}；状态 {dict(by_status)}；"
          f"点级绑定 {stats['questions'] - len(unbound)}，占位 {len(unbound)}")
    print("拒收", {k: v for k, v in stats.items() if k != 'questions'})
    Path(args.report).write_text(json.dumps({
        "stats": stats, "by_status": by_status, "unbound": unbound[:200],
    }, ensure_ascii=False, indent=1), encoding="utf-8")

    if not args.apply:
        print("[dry-run] 未写库")
        return

    wrote = Counter()
    for row in rows:
        q, task, stem, h = row["q"], row["task"], row["stem"], row["hash"]
        answer = {}
        answer_text = ""
        if q["type"] == "SINGLE_CHOICE":
            answer = {"value": q["answer"]}
            answer_text = q["answer"]
        elif q["type"] == "TRUE_FALSE":
            answer = {"value": q["answer"] == "A"}
            answer_text = "正确" if q["answer"] == "A" else "错误"
        elif q["type"] == "SHORT_ANSWER":
            answer = {"text": q["answer"]}
            answer_text = q["answer"]
        elif q["type"] == "FILL_BLANK":
            toks = [x for x in re.split(r"\s{2,}|\s+", q["answer"]) if x]
            answer = {"blanks": [{"index": i + 1, "accepted": [t]} for i, t in enumerate(toks)]}
            answer_text = "；".join(toks)

        with transaction.atomic():
            obj, created = Question.objects.update_or_create(
                org_id=ORG_ID, stem_hash=h,
                defaults={
                    "bank": bank,
                    "created_by": admin,
                    "course": course,
                    "subject": course.code,
                    "grade_band": course.grade_band,
                    "task": task,
                    "chapter_raw": f"{task.chapter.seq}.{task.seq}",
                    "type": q["type"],
                    "stem_html": stem if q["type"] != "SINGLE_CHOICE" else fix_choice_stem(stem),
                    "stem_text": stem if q["type"] != "SINGLE_CHOICE" else fix_choice_stem(stem),
                    "answer": answer,
                    "answer_text": answer_text,
                    "source_type": "EXTRACTED",
                    "status": row["status"],
                    "source_ref": {"source": "练习册", "task": q["task_code"],
                                   "no": q["no"], "page": q.get("page")},
                    "has_figure": False,
                    "figure_count": 0,
                    "difficulty_effective": 3.00,
                    "difficulty_band": "MEDIUM",
                    "difficulty_source": "DEFAULT",
                    "explanation_text": "来源：配套练习册（可编辑版 docx）"
                                        + ("；待复核：" + "、".join(row["flags"]) if row["flags"] else ""),
                },
            )
            wrote["created" if created else "updated"] += 1
            if q["type"] == "SINGLE_CHOICE":
                for i, o in enumerate(q["options"], 1):
                    otext = re.sub(r"\s*_{3,}\s*", "", o["text"]).strip(" ，、")
                    QuestionOption.objects.update_or_create(
                        question=obj, label=o["label"],
                        defaults={"org_id": ORG_ID, "content_html": otext,
                                  "content_text": otext, "sort_order": i,
                                  "is_correct": o["label"] == q["answer"]},
                    )
            node_id = row["node"] or (
                KnowledgeNode.objects.filter(task=task).order_by("sort_order", "id")
                .values_list("id", flat=True).first())
            if node_id:
                QuestionKnowledge.objects.update_or_create(
                    question=obj, knowledge_node_id=node_id,
                    defaults={"org_id": ORG_ID, "weight": 1.0, "is_primary": True,
                              "source": "IMPORT"},
                )
    print("写库", dict(wrote))
    print("按状态", dict(by_status))


if __name__ == "__main__":
    main()
