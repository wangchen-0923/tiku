"""端到端验证：段落动作执行（`documents/{id}/apply/`）。

★ 为什么必须有这个脚本：`verify_segment_apply_logic.py` 只验纯函数，
  而 apply 的真实风险全在**跨层衔接**上——建卡时 `status` 有没有真的写成 DRAFT、
  出处区间有没有真的落在段上、`applied_at` 有没有真的挡住第二次执行。
  这些「接口 200 但数据不对」的错，只有真库能抓出来。

覆盖：
  A1  NEW 段 → 建出一张 DRAFT 卡（不是 ACTIVE）
  A2  该卡有 1 条出处区间，且区间等于段落区间（EXACT/ANCHORED）
  A3  段落被标记 applied_at（否则下一批还会取到它，remaining 永不归零）
  A4  再跑一次 → 该段不再被取（幂等，不重复建卡）
  A5  UPDATE 段 → 产出 KnowledgeEntryRewrite(PENDING)，且**卡正文没变**
  A6  改判（set_segment_action）会清空 applied_at，该段重新可执行
  A7  全流程零残留（rollback），活库可重复跑

用法：
    python scripts/verify_segment_apply.py            # 打桩模型，验编排与数据衔接
    python scripts/verify_segment_apply.py --live     # 真实模型（需要 ZF_AI_API_KEY）

★ 为什么默认打桩：本机 `ZF_AI_API_KEY` 只存在于**服务进程**的环境里
  （`start.py` 从调用方终端继承），独立脚本拿不到。打桩验的是
  「建卡 → 写区间 → 打标记 → 幂等」这条衔接，模型输出质量由
  `verify_ai_provider_openai.py --live` 与真实界面验收负责。
  `--live` 保留给有密钥的环境，判据完全相同。
"""
from __future__ import annotations

