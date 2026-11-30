"""验收：批量 AI（B 组）——「勾了的才动、钱不够就一道都不发」。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_bulk_ai.py

★★ 修的是什么：

  批量 AI 原来只能由前端**循环调用单题接口**凑出来。那条路有三种
  不报错的错：

    ① **余额在半路耗尽**：前 6 题扣了钱、后 4 题各失败一次，界面报
       「成功 6 失败 4」，老师会以为后 4 道是题目有问题；
    ② **只有一个总数**：说不出「第 12 题为什么没成」，老师只能逐题重试；
    ③ **范围含糊**：`item_ids` 一旦缺省成「全部」，勾 5 道会改 43 道。

  所以这里固定的判据全是**结构性与行为性**的：谁被处理、处理了几个、
  没做成时到底发生了什么、以及钱不够时到底发没发请求。

判据：
  B01 `item_ids` 必填，空列表也不许（不许把留空当「全部」）
  B02 动作走白名单，未知动作 400；前后端白名单必须逐字一致
  B03 跨批次的题 → 404，不许「把别的批次的题也改了」
  B04 预检三档口径分得开：自带 Key（不扣积分）/ echo（未接通）/ 平台计价
  B05 余额不足 → 402 整批拒绝，且**一条 AI 调用日志都没产生**
  B06 只处理 `item_ids` 里的题（勾 3 道就只动 3 道）
  B07 结果条数 = 题数 × 动作数；每条都有 item_id/seq/action/ok/code
  B08 中途余额耗尽 → 立即停，剩余项记 `AI_CREDIT_INSUFFICIENT`，不再重试
  B09 同一动作传两遍 → 去重（否则扣两次积分、后一次覆盖前一次）
  B10 视图已注册，且动作去重发生在视图层
  B11 前端提交的是**勾选项**（不是当前筛选、不是全部）
  B12 前端能把「余额不足 / 未接通」说成人话（码已登记）
"""

from __future__ import annotations

import os
import re
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from unittest.mock import patch  # noqa: E402

from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ai.models import AICallLog  # noqa: E402
from apps.common.exceptions import ErrorCode, ZfError  # noqa: E402
from apps.ingest import bulk  # noqa: E402
from apps.ingest.models import (  # noqa: E402
    IngestBatch,
    IngestBatchStatus,
    IngestItem,
    IngestItemStatus,
)
from apps.ingest.serializers import IngestBulkAISerializer  # noqa: E402

PASSED = 0
FAILS: list[str] = []

WEB = ROOT / "web" / "src"
API_TS = WEB / "api" / "ingest.ts"
VIEW_VUE = WEB / "views" / "ImportView.vue"
WARN_TS = WEB / "constants" / "ingestWarnings.ts"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def msg_of(resp) -> str:
    return str(getattr(resp, "data", "") or "")[:300]


def make_batch(org_id: int, user, n: int) -> tuple[IngestBatch, list[IngestItem]]:
    batch = IngestBatch.objects.create(
        org_id=org_id, created_by=user, source_type="PDF",
        purpose="BANK", status=IngestBatchStatus.REVIEWING,
        detected_count=n,
    )
    items = [
        IngestItem.objects.create(
            org_id=org_id, batch=batch, seq=i,
            raw_segment={
                "kind": "single", "qtype": "SINGLE_CHOICE",
                "stem_text": f"第 {i} 题的题干",
                "options": [
                    {"label": "A", "content_text": "甲"},
                    {"label": "B", "content_text": "乙"},
                    {"label": "C", "content_text": "丙"},
                    {"label": "D", "content_text": "丁"},
                ],
                "answer": {"value": "A"},
                "answer_raw": "A",
            },
            status=IngestItemStatus.PENDING,
        )
        for i in range(1, n + 1)
    ]
    return batch, items


