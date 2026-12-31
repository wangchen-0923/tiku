"""导入 AI 一键求解、多 AI 交叉复核、Markdown 清洗与作图草图渲染单元测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apps.accounts.models import User
from apps.billing.models import ApiCredential, CredentialScope, CredentialStatus
from apps.org.models import Org


def test_clean_explanation_markdown_removes_md_keeps_tex_and_blanks():
    from apps.questionbank.explain_service import clean_explanation_markdown

    src = (
        "### 解析\n\n"
        "1. **分析正确选项 C**：电容公式 $C = \\frac{\\varepsilon S}{4\\pi kd}$，"
        "不能用电流挡。\n"
        "- **A 正确**：引脚长短判断。\n"
        "填空答案应填在____处。"
    )
    out = clean_explanation_markdown(src)
    assert "**" not in out
    assert "###" not in out
    assert "· A 正确：引脚长短判断。" in out
    assert "$C = \\frac{\\varepsilon S}{4\\pi kd}$" in out
    assert "____" in out


@pytest.mark.django_db
def test_apply_suggestion_answer_clears_answer_missing_warning():
    from apps.ingest.ai_rewrite import apply_suggestion
    from apps.ingest.models import IngestBatch, IngestItem, IngestSourceType

    org = Org.objects.create(name="OrgApplyClear")
    user = User.objects.create_user(username="u_apply", password="p", org=org, role="TEACHER")
    batch = IngestBatch.objects.create(org=org, created_by=user, source_type=IngestSourceType.PDF)
    item = IngestItem.objects.create(
        org=org,
        batch=batch,
        seq=1,
        raw_segment={
            "seq": 1,
            "qtype": "SINGLE_CHOICE",
            "stem_text": "下列选项正确的是",
            "options": [{"label": "A", "content_text": "甲"}, {"label": "B", "content_text": "乙"}],
            "answer": None,
            "answer_raw": "",
            "warnings": ["ANSWER_MISSING: 未识别到答案", "AI_NODE_NO_MATCH: 无匹配"],
        },
    )
    res = apply_suggestion(item=item, kind="answer", text="A", user=user)
    assert res["ok"] is True
    item.refresh_from_db()
    warns = item.raw_segment.get("warnings") or []
    assert not any(str(w).startswith("ANSWER_MISSING") for w in warns)
    assert item.raw_segment["answer_raw"] == "A"


@pytest.mark.django_db
def test_solver_config_save_and_cross_org_guard():
    from apps.billing.crypto import encrypt_secret
    from apps.common.exceptions import ValidationFailed
    from apps.ingest import ai_solver

    org1 = Org.objects.create(name="OrgCfg1")
    org2 = Org.objects.create(name="OrgCfg2")
    u1 = User.objects.create_user(username="u_cfg1", password="p", org=org1, role="TEACHER")

    c1 = ApiCredential.objects.create(
        org=org1, scope=CredentialScope.ORG, vendor="bailian",
        provider="qwen", model="qwen3.8-flash",
        key_cipher=encrypt_secret("sk-test-12345678"), status=CredentialStatus.ACTIVE,
    )
    c2 = ApiCredential.objects.create(
        org=org2, scope=CredentialScope.ORG, vendor="deepseek",
        provider="deepseek", model="deepseek-flash",
        key_cipher=encrypt_secret("sk-test-87654321"), status=CredentialStatus.ACTIVE,
    )

    saved = ai_solver.save_solver_config(
        org_id=org1.id,
        user_id=u1.id,
        data={
            "multi_ai_enabled": True,
            "drawing_svg_enabled": True,
            "primary": {"credential_id": c1.id, "model": "qwen3.8-flash"},
            "reviewers": [{"credential_id": c1.id, "model": "qwen-plus"}],
        },
    )
    assert saved["config"]["multi_ai_enabled"] is True
    assert saved["config"]["reviewers"][0]["model"] == "qwen-plus"

    with pytest.raises(ValidationFailed):
        ai_solver.save_solver_config(
            org_id=org1.id,
            user_id=u1.id,
            data={"primary": {"credential_id": c2.id, "model": ""}},
        )


def test_render_svg_to_png_renders_and_filters_unsafe():
    from apps.ingest.ai_solver import render_svg_to_png

    svg = (
        '<svg viewBox="0 0 400 300">'
        '<script>alert(1)</script>'
        '<rect x="40" y="40" width="120" height="80" stroke="#111827" stroke-width="2" />'
        '<line x1="40" y1="80" x2="160" y2="80" stroke="#dc2626" stroke-dasharray="6,4" />'
        '<text x="50" y="30">Front View</text>'
        '</svg>'
    )
    png = render_svg_to_png(svg)
    assert png is not None
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert render_svg_to_png("<svg></svg>") is None


@pytest.mark.django_db
def test_solve_item_multi_ai_agreed_conflict_and_adopt(monkeypatch):
    from apps.ingest import ai_solver
    from apps.ingest.models import IngestBatch, IngestItem, IngestSourceType

    org = Org.objects.create(name="OrgSolve")
    user = User.objects.create_user(username="u_solve", password="p", org=org, role="TEACHER")
    batch = IngestBatch.objects.create(org=org, created_by=user, source_type=IngestSourceType.PDF)
    item = IngestItem.objects.create(
        org=org,
        batch=batch,
        seq=1,
        raw_segment={
            "seq": 1,
            "qtype": "SINGLE_CHOICE",
            "stem_text": "下列不能识别电解电容极性的是",
            "options": [
                {"label": "A", "content_text": "引脚长短"},
                {"label": "B", "content_text": "外壳标注"},
                {"label": "C", "content_text": "电流挡"},
                {"label": "D", "content_text": "电阻挡"},
            ],
            "warnings": ["ANSWER_MISSING: 未识别到答案"],
        },
    )

    ai_solver.save_solver_config(
        org_id=org.id,
        user_id=user.id,
        data={
            "multi_ai_enabled": True,
            "drawing_svg_enabled": True,
            "primary": {"credential_id": None, "model": "m1"},
            "reviewers": [{"credential_id": None, "model": "m2"}],
        },
    )

    # 1. 两个模型分歧 -> 标 CONFLICT + 挂告警 -> 选用第 2 个模型
    def fake_invoke_conflict(**kw):
        slot = kw["slot_name"]
        return {
            "slot": slot,
            "model": "m1" if slot == "primary" else "m2",
            "ok": True,
            "error": "",
            "answer": "A" if slot == "primary" else "C",
            "explanation": f"来自 {slot} 的解析",
            "confidence": 0.9,
            "sketch_svg": "",
        }

    monkeypatch.setattr(ai_solver, "_invoke_slot", fake_invoke_conflict)
    res1 = ai_solver.solve_item(org_id=org.id, user=user, item_id=item.id, mode="all")
    assert res1["review"]["status"] == "CONFLICT"
    assert any(w.startswith("AI_ANSWER_CONFLICT") for w in res1["item"]["warnings"])

    adopted = ai_solver.adopt_review_choice(
        org_id=org.id, user=user, item_id=item.id, action="use_model", model_index=1
    )
    assert adopted["item"]["answer_raw"] == "C"
    assert adopted["review"]["status"] == "RESOLVED"
    assert not any(w.startswith("AI_ANSWER_CONFLICT") for w in adopted["item"]["warnings"])
    assert not any(w.startswith("ANSWER_MISSING") for w in adopted["item"]["warnings"])

    # 2. 已有答案 C，但 AI 返回 D -> EXISTING_CONFLICT 且不覆盖原答案 C
    def fake_invoke_mismatch(**kw):
        return {
            "slot": kw["slot_name"],
            "model": kw["slot_name"],
            "ok": True,
            "error": "",
            "answer": "D",
            "explanation": "测试复核",
            "confidence": 0.85,
            "sketch_svg": "",
        }

    monkeypatch.setattr(ai_solver, "_invoke_slot", fake_invoke_mismatch)
    res2 = ai_solver.solve_item(org_id=org.id, user=user, item_id=item.id, mode="review_existing")
    assert res2["item"]["answer_raw"] == "C"
    assert res2["review"]["status"] == "EXISTING_CONFLICT"


def test_invoke_slot_builds_valid_ai_request_and_idem_key(monkeypatch):
    """回归：_invoke_slot 构造的 AIRequest 必须通过 normalize_idem_key 且以 ctx=ctx 调用 invoke。"""
    from apps.ai import orchestrator
    from apps.ai.orchestrator import AIOrchestrator, AIResult, STATUS_SUCCESS, normalize_idem_key
    from apps.ingest import ai_solver

    captured: dict = {}

    def fake_invoke(req, *, ctx=None):
        captured["req"] = req
        captured["ctx"] = ctx
        captured["idem"] = normalize_idem_key(req)
        return AIResult(
            status=STATUS_SUCCESS,
            data={"answer": "A", "explanation": "**重点**：选 A。", "confidence": 0.9},
            provider="bailian",
            model="qwen3.8-flash",
        )

    monkeypatch.setattr(AIOrchestrator, "invoke", staticmethod(fake_invoke))
    out = ai_solver._invoke_slot(
        org_id=1,
        user_id=1,
        item_id=123,
        slot_name="primary",
        slot_cfg=None,
        sys_prompt="sys",
        user_prompt="user",
        images=[],
        run_nonce="abc123",
    )
    assert out["ok"] is True
    assert out["answer"] == "A"
    assert "**" not in out["explanation"]
    assert captured["idem"].startswith("zf:ai:idem:")
    assert set(captured["req"].options.keys()).issubset(orchestrator._PROVIDER_OPTION_KEYS)


@pytest.mark.django_db
def test_repair_broken_latex_and_self_inconsistency(monkeypatch):
    """验证破损 LaTeX 修复、答案与解析自相矛盾拦截以及手动指定/改答案联动。"""
    from apps.ingest import ai_solver, pipeline
    from apps.ingest.models import IngestBatch, IngestItem, IngestItemStatus, IngestSourceType
    from apps.questionbank.explain_service import extract_claimed_choice_answer, repair_broken_latex

    broken = "阻值为 $20 \times 10^2 = 2000\text{Ω}$，中点 $\x0crac{1}{2} R_{total} = \x0crac{1}{2} \times 2000$，另有 $rac{1}{2} imes 4 ext{V}$。"
    fixed = repair_broken_latex(broken)
    assert "\x0c" not in fixed
    assert "\t" not in fixed
    assert r"\frac{1}{2}" in fixed
    assert r"\times" in fixed
    assert r"\text{Ω}" in fixed
    assert r"\text{V}" in fixed

    assert extract_claimed_choice_answer("综上，选项C正确。") == "C"

    org = Org.objects.create(name="自愈机构")
    user = User.objects.create_user(username="u_fix_test", password="pw", org=org, role="TEACHER")
    batch = IngestBatch.objects.create(org=org, created_by=user, source_type=IngestSourceType.PDF)
    item = IngestItem.objects.create(
        org=org,
        batch=batch,
        seq=1,
        status=IngestItemStatus.PENDING,
        raw_segment={
            "qtype": "SINGLE_CHOICE",
            "stem_text": "测试",
            "options": [{"label": "B", "content_text": "500"}, {"label": "C", "content_text": "1000"}],
            "warnings": [],
        },
    )

    def fake_inconsistent(**kw):
        return {
            "slot": kw["slot_name"],
            "model": "qwen3.8-flash",
            "ok": True,
            "error": "",
            "answer": "B",
            "explanation": "计算结果为 1000。\n\n综上，选项C正确。",
            "claimed_answer": "C",
            "self_inconsistent": False,
            "confidence": 0.9,
            "sketch_svg": "",
        }

    monkeypatch.setattr(ai_solver, "_invoke_slot", fake_inconsistent)
    res = ai_solver.solve_item(org_id=org.id, user=user, item_id=item.id, mode="all", override_multi=False)
    assert res["review"]["status"] == "CONFLICT"
    assert res["review"]["models"][0]["self_inconsistent"] is True
    assert any(w.startswith("AI_ANSWER_CONFLICT") for w in res["item"]["warnings"])

    # 手动在核对界面指定正确选项 C
    manual_res = ai_solver.adopt_review_choice(
        org_id=org.id, user=user, item_id=item.id, action="manual", answer_raw="C"
    )
    assert manual_res["item"]["answer_raw"] == "C"
    assert manual_res["review"]["status"] == "RESOLVED"
    assert not any(w.startswith("AI_ANSWER_CONFLICT") for w in manual_res["item"]["warnings"])

    # 若再次标为 CONFLICT 后通过常规保存改答案，也应自动消解
    item.refresh_from_db()
    raw = dict(item.raw_segment)
    raw["ai_review"]["status"] = "CONFLICT"
    raw["warnings"] = ["AI_ANSWER_CONFLICT: test"]
    item.raw_segment = raw
    item.save(update_fields=["raw_segment"])

    updated = pipeline.update_item(org_id=org.id, user=user, item_id=item.id, patch={"answer_raw": "C"})
    assert updated["ai_review"]["status"] == "RESOLVED"
    assert not any(w.startswith("AI_ANSWER_CONFLICT") for w in updated["warnings"])