import os
import sys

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
    live = "--live" in sys.argv
    from django.db import connection, transaction

    from apps.knowledge.models import (
        KnowledgeDocument,
        KnowledgeDocumentNode,
        KnowledgeDocumentSegment,
        KnowledgeEntry,
        KnowledgeEntryRewrite,
        KnowledgeEntrySourceSpan,
        KnowledgeRewriteStatus,
        KnowledgeSegmentAction,
    )
    from apps.knowledge import segment_apply
    from apps.knowledge.segment_apply import apply_document_segments, _pending_segments

    if not live:
        # ★ 打桩：只替换「调模型得正文」这一步，其余（建卡、写 span、
        #   标记、幂等判断）全部走真实代码路径。
        def fake_compose(doc, seg, *, org_id, operator_id):
            return {
                "title": f"验证卡-第{seg.ordinal}段",
                "content": f"这是对第 {seg.ordinal} 段原文的验证用正文，"
                           f"长度足够通过非空校验。原文开头：{(seg.text or '')[:40]}",
                "entry_type": "CONCEPT",
                "warnings": ["打桩模式生成的正文，仅用于验证编排"],
                "source_ref": f"{doc.title} · {seg.heading_path}",
                "node_ids": [],
            }

        segment_apply._compose_new_card = fake_compose

        from apps.knowledge import reforge_service
        from apps.knowledge.rewrite_service import RewriteService

        def fake_reforge(entry, *, org_id, operator_id, source_override=None):
            span = (source_override or [{}])[0]
            rw = RewriteService.create_candidate(
                entry,
                title=entry.title,
                content=(entry.content or "")[:400] + "（打桩重构）",
                entry_type=entry.entry_type,
                spans=[{
                    "document_id": span.get("document_id"),
                    "start": span.get("start"), "end": span.get("end"),
                    "heading_path": span.get("heading_path", ""),
                    "quote": span.get("quote", ""), "primary": True,
                }] if span.get("document_id") else [],
                warnings=["打桩模式"],
                document_id=span.get("document_id"),
            )
            return {"rewrite_id": rw.pk, "warnings": ["打桩模式"],
                    "span_index": 0, "content_chars": len(rw.content_after)}

        reforge_service.reforge_entry = fake_reforge
        print("模式：打桩（不调模型）")
    else:
        print("模式：真实模型")
    from apps.knowledge.segments import ensure_segments, segments_of

    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"),
          params.get("dbname") or connection.settings_dict.get("NAME"))

    # 源资料：真教材（保证段落有内容、模型能写出卡）
    src = (
        KnowledgeDocument.objects.filter(
            pk=322, deleted_at__isnull=True,
        ).first()
        or KnowledgeDocument.objects.filter(deleted_at__isnull=True).first()
    )
    check(src is not None, "存在可用源资料")
    if src is None:
        return 1
    segs_src = segments_of(src)[:2]
    check(len(segs_src) >= 2, f"源资料有 ≥2 段（实际 {len(segs_src)}）")
    if len(segs_src) < 2:
        return 1

    # 目标卡：UPDATE 要更新的那张（取一张 ACTIVE 且属于同课程的）
    target = (
        KnowledgeEntry.objects.filter(
            org_id=src.org_id, status="ACTIVE", deleted_at__isnull=True,
            course_id=src.course_id,
        ).order_by("id").first()
    )
    check(target is not None, "存在可用于 UPDATE 的卡")
    if target is None:
        return 1

    # ★ 必须带 Markdown 标题：`split_document` 按标题成组，
    #   纯正文拼接会被当成**一个**组切成 1 段（第一次跑就栽在这里）。
    text = "\n\n".join(
        f"## 验证小节{i + 1}\n{s.text}" for i, s in enumerate(segs_src)
    )
    org_id = src.org_id
    course = src.course
    node = KnowledgeDocumentNode.objects.filter(document=src).first()
    node_ids = [node.node_id] if node else []

    try:
        with transaction.atomic():
            # ── 造一份临时资料（只切段，不建块） ──
            from apps.media.models import Asset

            import uuid as _uuid

            asset = Asset.objects.create(
                org_id=org_id, kind="DOCUMENT",
                # oss_key 有 unique 约束：用 uuid 保证重复跑不撞键
                oss_key=f"zf/{org_id}/document/apply-verify-{_uuid.uuid4().hex}.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                byte_size=len(text.encode("utf-8")),
                sha256=_uuid.uuid4().hex,
            )
            check(asset is not None, "临时 Asset 建好（document.asset 是 PROTECT NOT NULL）")

            doc = KnowledgeDocument.objects.create(
                org_id=org_id, course=course, title="apply验证-临时资料",
                asset=asset, source_filename="apply-verify.docx",
                char_count=len(text), full_text=text, normalized_text=text,
                normalize_status="DONE", parse_status="EXTRACTED",
                created_by_id=None,
            )
            stats = ensure_segments(doc, refresh=True)
            check(stats["total"] >= 2, f"临时资料切出 {stats['total']} 段")
            if stats["total"] < 2:
                raise RuntimeError("__ROLLBACK__")

            segs = segments_of(doc)[:2]
            seg_new, seg_upd = segs[0], segs[1]
            # 挂点 + 指定动作
            if node_ids:
                KnowledgeDocumentNode.objects.create(
                    org_id=org_id, document=doc, node_id=node_ids[0], source="TEACHER",
                )
            for seg in segs:
                seg.node_ids = node_ids
                seg.action = KnowledgeSegmentAction.NEW.value
                seg.status = "PARSED"
                seg.save(update_fields=["node_ids", "action", "status", "updated_at"])
            seg_upd.action = KnowledgeSegmentAction.UPDATE.value
            seg_upd.matched_entry = target
            seg_upd.save(update_fields=["action", "matched_entry", "updated_at"])

            # ── A1~A3：执行一批（2 段 = 2 次真实模型调用） ──
            print("\n[执行 apply，2 段，真实模型调用]")
            res = apply_document_segments(
                doc, org_id=org_id, operator_id=None, limit=5,
            )
            print("  返回", {
                "created": len(res["created"]), "rewrites": len(res["rewrites"]),
                "skipped": len(res["skipped"]), "failed": len(res["failed"]),
                "remaining": res["remaining"],
            })
            for f in res["failed"]:
                print("  失败", f)

            check(
                len(res["created"]) == 1 and len(res["rewrites"]) == 1,
                f"NEW 建 1 张、UPDATE 产 1 条候选（实际 {len(res['created'])}/{len(res['rewrites'])}）",
            )

            if res["created"]:
                info = res["created"][0]
                entry = KnowledgeEntry.objects.get(pk=info["entry_id"])
                check(
                    entry.status == "DRAFT",
                    f"A1 新建卡状态是 DRAFT（实际 {entry.status}）",
                )
                spans = list(KnowledgeEntrySourceSpan.objects.filter(entry=entry))
                check(len(spans) == 1, f"A2 出处区间 1 条（实际 {len(spans)}）")
                if spans:
                    sp = spans[0]
                    seg = KnowledgeDocumentSegment.objects.get(pk=info["segment_id"])
                    check(
                        sp.start == seg.char_start and sp.end == seg.char_end,
                        f"A2b 区间等于段落区间（{sp.start}-{sp.end} vs {seg.char_start}-{seg.char_end}）",
                    )
                    check(
                        sp.verify_state in ("EXACT", "ANCHORED"),
                        f"A2c 校验态 {sp.verify_state}",
                    )
                seg0 = KnowledgeDocumentSegment.objects.get(pk=info["segment_id"])
                check(seg0.applied_at is not None, "A3 段落写了 applied_at")

            if res["rewrites"]:
                rw = KnowledgeEntryRewrite.objects.get(pk=res["rewrites"][0]["rewrite_id"])
                check(
                    rw.status == KnowledgeRewriteStatus.PENDING.value,
                    f"A5 候选状态 PENDING（实际 {rw.status}）",
                )
                target.refresh_from_db()
                check(
                    target.content == rw.content_before,
                    "A5b 卡正文没被改写（只产候选）",
                )
                seg1 = KnowledgeDocumentSegment.objects.get(
                    pk=res["rewrites"][0]["segment_id"])
                check(seg1.applied_at is not None, "A5c UPDATE 段也写了 applied_at")

            # ── A4：再跑一次，不该再取到这两段 ──
            # ★ 只有**确实产出了东西**才验这条：模型失败时段落不标 applied_at
            #   （否则再也重试不了），二次执行仍会取到它——那是正确行为，
            #   不是幂等失效。
            if res["created"] or res["rewrites"]:
                again = apply_document_segments(doc, org_id=org_id, limit=5)
                check(
                    again["requested"] == 0 and again["remaining"] == 0,
                    f"A4 二次执行不再取到已执行段（requested={again['requested']}）",
                )
                check(
                    KnowledgeEntry.objects.filter(
                        document=doc, deleted_at__isnull=True).count()
                    == len(res["created"]),
                    "A4b 没有重复建卡",
                )
            else:
                print("  --  A4 跳过（本批没有产物，二次执行仍会取到是正确行为）")

            # ── A6：改判清标记，重新可执行 ──
            from apps.knowledge.segments import set_segment_action

            seg_new.refresh_from_db()
            set_segment_action(
                org_id=org_id, segment_id=seg_new.pk,
                action=KnowledgeSegmentAction.SKIP.value,
            )
            seg_new.refresh_from_db()
            check(
                seg_new.applied_at is None,
                "A6 改判清空 applied_at（能重新执行）",
            )
            pending = _pending_segments(doc, segment_ids=None, limit=100)
            check(
                any(s.pk == seg_new.pk for s in pending) is False,
                "A6b 改成 SKIP 后不再进待执行队列",
            )

            # ── A7：显式回滚 ──
            transaction.set_rollback(True)
            raise RuntimeError("__ROLLBACK__")
    except RuntimeError as exc:
        if "__ROLLBACK__" not in str(exc):
            raise
        print("\n  [rollback] 验证数据已回滚，活库零污染")

    # 回滚后确认无残留
    check(
        not KnowledgeDocument.objects.filter(title="apply验证-临时资料").exists(),
        "A7 回滚后无临时资料残留",
    )

    print(f"\napply 端到端：PASS {PASS} / FAIL {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