def main() -> int:  # noqa: C901
    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    org_id = getattr(admin, "org_id", None) or 1
    client = APIClient()
    client.force_authenticate(user=admin)

    print("\n【B01 · item_ids 必填，留空 ≠ 全部】")
    s = IngestBulkAISerializer(data={"actions": ["answer"]})
    check("缺 item_ids 直接不通过", not s.is_valid(), str(s.errors))
    s2 = IngestBulkAISerializer(data={"item_ids": [], "actions": ["answer"]})
    check("空列表也不通过（min_length=1）", not s2.is_valid(), str(s2.errors))
    s3 = IngestBulkAISerializer(
        data={"item_ids": [1], "actions": ["answer"]})
    check("正常请求通过", s3.is_valid(), str(s3.errors))
    check("use_web 缺省为 False（联网默认关）",
          s3.is_valid() and s3.validated_data.get("use_web") is False,
          str(getattr(s3, "validated_data", {})))

    print("\n【B02 · 动作白名单，前后端逐字一致】")
    s4 = IngestBulkAISerializer(
        data={"item_ids": [1], "actions": ["rewrite_everything"]})
    check("未知动作不通过", not s4.is_valid(), str(s4.errors))
    ts = API_TS.read_text(encoding="utf-8")
    m = re.search(r"export type BulkAction =([\s\S]*?)\n\n", ts)
    front = set(re.findall(r"'([a-z_]+)'", m.group(1))) if m else set()
    check("前端 BulkAction 联合类型抓到了", bool(front), str(front))
    check("前后端动作集合一致",
          front == set(bulk.ACTIONS),
          f"前端={sorted(front)} 后端={sorted(bulk.ACTIONS)}")

    print("\n【B04 · 预检三档口径】")
    pre = bulk.precheck_balance(
        org_id=org_id, teacher_id=admin.id,
        actions=["answer", "explanation"], item_count=4)
    check("预检返回 provider（用于区分「没钱」与「没接通」）",
          "provider" in pre, str(pre))
    if pre.get("provider") == "echo":
        check("echo 路由不按余额拦（否则报错原因会指向充值）",
              pre["ok"] is True, str(pre))
    elif pre.get("uses_own_key"):
        check("自带 Key → 不计积分，估价为 0",
              Decimal(pre["need_yuan"]) == 0, str(pre))
    else:
        check("平台计价 → 给出「需要多少 / 有多少」",
              float(pre["need_yuan"]) > 0 and "balance_yuan" in pre, str(pre))

    try:
        with transaction.atomic():
            batch, items = make_batch(org_id, admin, 5)
            other, other_items = make_batch(org_id, admin, 2)

            print("\n【B03 · 跨批次的题 → 404】")
            try:
                bulk.run_bulk_ai(
                    org_id=org_id, user=admin, batch_id=batch.id,
                    item_ids=[other_items[0].id], actions=["answer"])
                check("跨批次被拒绝", False, "没有抛异常")
            except ZfError as exc:
                check("跨批次被拒绝", exc.zf_code == ErrorCode.COMMON_NOT_FOUND,
                      exc.zf_code)

            print("\n【B06 · 只处理勾选的题】")
            picked = [items[0].id, items[2].id, items[4].id]
            with patch.object(bulk, "_run_one",
                              return_value=(True, "", "")) as spy:
                res = bulk.run_bulk_ai(
                    org_id=org_id, user=admin, batch_id=batch.id,
                    item_ids=picked, actions=["answer"])
            touched = {c["item_id"] for c in res["results"]}
            check("只动了勾选的 3 道", touched == set(picked), str(touched))
            check("没动另外 2 道",
                  touched.isdisjoint({it.id for it in items} - set(picked)),
                  str(touched))
            check("逐题调用次数 = 3", spy.call_count == 3, str(spy.call_count))

            print("\n【B07 · 结果逐题逐动作，四桶互斥】")
            check("条数 = 题数 × 动作数", len(res["results"]) == 3,
                  str(len(res["results"])))
            keys = {"item_id", "seq", "action", "ok", "code", "detail"}
            check("每条都带 item_id/seq/action/ok/code/detail",
                  all(keys.issubset(c) for c in res["results"]),
                  str(res["results"][:1]))
            done = sum(v for k, v in res["summary"].items() if k.endswith("_ok"))
            fail = sum(v for k, v in res["summary"].items()
                       if k.endswith("_fail"))
            check("summary 的 ok+fail = 结果条数",
                  done + fail == len(res["results"]),
                  f"ok={done} fail={fail}")

            print("\n【B08 · 中途余额耗尽 → 立即停】")
            calls: list[int] = []

            def _boom(**_kw):
                calls.append(1)
                raise ZfError(ErrorCode.AI_CREDIT_INSUFFICIENT,
                              detail="余额已耗尽")

            with patch.object(bulk, "_run_one", side_effect=_boom):
                res2 = bulk.run_bulk_ai(
                    org_id=org_id, user=admin, batch_id=batch.id,
                    item_ids=[items[0].id, items[1].id], actions=["answer"])
            check("只尝试了 1 次（不继续烧其它题）",
                  len(calls) == 1, str(len(calls)))
            check("stopped 非空", bool(res2["stopped"]), str(res2["stopped"]))
            codes = [c["code"] for c in res2["results"]]
            check("全部记 AI_CREDIT_INSUFFICIENT",
                  codes == ["AI_CREDIT_INSUFFICIENT"] * 2, str(codes))

            print("\n【B05 · 余额不足 → 402 且一条调用都不发】")
            before = AICallLog.objects.count()
            with patch.object(bulk, "precheck_balance",
                              return_value={
                                  "ok": False, "need_yuan": "3.6000",
                                  "balance_yuan": "0.0000",
                                  "uses_own_key": False, "provider": "openai_compat",
                                  "unknown": False}):
                try:
                    bulk.run_bulk_ai(
                        org_id=org_id, user=admin, batch_id=batch.id,
                        item_ids=[it.id for it in items], actions=["answer"])
                    check("抛出 402", False, "没有抛异常")
                except ZfError as exc:
                    check("抛出 402",
                          exc.http_status == 402
                          and exc.zf_code == ErrorCode.AI_CREDIT_INSUFFICIENT,
                          f"{exc.http_status} {exc.zf_code}")
                    check("detail 里有「需多少 / 有多少」",
                          "3.6000" in str(exc.detail)
                          and "0.0000" in str(exc.detail),
                          str(exc.detail))
                    check("extra 带 precheck（前端要照原样显示金额）",
                          "precheck" in (exc.extra or {}),
                          str(exc.extra))
            check("一条 AI 调用日志都没产生",
                  AICallLog.objects.count() == before,
                  f"{before} → {AICallLog.objects.count()}")

            print("\n【B09 / B10 · 路由已注册，动作去重】")
            # ★ 路由是以 `include("apps.ingest.urls")` 直接挂的（没有 namespace），
            #   所以按名字反查不到 —— 这里按 path 断言，同时确认那条 path
            #   确实指向本端点（防「路由存在但指向别处」）。
            from apps.ingest.urls import urlpatterns as ingest_urls

            hit = [u for u in ingest_urls
                   if getattr(u, "name", "") == "batch-items-ai-bulk"]
            check("路由已注册且只有一条",
                  len(hit) == 1, str([getattr(u, "name", "") for u in ingest_urls]))
            check("路由指向 items/ai/bulk/",
                  bool(hit) and "items/ai/bulk/" in str(hit[0].pattern),
                  str(hit[0].pattern) if hit else "")
            path = f"/api/v1/ingest/batches/{batch.id}/items/ai/bulk/"
            with patch.object(bulk, "run_bulk_ai",
                              return_value={"precheck": {}, "results": [],
                                            "summary": {}, "stopped": ""}
                              ) as spy2:
                r = client.post(
                    path,
                    {"item_ids": [items[0].id],
                     "actions": ["answer", "answer", "answer"]},
                    format="json")
                check("视图接受请求", r.status_code in (200, 201),
                      f"{r.status_code} {msg_of(r)}")
                sent = spy2.call_args.kwargs.get("actions") if spy2.called else None
                check("视图把重复动作去重成 1 个",
                      sent == ["answer"], str(sent))
            r2 = client.post(path,
                             {"item_ids": [], "actions": ["answer"]},
                             format="json")
            check("视图层空 item_ids → 400（不是「全部」）",
                  r2.status_code == 400, f"{r2.status_code} {msg_of(r2)}")

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check("脚本自身没有异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【B11 / B12 · 前端吃勾选项、且能把失败说成人话】")
    vue = VIEW_VUE.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", vue, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    body = code[code.find("async function runBulkAI("):][:1200]
    check("runBulkAI 取的是 checkedItems",
          "const targets = checkedItems.value" in body, body[:200])
    check("提交的是勾选项的 id",
          "itemIds: targets.map((x) => x.id)" in body, body[:300])
    check("没把 visibleItems / items 直接当范围",
          "itemIds: visibleItems" not in code
          and "itemIds: items.value" not in code)
    warn = WARN_TS.read_text(encoding="utf-8")
    for code_name in ("AI_CREDIT_INSUFFICIENT", "AI_UNAVAILABLE",
                      "AI_REWRITE_NUMBER_CHANGED"):
        check(f"前端登记了 {code_name} 的人话", code_name in warn)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  · {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
