"""P0 契约回归：范围选择、动作产物持久化、失败不丢队列、UPDATE 全量复核。

全部在自建临时资料 + 回滚事务里验证；模型调用只打桩，不花钱。
用法：python scripts/verify_p0_segment_scope_contract.py
"""
from __future__ import annotations

import os
import re
import sys
import uuid
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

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


class _Rollback(Exception):
    pass


def main() -> int:
    from django.db import connection, transaction

    from apps.common.exceptions import ValidationFailed
    from apps.common.constants import KnowledgeEntryType
    from apps.knowledge import entry_review, segment_apply
    from apps.knowledge.models import (
        KnowledgeDocument,
        KnowledgeEntry,
        KnowledgeEntrySourceSpan,
        KnowledgeNode,
        Task,
    )
    from apps.knowledge.segments import (
        apply_parse_actions,
        ensure_segments,
        segment_task_map,
        segments_of,
        select_parse_segments,
    )

    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"), params.get("dbname"))

    # ── S1 归一版教材的段→任务映射是确定的（结构断言，不押段数水位）──
    for doc_id, expected_tasks, first_task_count in ((322, 22, 22), (323, 22, 26)):
        doc = KnowledgeDocument.objects.filter(
            pk=doc_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            print(f"  --  S1 skip：资料 #{doc_id} 不存在")
            continue
        segs = segments_of(doc)
        mapping = segment_task_map(doc, segments=segs)
        check(len(mapping) == len(segs), f"S1 doc#{doc_id} 每段都有任务归属（{len(mapping)}/{len(segs)}）")
        tid_counts: dict[int, int] = {}
        for tid in mapping.values():
            tid_counts[tid] = tid_counts.get(tid, 0) + 1
        check(len(tid_counts) == expected_tasks, f"S1 doc#{doc_id} 覆盖 {expected_tasks} 个任务（实际 {len(tid_counts)}）")
        ok_tasks = set(
            Task.objects.filter(
                course_id=doc.course_id, deleted_at__isnull=True, pk__in=tid_counts,
            ).values_list("pk", flat=True)
        )
        check(ok_tasks == set(tid_counts), f"S1 doc#{doc_id} 归属任务都属于本课程")
        first = min(tid_counts, key=lambda x: min(
            s.ordinal for s in segs if mapping[s.pk] == x
        ))
        check(
            tid_counts[first] == first_task_count,
            f"S1 doc#{doc_id} 首任务含项目导语共 {first_task_count} 段（实际 {tid_counts[first]}）",
        )

    # ── S1b 匹配池不能再只给前 12 张卡：任务一的 35 张卡必须都能拿到 id ──
    from apps.knowledge.import_service import _existing_entries_text
    task1 = Task.objects.filter(code="JXJC-C01-T01", deleted_at__isnull=True).first()
    if task1 is None:
        print("  --  S1b skip：任务 JXJC-C01-T01 不存在")
    else:
        node_ids = list(
            KnowledgeNode.objects.filter(task_id=task1.pk, deleted_at__isnull=True)
            .order_by("id").values_list("id", flat=True)
        )
        expected_ids = set(
            KnowledgeEntry.objects.filter(
                entry_links__node_id__in=node_ids, deleted_at__isnull=True,
            ).values_list("id", flat=True)
        )
        text = _existing_entries_text(task1.org_id, node_ids)
        seen_ids = {int(x) for x in re.findall(r"\[E(\d+)\]", text)}
        missing_ids = expected_ids - seen_ids
        check(
            len(expected_ids) > 12 and not missing_ids,
            f"S1b 任务一的 {len(expected_ids)} 张已有卡全部进入匹配池（缺 {len(missing_ids)}）",
        )

    # ── S2 范围选择：非空、存在的当前修订段；非法不回落全量 ──
    src = KnowledgeDocument.objects.filter(pk=322, deleted_at__isnull=True).first()
    if src is None:
        src = KnowledgeDocument.objects.filter(deleted_at__isnull=True).first()
    check(src is not None, "S2 存在可作样本的源资料")
    if src is None:
        return 1
    src_segs = segments_of(src)
    check(len(src_segs) >= 5, "S2 源资料至少 5 段")
    if len(src_segs) < 5:
        return 1

    for bad, label in (([], "空数组"), ([999_999_999], "不存在段"), (["x"], "非整数")):
        caught = False
        try:
            select_parse_segments(src, src_segs, bad)
        except (ValidationFailed, TypeError, ValueError):
            caught = True
        check(caught, f"S2 {label} 不静默回落全量")
    picked = select_parse_segments(src, src_segs, [src_segs[2].pk, src_segs[0].pk])
    check(
        [s.pk for s in picked] == [src_segs[0].pk, src_segs[2].pk],
        "S2 传入段按 ordinal 排序、不重复",
    )

    # ── S3 自建资料：先 PENDING 时节点建议落库；再验证 apply 的事务/队列语义 ──
    from apps.knowledge.models import KnowledgeDocumentNode
    from apps.media.models import Asset

    text = "\n\n".join(
        f"## 契约测试小节{i + 1}\n{s.text}" for i, s in enumerate(src_segs[:5])
    )
    node = (
        KnowledgeNode.objects.for_org(src.org_id)
        .filter(course_id=src.course_id, deleted_at__isnull=True)
        .order_by("id").first()
    )
    check(node is not None, "S3 源课程有可用知识点")
    if node is None:
        return 1
    nid = node.pk
    orig_compose = segment_apply._compose_new_card
    orig_bind = segment_apply._bind_entry_source_spans

    try:
        with transaction.atomic():
            asset = Asset.objects.create(
                org_id=src.org_id, kind="DOCUMENT",
                oss_key=f"zf/{src.org_id}/document/p0-contract-{uuid.uuid4().hex}.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                byte_size=len(text.encode("utf-8")), sha256=uuid.uuid4().hex,
            )
            doc = KnowledgeDocument.objects.create(
                org_id=src.org_id, course=src.course, title="P0契约验证-临时资料",
                asset=asset, source_filename="p0-contract.docx",
                char_count=len(text), full_text=text, normalized_text=text,
                normalize_status="DONE", parse_status="EXTRACTED",
                created_by_id=None,
            )
            KnowledgeDocumentNode.objects.create(
                org_id=src.org_id, document=doc, node=node, source="TEACHER",
            )
            stats = ensure_segments(doc, refresh=True)
            segs = segments_of(doc)
            check(stats["total"] >= 5 and len(segs) >= 5, f"S3 临时资料切出 {len(segs)} 段")
            target = segs[:5]
            actions = {
                s.ordinal: {
                    "action": "NEW", "matched_entry_id": None,
                    "reason": "契约测试：整段新建", "confidence": 1.0,
                }
                for s in target[:4]
            }
            actions[target[4].ordinal] = {
                "action": "SKIP", "matched_entry_id": None,
                "reason": "留给后续失败/回滚用例", "confidence": 1.0,
            }
            candidates = [
                {"section_no": s.ordinal, "suggested_node_ids": [nid]}
                for s in target[:4]
            ]
            out = apply_parse_actions(doc, actions=actions, candidates=candidates, segments=target)
            check(out["updated"] == 5, "S3 apply_parse_actions 写入 5 段")
            for s in target[:4]:
                s.refresh_from_db()
            check(all(s.action == "NEW" and s.status == "PARSED" for s in target[:4]),
                  "S3 四段 NEW/已解析动作落库")
            check(all(s.node_ids == [nid] for s in target[:4]),
                  "S3 候选建议知识点持久化到段（NEW 生成时不再丢）")
            check(all(s.candidate_count == 1 for s in target[:4]),
                  "S3 candidate_count 落库为 1")

            # 模拟旧解析没有 candidate_count：apply 新建后必须把 1 真正 UPDATE 进库。
            from apps.knowledge.models import KnowledgeDocumentSegment
            KnowledgeDocumentSegment.objects.filter(pk__in=[s.pk for s in target]).update(
                candidate_count=0,
            )
            fail_second = {"on": True}

            def fake_compose(d, seg, *, org_id, operator_id):
                if fail_second["on"] and seg.pk == target[1].pk:
                    raise RuntimeError("打桩：模型请求超时")
                return {
                    "title": f"P0契约卡-{seg.ordinal}",
                    "content": f"第 {seg.ordinal} 段的契约验证正文，仅用于事务与队列断言。",
                    "entry_type": KnowledgeEntryType.CONCEPT.value,
                    "warnings": [], "source_ref": "契约验证",
                    "node_ids": [nid],
                }

            segment_apply._compose_new_card = fake_compose
            r1 = segment_apply.apply_document_segments(
                doc, org_id=src.org_id, operator_id=None, limit=2,
            )
            check(len(r1["created"]) == 1, "S4 第一段成功建卡")
            check(len(r1["failed"]) == 1 and r1["failed"][0]["ordinal"] == target[1].ordinal,
                  "S4 第二段失败进 failed（不再伪装成 skipped）")
            check(r1["remaining"] == 3,
                  f"S4 失败段仍计入 remaining（应为 3，实际 {r1['remaining']}）")
            target[0].refresh_from_db()
            target[1].refresh_from_db()
            check(target[0].applied_at is not None and target[1].applied_at is None,
                  "S4 成功段打 applied_at；失败段不打，可重试")
            check(target[0].candidate_count == 1,
                  "S4 _mark_applied 同步保存 candidate_count=1")
            ent0 = KnowledgeEntry.objects.get(
                pk=r1["created"][0]["entry_id"], org_id=src.org_id,
            )
            check(ent0.status == "DRAFT", "S5 NEW 产物是 DRAFT（不直接发布）")
            span0 = KnowledgeEntrySourceSpan.objects.get(entry=ent0)
            check(span0.start == target[0].char_start and span0.end == target[0].char_end,
                  "S5 NEW 出处区间精确等于段区间")
            check(span0.verify_state == "EXACT", "S5 新卡出处校验态 EXACT")

            fail_second["on"] = False
            r2 = segment_apply.apply_document_segments(
                doc, org_id=src.org_id, operator_id=None, limit=5,
            )
            check(len(r2["created"]) == 3 and not r2["failed"] and r2["remaining"] == 0,
                  f"S4 修好后只重试剩余段（created={len(r2['created'])} remaining={r2['remaining']}）")
            check(KnowledgeEntry.objects.filter(document=doc, deleted_at__isnull=True).count() == 4,
                  "S4 重试不重复建第一段的卡（共 4 张）")
            r3 = segment_apply.apply_document_segments(
                doc, org_id=src.org_id, operator_id=None, limit=5,
            )
            check(r3["requested"] == 0 and r3["remaining"] == 0,
                  "S4 第三批 requested=0 remaining=0")

            # 第 5 段：出处绑定返回空 → 必须回滚整笔 NEW，不能留无据 DRAFT。
            target[4].refresh_from_db()
            target[4].action = "NEW"
            target[4].status = "PARSED"
            target[4].node_ids = [nid]
            target[4].candidate_count = 0
            target[4].save(update_fields=[
                "action", "status", "node_ids", "candidate_count", "updated_at",
            ])
            segment_apply._bind_entry_source_spans = lambda **kwargs: []
            before_entries = KnowledgeEntry.objects.filter(
                document=doc, deleted_at__isnull=True,
            ).count()
            r4 = segment_apply.apply_document_segments(
                doc, org_id=src.org_id, operator_id=None,
                segment_ids=[target[4].pk], limit=1,
            )
            target[4].refresh_from_db()
            check(
                len(r4["failed"]) == 1 and len(r4["created"]) == 0
                and r4["remaining"] == 1 and target[4].applied_at is None,
                f"S5 无出处时拒绝 created 并保持待重试（{r4['failed']}）",
            )
            check(
                KnowledgeEntry.objects.filter(
                    document=doc, deleted_at__isnull=True,
                ).count() == before_entries,
                "S5 无出处失败时 DRAFT 与挂点/版本整笔回滚",
            )

            transaction.set_rollback(True)
            raise _Rollback
    except _Rollback:
        print("  [rollback] 契约测试临时资料已回滚，零污染活库")
    finally:
        segment_apply._compose_new_card = orig_compose
        segment_apply._bind_entry_source_spans = orig_bind

    check(
        not KnowledgeDocument.objects.filter(title="P0契约验证-临时资料").exists(),
        "S3 回滚后无临时资料残留",
    )

    # ── S6 UPDATE 复核必须遍历全部 UPDATE，不是只审前 10 条 ──
    segs = [
        SimpleNamespace(ordinal=i, heading_path="契约/任务一", text=f"第{i}段正文")
        for i in range(1, 13)
    ]
    actions = {
        i: {"action": "UPDATE", "matched_entry_id": 1000 + i, "reason": ""}
        for i in range(1, 13)
    }
    seen_batches: list[list[int]] = []
    orig_review = entry_review.review_matches

    def fake_review(**_kw):
        its = _kw["items"]
        seen_batches.append([int(it["ordinal"]) for it in its])
        return {
            "verdicts": {
                int(it["ordinal"]): {
                    "entry_id": int(it["entry_id"]), "verdict": "MATCH",
                    "confidence": 0.9, "reason": "",
                } for it in its
            },
            "called": True, "error": "",
        }

    entry_review.review_matches = fake_review
    try:
        out = entry_review.review_document_update_actions(
            doc=SimpleNamespace(pk=1), org_id=1, actions=actions,
            segments=segs, operator_id=None,
        )
        check(seen_batches == [list(range(1, 11)), [11, 12]],
              f"S6 12 条 UPDATE 分两批复核（实际 {seen_batches}）")
        check(out["checked"] == 12 and out["downgraded"] == 0 and not out["error"],
              f"S6 12 条全部复核、无遗漏（checked={out['checked']}）")
    finally:
        entry_review.review_matches = orig_review

    print(f"\n契约验证：PASS {PASS} / FAIL {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
