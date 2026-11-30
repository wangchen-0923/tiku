# -*- coding: utf-8 -*-
"""抽检 AI 标签：把「标签 → 题目原文」摊平成可人工核对的清单。

★ 为什么抽检要按**题**输出而不是按标签
  ------------------------------------
  一条标签对不对，取决于「这道题问的那件事」和「这个点的边界」是否对得上，
  单看标签本身判断不了。所以抽样单位是标签（决定抽中哪些题），
  但输出单位是题（连同它的全部 AI 标签）。

抽样方法：`random.seed(固定)` + 分层（每个任务至少 1 条，再按量补足），
保证**可复现** —— 换一天重跑抽到的还是同一批，否则「上次抽检通过了」
这句话没有任何意义。

用法：
    python scripts/migrate/sample_jxjc_tags.py --min-confidence 0.9 --n 50
"""
from __future__ import annotations

import argparse
import os
import random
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

from apps.questionbank.models import QuestionKnowledge, QuestionOption  # noqa: E402

ORG_ID = 1
OUT_MD = Path(r"D:\tiku\docs\教材\机械基础-标签抽检-20261108.md")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-confidence", type=float, default=0.9)
    ap.add_argument("--max-confidence", type=float, default=10.0,
                    help="置信度上界（不含之外的都排除），用于抽某一档")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--seed", type=int, default=20261108)
    ap.add_argument("--out", default="", help="输出 Markdown 路径")
    args = ap.parse_args()

    links = list(
        QuestionKnowledge.objects
        .filter(org_id=ORG_ID, source="AI",
                confidence__gte=args.min_confidence,
                confidence__lt=args.max_confidence)
        .select_related("question", "knowledge_node", "question__task")
        .order_by("id")
    )
    print(f"候选标签（{args.min_confidence} ≤ confidence < {args.max_confidence}）：{len(links)} 条")

    # 按任务分层：每任务先各取 1 条，剩余名额在全体候选里抽
    by_task: dict[str, list] = defaultdict(list)
    for ln in links:
        by_task[ln.question.task.code].append(ln)

    rnd = random.Random(args.seed)
    picked = []
    for code in sorted(by_task):
        picked.append(rnd.choice(by_task[code]))
    pool = [ln for ln in links if ln not in picked]
    need = max(0, args.n - len(picked))
    picked += rnd.sample(pool, min(need, len(pool)))

    qids = sorted({ln.question_id for ln in picked})
    print(f"抽中标签 {len(picked)} 条，涉及题 {len(qids)} 道")

    all_links: dict[int, list] = defaultdict(list)
    for ln in (QuestionKnowledge.objects.filter(question_id__in=qids, source="AI")
               .select_related("knowledge_node").order_by("-weight", "id")):
        all_links[ln.question_id].append(ln)

    opts: dict[int, list[str]] = defaultdict(list)
    for o in QuestionOption.objects.filter(question_id__in=qids).order_by("sort_order", "id"):
        opts[o.question_id].append(f"{o.label}. {(o.content_text or '').strip()}")

    qs = {ln.question.id: ln.question for ln in picked}
    lines = [
        "# 《机械基础》AI 标签抽检",
        "",
        f"- 抽样口径：`source=AI` 且 `confidence ≥ {args.min_confidence}`，"
        f"随机种子 `{args.seed}`，每任务先各取 1 条",
        f"- 抽中标签 **{len(picked)}** 条，涉及题目 **{len(qids)}** 道",
        "- 核对要点：① 知识点是否能覆盖「这道题真正在问的那件事」；"
        "② 有没有挂到相邻的、边界更宽/更窄的点上；③ 多标签时权重分配是否合理",
        "",
        "| # | 题号 | 任务 | 题干 / 选项 / 答案 | AI 判定知识点 | 置信 | 核对 |",
        "|---|---|---|---|---|---:|---|",
    ]
    for i, qid in enumerate(qids, 1):
        q = qs[qid]
        stem = (q.stem_text or "").replace("|", "\\|").strip()
        body = f"**{stem}**"
        if opts.get(qid):
            body += "<br>" + "<br>".join(o.replace("|", "\\|") for o in opts[qid])
        body += f"<br>**答案：{q.answer_text or '（见解析）'}**"
        tag_txt = "<br>".join(
            f"`{ln.knowledge_node.code}` {ln.knowledge_node.name}"
            f"（w={float(ln.weight):.2f}, conf={float(ln.confidence or 0):.2f}）"
            for ln in all_links[qid]
        )
        conf = max(float(ln.confidence or 0) for ln in all_links[qid])
        lines.append(f"| {i} | #{qid} | {q.task.code.replace('JXJC-', '')} | {body} | {tag_txt} "
                     f"| {conf:.2f} |  |")

    lines += ["", "## 抽样覆盖", "",
              "| 任务 | 候选标签 | 抽中 |", "|---|---:|---:|"]
    cnt = defaultdict(int)
    for ln in picked:
        cnt[ln.question.task.code] += 1
    for code in sorted(by_task):
        lines.append(f"| {code} | {len(by_task[code])} | {cnt[code]} |")

    out = Path(args.out) if args.out else OUT_MD
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"清单 → {out}")

    # 控制台精简版（核对用）
    print("\n" + "=" * 78)
    for i, qid in enumerate(qids, 1):
        q = qs[qid]
        print(f"\n[{i}] #{qid} {q.task.code}  {q.type}")
        print(f"    题干：{(q.stem_text or '')[:120]}")
        if opts.get(qid):
            print("    选项：" + " / ".join(o[:40] for o in opts[qid])[:160])
        print(f"    答案：{q.answer_text}")
        for ln in all_links[qid]:
            print(f"    → {ln.knowledge_node.code} {ln.knowledge_node.name} "
                  f"(w={float(ln.weight):.2f}, c={float(ln.confidence or 0):.2f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
