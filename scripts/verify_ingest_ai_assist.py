"""验收：导入 AI 辅助的**失败分级**与**难度兜底**（V-95 / V-96）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=pg ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_ai_assist.py

★★ 这个脚本要证明的**不是「AI 能出答案」**（那取决于有没有配真模型），
   而是「AI 没出答案时，能不能说清是哪一种没出」：

     AI_UNAVAILABLE    编排层挂了 / 没配真模型（echo 桩）
     AI_BAD_PAYLOAD    返回了，但键名对不上或值是空的
     AI_LOW_CONFIDENCE 返回了、格式也对，但没过阈值
     AI_NO_CANDIDATE   知识点候选本来就是空的

   这四类混成一句「AI 未给出」，是本次验收反馈的第七条：
   「勾了四个选项，结果一条都没生成」——老师根本不知道下一步该干什么。

★★ 手法：**替换 `_call`**，不去碰真模型。
   要断言的是「拿到某一种返回之后，系统怎么定性」，不是「模型会不会答题」。
   真链路（有 key 时）由报表里的 `run_verify_all` 与人工真机验收覆盖。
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

from apps.ingest import ai_assist  # noqa: E402

PASSED = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


# ══════════════════════════════════════════════════════════════
#  假 _call：按用例返回不同形态
# ══════════════════════════════════════════════════════════════


class FakeCall:
    """把 `_call` 换掉。用完必须 `restore()`。"""

    def __init__(self) -> None:
        self.response: dict = {}
        self.calls = 0
        self._orig = ai_assist._call

    def __call__(self, **_kw):
        self.calls += 1
        return dict(self.response)

    def __enter__(self) -> "FakeCall":
        ai_assist._call = self  # type: ignore[assignment]
        return self

    def __exit__(self, *exc) -> None:
        ai_assist._call = self._orig  # type: ignore[assignment]


def make_item(**kw) -> dict:
    item = {
        "seq": 1, "kind": "single", "qtype": "SINGLE_CHOICE",
        "stem_text": "下列属于金属材料的是（  ）",
        "options": [{"label": "A", "content_text": "铸铁"},
                    {"label": "B", "content_text": "塑料"},
                    {"label": "C", "content_text": "木材"},
                    {"label": "D", "content_text": "橡胶"}],
    }
    item.update(kw)
    return item


def main() -> int:  # noqa: C901
    print("\n【A 组 · 答案建议的分级】")

    # ── A1 echo 桩：必须报「没配真模型」，不是「AI 没把握」──
    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "echo",
                      "data": {"answer": "", "confidence": 0.0}}
        item = make_item()
        ok, code, detail = ai_assist._suggest_answer(org_id=1, teacher_id=None, item=item)
    check("echo 桩 → 不写入", not ok)
    check("echo 桩 → AI_ANSWER_UNAVAILABLE", code == "AI_ANSWER_UNAVAILABLE", code)
    check("echo 桩 → 诊断信息点名 provider=echo", "provider=echo" in detail, detail)
    check("echo 桩 → 不写 answer 字段", item.get("answer") is None, str(item.get("answer")))

    # ── A2 键名对不上：最阴的一种，不会抛错，只会永远「未给出」──
    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "openai_compat",
                      "data": {"ans": "A", "confidence": 0.92}}
        ok, code, detail = ai_assist._suggest_answer(org_id=1, teacher_id=None, item=make_item())
    check("键名是 ans 不是 answer → AI_ANSWER_BAD_PAYLOAD",
          code == "AI_ANSWER_BAD_PAYLOAD", code)
    check("诊断信息说出缺的是哪个键", "missing key answer" in detail, detail)

    # ── A3 返回了但值空 ──
    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "openai_compat",
                      "data": {"answer": "   ", "confidence": 0.88}}
        ok, code, detail = ai_assist._suggest_answer(org_id=1, teacher_id=None, item=make_item())
    check("answer 是空白 → BAD_PAYLOAD", code == "AI_ANSWER_BAD_PAYLOAD", code)

    # ── A4 低置信度：保留建议值，但不写 answer 字段 ──
    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "openai_compat",
                      "data": {"answer": "B", "confidence": 0.2}}
        item = make_item()
        ok, code, detail = ai_assist._suggest_answer(org_id=1, teacher_id=None, item=item)
    check("低置信度 → LOW_CONFIDENCE", code == "AI_ANSWER_LOW_CONFIDENCE", code)
    check("低置信度 → 不写 answer（写了会被当成已填）",
          item.get("answer") is None, str(item.get("answer")))
    check("低置信度 → 建议值进 ai_suggestions 供核对",
          (item.get("ai_suggestions") or {}).get("answer", {}).get("value") == "B",
          str(item.get("ai_suggestions")))
    check("低置信度 → 诊断信息带 answer 与置信度",
          "answer=B" in detail and "0.20" in detail, detail)

    # ── A5 正常写入 ──
    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "openai_compat",
                      "data": {"answer": "A", "confidence": 0.9}}
        item = make_item()
        ok, code, detail = ai_assist._suggest_answer(org_id=1, teacher_id=None, item=item)
    check("高置信度 → 写入 answer", ok and item.get("answer") is not None, str(item))
    check("高置信度 → 打 AI_SUGGESTED_ANSWER（等人工确认）",
          any(w.startswith("AI_SUGGESTED_ANSWER:") for w in item.get("warnings") or []),
          str(item.get("warnings")))

    # ── A6 编排层不可用 ──
    with FakeCall() as f:
        f.response = {"ok": False, "status": "FAILED", "error": "余额不足"}
        ok, code, detail = ai_assist._suggest_answer(org_id=1, teacher_id=None, item=make_item())
    check("调用失败 → UNAVAILABLE 而不是 BAD_PAYLOAD",
          code == "AI_ANSWER_UNAVAILABLE", code)
    check("诊断信息带 status", "status=FAILED" in detail, detail)

    # ── A7 schema 不合法 ──
    with FakeCall() as f:
        f.response = {"ok": False, "status": "SCHEMA_INVALID", "error": "expect object"}
        ok, code, detail = ai_assist._suggest_answer(org_id=1, teacher_id=None, item=make_item())
    check("schema 不合法 → BAD_PAYLOAD", code == "AI_ANSWER_BAD_PAYLOAD", code)

    print("\n【B 组 · 知识点与难度的分级】")

    # ── B1 知识点候选为空：不是 AI 的问题，是「先去录知识点」──
    ok, code, detail = ai_assist._suggest_node(
        org_id=999999, teacher_id=None, item=make_item())
    check("候选为空 → AI_NODE_NO_CANDIDATE", code == "AI_NODE_NO_CANDIDATE", code)
    check("候选为空的诊断说明是 candidates=0", "candidates=0" in detail, detail)

    # ── B2 难度：只有 AI 回 1–5 才算数 ──
    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "openai_compat",
                      "data": {"difficulty": 9, "confidence": 0.9}}
        ok, code, detail = ai_assist._suggest_difficulty(
            org_id=1, teacher_id=None, item=make_item())
    check("难度越界 → BAD_PAYLOAD", code == "AI_DIFFICULTY_BAD_PAYLOAD", code)

    print("\n【C 组 · 勾了「推荐难度」但 AI 不可用时的兜底】")

    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "echo",
                      "data": {"difficulty": 0, "confidence": 0.0}}
        items = [make_item(seq=1), make_item(seq=2)]
        summary = ai_assist.enrich_items(
            org_id=1, teacher_id=None, raw_items=items, scope=["difficulty"])
    check("每题难度都被兜底成 3（不是留空）",
          all(it.get("difficulty") == 3 for it in items),
          str([it.get("difficulty") for it in items]))
    check("来源标成 DEFAULT（不冒充教师标定）",
          all(it.get("difficulty_source") == "DEFAULT" for it in items),
          str([it.get("difficulty_source") for it in items]))
    check("summary 记了 defaulted=2",
          (summary.get("difficulty") or {}).get("defaulted") == 2,
          str(summary.get("difficulty")))
    check("告警是一条可读码（前端会翻成『已按中等填写』）",
          all(any(w.startswith("AI_DIFFICULTY_") for w in it.get("warnings") or [])
              for it in items),
          str([it.get("warnings") for it in items]))
    check("summary 有 codes 计数（分类统计的数据基础）",
          isinstance(summary.get("codes"), dict) and summary["codes"],
          str(summary.get("codes")))

    print("\n【D 组 · 勾了「生成答案」但没有真模型时，绝不写猜测值】")
    with FakeCall() as f:
        f.response = {"ok": True, "status": "SUCCESS", "provider": "echo",
                      "data": {"answer": "A", "confidence": 2.0}}
        item = make_item()
        summary = ai_assist.enrich_items(
            org_id=1, teacher_id=None, raw_items=[item], scope=["answer"])
    check("答案字段仍是 None", item.get("answer") is None, str(item.get("answer")))
    check("没有凭空出现 answer_raw", not item.get("answer_raw"), str(item.get("answer_raw")))

    print("\n【E 组 · 难度来源枚举确实有 DEFAULT】")
    from apps.questionbank.models import DifficultySource

    check("DifficultySource 有 DEFAULT（修前没有，代码却在写这个值）",
          "DEFAULT" in DifficultySource.values, str(DifficultySource.values))
    check("DEFAULT 的中文标签说明是系统兜底",
          DifficultySource.DEFAULT.label == "系统兜底", DifficultySource.DEFAULT.label)

    # ★ 结构性对账（不建库数据）：这两条是「字段怎么算」的契约，
    #   写成源码断言比造一条题更稳 —— 造题要凑题型/答案/课程/题库，
    #   任何一处前置缺失都会让用例 skip，反而测不到这段逻辑。
    svc_src = (ROOT / "server/apps/questionbank/services.py").read_text(encoding="utf-8")
    pipe_src = (ROOT / "server/apps/ingest/pipeline.py").read_text(encoding="utf-8")
    check("create_question 有显式 difficulty_source 形参",
          "difficulty_source: str | None = None," in svc_src)
    import re as _re
    check("显式传入优先，无值时退到 DEFAULT",
          bool(_re.search(r"difficulty_source=\s*\(\s*difficulty_source\s*or", svc_src))
          and "DifficultySource.DEFAULT" in svc_src)
    check("导入入库把 raw_segment 的来源透传给 create_question",
          'difficulty_source=raw.get("difficulty_source") or None' in pipe_src)
    check("老师手改难度 → 来源改回 MANUAL（不然统计把人工标定算成兜底）",
          'raw["difficulty_source"] = "MANUAL"' in pipe_src)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：" + "；".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
