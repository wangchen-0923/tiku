"""卡级链路验收（方案 51 P0–P3）：出处 / 题绑卡 / 重构候选采纳。

判据（每条可判定）：
1. 已有出处的卡：GET spans 返回 EXACT 且恰一条 primary；
2. 非法摘录写出处 → 400（不写库）；
3. 题绑点后 card-scope 的 from_nodes 不为空，且 all ⊇ explicit；
4. 手工绑卡 → 再解绑，引用行保留且 is_current=False；
5. 重构候选：accept 后版本恰 +1、版本快照带 source_spans；二次 accept → 409；
6. STALE：卡被改到 v+1 后再采纳旧候选 → 409，正文不变；
7. 审核队列同时含 NEW 与 REWRITE 两类。

★ 造数只自建（标题前缀 __verify51__），跑完硬删；不碰真库既有卡。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeEntryRewrite,
    KnowledgeEntrySourceSpan,
    KnowledgeEntryVersion,
    KnowledgeRewriteStatus,
    QuestionEntryRef,
)
from apps.knowledge.rewrite_service import RewriteError, RewriteService  # noqa: E402
from apps.questionbank.models import Question, QuestionKnowledge  # noqa: E402

PASS = FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  OK {name}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  FAIL {name}  —— {detail}")


def main() -> int:
    admin = User.objects.filter(username="admin").first()
    assert admin is not None
    org_id = admin.org_id
    ac = APIClient()
    ac.force_authenticate(user=admin)

    # ── 基准卡：找一张有出处的真实卡读接口 ──
    with_span = (
        KnowledgeEntrySourceSpan.objects.filter(org_id=org_id)
        .values_list("entry_id", flat=True).first()
    )
    check("库内存在有出处的卡", with_span is not None, str(with_span))
    r = ac.get(f"/api/v1/knowledge/entries/{with_span}/spans/")
    items = (r.json().get("data") or []) if r.status_code == 200 else []
    check("GET spans 200", r.status_code == 200, f"HTTP {r.status_code}")
    check("出处为 EXACT 且仅一条 primary",
          bool(items) and all(x["verify_state"] == "EXACT" for x in items)
          and sum(1 for x in items if x["primary"]) == 1,
          str([(x["verify_state"], x["primary"]) for x in items]))

    # ── 非法摘录 → 400 ──
    span = KnowledgeEntrySourceSpan.objects.filter(org_id=org_id).first()
    bad = [{"document_id": span.document_id, "start": span.start,
            "end": span.end, "quote": "这句话原文里绝对没有", "primary": True}]
    r = ac.post(f"/api/v1/knowledge/entries/{span.entry_id}/spans/",
                {"spans": bad}, format="json")
    check("非法摘录被拒（400）", r.status_code == 400, f"HTTP {r.status_code}")

    # ── 题绑点 → card-scope ──
    qk = QuestionKnowledge.objects.filter(org_id=org_id).first()
    q = Question.objects.for_org(org_id).filter(pk=qk.question_id).first()
    r = ac.get(f"/api/v1/knowledge/questions/{q.pk}/card-scope/")
    scope = (r.json().get("data") or {}) if r.status_code == 200 else {}
    check("card-scope 200", r.status_code == 200, f"HTTP {r.status_code}")
    check("绑点覆盖该点下卡（from_nodes 非空）",
          len(scope.get("from_nodes") or []) > 0, str(len(scope.get("from_nodes") or [])))
    check("all = explicit ∪ from_nodes",
          set(scope.get("all") or []) ==
          set(scope.get("explicit") or []) | set(scope.get("from_nodes") or []))

    # ── 自建临时卡：出处 / 候选 / 采纳 / STALE / 幂等 ──
    entry = None
    try:
        with transaction.atomic():
            entry = KnowledgeEntry.objects.create(
                org_id=org_id, course_id=1, title="__verify51__ 临时卡",
                content="旧正文：一句话。", entry_type="CONCEPT",
                status="DRAFT", created_by=admin, current_version_no=1,
            )
            KnowledgeEntryVersion.objects.create(
                entry=entry, version_no=1, title=entry.title,
                content_snapshot=entry.content, source_spans=[],
                change_note="验收造数",
            )
            KnowledgeEntryNode.objects.create(
                org_id=org_id, entry=entry, node_id=qk.knowledge_node_id,
                source="TEACHER",
            )
            KnowledgeEntrySourceSpan.objects.create(
                org_id=org_id, entry=entry, document_id=span.document_id,
                start=span.start, end=span.end, heading_path=span.heading_path,
                quote=span.quote, primary=True, verify_state="EXACT",
            )
            rw = RewriteService.create_candidate(
                entry, title="__verify51__ 新标题", content="新正文：依据原文重写。",
                entry_type="CONCEPT",
                spans=[{"document_id": span.document_id, "start": span.start,
                        "end": span.end, "heading_path": span.heading_path,
                        "quote": span.quote, "primary": True}],
                warnings=["原文未给出数值"], prompt_version=0,
            )
        # 发布前是 DRAFT：审核队列应能看到 NEW + REWRITE
        r = ac.get("/api/v1/knowledge/reviews/?kind=all")
        data = r.json().get("data") or {}
        kinds = {x["kind"] for x in data.get("items") or []}
        check("审核队列同时含 NEW 与 REWRITE",
              {"NEW", "REWRITE"} <= kinds, str(kinds))

        # accept
        r = ac.post(f"/api/v1/knowledge/entries/{entry.pk}/rewrites/{rw.pk}/accept/")
        check("accept 200", r.status_code == 200, f"HTTP {r.status_code} {r.content[:120]}")
        entry.refresh_from_db()
        check("采纳后版本恰 +1", entry.current_version_no == 2, str(entry.current_version_no))
        v2 = KnowledgeEntryVersion.objects.filter(entry=entry, version_no=2).first()
        check("v2 快照正文=候选正文", v2 is not None and v2.content_snapshot == "新正文：依据原文重写。")
        check("v2 快照带出处", v2 is not None and len(v2.source_spans or []) == 1,
              str((v2.source_spans if v2 else None)))

        # 二次采纳 → 409
        r = ac.post(f"/api/v1/knowledge/entries/{entry.pk}/rewrites/{rw.pk}/accept/")
        check("二次采纳 409", r.status_code == 409, f"HTTP {r.status_code}")

        # STALE：基于 v2 造候选，再把卡改到 v3，然后采纳
        rw2 = RewriteService.create_candidate(
            entry, title="x", content="y", spans=[],
        )
        # ★ 用真实升版生成 v3 快照，不能只改 current_version_no 造假状态；
        #   绑卡现在精确要求当前版本快照存在（不再静默拿最新版兜底）。
        from apps.knowledge.services import KnowledgeEntryService
        with transaction.atomic():
            KnowledgeEntryService.snapshot_version(
                entry, change_note="STALE 验证：真实升到 v3",
            )
        entry.refresh_from_db()
        check(
            entry.current_version_no == 3
            and KnowledgeEntryVersion.objects.filter(entry=entry, version_no=3).exists(),
            "STALE 场景真实生成 v3（current_version_no 与版本行一致）",
        )
        r = ac.post(f"/api/v1/knowledge/entries/{entry.pk}/rewrites/{rw2.pk}/accept/")
        check("STALE 409", r.status_code == 409, f"HTTP {r.status_code}")
        entry.refresh_from_db()
        check("STALE 不改正文", entry.content == "新正文：依据原文重写。", entry.content[:20])
        check("STALE 候选被标记", KnowledgeEntryRewrite.objects.get(pk=rw2.pk).status
              == KnowledgeRewriteStatus.STALE)

        # DRAFT 卡不可绑；先发布为 ACTIVE 再绑 → 解绑
        r = ac.post(f"/api/v1/knowledge/questions/{q.pk}/entry-refs/",
                    {"entry_id": entry.pk}, format="json")
        check("DRAFT 知识卡不允许绑卡（409）", r.status_code == 409, f"HTTP {r.status_code}")
        check(
            "DRAFT 绑卡被拒后没有 current ref",
            not QuestionEntryRef.objects.filter(
                question_id=q.pk, entry_id=entry.pk, is_current=True).exists(),
        )
        entry.refresh_from_db()
        check("此时卡仍为 DRAFT", entry.status == "DRAFT", entry.status)
        r = ac.post(f"/api/v1/knowledge/entries/{entry.pk}/publish/")
        check("发布 DRAFT 为 ACTIVE 200", r.status_code == 200, f"HTTP {r.status_code} {r.content[:100]}")
        entry.refresh_from_db()
        check("发布后状态 ACTIVE", entry.status == "ACTIVE", entry.status)
        r = ac.post(f"/api/v1/knowledge/questions/{q.pk}/entry-refs/",
                    {"entry_id": entry.pk}, format="json")
        check("手工绑卡 200", r.status_code == 200, f"HTTP {r.status_code} {r.content[:120]}")
        ref = QuestionEntryRef.objects.filter(question_id=q.pk, entry_id=entry.pk,
                                              is_current=True).first()
        check("绑卡后 is_current=True", ref is not None)
        if ref is not None:
            r = ac.delete(f"/api/v1/knowledge/questions/{q.pk}/entry-refs/{ref.pk}/")
            check("解绑 200", r.status_code == 200, f"HTTP {r.status_code}")
            ref.refresh_from_db()
            check("解绑保留行且 is_current=False", ref.is_current is False)
        # 版本行与 current_version_no 不同步时：不许静默拿最新版冒充绑定。
        with transaction.atomic():
            KnowledgeEntry.objects.filter(pk=entry.pk).update(current_version_no=99)
            bad_bind = ac.post(
                f"/api/v1/knowledge/questions/{q.pk}/entry-refs/",
                {"entry_id": entry.pk}, format="json",
            )
            check("current_version_no 无对应版本快照 → 绑卡被拒 409", bad_bind.status_code == 409, f"HTTP {bad_bind.status_code}")
            check(
                "版本不一致被拒后没有新建 current ref",
                not QuestionEntryRef.objects.filter(
                    question_id=q.pk, entry_id=entry.pk, is_current=True).exists(),
            )
            transaction.set_rollback(True)
    finally:
        if entry is not None:
            QuestionEntryRef.objects.filter(entry_id=entry.pk).delete()
            KnowledgeEntryRewrite.objects.filter(entry_id=entry.pk).delete()
            KnowledgeEntrySourceSpan.objects.filter(entry_id=entry.pk).delete()
            KnowledgeEntryVersion.objects.filter(entry_id=entry.pk).delete()
            KnowledgeEntryNode.objects.filter(entry_id=entry.pk).delete()
            KnowledgeEntry._base_manager.filter(pk=entry.pk).delete()

    print(f"\nPASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
