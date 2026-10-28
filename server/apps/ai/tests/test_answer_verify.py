"""答案反查（P1-B · solve-then-verify）· 单测。

★★ 这个功能只有一个卖点：**客观可判定**。

  「模型独立作答」与「出题时给的答案」是否一致 —— 一致/不一致是二值的，
  不像 LLM 打分那样有解释空间。它能抓住最伤人的一类错误：**答案标错**。

★ 但它只能抓**矛盾**，不能证明一致就对（两次都错成一样是存在的）。
  所以结论是「待复核」而不是「答案错误」—— 本组断言也按这个口径写。

★ 三条最容易写错、写错了也不报错的地方，各有一条用例守着：
  ① 反查的 payload 里**不能带答案**（带了就是复读，不是反查）
  ② 反查失败/关掉 → 题目照常落库（它是附加信号，不是门禁）
  ③ 判断题/多选题的写法差异（√、A,C、A. 升角…）不能算「不一致」
"""

from __future__ import annotations

import pytest

from apps.ai.generation import generate_questions
from apps.ai.models import AICallLog
from apps.questionbank.models import Question

pytestmark = pytest.mark.django_db


def _item(stem: str, answer: str = "A", cited: list[int] | None = None):
    return {
        "stem": stem,
        "options": [
            {"label": "A", "content": "升角小于当量摩擦角"},
            {"label": "B", "content": "升角大于当量摩擦角"},
            {"label": "C", "content": "与升角无关"},
            {"label": "D", "content": "取决于螺母材料"},
        ],
        "answer": {"value": answer},
        "explanation": "螺纹自锁条件为升角小于当量摩擦角。",
        "difficulty": 3.0,
        "confidence": 0.8,
        "cited_entry_ids": cited or [],
    }


def _gen(world, **kw):
    defaults = dict(
        org_id=world["org"].id,
        operator_id=world["teacher"].id,
        node_ids=[world["node"].id],
        question_type="SINGLE_CHOICE",
        count=1,
    )
    defaults.update(kw)
    return generate_questions(**defaults)


def _verify_reply(*answers: str) -> dict:
    """构造反查的模型输出。`answers[i]` 对应第 i+1 道题。"""
    return {
        "answers": [
            {"index": i, "answer": a, "reason": "按题干条件判断", "confident": True}
            for i, a in enumerate(answers, start=1)
        ]
    }


# ══════════════════════════════════════════════════════════════
#  一致 / 不一致
# ══════════════════════════════════════════════════════════════


def test_confirmed_when_solver_agrees(world, echo):
    """独立作答与既定答案一致 → `CONFIRMED`。"""
    ids = world["entry_ids"][:1]
    echo([
        {"questions": [_item("螺纹自锁的条件是什么？", "A", ids)]},
        _verify_reply("A"),
    ])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert q.source_ref["answer_check"]["state"] == "CONFIRMED"
    assert out["answer_verify"] == {
        "checked": 1, "confirmed": 1, "suspect": 0, "skipped": 0,
    }


def test_suspect_when_solver_disagrees(world, echo):
    """★★ 独立作答与既定答案不一致 → `SUSPECT`，但**题目照样落库**。

    ★ 不直接丢题：两次都错成一样是存在的，「独立作答」也可能错。
      标红交给老师复核才是正解 —— 自动毙题会误杀，而这个误杀没人会发现。
    """
    ids = world["entry_ids"][:1]
    echo([
        {"questions": [_item("螺纹自锁的条件是什么？", "A", ids)]},
        _verify_reply("B"),
    ])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    check = q.source_ref["answer_check"]
    assert check["state"] == "SUSPECT"
    assert check["model_answer"] == "B"
    assert out["answer_verify"]["suspect"] == 1
    # ★ 界面上那面小旗子靠 `created[*].answer_state`
    assert out["created"][0]["answer_state"] == "SUSPECT"


# ══════════════════════════════════════════════════════════════
#  写法差异不算不一致
# ══════════════════════════════════════════════════════════════


