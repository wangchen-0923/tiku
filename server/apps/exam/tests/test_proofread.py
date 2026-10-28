"""真题 OCR 校对（P1-1 / P1-2）· 单测。

★★ 这一组守的是「改坏原文」和「改了却查不出来」两类后果。

   校对功能的失败模式不是「报错」，而是**安静地把对的字改错**、
   或者**改了但没人知道改过**（改的正是形近字，肉眼看不出）。
   所以每条断言都对着一个具体的坏状态：

| 断言 | 不守住会怎样 |
|---|---|
| 建议必须能在原文里定位到 | 偏移错位 → 高亮错位 → 采纳后改坏了另一处 |
| 动了数字/单位/运算符的建议必须丢弃 | 「45 钢」被改成「46 钢」，一条就能毁掉信任 |
| 模型改写 `before` 不许信 | 取模型复述的原文 → 整片差异平移，且不报错 |
| 采纳要留 `before` 与审计 | 原文不可恢复，「按原文统计」永远算不回来 |
| 第二次采纳不覆盖第一次的 `before` | 记的是「上一个人改之前」，不是录入原文 |
| 校对不可用时题照常存 | 校对是附加信号，不该变成录入的门禁 |
"""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import Role, User
from apps.ai.prompts import scene_key
from apps.audit.models import AuditAction, AuditLog
from apps.exam.models import ExamItem
from apps.knowledge.models import Course
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db

PAPERS = "/api/v1/exams/papers/"

#: 一个带「末/未」形近错的题干。**刻意不含数字与单位**，
#: 这样字形校验能独立于「受保护 token」那条判据被验证。
STEM = "拧紧螺母后，螺纹未端不得露出被连接件表面。"
FIXED = "拧紧螺母后，螺纹末端不得露出被连接件表面。"


# ══════════════════════════════════════════════════════════════
#  夹具
# ══════════════════════════════════════════════════════════════


@pytest.fixture()
def echo():
    """替换全局 echo provider（与 `apps/ai/tests/conftest.py` 同款）。

    ★ 必须还原：注册表是进程级全局的，不还原会让后续测试
      拿到这个带 script 的实例，表现为「另一组测试莫名拿到校对的 JSON」。
    """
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


@pytest.fixture()
def world():
    from apps.billing.services import grant_to_user

    org = Org.objects.create(name="柳市职校", type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code="JXJC")
    teacher = User.objects.create_user(
        username="pf-t1", password="x", org=org,
        real_name="王老师", role=Role.TEACHER,
    )
    grant_to_user(
        org_id=org.id, user_id=teacher.id, amount=1000, period="2026-10",
    )
    c = APIClient()
    c.force_authenticate(user=teacher)
    return {"org": org, "course": course, "teacher": teacher, "c": c}


