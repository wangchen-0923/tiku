"""把批次的科目范围改成「零件测量」并重推知识点（**会改库，先备份**）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \
    ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=pg ZF_CACHE=locmem \
    <py3.12> scripts/rerun_ingest_node_scope.py --dry-run
    <py3.12> scripts/rerun_ingest_node_scope.py --apply

★★ 为什么需要这个脚本，而不直接打「批量 AI → 知识点」接口：

   `run_bulk_ai` 只做「跑一遍、写回结果」，它**不清理上一轮的痕迹**。
   而 `ai_assist._warn()` 的去重口径是「文本完全相同才不重复」——
   上一轮留下的 `AI_SUGGESTED_NODE: JXJC-C02-T03-K01 间歇机构… confidence=0.62`
   会原样留着，这一轮再写一条 `AI_NODE_NO_MATCH`。界面上于是同时出现
   「已推荐知识点」和「没匹配到」两条告警，指向相反结论。

   重推的语义是「这一维度的旧结论作废、按新范围重算」，所以必须先把
   `node_id` / `ai_suggestions.node` / `AI_NODE_*` / `AI_SUGGESTED_NODE`
   清干净，再跑。这也让「重推前后」可比。

★★ 备份是硬要求（本项目纪律：造数与清理必须可重复、可回滚）：

   改库前把两批全部 `raw_segment` 原样写到
   `artifacts/ingest-node-ab/backup-batch-*-<ts>.json`，
   回滚只需按 id 写回。**不做 `--yes` 之外的确认**，因为这是脚本不是交互终端。

★ 顺序不能换：先改范围（`set_batch_scope` 会清越界 node 并写 `scope_reset`），
  再清痕迹，最后 `run_bulk_ai` —— 否则 `_suggest_node` 读到的
  `item.batch.scope_course_ids` 还是旧科目，候选依旧全错。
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

from apps.accounts.models import User  # noqa: E402
from apps.ingest import bulk, pipeline  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402

ORG_ID = 1
COURSE_RIGHT = 764          # 零件测量
BATCHES = (10032, 10033)

#: 重推要清掉的告警前缀：它们描述的是「上一轮知识点推荐」的结论。
NODE_WARN_PREFIXES = ("AI_NODE_", "AI_SUGGESTED_NODE")

OUT_DIR = ROOT / "artifacts" / "ingest-node-ab"


def backup(items: list[IngestItem], stamp: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = [
        {"id": it.id, "seq": it.seq, "raw_segment": it.raw_segment}
        for it in items
    ]
    out = OUT_DIR / f"backup-batch-{items[0].batch_id}-{stamp}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    return out


def scrub(raw: dict) -> tuple[dict, int]:
    """清掉「知识点推荐」这一维度的旧结论。返回 (新 raw, 清掉的告警条数)。

    ★ 只清 node 维度：`answer` / `difficulty` / `explain` 的建议一个字都不动。
      重推知识点把答案建议一起清掉，等于让老师重新确认一遍已经确认过的东西。
    """
    raw = dict(raw)
    raw.pop("node_id", None)
    raw.pop("node_source", None)
    sug = dict(raw.get("ai_suggestions") or {})
    sug.pop("node", None)
    if sug:
        raw["ai_suggestions"] = sug
    else:
        raw.pop("ai_suggestions", None)
    kept, dropped = [], 0
    for w in (raw.get("warnings") or []):
        if str(w).startswith(NODE_WARN_PREFIXES):
            dropped += 1
            continue
        kept.append(w)
    if kept:
        raw["warnings"] = kept
    else:
        raw.pop("warnings", None)
    return raw, dropped


def read_warn(raw: dict) -> str:
    """从告警里取本次推荐结果（成功带 code+置信度，失败带错误码）。"""
    for w in (raw.get("warnings") or []):
        if str(w).startswith(NODE_WARN_PREFIXES):
            return str(w)
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的改库并重推")
    ap.add_argument("--dry-run", action="store_true",
                    help="只预演（默认行为，写出来是为了让命令自己说明意图）")
    ap.add_argument("--batches", default=",".join(str(b) for b in BATCHES))
    ap.add_argument("--course", type=int, default=COURSE_RIGHT)
    args = ap.parse_args()
    if args.apply and args.dry_run:
        ap.error("--apply 与 --dry-run 只能选一个")
    args.apply = args.apply and not args.dry_run

    batch_ids = [int(x) for x in args.batches.split(",") if x.strip()]
    print(f"库: {connection.settings_dict['HOST']}:"
          f"{connection.settings_dict['PORT']}/{connection.settings_dict['NAME']}")
    print(f"目标科目 course_id={args.course}；批次 {batch_ids}；"
          f"模式={'APPLY' if args.apply else 'DRY-RUN'}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report: list[str] = [
        f"# 科目改正 + 知识点重推（{stamp}）", "",
        f"目标科目：{args.course}（零件测量）；批次：{batch_ids}", "",
    ]

    for bid in batch_ids:
        batch = IngestBatch.objects.for_org(ORG_ID).filter(pk=bid).first()
        if batch is None:
            print(f"★ 批次 {bid} 不存在")
            return 2
        items = list(batch.items.order_by("seq"))
        old_scope = list(batch.scope_course_ids)
        print(f"\n══ 批次 {bid}：状态 {batch.status}，范围 {old_scope}，"
              f"{len(items)} 题")

        # ── 越界预演（set_batch_scope 自己会算，这里只打印给人看）──
        from apps.knowledge.models import KnowledgeNode

        node_ids = sorted({int((it.raw_segment or {}).get("node_id"))
                           for it in items
                           if (it.raw_segment or {}).get("node_id")})
        course_of = dict(
            KnowledgeNode.objects.filter(pk__in=node_ids)
            .values_list("id", "course_id"))
        oob = [(it.id, it.seq, (it.raw_segment or {}).get("node_id"))
               for it in items
               if (it.raw_segment or {}).get("node_id")
               and course_of.get(int((it.raw_segment or {})["node_id"]))
               not in (None, args.course)]
        print(f"   越界题 {len(oob)} 道：{oob[:12]}")

        user = User.objects.filter(pk=batch.created_by_id).first()
        if user is None:
            print(f"★ 批次 {bid} 的 created_by 不存在，无法按真实身份重推")
            return 2

        if not args.apply:
            stale = sum(
                1 for it in items
                for w in ((it.raw_segment or {}).get("warnings") or [])
                if str(w).startswith(NODE_WARN_PREFIXES))
            print(f"   [dry] 将备份 {len(items)} 题；将清 {stale} 条 node 告警；"
                  f"将改范围为 [{args.course}] 并清 {len(oob)} 道越界；"
                  f"将重推 {len(items)} 题")
            continue

        # ── ① 备份 ──
        path = backup(items, stamp)
        print(f"   备份：{path}")

        # ── ② 改范围（显式授权清越界）──
        res = pipeline.set_batch_scope(
            org_id=ORG_ID, user=user, batch_id=bid,
            course_ids=[args.course], clear_out_of_scope=True)
        print(f"   改范围回执：cleared={res.get('cleared_count')} "
              f"ai_rerun={res.get('ai_rerun')}")

        # ── ③ 清 node 维度痕迹 ──
        dropped = 0
        for it in items:
            raw, n = scrub(it.raw_segment or {})
            dropped += n
            it.raw_segment = raw
            it.save(update_fields=["raw_segment"])
        print(f"   清掉旧 node 告警 {dropped} 条")

        # ── ④ 重推（走生产批量入口，不是脚本里另写一套）──
        out = bulk.run_bulk_ai(
            org_id=ORG_ID, user=user, batch_id=bid,
            item_ids=[it.id for it in items], actions=["node"])
        sm = out.get("summary") or {}
        print(f"   重推结果：{sm}")

        # ── ⑤ 逐题打印 ──
        report += [f"## 批次 {bid}（{len(items)} 题）", "",
                   f"- 原范围：{old_scope} → [{args.course}]",
                   f"- 越界清空：{res.get('cleared_count')} 道 · {oob[:12]}",
                   f"- 重推汇总：{sm}", "",
                   "| seq | item | 题干 | 结果 |", "|---|---|---|---|"]
        for it in IngestItem.objects.filter(batch_id=bid).order_by("seq"):
            raw = it.raw_segment or {}
            stem = str(raw.get("stem_text") or "")[:34].replace("|", "/")
            w = read_warn(raw).replace("|", "/")
            print(f"   {it.seq:>2} {it.id} node={raw.get('node_id')} {w[:70]}")
            report.append(f"| {it.seq} | {it.id} | {stem} | {w} |")
        report.append("")

    if args.apply:
        out_dir = OUT_DIR
        f = out_dir / f"rerun-{stamp}.md"
        f.write_text("\n".join(report) + "\n", encoding="utf-8")
        print(f"\n报告：{f}")
    else:
        print("\n（dry-run：未改库、未调用）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
