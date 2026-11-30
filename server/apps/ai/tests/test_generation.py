"""AI 生题（U28c）· 单测。

★★ 为什么这一组必须存在：生题的错误**全都不报错**，只是产出假象。

  这一组盯的是「看起来成功、实际没有」的四类假象：

    · **假成功**：任务返回 SUCCESS，题库里一道题都没有
      → `test_provider_failure_creates_no_question`
    · **假审核**：模型输出里带 `status=APPROVED`，题目直接进组卷池
      → `test_draft_status_cannot_be_overridden_by_model_output`
    · **假通过**：模型给「对/错」，落库成 A/B 之外的标签，学生端点不到
      → `test_true_false_chinese_answer_becomes_bool`
    · **假完成**：进度条停在「3/5」而任务已结束
      → `test_model_returns_fewer_than_requested_still_reaches_total`

  端到端脚本（`verify_ai_generation.py`）能守住「接口通、字段在」，
  守不住上面这些语义。而它们的共同后果是：**老师以为题已经生成了**，
  过两天组卷时发现题库里没有，或者学生端点不了选项。
"""

from __future__ import annotations

import pytest

from apps.ai.generation import generate_questions
from apps.common import task_runs
from apps.common.constants import QuestionSourceType, QuestionStatus
from apps.common.models import TaskKind, TaskRunStatus
from apps.knowledge.models import KnowledgeEntry, KnowledgeEntryNode
from apps.questionbank.models import Question

pytestmark = pytest.mark.django_db


class AllModelsDown(Exception):
    """让 echo 抛出「所有模型都不可用」。

    ★ 不用 `ProviderUnavailable`：编排层会把它当成**单模型**故障并降级到
      下一条路由，而这里要测的是「全部模型都挂」时的终态。
      用一个编排层认不出的异常，`_invoke` 会直接抛出，
      编排层按通用失败处理 —— 这才是真实的「厂商整个不可用」。
    """

    def __init__(self) -> None:
        super().__init__("所有模型均不可用")


# ══════════════════════════════════════════════════════════════
#  夹具
# ══════════════════════════════════════════════════════════════

# ★ `world` / `echo` / `_keep_db_connection` 在 `conftest.py`：
#   新增的提示词用例也要用同一份，复制会分叉。


def _single_choice(stem: str, answer: str = "A", **kw):
    """造一条模型输出形态的单选题。"""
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
        **kw,
    }


def _out(world, items):
    """把若干「模型输出形态的题」包成一次模型输出，并补上引证。

    ★ 为什么补 `cited_entry_ids`：引证契约（P1-A）默认**强制**，
      不申报的题会被判 `CITATION_MISSING` 并拒绝落库 —— 那是正确行为。
      所以这里补的是「一个合规模型会怎么输出」，不是给测试开后门。
      要测「不申报」的场景，直接构造原始 dict，别走这个 helper。
    """
    ids = world["entry_ids"][:1]
    filled = [
        it if "cited_entry_ids" in it else {**it, "cited_entry_ids": ids}
        for it in items
    ]
    return {"questions": filled}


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
#  正常路径
# ══════════════════════════════════════════════════════════════


def test_generates_draft_questions(world, echo):
    """正常生成：3 道题落在题库，状态 DRAFT、来源 AI_GENERATED。"""
    echo([
        _out(world, [
            _single_choice("螺纹自锁的条件是什么？"),
            _single_choice("螺纹升角越大越容易自锁吗？", answer="B"),
            _single_choice("预紧力过大会导致什么？", answer="C"),
        ]),
    ])

    out = _gen(world, count=3)

    assert out["status"] == "OK"
    assert out["created_count"] == 3
    assert out["failed_count"] == 0
    assert Question.objects.filter(
        org_id=world["org"].id).count() == 3

    for q in Question.objects.filter(org_id=world["org"].id):
        assert q.status == QuestionStatus.DRAFT
        assert q.source_type == QuestionSourceType.AI_GENERATED
        # ★ source_ref 是「这道题哪次调用生成的」的唯一线索
        assert q.source_ref.get("ai_call_log_id") is not None
        assert q.source_ref.get("kb_entry_ids")
        # 知识点必须关联上，否则生题等于「出了题但不知道考什么」
        assert q.knowledge_links.count() == 1


