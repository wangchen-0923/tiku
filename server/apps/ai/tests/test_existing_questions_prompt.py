"""AI 生题的「避免重复」实参（D4）· 单测。

★★ 为什么必须锁住：`{{existing_questions}}` 这个占位符在
  `prompt_baseline.py` 里存在了很久，但**从来没有人填过**。

  更麻烦的是它不报错：模型收到的「输入」里根本没有这批既有题，
  它就会把题库里已有的题换个数值再出一遍。老师看到的现象是
  「连出 5 题有 3 题重复」，而日志、接口、前端一切正常 ——
  属于典型的**静默降级**（本项目最高频的一族缺陷）。

  所以这里的断言不只看「函数返回了什么」，还看**模型实际收到的
  payload 里有没有这个键**：中间任何一层把键丢了，都必须红。
"""

from __future__ import annotations

import pytest

from apps.ai.generation import (
    EXISTING_QUESTION_CHARS,
    EXISTING_QUESTION_LIMIT,
    _existing_questions,
    generate_questions,
)
from apps.ai.models import AICallLog
from apps.knowledge.models import Course, KnowledgeNode
from apps.org.models import Org, OrgType
from apps.questionbank.services import QuestionService

pytestmark = pytest.mark.django_db

_CHOICE = [
    {"label": "A", "content_text": "升角小于当量摩擦角", "is_correct": True},
    {"label": "B", "content_text": "升角大于当量摩擦角", "is_correct": False},
    {"label": "C", "content_text": "与升角无关", "is_correct": False},
    {"label": "D", "content_text": "取决于螺母材料", "is_correct": False},
]


def _mk_question(world, stem: str, *, node_ids: list[int] | None = None):
    return QuestionService.create_question(
        org_id=world["org"].id,
        course_id=world["course"].id,
        question_type="SINGLE_CHOICE",
        stem_text=stem,
        answer={"value": "A"},
        options=_CHOICE,
        node_ids=node_ids if node_ids is not None else [world["node"].id],
        created_by_id=world["teacher"].id,
    )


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


# ══════════════════════════════════════════════════════════════
#  取数口径
# ══════════════════════════════════════════════════════════════


def test_takes_stems_of_same_node(world):
    _mk_question(world, "螺纹连接的自锁条件是什么？")
    _mk_question(world, "预紧力过大为什么会失效？")

    got = _existing_questions(world["org"].id, [world["node"].id])

    assert [g["stem"] for g in got] == [
        "预紧力过大为什么会失效？",
        "螺纹连接的自锁条件是什么？",
    ]
    assert {g["type"] for g in got} == {"SINGLE_CHOICE"}


def test_other_org_does_not_leak(world):
    """别校的题不能出现在本机构的提示词里。

    ★ 这不只是「去重没效果」的问题：题干里可能有别校的校名、
      企业名。把别校数据发到厂商，是**跨租户泄漏**。
    """
    other = Org.objects.create(name="ZFAI 另一所学校", type=OrgType.SCHOOL)
    other_course = Course.objects.create(org=other, name="机械基础", code="JXJC")
    other_node = KnowledgeNode.objects.create(
        org=other, course=other_course, subject="JXJC",
        name="螺纹连接", code="JXJC-OTHER-K01",
    )
    other_world = {
        "org": other, "course": other_course, "node": other_node,
        "teacher": world["teacher"],
    }
    _mk_question(other_world, "别校独有的试题：企业实训车间安全规程")

    assert _existing_questions(world["org"].id, [world["node"].id]) == []


def test_other_node_is_not_included(world):
    other_node = KnowledgeNode.objects.create(
        org=world["org"], course=world["course"], subject="JXJC",
        name="齿轮传动", code="JXJC-C01-T02-K01",
    )
    _mk_question(world, "本知识点的题：螺纹自锁条件", node_ids=[world["node"].id])
    _mk_question(world, "别的知识点的题：齿轮传动的传动比", node_ids=[other_node.id])

    got = _existing_questions(world["org"].id, [world["node"].id])

    assert [g["stem"] for g in got] == ["本知识点的题：螺纹自锁条件"]


