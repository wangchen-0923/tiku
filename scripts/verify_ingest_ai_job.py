"""验收：导入 AI 后台化（G4 · J-INGEST-AI-JOB）。

    <py3.12> scripts/verify_ingest_ai_job.py

**真库 + 假 AI**：不打真模型。被替换的是 `ai_assist.enrich_items`
（单题建议的唯一入口），后台线程、`TaskRun` 状态机、`progress()` 全部
走生产代码 —— 这条链路要验的正是「异步调度与进度」，不是模型质量。

★★ 为什么必须有这支脚本（2026-11-02 · G4）：
   修前 `start_batch` 同步调 AI：一道题四项、40 题 3–5 分钟，上传请求
   一直挂着。老师看到的是转圈的页面 → 刷新 → 再传一次 → 两个批次在跑，
   而他不知道哪个有效。

判据：
  J01 上传不等 AI：慢 AI（每题 1.5s × 3 题）→ HTTP 路径 < 3s 返回
  J02 投递留痕：`TaskRun(kind=INGEST_AI, biz_id=batch)` 真的建了
  J03 进度落库：`progress()` 读库即得，`total` 不是 0（分母不能是 0）
  J04 逐题写入：后台跑完后答案落到 `IngestItem.raw_segment`
  J05 关页面不丢：`progress()` 与实际调用方内存无关（连查两次一致）
  J06 中断可见：`RUNNING` 卡住 6 分钟 → `stale=True` 且判 `FAILED`+原因
  J07 余额 0：单题失败 → 任务 `PARTIAL`，**上传本身不失败**
  J08 不建幽灵行：没勾任何动作 → 不投递、不留 `TaskRun`
  J09 只有一份单题实现：`run_job` 走 `explain_items`（告警映射不丢）
  J10 前端接线：轮询存在、离开清定时器、进度文案不出现 0/0
  J11 不重复扣费：后台还在跑时入库，兜底跳过并写明原因
"""

from __future__ import annotations

import io
import os
import re
import sys
import time
from pathlib import Path

ROOT = r"D:\tiku"
sys.path.insert(0, ROOT + r"\server")
sys.path.insert(0, ROOT + r"\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"
os.environ.pop("ZF_DB_ENGINE", None)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.utils import timezone  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.common.models import TaskKind, TaskRun, TaskRunStatus  # noqa: E402
from apps.ingest import ai_assist, ai_job, ai_rewrite, pipeline  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
from apps.knowledge.models import KnowledgeNode, Task  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionImage,
    QuestionKnowledge,
    QuestionOption,
)