def test_draft_status_cannot_be_overridden_by_model_output(world, echo):
    """★★ 模型输出里塞 `status=APPROVED` 不生效 —— 落库恒 DRAFT。

    ★ 这条防的是「假审核」：AI 生成的题绕过老师直接进组卷池，
      而试卷上会出现一道没人看过的题。`_normalize` 只取白名单字段，
      `status` 不在其中 —— 这条测试把「白名单」这件事钉住。
    """
    item = _single_choice("螺纹自锁的判定依据？")
    item["status"] = "APPROVED"
    item["reviewed_by"] = 1
    echo([_out(world, [item])])

    out = _gen(world)
    assert out["created_count"] == 1
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert q.status == QuestionStatus.DRAFT
    assert q.reviewed_at is None


# ══════════════════════════════════════════════════════════════
#  输出归一化（模型的自由形态 → 严格形态）
# ══════════════════════════════════════════════════════════════


def test_lowercase_option_labels_are_normalized(world, echo):
    """模型给 `label: "a"` 也要能落库。

    ★ `create_question` 要求标签依次 A/B/C/D，小写会直接抛
      「选项标签必须依次为 [...]」。而模型给小写**不是答错了**，
      是格式随意 —— 判成失败会让生题成功率莫名其妙地低。
    """
    item = _single_choice("螺纹自锁条件？")
    for o in item["options"]:
        o["label"] = o["label"].lower()
    item["answer"] = {"value": "a"}
    echo([_out(world, [item])])

    out = _gen(world)
    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert [o.label for o in q.options.order_by("sort_order")] == [
        "A", "B", "C", "D"]
    assert q.answer == {"value": "A"}


def test_true_false_chinese_answer_becomes_bool(world, echo):
    """★★ 判断题答案给「正确」→ 落库成布尔 `true`，选项用规范标签。

    ★ 这条防的是「假通过」：`question.answer` 存 `{"value": "正确"}`
      时，判分会把它当成非布尔值，而 `_correct_labels` 对判断题只认
      `answer["value"] is True`。结果**所有判断题都算错**，
      而界面上看不出任何异常。
    """
    echo([_out(world, [{
        "stem": "螺纹连接在振动下会自行松脱。",
        "options": [{"label": "对", "content": "正确"},
                    {"label": "错", "content": "错误"}],
        "answer": {"value": "正确"},
        "explanation": "振动会使摩擦力瞬时减小，导致松脱。",
    }])])

    out = _gen(world, question_type="TRUE_FALSE")
    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert q.answer == {"value": True}
    # ★ 选项必须是系统规范值（学生端按它渲染可点选项）
    assert [o.label for o in q.options.order_by("sort_order")] == ["A", "B"]
    assert [o.content_text for o in q.options.order_by("sort_order")] == [
        "正确", "错误"]


def test_answer_outside_options_is_a_failed_item(world, echo):
    """答案 E 不在 A–D 里 → 记失败项，不落库。"""
    item = _single_choice("螺纹自锁条件？", answer="E")
    echo([_out(world, [item])])

    out = _gen(world)
    assert out["created_count"] == 0
    assert out["failed_count"] == 1
    assert "不在选项" in out["failed"][0]["error"]
    assert Question.objects.filter(org_id=world["org"].id).count() == 0


def test_html_stem_is_flattened(world, echo):
    """模型在题干里塞 HTML → `stem_text` 必须是纯文本。

    ★ 不处理的话 `stem_hash` 会按带标签的文本算，
      查重就永远命不中同一道题的纯文本版本 —— 而这两条
      在老师眼里是同一道题。
    """
    item = _single_choice("<p>螺纹自锁的<strong>条件</strong>是什么？</p>")
    echo([_out(world, [item])])

    out = _gen(world)
    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert "<" not in q.stem_text
    assert "螺纹自锁的条件是什么" in q.stem_text


# ══════════════════════════════════════════════════════════════
#  部分失败与进度口径
# ══════════════════════════════════════════════════════════════