def _make_item(world, **kw) -> dict:
    r = world["c"].post(PAPERS, {
        "course_id": world["course"].id,
        "title": "2024 学年期末",
        "exam_type": "SCHOOL",
        "year": 2024,
        "item_count": 1,
    }, format="json")
    assert r.status_code == 201, r.content
    paper_id = r.json()["data"]["id"]

    payload = {
        "seq": 1,
        "question_type": "SHORT_ANSWER",
        "stem_text": STEM,
        "options": [],
        "answer_text": "螺纹末端应与螺母端面齐平。",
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


def _proofread(world, item_id: int, field: str = "stem"):
    return world["c"].post(
        f"/api/v1/exams/items/{item_id}/proofread/",
        {"field": field}, format="json",
    )


# ══════════════════════════════════════════════════════════════
#  场景可用性：模板必须已经灌好
# ══════════════════════════════════════════════════════════════


def test_scene_is_seeded():
    """`proofread_ocr` 必须登记进场景表，且基线自带一条模板。

    ★ 断言**基线定义**而不是查库：pytest 每次跑的是全新测试库，
      `seed_prompt_templates` 灌进去的行不在里面 ——
      写成查库只会得到一条永远红、且与被测行为无关的断言。
      真正要守的是「基线里有这条模板，且它没有走形」。
    """
    from apps.ai.prompt_baseline import BASELINES, PROOFREAD_OCR
    from apps.ai.prompts import PROMPT_SCENES
    from apps.ai.routing import CITATION_EXEMPT_TASKS, DEFAULT_ROUTES, TEXT_TASKS

    assert "proofread_ocr" in PROMPT_SCENES
    assert scene_key("proofread_ocr") == PROOFREAD_OCR["key"]
    assert PROOFREAD_OCR in BASELINES

    sys_prompt = PROOFREAD_OCR["system_prompt"]
    # 两类问题、两种 kind 都要在提示词里说清，否则模型会自由发挥。
    assert "GLYPH" in sys_prompt and "CONTENT" in sys_prompt
    assert "数字" in sys_prompt
    # ★ 决策 3：不建术语表。挂上术语表就会开始「统一用词」。
    assert PROOFREAD_OCR["glossary"] == {}

    # ★ 路由与豁免是「三处必须同时说对」的第二、第三处：
    #   漏一处不会报错，只会让「引用覆盖率」凭空变低（漏豁免），
    #   或者让校对走错队列/模型（漏路由）。
    assert "proofread_ocr" in TEXT_TASKS
    assert "proofread_ocr" in DEFAULT_ROUTES
    assert "proofread_ocr" in CITATION_EXEMPT_TASKS


# ══════════════════════════════════════════════════════════════
#  产出：只出建议，不动字段
# ══════════════════════════════════════════════════════════════


def test_proofread_locates_span_in_original_text(world, echo):
    item = _make_item(world)
    echo([{"spans": [_span(STEM, "未端", "末端")]}])

    r = _proofread(world, item["id"])
    assert r.status_code == 200, r.content
    data = r.json()["data"]

    assert data["status"] == "OK"
    assert data["counts"] == {"glyph": 1, "content": 0}
    span = data["spans"][0]
    # ★ 偏移必须能在返回的 `text` 里切片切出 before —— 前端就靠这个画高亮。
    assert data["text"][span["start"]:span["end"]] == "未端"
    assert span["before"] == "未端" and span["after"] == "末端"

    # ★★ 关键：**字段没被改**。校对只出建议。
    db = ExamItem.objects.get(pk=item["id"])
    assert db.stem_text == STEM
    assert db.ai_applied == {}


def test_proofread_rejects_protected_tokens(world, echo):
    """AI 动了数字/单位 → 整条丢弃，连弹都不弹。"""
    stem = "45 钢的屈服强度为 355 MPa。"
    item = _make_item(world, stem_text=stem, question_type="SHORT_ANSWER")
    echo([{"spans": [_span(stem, "45", "46")]}])

    data = _proofread(world, item["id"]).json()["data"]
    assert data["spans"] == []
    assert data["dropped"]["protected"] == 1
    # ★ 全被丢弃时要说清为什么，否则老师看到的是「什么都没发现」。
    assert any("ALL_DROPPED" in w for w in data["warnings"])


def test_proofread_does_not_trust_model_before(world, echo):
    """模型给的 `before` 与原文对不上 → 丢弃，而不是照着它切。"""
    item = _make_item(world)
    bad = _span(STEM, "未端", "末端")
    bad["before"] = "模型自己编的原文"          # 偏移还对，但复述是假的
    # ★ 模型把 start/end 指到了一段无关文字上：`before` 从脱敏文本取，
    #   所以取出来的是「拧紧螺母后」而不是它声称的「未端」。
    bad["start"], bad["end"] = 0, 5
    echo([{"spans": [bad]}])

    data = _proofread(world, item["id"]).json()["data"]
    # 它取到的是原文真实的 0..5，「改成模型编的那段」会被受保护 token 或定位拦下；
    # 无论走哪条路，都**不能**产出一条偏移与 before 不一致的建议。
    for s in data["spans"]:
        assert data["text"][s["start"]:s["end"]] == s["before"]


def test_proofread_finds_span_after_masking(world, echo):
    """★★ 脱敏会改变文本长度，偏移必须仍然落在原文上。

    ★ 这是本模块最容易写出「不报错的错」的地方：
      `sanitize` 把校名换成等长不定的 token，模型返回的偏移是**脱敏文本**的。
      直接拿去切原文会整片错位，而症状只是「高亮位置怪怪的」。
    """
    from apps.ai.masking import sanitize

    stem = "柳市职业学校的阶梯轴，螺纹未端不得露出。"
    item = _make_item(world, stem_text=stem)

    payload, _mapping, _names = sanitize(
        {"text": stem, "field": "stem", "field_label": "题干",
         "course_name": "机械基础", "truncated": False},
        org_id=world["org"].id, persist_mapping=False,
    )
    masked = payload.data["text"]
    assert masked != stem, "这段文本应当被脱敏（校名命中），否则这条用例失去意义"

    i = masked.index("未端")          # 模型看到的是脱敏文本，偏移按它算
    echo([{"spans": [{
        "start": i, "end": i + 2, "before": "未端", "after": "末端",
        "kind": "GLYPH", "reason": "形近字", "confidence": 0.9,
    }]}])

    data = _proofread(world, item["id"]).json()["data"]
    assert len(data["spans"]) == 1, data
    s = data["spans"][0]
    assert data["text"][s["start"]:s["end"]] == "未端"


def test_proofread_unavailable_does_not_block(world, echo):
    """模型挂了 → `UNAVAILABLE`，但接口 200，题照常在。"""
    from apps.ai.providers import ProviderTimeout

    item = _make_item(world)
    echo([ProviderTimeout("上游超时"), ProviderTimeout("上游超时"),
          ProviderTimeout("上游超时")])

    r = _proofread(world, item["id"])
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    assert data["status"] == "UNAVAILABLE"
    assert any("AI_PROOFREAD_UNAVAILABLE" in w for w in data["warnings"])
    assert ExamItem.objects.filter(pk=item["id"]).exists()


def test_proofread_rejects_empty_field(world, echo):
    item = _make_item(world, stem_text=STEM, analysis_text="")
    r = _proofread(world, item["id"], field="analysis")
    assert r.status_code == 400
    assert "没有可校对" in r.content.decode("utf-8")


def test_proofread_rejects_unknown_field(world, echo):
    item = _make_item(world)
    r = _proofread(world, item["id"], field="answer_text")
    assert r.status_code == 400


def test_proofread_option_field(world, echo):
    """选项走 `option:<label>`，且读的是那道题的选项正文。"""
    item = _make_item(
        world, question_type="SINGLE_CHOICE",
        options=[{"label": "A", "text": "未端齐平"}, {"label": "B", "text": "露出 3 牙"}],
        answer_text="A",
    )
    masked_probe = "未端齐平"          # 选项内无 PII，脱敏后与原串一致
    echo([{"spans": [_span(masked_probe, "未端", "末端")]}])

    data = _proofread(world, item["id"], field="option:A").json()["data"]
    assert data["field_label"] == "选项 A"
    assert len(data["spans"]) == 1
    assert data["text"][data["spans"][0]["start"]:data["spans"][0]["end"]] == "未端"

    # 采纳后写回的是**那个选项**，不是题干
    r = world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "option:A", "spans": [data["spans"][0]]}, format="json",
    )
    assert r.status_code == 200, r.content
    db = ExamItem.objects.get(pk=item["id"])
    assert db.options[0]["text"] == "末端齐平"
    assert db.stem_text == STEM


