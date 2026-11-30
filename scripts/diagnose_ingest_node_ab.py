"""诊断：知识点推荐的「改前 / 改后」对照（**只读，不写库**）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \
    ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=pg ZF_CACHE=locmem \
    <py3.12> scripts/diagnose_ingest_node_ab.py --dry-run
    <py3.12> scripts/diagnose_ingest_node_ab.py --groups all --limit 10

★★ 为什么要有这个脚本：

   V-160 把「推荐偏差大」归结为两个真凶（脱敏吃掉知识点名、按 id 截断挤出
   整章候选），但那是**读代码 + 比对 request_payload** 得到的结论，没有一条
   「同一批题、换口径、看模型实际选了哪个节点」的证据。老师看到的偏差是
   结果层面的，修完也得用结果层面证明它真的变好了。

★★ 四组口径（刻意做成递进，好归因）：

   G1 旧口径      全校节点 `order_by("id")[:200]`，键名 `name`  ← git HEAD 的原样
   G2 仅修键名    同上，键名 `node_name`
   G3 现行实况    批次上的科目（机械基础）单科、装得下全给，键名 `node_name`
   G4 科目改对    零件测量单科、装得下全给，键名 `node_name`

   G1→G2 是「脱敏」的单独作用，G2→G3 是「按科目 + 覆盖」的单独作用，
   G3→G4 是「科目本身挂错」的单独作用。**只跑 G1 vs G3 会把三个变量搅在一起**。

★★ 判据（每格一个词，不写"差不多"）：

   hit   模型选的正是基准节点
   near  选在基准的**同一任务**下（分对了小节，但落到兄弟知识点）
   far   选了，但不在同一任务下
   zero  模型明确返回 0（"候选里没有匹配的"）
   nout  node_id 不在候选集（旧代码直接判失败）
   fail  调用失败（provider 挂了 / schema 不符）
   ★ 「脱敏把 node_name 整列抹掉」不单列判据，只打 `·遮` 标记：
     改前的代码没有守卫，名字被吃掉时它照样把模型**盲选**的结果写进
     `node_id` —— 要复现的正是那个结果，"守卫命中"是改后才有的行为。

★★ 基准从哪来：**不是老师确认的金标准**，是按知识库节点名人工判定的参考答案
   （见 BASE 表，逐题写了理由）。它的作用是横向量对比，不是绝对正确率。

★ 不写库：只用 `IngestItem.raw_segment` 的副本做 payload，`_call` 的
  `persist_mapping=False`。跑完在 `artifacts/ingest-node-ab/` 留一份 Markdown。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import connection  # noqa: E402

from apps.ai.models import AICallLog, AITask  # noqa: E402
from apps.ingest import ai_assist  # noqa: E402
from apps.ingest.models import IngestItem  # noqa: E402
from apps.knowledge.models import KnowledgeNode  # noqa: E402

BATCH_ID = 10033
ORG_ID = 1
COURSE_WRONG = 1      # 机械基础（批次上挂的科目）
COURSE_RIGHT = 764    # 零件测量（卷子真实内容所属）

#: 10 道题：item_id → (参考答案 node_id, 理由)
#: ★ 覆盖四种题型与五个项目，避免"只挑简单题"把结论做漂亮。
BASE: dict[int, tuple[int, str]] = {
    21573: (2642, "问「上极限尺寸-公称尺寸」得到什么 → 上极限偏差的定义"),
    21575: (2647, "标准公差等级精度比较 → 标准公差与基本偏差"),
    21576: (2649, "基本偏差 n/p 的轴与 H 孔配合 → 基孔制配合"),
    21578: (2658, "测量技术包含「测量与检验」→ 测量、测试与检验"),
    21579: (2661, "无刻度专用测量器具 → 量规"),
    21580: (2669, "游标卡尺测块规的示值误差修正 → 示值误差与零位校对"),
    21586: (2691, "万能角度尺组合方式决定可测角度范围 → 组合方式与测量步骤"),
    21587: (2635, "「合格零件是否一定具有互换性」→ 互换性的概念"),
    21589: (2647, "φ30h6/φ20h7/φ10h7 公差数值是否相同 → 标准公差与基本偏差"),
    21592: (2642, "极限偏差包括哪两项 → 上极限偏差与下极限偏差"),
}

GROUPS = {
    "G1": {
        "label": "旧口径(全校/前200/裸name)",
        "builder": "legacy", "course_id": None, "key": "name",
    },
    "G2": {
        "label": "仅修键名(全校/前200/node_name)",
        "builder": "legacy", "course_id": None, "key": "node_name",
    },
    "G3": {
        "label": "现行实况(机械基础单科/全给)",
        "builder": "current", "course_id": COURSE_WRONG, "key": "node_name",
    },
    "G4": {
        "label": "科目改对(零件测量单科/全给)",
        "builder": "current", "course_id": COURSE_RIGHT, "key": "node_name",
    },
}


# ══════════════════════════════════════════════════════════════
#  候选池：三种来源，口径差别就是被测变量
# ══════════════════════════════════════════════════════════════


def load_rows(group: dict) -> list:
    """按组的口径取候选行。

    ★ `legacy` 分支必须与 `git show HEAD:server/apps/ingest/ai_assist.py`
      逐字一致（`order_by("id")[:200]`、无科目过滤）—— 只要它"更好"一点，
      对照组就不再是"改前"，整张表都失去意义。
    ★ `current` 分支直接调生产函数 `_candidate_rows`，不复制它的逻辑：
      复制就等于在测我抄得对不对，而不是测线上跑的是什么。
    """
    from apps.knowledge.models import KnowledgeNode as KN

    qs = KN.objects.for_org(ORG_ID).filter(task__isnull=False)
    if group["builder"] == "legacy":
        return list(qs.select_related("task").order_by("id")[:200])

    cid = int(group["course_id"])
    rows, _ids = ai_assist._candidate_rows(qs.filter(course_id=cid), [cid])
    return list(rows)


def candidate_payload(rows: list, key: str) -> list[dict]:
    """候选列表。`key` 是本次被测的键名（`name` / `node_name`）。"""
    return [
        {"node_id": n.id, "code": n.code, key: n.name,
         "task_name": getattr(n.task, "name", "") or ""}
        for n in rows
    ]


def judge(data: dict, candidates: list[dict], base_id: int,
          task_by_id: dict[int, int | None]) -> tuple[str, int, float, str]:
    """把一次返回判成一个词。返回 `(判据, node_id, confidence, 理由)`。"""
    try:
        nid = int(data.get("node_id") or 0)
    except (TypeError, ValueError):
        return "fail", 0, 0.0, f"node_id 不是整数: {data.get('node_id')!r}"
    conf = ai_assist._clamp01(data.get("confidence"))
    reason = str(data.get("reason") or "")[:80]
    by_id = {c["node_id"] for c in candidates}
    if nid == 0:
        return "zero", 0, conf, reason
    if nid not in by_id:
        return "nout", nid, conf, reason
    if nid == base_id:
        return "hit", nid, conf, reason
    if task_by_id.get(nid) and task_by_id.get(nid) == task_by_id.get(base_id):
        return "near", nid, conf, reason
    return "far", nid, conf, reason


# ══════════════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════════════


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default="", help="逗号分隔的 item id，默认用 BASE 表")
    ap.add_argument("--groups", default="all", help="all / G1,G3")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 道（调试用）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只统计候选池与基准是否在池内，不发起调用（零成本）")
    args = ap.parse_args()

    print(f"库: {connection.settings_dict['HOST']}:"
          f"{connection.settings_dict['PORT']}/{connection.settings_dict['NAME']}")

    item_ids = ([int(x) for x in args.items.split(",") if x.strip()]
                if args.items else list(BASE))
    if args.limit:
        item_ids = item_ids[:args.limit]
    keys = list(GROUPS) if args.groups == "all" else [
        g.strip() for g in args.groups.split(",") if g.strip()]
    for k in keys:
        if k not in GROUPS:
            print(f"未知组 {k!r}，可选 {list(GROUPS)}")
            return 2

    from apps.ingest.models import IngestBatch

    batch = IngestBatch.objects.get(pk=BATCH_ID)
    # ★★ `teacher_id` 不能传 None：`_invoke_billed` 的第一行是
    #   「没有 teacher_id 就不计费」，直接短路到 `_invoke_once`，
    #   而那条路上 `pick_route(org=ctx.org)` 拿不到机构（ctx.org 为空）
    #   → 落到 `DEFAULT_ROUTES`（全是 echo 桩），**自带 Key 也不会被解析**。
    #   实测代价：`teacher_id=None` 时 40 次调用全是 echo，返回的 node_id=0
    #   看起来像「模型说没匹配」，实际是回声桩按 schema 填的占位值。
    teacher_id = batch.created_by_id
    if not teacher_id:
        print(f"★ 批次 {BATCH_ID} 没有 created_by，无法按真实路径调用（会退化成 echo）")
        return 2
    print(f"以批次创建者 teacher_id={teacher_id} 身份调用（与线上导入同路径）")

    items = {it.id: it for it in IngestItem.objects.filter(
        batch_id=BATCH_ID, id__in=item_ids)}
    missing = [i for i in item_ids if i not in items]
    if missing:
        print(f"★ 批次 {BATCH_ID} 里找不到这些 item：{missing}")
        return 2

    # 基准节点所属任务（判 near 用）
    base_ids = [b for b, _ in BASE.values()]
    task_by_id = dict(
        KnowledgeNode.objects.filter(id__in=base_ids)
        .values_list("id", "task_id"))

    # ── 候选池体检（零成本，先跑这个）──
    pools: dict[str, tuple[list, list[dict]]] = {}
    print("\n候选池：")
    for g in keys:
        rows = load_rows(GROUPS[g])
        cands = candidate_payload(rows, GROUPS[g]["key"])
        pools[g] = (rows, cands)
        ids = {c["node_id"] for c in cands}
        inside = sum(1 for b in base_ids if b in ids)
        print(f"  {g} {GROUPS[g]['label']}: {len(cands)} 条候选，"
              f"10 个基准节点在池内 {inside}/{len(base_ids)}")
        if rows:
            print(f"      课程分布 {sorted({int(n.course_id or 0) for n in rows})}")

    if args.dry_run:
        print("\n（--dry-run：未发起任何调用）")
        return 0

    # ── 真调用 ──
    results: dict[int, dict[str, dict]] = {}
    for iid in item_ids:
        seg = dict(items[iid].raw_segment or {})
        base_id, why = BASE[iid]
        results[iid] = {}
        print(f"\n── item {iid} 基准 {base_id}（{why}）")
        print(f"   题干: {(seg.get('stem_text') or '')[:60]}")
        for g in keys:
            _rows, cands = pools[g]
            payload = ai_assist._item_payload(seg)
            payload["nodes"] = cands
            res = ai_assist._call(
                org_id=ORG_ID, teacher_id=teacher_id,
                task=AITask.TAG_QUESTION,
                prompt_key=ai_assist.NODE_PROMPT_KEY,
                payload=payload, schema=ai_assist.NODE_SCHEMA,
                system_prompt=ai_assist.NODE_SYSTEM,
                business_id=BATCH_ID,
            )
            if not res.get("ok"):
                cell = {"judge": "fail", "node": 0, "conf": 0.0,
                        "reason": str(res.get("error") or res.get("status"))[:80],
                        "call_log_id": res.get("call_log_id"),
                        "provider": res.get("provider") or "",
                        "masked": bool(res.get("candidates_masked"))}
            else:
                # ★ `masked` 只作**标记**，不覆盖判据：
                #   改前的代码没有 `_candidates_lost_names` 守卫，名字被吃掉时
                #   它照样把模型盲选的结果写进 `node_id`。要复现的正是那个结果。
                j, nid, conf, reason = judge(
                    res.get("data") or {}, cands, base_id, task_by_id)
                cell = {"judge": j, "node": nid, "conf": conf,
                        "reason": reason,
                        "call_log_id": res.get("call_log_id"),
                        "provider": res.get("provider") or "",
                        "masked": bool(res.get("candidates_masked"))}
            results[iid][g] = cell
            name = next((c[GROUPS[g]["key"]] for c in cands
                         if c["node_id"] == cell["node"]), "")
            flag = "·遮" if cell["masked"] else ""
            print(f"   {g} {cell['judge']:5s} node={cell['node']:<5} "
                  f"conf={cell['conf']:.2f} {name[:20]:22s} "
                  f"[{cell['provider']}]{flag} {cell['reason'][:40]}")

    # ── token / 成本（按 call_log_id 回查，`_call` 不回传 tokens）──
    logs = {r.id: r for r in AICallLog.objects.filter(
        id__in=[c["call_log_id"] for g in results.values()
                for c in g.values() if c["call_log_id"]])}
    tok = {}
    for g in keys:
        got = [logs[c["call_log_id"]] for iid in results
               for k, c in results[iid].items() if k == g and c["call_log_id"]]
        tok[g] = (sum(r.input_tokens or 0 for r in got),
                  sum(r.output_tokens or 0 for r in got),
                  sum(float(r.cost_yuan or 0) for r in got))

    # ── 汇总 + 落盘 ──
    words = ["hit", "near", "far", "zero", "nout", "fail"]
    lines = [
        f"# 知识点推荐 改前/改后对照（批次 {BATCH_ID}，{len(item_ids)} 题）",
        "",
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "| 组 | 口径 | " + " | ".join(str(i) for i in item_ids) + " | "
        + " | ".join(words) + " | in_tok | 成本(元) |",
        "|" + "---|" * (3 + len(item_ids) + len(words) + 2),
    ]
    for g in keys:
        counts = {w: sum(1 for iid in results if results[iid][g]["judge"] == w)
                  for w in words}
        ti, to, cost = tok[g]
        row = [g, GROUPS[g]["label"]] + [
            f"{results[iid][g]['judge']}" for iid in item_ids] + [
            str(counts[w]) for w in words] + [str(ti), f"{cost:.4f}"]
        lines.append("| " + " | ".join(row) + " |")
    lines += ["", "## 逐题明细", ""]
    for iid in item_ids:
        seg = items[iid].raw_segment or {}
        base_id, why = BASE[iid]
        base_name = KnowledgeNode.objects.get(id=base_id).name
        lines.append(f"### {iid} → 基准 {base_id} {base_name}")
        lines.append("")
        lines.append(f"- 题干：{(seg.get('stem_text') or '')[:120]}")
        lines.append(f"- 基准理由：{why}")
        for g in keys:
            c = results[iid][g]
            nm = next((cc[GROUPS[g]["key"]] for cc in pools[g][1]
                       if cc["node_id"] == c["node"]), "")
            lines.append(f"- {g} `{c['judge']}` node={c['node']} {nm} "
                         f"conf={c['conf']:.2f} · {c['reason']}")
        lines.append("")

    out_dir = ROOT / "artifacts" / "ingest-node-ab"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"ab-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n汇总（hit/near/far/zero/nout/fail）：")
    for g in keys:
        counts = {w: sum(1 for iid in results if results[iid][g]["judge"] == w)
                  for w in words}
        ti, to, cost = tok[g]
        print(f"  {g} {GROUPS[g]['label']}: "
              + " ".join(f"{w}={counts[w]}" for w in words)
              + f"  in={ti} out={to} ¥{cost:.4f}")
    print(f"\n明细已写入：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
