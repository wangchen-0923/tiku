"""验收：5.3「AI 优化」三合一组合端点（`items/{id}/ai/optimize/`）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_ai_optimize.py

★★ 修的是什么（三条都属于「看起来正常」）：

  ① 三个按钮各点一次 → 一次「AI 优化」。若编排按**字段**计费，
     一次点击会变成 3 次模型调用；而把「答案+解析」拆成两次调用之后，
     「答案说 A、解析说选 B」这类矛盾再也发现不了（两者各自看自己都自洽）。
  ② 余额不足时不能「跑一半、静默停」：没跑的段必须带**原因与缺口金额**，
     否则老师只看到弹窗少了一段，会以为功能坏了。
  ③ 主观题的答案段**不许生成**：一段 AI 写的话进题库就是判分依据，
     而界面上看不出它是生成的。

★ 本脚本 **不碰活库**：`optimize_item()` 只读 `item.raw_segment`，
  三个建议函数与预检全部被打桩，用 `SimpleNamespace` 伪一道题即可。
  （活库造数会让「行数/已判分样本」这类断言随数据漂，见记忆里的教训。）

判据（A01–A11，每条都能红）：

  A01 三字段都缺 → 四段各一段建议；「答案+解析」只调 1 次、解析优化 0 次
  A02 答案与解析都非空 → 「答案+解析」那次调用**一次都不发**（不白花钱），
      但**格式规范照发**（那是这一轮唯一还能给答案做的事）
  A03 主观题 → 答案段 `SKIPPED` 且写明「该题型」，解析段照常
  A04 余额只够第一段 → 后续段 `SKIPPED` + 缺口金额，模型只被调 1 次
  A05 已有答案 → 答案段走**格式规范**（不是「未覆盖」的死结论），
      带 `source_ref.format_only`，且 `2026-11-10 需求 2` 起它**不再被拦**
  A06 被保护性判据拦下 → 段状态 `BLOCKED` 且 `after` 仍返回（老师要能看见）
  A07 `segments` 恒四段、顺序固定（stem / options / answer / explanation）
  A08 小问：`sub_no` 透传到每一次建议调用（含格式规范）
  A09 没有 teacher（系统调用）时不预检、不拦
  A10 只出建议**不写库**：调用后 `raw_segment` 一字不变
  A11 格式段**没有 BLOCKED 状态**：写法变了只进 `warnings`，建议照样可采纳
"""

from __future__ import annotations

import copy
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.ingest import ai_rewrite  # noqa: E402
from apps.ingest import bulk as bulk_mod  # noqa: E402

PASS = 0
FAIL = 0