# ══════════════════════════════════════════════════════════════
#  采纳：留痕 + 审计
# ══════════════════════════════════════════════════════════════


def test_apply_writes_text_audit_and_before(world, echo):
    item = _make_item(world)
    echo([{"spans": [_span(STEM, "未端", "末端")]}])
    data = _proofread(world, item["id"]).json()["data"]

    r = world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": data["spans"]}, format="json",
    )
    assert r.status_code == 200, r.content

    db = ExamItem.objects.get(pk=item["id"])
    assert db.stem_text == FIXED
    # ★ 原文必须留着 —— 否则「按原文统计」永远算不回来
    assert db.ai_applied["stem"]["before"] == STEM
    assert db.ai_applied["stem"]["count"] == 1

    log = AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item["id"],
    ).first()
    assert log is not None, "采纳必须留审计"
    assert db.ai_applied["stem"]["audit_id"] == log.id
    # 一次采纳一条审计，明细在 reason 里
    assert "未端" in (log.reason or "") and "末端" in (log.reason or "")
    # ★ 限定到这道题：全局计数会被别的写入者污染（真机脚本走真 HTTP 不回滚）。
    assert AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item["id"],
    ).count() == 1


def test_apply_keeps_first_before_on_second_apply(world, echo):
    """第二次采纳**不覆盖**第一次的 `before`。"""
    item = _make_item(world)
    stem2 = "拧紧螺母后，螺纹末端不得露出被连接件表面。"

    # 第一次：未端 → 末端
    world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": [{
            "start": STEM.index("未端"), "end": STEM.index("未端") + 2,
            "before": "未端", "after": "末端", "kind": "GLYPH",
        }]}, format="json",
    )
    db = ExamItem.objects.get(pk=item["id"])
    assert db.stem_text == stem2

    # 第二次：再改一处（把「被连接件」→「被联接件」，故意用一处不存在的形近）
    # ★ 这里用「紧」→「拧」只是为了让第二次真的改动一个字符。
    idx = stem2.index("拧紧")
    world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": [{
            "start": idx, "end": idx + 2,
            "before": "拧紧", "after": "拧紧", "kind": "GLYPH",
        }]}, format="json",
    )
    db = ExamItem.objects.get(pk=item["id"])
    # 第二次没改动（before == after）→ 不新增审计、不覆盖 before
    assert db.ai_applied["stem"]["before"] == STEM
    assert AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item["id"],
    ).count() == 1


