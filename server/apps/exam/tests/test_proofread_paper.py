"""真题整卷校对（P1-3）· 单测。

★★ 这一组守的是「批量放大」带来的新后果。

   单字段校对出错，老师当场看得见（一条建议、一个面板）。
   整卷校对出错，错法是**数量级**的：

| 断言 | 不守住会怎样 |
|---|---|
| 上限超了必须拒绝，不许截断 | 界面说「校对完成」，其实后 10 题一个字没看，老师据此标 `verified=True` |
| 空字段不占上限 | 只录了题干的 25 题卷被算成 125 个字段，白撞上限 |
| 单字段失败不中断整卷 | 一个选项被删，其余 39 题一条建议都拿不到 |
| 校对不可用要单独计数 | 100 个字段全 UNAVAILABLE，界面显示「没发现问题」 |
| 建议必须落库（不是塞任务结果） | 任务凭据被 `prune_task_runs` 清了，建议跟着消失 |
| 采纳走单字段那条链路 | 整卷采纳绕过「过期 409 / 动数字 400」两道闸门，改的正是原文 |
| 重复采纳必须幂等 | 第二次调用把 `ai_applied.before` 覆盖成已改文本，原文永久丢失 |
| 忽略不改原文、不记审计 | 采纳率分母被抹掉，「提 10 条采纳 3 条」变成「提 3 条」 |
| 列表只看最新一批 | 重新校一遍后界面出现新旧两批，几乎条条重复 |
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.audit.models import AuditAction, AuditLog
from apps.common.models import TaskKind, TaskRun, TaskRunStatus
from apps.exam.models import (
    ExamItem,
    ExamProofreadSuggestion,
    ExamSuggestionStatus,
)
from apps.knowledge.models import Course
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db

PAPERS = "/api/v1/exams/papers/"

#: 带「末/未」形近错的题干。**刻意不含数字与单位**：这样「字形定位」
#: 能独立于「受保护 token」那条判据被验证。
STEM = "拧紧螺母后，螺纹未端不得露出被连接件表面。"
FIXED = "拧紧螺母后，螺纹末端不得露出被连接件表面。"
OPTION_A = "螺纹未端齐平"
ANSWER = "螺纹末端应与螺母端面齐平。"


# ══════════════════════════════════════════════════════════════
#  夹具
# ══════════════════════════════════════════════════════════════


@pytest.fixture()
def echo():
    """替换全局 echo provider（进程级全局，必须还原）。"""
    from apps.ai.providers import EchoProvider, get_provider, register

    old = get_provider("echo")
    installed: list = []

    def install(script):
        p = EchoProvider(script=script)
        register(p)
        installed.append(p)
        return p

    yield install
    register(old)


def _make_world(name: str = "柳市职校"):
    from apps.billing.services import grant_to_user

    org = Org.objects.create(name=name, type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    teacher = User.objects.create_user(
        username=f"pp-{org.id}", password="x", org=org,
        real_name="王老师", role=Role.TEACHER,
    )
    grant_to_user(
        org_id=org.id, user_id=teacher.id, amount=1000, period="2026-10",
    )
    c = APIClient()
    c.force_authenticate(user=teacher)
    return {"org": org, "course": course, "teacher": teacher, "c": c}


@pytest.fixture()
def world():
    return _make_world()


def _make_paper(world, *, title: str = "2024 学年期末", items: int = 1):
    r = world["c"].post(PAPERS, {
        "course_id": world["course"].id,
        "title": title,
        "exam_type": "SCHOOL",
        "year": 2024,
        "item_count": items,
    }, format="json")
    assert r.status_code == 201, r.content
    return r.json()["data"]


def _make_item(world, paper_id: int, seq: int = 1, **kw):
    payload = {
        "seq": seq,
        "question_type": "SINGLE_CHOICE",
        "stem_text": STEM,
        "options": [{"label": "A", "text": OPTION_A}],
        "answer_text": ANSWER,
    }
    payload.update(kw)
    r = world["c"].post(f"{PAPERS}{paper_id}/items/", payload, format="json")
    assert r.status_code == 201, r.content
    return r.json()["data"]


def _span(text: str, before: str, after: str, kind: str = "GLYPH") -> dict:
    i = text.index(before)
    return {
        "start": i, "end": i + len(before),
        "before": before, "after": after,
        "kind": kind, "reason": "形近字", "confidence": 0.9,
    }


def _dispatch(world, paper_id: int):
    return world["c"].post(
        f"{PAPERS}{paper_id}/proofread/", {}, format="json")


def _suggestions(world, paper_id: int, **params):
    return world["c"].get(
        f"{PAPERS}{paper_id}/proofread/suggestions/", params)


# ══════════════════════════════════════════════════════════════
#  【一】范围与上限
# ══════════════════════════════════════════════════════════════


def test_field_plan_skips_empty_fields(world):
    """空字段不进计划 —— 否则「只录了题干的卷子」会白撞上限。"""
    from apps.exam.models import ExamPaper
    from apps.exam.services import ExamProofreadService

    paper = _make_paper(world, items=2)
    # 第 1 题：题干 + 选项 A + 答案 = 3 个非空字段
    _make_item(world, paper["id"], seq=1)
    # 第 2 题：只有题干，答案与解析都空
    _make_item(world, paper["id"], seq=2, options=[], answer_text="",
               analysis_text="")

    plan = ExamProofreadService.field_plan(
        ExamPaper.objects.get(pk=paper["id"]))
    by_seq = {p["item"].seq: p["fields"] for p in plan}
    assert by_seq[1] == ["stem", "option:A", "answer"]
    assert by_seq[2] == ["stem"]
    assert ExamProofreadService.count_fields(
        ExamPaper.objects.get(pk=paper["id"])) == 4


def test_dispatch_rejects_paper_without_content(world):
    """一道题都没录 → 400，且**不建任务凭据**。

    ★ 先建凭据再抛异常会留一条永远 FAILED 的幽灵任务，
      老师每次打开任务列表都看到「整卷校对·失败」。
    """
    paper = _make_paper(world)
    before = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=world["org"].id).count()

    r = _dispatch(world, paper["id"])
    assert r.status_code == 400, r.content
    assert "可校对的内容" in r.json()["message"]

    after = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=world["org"].id).count()
    assert after == before, "拒绝的请求不该留下任务凭据"


def test_dispatch_rejects_over_limit(world, monkeypatch):
    """超上限 → 400，且**不许悄悄截断**。

    把上限临时压到 1，这样「3 个字段」的卷子就能触发。
    """
    from apps.exam import services as exam_services

    monkeypatch.setattr(exam_services, "MAX_FIELDS_PER_RUN", 1)

    paper = _make_paper(world)
    _make_item(world, paper["id"])

    r = _dispatch(world, paper["id"])
    assert r.status_code == 400, r.content
    msg = r.json()["message"]
    assert "超过单次上限" in msg
    # ★ 必须报出真实字段数 —— 「请分卷录入」这种话对不上数就没有指导意义
    assert "3" in msg


# ══════════════════════════════════════════════════════════════
#  【二】执行：落建议、失败不中断
# ══════════════════════════════════════════════════════════════


def test_dispatch_rejects_when_balance_is_zero(world, echo):
    """余额为 0 → 402，且**不建任务凭据**。

    ★ 这条守的是真机第一次跑撞出来的那个坑：
      整卷校对逐字段扣积分。不做预检的后果是「建一条凭据 →
      N 个字段挨个失败 → 凭据上写 N 个字段出错」，
     老师看不出这是没钱还是模型坏了，而两者的处置完全不同
      （充值 vs 报障）。
    """
    from apps.billing.models import CreditAccount

    paper = _make_paper(world, items=1)
    _make_item(world, paper["id"])
    CreditAccount.objects.filter(
        org_id=world["org"].id, user_id=world["teacher"].id,
    ).update(balance=0)

    before = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=world["org"].id).count()
    r = _dispatch(world, paper["id"])

    assert r.status_code == 402, r.content
    assert "积分余额为 0" in r.json()["message"], r.json()["message"]
    after = TaskRun.objects.filter(
        kind=TaskKind.EXAM_PROOFREAD, org_id=world["org"].id).count()
    assert after == before, "余额不足不该留下任务凭据"


def test_paper_run_stores_suggestions(world, echo):
    """inline 模式直接跑完：建议落库、计数与库里的行数一致。"""
    paper = _make_paper(world, items=1)
    item = _make_item(world, paper["id"])

    # 字段顺序：stem → option:A → answer
    echo([
        {"spans": [_span(STEM, "未端", "末端")]},
        {"spans": [_span(OPTION_A, "未端", "末端")]},
        {"spans": []},
    ])

    r = _dispatch(world, paper["id"])
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["queued"] is False

    summary = data["summary"]
    assert summary["fields_total"] == 3
    assert summary["fields_done"] == 3
    assert summary["suggestion_count"] == 2
    assert summary["glyph"] == 2 and summary["content"] == 0
    assert summary["items_hit"] == 1

    # ★ 断言限定到**这套卷**，不用全局 count（活库里有别的批次）
    rows = ExamProofreadSuggestion.objects.filter(paper_id=paper["id"])
    assert rows.count() == summary["suggestion_count"]
    assert set(rows.values_list("field", flat=True)) == {"stem", "option:A"}
    assert set(rows.values_list("status", flat=True)) == {"PENDING"}

    run = TaskRun.objects.get(pk=data["run_id"])
    assert run.kind == TaskKind.EXAM_PROOFREAD
    assert run.biz_type == "exam_paper" and run.biz_id == paper["id"]
    assert run.total == 3 and run.done == 3
    assert run.status == TaskRunStatus.SUCCESS


def test_single_field_failure_does_not_stop_paper(world, echo, monkeypatch):
    """第 1 个字段抛异常，后 2 个字段照样跑完。"""
    from apps.common.exceptions import ErrorCode, ZfError
    from apps.exam import proofread as proofread_mod

    paper = _make_paper(world, items=1)
    _make_item(world, paper["id"])
    echo([{"spans": []}, {"spans": []}])

    real = proofread_mod.proofread
    calls = {"n": 0}

    def flaky(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR, detail="模拟：选项被删")
        return real(**kw)

    monkeypatch.setattr(proofread_mod, "proofread", flaky)

    r = _dispatch(world, paper["id"])
    assert r.status_code == 200, r.content
    summary = r.json()["data"]["summary"]

    assert summary["fields_total"] == 3
    assert summary["fields_failed"] == 1
    assert summary["fields_done"] == 2
    assert summary["failed"][0]["error"].startswith("模拟")

    run = TaskRun.objects.get(pk=r.json()["data"]["run_id"])
    # ★ 有字段失败 → PARTIAL，不是 SUCCESS。
    #   报 SUCCESS 会让老师以为整卷都校过了。
    assert run.status == TaskRunStatus.PARTIAL
    assert run.failed == 1
    assert "1 个字段出错" in (run.error or "")


def test_unavailable_field_counted_separately(world, echo, monkeypatch):
    """某个字段校对不可用 → 记 `fields_unavailable`，**不是**「没发现问题」。

    ★ 不用 `ProviderTimeout` 来构造这个场景：编排层对**网络类**失败会自动
      重试一次，重试会消费掉 `echo` 脚本里的下一条，于是「本意是让这个字段
      失败」变成了「第二个字段成功」，断言看着红、其实测的是别的东西。
      这里直接让 `proofread()` 对这一字段返回 `UNAVAILABLE`，
      它才是「上游编排给出不可用」的**契约出口**（不管内部是超时还是无候选）。
    """
    from apps.exam import proofread as proofread_mod

    paper = _make_paper(world, items=1)
    _make_item(world, paper["id"])
    echo([{"spans": []}, {"spans": []}])

    real = proofread_mod.proofread

    def half_dead(**kw):
        if kw.get("field") == "stem":
            return {
                "item_id": kw["item"].id, "field": "stem",
                "status": "UNAVAILABLE", "spans": [],
                "error": "模拟：本次校对不可用",
                "cost_yuan": 0.0, "truncated": False,
            }
        return real(**kw)

    monkeypatch.setattr(proofread_mod, "proofread", half_dead)

    r = _dispatch(world, paper["id"])
    assert r.status_code == 200, r.content
    summary = r.json()["data"]["summary"]
    assert summary["fields_unavailable"] == 1
    # ★ 另外两个字段照常处理完 —— 不可用不等于整卷停摆
    assert summary["fields_done"] == 2
    assert summary["fields_failed"] == 0
    assert summary["suggestion_count"] == 0

    run = TaskRun.objects.get(pk=r.json()["data"]["run_id"])
    assert run.status == TaskRunStatus.PARTIAL
    assert "校对不可用" in (run.error or "")


# ══════════════════════════════════════════════════════════════
#  【三】列表：分组、过期标记、只看最新一批
# ══════════════════════════════════════════════════════════════


def test_suggestion_list_groups_by_item_and_flags_stale(world, echo):
    paper = _make_paper(world, items=2)
    _make_item(world, paper["id"], seq=1)
    _make_item(world, paper["id"], seq=2)
    echo([
        {"spans": [_span(STEM, "未端", "末端")]},
        {"spans": []}, {"spans": []},
        {"spans": [_span(STEM, "未端", "末端")]},
        {"spans": []}, {"spans": []},
    ])
    assert _dispatch(world, paper["id"]).status_code == 200

    r = _suggestions(world, paper["id"])
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert {i["seq"] for i in data["items"]} == {1, 2}
    assert data["stale"] == 0
    for bucket in data["items"]:
        assert bucket["suggestions"][0]["kind"] == "GLYPH"
        assert bucket["suggestions"][0]["is_stale"] is False

    # ★ 手改原文后，这条建议必须被标成过期（**现算**，不是存状态）
    item = ExamItem.objects.filter(paper_id=paper["id"], seq=1).first()
    item.stem_text = "老师手改过的一句话。"
    item.save(update_fields=["stem_text"])

    r = _suggestions(world, paper["id"])
    data = r.json()["data"]
    assert data["stale"] == 1
    stale = [s for b in data["items"] for s in b["suggestions"]
             if s["is_stale"]]
    assert len(stale) == 1 and stale[0]["field"] == "stem"


def test_list_returns_latest_run_only(world, echo):
    """重新校一遍之后，界面只看到最新那批。"""
    paper = _make_paper(world, items=1)
    _make_item(world, paper["id"])

    echo([{"spans": [_span(STEM, "未端", "末端")]}, {"spans": []}, {"spans": []}])
    first = _dispatch(world, paper["id"]).json()["data"]
    echo([{"spans": [_span(STEM, "未端", "末端")]}, {"spans": []}, {"spans": []}])
    second = _dispatch(world, paper["id"]).json()["data"]
    assert first["run_id"] != second["run_id"]

    r = _suggestions(world, paper["id"])
    data = r.json()["data"]
    assert data["run_id"] == second["run_id"]
    assert data["total"] == 1

    # 库里两批都在（历史要留）
    assert ExamProofreadSuggestion.objects.filter(
        paper_id=paper["id"]).count() == 2

    # ★ `run_id=0` = 不看批次，两批都出
    r = _suggestions(world, paper["id"], run_id=0)
    assert r.json()["data"]["total"] == 2


def test_list_rejects_bad_status_value(world):
    """`status` 拼错必须 400，不能静默返回空列表。"""
    paper = _make_paper(world, items=1)
    _make_item(world, paper["id"])
    r = _suggestions(world, paper["id"], status="PENDDING")
    assert r.status_code == 400, r.content


# ══════════════════════════════════════════════════════════════
#  【四】采纳与忽略
# ══════════════════════════════════════════════════════════════


def _one_suggestion(world, echo) -> tuple[dict, ExamProofreadSuggestion]:
    paper = _make_paper(world, items=1)
    _make_item(world, paper["id"])
    echo([{"spans": [_span(STEM, "未端", "末端")]}, {"spans": []}, {"spans": []}])
    assert _dispatch(world, paper["id"]).status_code == 200
    sug = ExamProofreadSuggestion.objects.filter(
        paper_id=paper["id"], field="stem").first()
    assert sug is not None
    return paper, sug


def test_adopt_changes_text_and_marks_status(world, echo):
    paper, sug = _one_suggestion(world, echo)

    r = world["c"].post(f"/api/v1/exams/suggestions/{sug.id}/adopt/", {},
                        format="json")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["already"] is False
    assert data["text"] == FIXED

    item = ExamItem.objects.get(pk=sug.item_id)
    assert item.stem_text == FIXED

    sug.refresh_from_db()
    assert sug.status == ExamSuggestionStatus.ADOPTED

    # ★ 留痕 + 审计都限定到**这道题**
    assert item.ai_applied["stem"]["before"] == STEM
    mine = AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item.id)
    assert mine.count() == 1


def test_adopt_is_idempotent(world, echo):
    """重复采纳：不再改原文、不再记审计、`before` 不被覆盖。

    ★ 这条守的是「真题原文永久丢失」——`ai_applied.before` 一旦被
      第二次调用覆盖成已改文本，「录入时的原文是什么」就再也答不上来。
    """
    _, sug = _one_suggestion(world, echo)

    first = world["c"].post(f"/api/v1/exams/suggestions/{sug.id}/adopt/", {},
                            format="json")
    assert first.status_code == 200

    second = world["c"].post(f"/api/v1/exams/suggestions/{sug.id}/adopt/", {},
                             format="json")
    assert second.status_code == 200, second.content
    assert second.json()["data"]["already"] is True

    item = ExamItem.objects.get(pk=sug.item_id)
    assert item.stem_text == FIXED
    assert item.ai_applied["stem"]["before"] == STEM, "原文被第二次采纳覆盖了"

    mine = AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item.id)
    assert mine.count() == 1, "重复采纳多记了一条审计"


def test_adopt_rejects_stale_suggestion(world, echo):
    """原文被手改过 → 采纳 409，一个字都不许写。"""
    paper, sug = _one_suggestion(world, echo)

    item = ExamItem.objects.get(pk=sug.item_id)
    item.stem_text = "老师手改过的一句话。"
    item.save(update_fields=["stem_text"])

    r = world["c"].post(f"/api/v1/exams/suggestions/{sug.id}/adopt/", {},
                        format="json")
    assert r.status_code == 409, r.content

    item.refresh_from_db()
    assert item.stem_text == "老师手改过的一句话。"
    sug.refresh_from_db()
    assert sug.status == ExamSuggestionStatus.PENDING, "采纳失败不该改状态"


def test_ignore_keeps_text_and_writes_no_audit(world, echo):
    _, sug = _one_suggestion(world, echo)

    r = world["c"].post(f"/api/v1/exams/suggestions/{sug.id}/ignore/", {},
                        format="json")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["status"] == ExamSuggestionStatus.IGNORED

    item = ExamItem.objects.get(pk=sug.item_id)
    assert item.stem_text == STEM
    assert not item.ai_applied
    assert AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item.id).count() == 0


# ══════════════════════════════════════════════════════════════
#  【五】越权
# ══════════════════════════════════════════════════════════════


def test_other_org_cannot_see_or_adopt(world, echo):
    """别机构：投递 404、列表 404、采纳 404、忽略 404。"""
    paper, sug = _one_suggestion(world, echo)
    other = _make_world("别的学校")

    assert _dispatch(other, paper["id"]).status_code == 404
    assert _suggestions(other, paper["id"]).status_code == 404
    assert other["c"].post(
        f"/api/v1/exams/suggestions/{sug.id}/adopt/", {},
        format="json").status_code == 404
    assert other["c"].post(
        f"/api/v1/exams/suggestions/{sug.id}/ignore/", {},
        format="json").status_code == 404

    # 原文一字未动
    assert ExamItem.objects.get(pk=sug.item_id).stem_text == STEM