def test_duplicate_stem_is_reported_as_failed_item(world, echo):
    """★ 查重命中 → 失败项**带重复题目 id**，其余题照常落库。

    ★ 为什么不能整批回滚：5 道题里 2 道重复，另外 3 道是有用的。
      整批回滚会让老师「生成了 5 道，一道没得到」，而原因只是其中 2 道重复。
      这是「逐项独立、部分成果有价值」的又一次适用（与批改同一判断）。
    """
    from apps.questionbank.services import QuestionService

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
    dup_id = Question.objects.get(stem_text="螺纹自锁的条件是什么？").id

    echo([_out(world, [
        _single_choice("螺纹自锁的条件是什么？"),   # 与已有题重复
        _single_choice("预紧力的控制方法有哪些？", answer="B"),
    ])])

    out = _gen(world, count=2)

    assert out["created_count"] == 1
    assert out["failed_count"] == 1
    assert out["failed"][0].get("duplicate_id") == dup_id
    # 总数 2 条（已有 1 + 新增 1）
    assert Question.objects.filter(org_id=world["org"].id).count() == 2


def test_model_returns_fewer_than_requested_still_reaches_total(world, echo):
    """★★ 要 5 道、模型只给 2 道 → 差额算失败，进度必须到 100%。

    ★ 这条防的是「假完成」：不补差额的话 `done/total` 停在 2/5，
      进度条永远转圈，而任务其实已经结束 —— 老师会一直等。
    """
    echo([_out(world, [
        _single_choice("螺纹自锁条件是什么？"),
        _single_choice("预升角与自锁的关系？", answer="B"),
    ])])

    run = task_runs.create_run(
        org_id=world["org"].id, kind=TaskKind.AI_GENERATE,
        created_by_id=world["teacher"].id,
        biz_type="knowledge_node", biz_id=world["node"].id, total=5,
    )
    out = _gen(world, count=5, run_id=run.id)

    assert out["created_count"] == 2
    assert out["failed_count"] == 3
    run.refresh_from_db()
    assert run.done == 5, f"进度应到 5/5，实际 {run.done}/{run.total}"
    assert run.failed == 3


def test_more_questions_than_requested_are_trimmed(world, echo):
    """模型给 4 道、老师只要 2 道 → 只落 2 道。

    ★ 多出的不落库：老师说 2 道，生成 4 道会让人以为要审核 4 道。
    """
    echo([_out(world, [
        _single_choice(f"螺纹自锁条件是什么（第 {i} 问）？")
        for i in range(4)
    ])])

    out = _gen(world, count=2)
    assert out["created_count"] == 2
    assert Question.objects.filter(org_id=world["org"].id).count() == 2


# ══════════════════════════════════════════════════════════════
#  闸门与失败（防假成功）
# ══════════════════════════════════════════════════════════════


def test_no_kb_entries_generates_with_warning(world, echo):
    """★★ D7：知识库为空 → 不再拒绝，照常生成并回软提示。

    条目改六段结构后，条数不再是质量信号；0 条只提示质量风险，
    不再用「防幻觉」的名义静默卡住老师。
    ★ 0 条时没有可申报依据，`cited_entry_ids` 必须显式给空数组。
    """
    KnowledgeEntryNode.objects.all().delete()
    KnowledgeEntry.objects.all().delete()

    p = echo([_out(world, [_single_choice(
        "零依据仍应生成", cited_entry_ids=[], evidence_quote="")])])
    out = _gen(world)

    assert out["status"] == "SUCCESS"
    assert out["created_count"] == 1
    assert Question.objects.filter(org_id=world["org"].id).count() == 1
    assert "暂无知识库参考依据" in out["kb_warning"]
    # ★ provider 被调用 —— 数量门禁取消后不再有「静默省钱」路径
    assert p.calls