def test_single_choice_accepts_letter_with_text(world, echo):
    """「B. 升角大于当量摩擦角」与「B」是同一件事。"""
    ids = world["entry_ids"][:1]
    echo([
        {"questions": [_item("螺纹自锁的条件是什么？", "B", ids)]},
        _verify_reply("B. 升角大于当量摩擦角"),
    ])

    out = _gen(world)
    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert q.source_ref["answer_check"]["state"] == "CONFIRMED"


def test_multiple_choice_compares_as_set(world, echo):
    """多选 `A,C` 与 `C、A` 等价；缺一个就是不一致。"""
    ids = world["entry_ids"][:1]
    echo([
        {
            "questions": [
                {**_item("哪些条件影响自锁？", "A", ids),
                 "answer": {"value": ["A", "C"]}},
                {**_item("还有哪些条件影响自锁？", "A", ids),
                 "answer": {"value": ["A", "C"]}},
            ]
        },
        _verify_reply("C，A", "A"),
    ])

    out = _gen(world, count=2, question_type="MULTIPLE_CHOICE")

    assert out["created_count"] == 2, out
    states = [
        Question.objects.get(pk=c["question_id"]).source_ref["answer_check"]["state"]
        for c in out["created"]
    ]
    assert states == ["CONFIRMED", "SUSPECT"]


def test_true_false_accepts_common_glyphs(world, echo):
    """判断题：模型答「√」而答案是 `true` → 一致（不是不一致）。"""
    ids = world["entry_ids"][:1]
    echo([
        {"questions": [{
            "stem": "螺纹连接在振动下会自行松脱。",
            "options": [{"label": "对", "content": "正确"},
                        {"label": "错", "content": "错误"}],
            "answer": {"value": "正确"},
            "explanation": "振动使摩擦瞬时减小。",
            "cited_entry_ids": ids,
        }]},
        _verify_reply("√"),
    ])

    out = _gen(world, question_type="TRUE_FALSE")

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert q.source_ref["answer_check"]["state"] == "CONFIRMED"


# ══════════════════════════════════════════════════════════════
#  反查本身的三条硬约束
# ══════════════════════════════════════════════════════════════


def test_verify_payload_carries_no_answer(world, echo):
    """★★ 出站的反查 payload 里**不能有答案**（也不能有解析）。

    ★ 带了答案，模型就会顺着它走（同源偏差），反查退化成复读 ——
      而它的输出看起来一切正常（100% 一致）。这是本功能唯一会
      「自我欺骗」的方式，必须由断言钉住。

    ★ 断言落在 `ai_call_log.request_payload` 上，不是 `user_prompt`：
      user_prompt 里还有一段**输出结构** JSON，那个 JSON 的键名就叫
      `answer`（模型作答的字段），按字符串找 `"answer"` 必然假红。
      这也是本组第一版真踩过的坑。
    """
    ids = world["entry_ids"][:1]
    echo([
        {"questions": [_item("螺纹自锁的条件是什么？", "A", ids)]},
        _verify_reply("A"),
    ])

    _gen(world)

    log = (
        AICallLog.objects.filter(org_id=world["org"].id, task="verify_answer")
        .order_by("-id").first()
    )
    assert log is not None, "没有反查调用日志"
    q0 = log.request_payload["questions"][0]
    assert q0["stem"] == "螺纹自锁的条件是什么？"
    assert "answer" not in q0, "反查 payload 里带了 answer —— 那不是反查，是复读"
    assert "explanation" not in q0
    # 选项要在：不带选项，选择题无从作答，反查会全判 SKIPPED
    assert [o["label"] for o in q0["options"]] == ["A", "B", "C", "D"]


def test_verify_failure_keeps_questions(world, echo):
    """反查调用失败 → 题目照常落库，状态 `SKIPPED`，不报错给老师。

    ★ 反查是**附加信号**，不是门禁。它挂了不该让人白花一次生题的钱。
    """
    from apps.ai.providers import ProviderUnavailable

    ids = world["entry_ids"][:1]
    echo([
        {"questions": [_item("螺纹自锁的条件是什么？", "A", ids)]},
        # ★ 三次：编排层对网络类失败会重试 2 次（`ai.max_retry`），
        #   给两次的话第三次会落到 echo 的默认占位输出，
        #   于是「调用失败」被伪装成「模型没答这道题」。
        ProviderUnavailable("反查服务不可用"),
        ProviderUnavailable("反查服务不可用"),
        ProviderUnavailable("反查服务不可用"),
    ])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert q.source_ref["answer_check"]["state"] == "SKIPPED"
    assert "不可用" in q.source_ref["answer_check"]["reason"]


