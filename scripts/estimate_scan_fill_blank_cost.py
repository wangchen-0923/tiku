"""填空扫描批改的费用预估基准（只读，不改库）。

用途：给 `docs/扫卷自动化-开发方案.md` 第 3.3 节的口径做**可复跑的实测依据**。
将来 `apps/ai/estimate.py` 实现后，本脚本的算法应与它逐位一致，用来交叉校验。

用法：
    ZF_DB_PORT=15433 PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    DJANGO_SETTINGS_MODULE=zhifou.settings.local ZF_CACHE=locmem \
    python scripts/estimate_scan_fill_blank_cost.py [--org 1] [--calls 90] [--days 30]

★ 为什么必须带 ZF_DB_PORT：漏了会连到 5432 上另一个同名库，
  能查能写、一字不报。脚本开头会打印实际连的 host:port/name。
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
from datetime import timedelta

sys.path.insert(0, "D:/tiku/server")
sys.path.insert(0, "D:/tiku")

# ★ 必须在 django.setup() 之前关掉：admin 自动注册会打一百多行 DEBUG
logging.disable(logging.CRITICAL)

import django  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
django.setup()

from django.conf import settings  # noqa: E402
from django.db.models import Avg, Count  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.ai.models import AICallLog  # noqa: E402
from apps.ai.routing import routes_for  # noqa: E402

#: 转录任务与判等任务的规范名
TASK_TRANSCRIBE = "grading_crop_transcribe"
TASK_EQUIV = "fill_blank_equiv"

#: 无样本时的内置基准（2026-11-21 实测 427 条：输入 1024–1193，输出恒 484）
FALLBACK_IN = 1140
FALLBACK_OUT = 484

#: 语义判等一次的典型用量与触发率
EQUIV_IN, EQUIV_OUT = 300, 150
EQUIV_TRIGGER_RATE = 0.30

#: 安全边际：宁可多估（预扣多了会退，预扣少了只能透支）
SAFETY = 1.20


def _baseline(org_id: int | None, days: int) -> dict:
    """三层回退取基准 token：本机构 → 全平台 → 内置常量。"""
    since = timezone.now() - timedelta(days=days)
    base = AICallLog.objects.filter(
        task=TASK_TRANSCRIBE,
        status="SUCCESS",
        input_tokens__gt=0,
        created_at__gte=since,
    )

    for scope, qs in (("org", base.filter(org_id=org_id)), ("platform", base)):
        agg = qs.aggregate(
            n=Count("id"),
            ai=Avg("input_tokens"),
            ao=Avg("output_tokens"),
        )
        if (agg["n"] or 0) >= 20:
            return {
                "source": scope,
                "sample_size": agg["n"],
                "in": round(float(agg["ai"])),
                "out": round(float(agg["ao"])),
            }

    return {
        "source": "fallback",
        "sample_size": 0,
        "in": FALLBACK_IN,
        "out": FALLBACK_OUT,
    }


def _price(org_id: int | None, task: str) -> dict:
    """单价：路由最强档优先；价为 0（BYOK / 演示通道）时用参考价。"""
    routes = routes_for(task, org=org_id)
    if not routes:
        return {"source": "none", "in": 0.0, "out": 0.0}
    top = routes[0]
    if top.price_in_per_m > 0 or top.price_out_per_m > 0:
        return {
            "source": "route",
            "provider": top.provider,
            "model": top.model,
            "in": top.price_in_per_m,
            "out": top.price_out_per_m,
        }
    # ★ BYOK 时 route 价恒为 0（`_routes_from_credential` 有意为之）。
    #   直接拿它算钱会得到「免费」，比高估更误导。
    for r in routes:
        if r.price_in_per_m > 0 or r.price_out_per_m > 0:
            return {
                "source": "reference",
                "provider": r.provider,
                "model": r.model,
                "in": r.price_in_per_m,
                "out": r.price_out_per_m,
            }
    # 全部为 0：用目录参考价（vision-strong 档）
    return {
        "source": "reference",
        "provider": top.provider,
        "model": top.model,
        "in": 3.0,
        "out": 9.0,
    }


def estimate(
    org_id: int | None, calls: int, days: int, retry_rate: float = 0.0
) -> dict:
    b = _baseline(org_id, days)
    p = _price(org_id, TASK_TRANSCRIBE)
    pe = _price(org_id, TASK_EQUIV)

    per_transcribe = (
        b["in"] / 1_000_000 * p["in"] + b["out"] / 1_000_000 * p["out"]
    )
    per_equiv = (
        EQUIV_IN / 1_000_000 * pe["in"] + EQUIV_OUT / 1_000_000 * pe["out"]
    )
    per_call = per_transcribe + per_equiv * EQUIV_TRIGGER_RATE

    # 只有转录那次必发生，判等按触发率计；两者都要过安全边际
    raw = calls * per_call * SAFETY * (1 + retry_rate)
    shown = math.ceil(raw * 10) / 10

    return {
        "calls": calls,
        "tokens_in": calls * b["in"],
        "tokens_out": calls * b["out"],
        "per_call_yuan": round(per_call * SAFETY, 4),
        "raw_yuan": round(raw, 4),
        "total_yuan": shown,
        "price_source": p["source"],
        "basis": b,
        "price_transcribe": p,
        "price_equiv": pe,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", type=int, default=1)
    ap.add_argument("--calls", type=int, default=90)
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args()

    db = settings.DATABASES["default"]
    print(f"DB = {db['HOST']}:{db['PORT']}/{db['NAME']}")
    print(f"org = {args.org}  calls = {args.calls}  days = {args.days}\n")

    r = estimate(args.org, args.calls, args.days)
    print("基准 token :", r["basis"])
    print("转录单价   :", r["price_transcribe"])
    print("判等单价   :", r["price_equiv"])
    print()
    print(f"整批 token  : {r['tokens_in']:,} 输入 / {r['tokens_out']:,} 输出")
    print(f"单次费用    : ¥{r['per_call_yuan']}（含 20% 余量）")
    print(f"整批裸算    : ¥{r['raw_yuan']}")
    print(f"整批展示值  : ¥{r['total_yuan']}（向上取整到 0.1 元）")
    print(f"单价来源    : {r['price_source']}")
    if r["price_source"] == "reference":
        print("              ★ 参考价，实际由机构向厂商结算")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
