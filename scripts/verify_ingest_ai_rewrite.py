"""验收：AI 改写 / 解析优化（A1 · A3 · A4）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_ai_rewrite.py

★★ 修的是什么（三条都「看起来正常」）：

  ① **A1**：`apply_batch` 把 `generate_explanation()` 的失败当成功计数 ——
     界面写「AI 补解析 43 道」，库里 `explanation_text` 一片空。
     根因是它**不抛异常**，只在返回值里写 `status != SUCCESS`。
     修法是把失败按**处置方式**分四档，而不是压成一句「AI 未给出解析」。
  ② **A1 第二层**：`DEFAULT_ROUTES` 全是 `echo`，而 `creds.resolve()` 拿
     `provider="echo"` 去匹配 → 永远匹配不到老师配的 Key。系统设置里
     「连接正常」，导入页 AI 一项都不写入。
  ③ **A3/A4**：改写与解析优化会**直接覆盖** `stem_text` / `explanation`。
     那是命题规范的 ground truth，改错了在界面上看不出来。

判据：
  A01 解析失败分四档，且四档互不相同（压成一档 = 退化）
  A02 机构配了 Key 时路由不再指向 echo（否则等于没接通）
  A03 保护性判据：改数字 / 改符号 / 太长 拦下；补字放行
  A04 没有真题样本 → `style_source=GENERAL`（不许冒充「真题风格」）
  A05 采纳是**唯一**写入口：被拦时正文一个字都不改
  A06 联网没接通 → 显式失败，不假装查过
  A07 前端：建议态保留原文、GENERAL 必须标注、联网默认关
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ingest import ai_rewrite, pipeline  # noqa: E402
from apps.ingest.models import (  # noqa: E402
    IngestBatch,
    IngestBatchStatus,
    IngestItem,
    IngestItemStatus,
)

PASSED = 0
FAILS: list[str] = []

WEB = ROOT / "web" / "src"
VIEW_VUE = WEB / "views" / "ImportView.vue"
API_TS = WEB / "api" / "ingest.ts"
WARN_TS = WEB / "constants" / "ingestWarnings.ts"
SUBQ_VUE = WEB / "components" / "ingest" / "SubQuestionList.vue"
DETAIL_VUE = WEB / "components" / "QuestionDetailDrawer.vue"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def skip(name: str, why: str) -> None:
    """前提不具备时**显式记一条 skip 并写原因**（不许 check(True) 顶替）。"""
    print(f"  SKIP  {name} —— {why}")


def main() -> int:  # noqa: C901
    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    org_id = getattr(admin, "org_id", None) or 1

    print("\n【A01 · 解析失败分四档】")
    cases = [
        ("SCHEMA_INVALID", {"error": "缺少字段 explanation"},
         "AI_EXPLAIN_BAD_PAYLOAD", "结构不合 schema"),
        ("FAILED", {"reject_reason": "KB_EMPTY", "error": "空召回"},
         "AI_EXPLAIN_NO_KB", "知识库空 → 该去挂知识点"),
        ("FAILED", {"reject_reason": "KB_INSUFFICIENT"},
         "AI_EXPLAIN_NO_KB", "依据不足"),
        ("SKIPPED", {"error": "该题已有解析"},
         "AI_EXPLAIN_SKIPPED", "已有解析"),
        ("TIMEOUT", {"error": "超时"},
         "AI_EXPLAIN_UNAVAILABLE", "限流/超时/凭据"),
        ("FAILED", {"error": "余额不足"},
         "AI_EXPLAIN_UNAVAILABLE", "余额"),
    ]
    got = []
    for status, res, want, why in cases:
        code, _detail = pipeline._explain_failure(status, res)  # noqa: SLF001
        got.append(code)
        check(f"{status}+{why} → {want}", code == want, code)
    check("四档码互不相同（压成一档就退化了）",
          len(set(got)) == 4, str(sorted(set(got))))

    print("\n【A02 · 有 Key 的机构不许再路由到 echo】")
    from apps.billing.models import ApiCredential

    has_key = ApiCredential.objects.filter(
        org_id=org_id, status="ACTIVE", user__isnull=True).exists()
    if not has_key:
        skip("路由不再指向 echo", "本机构没有机构级 ACTIVE 凭据，无法验证")
    else:
        from apps.org.models import Org
        from apps.ai.routing import routes_for

        org = Org.objects.filter(pk=org_id).first()
        for task in ("polish_stem_style", "optimize_explanation"):
            routes = routes_for(task, org=org)
            check(f"{task} 不再全是 echo",
                  bool(routes) and routes[0].provider != "echo",
                  f"{[(r.provider, r.model) for r in routes]}")

    print("\n【A03 · 保护性判据】")
    base = "45 钢的含碳量约为 0.45%，淬火温度 840 ℃。"
    check("改数字 → 拦（45 变 46）",
          ai_rewrite.check_rewrite(base, base.replace("45", "46"))
          == ai_rewrite.CODE_NUMBER_CHANGED,
          str(ai_rewrite.check_rewrite(base, base.replace("45", "46"))))
    check("改符号 → 拦（σ 变 τ）",
          ai_rewrite.check_rewrite("应力 σ 与应变成正比", "应力 τ 与应变成正比")
          == ai_rewrite.CODE_SYMBOL_CHANGED,
          str(ai_rewrite.check_rewrite("应力 σ 与应变成正比", "应力 τ 与应变成正比")))
    long_text = base + "（补充：该材料属于中碳钢，常用于制造轴类零件。）" * 4
    check("字数增长过多 → 拦",
          ai_rewrite.check_rewrite(base, long_text) == ai_rewrite.CODE_TOO_LONG,
          str(ai_rewrite.check_rewrite(base, long_text)))
    check("只补虚词/标点 → 放行",
          ai_rewrite.check_rewrite(base, "45 钢的含碳量约为 0.45%，其淬火温度 840 ℃。")
          is None,
          str(ai_rewrite.check_rewrite(
              base, "45 钢的含碳量约为 0.45%，其淬火温度 840 ℃。")))
    check("空文本 → 拦",
          ai_rewrite.check_rewrite(base, "   ") == ai_rewrite.CODE_EMPTY,
          str(ai_rewrite.check_rewrite(base, "   ")))

    try:
        with transaction.atomic():
            batch = IngestBatch.objects.create(
                org_id=org_id, created_by=admin, source_type="PDF",
                purpose="BANK", status=IngestBatchStatus.REVIEWING,
                detected_count=1)
            item = IngestItem.objects.create(
                org_id=org_id, batch=batch, seq=1,
                raw_segment={
                    "kind": "single", "qtype": "SINGLE_CHOICE",
                    "stem_text": base,
                    "options": [
                        {"label": "A", "content_text": "甲"},
                        {"label": "B", "content_text": "乙"},
                        {"label": "C", "content_text": "丙"},
                        {"label": "D", "content_text": "丁"},
                    ],
                    "answer": {"value": "A"},
                    "explanation": "",
                },
                status=IngestItemStatus.PENDING)

            print("\n【A04 · 没有真题样本时必须标 GENERAL】")
            samples, kind = ai_rewrite.style_samples(
                org_id=org_id, course_id=None, qtype="SINGLE_CHOICE",
                node_id=None)
            if samples:
                check("有真题样本时标 EXAM", kind == "EXAM", kind)
            else:
                check("没样本时标 GENERAL（不冒充真题风格）",
                      kind == "GENERAL", kind)

            fake = {"ok": True, "text": base.replace("约为", "大约是"),
                    "call_log_id": None, "model": "fake-model"}
            with patch.object(ai_rewrite, "_call", return_value=fake):
                res = ai_rewrite.polish_stem(
                    org_id=org_id, teacher_id=admin.id, item=item)
            check("polish_stem 返回 source_ref.style_source",
                  res.get("source_ref", {}).get("style_source") in ("EXAM", "GENERAL"),
                  str(res.get("source_ref")))
            check("GENERAL 时 sample_count 为 0",
                  res["source_ref"]["style_source"] == "EXAM"
                  or res["source_ref"].get("sample_count") == 0,
                  str(res["source_ref"]))
            check("改写结果不带写库副作用（stem_text 未变）",
                  (IngestItem.objects.get(pk=item.pk)
                   .raw_segment["stem_text"]) == base, "被改了")

            print("\n【A06 · 联网没接通要显式失败】")
            r_web = ai_rewrite.optimize_explanation(
                org_id=org_id, teacher_id=admin.id, item=item, use_web=True)
            check("use_web=True → AI_EXPLAIN_WEB_UNAVAILABLE",
                  r_web.get("code") == ai_rewrite.CODE_WEB_UNAVAILABLE,
                  str(r_web))
            check("不返回任何「像是查过网」的正文",
                  not r_web.get("after"), str(r_web.get("after"))[:80])

            print("\n【A05 · 采纳是唯一写入口，被拦时一字不改】")
            bad = ai_rewrite.apply_suggestion(
                item=item, kind="stem", text=base.replace("45", "46"),
                user=admin, source_ref={})
            check("改数字的建议 → 拒绝", bad["ok"] is False, str(bad))
            check("拒绝码是 AI_REWRITE_NUMBER_CHANGED",
                  bad.get("code") == ai_rewrite.CODE_NUMBER_CHANGED, str(bad))
            item.refresh_from_db()
            check("正文**一个字都没改**",
                  item.raw_segment["stem_text"] == base,
                  item.raw_segment["stem_text"][:60])

            good = ai_rewrite.apply_suggestion(
                item=item, kind="stem",
                text="45 钢的含碳量约为 0.45%，其淬火温度为 840 ℃。",
                user=admin, source_ref={"style_source": "GENERAL"})
            check("合规建议 → 采纳成功", good["ok"] is True, str(good)[:200])
            item.refresh_from_db()
            check("采纳后 stem_text 更新",
                  "其淬火温度" in item.raw_segment["stem_text"],
                  item.raw_segment["stem_text"][:60])
            check("采纳后状态标 EDITED（不许被重框静默覆盖）",
                  item.status == IngestItemStatus.EDITED, item.status)
            check("ai_applied 存了改写前原文（可追溯）",
                  item.raw_segment.get("ai_applied", {})
                  .get("stem", {}).get("before") == base,
                  str(item.raw_segment.get("ai_applied"))[:120])

            unknown = ai_rewrite.apply_suggestion(
                item=item, kind="options", text="A", user=admin)
            check("未知字段 → 拒绝", unknown["ok"] is False, str(unknown))

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check("脚本自身没有异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【A08 · 答案建议（A1）：一次请求 / 不写库 / 不覆盖】")

    def fake_explain(**_kw: object) -> dict:
        """SUCCESS 且无 blocked_reason 的正常返回（答案 + 解析一起给）。"""
        return {
            "status": "SUCCESS",
            "answer": "A",
            "explanation": "由含碳量可判断，故选 A。",
            "confidence": 0.92,
            "kb_entry_ids": [11],
            "kb_titles": ["45 钢含碳量"],
            "model": "fake-model",
            "call_log_id": None,
            "grounded": True,
        }

    def make_item(seg: dict) -> IngestItem:
        b = IngestBatch.objects.create(
            org_id=org_id, created_by=admin, source_type="PDF",
            purpose="BANK", status=IngestBatchStatus.REVIEWING,
            detected_count=1)
        return IngestItem.objects.create(
            org_id=org_id, batch=b, seq=1, raw_segment=seg,
            status=IngestItemStatus.PENDING)

    base_seg = {
        "kind": "single", "qtype": "SINGLE_CHOICE",
        "stem_text": base,
        "options": [
            {"label": "A", "content_text": "甲"},
            {"label": "B", "content_text": "乙"},
            {"label": "C", "content_text": "丙"},
            {"label": "D", "content_text": "丁"},
        ],
        "answer": {"value": "A"},
        "explanation": "",
    }

    try:
        with transaction.atomic():
            # ── ① 都空：一次请求给两份建议，且**一字不写库** ──
            empty_seg = dict(
                base_seg, answer={}, explanation="",
                node_id=12, node_name="45 钢含碳量")
            it = make_item(empty_seg)
            with patch("apps.questionbank.explain_service.explain_text",
                       side_effect=fake_explain) as mocked:
                r = ai_rewrite.suggest_answer(
                    org_id=org_id, teacher_id=admin.id, item=it)
            check("一次请求同时给出答案与解析建议",
                  r["ok"] is True
                  and bool(r["answer"]["after"])
                  and bool(r["explanation"]["after"]), str(r)[:200])
            check("模型只被调用一次（不为答案再发一次）",
                  mocked.call_count == 1, str(mocked.call_count))
            check("调用带 want_answer=True",
                  mocked.call_args.kwargs.get("want_answer") is True,
                  str(mocked.call_args.kwargs)[:160])
            it.refresh_from_db()
            check("建议阶段不写库（raw_segment 未变）",
                  it.raw_segment == empty_seg, str(it.raw_segment)[:160])
            check("依据来源标到知识点级（NODE）",
                  r["source_ref"]["kb_scope"] == "NODE",
                  str(r["source_ref"]))
            check("置信度正常时不标低置信",
                  r["answer"]["low_confidence"] is False,
                  str(r["answer"]))

            # ★ 真实缺陷（2026-11-03）：kb_scope 原按「挂没挂知识点」算，
            #   挂了知识点但一条知识库都没召回时会写 NODE，界面却说
            #   「依据：该知识点的知识库条目 0 条」= 看着像有依据。
            def no_kb(**_kw: object) -> dict:
                d = fake_explain()
                d["kb_entry_ids"] = []
                d["kb_titles"] = []
                return d

            it_no_kb = make_item(dict(
                base_seg, answer={}, explanation="",
                node_id=12, node_name="45 钢含碳量"))
            with patch("apps.questionbank.explain_service.explain_text",
                       side_effect=no_kb):
                r_no_kb = ai_rewrite.suggest_answer(
                    org_id=org_id, teacher_id=admin.id, item=it_no_kb)
            check("挂了知识点但 0 条知识库 → NONE（不许冒充有依据）",
                  r_no_kb["source_ref"]["kb_scope"] == "NONE",
                  str(r_no_kb["source_ref"]))
            check("NONE 时 kb_entry_ids 也确实为空（前后一致）",
                  not r_no_kb["source_ref"]["kb_entry_ids"],
                  str(r_no_kb["source_ref"]["kb_entry_ids"]))

            # 没挂知识点却召回到课程级条目 → COURSE（界面有对应文案）
            it_course = make_item(dict(base_seg, answer={}, explanation=""))
            with patch("apps.questionbank.explain_service.explain_text",
                       side_effect=fake_explain):
                r_course = ai_rewrite.suggest_answer(
                    org_id=org_id, teacher_id=admin.id, item=it_course)
            check("无知识点但有条目 → COURSE（不是 NONE）",
                  r_course["source_ref"]["kb_scope"] == "COURSE",
                  str(r_course["source_ref"]))

            # ── ② 已有答案：只给解析，答案一个字不许覆盖 ──
            it2 = make_item(dict(base_seg))
            with patch("apps.questionbank.explain_service.explain_text",
                       side_effect=fake_explain):
                r2 = ai_rewrite.suggest_answer(
                    org_id=org_id, teacher_id=admin.id, item=it2)
            check("已有答案 → after 为空且写明「未覆盖」",
                  r2["answer"]["after"] == ""
                  and "未覆盖" in r2["answer"]["blocked"],
                  str(r2["answer"]))
            check("已有答案时解析建议照给（不是整条失败）",
                  r2["ok"] is True and bool(r2["explanation"]["after"]),
                  str(r2)[:200])
            it2.refresh_from_db()
            check("已有答案未被改动",
                  it2.raw_segment["answer"] == {"value": "A"},
                  str(it2.raw_segment.get("answer")))

            # ── ③ 两样都有 → 专属码，不复用「已有解析」那条 ──
            it3 = make_item(dict(base_seg, explanation="略"))
            with patch("apps.questionbank.explain_service.explain_text",
                       side_effect=fake_explain):
                r3 = ai_rewrite.suggest_answer(
                    org_id=org_id, teacher_id=admin.id, item=it3)
            check("两样都有 → AI_ANSWER_EXPLAIN_EXIST",
                  r3["code"] == ai_rewrite.CODE_BOTH_EXIST, str(r3["code"]))
            check("不复用 AI_EXPLAIN_SKIPPED（文案只提解析会误导）",
                  r3["code"] != ai_rewrite.CODE_EXPLAIN_SKIPPED,
                  str(r3["code"]))

            # ── ④ 答案与解析自相矛盾 → 两条都不给 ──
            def conflict(**_kw: object) -> dict:
                d = fake_explain()
                d["blocked_reason"] = "ANSWER_CONFLICT"
                d["answer_conflict"] = "答案说 A、解析说选 B"
                return d

            it4 = make_item(dict(base_seg, answer={}, explanation=""))
            with patch("apps.questionbank.explain_service.explain_text",
                       side_effect=conflict):
                r4 = ai_rewrite.suggest_answer(
                    org_id=org_id, teacher_id=admin.id, item=it4)
            check("矛盾 → 整条不可用且两份建议都为空",
                  r4["ok"] is False
                  and r4["answer"] is None and r4["explanation"] is None,
                  str(r4)[:200])

            # ── ⑤ 低置信要显式标出来 ──
            def low_conf(**_kw: object) -> dict:
                d = fake_explain()
                d["confidence"] = 0.51
                return d

            it5 = make_item(dict(base_seg, answer={}, explanation=""))
            with patch("apps.questionbank.explain_service.explain_text",
                       side_effect=low_conf):
                r5 = ai_rewrite.suggest_answer(
                    org_id=org_id, teacher_id=admin.id, item=it5)
            check("低置信 → low_confidence=True（界面会提示逐字核对）",
                  r5["answer"]["low_confidence"] is True
                  and r5["explanation"]["low_confidence"] is True,
                  str(r5["answer"]))

            # ── ⑥ 采纳 answer：已有答案拒绝；空答案才写 ──
            it6 = make_item(dict(base_seg))
            blocked = ai_rewrite.apply_suggestion(
                item=it6, kind="answer", text="B", user=admin)
            check("采纳时已有答案 → AI_ANSWER_EXISTS",
                  blocked["ok"] is False
                  and blocked["code"] == ai_rewrite.CODE_ANSWER_EXISTS,
                  str(blocked))
            it6.refresh_from_db()
            check("被拒后答案仍是一字未改",
                  it6.raw_segment["answer"] == {"value": "A"},
                  str(it6.raw_segment.get("answer")))

            it7 = make_item(dict(base_seg, answer={}, explanation=""))
            good_a = ai_rewrite.apply_suggestion(
                item=it7, kind="answer", text="C", user=admin,
                source_ref={"model": "fake-model"})
            check("空答案 + 合法字母 → 采纳成功",
                  good_a["ok"] is True, str(good_a)[:200])
            it7.refresh_from_db()
            check("采纳后 answer / answer_raw / answer_source 三处一致",
                  it7.raw_segment["answer"] == {"value": "C"}
                  and it7.raw_segment["answer_raw"] == "C"
                  and it7.raw_segment["answer_source"] == "AI",
                  str(it7.raw_segment)[:200])
            check("采纳后状态标 EDITED",
                  it7.status == IngestItemStatus.EDITED, it7.status)
            check("ai_applied 存了答案采纳前的原文（空串）",
                  it7.raw_segment["ai_applied"]["answer"]["before"] == "",
                  str(it7.raw_segment["ai_applied"])[:160])

            bad_a = ai_rewrite.apply_suggestion(
                item=make_item(dict(base_seg, answer={}, explanation="")),
                kind="answer", text="不知道选哪个", user=admin)
            check("答案形态解析不出来 → AI_REWRITE_BAD_PAYLOAD",
                  bad_a["ok"] is False
                  and bad_a["code"] == ai_rewrite.CODE_BAD_PAYLOAD,
                  str(bad_a))

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check("A08 脚本自身没有异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【A07 · 前端】")
    vue = VIEW_VUE.read_text(encoding="utf-8")
    ts = API_TS.read_text(encoding="utf-8")
    check("联网开关默认关（aiUseWeb = ref(false)）",
          "const aiUseWeb = ref(false)" in vue)
    # ★ 2026-11-10（5.3）：三个按钮合并成「AI 优化」，建议端点从
    #   `ai/rewrite/` 换成 `ai/optimize/`；**写库端点仍是 `ai/apply/`**，
    #   这条断言守的正是「出建议 ≠ 写库」这条分界，不因为端点改名而放松。
    check("生成前不写库：建议端点与写库端点分开",
          "/ai/optimize/" in ts and "/ai/apply/" in ts)
    check("三段都同时显示原文与建议（5.3 · 逐段对照）",
          "· 原文" in vue and "imp__aisugtext is-before" in vue)
    check("GENERAL 有显式文案（通用风格）", "通用风格" in vue)
    check("依据不足时用告警色（is-weak）", "is-weak" in vue)
    # ★ 5.3 措辞变化：原来只有一句「这一版被拦下了，可以照着改」（整份建议
    #   一起判）；现在每段自己带状态标签，文案是「不能直接采纳」。
    #   语义没变 —— 仍是「告诉老师这段被拦下、但可以手改」。
    check("被拦下时说明「不能直接采纳」", "不能直接采纳" in vue)
    warn = WARN_TS.read_text(encoding="utf-8")
    for code in ("AI_EXPLAIN_NO_KB", "AI_EXPLAIN_BAD_PAYLOAD",
                 "AI_EXPLAIN_SKIPPED", "AI_EXPLAIN_WEB_UNAVAILABLE"):
        check(f"前端登记了 {code} 的人话", code in warn)

    print("\n【A07b · 答案入口前端（A1 → 5.3 合一）】")
    # ★ 2026-11-10（5.3）：原来这条断言看的是「答案区有没有 AI 生成答案入口」。
    #   三个入口合并后答案区不再有按钮，但**能力没丢** —— 答案仍是同一次
    #   调用产出的一段建议。所以断言改成「详情头的合并入口在，且仍透传本题」。
    check("答案入口仍在（5.3 合并为详情头「AI 优化」）",
          "askAiOptimize(detailItem)" in vue)
    check("三个入口合并后只有一个建议弹窗（v-model=aiSugOpen）",
          'v-model="aiSugOpen"' in vue)
    # ★ 判据验「结构」不验「文案」：标题里现在固定写三段构成，
    #   「第 N 问」前缀仍要能看出来（小问与整题共用同一个弹窗）。
    check("弹窗标题标出段构成与小问序号",
          "AI 优化建议" in vue and "题干 / 答案 / 解析" in vue
          and "activeSubNo.value" in vue)
    check("三段各自分栏显示原文与建议",
          'v-for="seg in detailAiSug.segs"' in vue
          and "imp__aisugcols" in vue)
    check("不覆盖 / 被拦的原因也显示在段内",
          "seg.skip_reason" in vue and "seg.detail" in vue)
    check("低置信在界面上显式提示",
          "seg.low_confidence" in vue and "逐字核对" in vue)
    check("采纳完全部段才关弹窗",
          "function closeAISug" in vue and "aiSugOpen.value = false" in vue)
    # ★ 5.3：`rewriteAnswer` / `rewriteItem` 仍留在 api 层（批量与后台链路
    #   还在用），只是页面不再有按钮 —— 断言「端点没被误删」。
    check("旧的 rewrite 端点保留给批量链路",
          "export async function rewriteAnswer" in ts
          and "AIAnswerResult" in ts and "/ai/rewrite/" in ts)
    # ★ 唯一写入口的 kind 取值域没变：5.3 只是「出建议」那一层合并，
    #   采纳仍然是这三个字段名（段名直接当 kind 用，不多一次映射）。
    check("apply 的 kind 白名单含 answer",
          "kind: 'stem' | 'explanation' | 'answer'" in ts)
    check("apply 的 kind 白名单含 answer",
          "kind: 'stem' | 'explanation' | 'answer'" in ts)
    for code in ("AI_ANSWER_EXISTS", "AI_ANSWER_EXPLAIN_EXIST"):
        check(f"前端登记了 {code} 的人话", code in warn)
    check("两个「不覆盖」文案都点明未覆盖",
          "已有答案，未覆盖" in warn and "答案与解析都已存在，未覆盖" in warn)

    # ── A08 · 整题小问的 AI 介入 / 公式输入 / 解析（2026-11-07）──
    print("\n【A08 · 小问 AI / 公式 / 解析】")
    subq = SUBQ_VUE.read_text(encoding="utf-8")
    detail = DETAIL_VUE.read_text(encoding="utf-8")
    ai_src = (ROOT / "server" / "apps" / "ingest" /
              "ai_rewrite.py").read_text(encoding="utf-8")
    pipe_src = (ROOT / "server" / "apps" / "ingest" /
                "pipeline.py").read_text(encoding="utf-8")
    views_src = (ROOT / "server" / "apps" / "ingest" /
                 "views.py").read_text(encoding="utf-8")
    qb_src = (ROOT / "server" / "apps" / "questionbank" /
              "services.py").read_text(encoding="utf-8")
    from apps.ingest.serializers import (  # noqa: E402
        IngestAIApplySerializer,
        IngestAIRewriteSerializer,
    )

    check("小问三个文本框都走 MathInput（题干 / 答案 / 解析）",
          subq.count("<MathInput") >= 3
          and "import MathInput from" in subq)
    check("小问解析字段叫 explanation_text（与入库白名单同键名）",
          "explanation_text" in subq and "setExplanation" in subq)
    # ★ 2026-11-10（5.3）：小问的三个 AI 按钮也合成一个「AI 优化」，
    #   所以这条断言从「三个入口齐全」翻成「只有一个入口，且三个旧入口
    #   确实不在了」—— 两个方向都要断，否则「漏删一个按钮」也能通过。
    check("小问只有一个 AI 入口（5.3：三合一）",
          "AI 优化" in subq and "emit('ai', s.no)" in subq
          and "emit('ai', 'stem'" not in subq
          and "emit('ai', 'answer'" not in subq
          and "emit('ai', 'explanation'" not in subq)
    # ★ 2026-11-09（5.1）已反转 D3：公式条改成详情头的页面级开关
    #   （`mathBarOn`），不再「聚焦展开、失焦收起」—— 于是小问也不再需要
    #   把 focusin/focusout 转发给 MathToolbar。这条断言原来守的是那套转发，
    #   反转之后它一直是红的（上面那条 5.3 断言之前就红）。
    #   现在守的是新事实：小问里没有任何 focus 转发的残留（留着就是死代码，
    #   而它与「公式条为什么会出现」的因果已经断了）。
    check("小问不再转发 focus 事件（5.1 反转公式条后的清理）",
          "math-focus" not in subq and "onFocusOut" not in subq)
    check("ImportView 把小问 AI 接到同一个三合一入口",
          "function onSubAI" in vue
          and "askAiOptimize(selectedItem.value, subNo)" in vue
          and "activeAiKey" in vue)
    check("rewrite / apply 两个请求都带 sub_no",
          "sub_no: body.subNo" in ts and "sub_no: subNo" in ts)
    check("两个后端 serializer 都收 sub_no（不另开一套接口）",
          "sub_no" in IngestAIRewriteSerializer().fields
          and "sub_no" in IngestAIApplySerializer().fields)
    # ★ 5.3 从 4 处变 5 处：新增 `ai/optimize/` 视图也必须透传 sub_no
    #   （漏一处 = 小问静默改父题）。数字变了，判据没变。
    check("rewrite / optimize / apply 三个视图全透传 sub_no",
          views_src.count('sub_no=v.get("sub_no")') == 5)
    check("小问视图与父题答案派生各只有一份实现",
          "def _field_view" in ai_src
          and "def derive_multi_answer" in pipe_src
          and "derive_multi_answer(raw.get(\"sub_questions\"))" in pipe_src)
    check("入库白名单保留小问解析（不静默丢字段）",
          '"explanation_text": str(' in qb_src)
    check("题库详情逐问显示解析",
          "s.explanation_text" in detail and "qd__subexp" in detail)
    # ★ 过期检查的坑：后端 `before` 来自 `_answer_text(answer JSON)`，
    #   前端若读 `answer_raw/answer_text` 会永远不等 → 每次采纳都误弹
    #   「内容已变化」，老师习惯性点「仍然覆盖」后这道闸门等于废了。
    util_ts = (WEB / "utils" / "subAnswer.ts").read_text(encoding="utf-8")
    check("小问答案过期检查共用一份摊平实现（与后端 _answer_text 同口径）",
          "return subAnswerText(sub)" in vue
          and "import { subAnswerText }" in vue
          and "'text' in a" in util_ts
          and "'value' in a" in util_ts
          and "a.blanks" in util_ts)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  · {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
