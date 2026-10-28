"""验收：真题整卷批量校对（P1-3）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_ENGINE=postgres ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_CACHE=locmem \
    <py3.12> scripts/verify_exam_proofread_paper.py

★★ 这个脚本要证明的是「**批量放大之后，坏的那一面不会被放大**」：

    上限超了必须拒绝，不许悄悄截断
      → 空字段不占上限
      → 单字段失败不中断整卷（且状态必须是 PARTIAL）
      → 校对不可用单独计数（不是「没发现问题」）
      → 建议落库、按题分组、过期现算
      → 列表只看最新一批
      → 采纳走单字段那条链路（幂等 + 审计只一条 + `before` 不被覆盖）
      → 忽略不改原文、不记审计
      → 别机构一律 404

★ 为什么每条都值得单独钉：整卷校对的错法是**数量级**的。
  单字段出错老师当场看得见；整卷出错时界面显示「校对完成，发现 3 处」，
  而后 10 题一个字没扫 —— 他会据此把卷子标成 `verified=True`，
  那个标记直接进考点画像。

★★ 计数一律限定到**本次自建的卷/题**：库里还有真机跑出来的历史建议，
   全局 `count()` 会让「这条判据」在别的会话跑过之后就永远红
   （`verify_exam_proofread.py` 就踩过一次）。

★ 全程 `transaction.atomic()` + `set_rollback(True)`：机构、用户、卷、题、
  建议、任务凭据、审计行一行都不落库，跑完零残留。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.audit.models import AuditAction, AuditLog  # noqa: E402
from apps.billing.services import grant_to_user  # noqa: E402
from apps.common.models import TaskKind, TaskRun, TaskRunStatus  # noqa: E402
from apps.exam.models import (  # noqa: E402
    ExamItem,
    ExamPaper,
    ExamProofreadSuggestion,
    ExamSuggestionStatus,
)
from apps.knowledge.models import Course  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402

PASS = 0
FAIL = 0

PAPERS = "/api/v1/exams/papers/"

STEM = "拧紧螺母后，螺纹未端不得露出被连接件表面。"
FIXED = "拧紧螺母后，螺纹末端不得露出被连接件表面。"
OPTION_A = "螺纹未端齐平"
ANSWER = "螺纹末端应与螺母端面齐平。"


def check(label: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}  {extra}")


def section(title: str) -> None:
    print(f"\n== {title} ==")


def data(res):
    """取 `data` 字段（本项目的响应信封）。"""
    body = res.json()
    return body.get("data") if isinstance(body, dict) else None


def span_of(text: str, before: str, after: str, kind: str = "GLYPH") -> dict:
    i = text.index(before)
    return {
        "start": i, "end": i + len(before),
        "before": before, "after": after,
        "kind": kind, "reason": "形近字", "confidence": 0.9,
    }


def main() -> int:
    from apps.ai.providers import EchoProvider, get_provider, register

    old_provider = get_provider("echo")

    def use_echo(script):
        p = EchoProvider(script=script)
        register(p)
        return p

    try:
        with transaction.atomic():
            run(use_echo)
            transaction.set_rollback(True)
    finally:
        register(old_provider)

    print("\n" + "=" * 46)
    print(f"PASS {PASS} / FAIL {FAIL}")
    print("=" * 46)
    return 0 if FAIL == 0 else 1


def run(use_echo) -> None:
    from apps.exam.proofread import proofread as real_proofread
    from apps.exam.services import MAX_FIELDS_PER_RUN, ExamProofreadService

    # ── 造世界 ──
    suffix = str(os.getpid())
    org = Org.objects.create(name=f"整卷校对验收校-{suffix}", type=OrgType.SCHOOL)
    course = Course.objects.create(
        org=org, name="机械基础", code=f"JXJC{suffix}")
    teacher = User.objects.create_user(
        username=f"ppv{suffix}", password="x", org=org,
        real_name="王老师", role=Role.TEACHER,
    )
    grant_to_user(
        org_id=org.id, user_id=teacher.id, amount=1000, period="2026-10")
    c = APIClient()
    c.force_authenticate(user=teacher)

    other_org = Org.objects.create(
        name=f"别校-{suffix}", type=OrgType.SCHOOL)
    other_course = Course.objects.create(
        org=other_org, name="机械基础", code=f"JXJC{suffix}")
    other_teacher = User.objects.create_user(
        username=f"ppo{suffix}", password="x", org=other_org,
        real_name="李老师", role=Role.TEACHER,
    )
    grant_to_user(
        org_id=other_org.id, user_id=other_teacher.id, amount=1000,
        period="2026-10")
    oc = APIClient()
    oc.force_authenticate(user=other_teacher)

    def make_paper(title: str, item_count: int = 1, client=None):
        cl = client or c
        r = cl.post(PAPERS, {
            "course_id": (other_course if cl is oc else course).id,
            "title": title,
            "exam_type": "SCHOOL",
            "year": 2024,
            "item_count": item_count,
        }, format="json")
        assert r.status_code == 201, r.content
        return data(r)

    def make_item(paper_id: int, seq: int = 1, **kw):
        payload = {
            "seq": seq,
            "question_type": "SINGLE_CHOICE",
            "stem_text": STEM,
            "options": [{"label": "A", "text": OPTION_A}],
            "answer_text": ANSWER,
        }
        payload.update(kw)
        r = c.post(f"{PAPERS}{paper_id}/items/", payload, format="json")
        assert r.status_code == 201, r.content
        return data(r)

    # ══════════════════════════════════════════════════════════
    section("S1 范围：空字段不进计划")

    p1 = make_paper("S1 卷", item_count=2)
    make_item(p1["id"], seq=1)
    make_item(p1["id"], seq=2, options=[], answer_text="", analysis_text="")

    paper_obj = ExamPaper.objects.get(pk=p1["id"])
    plan = ExamProofreadService.field_plan(paper_obj)
    by_seq = {p["item"].seq: p["fields"] for p in plan}
    check("第 1 题 = 题干 + 选项A + 答案", by_seq.get(1) == ["stem", "option:A", "answer"],
          str(by_seq.get(1)))
    check("第 2 题只有题干（空字段被跳过）", by_seq.get(2) == ["stem"],
          str(by_seq.get(2)))
    check("count_fields 不把空字段算进去",
          ExamProofreadService.count_fields(paper_obj) == 4,
          str(ExamProofreadService.count_fields(paper_obj)))

    # ══════════════════════════════════════════════════════════
    section("S2 空卷 → 400，且不留任务凭据")

    p2 = make_paper("S2 空卷")
    before_runs = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=org.id).count()
    r = c.post(f"{PAPERS}{p2['id']}/proofread/", {}, format="json")
    check("一道题都没录 → 400", r.status_code == 400, str(r.status_code))
    after_runs = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=org.id).count()
    check("★ 拒绝的请求不留幽灵凭据", after_runs == before_runs,
          f"{before_runs} → {after_runs}")

    # ══════════════════════════════════════════════════════════
    section("S3 超上限 → 400，不许悄悄截断")

    p3 = make_paper("S3 大卷")
    make_item(p3["id"], seq=1)
    # ★ 把上限临时压到 1，避免真造 200 个字段
    orig_max = MAX_FIELDS_PER_RUN
    import apps.exam.services as exam_services
    exam_services.MAX_FIELDS_PER_RUN = 1
    try:
        r = c.post(f"{PAPERS}{p3['id']}/proofread/", {}, format="json")
        check("超过上限 → 400", r.status_code == 400, str(r.status_code))
        msg = r.json().get("message") or ""
        check("报出真实字段数（3）", "3" in msg, msg[:120])
        check("说清上限是多少", "上限" in msg, msg[:120])
    finally:
        exam_services.MAX_FIELDS_PER_RUN = orig_max

    # ══════════════════════════════════════════════════════════
    section("S4 整卷跑通：建议落库 + 任务状态")

    p4 = make_paper("S4 卷")
    item4 = make_item(p4["id"], seq=1)
    use_echo([
        {"spans": [span_of(STEM, "未端", "末端")]},        # stem
        {"spans": [span_of(OPTION_A, "未端", "末端")]},    # option:A
        {"spans": []},                                     # answer
    ])
    r = c.post(f"{PAPERS}{p4['id']}/proofread/", {}, format="json")
    check("投递/同步执行 200", r.status_code == 200, r.content[:200])
    d4 = data(r)
    check("inline 模式 queued=False", d4["queued"] is False, str(d4["queued"]))

    s4 = d4["summary"]
    check("字段总数 3", s4["fields_total"] == 3, str(s4["fields_total"]))
    check("全部处理完 3", s4["fields_done"] == 3, str(s4["fields_done"]))
    check("建议 2 条", s4["suggestion_count"] == 2, str(s4["suggestion_count"]))
    check("字形 2 / 内容 0", (s4["glyph"], s4["content"]) == (2, 0),
          f'{s4["glyph"]}/{s4["content"]}')

    mine4 = ExamProofreadSuggestion.objects.filter(paper_id=p4["id"])
    check("★ 计数与库里行数一致（限定本卷）",
          mine4.count() == s4["suggestion_count"], str(mine4.count()))
    check("建议都在待处理", set(mine4.values_list("status", flat=True)) == {"PENDING"},
          str(set(mine4.values_list("status", flat=True))))

    run4 = TaskRun.objects.get(pk=d4["run_id"])
    check("任务类型是 EXAM_PROOFREAD", run4.kind == TaskKind.EXAM_PROOFREAD,
          run4.kind)
    check("任务挂在本卷上", run4.biz_type == "exam_paper" and run4.biz_id == p4["id"],
          f"{run4.biz_type}/{run4.biz_id}")
    check("进度 total=done=3", (run4.total, run4.done) == (3, 3),
          f"{run4.total}/{run4.done}")
    check("全部成功 → SUCCESS", run4.status == TaskRunStatus.SUCCESS, run4.status)

    # ══════════════════════════════════════════════════════════
    section("S5 单字段失败不中断整卷（状态必须 PARTIAL）")

    p5 = make_paper("S5 卷")
    make_item(p5["id"], seq=1)
    use_echo([{"spans": []}, {"spans": []}])

    calls = {"n": 0}

    def flaky(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            from apps.common.exceptions import ErrorCode, ZfError
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR, detail="模拟：选项被删")
        return real_proofread(**kw)

    import apps.exam.proofread as proofread_mod
    orig_fn = proofread_mod.proofread
    proofread_mod.proofread = flaky
    try:
        r = c.post(f"{PAPERS}{p5['id']}/proofread/", {}, format="json")
    finally:
        proofread_mod.proofread = orig_fn

    check("整卷仍然 200（一个字段失败不该让整卷停摆）",
          r.status_code == 200, r.content[:200])
    s5 = data(r)["summary"]
    check("失败 1 个字段", s5["fields_failed"] == 1, str(s5["fields_failed"]))
    check("另外 2 个照常处理完", s5["fields_done"] == 2, str(s5["fields_done"]))
    check("★ 三项相加等于总数",
          s5["fields_done"] + s5["fields_failed"] + s5["fields_unavailable"]
          == s5["fields_total"],
          f'{s5["fields_done"]}+{s5["fields_failed"]}+'
          f'{s5["fields_unavailable"]} vs {s5["fields_total"]}')
    run5 = TaskRun.objects.get(pk=data(r)["run_id"])
    check("有失败 → PARTIAL（不是 SUCCESS）",
          run5.status == TaskRunStatus.PARTIAL, run5.status)
    check("凭据里写了失败原因", "出错" in (run5.error or ""), (run5.error or "")[:80])

    # ── 校对不可用单独计数 ──
    p5b = make_paper("S5b 卷")
    make_item(p5b["id"], seq=1)
    use_echo([{"spans": []}, {"spans": []}])

    def half_dead(**kw):
        if kw.get("field") == "stem":
            return {
                "item_id": kw["item"].id, "field": "stem",
                "status": "UNAVAILABLE", "spans": [],
                "error": "模拟：本次校对不可用",
                "cost_yuan": 0.0, "truncated": False,
            }
        return real_proofread(**kw)

    proofread_mod.proofread = half_dead
    try:
        r = c.post(f"{PAPERS}{p5b['id']}/proofread/", {}, format="json")
    finally:
        proofread_mod.proofread = orig_fn

    s5b = data(r)["summary"]
    check("不可用单独计数 1", s5b["fields_unavailable"] == 1,
          str(s5b["fields_unavailable"]))
    check("★ 不可用不算「处理完」", s5b["fields_done"] == 2,
          str(s5b["fields_done"]))
    run5b = TaskRun.objects.get(pk=data(r)["run_id"])
    check("不可用也判 PARTIAL", run5b.status == TaskRunStatus.PARTIAL, run5b.status)

    # ══════════════════════════════════════════════════════════
    section("S6 列表：按题分组 + 过期现算 + 只看最新一批")

    p6 = make_paper("S6 卷", item_count=2)
    make_item(p6["id"], seq=1)
    make_item(p6["id"], seq=2)
    use_echo([
        {"spans": [span_of(STEM, "未端", "末端")]},
        {"spans": []}, {"spans": []},
        {"spans": [span_of(STEM, "未端", "末端")]},
        {"spans": []}, {"spans": []},
    ])
    c.post(f"{PAPERS}{p6['id']}/proofread/", {}, format="json")

    r = c.get(f"{PAPERS}{p6['id']}/proofread/suggestions/")
    l6 = data(r)
    check("列表 200", r.status_code == 200, str(r.status_code))
    check("2 条建议、2 道题各一条",
          l6["total"] == 2 and len(l6["items"]) == 2,
          f'{l6["total"]}/{len(l6["items"])}')
    check("初始没有过期", l6["stale"] == 0, str(l6["stale"]))

    # 手改第 1 题的题干 → 那条建议应被标成过期（现算）
    target = ExamItem.objects.filter(paper_id=p6["id"], seq=1).first()
    target.stem_text = "老师手改过的一句话。"
    target.save(update_fields=["stem_text"])

    l6b = data(c.get(f"{PAPERS}{p6['id']}/proofread/suggestions/"))
    check("手改原文后 1 条被标过期", l6b["stale"] == 1, str(l6b["stale"]))
    stale_rows = [s for b in l6b["items"] for s in b["suggestions"] if s["is_stale"]]
    check("过期的是题干那条",
          len(stale_rows) == 1 and stale_rows[0]["field"] == "stem",
          str([(s["field"], s["is_stale"]) for s in stale_rows]))
    check("过期只是标记，状态仍是待处理",
          stale_rows[0]["status"] == "PENDING", stale_rows[0]["status"])

    # ── 再校一遍：列表只出最新批次 ──
    # ★ 第 1 题题干已被手改，现在给它建议会**立刻过期**；
    #   所以这一批把唯一条建议放在第 2 题（原文未动）上，
    #   这样「只看最新批次」这条判据不会被过期标记混进来。
    #   字段顺序：题1 stem / 题1 option:A / 题1 answer /
    #             题2 stem / 题2 option:A / 题2 answer
    use_echo([
        {"spans": []}, {"spans": []}, {"spans": []},
        {"spans": [span_of(STEM, "未端", "末端")]},
        {"spans": []}, {"spans": []},
    ])
    r = c.post(f"{PAPERS}{p6['id']}/proofread/", {}, format="json")
    run6b = data(r)["run_id"]
    l6c = data(c.get(f"{PAPERS}{p6['id']}/proofread/suggestions/"))
    check("默认只看最新批次", l6c["run_id"] == run6b, str(l6c["run_id"]))
    check("最新批次只有 1 条", l6c["total"] == 1, str(l6c["total"]))
    check("★ 旧批次仍在库里（历史要留）",
          ExamProofreadSuggestion.objects.filter(paper_id=p6["id"]).count() == 3,
          str(ExamProofreadSuggestion.objects.filter(
              paper_id=p6["id"]).count()))
    l6d = data(c.get(f"{PAPERS}{p6['id']}/proofread/suggestions/?run_id=0"))
    check("run_id=0 → 不看批次，三批全出", l6d["total"] == 3, str(l6d["total"]))

    # ══════════════════════════════════════════════════════════
    section("S7 采纳：改原文 + 审计一条 + 幂等")

    p7 = make_paper("S7 卷")
    item7 = make_item(p7["id"], seq=1)
    use_echo([{"spans": [span_of(STEM, "未端", "末端")]}, {"spans": []}, {"spans": []}])
    c.post(f"{PAPERS}{p7['id']}/proofread/", {}, format="json")
    sug7 = ExamProofreadSuggestion.objects.filter(
        paper_id=p7["id"], field="stem").first()
    check("拿到 1 条题干建议", sug7 is not None)

    r = c.post(f"/api/v1/exams/suggestions/{sug7.id}/adopt/", {}, format="json")
    check("采纳 200", r.status_code == 200, r.content[:200])
    check("返回改后文本", data(r)["text"] == FIXED, str(data(r))[:120])

    db7 = ExamItem.objects.get(pk=item7["id"])
    check("原文被改成正确写法", db7.stem_text == FIXED, db7.stem_text)
    check("★ 留痕记的是录入原文", db7.ai_applied["stem"]["before"] == STEM,
          str(db7.ai_applied.get("stem")))
    sug7.refresh_from_db()
    check("建议状态 → 已采纳", sug7.status == ExamSuggestionStatus.ADOPTED,
          sug7.status)

    mine7 = AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item7["id"])
    check("★ 这道题上只有一条审计", mine7.count() == 1, str(mine7.count()))

    # ── 重复采纳 ──
    r = c.post(f"/api/v1/exams/suggestions/{sug7.id}/adopt/", {}, format="json")
    check("重复采纳 200", r.status_code == 200, str(r.status_code))
    check("重复采纳标记 already", data(r)["already"] is True, str(data(r))[:120])
    db7.refresh_from_db()
    check("★★ before 没被第二次采纳覆盖", db7.ai_applied["stem"]["before"] == STEM,
          str(db7.ai_applied.get("stem")))
    check("★ 审计仍是 1 条（没多记）", mine7.count() == 1, str(mine7.count()))

    # ── 过期建议采纳必须 409，且不动文本 ──
    p7b = make_paper("S7b 卷")
    item7b = make_item(p7b["id"], seq=1)
    use_echo([{"spans": [span_of(STEM, "未端", "末端")]}, {"spans": []}, {"spans": []}])
    c.post(f"{PAPERS}{p7b['id']}/proofread/", {}, format="json")
    sug7b = ExamProofreadSuggestion.objects.filter(
        paper_id=p7b["id"], field="stem").first()
    db7b = ExamItem.objects.get(pk=item7b["id"])
    db7b.stem_text = "老师手改过的一句话。"
    db7b.save(update_fields=["stem_text"])

    r = c.post(f"/api/v1/exams/suggestions/{sug7b.id}/adopt/", {}, format="json")
    check("过期建议 → 409", r.status_code == 409, str(r.status_code))
    db7b.refresh_from_db()
    check("★ 文本一个字都没被写", db7b.stem_text == "老师手改过的一句话。",
          db7b.stem_text)
    sug7b.refresh_from_db()
    check("采纳失败不改建议状态", sug7b.status == ExamSuggestionStatus.PENDING,
          sug7b.status)

    # ══════════════════════════════════════════════════════════
    section("S8 忽略：不改原文、不记审计")

    p8 = make_paper("S8 卷")
    item8 = make_item(p8["id"], seq=1)
    use_echo([{"spans": [span_of(STEM, "未端", "末端")]}, {"spans": []}, {"spans": []}])
    c.post(f"{PAPERS}{p8['id']}/proofread/", {}, format="json")
    sug8 = ExamProofreadSuggestion.objects.filter(
        paper_id=p8["id"], field="stem").first()

    r = c.post(f"/api/v1/exams/suggestions/{sug8.id}/ignore/", {}, format="json")
    check("忽略 200", r.status_code == 200, str(r.status_code))
    check("状态 → 已忽略", data(r)["status"] == ExamSuggestionStatus.IGNORED,
          str(data(r)))
    db8 = ExamItem.objects.get(pk=item8["id"])
    check("原文没变", db8.stem_text == STEM, db8.stem_text)
    check("没有留痕（没采纳过）", not db8.ai_applied, str(db8.ai_applied))
    check("★ 没记审计（忽略不是「改了原文」）",
          AuditLog.objects.filter(
              action=AuditAction.EXAM_ITEM_AI_APPLY,
              target_id=item8["id"]).count() == 0)

    # ══════════════════════════════════════════════════════════
    section("S9 越权与参数校验")

    check("别机构投递 → 404",
          oc.post(f"{PAPERS}{p7['id']}/proofread/", {},
                  format="json").status_code == 404)
    check("别机构列表 → 404",
          oc.get(f"{PAPERS}{p7['id']}/proofread/suggestions/").status_code == 404)
    check("别机构采纳 → 404",
          oc.post(f"/api/v1/exams/suggestions/{sug8.id}/adopt/", {},
                  format="json").status_code == 404)
    check("别机构忽略 → 404",
          oc.post(f"/api/v1/exams/suggestions/{sug8.id}/ignore/", {},
                  format="json").status_code == 404)
    check("★ 原文一字未动", ExamItem.objects.get(
        pk=item8["id"]).stem_text == STEM)

    r = c.get(f"{PAPERS}{p6['id']}/proofread/suggestions/?status=PENDDING")
    check("status 拼错 → 400（不是静默空列表）", r.status_code == 400,
          str(r.status_code))
    r = c.post(f"{PAPERS}99999999/proofread/", {}, format="json")
    check("不存在的卷 → 404", r.status_code == 404, str(r.status_code))
    check("不存在的建议 → 404",
          c.post("/api/v1/exams/suggestions/99999999/adopt/", {},
                 format="json").status_code == 404)

    # ══════════════════════════════════════════════════════════
    section("S10 余额为 0 → 402（不许变成「N 个字段出错」）")

    from apps.billing.models import CreditAccount

    p10 = make_paper("S10 卷")
    make_item(p10["id"], seq=1)
    CreditAccount.objects.filter(
        org_id=org.id, user_id=teacher.id).update(balance=0)

    before10 = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=org.id).count()
    r = c.post(f"{PAPERS}{p10['id']}/proofread/", {}, format="json")
    check("余额 0 → 402", r.status_code == 402, str(r.status_code))
    msg10 = r.json().get("message") or ""
    check("★ 说清是余额为 0（不是「校对失败」）", "积分余额为 0" in msg10,
          msg10[:120])
    after10 = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=org.id).count()
    check("★ 余额不足不留任务凭据", after10 == before10,
          f"{before10} → {after10}")
    check("★ 一个字段都没扫（不是跑了 N 次才失败）",
          ExamProofreadSuggestion.objects.filter(paper_id=p10["id"]).count() == 0)


if __name__ == "__main__":
    sys.exit(main())