def test_provider_failure_creates_no_question(world, echo):
    """★★ 模型调用失败 → 一道题都不落库，状态是失败。

    ★ 这是本单元最重要的一条：`tasks.py` 的 U28b 注解里写过
      「能入队、能报进度、但生成不出题」的任务比 `wired: False` 更糟。
      这条测试把「失败时必须真的没有题」钉住 —— 而不是只看返回值。
    """
    from apps.ai.providers import ProviderUnavailable

    # ★ 用真实的 `ProviderUnavailable`：这才是产品会遇到的情况
    #   （没配 Key / 厂商 5xx）。编排层会尝试降级到下一条路由，
    #   只有一条候选时最终返回 FAILED。
    #   给两条：内容类失败时编排层会追加纠正提示重试一次。
    echo([ProviderUnavailable("未配置模型服务"),
          ProviderUnavailable("未配置模型服务")])

    out = _gen(world)

    assert out["status"] != "OK"
    assert out["created_count"] == 0
    assert out["failed_count"] >= 1
    assert Question.objects.filter(org_id=world["org"].id).count() == 0


def test_task_is_failed_when_nothing_created(world, echo):
    """★★ 一道都没成 → `TaskRun` 必须是 FAILED，不是 PARTIAL。

    ★ 报 PARTIAL 会让界面显示「部分成功」，老师去题库找那几道成功的
      —— 一道都没有。这是「全员失败」与「部分失败」的区别。
    """
    from apps.ai.tasks import generate_questions_task

    echo([AllModelsDown(), AllModelsDown()])

    run = task_runs.create_run(
        org_id=world["org"].id, kind=TaskKind.AI_GENERATE,
        created_by_id=world["teacher"].id,
        biz_type="knowledge_node", biz_id=world["node"].id, total=2,
    )
    generate_questions_task(
        run_id=run.id, org_id=world["org"].id,
        operator_id=world["teacher"].id, node_ids=[world["node"].id],
        question_type="SINGLE_CHOICE", count=2,
    )
    run.refresh_from_db()
    assert run.status == TaskRunStatus.FAILED
    assert Question.objects.filter(org_id=world["org"].id).count() == 0


def test_task_is_success_when_all_created(world, echo):
    """全部成功 → SUCCESS 且 `question_ids` 可在任务详情里查到。"""
    from apps.ai.tasks import generate_questions_task

    echo([_out(world, [
        _single_choice("螺纹自锁条件是什么？"),
        _single_choice("预紧力如何控制？", answer="B"),
    ])])

    run = task_runs.create_run(
        org_id=world["org"].id, kind=TaskKind.AI_GENERATE,
        created_by_id=world["teacher"].id,
        biz_type="knowledge_node", biz_id=world["node"].id, total=2,
    )
    generate_questions_task(
        run_id=run.id, org_id=world["org"].id,
        operator_id=world["teacher"].id, node_ids=[world["node"].id],
        question_type="SINGLE_CHOICE", count=2,
    )
    run.refresh_from_db()
    assert run.status == TaskRunStatus.SUCCESS
    assert run.result["created_count"] == 2
    assert len(run.result["question_ids"]) == 2

    # ★★ `result.created` 必须带**清单摘要**。
    #
    #   queued 模式下前端只能从 `/api/v1/tasks/{id}/` 拿结果 ——
    #   只有一串 id 的话，界面就是「#1234、#1235」，老师无法判断
    #   这批题值不值得逐道打开，只能全点一遍。
    #
    #   ★ 但只能存**摘要**：`TaskRun` 是审计凭证，不是题目副本。
    #     正文在 `question` 表，写全文会让任务表随生成次数线性膨胀，
    #     拖慢每一次列表查询。
    digest = run.result["created"]
    assert len(digest) == 2
    assert all("question_id" in c for c in digest)
    assert all(c["stem"] for c in digest), "题干摘要不能为空"
    assert all(len(c["stem"]) <= 80 for c in digest), "摘要必须是截断的，不是全文"


