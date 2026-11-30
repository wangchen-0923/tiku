"""AI 调用费用预估：**按 token 量**折算（2026-11-21）。

★★ 为什么不用历史 `cost_yuan` 均值做预估：

  BYOK（机构自带 Key）时，`routing._routes_from_credential()` 按设计把
  单价记 0 ——「用自带 Key 本来就不计费，写一个猜测价反而会让成本报表
  出现不属于平台支出的数字」。于是库里 `grading_crop_transcribe` 的
  `cost_yuan` **427 条全是 0**。

  拿这个均值做预估，界面会显示「预计费用 ¥0.00」。这比高估更糟：
  老师以为免费，实际机构在向厂商付账。

  所以预估**只认 token**，钱 = token × 单价。单价取路由价；路由价为 0
  （BYOK / echo 演示通道）时退到参考价，并明确标记 `price_source`
  ——前端必须显示「参考价，实际由机构向厂商结算」。

★ 基准 token 三层回退：本机构近 30 天 → 全平台同任务 → 内置常量。
  新学校一上来没有历史，不能因此报 0。

★ 估算一律**向上取整到 0.1 元**且带 20% 余量：预扣多了结算会退，
  预扣少了一旦余额不够，就只能在「透支」和「账本对不上」之间二选一
  （与 `orchestrator._estimate_tokens` 同一取舍）。
"""

from __future__ import annotations

import logging
import math
from datetime import timedelta
from typing import Any

from django.core.cache import cache
from django.db.models import Avg, Count
from django.utils import timezone

logger = logging.getLogger(__name__)

#: 统计窗口
BASELINE_DAYS = 30

#: 少于这么多样本就不信自己的均值
MIN_SAMPLES = 20

#: 聚合结果缓存（秒）。10 分钟：够挡住「反复打开阅卷页」的重复扫描，
#: 又不会让当天新增的样本迟迟不生效。
CACHE_TTL = 600

#: 安全边际
SAFETY = 1.2

#: 语义判等的触发比例（转录文本 ≠ 标准答案时才调）。
#: 初始 30%，跑过真实数据后按 `fill_blank_equiv / grading_crop_transcribe`
#: 的实际比例修正。
EQUIV_TRIGGER_RATE = 0.30

#: 无样本时的内置基准（2026-11-21 实测 427 条转录：输入 1024–1193，输出恒 484）
FALLBACK_TOKENS: dict[str, tuple[int, int]] = {
    "grading_crop_transcribe": (1140, 484),
    "fill_blank_equiv": (300, 150),
}

#: 路由价为 0 时用的参考价（元 / 百万 token，`vision-strong` 档）。
#: ★ 只用于**展示**，绝不写进 `cost_yuan`。
REFERENCE_PRICE: dict[str, float] = {"in": 3.0, "out": 9.0}

#: 扫描填空批改涉及的两个任务
TASK_TRANSCRIBE = "grading_crop_transcribe"
TASK_EQUIV = "fill_blank_equiv"


def _canonical(task: str) -> str:
    """任务名归一。★ 库里有 `gen_question` / `generate_question` 两套旧名，
    不归一会漏掉一半样本。"""
    try:
        from apps.ai.models import normalize_ai_task

        return normalize_ai_task(task)
    except Exception:      # noqa: BLE001 —— 归一失败不该让预估 500
        return task


def _task_aliases(task: str) -> list[str]:
    """过滤 `task` 时用的候选名（规范名 + 所有指向它的旧名）。"""
    canon = _canonical(task)
    names = {task, canon}
    try:
        from apps.ai.models import AITASK_LEGACY_ALIASES

        for old, new in AITASK_LEGACY_ALIASES.items():
            if new == canon:
                names.add(old)
    except Exception:      # noqa: BLE001
        pass
    return sorted(names)


def baseline_tokens(
    *, org_id: int, task: str, days: int = BASELINE_DAYS,
) -> dict[str, Any]:
    """单次调用的（输入, 输出）token 基准。三层回退。

    返回 `{source, sample_size, in, out}`，`source` ∈ `org` / `platform` / `fallback`。
    """
    canon = _canonical(task)
    key = f"ai:est:base:{org_id}:{canon}:{days}"
    cached = cache.get(key)
    if cached:
        return dict(cached)

    from apps.ai.models import AICallLog

    since = timezone.now() - timedelta(days=days)
    qs = AICallLog.objects.filter(
        task__in=_task_aliases(canon),
        status="SUCCESS",
        input_tokens__gt=0,
        created_at__gte=since,
    )
    for scope, scoped in (("org", qs.filter(org_id=org_id)), ("platform", qs)):
        agg = scoped.aggregate(
            n=Count("id"), ai=Avg("input_tokens"), ao=Avg("output_tokens"))
        if (agg["n"] or 0) >= MIN_SAMPLES:
            out = {
                "source": scope,
                "sample_size": int(agg["n"]),
                "in": round(float(agg["ai"] or 0)),
                "out": round(float(agg["ao"] or 0)),
            }
            cache.set(key, out, CACHE_TTL)
            return dict(out)

    fin, fout = FALLBACK_TOKENS.get(canon, (1000, 400))
    out = {"source": "fallback", "sample_size": 0, "in": fin, "out": fout}
    # ★ 内置常量不进缓存：一旦有真实样本要立刻生效
    return out


