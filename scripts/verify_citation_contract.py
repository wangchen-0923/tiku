"""引证契约 + 答案反查 + 两级计分（P1）· 真库验收。

═══════════════════════════════════════════════════════════════════════
为什么需要这个脚本（2026-10-27）
═══════════════════════════════════════════════════════════════════════

P0 之前，知识库在数据上**完全看不出被用过**：110 条条目 `adopted_count`
全 0、108 条关联 `weight` 全 1.00 —— 因为「注入 ≠ 依据」：
把 6 条条目塞进 payload，系统无法区分「模型用了条目」和「模型无视条目」。

P1 把软约束变成硬契约：模型逐题申报 `cited_entry_ids` + `evidence_quote`，
服务端校验申报是否成立。单测（`test_citation_contract.py` /
`test_answer_verify.py`）锁住了每一环，但**锁不住真库上的三件事**：

  1. 迁移真的加了 `knowledge_entry.cited_count` 这一列
  2. 计数落在**题目自报**的条目上，不是注入清单
  3. 审核通过真的回填 `adopted_count`，且重复通过不会重复计

出口判据（全部机器可判定）：

    未申报 → 不落库；越界 id → 过滤并留痕；
    长条目尾部引用 → SUPPORTED（用**完整正文**比对，不是截断后的）；
    quote 编造 → UNSUPPORTED 且 confidence × 0.7；
    答案反查 → 与既定答案不一致的题标 SUSPECT，题仍在；
    cited_count 只加被引用条目；approve 后 adopted_count + 1 且幂等。

═══════════════════════════════════════════════════════════════════════
零残留
═══════════════════════════════════════════════════════════════════════

整段包在 `transaction.atomic()` 里，跑完抛 `_ForcedRollback` → 整体回滚。
构造的机构/课程/条目/题目/调用日志**从未提交**。

★ 不按前缀清理：库里是真实题库，题干一旦巧合命中前缀就是数据事故。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from decimal import Decimal  # noqa: E402

from django.db import transaction  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.ai.generation import generate_questions  # noqa: E402
from apps.ai.models import AICallLog  # noqa: E402
from apps.ai.providers import EchoProvider, get_provider, register  # noqa: E402
from apps.billing.services import grant_to_user  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Course,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
)
from apps.knowledge.selectors import KnowledgeEntrySelector  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402
from apps.questionbank.services import QuestionService  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []

#: 第一条条目的原文（quote 命中它）
BODY_0 = "螺纹升角小于当量摩擦角时，连接具有自锁性。"
#: 第二条条目（用于「只给被引用的条目计数」）
BODY_1 = "预紧力过大会使螺栓屈服，常用扭矩法或转角法控制。"


class _ForcedRollback(Exception):
    """断言跑完后强制回滚，保证零残留。"""


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'[OK]  ' if ok else '[FAIL]'} {name}"
          + (f"  —— {detail}" if detail else ""))


# ══════════════════════════════════════════════════════════════
#  夹具（全部自建，跑完回滚）
# ══════════════════════════════════════════════════════════════


class World:
    def __init__(self) -> None:
        self.org = Org.objects.create(name="ZFP1 引证自检", type=OrgType.SCHOOL)
        self.teacher = User.objects.create_user(
            username="zfp1_t1", password="Zf@123456",
            role=Role.TEACHER, org=self.org,
        )
        self.course = Course.objects.create(
            org=self.org, name="机械基础", code="ZFP1JX")
        self.node = KnowledgeNode.objects.create(
            org=self.org, course=self.course, subject="ZFP1JX",
            name="螺纹连接", code="ZFP1JX-K01",
        )
        self.e0 = self._entry("螺纹的自锁条件", BODY_0)
        self.e1 = self._entry("预紧力控制", BODY_1)
        # 超长条目：证据被推到 1500 字之后
        self.e_long = self._entry(
            "超长条目",
            ("填充内容，用于把证据推到截断之外。" * 100)
            + "尾部证据：自锁与升角有关。",
        )
        grant_to_user(org_id=self.org.id, user_id=self.teacher.id,
                      amount=Decimal("10000"), period="2026-10")

    def _entry(self, title: str, body: str) -> KnowledgeEntry:
        e = KnowledgeEntry.objects.create(
            org=self.org, course=self.course, title=title, content=body)
        KnowledgeEntryNode.objects.create(
            org=self.org, entry=e, node=self.node, weight=1.0)
        return e


def choice(stem: str, answer: str = "A", **kw) -> dict:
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


def verify_reply(*answers: str) -> dict:
    return {"answers": [
        {"index": i, "answer": a, "reason": "按题干条件判断", "confident": True}
        for i, a in enumerate(answers, start=1)
    ]}


def arm(script: list) -> EchoProvider:
    p = EchoProvider(script=list(script))
    register(p)
    return p


def gen(world: World, **kw) -> dict:
    defaults = dict(
        org_id=world.org.id,
        operator_id=world.teacher.id,
        node_ids=[world.node.id],
        question_type="SINGLE_CHOICE",
        count=1,
    )
    defaults.update(kw)
    return generate_questions(**defaults)


def last_question(world: World) -> Question:
    return (
        Question.objects.filter(org_id=world.org.id)
        .order_by("-id").first()
    )


# ══════════════════════════════════════════════════════════════
#  断言
# ══════════════════════════════════════════════════════════════


def _run(world: World) -> None:
    # ══════════════ A 申报与过滤 ══════════════
    print("\n【A】引证申报：不申报不落库，越界 id 过滤留痕")

    arm([{"questions": [choice("螺纹自锁的条件是什么？")]}, {"answers": []}])
    d = gen(world)
    check("A1 未申报依据 → 一道都不落库",
          d["created_count"] == 0, str(d["created_count"]))
    check("A2 失败原因码是 CITATION_MISSING",
          (d["failed"] or [{}])[0].get("reason") == "CITATION_MISSING",
          str(d["failed"])[:90])
    check("A3 回执里 missing 计数为 1",
          d["citation"]["missing"] == 1, str(d["citation"]))

    arm([{"questions": [
        choice("螺纹自锁的条件是什么？", cited_entry_ids=[world.e0.id, 987654],
               evidence_quote=BODY_0),
    ]}, {"answers": []}])
    d = gen(world)
    q = last_question(world)
    check("A4 越界 id 被过滤，合法的那条保留",
          q is not None and q.source_ref["cited_entry_ids"] == [world.e0.id],
          str(q.source_ref.get("cited_entry_ids") if q else None))
    check("A5 越界 id 留痕（不静默丢）",
          q is not None
          and q.source_ref.get("cited_entry_ids_dropped") == [987654],
          str(q.source_ref.get("cited_entry_ids_dropped") if q else None))
    check("A6 回执里 dropped_ids 计数为 1",
          d["citation"]["dropped_ids"] == 1, str(d["citation"]))

    # ══════════════ B quote 校验 ══════════════
    print("\n【B】quote 校验：命中完整正文 / 编造降权")

    arm([{"questions": [
        choice("长条目里的自锁条件是什么？",
               cited_entry_ids=[world.e_long.id],
               evidence_quote="尾部证据：自锁与升角有关。"),
    ]}, {"answers": []}])
    gen(world)
    q = last_question(world)
    check("B1 证据落在 1500 字之后仍判 SUPPORTED（用完整正文比对）",
          q.source_ref["citation_state"] == "SUPPORTED",
          str(q.source_ref.get("citation_state")))
    check("B2 记下了命中的条目 id",
          q.source_ref.get("citation_hit_entry_id") == world.e_long.id,
          str(q.source_ref.get("citation_hit_entry_id")))

    arm([{"questions": [
        choice("quote 编造的题？", cited_entry_ids=[world.e0.id],
               evidence_quote="这句话在所引条目里根本不存在"),
    ]}, {"answers": []}])
    gen(world)
    q = last_question(world)
    check("B3 quote 对不上 → UNSUPPORTED（不丢题）",
          q.source_ref["citation_state"] == "UNSUPPORTED",
          str(q.source_ref.get("citation_state")))
    # ★★ 2026-12-06 契约变更（方案 49 §B5.11）：置信度从「模型自报 × 0.7」
    #   改为**四因子加权** `0.40×引文 + 0.25×块质量 + 0.20×锚点 + 0.15×自洽`。
    #   未支持 → 引文因子 0 → 0.40×0 + 0.25 + 0.20 + 0.15 = **0.60**。
    #   ★ 判据改的是"具体数值"，不是"有没有惩罚"：下面两条同时守住
    #     「必须显著低于模型自报」与「引文因子必须是 0」，
    #     避免以后有人把公式一改就悄悄不再惩罚。
    _conf = float(q.source_ref["confidence"])
    _model_conf = float(q.source_ref.get("model_confidence") or 0.8)
    check("B4 未支持时引文因子归零（四因子公式 → 0.60）",
          abs(_conf - 0.60) < 1e-6, str(q.source_ref.get("confidence")))
    check("B4b 未支持时置信度必须显著低于模型自报",
          _conf < _model_conf - 0.15, f"{_conf} vs {_model_conf}")
    check("B4c 置信度分解里引文因子 = 0",
          float((q.source_ref.get("confidence_parts") or {}).get("citation", -1)) == 0.0,
          str(q.source_ref.get("confidence_parts")))

    arm([{"questions": [
        choice("标点与全半角走样的引用？", cited_entry_ids=[world.e0.id],
               evidence_quote="螺纹升角，小于；当量摩擦角时：连接具有自锁性"),
    ]}, {"answers": []}])
    gen(world)
    q = last_question(world)
    check("B5 标点/全半角差异不算编造",
          q.source_ref["citation_state"] == "SUPPORTED",
          str(q.source_ref.get("citation_state")))

    # ══════════════ C 两级计分 ══════════════
    print("\n【C】两级计分：引用只算自报条目，采纳只在审核通过时回填")

    c0_before = KnowledgeEntry.objects.get(pk=world.e0.id).cited_count
    c1_before = KnowledgeEntry.objects.get(pk=world.e1.id).cited_count
    arm([{"questions": [
        choice("只引用第一条条目的题？", cited_entry_ids=[world.e0.id],
               evidence_quote=BODY_0),
    ]}, {"answers": []}])
    d = gen(world)
    qid = d["created"][0]["question_id"]
    c0 = KnowledgeEntry.objects.get(pk=world.e0.id).cited_count
    c1 = KnowledgeEntry.objects.get(pk=world.e1.id).cited_count
    check("C1 被引用的条目 cited_count + 1", c0 == c0_before + 1,
          f"{c0_before} → {c0}")
    check("C2 未被引用的条目**不动**（不按注入清单平摊）",
          c1 == c1_before, f"{c1_before} → {c1}")

    QuestionService.approve_question(
        org_id=world.org.id, question_id=qid,
        operator_id=world.teacher.id)
    a0 = KnowledgeEntry.objects.get(pk=world.e0.id).adopted_count
    check("C3 审核通过 → 被引用条目 adopted_count + 1", a0 == 1, str(a0))

    Question.objects.filter(pk=qid).update(status="DRAFT")
    QuestionService.approve_question(
        org_id=world.org.id, question_id=qid,
        operator_id=world.teacher.id)
    a0b = KnowledgeEntry.objects.get(pk=world.e0.id).adopted_count
    check("C4 重复通过不重复计采纳（幂等标记）", a0b == 1, str(a0b))

    # ══════════════ D 答案反查 ══════════════
    print("\n【D】答案反查：不含答案再解一遍，矛盾标 SUSPECT 但保留题")

    arm([
        {"questions": [
            choice("反查一致的题？", "A", cited_entry_ids=[world.e0.id],
                   evidence_quote=BODY_0),
            choice("反查矛盾的题？", "A", cited_entry_ids=[world.e0.id],
                   evidence_quote=BODY_0),
        ]},
        verify_reply("A", "B"),
    ])
    d = gen(world, count=2)
    states = [
        Question.objects.get(pk=c["question_id"]).source_ref
        .get("answer_check", {}).get("state")
        for c in d["created"]
    ]
    check("D1 一致 → CONFIRMED", states[0] == "CONFIRMED", str(states))
    check("D2 不一致 → SUSPECT（题仍落库，交给老师复核）",
          states[1] == "SUSPECT", str(states))
    check("D3 回执里 suspect 计数为 1",
          d["answer_verify"]["suspect"] == 1, str(d["answer_verify"]))

    log = (
        AICallLog.objects.filter(org_id=world.org.id, task="verify_answer")
        .order_by("-id").first()
    )
    check("D4 反查落自己的调用日志（成本可分开算）", log is not None)
    if log is not None:
        q0 = (log.request_payload.get("questions") or [{}])[0]
        check("D5 反查 payload 里**没有答案**（否则就是复读）",
              "answer" not in q0, str(sorted(q0)))

    # ══════════════ E 健康度读数 ══════════════
    print("\n【E】健康度：引用率与采纳效率可读")

    h = KnowledgeEntrySelector.health(world.org.id)
    check("E1 cited_entries > 0（契约真的在写数）", h.cited_entries > 0,
          str(h.cited_entries))
    check("E2 citation_rate 落在 (0,1]", 0 < h.citation_rate <= 1,
          f"{h.citation_rate:.3f}")
    check("E3 adoption_efficiency = adopted_total / cited_total",
          abs(h.adoption_efficiency
              - (h.adopted_total / h.cited_total if h.cited_total else 0.0)) < 1e-9,
          f"{h.adoption_efficiency:.3f}")


def main() -> int:
    old = get_provider("echo")
    try:
        with transaction.atomic():
            world = World()
            _run(world)
            raise _ForcedRollback
    except _ForcedRollback:
        print("\n（事务已回滚：构造数据未提交，零残留）")
    except Exception as exc:  # noqa: BLE001
        FAIL.append(f"脚本异常：{exc}")
        print(f"\n[FAIL] 脚本异常：{exc}")
        import traceback

        traceback.print_exc()
    finally:
        register(old)

    print("\n" + "=" * 72)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    print("=" * 72)
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print(f"  ✗ {f}")
        return 1
    print("  ✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