def test_limit_and_truncation(world):
    """上限与截断都要生效：喂多了模型会开始「改写既有题」。"""
    for i in range(12):
        _mk_question(world, f"第{i}种情形：" + "螺纹升角与当量摩擦角的比较" * 6)

    got = _existing_questions(world["org"].id, [world["node"].id])

    assert len(got) == EXISTING_QUESTION_LIMIT
    assert all(len(g["stem"]) <= EXISTING_QUESTION_CHARS for g in got)


def test_blank_stem_is_skipped(world):
    """空题干不能变成一条空字符串发给模型（那是噪声，不是约束）。"""
    _mk_question(world, "有内容的题干：螺纹自锁条件")
    q = _mk_question(world, "占位题干用于清空")
    # 走 ORM 直接清空：`create_question` 本身不允许空题干
    type(q).objects.filter(pk=q.pk).update(stem_text="")

    got = _existing_questions(world["org"].id, [world["node"].id])

    assert [g["stem"] for g in got] == ["有内容的题干：螺纹自锁条件"]


def test_no_node_ids_returns_empty(world):
    _mk_question(world, "有内容的题干：螺纹自锁条件")
    assert _existing_questions(world["org"].id, []) == []


# ══════════════════════════════════════════════════════════════
#  真正发出去的那一份
# ══════════════════════════════════════════════════════════════


def test_model_receives_existing_questions(world, echo):
    """★★ 本组最重要的一条：模型收到的 payload 里必须有这个键。

    `_existing_questions()` 返回得再对，只要 payload 没带上，
    模型就等于没看到 —— 而这**不会报错**。所以断言落在
    `ai_call_log.request_payload` 上，那是真正出站的内容。

    ★ 这**不只是一次「生成」**：P1-B 之后同一次生题还会发第二次调用
      （`verify_answer` 答案反查）。按 `-id` 取最新一条会取到反查的
      payload —— 那里面没有 `existing_questions`，断言会以
      「payload 里没有既有题」的形式**假红**。所以必须按 `task` 过滤。
    """
    _mk_question(world, "题库里已有的题：螺纹连接的自锁条件是什么？")
    echo([{"questions": [_single(world)]}])

    _gen(world, count=1)

    log = (
        AICallLog.objects
        .filter(org_id=world["org"].id, task="generate_question")
        .order_by("-id").first()
    )
    assert log is not None, "没有留下调用日志，本次断言无意义"
    payload = log.request_payload
    assert "existing_questions" in payload, (
        "payload 里没有 existing_questions —— 模型看不到既有题，"
        "「避免重复」就是一句空话"
    )
    stems = [e["stem"] for e in payload["existing_questions"]]
    assert "题库里已有的题：螺纹连接的自锁条件是什么？" in stems


def _single(world):
    """模型输出形态的一道单选题（与 conftest 的 echo 脚本配套）。

    ★ `cited_entry_ids` 必填：引证契约默认强制，不申报会被判
      `CITATION_MISSING`。这条用例测的是 payload 里有没有
      `existing_questions`，不是引证 —— 但那道题得先能落库，
      否则断言还没跑到就红在别的地方了。
    """
    return {
        "stem": "生成出来的新题：螺纹升角为多少时不自锁？",
        "options": [
            {"label": "A", "content": "大于当量摩擦角"},
            {"label": "B", "content": "小于当量摩擦角"},
            {"label": "C", "content": "等于零"},
            {"label": "D", "content": "与升角无关"},
        ],
        "answer": {"value": "A"},
        "explanation": "升角大于当量摩擦角时不自锁。",
        "difficulty": 3.0,
        "confidence": 0.8,
        "cited_entry_ids": world["entry_ids"][:1],
        "evidence_quote": "螺纹升角小于当量摩擦角时，连接具有自锁性。",
    }
