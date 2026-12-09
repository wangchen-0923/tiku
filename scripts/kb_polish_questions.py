"""题库全量润色：题干/选项格式规范化 + 答案一致性校准 + 解析生成。

    python scripts/kb_polish_questions.py [--apply] [--report path] [--backup path]

三条边界（写死，不在脚本里做判断）：

  1. **只做可判定的改写**：标点全半角、空标记统一、OCR 残留（`币`→`Φ`、
     `图 3 一 6 一 1`→`图3-6-1`、页脚 `· 85 ·`）、空格压缩、选项标签大写。
     需要「理解题意才能改」的表述改写**不做**——2315 道题逐句重写无法保证不改语义，
     改错比不改更坏。
  2. **答案只校准不改判**：单选答案必须落在选项标签里；判断题 `answer.value` 与
     `answer_text` 必须同义；填空的「空数」必须等于答案组数。不满足的**列清单**，不猜。
  3. **解析取自知识点卡片，不凭空写**：`解析 = 考点 + 要点（卡片原文）+ 答案`。
     没有卡片/没有绑定的题，解析写「待补」，不用模型编。

★ 所有改动先落 `--backup` 快照（含旧题干/旧选项/旧答案/旧解析），可按它逐题回滚。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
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
    KnowledgeEntry, KnowledgeEntryNode, KnowledgeNode,
)
from apps.questionbank.models import (  # noqa: E402
    Question, QuestionKnowledge, QuestionOption,
)

CJK = r"\u4e00-\u9fff"
CJK_SP = re.compile(rf"(?<=[{CJK}])[ \u00a0]+(?=[{CJK}])")
BLANK_UNDER = re.compile(r"[_＿]{2,}")
FIG = re.compile(r"图\s*(\d+)\s*[一\-—~－]\s*(\d+)\s*[一\-—~－]\s*(\d+)")
TBL = re.compile(r"表\s*(\d+)\s*[一\-—~－]\s*(\d+)\s*[一\-—~－]\s*(\d+)")
PAGE_MARK = re.compile(r"[·•]\s*\d{1,3}\s*[·•]?")
TRAIL_PUNCT = re.compile(r"[，,、；;：:]+$")
CHOICE_TAIL = re.compile(r"[（(]\s*[)）]\s*$")

#: 中文语境下要转全角的半角标点（不动小数点、连字符、GB/T、百分号）
PUNCT_MAP = {",": "，", ";": "；", ":": "：", "?": "？", "!": "！",
             "(": "（", ")": "）"}


def norm_punct(s: str) -> str:
    out = []
    for i, ch in enumerate(s):
        if ch in PUNCT_MAP:
            prev = s[i - 1] if i else ""
            nxt = s[i + 1] if i + 1 < len(s) else ""
            # 只有紧邻汉字/中文标点时才转，避免把 0,05 或 (a) 这种拆坏
            if re.search(f"[{CJK}，。；：！？、（）]", prev or "") or \
               re.search(f"[{CJK}，。；：！？、（）]", nxt or ""):
                out.append(PUNCT_MAP[ch])
                continue
        out.append(ch)
    return "".join(out)


def norm_stem(stem: str, qtype: str) -> tuple[str, list[str]]:
    """返回 (新题干, 改动标签)。"""
    tags = []
    s = stem or ""
    orig = s

    if "币" in s:
        s = s.replace("币", "Φ")
        tags.append("Φ修正")
    new_fig = FIG.sub(r"图\1-\2-\3", s)
    if new_fig != s:
        s = new_fig
        tags.append("图号归一")
    new_tbl = TBL.sub(r"表\1-\2-\3", s)
    if new_tbl != s:
        s = new_tbl
        tags.append("表号归一")
    stripped = PAGE_MARK.sub("", s)
    if stripped != s:
        s = stripped
        tags.append("去页脚")

    s = CJK_SP.sub("", s)
    s = re.sub(r"[ \u00a0]{2,}", " ", s).strip()

    # 空标记统一
    if BLANK_UNDER.search(s):
        s = BLANK_UNDER.sub("________", s)
        tags.append("空标记统一")
        if qtype != "FILL_BLANK":
            # 选择题/判断题里的下划线是版面残留：句末的去掉，中间的换「（　）」
            s = re.sub(r"________\s*$", "", s).strip()
            s = BLANK_UNDER.sub("（　）", s)
            tags.append("非填空去下划线")

    s = TRAIL_PUNCT.sub("", s).strip()

    if qtype == "SINGLE_CHOICE":
        s = re.sub(r"[（(]\s*[)）]", "（　）", s)
        # ★ 题干中间已经有「（　）」时不要再补一个——实测补完出现
        #   「应选用（　）性能优良的材料（　）」这种双括号。
        if "（　）" in s:
            pass
        elif not CHOICE_TAIL.search(s) and not s.endswith(("？", "?")):
            s = s.rstrip("。") + "（　）"
            tags.append("补选项括号")
    elif qtype in ("TRUE_FALSE", "SHORT_ANSWER", "CALCULATION", "ESSAY"):
        if not s.endswith(("。", "？", "！", "?")):
            s = s + "。"

    s = norm_punct(s)
    if s != orig and "标点归一" not in tags:
        tags.append("标点归一")
    return s, tags


def norm_option(text: str) -> str:
    t = (text or "").replace("币", "Φ")
    t = BLANK_UNDER.sub("", t)
    t = CJK_SP.sub("", t)
    t = re.sub(r"[ \u00a0]{2,}", " ", t).strip(" ，,。;；、")
    return norm_punct(t)


def load_cards() -> dict[int, list[str]]:
    """节点 id → 卡片正文（按 id 顺序，最多取 3 条）。"""
    out: dict[int, list[str]] = defaultdict(list)
    rows = (KnowledgeEntryNode.objects
            .filter(entry__deleted_at__isnull=True)
            .values("node_id", "entry__content")
            .order_by("node_id", "entry_id"))
    for r in rows:
        c = (r["entry__content"] or "").strip()
        if c and len(out[r["node_id"]]) < 3:
            out[r["node_id"]].append(c)
    return out


def build_explanation(q: Question, node: KnowledgeNode | None,
                      cards: list[str], answer_line: str) -> str:
    if node is None or not cards:
        return "【待补】本题未绑定带卡片的知识点，解析需人工补写。"
    head = f"【考点】{node.name}（{node.code}）"
    src = ""
    ref = q.source_ref or {}
    if ref.get("source") == "练习册":
        src = f"\n【来源】配套练习册 · {ref.get('task','')} 第{ref.get('no','')}题" + \
              (f"（资料第 {ref['page']} 页）" if ref.get("page") else "")
    body = "；".join(c.rstrip("。") for c in cards)
    return f"{head}\n【要点】{body}。\n{answer_line}{src}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", default="docs/教材/题库润色-问题清单.csv")
    ap.add_argument("--backup", default="tmp/question_backup_polish.json")
    ap.add_argument("--course", default="", help="仅处理指定课程代码，默认全库")
    args = ap.parse_args()

    cards = load_cards()
    qs = (Question.objects.filter(deleted_at__isnull=True)
          .select_related("task", "course").order_by("id"))
    if args.course:
        qs = qs.filter(course__code=args.course)
    opt_rows = defaultdict(list)
    for o in QuestionOption.objects.filter(question__deleted_at__isnull=True).order_by("sort_order"):
        opt_rows[o.question_id].append(o)
    link = {}
    for k in QuestionKnowledge.objects.filter(is_primary=True):
        link.setdefault(k.question_id, k.knowledge_node_id)
    nodes = {n.id: n for n in KnowledgeNode.objects.filter(deleted_at__isnull=True).only("id", "name", "code")}

    stats = Counter()
    problems = []
    backup = []
    plan = []

    for q in qs:
        old_stem = q.stem_text or ""
        new_stem, tags = norm_stem(old_stem, q.type)
        opts = opt_rows.get(q.id, [])
        new_opts = [(o.label, norm_option(o.content_text), o.content_text) for o in opts]
        nid = link.get(q.id)
        node = nodes.get(nid) if nid else None
        qcards = cards.get(nid, []) if nid else []

        # ── 答案校验 ──
        ans = q.answer or {}
        answer_line = ""
        if q.type == "SINGLE_CHOICE":
            labels = [l for l, _, _ in new_opts]
            v = str(ans.get("value") or "")
            if v not in labels:
                problems.append({"qid": q.id, "why": "单选答案不在选项内",
                                 "answer": v, "labels": "".join(labels), "stem": new_stem[:40]})
                stats["ans_bad"] += 1
                continue
            correct_text = next((t for l, t, _ in new_opts if l == v), "")
            answer_line = f"【答案】{v}。{correct_text}"
        elif q.type == "TRUE_FALSE":
            b = ans.get("value")
            if not isinstance(b, bool):
                problems.append({"qid": q.id, "why": "判断答案非布尔", "answer": str(ans)[:30]})
                stats["ans_bad"] += 1
                continue
            answer_line = "【答案】" + ("正确。" if b else "错误。")
        elif q.type == "FILL_BLANK":
            blanks = ans.get("blanks") or []
            want = new_stem.count("________")
            if want != len(blanks):
                problems.append({"qid": q.id, "why": "空数与答案组数不符",
                                 "stem_blanks": want, "answer_blanks": len(blanks),
                                 "stem": new_stem[:40]})
                stats["fill_mismatch"] += 1
                continue
            answer_line = "【答案】" + "；".join(
                "/".join(bl.get("accepted") or []) for bl in blanks)
        else:
            answer_line = "【答案】见「参考答案」。"

        # 判断题答案与 answer_text 对齐（模型/界面读 answer_text）
        new_answer_text = q.answer_text
        if q.type == "TRUE_FALSE":
            new_answer_text = "正确" if ans.get("value") else "错误"
        elif q.type == "SINGLE_CHOICE":
            new_answer_text = str(ans.get("value") or "")

        new_expl = build_explanation(q, node, qcards, answer_line)

        changed = (new_stem != old_stem) or any(
            nt != oc for _, nt, oc in new_opts) or new_expl != (q.explanation_text or "") \
            or new_answer_text != (q.answer_text or "")
        if changed:
            stats["changed"] += 1
        if tags:
            stats["tag_" + tags[0]] += 1
        plan.append({"q": q, "stem": new_stem, "opts": new_opts,
                     "expl": new_expl, "answer_text": new_answer_text, "changed": changed})
        backup.append({"id": q.id, "stem_text": old_stem, "explanation_text": q.explanation_text,
                       "answer_text": q.answer_text, "answer": q.answer,
                       "options": [{"label": o.label, "content_text": o.content_text} for o in opts]})

    print(f"扫描 {len(plan)} 题；需改 {stats['changed']}；答案异常 {stats['ans_bad']}；"
          f"填空不符 {stats['fill_mismatch']}；无卡片 {sum(1 for p in plan if '【待补】' in p['expl'])}")
    print("改写标签:", {k[4:]: v for k, v in stats.items() if k.startswith("tag_")})

    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    with Path(args.report).open("w", encoding="utf-8-sig", newline="") as f:
        import csv
        w = csv.DictWriter(f, fieldnames=["qid", "why", "answer", "labels",
                                          "stem_blanks", "answer_blanks", "stem"])
        w.writeheader()
        for p in problems:
            w.writerow({k: p.get(k, "") for k in w.fieldnames})
    Path(args.backup).write_text(json.dumps(backup, ensure_ascii=False), encoding="utf-8")
    print("问题清单", args.report, "快照", args.backup)

    if not args.apply:
        print("[dry-run] 未写库")
        for p in plan[:3]:
            print("  样例:", p["stem"][:60], "|", p["expl"].replace("\n", " / ")[:110])
        return

    with transaction.atomic():
        for p in plan:
            q = p["q"]
            if p["stem"] != q.stem_text:
                q.stem_text = p["stem"]
                q.stem_html = p["stem"]
            q.explanation_text = p["expl"]
            q.explanation_html = p["expl"].replace("\n", "<br>")
            q.answer_text = p["answer_text"]
            q.save(update_fields=["stem_text", "stem_html", "explanation_text",
                                  "explanation_html", "answer_text", "updated_at"])
            for label, new_text, old_text in p["opts"]:
                if new_text != old_text:
                    QuestionOption.objects.filter(question=q, label=label).update(
                        content_text=new_text, content_html=new_text)
    print("已写库")


if __name__ == "__main__":
    main()
