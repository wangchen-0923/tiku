#!/usr/bin/env python
"""把**已经导入**的题重新过一遍公式增强（尺寸标注 → TeX）。

    python scripts/backfill_formula_tex.py                # 只打印，不写库
    python scripts/backfill_formula_tex.py --batch 6039   # 只看这一批
    python scripts/backfill_formula_tex.py --batch 6039 --apply

★ 为什么需要它：`formula.to_tex()` 是**解析时**跑的，改了规则只对**新导入**
  的卷子生效。存量批次（正在核对的那一批）不会自己变 —— 而老师等的正是
  那一批。这跟「排版修正放在渲染层」是同一个道理：改规则要配一条回填。

★ 与 `pipeline._enhance_formulas()` **同一份实现**（直接调用它），
  不另写一套替换逻辑 —— 两套写法的差别不会报错，只会在某天表现为
  「新导入的对、老的错」。

★ 默认 dry-run，`--apply` 才写。写之前把 `before/after` 逐条打印出来，
  因为这一步改的是老师正在看的东西。
"""
from __future__ import annotations

import argparse
import copy
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

#: 只看这些状态：入库/丢弃的题不再改（已进题库的文本是命题规范的 ground truth）
EDITABLE = ("PENDING", "CONFIRMED")

#: 规则名里出现这些词，才算「公式类改写」。
#:
#: ★★ 为什么要有这道闸门（2026-11-06 实测）：`_enhance_formulas()` 内部先跑
#:   `formula.normalize()`，它顺带把全角括号换成半角。老批次当年没跑过这一步，
#:   于是「全库回填」一次报出 133 条可改 —— 其中 100 多条只是 `（  ）`→`(  )`。
#:   那是**排版洁癖**，不是老师报告的「公式识别不出来」；把它们一起写进去，
#:   等于让一次公式修复顺手改写一百多道已定稿的题干。
#:   回填的授权范围只有公式，别的一律不碰（真要统一标点另起一次，单独签字）。
_FORMULA_RULE_HINTS = ("$", "φ", "直径", "偏差", "上标", "拆回")


def _is_formula_rule(rule: str) -> bool:
    r = str(rule or "")
    return any(h in r for h in _FORMULA_RULE_HINTS)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=0, help="只处理这一批")
    ap.add_argument("--apply", action="store_true", help="真的写库")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几条（排查用）")
    args = ap.parse_args()

    from apps.ingest.models import IngestItem, IngestItemStatus  # noqa: PLC0415
    from apps.ingest.pipeline import _enhance_formulas  # noqa: PLC0415

    qs = (IngestItem.objects
          .filter(status__in=[getattr(IngestItemStatus, s) for s in EDITABLE])
          .order_by("batch_id", "seq"))
    if args.batch:
        qs = qs.filter(batch_id=args.batch)
    if args.limit:
        qs = qs[:args.limit]

    total = changed = punct_only = 0
    for item in qs.iterator():
        total += 1
        raw = copy.deepcopy(item.raw_segment or {})
        # ★ 先摘掉旧的公式类告警/留档再重算：`_enhance_formulas()` 是**追加**写法，
        #   直接重跑会让 `FORMULA_SUSPECT` 一条变两条，跑三次变四条。
        #   重算等于「用今天的规则重新判一遍」，结果与跑了几次无关。
        raw["warnings"] = [w for w in (raw.get("warnings") or [])
                           if not str(w).startswith("FORMULA_")]
        raw.pop("formula_fixes", None)
        raw.pop("formula_suspects", None)
        before = (raw.get("stem_text"), raw.get("options"),
                  raw.get("answer"), raw.get("explanation"),
                  item.raw_segment.get("warnings") or [])
        _enhance_formulas([raw])
        after = (raw.get("stem_text"), raw.get("options"),
                 raw.get("answer"), raw.get("explanation"),
                 raw.get("warnings") or [])
        if before == after:
            continue
        fixes = raw.get("formula_fixes") or []
        marks = raw.get("formula_suspects") or []
        # 文本真变了，但变的全是标点/单位写法、且没触发任何公式规则 → 不动。
        text_changed = before[:4] != after[:4]
        if text_changed and not any(_is_formula_rule(f.get("rule")) for f in fixes):
            punct_only += 1
            continue
        changed += 1
        what = "、".join(f["field"] + " " + f["rule"] for f in fixes[:3])
        if not what:
            what = "、".join(m["code"] for m in marks) or "（仅告警变化）"
        print(f"\n#{item.batch_id}/{item.seq}（item {item.id}） {what}")
        if before[0] != after[0]:
            print("  before:", repr((before[0] or "")[:120]))
            print("  after :", repr((after[0] or "")[:120]))
        for m in marks:
            print(f"  ⚠ {m['field']} {m['code']}: {m['hint']}（{m['sample']}）")
        if args.apply:
            if str(item.status) == "CONFIRMED":
                # ★ 已确认的题：老师已经对着那一版文本点过「确认」。
                #   回填会改动他确认过的东西 —— 只打印，不写。
                print("  （已确认，跳过写库：需要老师自己再确认一次）")
                continue
            item.raw_segment = raw
            item.save(update_fields=["raw_segment", "updated_at"])

    print("\n" + "-" * 60)
    print(f"扫描 {total} 条，可改 {changed} 条"
          + ("" if args.apply else "（dry-run：一个字节都没写）"))
    if punct_only:
        print(f"另有 {punct_only} 条只有标点/写法差异，按闸门跳过"
              "（那是标点统一，不是公式修复）")
    if not args.apply and changed:
        print("确认无误后加 --apply 写库。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
