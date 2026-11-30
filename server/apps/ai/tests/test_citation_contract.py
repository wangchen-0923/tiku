"""引证契约（P1-A）与两级计分（P1-C）· 单测。

★★ 为什么这一组必须存在：注入 ≠ 依据。

  把 6 条条目塞进 payload、提示词写一句「只依据条目出题」，系统**无法区分**
  「模型用了条目」和「模型无视条目编了一道」。三道题里可能只有一道真参考了
  条目，另两道是模型按训练记忆编的，而两者落库后长得一模一样。

  于是出现实测的三个怪象：110 条条目 `adopted_count` 全 0、108 条关联
  `weight` 全 1.00、`generate_question` 3 次成功 **0 道落库**。
  知识库在数据上完全看不出被用过。

  本组的断言全部落在**机器可判定的判据**上：
    · 申报的 id 越界 → 过滤 + 留痕，不静默接受
    · 一条都没申报 → 按幻觉处理，不落库（可被机构开关关闭）
    · quote 在**完整正文**里子串命中 → SUPPORTED（含标点/全半角差异）
    · 命中不了 → 不丢题，`confidence × 0.7` 并记 UNSUPPORTED
    · 计数只记在**题目自报**的条目上，且只在落库成功后 +1
"""

from __future__ import annotations

import pytest

from apps.ai.generation import generate_questions
from apps.knowledge.models import KnowledgeEntry, KnowledgeEntryNode
from apps.knowledge.selectors import KnowledgeEntrySelector
from apps.questionbank.models import Question
from apps.questionbank.services import QuestionService

pytestmark = pytest.mark.django_db


# ══════════════════════════════════════════════════════════════
#  构造
# ══════════════════════════════════════════════════════════════

#: `world` 里第一条条目的正文（与 conftest 保持一致）
BODY_0 = "螺纹升角小于当量摩擦角时，连接具有自锁性。"