def check(no: str, label: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {no} {label}" + (f"   {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {no} {label}   {extra}")


# ══════════════════════════════════════════════════════════════
#  打桩：建议函数与余额预检
# ══════════════════════════════════════════════════════════════


class Spy:
    """记下每次调用的参数（判「有没有多发一次请求」必须看次数）。"""

    def __init__(self, fn: Callable[..., dict[str, Any]]):
        self.fn = fn
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(kw)
        return self.fn(**kw)


def ok_stem(**kw: Any) -> dict[str, Any]:
    """桩的行为要与真函数一致：`before` 取自**字段视图**。

    ★ 写死成固定串会让 A08（小问）的断言失去意义 —— 那等于在测桩，
      而不是在测「小问读的是它自己的题干」。
    """
    raw = ai_rewrite._field_view(kw["item"], kw.get("sub_no"))
    before = str(raw.get("stem_text") or "")
    return {"ok": True, "code": "", "before": before, "after": f"{before}（改写）",
            "source_ref": {"style_source": "GENERAL", "sample_count": 0},
            "detail": ""}


def blocked_stem(**_: Any) -> dict[str, Any]:
    """被保护性判据拦下：`ok=False`，但 `after` 必须照样回来。"""
    return {"ok": False, "code": ai_rewrite.CODE_NUMBER_CHANGED,
            "before": "45 钢", "after": "46 钢",
            "source_ref": {"style_source": "EXAM", "sample_count": 3},
            "detail": "改写改动了数字/符号序列，已拦下"}


def ok_pair(**_: Any) -> dict[str, Any]:
    return {
        "ok": True, "code": "", "detail": "",
        "answer": {"before": "", "after": "A", "blocked": "",
                   "low_confidence": False},
        "explanation": {"before": "", "after": "因为传动比就是这么定义的。",
                        "blocked": "", "low_confidence": False},
        "source_ref": {"kb_scope": "NONE", "web_search": False},
    }


def ok_explain(**_: Any) -> dict[str, Any]:
    return {"ok": True, "code": "", "before": "旧解析", "after": "优化后的解析",
            "source_ref": {"kb_scope": "NODE"}, "detail": ""}


def ok_format(**kw: Any) -> dict[str, Any]:
    """格式规范桩（2026-11-10 需求 2）。

    ★ 行为必须与真函数同形：`before` 取自字段视图、`options.items` 是
      **结构化**的，`answer` 是 before/after 两半。
    ★ 桩里故意做两件真实的格式化做的事：选项正文补句号、答案转大写。
      这样「选项段是否 SUGGESTED」「答案段是 SAME 还是 SUGGESTED」
      两条判据才都能红。
    """
    raw = ai_rewrite._field_view(kw["item"], kw.get("sub_no"))
    opts = [o for o in (raw.get("options") or []) if isinstance(o, dict)]
    before = ai_rewrite.options_text(opts)
    items = [
        {"label": str(o.get("label") or "").strip().upper(),
         "text": ai_rewrite._opt_body(o).strip() + "。"}
        for o in opts
    ]
    after = "\n".join(f"{o['label']}. {o['text']}" for o in items)
    ans = ai_rewrite._answer_text(raw).strip()
    return {
        "ok": True, "code": "", "detail": "",
        "options": {"before": before, "after": after, "items": items},
        "answer": {"before": ans, "after": ans.upper()},
        "warnings": [],
        "source_ref": {"format_only": True, "model": "stub"},
    }


def format_with_warnings(**kw: Any) -> dict[str, Any]:
    """格式段「跑了、也给了建议，但有异常」——**不许**变成 BLOCKED。

    这是需求 2 的核心口径：格式规范化必然在动写法，拿 `check_rewrite`
    当闸门会让这一段永远采纳不了。异常只进 `warnings`。
    """
    res = ok_format(**kw)
    res["warnings"] = [
        f"{ai_rewrite.CODE_FORMAT_NUMBER}: 选项里的数值写法变了，请核对",
        "FORMAT_MODEL_NOTE: B 项的单位我不敢动，请人工看一眼",
    ]
    return res


#: 预检「够钱」的标准返回（估算 0.0020 元，余额 1 元）
PRE_OK: dict[str, Any] = {
    "ok": True, "need_yuan": "0.0020", "balance_yuan": "1.0000",
    "uses_own_key": False, "provider": "openai", "unknown": False,
}


def run(
    item: Any, *, pres: list[dict[str, Any]] | None = None,
    stem: Callable[..., dict[str, Any]] = ok_stem,
    pair: Callable[..., dict[str, Any]] = ok_pair,
    explain: Callable[..., dict[str, Any]] = ok_explain,
    fmt: Callable[..., dict[str, Any]] = ok_format,
    teacher: int | None = 7, sub_no: int | None = None,
) -> tuple[dict[str, Any], Spy, Spy, Spy, Spy, Spy]:
    """跑一次 `optimize_item()`，返回 `(结果, 四个建议 spy, 预检 spy)`。"""
    stem_spy = Spy(stem)
    pair_spy = Spy(pair)
    expl_spy = Spy(explain)
    fmt_spy = Spy(fmt)
    queue = list(pres or [])

    def fake_pre(**kw: Any) -> dict[str, Any]:
        return queue.pop(0) if queue else PRE_OK

    pre_spy = Spy(fake_pre)
    patches = [
        patch.object(ai_rewrite, "polish_stem", stem_spy),
        patch.object(ai_rewrite, "suggest_answer", pair_spy),
        patch.object(ai_rewrite, "optimize_explanation", expl_spy),
        # ★ 必须打桩：`format_fields` 会真的走 AI 编排层与积分预检，
        #   而本脚本用的是**假 teacher id**（库里没有这个人）——
        #   漏打的表现是 `credit_account` 外键报错，看起来像业务 bug。
        patch.object(ai_rewrite, "format_fields", fmt_spy),
        patch.object(bulk_mod, "precheck_balance", pre_spy),
    ]
    for p in patches:
        p.start()
    try:
        res = ai_rewrite.optimize_item(
            org_id=1, teacher_id=teacher, item=item,
            sub_no=sub_no, use_web=False)
    finally:
        for p in reversed(patches):
            p.stop()
    return res, stem_spy, pair_spy, expl_spy, fmt_spy, pre_spy


# ══════════════════════════════════════════════════════════════
#  造题（内存对象，不落库）
# ══════════════════════════════════════════════════════════════

_BASE_RAW: dict[str, Any] = {
    "stem_text": "带传动的传动比等于主动轮转速与从动轮转速之比（  ）。",
    "qtype": "SINGLE_CHOICE",
    "options": [{"label": "A", "content_text": "正确"},
                {"label": "B", "content_text": "错误"}],
    "answer": {}, "answer_raw": "", "explanation": "",
}


def item_of(**over: Any) -> SimpleNamespace:
    raw = dict(_BASE_RAW)
    raw.update(over)
    return SimpleNamespace(id=1, org_id=1, raw_segment=raw)


def item_multi() -> SimpleNamespace:
    """整题（一题多问），用于 A08 的 sub_no 透传。"""
    return SimpleNamespace(id=2, org_id=1, raw_segment={
        "stem_text": "整题题干", "qtype": "multi", "answer": {}, "answer_raw": "",
        "explanation": "",
        "sub_questions": [
            {"no": 1, "qtype": "SINGLE_CHOICE", "stem_text": "第一问",
             "options": [], "answer": {}, "explanation_text": ""},
            {"no": 2, "qtype": "SINGLE_CHOICE", "stem_text": "第二问",
             "options": [], "answer": {}, "explanation_text": ""},
        ],
    })


def seg_map(res: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["field"]: s for s in res["segments"]}


def main() -> int:
    print("\n== A01 三字段都缺：四段建议，答案解析只调一次 ==")
    item = item_of()
    res, stem, pair, expl, fmt, _pre = run(item)
    segs = seg_map(res)
    check("A01a", "四段都是 SUGGESTED",
          all(segs[f]["status"] == "SUGGESTED"
              for f in ("stem", "options", "answer", "explanation")),
          ",".join(f"{f}={segs[f]['status']}" for f in segs))
    check("A01a2", "选项段带结构化的 after_options（采纳必须用它）",
          [o["label"] for o in segs["options"]["after_options"]] == ["A", "B"],
          str(segs["options"]["after_options"]))
    check("A01b", "「答案+解析」只调 1 次、解析优化 0 次（U2/U3 互斥）",
          len(pair.calls) == 1 and len(expl.calls) == 0,
          f"pair={len(pair.calls)} expl={len(expl.calls)}")
    check("A01c", "答案是模型给的那一个", segs["answer"]["after"] == "A")

    print("\n== A02 答案与解析都非空：不白发那次调用 ==")
    item = item_of(answer={"value": "A"}, answer_raw="A", explanation="旧解析")
    res, stem, pair, expl, _fmt, _pre = run(item)
    segs = seg_map(res)
    check("A02a", "解析那一段走的是「优化」不是「生成」",
          segs["explanation"]["status"] == "SUGGESTED"
          and segs["explanation"]["after"] == "优化后的解析")
    check("A02b", "解析非空 → 解析优化被调用 1 次", len(expl.calls) == 1,
          f"expl={len(expl.calls)}")
    check("A02c", "答案与解析都非空 → 「答案+解析」一次都不发",
          len(pair.calls) == 0, f"pair={len(pair.calls)}")
    check("A02d", "已有答案 → 走格式规范，不再给「已有答案，未覆盖」的死结论",
          segs["answer"]["status"] in ("SAME", "SUGGESTED")
          and "未覆盖" not in segs["answer"]["skip_reason"],
          f"{segs['answer']['status']} / {segs['answer']['skip_reason']}")
    check("A02e", "格式规范只发 1 次（选项 + 答案同一单元）",
          len(fmt.calls) == 1, f"fmt={len(fmt.calls)}")

    print("\n== A03 主观题：不生成答案，解析照常 ==")
    item = item_of(qtype="SHORT_ANSWER")
    res, stem, pair, expl, _fmt, _pre = run(item)
    segs = seg_map(res)
    check("A03a", "答案段 SKIPPED 且写明「该题型」",
          segs["answer"]["status"] == "SKIPPED"
          and "该题型" in segs["answer"]["skip_reason"],
          segs["answer"]["skip_reason"])
    check("A03b", "解析段照常出建议（解析空 → 生成）",
          segs["explanation"]["status"] == "SUGGESTED")
    check("A03c", "主观题仍走「答案+解析」这一次调用（为了生成解析）",
          len(pair.calls) == 1, f"pair={len(pair.calls)}")

    print("\n== A04 余额只够第一段：后续段说明缺口，不静默停 ==")
    poor = {"ok": False, "need_yuan": "0.0020", "balance_yuan": "0.0005",
            "uses_own_key": False, "provider": "openai", "unknown": False}
    item = item_of()
    res, stem, pair, expl, _fmt, pre = run(item, pres=[PRE_OK, poor])
    segs = seg_map(res)
    check("A04a", "第一段跑成（题干有建议）",
          segs["stem"]["status"] == "SUGGESTED")
    check("A04b", "后两段 SKIPPED 且写明余额不足",
          segs["answer"]["status"] == "SKIPPED"
          and "余额不足" in segs["answer"]["skip_reason"]
          and segs["explanation"]["status"] == "SKIPPED",
          segs["answer"]["skip_reason"])
    check("A04c", "钱不够就**不再发请求**（模型只被调 1 次）",
          len(stem.calls) == 1 and len(pair.calls) == 0,
          f"stem={len(stem.calls)} pair={len(pair.calls)}")
    units = res["precheck"]["units"]
    gap = next((u.get("missing_yuan") for u in units if not u["ok"]), None)
    check("A04d", "预检明细写明缺口金额", gap == "0.0015", str(gap))
    check("A04e", "precheck.need_yuan 是各单元之和", 
          res["precheck"]["need_yuan"] == "0.0040",
          res["precheck"]["need_yuan"])

    print("\n== A05 已有答案（客观题）：仍出格式建议，且不是 BLOCKED ==")
    # ★ 用小写 `a`：真实场景里「答案册抄成了小写」正是要规范的典型，
    #   桩会把它转成 `A`，于是这一段必须是 SUGGESTED 而不是 SAME。
    item = item_of(answer={"value": "a"}, answer_raw="a")
    res, stem, pair, expl, fmt, _pre = run(item)
    segs = seg_map(res)
    check("A05a", "答案段 SUGGESTED（格式规范后是 A）",
          segs["answer"]["status"] == "SUGGESTED"
          and segs["answer"]["after"] == "A",
          f"{segs['answer']['status']} / {segs['answer']['after']!r}")
    check("A05b", "解析段仍生成（解析为空）",
          segs["explanation"]["status"] == "SUGGESTED")
    check("A05c", "答案段带 format_only，写入口据它放行「已有答案」",
          (segs["answer"]["source_ref"] or {}).get("format_only") is True,
          str(segs["answer"]["source_ref"]))
    # ★ 「答案+解析」这一次仍然要发 —— 但只为**生成解析**（解析是空的）。
    #   答案段不重新作答这件事由 `need_answer=False` 保证；断言写成
    #   「pair 没被调用」是错的：那会让「解析也没生成」变成一个绿项。
    check("A05d", "「答案+解析」这次只为生成解析，答案段不重新作答",
          len(pair.calls) == 1
          and segs["explanation"]["after"] == "因为传动比就是这么定义的。",
          f"pair={len(pair.calls)} expl={segs['explanation']['after']!r}")

    print("\n== A06 被保护性判据拦下：after 仍返回 ==")
    item = item_of()
    res, _stem, _pair, _expl, _fmt, _pre = run(item, stem=blocked_stem)
    segs = seg_map(res)
    check("A06a", "题干段 BLOCKED", segs["stem"]["status"] == "BLOCKED",
          segs["stem"]["status"])
    check("A06b", "被拦时 after 仍返回（老师要能看见它想改成什么）",
          segs["stem"]["after"] == "46 钢", segs["stem"]["after"])
    check("A06c", "拦截码原样带出", segs["stem"]["code"] == "AI_REWRITE_NUMBER_CHANGED",
          segs["stem"]["code"])

    print("\n== A07 segments 恒四段、顺序固定 ==")
    res, *_ = run(item_of())
    check("A07a", "长度恒为 4", len(res["segments"]) == 4,
          str(len(res["segments"])))
    check("A07b", "顺序 = 卷面阅读顺序 stem/options/answer/explanation",
          [s["field"] for s in res["segments"]]
          == ["stem", "options", "answer", "explanation"],
          ",".join(s["field"] for s in res["segments"]))
    check("A07c", "每段都有 warnings 与 after_options 两个键（形状恒定）",
          all("warnings" in s and "after_options" in s for s in res["segments"]),
          str(sorted(res["segments"][0])))

    print("\n== A08 小问：sub_no 透传到每次建议调用 ==")
    res, stem, pair, _expl, _fmt, _pre = run(item_multi(), sub_no=2)
    segs = seg_map(res)
    check("A08a", "题干建议收到 sub_no=2",
          stem.calls and stem.calls[0].get("sub_no") == 2,
          str(stem.calls[:1]))
    check("A08b", "答案解析收到 sub_no=2",
          pair.calls and pair.calls[0].get("sub_no") == 2,
          str(pair.calls[:1]))
    check("A08c", "小问的题干是它自己的（不是父题的）",
          segs["stem"]["before"] == "第二问", segs["stem"]["before"])

    print("\n== A09 没有 teacher：不预检、不拦 ==")
    res, _stem, _pair, _expl, _fmt, pre = run(item_of(), teacher=None)
    check("A09a", "系统调用不查余额（预检 0 次）", len(pre.calls) == 0,
          f"pre={len(pre.calls)}")
    check("A09b", "仍然产出建议",
          any(s["status"] == "SUGGESTED" for s in res["segments"]))

    print("\n== A10 只出建议，不写库 ==")
    item = item_of()
    snapshot = copy.deepcopy(item.raw_segment)
    run(item)
    check("A10", "raw_segment 一字未变", item.raw_segment == snapshot)

    print("\n== A11 格式段没有 BLOCKED：异常只进 warnings ==")
    item = item_of(answer={"value": "a"}, answer_raw="a")
    res, _stem, _pair, _expl, _fmt, _pre = run(item, fmt=format_with_warnings)
    segs = seg_map(res)
    check("A11a", "写法变了也不拦：选项段仍 SUGGESTED",
          segs["options"]["status"] == "SUGGESTED",
          f"{segs['options']['status']} / {segs['options']['code']}")
    check("A11b", "异常逐条进 warnings（含模型自述那条）",
          any(w.startswith(ai_rewrite.CODE_FORMAT_NUMBER)
              for w in segs["options"]["warnings"])
          and any(w.startswith("FORMAT_MODEL_NOTE")
                  for w in segs["options"]["warnings"]),
          str(segs["options"]["warnings"]))
    check("A11c", "代码里不许出现 BLOCKED 这个状态",
          all(s["status"] != "BLOCKED"
              for s in (segs["options"], segs["answer"])),
          f"{segs['options']['status']}/{segs['answer']['status']}")

    print(f"\n== 合计 {PASS} OK / {FAIL} FAIL ==")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
