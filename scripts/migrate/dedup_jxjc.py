# -*- coding: utf-8 -*-
"""JXJC《机械基础》D2-A：重复题目排查（只读 + 可选回填 simhash）。

★ 为什么要先做去重、再跑 AI 标注：
  若库里存在成批重复题，逐题 AI 标注会把同一道题标注 N 次 ——
  既浪费调用，也会让「每个知识点的题量分布」虚高。

三层判据（沿用 `apps/questionbank/dedup.py`，不另写一套）：
  1. 精确：`stem_hash` 相同（题干归一化后完全一致）
  2. 近似：`simhash` 汉明距离 ≤ 6
  3. 相关：距离 7–16（不是重复，只是同一考点的另一种问法）

★ 本脚本**不删题、不改题、不写 question_relation**。只出清单，由用户定夺。
  唯一会写的字段是 `simhash`（派生值，且有 `--apply` 开关）——
  因为库里有 1936 道题的 simhash 是空的，不回填就没法做近似比对。

用法：
    python scripts/migrate/dedup_jxjc.py            # 只出报告（含回填计划）
    python scripts/migrate/dedup_jxjc.py --apply    # 顺带回填 simhash
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402

from apps.knowledge.models import Course  # noqa: E402
from apps.questionbank.dedup import (  # noqa: E402
    HAMMING_NEAR_DUPLICATE, HAMMING_RELATED_MAX, classify, hamming, simhash,
)
from apps.questionbank.models import Question, QuestionOption  # noqa: E402

ROOT = Path(r"D:\tiku")
OUT_MD = ROOT / "docs" / "教材" / "机械基础-重复题目排查-20261108.md"
OUT_JSON = ROOT / "docs" / "教材" / "机械基础-重复题目清单-20261108.json"
COURSE_CODE = "JXJC"

#: 题目「可比文本」的最大长度。题干 + 选项 + 答案拼起来用于二次确认。
_FULL_MAX = 600


def assert_db() -> None:
    db = settings.DATABASES["default"]
    host, port, name = db["HOST"], db["PORT"], db["NAME"]
    print(f"[DB] {host}:{port}/{name}")
    assert str(port) == "15433", f"端口不对：{port}（应为 15433，别连到 5432）"
    assert name == "zhifou", f"库名不对：{name}"


def full_text(q: Question, opts: list[QuestionOption]) -> str:
    """题干 + 选项 + 答案，用于人工核对时判断「是不是同一道题」。"""
    parts = [q.stem_text or ""]
    for o in opts:
        parts.append(f"{o.label}.{o.content_text or ''}")
    if q.answer_text:
        parts.append(f"答案:{q.answer_text}")
    s = " ｜ ".join(p for p in parts if p)
    return s[:_FULL_MAX]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="回填 simhash")
    args = ap.parse_args()

    assert_db()
    course = Course.objects.filter(code=COURSE_CODE).first()
    assert course is not None, "找不到 JXJC 课程"

    qs = (Question.objects.filter(course=course, deleted_at__isnull=True)
          .select_related("task", "bank").order_by("task__code", "id"))
    items = list(qs)
    print(f"活跃题：{len(items)}")

    opt_map: dict[int, list[QuestionOption]] = defaultdict(list)
    for o in QuestionOption.objects.filter(question__in=items).order_by("sort_order", "id"):
        opt_map[o.question_id].append(o)

    # ── ① 回填 simhash ──
    missing = [q for q in items if q.simhash is None]
    print(f"simhash 缺失：{len(missing)}")
    computed: dict[int, int] = {}
    for q in items:
        computed[q.id] = q.simhash if q.simhash is not None else simhash(q.stem_text or "")
    if missing:
        if args.apply:
            with transaction.atomic():
                for q in missing:
                    q.simhash = computed[q.id]
                Question.objects.bulk_update(missing, ["simhash"], batch_size=500)
            print(f"★ 已回填 simhash：{len(missing)} 行")
        else:
            print("（dry-run：未写库，加 --apply 回填）")

    # ── ② 精确重复（stem_hash）──
    by_hash: dict[str, list[Question]] = defaultdict(list)
    for q in items:
        if q.stem_hash:
            by_hash[q.stem_hash].append(q)
    exact_groups = [g for g in by_hash.values() if len(g) > 1]

    # ── ③ 近似比对（全量两两）──
    near_pairs: list[tuple[Question, Question, int]] = []
    related_pairs: list[tuple[Question, Question, int]] = []
    n = len(items)
    for i in range(n):
        a = items[i]
        ha = computed[a.id]
        for j in range(i + 1, n):
            b = items[j]
            # ★ 不跳过同 stem_hash 的对：精确重复也要进分类，
            #   否则「同题同选项同答案」这类真重复会被漏报。
            d = hamming(ha, computed[b.id])
            if d <= HAMMING_NEAR_DUPLICATE:
                near_pairs.append((a, b, d))
            elif d <= HAMMING_RELATED_MAX:
                related_pairs.append((a, b, d))
    print(f"精确重复组：{len(exact_groups)}　近似(≤{HAMMING_NEAR_DUPLICATE})：{len(near_pairs)} 对　"
          f"相关({HAMMING_NEAR_DUPLICATE+1}–{HAMMING_RELATED_MAX})：{len(related_pairs)} 对")

    # ── ④ 分类：光看距离不够，必须看「题干/选项/答案」三者的异同 ──
    #
    #   ★ 距离 0 的对里混着三四类完全不同的东西，处置方式相反：
    #     · 题干同、选项同、答案同   → 真重复，可合并
    #     · 题干同、选项同、答案不同 → **数据错误**（同一题两个答案），必须报出来
    #     · 题干同、选项不同         → 同一考点的两个版本，不是重复，保留
    #     · 题干不同                 → 只是近似，归为 RELATED
    from apps.questionbank.stem import normalize_stem

    def norm(q: Question) -> str:
        return normalize_stem(q.stem_text or "")

    def opt_sig(q: Question) -> tuple:
        # ★ 按 (标签, 文本) 排序比较：选项顺序不同但内容一致的不算差异
        return tuple(sorted(
            (o.label, (o.content_text or "").strip()) for o in opt_map[q.id]
        ))

    def opt_set(q: Question) -> frozenset:
        # 只看内容集合，用于识别「只是顺序变了」
        return frozenset((o.content_text or "").strip() for o in opt_map[q.id])

    buckets: dict[str, list[tuple[Question, Question, int]]] = defaultdict(list)
    for a, b, d in near_pairs:
        same_stem = norm(a) == norm(b)
        same_sig = opt_sig(a) == opt_sig(b)
        same_set = opt_set(a) == opt_set(b)
        same_ans = (a.answer_text or "").strip() == (b.answer_text or "").strip()
        if same_stem and same_sig and same_ans:
            kind = "DUP_FULL"
        elif same_stem and same_sig and not same_ans:
            kind = "CONFLICT_SAME_OPTIONS"      # ★ 同题同选项两个答案
        elif same_stem and same_set and not same_sig:
            kind = "SAME_OPTS_ORDER"            # 只差选项顺序
        elif same_stem:
            kind = "SAME_STEM_DIFF_OPTIONS"
        else:
            kind = "NEAR_STEM"
        buckets[kind].append((a, b, d))

    # ── ⑤ 报告 ──
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)

    def rec(q: Question) -> dict:
        return {
            "id": q.id, "task": q.task.code if q.task else "", "type": q.type,
            "status": q.status, "stem": (q.stem_text or "")[:120],
            "answer": q.answer_text or "", "bank": q.bank.kind if q.bank else "",
            "stem_hash": (q.stem_hash or "")[:12], "simhash": computed[q.id],
        }

    payload = {
        "course": course.name, "total": len(items),
        "threshold_near": HAMMING_NEAR_DUPLICATE,
        "threshold_related": HAMMING_RELATED_MAX,
        "counts": {k: len(v) for k, v in sorted(buckets.items())},
        "buckets": {
            k: [{"a": rec(a), "b": rec(b), "distance": d}
                for a, b, d in sorted(v, key=lambda t: t[2])]
            for k, v in sorted(buckets.items())
        },
        "related_pairs_count": len(related_pairs),
        "related_pairs_sample": [{"a": rec(a)["id"], "b": rec(b)["id"], "distance": d}
                                 for a, b, d in sorted(related_pairs, key=lambda t: t[2])[:200]],
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"清单 → {OUT_JSON}")

    print("\n── 分类计数 ──")
    for k in ("DUP_FULL", "CONFLICT_SAME_OPTIONS", "SAME_OPTS_ORDER",
              "SAME_STEM_DIFF_OPTIONS", "NEAR_STEM"):
        print(f"  {k:<24} {len(buckets.get(k, []))}")

    # 控制台预览：只打「需要处置」的两类
    for kind, label in (("DUP_FULL", "真重复"),
                        ("CONFLICT_SAME_OPTIONS", "★ 同题同选项但答案不同")):
        rows = sorted(buckets.get(kind, []), key=lambda t: t[2])
        if not rows:
            continue
        print(f"\n== {label}（{len(rows)} 对）==")
        for a, b, d in rows:
            print(f"[{kind} d={d}] #{a.id} vs #{b.id} ({a.task.code if a.task else '-'})")
            print(f"    A: {full_text(a, opt_map[a.id])[:170]}")
            print(f"    B: {full_text(b, opt_map[b.id])[:170]}")
            print(f"    答案: {a.answer_text} | {b.answer_text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