def test_partial_when_some_duplicated(world, echo):
    """部分成功 → PARTIAL，且 `result.failed` 里能看到原因。"""
    from apps.ai.tasks import generate_questions_task
    from apps.questionbank.services import QuestionService

    QuestionService.create_question(
        org_id=world["org"].id, course_id=world["course"].id,
        question_type="SINGLE_CHOICE",
        stem_text="螺纹自锁条件是什么？",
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
    echo([_out(world, [
        _single_choice("螺纹自锁条件是什么？"),
        _single_choice("预紧力如何控制？", answer="B"),
    ])])

    run = task_runs.create_run(
        org_id=world["org"].id, kind=TaskKind.AI_GENERATE,
        created_by_id=world["teacher"].id,
        biz_type="knowledge_node", biz_id=world["node"].id, total=2,
    )
    generate_questions_task(
        run_id=run.id, org_id=world["org"].id,
        operator_id=world["teacher"].id, node_ids=[world["node"].id],
        question_type="SINGLE_CHOICE", count=2,
    )
    run.refresh_from_db()
    assert run.status == TaskRunStatus.PARTIAL
    assert run.failed == 1
    assert run.result["failed"][0].get("duplicate_id")


# ══════════════════════════════════════════════════════════════
#  认知层级（D1）
# ══════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("APPLY", "APPLY"),
        ("apply", "APPLY"),
        ("应用", "APPLY"),
        ("识记", "REMEMBER"),
        ("分析", "ANALYZE"),
        # ★ Bloom 六档里的词汇：**不猜**最近的档
        ("评价", None),
        ("创造", None),
        ("中等偏上", None),
        (None, None),
    ],
)
def test_cognitive_level_normalization(world, echo, given, expected):
    """模型给的认知层级 → 4 档；认不出就留空。

    ★ 为什么「评价/创造」必须留空而不是映射成「分析」：
      猜一个最近的档填进去，教研统计里就混进了系统编的数。
      空着至少能如实显示「还有多少题没标」。
    """
    from apps.questionbank.models import Question

    extra = {} if given is None else {"cognitive_level": given}
    echo([_out(world, [_single_choice("螺纹自锁条件是什么？", **extra)])])

    out = _gen(world, count=1)

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert q.cognitive_level == expected


# ══════════════════════════════════════════════════════════════
#  配图声明（B5 · figure_spec）
# ══════════════════════════════════════════════════════════════
#
# ★★ 这一组守的是「模型说了，系统收了吗」。
#
#    B5 之前 system prompt 写的是「不允许出现『如图所示』而实际没有图」，
#    实际效果不是「题都自洽」，而是**模型干脆不出需要图的题** ——
#    机械制图、机构简图这类课，题几乎全部要配图才成立。
#
#    加了 `figure_spec` 之后，最典型的失效形态是「模型给了、`_normalize`
#    没读、落库时丢掉」，而它**不报错**：题目照样落库、接口照样 200，
#    只是 `source_ref` 里没有这个键。表现是「AI 好像从来不需要配图」。
#
#    所以每条用例都从**模型输出**开始，一路断到 `source_ref` 与返回回执。


def _figure_question(stem: str, spec: dict | None, **kw):
    """造一条带 `figure_spec` 的模型输出形态的单选题。"""
    extra = {} if spec is None else {"figure_spec": spec}
    return _single_choice(stem, **extra, **kw)


def test_figure_spec_lands_in_source_ref(world, echo):
    """模型声明「四个选项各是一张图」→ 落 `source_ref.figure_spec`。"""
    spec = {
        "needed": True,
        "kind": "OPTION",
        "figure_type": "THREE_VIEW",
        "view_kind": "FRONT",
        "subject_shape": "阶梯轴",
        "description": "四个主视图，其中一个漏画中心线",
        "labels": ["φ20"],
    }
    echo([_out(world, [
        _figure_question("如图所示的阶梯轴，主视图漏画了哪条线？", spec),
    ])])

    out = _gen(world, count=1)

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    got = (q.source_ref or {}).get("figure_spec")
    assert got is not None, "figure_spec 没落进 source_ref"
    assert got["kind"] == "OPTION"
    assert got["source"] == "MODEL"
    # ★ 这一维是图族匹配的键，丢了就等于「模型说了要什么，系统没记住」
    assert got["subject_shape"] == "阶梯轴"
    assert got["figure_type"] == "THREE_VIEW"
    assert got["view_kind"] == "FRONT"
    # ★ 界面上那句中文由后端拼（前端不解释 kind）
    assert out["created"][0]["figure"]["text"] == "需配 4 张同族图"
    assert out["figure_needed"] == {
        "stem": 0, "option": 1, "undeclared": 0, "unknown": 0,
    }