def test_switch_off_makes_no_second_call_and_no_field(world, echo, monkeypatch):
    """关掉开关 → 不发第二次调用，`source_ref` 里**不出现** `answer_check`。

    ★ 「关掉」与「查了但没结果」必须能区分：前者键不存在，
      后者键存在且 `state=SKIPPED`。混成一个值，
      事后无法回答「这次生成到底查过没有」。
    """
    monkeypatch.setenv("ZF_AI_ANSWER_VERIFY", "false")
    ids = world["entry_ids"][:1]
    p = echo([{"questions": [_item("螺纹自锁的条件是什么？", "A", ids)]}])

    out = _gen(world)

    assert out["created_count"] == 1, out
    assert len(p.calls) == 1, "关掉开关后不该再有第二次调用"
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert "answer_check" not in q.source_ref
    assert out["answer_verify"]["checked"] == 0


def test_fill_blank_is_not_verified(world, echo):
    """填空题不反查（多空 + 多个可接受答案，二值比对误标率高于收益）。"""
    p = echo([
        {"questions": [{
            "stem": "螺纹自锁的条件是升角小于____。",
            "options": [],
            "answer": {"blanks": [{"accepted": ["当量摩擦角"]}]},
            "cited_entry_ids": world["entry_ids"][:1],
        }]},
    ])

    out = _gen(world, question_type="FILL_BLANK")

    assert out["created_count"] == 1, out
    assert len(p.calls) == 1
    assert "answer_check" not in Question.objects.get(
        pk=out["created"][0]["question_id"]).source_ref


# ══════════════════════════════════════════════════════════════
#  检出率基准（23 文档 P1-2 的验收口径）
# ══════════════════════════════════════════════════════════════


def test_detects_injected_wrong_answers(world, echo):
    """★★ 注入 10 道「答案标错」的题 → 检出 ≥ 7（本实现应全中）。

    ★ 这正是这个功能存在的理由：Schema 只保证**形状**对，
      答案对不对只能靠老师逐题看。反查是目前唯一能自动发现它的手段。
    """
    ids = world["entry_ids"][:1]
    # 10 道题，既定答案全是 B；独立作答全是 A（= 答案标错了）
    items = [_item(f"螺纹自锁条件判断题第 {i} 题？", "B", ids) for i in range(1, 11)]
    echo([{"questions": items}, _verify_reply(*["A"] * 10)])

    out = _gen(world, count=10)

    assert out["created_count"] == 10, out
    assert out["answer_verify"]["suspect"] >= 7
    assert out["answer_verify"]["suspect"] == 10


def test_no_false_positive_on_correct_answers(world, echo):
    """★ 对照组：答案都对时，误标 ≤ 1（本实现应为 0）。

    ★ 没有对照组，「检出 10/10」可能只是「全都标红」——
      一个永远说「不一致」的反查，指标上和无错可检一模一样。
    """
    ids = world["entry_ids"][:1]
    items = [_item(f"螺纹自锁条件对照题第 {i} 题？", "A", ids) for i in range(1, 11)]
    echo([{"questions": items}, _verify_reply(*["A"] * 10)])

    out = _gen(world, count=10)

    assert out["created_count"] == 10, out
    assert out["answer_verify"]["suspect"] <= 1
    assert out["answer_verify"]["confirmed"] == 10


def test_verify_uses_its_own_call_log(world, echo):
    """反查必须落自己的 `ai_call_log`（task=verify_answer）。

    ★ 成本账要能分开看：混进 `generate_question` 里，
      「1.3 倍成本」这件事就无从核对，也无法判断反查值不值。
    """
    ids = world["entry_ids"][:1]
    echo([
        {"questions": [_item("螺纹自锁的条件是什么？", "A", ids)]},
        _verify_reply("A"),
    ])

    _gen(world)

    tasks = list(
        AICallLog.objects.filter(org_id=world["org"].id)
        .values_list("task", flat=True)
    )
    assert "verify_answer" in tasks
    assert "generate_question" in tasks