def _item(stem: str = "螺纹自锁的条件是什么？", **kw):
    """模型输出形态的一道单选题。★ 引证字段由调用方显式给。"""
    return {
        "stem": stem,
        "options": [
            {"label": "A", "content": "升角小于当量摩擦角"},
            {"label": "B", "content": "升角大于当量摩擦角"},
            {"label": "C", "content": "与升角无关"},
            {"label": "D", "content": "取决于螺母材料"},
        ],
        "answer": {"value": "A"},
        "explanation": "螺纹自锁条件为升角小于当量摩擦角。",
        "difficulty": 3.0,
        "confidence": 0.8,
        **kw,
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


def _only_question(world) -> Question:
    qs = Question.objects.filter(org_id=world["org"].id)
    assert qs.count() == 1, f"应当只有一道题，实际 {qs.count()}"
    return qs.first()


# ══════════════════════════════════════════════════════════════
#  申报与过滤
# ══════════════════════════════════════════════════════════════


def test_missing_citation_rejects_question(world, echo):
    """★★ 一条都不申报 → 这道题不落库（`ai.require_citation` 默认开）。

    ★ 这是「引证契约」区别于「提示词建议」的地方：软约束模型可以不听，
      而且没人知道它没听；硬契约不听就不许入库。
    """
    echo([{"questions": [_item()]}])          # 没有 cited_entry_ids

    out = _gen(world)

    assert out["created_count"] == 0, out
    assert out["failed_count"] == 1
    assert out["failed"][0]["reason"] == "CITATION_MISSING"
    assert "未申报" in out["failed"][0]["error"]
    assert out["citation"]["missing"] == 1
    assert Question.objects.filter(org_id=world["org"].id).count() == 0


def test_out_of_scope_id_is_filtered_and_leaves_no_citation(world, echo):
    """★★ 申报了一个**没注入**的 id → 过滤后为空 → 等同于没申报。

    ★ 若不校验：模型凭印象编一个 id，落库后 `source_ref.cited_entry_ids`
      指向一条别的条目，`cited_count` 就会加到一个**根本没被用**的条目上，
      而这件事在任何界面上都看不出来。
    """
    echo([{"questions": [
        _item(cited_entry_ids=[987654], evidence_quote=BODY_0),
    ]}])

    out = _gen(world)

    assert out["created_count"] == 0, out
    assert out["failed"][0]["reason"] == "CITATION_MISSING"
    assert Question.objects.filter(org_id=world["org"].id).count() == 0
    # 被过滤的 id 必须留痕（不是静默丢弃）
    assert out["citation"]["dropped_ids"] == 1


def test_partially_valid_citation_keeps_only_injected_ids(world, echo):
    """部分越界 → 保留合法的那条，越界的记进 `cited_entry_ids_dropped`。"""
    good = world["entry_ids"][0]
    echo([{"questions": [
        _item(cited_entry_ids=[good, 987654], evidence_quote=BODY_0),
    ]}])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = _only_question(world)
    assert q.source_ref["cited_entry_ids"] == [good]
    assert q.source_ref["cited_entry_ids_dropped"] == [987654]
    assert q.source_ref["citation_state"] == "SUPPORTED"


def test_missing_citation_allowed_when_switch_off(world, echo, monkeypatch):
    """机构关掉强制申报 → 题照落库，但状态如实记 `MISSING`。

    ★ 「关掉开关」不等于「允许无依据」：指标上照样能算出有多少题没依据。
      静默放行才是要避免的。
    """
    monkeypatch.setenv("ZF_AI_REQUIRE_CITATION", "false")
    echo([{"questions": [_item()]}])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = _only_question(world)
    assert q.source_ref["citation_state"] == "MISSING"
    assert q.source_ref["cited_entry_ids"] == []
    # ★ 没引用任何条目 → 引用计数不该动
    assert KnowledgeEntry.objects.get(
        pk=world["entry_ids"][0]).cited_count == 0


# ══════════════════════════════════════════════════════════════
#  quote 校验
# ══════════════════════════════════════════════════════════════


def test_quote_hits_full_content_beyond_prompt_truncation(world, echo):
    """★★ 引用落在第 1500 字之后 → 仍判 SUPPORTED。

    ★ 提示词里的条目正文按 `MAX_KB_ENTRY_CHARS` 截断了，但**校验**必须用
      完整正文。用截断后的正文比对，会把合法的长条目引用判成「编造」，
      而老师只会看到「依据不成立」——排查成本极高。
    """
    long_body = ("填充内容，用于把证据推到截断之外。" * 100) + "尾部证据：自锁与升角有关。"
    assert len(long_body) > 1500

    e = KnowledgeEntry.objects.create(
        org=world["org"], course=world["course"],
        title="超长条目", content=long_body,
    )
    KnowledgeEntryNode.objects.create(
        org=world["org"], entry=e, node=world["node"], weight=1.0,
    )

    echo([{"questions": [
        _item(cited_entry_ids=[e.id], evidence_quote="尾部证据：自锁与升角有关。"),
    ]}])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = _only_question(world)
    assert q.source_ref["citation_state"] == "SUPPORTED"
    assert q.source_ref["citation_hit_entry_id"] == e.id


def test_quote_mismatch_lowers_confidence_but_keeps_question(world, echo):
    """★★ quote 在正文里找不到 → 不丢题，`confidence × 0.7` 记 UNSUPPORTED。

    ★ 为什么不直接毙掉：模型可能是合理转述（「升角小于摩擦角」），
      直接毙会把好题一起毙了。降权 + 标注才是正确的处理 ——
      `confidence` 是老师优先复核的排序依据。
    """
    echo([{"questions": [
        _item(cited_entry_ids=[world["entry_ids"][0]],
              evidence_quote="这句话在所引条目里根本不存在"),
    ]}])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = _only_question(world)
    assert q.source_ref["citation_state"] == "UNSUPPORTED"
    assert q.source_ref["confidence"] == pytest.approx(0.56)  # 0.8 × 0.7
    assert out["citation"]["unsupported"] == 1


def test_quote_match_ignores_punctuation_and_fullwidth(world, echo):
    """「照抄」时标点/全半角走样不算编造。

    ★ 模型抄 `σ=F/A` 时给出 `σ＝F／A`、抄 `0.5mm` 时给出 `0.5 mm`
      是常态。按原样子串比对会把真引用判成编造，误伤率极高。
    """
    echo([{"questions": [
        _item(cited_entry_ids=[world["entry_ids"][0]],
              # 原文：螺纹升角小于当量摩擦角时，连接具有自锁性。
              evidence_quote="螺纹升角，小于；当量摩擦角时：连接具有自锁性"),
    ]}])

    out = _gen(world)
    assert out["created_count"] == 1, out
    assert _only_question(world).source_ref["citation_state"] == "SUPPORTED"


def test_empty_quote_is_unverified_not_unsupported(world, echo):
    """申报了条目但没给 quote → UNVERIFIED（无从校验），不降权。

    ★ 与 UNSUPPORTED 必须区分：前者是「没提供证据」，后者是
      「提供的证据对不上」。混成一个值，就看不出模型在瞎编还是在省字。
    """
    echo([{"questions": [
        _item(cited_entry_ids=[world["entry_ids"][0]]),
    ]}])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = _only_question(world)
    assert q.source_ref["citation_state"] == "UNVERIFIED"
    assert q.source_ref["confidence"] == pytest.approx(0.8)  # 不降权


# ══════════════════════════════════════════════════════════════
#  两级计分（摘自 22 文档 11.3）
# ══════════════════════════════════════════════════════════════


def test_cited_count_only_touches_cited_entries(world, echo):
    """`cited_count` 只加在被**题目自报**的条目上。

    ★ 用注入清单（`kb_entry_ids`）会一次给 6 条都 +1，其中 5 条模型
      根本没看 —— 引用率立刻变成 100%，这个指标就废了。
    """
    e0, e1 = world["entry_ids"][0], world["entry_ids"][1]
    echo([{"questions": [
        _item("螺纹自锁条件是什么？", cited_entry_ids=[e0],
              evidence_quote=BODY_0),
        _item("预紧力如何控制？", cited_entry_ids=[e0, e1],
              evidence_quote="预紧力过大会使螺栓屈服"),
    ]}])

    out = _gen(world, count=2)

    assert out["created_count"] == 2, out
    assert KnowledgeEntry.objects.get(pk=e0).cited_count == 2
    assert KnowledgeEntry.objects.get(pk=e1).cited_count == 1


def test_cited_count_not_bumped_when_question_fails(world, echo):
    """★ 落库失败（查重命中）的题不算「引用过」。

    ★ 否则「引用次数」里混进了不存在的题，采纳效率的分母虚高。
    """
    QuestionService.create_question(
        org_id=world["org"].id, course_id=world["course"].id,
        question_type="SINGLE_CHOICE",
        stem_text="螺纹自锁的条件是什么？",
        answer={"value": "A"},
        options=[
            {"label": "A", "content": "升角小于当量摩擦角"},
            {"label": "B", "content": "升角大于当量摩擦角"},
            {"label": "C", "content": "与升角无关"},
            {"label": "D", "content": "取决于螺母材料"},
        ],
        check_duplicate=False,
        created_by_id=world["teacher"].id,
    )
    e0 = world["entry_ids"][0]
    echo([{"questions": [
        _item("螺纹自锁的条件是什么？", cited_entry_ids=[e0],
              evidence_quote=BODY_0),
    ]}])

    out = _gen(world)

    assert out["created_count"] == 0
    assert out["failed"][0].get("duplicate_id")
    assert KnowledgeEntry.objects.get(pk=e0).cited_count == 0


def test_approve_backfills_adopted_once(world, echo):
    """审核通过 → 被引用的条目 `adopted_count + 1`，且**只算一次**。

    ★ 幂等靠 `source_ref.adopted_counted`：打回后重新通过会把采纳数
      算两遍，而指标上只表现为「采纳率偏高」，没有任何报错可查。
    """
    e0 = world["entry_ids"][0]
    echo([{"questions": [
        _item(cited_entry_ids=[e0], evidence_quote=BODY_0),
    ]}])
    out = _gen(world)
    qid = out["created"][0]["question_id"]

    QuestionService.approve_question(
        org_id=world["org"].id, question_id=qid,
        operator_id=world["teacher"].id,
    )
    assert KnowledgeEntry.objects.get(pk=e0).adopted_count == 1
    assert Question.objects.get(pk=qid).source_ref["adopted_counted"] is True

    # 模拟「打回 → 再次通过」：状态回到 DRAFT，计数标记仍在
    Question.objects.filter(pk=qid).update(status="DRAFT")
    QuestionService.approve_question(
        org_id=world["org"].id, question_id=qid,
        operator_id=world["teacher"].id,
    )
    assert KnowledgeEntry.objects.get(pk=e0).adopted_count == 1, (
        "重复通过不该重复计采纳")


def test_health_reports_citation_rate(world, echo):
    """健康度里有「引用率」这个读数 —— 契约有没有生效的唯一直接证据。

    ★ 契约上线前它恒为 0（没有任何写入点）。若上线后仍是 0，
      说明模型在申报但代码没在记，或者压根没落库成功。
    """
    echo([{"questions": [
        _item(cited_entry_ids=[world["entry_ids"][0]],
              evidence_quote=BODY_0),
    ]}])
    _gen(world)

    h = KnowledgeEntrySelector.health(world["org"].id)

    assert h.total_entries == 2
    assert h.cited_entries == 1
    assert h.cited_total == 1
    assert h.citation_rate == pytest.approx(0.5)
    # 还没审核 → 采纳效率的分母是 1、分子是 0
    assert h.adoption_efficiency == pytest.approx(0.0)


# ══════════════════════════════════════════════════════════════
#  脱敏还原（顺带修的缺陷 B）
# ══════════════════════════════════════════════════════════════


def test_model_output_tokens_are_restored_before_storage(world, echo):
    """★★ 脱敏 → 模型 → **还原** → 校验 → 落库，整条链要通。

    ★ `AIResult.data` 是**未还原**的（编排层明确要求调用方显式调
      `restored_data`）。漏了这一步有两个后果，都不报错：
        · 题干入库带 token，学生看到「P3a1b2c3d4 的螺纹自锁…」
        · quote 带 token，与库里的**明文**正文比对永远不命中 →
          所有引证都被判 UNSUPPORTED，老师以为模型在编
    """
    from apps.ai.masking import stable_token

    e = KnowledgeEntry.objects.create(
        org=world["org"], course=world["course"],
        title="实训记录",
        content="张小明同学在实训中确认：螺纹升角小于当量摩擦角时自锁。",
    )
    KnowledgeEntryNode.objects.create(
        org=world["org"], entry=e, node=world["node"], weight=1.0,
    )
    token = stable_token("generic", "张小明同学")

    echo([{"questions": [
        _item(
            # 模型看到的是 token，抄回来也是 token
            stem=f"{token}在实训车间拧紧螺栓时应如何判断自锁？",
            cited_entry_ids=[e.id],
            evidence_quote=f"{token}在实训中确认：螺纹升角小于当量摩擦角时自锁。",
        ),
    ]}])

    out = _gen(world)

    assert out["created_count"] == 1, out
    q = _only_question(world)
    assert token not in q.stem_text
    assert "张小明同学" in q.stem_text
    # ★ quote 也还原了 → 与库里的明文正文命中
    assert q.source_ref["citation_state"] == "SUPPORTED"
    assert q.source_ref["evidence_quote"].startswith("张小明同学")