def test_no_figure_spec_key_when_not_needed(world, echo):
    """不需要图的题**不留下** `figure_spec` 键。

    ★ 写成 `{"needed": false}` 会让「按需配图筛题」这个条件恒成立 ——
      每道题都有这个键，等于这个字段没有区分度。
    """
    echo([_out(world, [_figure_question("螺纹自锁条件是什么？", None)])])

    out = _gen(world, count=1)

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    assert "figure_spec" not in (q.source_ref or {})
    # ★ 返回里也不带 `figure` 键（不是带一个空对象）
    assert "figure" not in out["created"][0]
    assert out["figure_needed"] == {
        "stem": 0, "option": 0, "undeclared": 0, "unknown": 0,
    }


def test_undeclared_figure_mention_is_recorded(world, echo):
    """题干提了「如图」但模型没声明 → 如实留痕，不猜要什么图。

    ★★ 这道题落库后会被 `usable_for_paper()` 的「提到图但无图」永久拦住。
      不留痕的话，老师只看到「这题进不了组卷池」，永远猜不到原因是缺图。
    """
    echo([_out(world, [
        _figure_question("如图所示的四杆机构，AB 是曲柄吗？", None),
    ])])

    out = _gen(world, count=1)

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    got = (q.source_ref or {}).get("figure_spec")
    assert got is not None and got["source"] == "UNDECLARED"
    # ★ 不猜：kind/description 都留空，只写「模型没说明」
    assert got["kind"] == ""
    assert got["description"] == ""
    assert "如图" in got["mention_keywords"]
    assert out["figure_needed"]["undeclared"] == 1
    assert out["created"][0]["figure"]["text"] == "题干提到图，但没说明要配什么图"


def test_option_kind_on_non_choice_is_downgraded_not_fatal(world, echo):
    """简答题声明了选项图 → 降级留痕，题照常落库。

    ★ 题型是老师指定的，不能因为模型声明了就改题型；
      但也不能因为一句说明不成立就废掉一道题 —— spec 是附加信息。
    """
    echo([_out(world, [
        {
            "stem": "简述螺纹连接的自锁条件。",
            "options": [],
            "answer": {"value": "升角小于当量摩擦角"},
            "figure_spec": {"needed": True, "kind": "OPTION",
                            "description": "四张图选一张"},
        },
    ])])

    out = _gen(world, count=1, question_type="SHORT_ANSWER")

    assert out["created_count"] == 1, out
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    got = (q.source_ref or {})["figure_spec"]
    assert got["kind"] == "", "kind 应被降级为空（不能落成 OPTION）"
    assert "选项图只能用于选择题" in got["conflict"]
    # ★ 冲突没被算进任何一种已知分类
    assert out["figure_needed"]["unknown"] == 1


@pytest.mark.parametrize(
    ("spec", "bad_field"),
    [
        ({"needed": True, "kind": "FIGURE"}, "kind"),
        ({"needed": True, "figure_type": "结构图"}, "figure_type"),
        ({"needed": True, "view_kind": "斜视"}, "view_kind"),
    ],
)
def test_unrecognized_figure_field_is_dropped_not_guessed(
    world, echo, spec, bad_field,
):
    """`kind` / `figure_type` / `view_kind` 认不出 → 留空 + 进 `dropped`。

    ★ 不猜的理由：填错会让图库按**错误条件**筛出一批无关的图，
      比留空更费老师时间（留空至少是「你自己看一眼」）。
    """
    echo([_out(world, [_figure_question("如图所示，该零件怎么加工？", spec)])])

    out = _gen(world, count=1)

    assert out["created_count"] == 1, f"spec 有问题不该废掉整道题：{out}"
    q = Question.objects.get(pk=out["created"][0]["question_id"])
    got = (q.source_ref or {})["figure_spec"]
    assert got[bad_field] == ""
    assert any(d.startswith(bad_field + "=") for d in got["dropped"])