FAILS: list[str] = []
PASSED = 0
ORG = 1
TAG = "G4JOB"
WEB = Path(ROOT) / "web" / "src"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def make_xlsx(rows: list[list[str]]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def fake_enrich_factory(*, delay: float = 0.0, code: str = ""):
    """假的 `enrich_items`。

    ★ 替换的是**这一个函数**，不是整条链路：`run_job` → 逐题 →
    `save` → `bump` 全是生产代码。这样断的是「调度对不对」，
    而不是「mock 写得对不对」。
    """
    #: 记下每次收到的科目范围（第七轮是单值 `course_id`，2026-11-15 改多选）。
    #  ★ 这个假件必须跟上真实签名 —— 少一个关键字参数，`run_job` 里的
    #    调用会 TypeError，而它被 `except` 吃掉变成「3 道题全失败」，
    #    看起来像"AI 挂了"而不是"桩过期了"。本轮就是这么红的（第七轮与第十轮各一次）。
    seen_course: list = []

    def _fake(*, org_id, teacher_id, raw_items, scope, course_id=None,
              course_ids=None):
        # ★ 统一记成 list：`[]` = 全部科目，`[1]` = 只在这一门里找。
        seen_course.append(list(course_ids or []))
        if delay:
            time.sleep(delay)
        written = 0
        if not code:
            for it in raw_items:
                if (it.get("kind") or "single") == "group":
                    continue
                if "answer" in scope and not it.get("answer"):
                    it["answer"] = {"value": "A"}
                    it["answer_source"] = "AI"
                    written += 1
        return {
            "scope": list(scope),
            "items": len(raw_items),
            "answer": {"attempted": len(raw_items), "written": written,
                       "skipped": 0},
            "node": {"attempted": 0, "written": 0, "skipped": 0},
            "difficulty": {"attempted": 0, "written": 0, "skipped": 0,
                           "defaulted": 0},
            "codes": ({code: len(raw_items)} if code else {}),
            "errors": ([f"{code}:余额不足"] if code else []),
        }

    _fake.seen_course = seen_course  # type: ignore[attr-defined]
    return _fake


def main() -> int:
    teacher = User._base_manager.filter(org_id=ORG).order_by("id").first()
    print(f"账号={teacher.username} org={ORG}\n")

    batches: list[int] = []
    made_qids: list[int] = []
    import atexit

    def _cleanup() -> None:
        # ★ 先删入库的题目（按**精确 id**：`apply_batch` 返回的 `created_items`）
        for qid in made_qids:
            QuestionImage.objects.filter(question_id=qid).delete()
            QuestionOption.objects.filter(question_id=qid).delete()
            QuestionKnowledge.objects.filter(question_id=qid).delete()
            q = Question._base_manager.filter(pk=qid).first()
            if q is not None:
                q.hard_delete()
        if not batches:
            return
        IngestItem._base_manager.filter(batch_id__in=batches).delete()
        IngestBatch._base_manager.filter(id__in=batches).delete()
        # ★ 凭据也清：不清的话下一轮 `progress()` 会读到上一轮的
        #   `SUCCESS`，于是「刚上传就显示已完成」——而那批其实还没跑。
        TaskRun.all_objects.filter(
            kind=TaskKind.INGEST_AI, biz_type=ai_job.BIZ_TYPE,
            biz_id__in=batches).delete()

    atexit.register(_cleanup)

    tok = f"{int(time.time()) % 1000000:06d}"
    xlsx = make_xlsx([
        ["题干", "选项", "答案", "解析"],
        [f"淬火后钢的硬度会怎样变化？[{TAG}-{tok}-1]",
         "A. 提高 B. 降低 C. 不变 D. 先降后升", "", ""],
        [f"正火的主要目的是什么？[{TAG}-{tok}-2]",
         "A. 提高硬度 B. 细化晶粒 C. 提高塑性 D. 消除内应力", "", ""],
        [f"45 钢的平均含碳量是多少？[{TAG}-{tok}-3]",
         "A. 0.45% B. 4.5% C. 0.045% D. 45%", "", ""],
    ])
    xlsx_none = make_xlsx([
        ["题干", "选项", "答案", "解析"],
        [f"调质处理的工艺顺序是？[{TAG}-{tok}-4]",
         "A. 淬火+高温回火 B. 淬火+低温回火 C. 正火+回火 D. 退火+回火",
         "", ""],
    ])

    real_enrich = ai_assist.enrich_items
    try:
        # ══════════════════════════════════════════════════════
        print("【J01-J05 · 慢 AI 也不拖住上传；进度落库可读】")
        # ══════════════════════════════════════════════════════
        ai_assist.enrich_items = fake_enrich_factory(delay=1.5)
        t0 = time.monotonic()
        res = pipeline.start_batch(
            org_id=ORG, user=teacher, filename=f"{TAG}-slow.xlsx", data=xlsx,
            ai_scope=["answer"])
        elapsed = time.monotonic() - t0
        bid = res["batch_id"]
        batches.append(bid)

        # ★ 判据 3s 而不是「比以前快」：这是任务书给的硬门槛。
        #   后台跑完要 4.5s（3 题 × 1.5s），若同步，这里必然 > 4s。
        check("J01 上传不等 AI：响应 < 3s（后台需 4.5s）",
              elapsed < 3.0, f"实测 {elapsed:.2f}s")
        job = res.get("ai_job") or {}
        check("J01 响应带 ai_job 且已投递",
              bool(job.get("submitted")) and bool(job.get("run_id")),
              str(job))
        check("J01 响应里 items 已切出（老师立刻能校对）",
              len(res.get("items") or []) == 3,
              str(len(res.get("items") or [])))

        run_id = int(job.get("run_id") or 0)
        run = TaskRun.all_objects.filter(pk=run_id).first()
        check("J02 凭据真的落库（kind=INGEST_AI）",
              run is not None and run.kind == TaskKind.INGEST_AI,
              str(run and run.kind))
        check("J02 凭据指向这个批次",
              run is not None and run.biz_type == ai_job.BIZ_TYPE
              and int(run.biz_id or 0) == bid,
              str(run and (run.biz_type, run.biz_id)))
        check("J02 actions 记进 params（重跑要靠它）",
              (run.params or {}).get("actions") == ["answer"],
              str(run and run.params))

        # 此刻后台正在跑（每题 1.5s），进度应当已经能读到
        mid = ai_job.progress(org_id=ORG, batch_id=bid)
        check("J03 运行中就能读到进度（不是跑完才有）",
              mid["status"] in (TaskRunStatus.PENDING, TaskRunStatus.RUNNING),
              str(mid["status"]))
        # ★ total 由 `_set_total` 在逐题**之前**回填。这里是竞态点：
        #   线程刚起、还没回填时读到 0 也正常 —— 所以只要求「最终」不是 0，
        #   并在 drain 后强断言（见 J04）。
        check("J03 进度不返回 None（前端不会拿到空对象）",
              isinstance(mid.get("done"), int), str(mid))

        assert ai_job.drain(), "后台 AI 任务没有在超时内收尾"
        done_p = ai_job.progress(org_id=ORG, batch_id=bid)
        check("J04 任务收尾为 SUCCESS", done_p["status"] == TaskRunStatus.SUCCESS,
              str(done_p))
        check("J04 total 是真实题数（分母不能是 0）",
              done_p["total"] == 3, str(done_p["total"]))
        check("J04 done == total（进度条能到 100%）",
              done_p["done"] == 3, str(done_p["done"]))
        items = list(IngestItem.objects.for_org(ORG)
                     .filter(batch_id=bid).order_by("seq"))
        filled = [it for it in items
                  if ((it.raw_segment or {}).get("answer") or {}).get("value")]
        check("J04 后台真的把答案写进了题里", len(filled) == 3,
              str(len(filled)))
        check("J04 答案来源标成 AI（可追溯）",
              all((it.raw_segment or {}).get("answer_source") == "AI"
                  for it in filled),
              str([(it.raw_segment or {}).get("answer_source")
                   for it in filled]))

        # ── J04b · 批次课程要透传给 `enrich_items`（第七轮）──
        # ★ 这条不是"顺手加的"：少了它，「知识点推荐按课程过滤」就只管
        #   前端那条路。后台任务的课程是从**批次**取的，取丢了就退回全校，
        #   表现是「同一个批次重跑两次，推荐的知识点来自不同课程」。
        seen = getattr(ai_assist.enrich_items, "seen_course", [])
        check("J04b 无科目的批次传空列表（= 全部科目，不瞎猜一门课）",
              bool(seen) and all(x == [] for x in seen),
              f"收到 {seen[:3]}")

        # ★★ 用**另建的一个批次**验透传，绝不在 `bid` 上重跑：
        #   重跑会重写 `parse_log.ai`（第二遍没有可写的答案 → written=0），
        #   把 J05 的「旧形状没被破坏」判据弄红 —— 那是我自己的测试
        #   造成的假红，比漏测更麻烦。
        from apps.knowledge.models import Course
        from apps.ingest.models import IngestBatchStatus

        course = Course.objects.filter(org_id=ORG).first()
        if course is None:
            check("J04c 批次课程透传", False, "机构里没有课程，无法验")
        else:
            b2 = IngestBatch.objects.create(
                org_id=ORG, created_by=teacher,
                source_type="XLSX", status=IngestBatchStatus.REVIEWING,
                purpose="BANK", course_id=course.id, file_keys=[])
            IngestItem.objects.create(
                org_id=ORG, batch=b2, seq=1,
                raw_segment={"kind": "single", "qtype": "SINGLE_CHOICE",
                             "stem_text": "透传验用", "options": []},
                source_ref={"page": 1})
            batches.append(b2.id)
            ai_assist.enrich_items.seen_course.clear()
            ai_job.run_job(org_id=ORG, batch_id=b2.id, teacher_id=teacher.id,
                           actions=["answer"])
            seen2 = getattr(ai_assist.enrich_items, "seen_course", [])
            check("J04c 批次科目透传（重跑时用的是库里的科目）",
                  bool(seen2) and all(x == [course.id] for x in seen2),
                  f"期望 {[course.id]}，收到 {seen2[:3]}")

        # ══════════════════════════════════════════════════════
        print("\n【J05 · 关页面再回来：进度只认库，不认调用方内存】")
        # ══════════════════════════════════════════════════════
        from django.db import close_old_connections

        # ★ 模拟「另一个进程重新连上来」：关掉当前连接再查。
        #   这不是形式主义 —— 进度若存在任何模块级字典里，关连接照样读得到，
        #   但重启进程就读不到了。真正的判据是「全部数据来自 TaskRun」，
        #   所以下面同时做源码层面的反向断言（J08 的 `_PENDING` 不进业务）。
        close_old_connections()
        again = ai_job.progress(org_id=ORG, batch_id=bid)
        check("J05 换连接后进度一致（刷新不归零）",
              again["run_id"] == done_p["run_id"]
              and again["done"] == done_p["done"]
              and again["status"] == done_p["status"],
              f"{done_p} vs {again}")
        log = (IngestBatch.objects.for_org(ORG)
               .filter(pk=bid).first().parse_log or {})
        check("J05 批次上也留了摘要（parse_log.ai_job）",
              (log.get("ai_job") or {}).get("done") == 3,
              str(log.get("ai_job")))
        check("J05 旧形状 parse_log.ai 没被破坏（answer.written 还在）",
              (log.get("ai") or {}).get("answer", {}).get("written") == 3,
              str((log.get("ai") or {}).get("answer")))

        # ══════════════════════════════════════════════════════
        print("\n【J06 · 进程中断：stale 检测要判 FAILED 并说清已处理几道】")
        # ══════════════════════════════════════════════════════
        # ★ 造一条「跑了 1/3 就再没动过」的凭据，而不是等真的重启。
        #   时间往前挪 6 分钟（> STALE_SECONDS=300）。
        stale_run = TaskRun.objects.create(
            org_id=ORG, kind=TaskKind.INGEST_AI,
            created_by_id=getattr(teacher, "id", None),
            biz_type=ai_job.BIZ_TYPE, biz_id=bid,
            total=3, done=1, status=TaskRunStatus.RUNNING,
            params={"actions": ["answer"]},
            started_at=timezone.now(),
        )
        TaskRun.all_objects.filter(pk=stale_run.id).update(
            updated_at=timezone.now() - timezone.timedelta(minutes=6))
        st = ai_job.progress(org_id=ORG, batch_id=bid)
        check("J06 卡住的 RUNNING 被判成中断",
              st["stale"] is True and st["status"] == TaskRunStatus.FAILED,
              str(st))
        check("J06 原因写清「已处理 N/M，请重跑」",
              "中断" in (st["error"] or "") and "1/3" in (st["error"] or ""),
              str(st["error"]))
        stale_run.delete()

        # ══════════════════════════════════════════════════════
        print("\n【J07 · 余额 0：单题失败，但上传与校对都不受阻断】")
        # ══════════════════════════════════════════════════════
        ai_assist.enrich_items = fake_enrich_factory(
            code="AI_CREDIT_INSUFFICIENT")
        try:
            res7 = pipeline.start_batch(
                org_id=ORG, user=teacher,
                filename=f"{TAG}-nocredit.xlsx", data=xlsx_none,
                ai_scope=["answer"])
            ok7 = True
        except Exception as exc:  # noqa: BLE001
            ok7 = False
            res7 = {}
            print(f"        上传抛异常：{type(exc).__name__}: {exc}")
        check("J07 余额 0 也不让上传失败（老师照样能录题）", ok7, "")
        if ok7:
            bid7 = res7["batch_id"]
            batches.append(bid7)
            assert ai_job.drain(), "余额不足场景没有在超时内收尾"
            p7 = ai_job.progress(org_id=ORG, batch_id=bid7)
            check("J07 任务判 PARTIAL 而不是 SUCCESS",
                  p7["status"] == TaskRunStatus.PARTIAL, str(p7["status"]))
            check("J07 failed 计数 > 0（不是「成功了 0 道」）",
                  p7["failed"] == 1, str(p7["failed"]))
            chk = ai_job.progress(org_id=ORG, batch_id=bid7)
            check("J07 前端能据此显示「重跑」", chk["stale"] is False
                  and chk["done"] == chk["total"], str(chk))
            it7 = IngestItem.objects.for_org(ORG).filter(batch_id=bid7).first()
            check("J07 题目本身还在（可逐题手动补）", it7 is not None, "")

        # ══════════════════════════════════════════════════════
        print("\n【J11 · 后台还在跑时，入库兜底不重复生成（不重复扣费）】")
        # ══════════════════════════════════════════════════════
        # ★★ 这是后台化**引入**的新风险：以前 AI 是同步的，`apply_batch`
        #   跑之前它必然已经结束；现在老师可以在后台还在补解析时就点入库，
        #   于是同一道题被两处各生成一次 —— 花两份钱，且两次结果不同时
        #   后写的覆盖先写的，老师看到的解析会**自己变**。
        task = Task.objects.for_org(ORG).order_by("id").first()
        node = KnowledgeNode.objects.for_org(ORG).filter(task_id=task.id).first()
        real_explain_items = ai_rewrite.explain_items

        def slow_explain_items(*, org_id, teacher_id, items):
            # 让 run 在 apply 期间**保持 RUNNING**
            time.sleep(5.0)
            return {"checked": True, "total": len(items), "done": len(items),
                    "skipped": 0, "answer_filled": 0, "codes": {}}

        ai_assist.enrich_items = fake_enrich_factory()
        ai_rewrite.explain_items = slow_explain_items
        try:
            one = make_xlsx([
                ["题干", "选项", "答案", "解析"],
                # ★ 必须给答案：`create_question` 对空答案直接拒收
                #   （"答案无法解析"），那样 `created=0` 会让这条判据红在
                #   **fixture** 上，而不是红在被验的那个行为上。
                [f"调质处理的工艺顺序是？[{TAG}-{tok}-5]",
                 "A. 淬火+高温回火 B. 淬火+低温回火 C. 正火 D. 退火", "A", ""],
            ])
            res11 = pipeline.start_batch(
                org_id=ORG, user=teacher, filename=f"{TAG}-busy.xlsx",
                data=one, ai_scope=["explain"])
            bid11 = res11["batch_id"]
            batches.append(bid11)
            mid11 = ai_job.progress(org_id=ORG, batch_id=bid11)
            check("J11 此刻后台确实还在跑（前置条件成立）",
                  mid11["status"] in (TaskRunStatus.PENDING, TaskRunStatus.RUNNING),
                  str(mid11["status"]))

            it11 = IngestItem.objects.for_org(ORG).filter(
                batch_id=bid11).order_by("seq").first()
            pipeline.update_item(
                org_id=ORG, user=teacher, item_id=it11.id,
                patch={"status": "CONFIRMED", "node_id": node.id,
                       "difficulty": 3})
            out11 = pipeline.apply_batch(
                org_id=ORG, user=teacher, batch_id=bid11,
                explain_missing=True)
            made_qids.extend(c["question_id"] for c in out11["created_items"])
            check("J11 入库本身没有被阻断（题照样进库）",
                  out11.get("created") == 1, str(out11.get("created")))
            check("J11 后台在跑 → 入库兜底一道都不补", out11.get("explained") == 0,
                  str(out11.get("explained")))
            fb11 = ((IngestBatch.objects.get(pk=bid11).parse_log or {})
                    .get("apply", {}).get("explain_fallback") or {})
            check("J11 兜底记录写明「AI 正在后台处理」",
                  fb11.get("skipped_because_ai_running") is True
                  and fb11.get("attempted") == 0
                  and "后台" in str(fb11.get("reason") or ""),
                  str(fb11))
            assert ai_job.drain(), "J11 的后台任务没有在超时内收尾"
            after11 = ai_job.progress(org_id=ORG, batch_id=bid11)
            check("J11 后台自己跑完了（解析最终由它补上，不是没人管）",
                  after11["status"] in (TaskRunStatus.SUCCESS,
                                        TaskRunStatus.PARTIAL)
                  and after11["done"] == 1, str(after11))
        finally:
            ai_rewrite.explain_items = real_explain_items

        # ══════════════════════════════════════════════════════
        print("\n【J08 · 不建幽灵行：没勾动作就不投递】")
        # ══════════════════════════════════════════════════════
        before = TaskRun.all_objects.filter(
            kind=TaskKind.INGEST_AI).count()
        noop = ai_job.submit(org_id=ORG, batch_id=bid,
                             teacher_id=getattr(teacher, "id", None),
                             actions=[])
        after = TaskRun.all_objects.filter(kind=TaskKind.INGEST_AI).count()
        check("J08 空动作不算「已投递」",
              noop["submitted"] is False and noop["run_id"] is None,
              str(noop))
        check("J08 不留 TaskRun 行（幽灵行会让界面永远「排队中」）",
              after == before, f"{before} → {after}")
        # ★ 反向断言：`_PENDING` 是给 `drain()` 用的收尾表，**不许**
        #   参与进度判断。它一旦被 `progress()` 读到，进度就从「库」变成了
        #   「本进程内存」—— 换进程/重启就归零，而这正是 G4 要防的事。
        src = (Path(ROOT) / "server" / "apps" / "ingest" / "ai_job.py"
               ).read_text(encoding="utf-8")
        progress_src = src.split("def progress(")[-1]
        run_job_src = src.split("def run_job(")[-1].split("def progress(")[0]
        check("J08 `_PENDING` 不被 progress() 读到（否则进度就是内存态）",
              "_PENDING" not in progress_src, "")
        check("J08 `_PENDING` 不被 run_job() 读到",
              "_PENDING" not in run_job_src, "")

        # ══════════════════════════════════════════════════════
        print("\n【J09 · 只有一份单题实现（后台不许另写一遍）】")
        # ══════════════════════════════════════════════════════
        # ★★ 用 AST 而不是 `in` 字符串匹配：这几个文件里**注释**恰恰在
        #   解释「不要调 .delay()」「以前同步调 enrich_items」。字符串
        #   匹配会把解释当成违规，于是判据逼着人去删掉那段解释 ——
        #   那是最典型的「为了过测试而变坏」。
        import ast

        def _attr_calls(rel: str) -> set[str]:
            tree = ast.parse((Path(ROOT) / rel).read_text(encoding="utf-8"))
            return {
                n.func.attr for n in ast.walk(tree)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            }

        job_calls = _attr_calls("server/apps/ingest/ai_job.py")
        pipe_calls = _attr_calls("server/apps/ingest/pipeline.py")
        check("J09 答案/知识点/难度走 enrich_items",
              "enrich_items" in job_calls, str(sorted(job_calls)))
        check("J09 解析走 explain_items（告警映射不丢）",
              "explain_items" in job_calls, "")
        check("J09 没有直接调 generate_explanation_for_item（会丢告警）",
              "generate_explanation_for_item" not in job_calls, "")
        check("J09 没有 .delay() / apply_async（本机无 worker，必然幽灵）",
              "delay" not in job_calls and "apply_async" not in job_calls,
              str(sorted(job_calls)))
        check("J09 pipeline 不再同步调 AI（enrich_items/explain_items）",
              "enrich_items" not in pipe_calls
              and "explain_items" not in pipe_calls,
              str(sorted(pipe_calls & {"enrich_items", "explain_items"})))

        # ══════════════════════════════════════════════════════
        print("\n【J10 · 前端接线】")
        # ══════════════════════════════════════════════════════
        api_src = (WEB / "api" / "ingest.ts").read_text(encoding="utf-8")
        view_src = (WEB / "views" / "ImportView.vue").read_text(encoding="utf-8")
        check("J10 有进度接口封装",
              "export async function getAIProgress" in api_src
              and "/ai-progress/" in api_src, "")
        check("J10 打开批次就接上观察（关页面回来能接着显示）",
              "void startAIWatch(id)" in view_src, "")
        check("J10 离开页面清定时器（不泄漏、不重复轮询）",
              "onBeforeUnmount" in view_src
              and re.search(r"onBeforeUnmount\(\(\) => \{[\s\S]{0,200}stopAIWatch\(\)",
                            view_src) is not None, "")
        check("J10 退避有上限（不是固定 1s 打 1200 次）",
              "Math.min(3000" in view_src, "")
        check("J10 中断时给「重跑」，且走已有批量接口",
              "AI 处理中断 · 重跑" in view_src
              and "I.bulkAI(" in view_src, "")
        # ★ 判据不是「源码里有没有 0/0 这两个字符」（我自己的注释里就有），
        #   而是「total 为 0 时有没有提前返回」—— 没这道闸门，
        #   `done/total` 会渲染成 `0/0`，那和「卡死」长得一模一样。
        check("J10 total=0 时不显示 N/N（有提前返回）",
              re.search(r"status === 'RUNNING'\) \{[\s\S]{0,200}?if \(!p\.total\)",
                        view_src) is not None, "")
        check("J10 轮询失败不清空进度（网络抖一下就归零最误导）",
              re.search(r"catch \{[\s\S]{0,300}scheduleAI\(batchId\)", view_src)
              is not None, "")

    finally:
        ai_assist.enrich_items = real_enrich

    print()
    if FAILS:
        print(f"通过 {PASSED} 项，失败 {len(FAILS)} 项")
        for f in FAILS:
            print(f"  · {f}")
        return 1
    print(f"通过 {PASSED} 项，失败 0 项")
    print("\n✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