def unit_price(*, org_id: int, task: str) -> dict[str, Any]:
    """该任务**实际生效**的单价（元 / 百万 token）。

    `source`：
      · `route`     —— 路由价 > 0，平台代付，按它算钱
      · `reference` —— 路由价为 0（BYOK / echo），按参考价展示
      · `none`      —— 连路由都没有，无从估算
    """
    from apps.org.models import Org

    org = Org.objects.filter(pk=org_id).first()
    try:
        from apps.ai.routing import routes_for

        routes = routes_for(task, org=org)
    except Exception:      # noqa: BLE001 —— 路由算不出来不该让预估 500
        logger.exception("取路由失败 task=%s org=%s", task, org_id)
        routes = []

    for r in routes:
        if r.price_in_per_m > 0 or r.price_out_per_m > 0:
            return {
                "source": "route",
                "provider": r.provider,
                "model": r.model,
                "in": float(r.price_in_per_m),
                "out": float(r.price_out_per_m),
            }
    if routes:
        top = routes[0]
        return {
            "source": "reference",
            "provider": top.provider,
            "model": top.model,
            "in": REFERENCE_PRICE["in"],
            "out": REFERENCE_PRICE["out"],
        }
    return {"source": "none", "provider": "", "model": "",
            "in": 0.0, "out": 0.0}


def estimate_calls(
    *, org_id: int, task: str, calls: int, days: int = BASELINE_DAYS,
    retry_rate: float = 0.0,
) -> dict[str, Any]:
    """估算 `calls` 次调用的 token 与费用（单任务）。"""
    calls = max(0, int(calls or 0))
    base = baseline_tokens(org_id=org_id, task=task, days=days)
    price = unit_price(org_id=org_id, task=task)

    per_call = (
        base["in"] / 1_000_000 * price["in"]
        + base["out"] / 1_000_000 * price["out"]
    )
    raw = calls * per_call * SAFETY * (1 + max(0.0, float(retry_rate)))
    return {
        "task": _canonical(task),
        "calls": calls,
        "tokens_in": calls * base["in"],
        "tokens_out": calls * base["out"],
        "price_source": price["source"],
        "provider": price.get("provider", ""),
        "model": price.get("model", ""),
        "price": {"in_per_m": price["in"], "out_per_m": price["out"]},
        "basis": base,
        "per_call_yuan": round(per_call * SAFETY, 4),
        "raw_yuan": round(raw, 4),
        "total_yuan": _ceil_yuan(raw),
    }


def estimate_scan_fill_blank(
    *, org_id: int, calls: int, days: int = BASELINE_DAYS,
    limit_yuan: float = 20.0, retry_rate: float = 0.0,
) -> dict[str, Any]:
    """扫描填空批改的整批预估（转录 + 语义判等）。

    ★ 只报**转录**的 token：判等是按需触发的，把它折进 token 会让
      「103k 输入」这个数对不上任何一次真实调用，老师反而更不信。
      判等的钱单独计入 `total_yuan`，并在 `equiv` 里说明比例。
    """
    calls = max(0, int(calls or 0))
    tr = estimate_calls(org_id=org_id, task=TASK_TRANSCRIBE, calls=calls,
                        days=days, retry_rate=retry_rate)
    eq_calls = int(round(calls * EQUIV_TRIGGER_RATE))
    eq = estimate_calls(org_id=org_id, task=TASK_EQUIV, calls=eq_calls,
                        days=days, retry_rate=retry_rate)

    raw = tr["raw_yuan"] + eq["raw_yuan"]
    total = _ceil_yuan(raw)

    # ★ 单价来源以转录为准：判等是附属调用，前端只需一句提示。
    source = tr["price_source"]
    return {
        "calls": calls,
        "tokens_in": tr["tokens_in"],
        "tokens_out": tr["tokens_out"],
        "per_call_yuan": round(tr["per_call_yuan"] + (
            eq["per_call_yuan"] * EQUIV_TRIGGER_RATE), 4),
        "raw_yuan": round(raw, 4),
        "total_yuan": total,
        "price_source": source,
        "provider": tr.get("provider", ""),
        "model": tr.get("model", ""),
        "basis": tr["basis"],
        "equiv": {
            "calls": eq_calls,
            "rate": EQUIV_TRIGGER_RATE,
            "total_yuan": eq["total_yuan"],
            "price_source": eq["price_source"],
        },
        "limit_yuan": float(limit_yuan),
        "needs_confirm": total > float(limit_yuan),
    }


def _ceil_yuan(raw: float) -> float:
    """向上取整到 0.1 元。`0` 保持 `0.0`（没有调用就没有费用）。"""
    if raw <= 0:
        return 0.0
    return round(math.ceil(raw * 10) / 10, 1)