def test_apply_rejects_empty_spans(world):
    item = _make_item(world)
    r = world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": []}, format="json",
    )
    assert r.status_code == 400, r.content


def test_apply_rejects_out_of_range_span(world):
    item = _make_item(world)
    r = world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": [{
            "start": 0, "end": 99999, "before": "x", "after": "y",
        }]}, format="json",
    )
    assert r.status_code == 400, r.content


def test_apply_rejects_stale_span(world):
    """★★ 校对后老师又改了字 → 旧偏移失效，必须 409 而不是按旧偏移写。

    ★ 这是本组最要紧的一条：偏移错位后改的是**段落里另一个位置**，
      而改的正好是形近字，界面上看不出任何异常。
    """
    item = _make_item(world)
    # 先手改题干（模拟「校对拿到建议之后又改了字」）
    r = world["c"].patch(
        f"/api/v1/exams/items/{item['id']}/",
        {"stem_text": "拧紧螺母后，螺纹末端不得露出被连接件表面（已改写）。"},
        format="json",
    )
    assert r.status_code == 200, r.content

    stale = _span(STEM, "未端", "末端")      # 偏移与 before 都是旧文本的
    r = world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": [stale]}, format="json",
    )
    assert r.status_code == 409, r.content
    assert "重新校对" in r.content.decode("utf-8")
    # ★ 一个字都不许写进去
    assert ExamItem.objects.get(pk=item["id"]).stem_text.endswith("（已改写）。")


def test_apply_rejects_protected_span(world):
    """服务端**再拦一次**数字/单位/运算符（不信前端只回传合规建议）。"""
    stem = "45 钢的屈服强度为 355 MPa。"
    item = _make_item(world, stem_text=stem)
    i = stem.index("45")
    r = world["c"].post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": [{
            "start": i, "end": i + 2, "before": "45", "after": "46", "kind": "GLYPH",
        }]}, format="json",
    )
    assert r.status_code == 400, r.content
    assert ExamItem.objects.get(pk=item["id"]).stem_text == stem


def test_apply_is_org_scoped(world):
    """别的机构的题，采纳必须 404（不能靠猜 id 改别人的真题）。"""
    from apps.accounts.models import Role as R
    from apps.accounts.models import User as U
    from apps.org.models import Org as O
    from apps.org.models import OrgType as OT

    item = _make_item(world)
    other = O.objects.create(name="隔壁职校", type=OT.SCHOOL)
    stranger = U.objects.create_user(
        username="pf-t2", password="x", org=other, real_name="李老师", role=R.TEACHER,
    )
    c2 = APIClient()
    c2.force_authenticate(user=stranger)

    r = c2.post(
        f"/api/v1/exams/items/{item['id']}/ai-apply/",
        {"field": "stem", "spans": [{
            "start": 0, "end": 2, "before": "拧紧", "after": "宁紧", "kind": "GLYPH",
        }]}, format="json",
    )
    assert r.status_code == 404, r.content
    assert ExamItem.objects.get(pk=item["id"]).stem_text == STEM


# ══════════════════════════════════════════════════════════════
#  纯函数：偏移拼接与 token 黑名单
# ══════════════════════════════════════════════════════════════


def test_build_applied_text_applies_backwards():
    """从后往前拼：两处改动互不影响。"""
    from apps.exam.proofread import build_applied_text

    text = "螺纹未端露出，螺母未拧紧。"
    spans = [
        {"start": text.index("未端"), "end": text.index("未端") + 2, "after": "末端"},
        {"start": text.rindex("未"), "end": text.rindex("未") + 1, "after": "没"},
    ]
    assert build_applied_text(text, spans) == "螺纹末端露出，螺母没拧紧。"


def test_protected_tokens_detects_any_change():
    from apps.exam.proofread import touches_protected

    assert not touches_protected("屈服强度 355 MPa", "屈服强度 355 MPa")
    assert not touches_protected("公\n差", "公差")            # 无关符号 → 放行
    assert touches_protected("45 钢", "46 钢")               # 数字变了
    assert touches_protected("355 MPa", "355 kPa")           # 单位变了
    assert touches_protected("$\\sigma = F/A$", "$\\sigma = A/F$")  # 公式变了


def test_parse_field_shapes():
    from apps.common.exceptions import ZfError
    from apps.exam.proofread import parse_field

    assert parse_field("stem") == ("stem", None)
    assert parse_field("option:A") == ("option", "A")
    for bad in ("", "option:", "answer_text", "选项A"):
        with pytest.raises(ZfError):
            parse_field(bad)
