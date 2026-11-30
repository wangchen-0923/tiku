"""批量 AI（B 组）：一个入口跑多种动作，逐题给结果。

★★ 为什么批量必须有独立入口，而不是前端循环单题接口：

  1. **余额预检**：单题接口没法「整批预检」。循环调用时，余额在
     第 7 题耗尽，前 6 题已经扣了钱、后 4 题各失败一次 —— 老师看到
     「成功了 6 道、失败 4 道」却不知道是钱不够，会以为题目有问题。
  2. **逐题归因**：批量结果要能说「第 12 题没匹配到知识点」，
     而不是一个总数。
  3. **不新建逻辑**：每个动作都调**单题那个函数**
     （`ai_assist._suggest_*` / `ai_rewrite.polish_stem`），
     本模块只负责「预检 → 逐个跑 → 收集结果」，不重写任何判据。

★ 预检口径（需求方 2026-11-01 拍板）：**按上限预检、不冻结**。
  先算「题数 × 单次上限价」，不足则整批拒绝（一道请求都不发）；
  执行时逐题 `hold`，中途余额耗尽立即停，剩余题记 `skipped`。
  不整批冻结的原因：冻结会把余额锁住，老师中途想改都改不了。
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Callable

from apps.common.exceptions import ErrorCode, ZfError

logger = logging.getLogger(__name__)

#: 可批量的 AI 动作（**后端白名单**，前端多传一律 400）
ACTIONS = ("answer", "node", "difficulty", "stem_style", "explanation")

#: 单次调用的 token 上限估算值（预检用）。宁可估高一点：
#: 估低了会在中途断掉，估高了只是多拒一次可重试的批次。
_EST_INPUT_TOKENS = 2500
_EST_OUTPUT_TOKENS = 800


def _estimate_cost(route, *, input_tokens: int, output_tokens: int) -> Decimal:
    """单次调用的费用上限（元）。

    ★ 抽出来只为让 `precheck_balance` 里那段循环读得下去；
      口径（输入/输出 token 上限）由模块常量决定，见 `_EST_*`。
    """
    return Decimal(str(route.estimate_cost(
        est_input_tokens=input_tokens,
        est_output_tokens=output_tokens,
    )))


_TASK_OF: dict[str, str] = {
    "answer": "ocr_question",
    "node": "tag_question",
    "difficulty": "calibrate_difficulty",
    "stem_style": "polish_stem_style",
    "explanation": "optimize_explanation",
    # ★ 单题「AI 优化」的答案段（2026-11-10 · 5.3）。
    #
    #   上面的 `answer` 是**识别**语义：`ai_assist._suggest_answer` 从卷面
    #   行表里推断答案（`ocr_question`），批量勾「补答案」走的是它。
    #   而校对页那个按钮是**生成**语义：`ai_rewrite.suggest_answer` 让模型
    #   按题干+知识库写出答案与解析（`gen_explanation`，带 want_answer）。
    #
    #   两者单价不同，混用会让预检算出错误金额：按 ocr_question 估低了，
    #   跑起来会在第二段就断；估高了会白拒一次能跑完的调用。
    #   所以给组合端点一个**独立动作名**，而不是复用 `answer`。
    "answer_gen": "gen_explanation",
    # ★ 需求 2（2026-11-10）：单题「AI 优化」的选项/答案格式规范段。
    #   独立动作名而不是复用 `stem_style`：单价与失败语义都不同
    #   （格式规范走 `format_fields`，看的是写法而不是句式），
    #   混用会让预检按题干改写的价格估，余额差一点就整段跑不起来。
    "field_format": "format_fields",
}


def precheck_balance(
    *, org_id: int, teacher_id: int, actions: list[str], item_count: int,
) -> dict[str, Any]:
    """整批预检。返回 `{ok, need_yuan, balance_yuan, uses_own_key, provider, unknown}`。

    ★★ 三档口径，必须分开说，否则会给出**错误的原因**：

      1. **机构自带 Key**（`_routes_from_credential` 给的路由单价为 0）→
         不走积分，无需预检，`uses_own_key=True`。
      2. **路由仍是 echo**（机构没配 Key / 没接平台 Key）→ 真正的失败原因
         是「AI 未接通」，不是钱。此时**不按余额拦**，否则会报
         「余额不足，请充值」，老师充完还是失败 —— 诊断被引到错方向。
         逐题结果会给 `AI_*_UNAVAILABLE`，那才是实话。
      3. **平台托管 Key**（有单价）→ 按「题数 × 动作数 × 单次上限」估算，
         不足则整批拒绝（`ok=False`）。
    """
    from apps.ai.routing import pick_route
    from apps.billing import services as billing
    from apps.billing.pricing import credits_to_yuan

    try:
        from apps.org.models import Org

        org = Org.objects.filter(pk=org_id).first()
    except Exception:  # noqa: BLE001
        logger.exception("批量预检取机构失败 org=%s", org_id)
        return {"ok": True, "need_yuan": "0", "balance_yuan": "0",
                "uses_own_key": False, "provider": "", "unknown": True}

    need = Decimal("0")
    provider = ""
    try:
        for a in actions:
            task = _TASK_OF.get(a, "polish_stem")
            decision = pick_route(
                task, org=org,
                est_input_tokens=_EST_INPUT_TOKENS,
                est_output_tokens=_EST_OUTPUT_TOKENS,
            )
            provider = decision.route.provider or provider
            need += _estimate_cost(
                decision.route,
                input_tokens=_EST_INPUT_TOKENS,
                output_tokens=_EST_OUTPUT_TOKENS,
            )
        need = need * item_count
    except Exception:  # noqa: BLE001
        logger.exception("批量预检估算失败 org=%s", org_id)
        return {"ok": True, "need_yuan": "0", "balance_yuan": "0",
                "uses_own_key": False, "provider": provider, "unknown": True}

    if provider == "echo":
        # ★ 见上面第 2 档：不拦。拦了会报错原因。
        return {"ok": True, "need_yuan": "0", "balance_yuan": "0",
                "uses_own_key": False, "provider": "echo", "unknown": False}
    if need <= 0:
        # 单价为 0 = 自带 Key，不走积分
        return {"ok": True, "need_yuan": "0", "balance_yuan": "0",
                "uses_own_key": True, "provider": provider, "unknown": False}

    try:
        acct = billing.ensure_account(org_id, teacher_id)
        balance = Decimal(str(credits_to_yuan(acct.balance, org=org)))
    except Exception:  # noqa: BLE001
        logger.exception("批量预检读余额失败 org=%s", org_id)
        return {"ok": True, "need_yuan": f"{need:.4f}", "balance_yuan": "0",
                "uses_own_key": False, "provider": provider, "unknown": True}

    return {
        "ok": balance >= need,
        "need_yuan": f"{need:.4f}",
        "balance_yuan": f"{balance:.4f}",
        "uses_own_key": False,
        "provider": provider,
        "unknown": False,
    }


def run_bulk_ai(
    *,
    org_id: int,
    user,
    batch_id: int,
    item_ids: list[int],
    actions: list[str],
    use_web: bool = False,
) -> dict[str, Any]:
    """执行批量 AI。返回 `{precheck, results, summary}`。

    `results[i] = {item_id, seq, action, ok, code, detail}`
    —— **逐题逐动作**，前端直接渲染，不需要再猜。
    """
    from apps.ingest import ai_assist, ai_rewrite
    from apps.ingest.models import IngestBatch, IngestItem

    unknown = [a for a in actions if a not in ACTIONS]
    if unknown:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail=f"不支持的动作：{unknown}，可选 {list(ACTIONS)}")
    if not item_ids:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="未选择题目（批量操作用户必须显式勾选）")

    batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
    if batch is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="批次不存在")

    items = list(
        IngestItem.objects.for_org(org_id)
        .filter(batch=batch, id__in=item_ids)
        .order_by("seq"))
    if not items:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="这些题不在该批次里")

    pre = precheck_balance(
        org_id=org_id, teacher_id=user.id,
        actions=actions, item_count=len(items) * len(actions))
    if not pre["ok"]:
        # ★ 整批拒绝，**一道请求都不发**。跑一半停一半比不动更糟：
        #   老师无法判断剩下的一半是不需要做还是没做成。
        raise ZfError(
            ErrorCode.AI_CREDIT_INSUFFICIENT,
            detail=(f"余额不足：本批预计需 {pre['need_yuan']} 元，"
                    f"当前 {pre['balance_yuan']} 元。"
                    "请先充值或减少勾选的题目数量。"),
            extra={"precheck": pre},
        )

    results: list[dict[str, Any]] = []
    stopped: str | None = None

    for item in items:
        raw = dict(item.raw_segment or {})
        for action in actions:
            if stopped:
                results.append({
                    "item_id": item.id, "seq": item.seq, "action": action,
                    "ok": False, "code": "AI_CREDIT_INSUFFICIENT",
                    "detail": "余额已耗尽，剩余题目未处理",
                })
                continue
            try:
                ok, code, detail = _run_one(
                    action=action, org_id=org_id, user=user, item=item,
                    raw=raw, use_web=use_web,
                    ai_assist=ai_assist, ai_rewrite=ai_rewrite,
                )
            except Exception as exc:  # noqa: BLE001
                # ★ 用 `zf_code`（ZfError 自己的字段）而不是 `code`：
                #   `APIException.code` 在某些包装路径上会被改写，
                #   而余额这类错误必须准确识别 —— 认错的后果是继续跑、
                #   一路 43 次失败，真因埋在最后一条里。
                code_of = str(getattr(exc, "zf_code", "")
                              or getattr(exc, "code", ""))
                if code_of == ErrorCode.AI_CREDIT_INSUFFICIENT:
                    stopped = "AI_CREDIT_INSUFFICIENT"
                    results.append({
                        "item_id": item.id, "seq": item.seq, "action": action,
                        "ok": False, "code": "AI_CREDIT_INSUFFICIENT",
                        "detail": "余额已耗尽，剩余题目未处理",
                    })
                    continue
                logger.exception("批量 AI 失败 item=%s action=%s",
                                 item.id, action)
                results.append({
                    "item_id": item.id, "seq": item.seq, "action": action,
                    "ok": False, "code": "AI_UNAVAILABLE",
                    "detail": f"{type(exc).__name__}: {exc}"[:200],
                })
                continue
            results.append({
                "item_id": item.id, "seq": item.seq, "action": action,
                "ok": ok, "code": code, "detail": detail,
            })

        # 单题的动作结果写回 raw_segment（**同一份数据**，不另开表）
        item.raw_segment = raw
        item.save(update_fields=["raw_segment"])

    summary: dict[str, int] = {}
    for r in results:
        key = r["action"] + ("_ok" if r["ok"] else "_fail")
        summary[key] = summary.get(key, 0) + 1
    return {
        "precheck": pre,
        "results": results,
        "summary": summary,
        "stopped": stopped or "",
    }


def _run_one(
    *, action: str, org_id: int, user, item, raw: dict[str, Any],
    use_web: bool,
    ai_assist, ai_rewrite,
) -> tuple[bool, str, str]:
    """跑一个动作，返回 `(ok, code, detail)`。

    ★ 全部**复用单题实现**：这里只做参数搬运与结果归一。
      任何「为了批量再写一遍」的判据都会与单题分叉，而分叉的表现是
      「单题能过、批量过不了」或反过来的静默不一致。
    """
    if action in ("answer", "node", "difficulty"):
        fn: Callable = {
            "answer": ai_assist._suggest_answer,
            "node": ai_assist._suggest_node,
            "difficulty": ai_assist._suggest_difficulty,
        }[action]
        kwargs: dict[str, Any] = {
            "org_id": org_id, "teacher_id": user.id, "item": raw}
        if action == "node":
            # ★ 第七轮：候选知识点按批次所属科目筛，与单题后台任务同源。
            # ★ 2026-11-15：改读 `scope_course_ids`（多选）。读 `course_id`
            #   时，选了多门的批次该列是 NULL，候选悄悄退回全校 ——
            #   表现是「单题推荐按范围、批量推荐不按」，界面上看不出区别。
            kwargs["course_ids"] = item.batch.scope_course_ids
        ok, code, detail = fn(**kwargs)
        return ok, code or "", detail

    if action == "stem_style":
        # ★ course_id 必须带：风格样本按「同学科真题」筛，不带就退化成
        #   全校范围的样本（或 GENERAL 通用风格）—— 那和单题入口的结果不一致。
        from apps.ingest.pipeline import _course_id_of_item

        res = ai_rewrite.polish_stem(
            org_id=org_id, teacher_id=user.id, item=item,
            course_id=_course_id_of_item(item))
        if res.get("after"):
            _stash(raw, "stem_style", res)
        return bool(res.get("ok")), str(res.get("code") or ""), str(
            res.get("detail") or "")

    res = ai_rewrite.optimize_explanation(
        org_id=org_id, teacher_id=user.id, item=item, use_web=use_web)
    if res.get("after"):
        _stash(raw, "explanation", res)
    return bool(res.get("ok")), str(res.get("code") or ""), str(
        res.get("detail") or "")


def _stash(raw: dict[str, Any], key: str, res: dict[str, Any]) -> None:
    """把建议存进 `raw_segment.ai_suggestions`，等老师逐题采纳。

    ★ 存的是**建议**，不是结果：`stem_text` / `explanation` 一个字都不动。
    """
    sug = dict(raw.get("ai_suggestions") or {})
    sug[key] = {
        "before": res.get("before") or "",
        "after": res.get("after") or "",
        "source_ref": res.get("source_ref") or {},
        "blocked": res.get("code") or "",
    }
    raw["ai_suggestions"] = sug
