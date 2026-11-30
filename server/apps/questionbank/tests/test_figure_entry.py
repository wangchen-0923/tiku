"""配图入口（A33 / A34）· 单测。

守三类「不报错的错」
====================

1. **「谁确认的」丢了**：`FigureService.handle_action` 只把 `operator_id`
   交给 `confirm_figure`，而写 `confirmed_by` 的是 `img.confirm(user=operator)`。
   于是经 HTTP 确认的配图，确认人一列**永远是空** —— 而「这张图谁看过」
   正是事后追责与批量确认抽检的唯一依据。

2. **换图之后 `ref_count` 没跟着动**：`delete_asset()` 的「有引用就拒删」
   铁律完全靠这个计数。换图时要「新 asset +1、旧 asset -1」，
   漏了任何一半，铁律对配图就形同虚设，已发布试卷的图会变成死链。

3. **批量确认不留证**：`viewed_seconds / 图数 < 2s` 是判断「老师有没有真看」
   的唯一信号。只算不存，事后没有任何依据说这批图被看过。

★ 这三类的共同点是**没有异常、没有日志**，只能靠断言守住。
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.common.constants import QuestionStatus, QuestionType
from apps.media.models import Asset
from apps.org.models import Org, OrgType
from apps.questionbank.models import (
    FigureConfirmMethod,
    FigureReviewStatus,
    Question,
    QuestionBank,
    QuestionBankKind,
    QuestionImage,
)
from apps.questionbank.services import MAX_BATCH_CONFIRM, FigureService

pytestmark = pytest.mark.django_db

FIGURES = "/api/v1/questions/figures/"
BATCH = "/api/v1/questions/figures/batch-confirm/"


# ══════════════════════════════════════════════════════════════
#  夹具
# ══════════════════════════════════════════════════════════════


def _org(name: str = "柳市职校") -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _teacher(org: Org, username: str = "fig-t1") -> User:
    """取（或建）测试教师。

    ★ 改成幂等是因为 `_question()` 也要用它 —— 而 `_question()` 在
      fixture 与用例里都会被调，`create_user` 第二次会撞 username 唯一约束。
    """
    u = User.objects.filter(username=username).first()
    if u is not None:
        return u
    return User.objects.create_user(
        username=username, password="x", org=org,
        real_name="王老师", role=Role.TEACHER,
    )


def _question(org: Org, stem: str = "如图所示，该机构属于（）。",
              created_by: User | None = None) -> Question:
    # ★ `get_or_create`：`question_bank` 上有唯一约束
    #   `(org, kind, name)`，同一个 org 建第二道题时会撞上。
    bank, _ = QuestionBank.objects.get_or_create(
        org=org, kind=QuestionBankKind.PRIVATE, name="默认私有库")
    return Question.objects.create(
        org=org, bank=bank, subject="JXJC",
        type=QuestionType.SINGLE_CHOICE,
        stem_html=f"<p>{stem}</p>", stem_text=stem,
        stem_hash=f"h-{stem}-{org.id}",
        status=QuestionStatus.APPROVED,
        # ★★ 必须带 `created_by`：2026-11-22 起「题目只有创建者能改」
        #   （`assert_content_writable`）。以前这里造的是无主题，
        #   教师一 PATCH 就 403 —— 而测试断言的是 200。
        #   无主题现在的语义是「历史公共数据，谁都不能改」，不是「谁都能改」。
        created_by=created_by or _teacher(org),
    )


def _asset(org: Org, tag: str) -> Asset:
    """建一行 asset 元数据。

    ★ 刻意不走 `MediaService.upload_directly()`：那会往磁盘写真实文件，
      事务回滚救不了文件。这里要验的也正是元数据层（`ref_count`）。
    """
    return Asset.objects.create(
        org=org, kind="QUESTION_FIGURE",
        oss_key=f"zf/{org.id}/QUESTION_FIGURE/2026/10/{tag}.png",
        mime="image/png", byte_size=2048,
        width=800, height=600, dpi=150, ref_count=0,
    )


def _attach(q: Question, a: Asset, **kw) -> QuestionImage:
    from apps.questionbank.services import QuestionService

    return QuestionService.attach_figure(
        org_id=q.org_id, question_id=q.id, asset_id=a.id, **kw)


@pytest.fixture()
def world():
    org = _org()
    teacher = _teacher(org)
    c = APIClient()
    c.force_authenticate(user=teacher)
    q = _question(org, created_by=teacher)
    q.refresh_from_db()
    return {"org": org, "teacher": teacher, "c": c, "q": q}


# ══════════════════════════════════════════════════════════════
#  A33 · 挂图端点（此前唯一入口是建题时带图）
# ══════════════════════════════════════════════════════════════


def test_attach_endpoint_creates_pending(world):
    """挂图端点：新图必须是 PENDING，且题目的计数立刻同步。"""
    a = _asset(world["org"], "attach")

    r = world["c"].post(
        f"/api/v1/questions/{world['q'].id}/figures/",
        {"asset_id": a.id, "attach_point": "STEM"}, format="json")
    assert r.status_code == 201, r.content
    data = r.json()["data"]
    assert data["review_status"] == FigureReviewStatus.PENDING

    img = QuestionImage.objects.get(pk=data["id"])
    world["q"].refresh_from_db()
    assert img.review_status == FigureReviewStatus.PENDING
    assert world["q"].has_figure is True
    assert world["q"].figure_count == 1
    # ★ 挂图不是确认：这一关不能替老师跳过
    assert img.confirmed_by_id is None


def test_attach_rejects_foreign_asset(world):
    """别的机构的 asset 挂不上（404，不是 400 —— 不确认它存在）。"""
    other = _org("别的学校")
    a = _asset(other, "foreign")

    r = world["c"].post(
        f"/api/v1/questions/{world['q'].id}/figures/",
        {"asset_id": a.id}, format="json")
    assert r.status_code == 404, r.content


def test_attach_rejects_bad_attach_point(world):
    """`attach_point` 白名单：写 `OPTION_Z` 必须 400，不能静默存进去。"""
    a = _asset(world["org"], "badpoint")
    r = world["c"].post(
        f"/api/v1/questions/{world['q'].id}/figures/",
        {"asset_id": a.id, "attach_point": "OPTION_Z"}, format="json")
    assert r.status_code == 400, r.content


def test_detach_releases_ref_and_soft_deletes(world):
    """解挂：引用计数回落 + 软删（历史卷面快照还要按 asset 找回原图）。"""
    a = _asset(world["org"], "detach")
    img = _attach(world["q"], a)
    a.refresh_from_db()
    assert a.ref_count == 1, "挂图必须同时加一次引用"

    r = world["c"].post(f"{FIGURES}{img.id}/detach/", {}, format="json")
    assert r.status_code == 200, r.content

    a.refresh_from_db()
    assert a.ref_count == 0, "解挂必须释放那次引用"
    img.refresh_from_db()
    assert img.deleted_at is not None, "解挂是软删，不能物理删"
    world["q"].refresh_from_db()
    assert world["q"].figure_count == 0


# ══════════════════════════════════════════════════════════════
#  A33 · 「谁确认的」必须落下（回归：修之前 confirmed_by 恒为空）
# ══════════════════════════════════════════════════════════════


def test_http_confirm_writes_confirmed_by(world):
    """★ 经 HTTP 确认必须写 `confirmed_by`。

    修之前 `handle_action` 只传 `operator_id`，而 `confirm()` 读的是
    `user=operator` —— 于是确认人恒为 None。这条断言就是那个缺陷的护栏。
    """
    a = _asset(world["org"], "confirm")
    img = _attach(world["q"], a)

    r = world["c"].post(
        f"{FIGURES}{img.id}/confirm/", {"action": "CONFIRM"}, format="json")
    assert r.status_code == 200, r.content

    img.refresh_from_db()
    assert img.review_status == FigureReviewStatus.CONFIRMED
    assert img.confirm_method == FigureConfirmMethod.CLICK
    assert img.confirmed_by_id == world["teacher"].id
    assert img.confirmed_at is not None


# ══════════════════════════════════════════════════════════════
#  A33 · 换图 / 手动截图
# ══════════════════════════════════════════════════════════════


def test_replace_swaps_asset_and_moves_refs(world):
    """换图：新 asset +1、旧 asset -1，并同时完成确认。"""
    old = _asset(world["org"], "old")
    new = _asset(world["org"], "new")
    img = _attach(world["q"], old, figure_category="机构简图")
    old.refresh_from_db()
    assert old.ref_count == 1

    r = world["c"].post(
        f"{FIGURES}{img.id}/confirm/",
        {"action": "REPLACE", "asset_id": new.id}, format="json")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["asset_id"] == new.id

    img.refresh_from_db()
    old.refresh_from_db()
    new.refresh_from_db()
    assert img.asset_id == new.id
    assert img.review_status == FigureReviewStatus.CONFIRMED
    assert img.confirm_method == FigureConfirmMethod.REPLACE
    assert old.ref_count == 0, "旧图少一次引用（硬铁律：有引用就不能删）"
    assert new.ref_count == 1
    # 回源线索：图显示不对时唯一的追溯入口
    assert img.source_ref["replaced_from_asset_id"] == old.id
    # ★ 旧图的描述必须清掉 —— 它描述的是旧那张图
    assert img.figure_category == ""


def test_replace_same_asset_rejected(world):
    """同号换图必须拒：ref_count 会抵消（看起来没毛病），但审计里多一条假记录。"""
    a = _asset(world["org"], "same")
    img = _attach(world["q"], a)

    r = world["c"].post(
        f"{FIGURES}{img.id}/confirm/",
        {"action": "REPLACE", "asset_id": a.id}, format="json")
    assert r.status_code == 400, r.content

    a.refresh_from_db()
    assert a.ref_count == 1, "拒绝时不能动引用计数"


def test_replace_requires_asset_id(world):
    """换图不给 `asset_id` 在序列化层就 400（带字段名，前端能标在输入框上）。"""
    a = _asset(world["org"], "noasset")
    img = _attach(world["q"], a)
    r = world["c"].post(
        f"{FIGURES}{img.id}/confirm/", {"action": "REPLACE"}, format="json")
    assert r.status_code == 400, r.content
    # 错误体形状：`{"code":..., "message":..., "data":{字段: [消息]}}`
    assert "asset_id" in r.json()["data"]


def test_manual_capture_requires_crop(world):
    """手动截图不带 crop → 400（不然这是一张来历不明的图，而它会印给学生）。"""
    a = _asset(world["org"], "mc1")
    new = _asset(world["org"], "mc2")
    img = _attach(world["q"], a)
    r = world["c"].post(
        f"{FIGURES}{img.id}/confirm/",
        {"action": "MANUAL_CAPTURE", "asset_id": new.id}, format="json")
    assert r.status_code == 400, r.content
    assert "crop" in r.json()["data"]


def test_manual_capture_swaps_and_records_crop(world):
    """手动截图：换图 + 记框 + 同时确认。"""
    a = _asset(world["org"], "mc-old")
    new = _asset(world["org"], "mc-new")
    img = _attach(world["q"], a)

    r = world["c"].post(
        f"{FIGURES}{img.id}/confirm/",
        {"action": "MANUAL_CAPTURE", "asset_id": new.id,
         "crop": [0.1, 0.2, 0.3, 0.4]}, format="json")
    assert r.status_code == 200, r.content

    img.refresh_from_db()
    assert img.asset_id == new.id
    assert img.confirm_method == FigureConfirmMethod.MANUAL_CAPTURE
    assert len(img.crop_history or []) == 1
    assert img.crop_history[0] == {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4}


def test_replace_rejects_foreign_asset(world):
    """换成本机构之外的图 → 404。"""
    a = _asset(world["org"], "keep")
    img = _attach(world["q"], a)
    foreign = _asset(_org("别人"), "foreign2")

    r = world["c"].post(
        f"{FIGURES}{img.id}/confirm/",
        {"action": "REPLACE", "asset_id": foreign.id}, format="json")
    assert r.status_code == 404, r.content
    a.refresh_from_db()
    assert a.ref_count == 1


# ══════════════════════════════════════════════════════════════
#  A34 · 批量确认与留证
# ══════════════════════════════════════════════════════════════


def test_batch_confirm_writes_evidence(world):
    """批量确认：落 `confirm_evidence`、写 BATCH、记确认人。"""
    a1 = _asset(world["org"], "b1")
    a2 = _asset(world["org"], "b2")
    q2 = _question(world["org"], "第二题如图所示（）。")
    i1 = _attach(world["q"], a1)
    i2 = _attach(q2, a2)

    r = world["c"].post(
        BATCH, {"figure_ids": [i1.id, i2.id], "viewed_seconds": 30},
        format="json")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["confirmed"] == 2
    assert data["suspicious_speed"] is False

    i1.refresh_from_db()
    assert i1.review_status == FigureReviewStatus.CONFIRMED
    assert i1.confirm_method == FigureConfirmMethod.BATCH
    assert i1.confirmed_by_id == world["teacher"].id
    ev = i1.confirm_evidence
    assert ev["viewed_seconds"] == 30
    assert ev["count"] == 2
    assert ev["per_figure_seconds"] == 15.0
    assert ev["suspicious_speed"] is False
    assert ev["criteria"]["max_batch"] == MAX_BATCH_CONFIRM


def test_batch_confirm_marks_suspicious_speed(world):
    """每张不到 2 秒 → 标 `suspicious_speed`（但**不拒**）。"""
    a1 = _asset(world["org"], "s1")
    a2 = _asset(world["org"], "s2")
    q2 = _question(world["org"], "第三题如图所示（）。")
    i1 = _attach(world["q"], a1)
    i2 = _attach(q2, a2)

    r = world["c"].post(
        BATCH, {"figure_ids": [i1.id, i2.id], "viewed_seconds": 1},
        format="json")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["suspicious_speed"] is True
    i1.refresh_from_db()
    assert i1.confirm_evidence["per_figure_seconds"] == 0.5


def test_batch_confirm_without_viewed_seconds_records_none(world):
    """没计时就不判可疑 —— 但 evidence 里要看得出「没有计时依据」。

    ★ 把「没计时」写成 `suspicious_speed=False` 是静默降级；
      写成 `True` 是诬告。如实记 None。
    """
    a = _asset(world["org"], "n1")
    i1 = _attach(world["q"], a)
    r = world["c"].post(BATCH, {"figure_ids": [i1.id]}, format="json")
    assert r.status_code == 200, r.content

    i1.refresh_from_db()
    ev = i1.confirm_evidence
    assert ev["viewed_seconds"] is None
    assert ev["per_figure_seconds"] is None
    assert ev["suspicious_speed"] is False


def test_batch_confirm_rejects_empty(world):
    r = world["c"].post(BATCH, {"figure_ids": []}, format="json")
    assert r.status_code == 400, r.content


def test_batch_confirm_rejects_over_limit(world):
    """超过上限在序列化层就拒（`max_length`），不等到服务层。"""
    r = world["c"].post(
        BATCH, {"figure_ids": list(range(1, MAX_BATCH_CONFIRM + 2))},
        format="json")
    assert r.status_code == 400, r.content


def test_batch_confirm_rejects_foreign_figure(world):
    """一批里混一张别的机构的图 → **整批**拒绝（不跳过那一张）。"""
    a = _asset(world["org"], "mix1")
    i1 = _attach(world["q"], a)
    other = _org("别人")
    q_other = _question(other, "外校题（）。")
    a_other = _asset(other, "mix2")
    i_other = _attach(q_other, a_other)

    r = world["c"].post(
        BATCH, {"figure_ids": [i1.id, i_other.id]}, format="json")
    # ★ 400 → 403（2026-11-22）：跨机构的图必然「不是你建的」，
    #   现在先被归属判据（`assert_content_writable`）挡在服务层之前。
    #   语义上 403（越权）比 400（参数非法）更准：这不是格式错，
    #   是你动了不该动的东西。**关键断言不变**：整批拒绝，不跳过那一张。
    assert r.status_code in (400, 403), r.content
    # ★ 整批不执行：i1 不能被改
    i1.refresh_from_db()
    assert i1.review_status == FigureReviewStatus.PENDING


def test_batch_confirm_rejects_deleted_figure(world):
    """「已判定为非配图」的再确认是自相矛盾 → 拒。"""
    a = _asset(world["org"], "del1")
    a2 = _asset(world["org"], "del2")
    i1 = _attach(world["q"], a)
    q2 = _question(world["org"], "第四题（）。")
    i2 = _attach(q2, a2)

    r = world["c"].post(
        f"{FIGURES}{i2.id}/confirm/", {"action": "REJECT"}, format="json")
    assert r.status_code == 200, r.content

    r = world["c"].post(
        BATCH, {"figure_ids": [i1.id, i2.id]}, format="json")
    assert r.status_code == 400, r.content
    i1.refresh_from_db()
    assert i1.review_status == FigureReviewStatus.PENDING


def test_batch_confirm_skips_already_confirmed(world):
    """已确认的跳过，且**不刷新** `confirmed_at`。

    ★ 刷新确认时间是错的：「谁在什么时候确认的」会变成
      「最后一次有人批量点确认的时间」，而那一刻他可能根本没打开这张图。
    """
    a = _asset(world["org"], "skip")
    img = _attach(world["q"], a)
    world["c"].post(
        f"{FIGURES}{img.id}/confirm/", {"action": "CONFIRM"}, format="json")
    img.refresh_from_db()
    first_at = img.confirmed_at
    assert first_at is not None

    r = world["c"].post(
        BATCH, {"figure_ids": [img.id], "viewed_seconds": 10}, format="json")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["confirmed"] == 0
    assert data["skipped"] == 1

    img.refresh_from_db()
    assert img.confirmed_at == first_at, "确认时间不能被批量确认刷新"


def test_batch_confirm_writes_one_audit(world):
    """一次批量确认只写**一条**审计（带 count 与 id 清单）。"""
    from apps.audit.models import AuditLog

    a1 = _asset(world["org"], "a1")
    a2 = _asset(world["org"], "a2")
    q2 = _question(world["org"], "第五题（）。")
    i1 = _attach(world["q"], a1)
    i2 = _attach(q2, a2)

    world["c"].post(
        BATCH, {"figure_ids": [i1.id, i2.id], "viewed_seconds": 8},
        format="json")

    rows = AuditLog.objects.filter(action="question_figure.batch_confirm")
    assert rows.count() == 1, f"{rows.count()} 条"
    after = rows.first().after
    assert after["count"] == 2
    assert sorted(after["figure_ids"]) == sorted([i1.id, i2.id])


def test_batch_confirm_rejects_finalized_paper(world):
    """已定稿试卷上的题，配图不能再批量确认（那是改已定稿的卷面）。"""
    from apps.paper.models import Paper, PaperItem

    a = _asset(world["org"], "fin")
    img = _attach(world["q"], a)
    paper = Paper.objects.create(
        org=world["org"], course_id=world["q"].course_id,
        title="已定稿卷", status="FINALIZED",
    )
    PaperItem.objects.create(
        # `score` 非空：卷面题分值，给 0 表示「本卷不计分」也行，
        # 但不给会 IntegrityError
        org=world["org"], paper=paper, question=world["q"], seq=1, score=0)

    r = world["c"].post(BATCH, {"figure_ids": [img.id]}, format="json")
    assert r.status_code == 400, r.content
    img.refresh_from_db()
    assert img.review_status == FigureReviewStatus.PENDING


# ══════════════════════════════════════════════════════════════
#  兜底：换图的引用计数走服务层也一致
# ══════════════════════════════════════════════════════════════


def test_swap_asset_direct_call_moves_refs(world):
    """不经视图、直接调服务层，引用计数也要一致（两处不能分叉）。"""
    old = _asset(world["org"], "d-old")
    new = _asset(world["org"], "d-new")
    img = _attach(world["q"], old)

    FigureService._swap_asset(
        org_id=world["org"].id, img=img, new_asset_id=new.id,
        method=FigureConfirmMethod.REPLACE,
    )
    old.refresh_from_db()
    new.refresh_from_db()
    assert (old.ref_count, new.ref_count) == (0, 1)
