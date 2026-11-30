# -*- coding: utf-8 -*-
"""AI 编排层底座守门（P1 前置）专项验证。

P1 的三块能力（主观题建议分 / 双评仲裁 / 答案聚类）全部踩在编排层上，
而编排层原本有四个**静默失效**的坑，任一不修都会让 P1「看起来做了、
实际没生效」：

  ① `AIRequest.max_cost_yuan` 是死字段——定义、透传，但编排层从不读；
     `MAX_JUDGE_COST_YUAN=0.05` 因此只是一句文档。双评把调用数×2，
     不接通等于成本闸门随成本一起翻倍而无人拦。
  ② `openai_compat` 把 `temperature` 硬编码为 0——业务层传 0.1/0.2
     全部无效，日志里看不出任何异常。双评与一致性检测都靠它。
  ③ `pick_route()` 只返回第一条候选，且没有跨候选 fallback——
     「在 DEFAULT_ROUTES 里写两条不同 model」不等于双评。
  ④ 自带 Key 时 `cred.model` 覆盖路由 model——同一个 Key 下跑两个
     模型会塌缩成一个，双评静默退化为单评。

另验状态机补边：`MANUAL_ENTERED → TEACHER_CONFIRMED`
（教师采纳 AI 建议后再点「确认」必须有合法边，否则被记成「改判」）。

★ 全程不碰真实业务数据：只用 echo 桩 + 系统级调用（无 teacher_id，避开计费），
  不写任何 ScoreResult。
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from unittest.mock import patch

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1",
    "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou",
    "ZF_DB_USER": "zhifou",
    "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from apps.ai.base import AIRequest  # noqa: E402
from apps.ai.masking import sanitize  # noqa: E402
from apps.ai.orchestrator import (  # noqa: E402
    AIOrchestrator,
    CallContext,
    STATUS_COST_CAP_EXCEEDED,
    STATUS_SUCCESS,
    forget_idempotent,
)
from apps.ai.providers import (  # noqa: E402
    ModelRoute,
    ProviderError,
    ProviderResponse,
    get_provider,
)
from apps.ai.routing import pick_route  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  [FAIL] {name}" + (f" —— {detail}" if detail else ""))


def section(title: str) -> None:
    print(f"\n【{title}】")


def _echo():
    """取 echo 桩单例并清空调用记录。"""
    p = get_provider("echo")
    p.calls.clear()
    return p


_REC: list[dict] = []


class _RecProvider:
    """记录每次调用的假 provider（带 `with_credentials`，能走到覆盖分支）。

    ★★ 为什么不再拿 echo 桩断言：系统级调用（无 `teacher_id`）现在会
      **真的**加载机构并解析凭据——这正是修掉「后台批量全是桩输出、
      日志却全 SUCCESS」之后的正确行为。于是路由不再落到 echo，
      `echo.calls` 恒为空，断言看起来像产品缺陷，实际是脚本的假设过期了。

      要断言「provider 到底收到了什么」，必须显式注入一个记录器。
    """

    name = "rec"

    def with_credentials(self, *, api_key, base_url="", model="",
                         transport=None):
        return self

    def invoke(self, *, payload, model, system_prompt, user_prompt,
               output_schema=None, timeout=None, **kw):
        _REC.append({"model": model, "temperature": kw.get("temperature")})
        return ProviderResponse(
            text='{"tag": "概念混淆"}', data={"tag": "概念混淆"}, model=model,
        )


@contextmanager
def _rec():
    _REC.clear()
    with patch("apps.ai.orchestrator.get_provider",
               return_value=_RecProvider()):
        yield _REC


def _payload() -> object:
    payload, _mapping, _names = sanitize(
        {"stem": "写出 0.5 的分数表示。", "student_answer": "二分之一"},
        subject="MECHANICS",
        grade_band="SECONDARY_VOCATIONAL",
        persist_mapping=False,      # ★ 纯本地验证：不写 pii_mapping 表
    )
    return payload


def _req(*, max_cost_yuan=None, temperature=None, task="judge_error_tag"):
    opts = {}
    if temperature is not None:
        opts["temperature"] = temperature
    return AIRequest(
        task=task,
        prompt_template_key="jxzc.secondary_vocational.judge_error_tag",
        payload=_payload(),
        org_id=1,
        teacher_id=None,          # ★ 系统级：不走计费包裹
        output_schema={"type": "object", "required": ["tag"]},
        max_cost_yuan=max_cost_yuan,
        options=opts,
    )


# ══════════════════════════════════════════════════════════════
print("=" * 72)
print("AI 编排层底座守门（P1 前置）")
print("=" * 72)


def _call(req: AIRequest, *, ctx: CallContext):
    """调一次编排器，**先清掉这个请求的幂等缓存**。

    ★★ 不清理的后果是断言**静默失真**：同一 task + payload 第二次调用
      直接命中缓存，provider 一次都没调，而 `status` 依然是 SUCCESS。
      于是「provider 真的被调了一次」「temperature 真的传下去了」
      这类断言全部拿不到调用记录，看起来像产品缺陷，实际是脚本自己
      踩了缓存。本脚本的全部意义就是靠这类断言守门，所以必须清。
    """
    forget_idempotent(req)
    return AIOrchestrator.invoke(req, ctx=ctx)


# ── ① candidates_override 真的绕过路由表 ──
section("① pick_route 显式候选（双评的前提）")
# ★ 故意用不在 ALL_TASKS 里的任务名：若仍走 routes_for() 会抛 ValueError，
#   能通过就证明 override 确实绕过了路由表。
r1 = pick_route(
    "__not_a_task__",
    candidates_override=[ModelRoute("echo", "text-strong", 2.0, 6.0)],
)
check("candidates_override 绕过 routes_for（未知任务名也能选路）",
      r1.route.model == "text-strong", str(r1.route))
r2 = pick_route(
    "__not_a_task__",
    candidates_override=[
        ModelRoute("echo", "model-a", 2.0, 6.0),
        ModelRoute("echo", "model-b", 2.0, 6.0),
    ],
)
check("candidates_override 按顺序取第一条（不会一次调两个）",
      r2.route.model == "model-a", str(r2.route))
try:
    pick_route(
        "__not_a_task__", budget_left_yuan=0.0,
        candidates_override=[ModelRoute("echo", "model-a", 2.0, 6.0)],
        est_input_tokens=1000, est_output_tokens=1000,
    )
    ok3 = False
except RuntimeError:
    ok3 = True
check("候选全超预算时显式抛错（不静默随便用一个）", ok3)

# ── ② temperature 真的透传到 provider ──
section("② temperature 透传（原为硬编码 0）")
with _rec() as rec:
    res = _call(_req(temperature=0.2), ctx=CallContext(org_id=1))
    check("调用成功", res.status == STATUS_SUCCESS, res.error_message)
    check("provider 收到 temperature=0.2（不再被硬编码 0 吞掉）",
          bool(rec) and rec[-1].get("temperature") == 0.2,
          str(rec[-1] if rec else None))

with _rec() as rec:
    _call(_req(), ctx=CallContext(org_id=1))
    check("未传 temperature 时不下发（由 provider 用自己的缺省 0.0）",
          bool(rec) and rec[-1].get("temperature") is None,
          str(rec[-1] if rec else None))

# ★ 非法值必须显式报错，不能 clamp
from apps.ai.providers.openai_compat import OpenAICompatProvider  # noqa: E402

for bad, label in ((3.0, "超范围 3.0"), ("abc", "非数字 'abc'"), (True, "布尔 True")):
    try:
        OpenAICompatProvider._temperature(bad)
        raised = False
    except ProviderError:
        raised = True
    check(f"temperature {label} 显式报错（不静默 clamp）", raised)
check("temperature 合法值 0 / 2 原样通过",
      OpenAICompatProvider._temperature(0) == 0.0
      and OpenAICompatProvider._temperature(2) == 2.0)

# ── ③ max_cost_yuan 真的拦得住 ──
section("③ 单次成本上限（原为死字段）")
with _rec() as rec:
    res = _call(
        _req(max_cost_yuan=1e-9), ctx=CallContext(
            org_id=1,
            route_override=[ModelRoute("echo", "text-strong", 2.0, 6.0)],
        ),
    )
    check("超上限时状态为 COST_CAP_EXCEEDED（不是 FAILED）",
          res.status == STATUS_COST_CAP_EXCEEDED, res.status)
    check("超上限时**没有真的调用 provider**（零调用）",
          len(rec) == 0, f"calls={len(rec)}")
    check("错误信息写清了上限与预计花费",
          "上限" in (res.error_message or "")
          and "预计" in (res.error_message or ""),
          res.error_message)

with _rec():
    res = _call(
        _req(max_cost_yuan=0), ctx=CallContext(org_id=1),
    )
    check("上限为 0 显式拒绝（不是当成「不限制」）",
          res.status == STATUS_COST_CAP_EXCEEDED, res.status)

with _rec() as rec:
    res = _call(
        _req(max_cost_yuan=1.0), ctx=CallContext(org_id=1),
    )
    check("上限充裕时正常调用", res.status == STATUS_SUCCESS and len(rec) == 1,
          f"{res.status} / calls={len(rec)}")

# ★ 降级：贵候选买不起、便宜候选买得起 → 应降级而不是直接拒
echo = _echo()
with _rec() as rec:
    res = _call(
        _req(max_cost_yuan=1e-6),
        ctx=CallContext(
            org_id=1,
            route_override=[
                ModelRoute("echo", "pricey", 900.0, 900.0),
                ModelRoute("echo", "cheap", 0.0, 0.0),
            ],
        ),
    )
    check("超上限时先尝试降级到更便宜的候选",
          res.status == STATUS_SUCCESS
          and bool(rec) and rec[-1]["model"] == "cheap",
          f"{res.status} / {rec[-1]['model'] if rec else 'no-call'}")

# ── ④ 双评不塌缩：respect_route_model ──
section("④ 自带 Key 下的双评不塌缩为单评")
from types import SimpleNamespace  # noqa: E402

_FEINT_CALLS: list[dict] = []


class _FeintProvider:
    """带 `with_credentials` 的假 provider。

    ★ 为什么不用 echo：echo **没有** `with_credentials`，走不到
      「凭据 model 覆盖路由 model」那条分支。而这条分支正是
      「双评为啥会塌缩成单评」的现场——必须用假 provider 才能验证。
    """

    name = "feint"

    def with_credentials(self, *, api_key, base_url="", model="",
                         transport=None):
        return _FeintProvider()

    def invoke(self, *, payload, model, system_prompt, user_prompt,
               output_schema=None, timeout=None, **kw):
        _FEINT_CALLS.append({"model": model, "temperature": kw.get("temperature")})
        return ProviderResponse(
            text='{"tag": "概念混淆"}', data={"tag": "概念混淆"}, model=model,
        )


_FEINT_CALLS.clear()
with patch("apps.ai.orchestrator.get_provider",
           return_value=_FeintProvider()):
    _call(_req(), ctx=CallContext(
        org_id=1,
        credential=SimpleNamespace(
            api_key="sk-test", base_url="https://example.invalid",
            model="user-picked"),
        route_override=[ModelRoute("openai_compat", "model-a", 2.0, 6.0)],
    ))
check("默认：凭据 model 覆盖路由 model（既有行为不变）",
      _FEINT_CALLS and _FEINT_CALLS[-1]["model"] == "user-picked",
      str(_FEINT_CALLS[-1] if _FEINT_CALLS else None))

_FEINT_CALLS.clear()
with patch("apps.ai.orchestrator.get_provider",
           return_value=_FeintProvider()):
    _call(_req(), ctx=CallContext(
        org_id=1,
        credential=SimpleNamespace(
            api_key="sk-test", base_url="https://example.invalid",
            model="user-picked"),
        route_override=[ModelRoute("openai_compat", "model-a", 2.0, 6.0)],
        respect_route_model=True,
    ))
check("respect_route_model=True：保留路由 model（双评才能拿到两个模型）",
      _FEINT_CALLS and _FEINT_CALLS[-1]["model"] == "model-a",
      str(_FEINT_CALLS[-1] if _FEINT_CALLS else None))

# ★ 两条 route 各调一次 = 两次独立评分
with _rec() as rec:
    for m in ("model-a", "model-b"):
        _call(
            _req(),
            ctx=CallContext(
                org_id=1, respect_route_model=True,
                route_override=[ModelRoute("echo", m, 2.0, 6.0)],
            ),
        )
    check("两次显式候选 → 两次真实调用、两个不同 model",
          [c["model"] for c in rec] == ["model-a", "model-b"],
          str([c["model"] for c in rec]))

# ── ⑤ 状态机补边 ──
section("⑤ 状态机：MANUAL_ENTERED → TEACHER_CONFIRMED")
from apps.common.constants import ScoreState  # noqa: E402
from apps.common.state import TRANSITIONS, can_transition  # noqa: E402
from types import SimpleNamespace as NS  # noqa: E402

edge = TRANSITIONS["grading.ScoreResult"]
check("MANUAL_ENTERED 允许转 TEACHER_CONFIRMED",
      "TEACHER_CONFIRMED" in edge["MANUAL_ENTERED"],
      str(sorted(edge["MANUAL_ENTERED"])))
check("既有边未丢：MANUAL_ENTERED → TEACHER_MODIFIED / VOID",
      {"TEACHER_MODIFIED", "VOID"} <= set(edge["MANUAL_ENTERED"]))
check("VOID 仍是终态（不得复活）", not edge["VOID"])
fake = NS(state=ScoreState.MANUAL_ENTERED, _meta=NS(app_label="grading", object_name="ScoreResult"))
check("can_transition 对真实对象返回 True",
      can_transition(fake, ScoreState.TEACHER_CONFIRMED))
fake_bad = NS(state=ScoreState.TEACHER_CONFIRMED, _meta=NS(app_label="grading", object_name="ScoreResult"))
check("TEACHER_CONFIRMED 不能回到 MANUAL_ENTERED（防倒流）",
      not can_transition(fake_bad, ScoreState.MANUAL_ENTERED))

# ══════════════════════════════════════════════════════════════
print()
print("=" * 72)
print(f"PASS {PASS} / FAIL {FAIL}")
if FAILED:
    print("FAIL:")
    for n in FAILED:
        print(f"  - {n}")
print("=" * 72)
sys.exit(1 if FAIL else 0)
