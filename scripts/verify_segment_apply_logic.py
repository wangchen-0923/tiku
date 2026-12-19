"""纯逻辑验证：段落动作执行与匹配复核（不连库）。

★ 为什么要有这个脚本：2026-12-07 施工时 Docker/WSL 被安全策略拦住，
  数据库起不来，凡是需要查库的验证都跑不了。但**本轮新增的判断逻辑**
  大部分是纯函数（摘录截断、动作裁决、复核降级），它们恰恰是最容易写错、
  且错了不会报错的部分——所以单独抽出来验，不依赖环境。

覆盖：
  L1  excerpt_of 只取第一个自然段（合并块摘录不能跨块）
  L2  excerpt_of 超长时退到句末标点
  L3  _resolve_section_action：UPDATE + 合法 id → UPDATE
  L4  _resolve_section_action：UPDATE + 编造 id → NEW（降级并留痕）
  L5  _resolve_section_action：无动作 + 有候选 → NEW
  L6  _resolve_section_action：无动作 + 无候选 → SKIP
  L7  review_document_update_actions：MISMATCH → 段动作降 NEW、reason 追加
  L8  review_document_update_actions：MATCH → 动作不变
  L9  review_document_update_actions：模型失败/漏结论 → UPDATE 降 NEW（不保未证实匹配）
  L10 review_document_update_actions：只复核 UPDATE 段，SKIP/NEW 不送审

用法：python scripts/verify_segment_apply_logic.py
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, "D:/tiku/.devdeps")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django  # noqa: E402

django.setup()

PASS = FAIL = 0


def check(cond: bool, label: str) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK  {label}")
    else:
        FAIL += 1
        print(f"  ✗   {label}")


def main() -> int:
    from apps.knowledge.import_service import _resolve_section_action
    from apps.knowledge.segments import excerpt_of
    from apps.common.exceptions import ValidationFailed
    from apps.knowledge.segment_apply import assert_new_entry_course

    # L11：旧资料没有课程时，NEW 必须在调用模型前失败且给出可操作原因。
    try:
        assert_new_entry_course(SimpleNamespace(course_id=None))
        check(False, "L11 未归属课程的 NEW 应被拦下")
    except ValidationFailed as exc:
        check(
            "资料未归属课程" in str(exc) and "指定课程" in str(exc),
            f"L11 未归属课程在生成前被拦并给出处理办法（{exc}）",
        )
    assert_new_entry_course(SimpleNamespace(course_id=764))
    check(True, "L11b 已归属课程的 NEW 通过门禁")

    # ── L1：只取第一个自然段 ──
    merged = (
        "互换性给产品的设计带来了极大方便。\n\n"
        "1.设计方面\n\n在设计方面能最大限度地使用标准件。"
    )
    q = excerpt_of(merged)
    check(
        q == "互换性给产品的设计带来了极大方便。",
        f"L1 合并块摘录只取首段（得到 {q!r}）",
    )

    # ── L2：超长退到句末标点 ──
    long = "甲" * 180 + "。" + "乙" * 100
    q2 = excerpt_of(long, limit=200)
    check(
        q2.endswith("。") and len(q2) <= 200,
        f"L2 超长摘录退到句末（长度 {len(q2)}，结尾 {q2[-1]!r}）",
    )

    # ── L3/L4：动作裁决 ──
    act, eid, reason = _resolve_section_action(
        {"section_action": "UPDATE", "matched_entry_id": 7},
        allowed_entry_ids={7}, has_entries=True,
    )
    check(act == "UPDATE" and eid == 7 and not reason, "L3 UPDATE + 合法 id → UPDATE")

    act, eid, reason = _resolve_section_action(
        {"section_action": "UPDATE", "matched_entry_id": 99},
        allowed_entry_ids={7}, has_entries=True,
    )
    check(
        act == "NEW" and eid is None and "不在本段候选清单内" in reason,
        f"L4 UPDATE + 编造 id → NEW 且留痕（{reason[:40]}）",
    )

    act, _, reason = _resolve_section_action({}, allowed_entry_ids=set(), has_entries=True)
    check(act == "NEW" and "未给出可用的卡动作" in reason, "L5 无动作 + 有候选 → NEW")

    act, _, _ = _resolve_section_action({}, allowed_entry_ids=set(), has_entries=False)
    check(act == "SKIP", "L6 无动作 + 无候选 → SKIP")

    act, eid, _ = _resolve_section_action(
        {"section_action": "skip", "section_reason": "目录页"}, allowed_entry_ids=set(),
        has_entries=False,
    )
    check(act == "SKIP" and eid is None, "L6b 小写 skip 也能认")

    # ── L7/L8/L9/L10：复核降级 ──
    from apps.knowledge import entry_review

    segs = [
        SimpleNamespace(ordinal=1, heading_path="任务一 / 钢", text="碳素钢按含碳量分三类。"),
        SimpleNamespace(ordinal=2, heading_path="任务一 / 钢", text="合金钢加入合金元素。"),
        SimpleNamespace(ordinal=3, heading_path="任务一 / 钢", text="目录。"),
        SimpleNamespace(ordinal=4, heading_path="任务一 / 钢", text="这是新建段。"),
    ]
    doc = SimpleNamespace(pk=1, title="机械基础", source_filename="jx.docx")

    # L6c：复核 payload 的键名必须与 MATCH_KB_ENTRY 模板的 {{items}}/{{entries}}
    #      一致。旧实现发 match_*，模型收到字面占位符，永远回 matches:[]。
    payload, _mapping, _fnames = entry_review._build_payload(
        org_id=1, items=[{
            "ordinal": 1, "entry_id": 999_999_999,
            "heading_path": "任务一 / 钢", "text": "碳素钢按含碳量分三类。",
        }],
    )
    check(
        {"subject", "items", "entries"} == set(payload.data)
        and "match_items" not in payload.data and "match_entries" not in payload.data,
        f"L6c 复核 payload 键与模板占位符一致（实际 {sorted(payload.data)}）",
    )

    # 打桩：模型判第 1 段 MISMATCH、第 2 段 MATCH
    original = entry_review.review_matches

    def fake_review(**_kw):
        return {
            "verdicts": {
                1: {"entry_id": 11, "verdict": "MISMATCH", "confidence": 0.9,
                    "reason": "讲的是分类，卡讲的是牌号"},
                2: {"entry_id": 12, "verdict": "MATCH", "confidence": 0.8, "reason": ""},
            },
            "called": True, "error": "",
        }

    entry_review.review_matches = fake_review
    try:
        actions = {
            1: {"section_no": 1, "action": "UPDATE", "matched_entry_id": 11, "reason": ""},
            2: {"section_no": 2, "action": "UPDATE", "matched_entry_id": 12, "reason": ""},
            3: {"section_no": 3, "action": "SKIP", "matched_entry_id": None, "reason": "目录页"},
            4: {"section_no": 4, "action": "NEW", "matched_entry_id": None, "reason": ""},
        }
        out = entry_review.review_document_update_actions(
            doc, org_id=1, actions=actions, segments=segs, operator_id=None,
        )
        check(out["checked"] == 2, f"L10 只送审 UPDATE 段（{out['checked']} 段）")
        check(out["downgraded"] == 1, f"L7 MISMATCH 降级 1 段（{out['downgraded']}）")
        check(
            actions[1]["action"] == "NEW" and actions[1]["matched_entry_id"] is None,
            "L7b 降级后动作=NEW 且清空匹配卡",
        )
        check(
            "不是同一件事" in actions[1]["reason"],
            f"L7c reason 追加复核结论（{actions[1]['reason'][:50]}）",
        )
        check(actions[2]["action"] == "UPDATE", "L8 MATCH 不改动作")
        check(actions[3]["action"] == "SKIP", "L10b SKIP 段不被复核改动")

        # L9：复核调用失败 → 未复核的 UPDATE 降 NEW（不再保留未证实匹配）
        entry_review.review_matches = lambda **_kw: {
            "verdicts": {}, "called": True, "error": "SCHEMA_INVALID",
        }
        actions2 = {
            1: {"section_no": 1, "action": "UPDATE", "matched_entry_id": 11, "reason": ""},
        }
        out2 = entry_review.review_document_update_actions(
            doc, org_id=1, actions=actions2, segments=segs, operator_id=None,
        )
        check(
            out2["error"] and actions2[1]["action"] == "NEW"
            and actions2[1]["matched_entry_id"] is None
            and "复核未完成" in actions2[1]["reason"],
            "L9 复核失败 → UPDATE 降 NEW 并留痕（不静默换依据）",
        )

        # L9b：调用成功但模型漏了某段 → 同样降 NEW（missing 不是通过）
        entry_review.review_matches = lambda **_kw: {
            "verdicts": {}, "called": True, "error": "", "missing": [1],
        }
        actions3 = {
            1: {"section_no": 1, "action": "UPDATE", "matched_entry_id": 11, "reason": ""},
        }
        out3 = entry_review.review_document_update_actions(
            doc, org_id=1, actions=actions3, segments=segs, operator_id=None,
        )
        check(
            actions3[1]["action"] == "NEW" and out3["missing"] == [1]
            and "未返回该段结论" in actions3[1]["reason"],
            "L9b 模型漏结论 → UPDATE 降 NEW，并回传 missing",
        )
    finally:
        entry_review.review_matches = original

    print(f"\n逻辑验证：PASS {PASS} / FAIL {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
