"""P2 三链路接入 · 证据链验证（v6.1a 冻结基线）。

★ 真库 self-contained：在**回滚事务**里自建资料块 + 条目 + 引用，
  结束抛 RuntimeError 回滚，活库零污染 —— 可重复跑、不依赖外部造数脚本。
★ 连库口径：显式 ZF_DB_PORT=15433；先打印 host:port/dbname。

判据（对齐方案 33 第十节 P2 相关 + 第五节业务流程）：
  P2-A  commit 候选带 section_no/heading_path → 写 KnowledgeEntryBlockRef；
        heading_path 不符 → 不绑（不张冠李戴）；绑定后 visibility 重算。
  P2-B  add_reference(evidences=...) 落 QuestionEvidenceRef；verified_at 非空；
        verify_state 来自 verify_quote(引文, 原文块 text)；重复调用幂等不追加。
  P2-C  collect 能从 BlockRef 取到块；编造引文 verify_quote 判 QUOTE_NOT_FOUND
        （真实模型引用率只观测，不作门槛）。
  P2-D  trace 读 QuestionEvidenceRef 的 block.text（含软删仍可读）。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, "D:/tiku/.devdeps")
sys.path.insert(0, "D:/tiku/server")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

PASS = 0
FAIL = 0


def check(cond: bool, msg: str) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK", msg)
    else:
        FAIL += 1
        print("  ✗ FAIL", msg)


class _Ctx:
    pass


def main() -> None:
    import django

    django.setup()
    from django.db import connection, transaction

    from apps.knowledge.import_service import _bind_entry_source_spans
    from apps.knowledge.models import (
        KnowledgeDocument,
        KnowledgeDocumentSegment,
        KnowledgeEntrySourceSpan,
        QuestionEvidenceRef,
    )
    from apps.knowledge.segments import excerpt_of
    from apps.knowledge.services import (
        EvidenceService,
        QUOTE_FOUND,
        QUOTE_NOT_FOUND,
        verify_quote,
    )

    params = connection.get_connection_params()
    print(
        "DB", params.get("host"), params.get("port"),
        params.get("dbname") or connection.settings_dict.get("NAME"),
    )

    doc = (
        KnowledgeDocument.objects.filter(
            visibility="ORG", deleted_at__isnull=True,
        ).order_by("id").first()
    )
    check(doc is not None, "存在 ORG 资料用于证据链验证")
    if doc is None:
        return
    # ★ 2026-12-06（方案 51 §S4）：证据的定位单元从「原文块」换成
    #   「知识点段 + 出处区间」。块靠 `seq` 定位，切块参数一改就全错；
    #   段带字符区间，换切分器仍指向同一段原文。
    segs = list(
        KnowledgeDocumentSegment.objects.filter(
            document=doc, revision=doc.current_revision,
        ).order_by("ordinal")[:3]
    )
    check(len(segs) >= 2, f"资料有 >=2 个知识点段（实际 {len(segs)}）")
    if len(segs) < 2:
        return

    try:
        with transaction.atomic():
            # ── P2-A①：ordinal 命中段落，写出处区间 ──
            from apps.knowledge.models import KnowledgeEntry
            from apps.knowledge.services import KnowledgeEntryService

            node = doc.document_nodes.first()
            if node is None:
                from apps.knowledge.models import KnowledgeNode

                node_obj = KnowledgeNode.objects.for_org(doc.org_id).first()
            else:
                node_obj = node.node
            entry = KnowledgeEntryService.create_entry(
                org_id=doc.org_id,
                content="P2验证-齿轮传动的特点",
                node_ids=[node_obj.pk],
                title="P2验证条目",
                source_type="UPLOADED_DOC",
                document_id=doc.pk,
                created_by_id=1,
            )
            s0 = segs[0]
            bound = _bind_entry_source_spans(
                entry=entry,
                document_id=doc.pk,
                current_revision=doc.current_revision,
                section_no=s0.ordinal,
                heading_path=s0.heading_path,
                org_id=doc.org_id,
            )
            check(len(bound) == 1, f"ordinal 命中并写出处区间 {bound}")
            span0 = KnowledgeEntrySourceSpan.objects.filter(
                entry=entry, document=doc,
            ).first()
            check(span0 is not None, "KnowledgeEntrySourceSpan 落库")
            check(
                span0 is not None
                and span0.start == s0.char_start and span0.end == s0.char_end,
                "区间等于段落区间（char_offset 定位）",
            )
            check(
                span0 is not None and span0.verify_state in ("EXACT", "ANCHORED"),
                f"区间校验态合法（{span0.verify_state if span0 else '-'}）",
            )
            # 幂等：同一资料内重复绑定是**替换**，不追加行
            #   ★ 替换会换 pk：下面要重新取一次，别攥着旧对象
            _bind_entry_source_spans(
                entry=entry,
                document_id=doc.pk,
                current_revision=doc.current_revision,
                section_no=s0.ordinal,
                heading_path=s0.heading_path,
                org_id=doc.org_id,
            )
            check(
                KnowledgeEntrySourceSpan.objects.filter(
                    entry=entry, document=doc,
                ).count() == 1,
                "重复绑定幂等（同资料内替换）",
            )
            span0 = KnowledgeEntrySourceSpan.objects.filter(
                entry=entry, document=doc,
            ).first()
            from apps.knowledge.models import KnowledgeEntryVersion

            entry.refresh_from_db()
            v1 = KnowledgeEntryVersion.objects.filter(entry=entry, version_no=entry.current_version_no).first()
            check(
                v1 is not None and len(v1.source_spans or []) == 1
                and v1.source_spans[0].get("span_id") == span0.pk
                and v1.source_spans[0].get("text") == (doc.normalized_text or "")[span0.start:span0.end],
                "新建卡绑定 span 后 v1 出处快照被补全（含 span_id 与原文）",
            )

            # ── P2-A②：heading_path 不符 → 不绑 ──
            s1 = segs[1]
            bound_bad = _bind_entry_source_spans(
                entry=entry,
                document_id=doc.pk,
                current_revision=doc.current_revision,
                section_no=s1.ordinal,
                heading_path="一个绝不可能匹配的标题路径XYZ",
                org_id=doc.org_id,
            )
            check(bound_bad == [], "heading_path 不符 → 不绑（不张冠李戴）")

            # ── P2-A③：真实 commit 链路自动写出处（不是只测 helper）──
            from apps.knowledge.import_service import commit_candidates

            s2 = segs[2] if len(segs) > 2 else segs[1]
            commit_result = commit_candidates(
                org_id=doc.org_id,
                document_id=doc.pk,
                batch_ref="p2-verify-commit-span",
                candidates=[{
                    "title": "P2提交链路验证",
                    "content": "P2验证-提交链路应自动写出处区间",
                    "entry_type": "CONCEPT",
                    "suggested_node_ids": [node_obj.pk],
                    "candidate_seq": 9001,
                    "section_no": s2.ordinal,
                    "heading_path": s2.heading_path,
                }],
                operator_id=1,
            )
            check(
                commit_result["created"] == 1,
                f"commit 成功入库 1 条（实际 {commit_result['created']}）",
            )
            committed_id = (
                commit_result["created_entry_ids"][0]
                if commit_result["created_entry_ids"] else None
            )
            check(
                committed_id is not None
                and KnowledgeEntrySourceSpan.objects.filter(
                    entry_id=committed_id, document=doc,
                ).exists(),
                "commit 链路自动写 KnowledgeEntrySourceSpan（证据池地基）",
            )

            # ── P2-B：add_reference 落 EvidenceRef + verified_at + 幂等 ──
            from apps.knowledge.entry_versions import EntryVersionService

            version = KnowledgeEntryService.snapshot_version(
                entry, change_note="P2 验证", operator_id=None,
            )
            # 造一道最小题目（题目表必填字段按最小集）
            from apps.questionbank.models import Question, QuestionBank

            bank = QuestionBank.objects.for_org(doc.org_id).first()
            check(bank is not None, "存在题库用于引用验证")
            if bank is None:
                raise RuntimeError("__ROLLBACK_P2__")
            question = Question.objects.create(
                org_id=doc.org_id,
                bank=bank,
                stem_text="P2验证题：齿轮传动的特点？",
                type="SINGLE_CHOICE",
                status="DRAFT",
                source_type="AI_GENERATED",
                created_by_id=1,
            )
            quote = excerpt_of(s0.text, 12)
            state = verify_quote(quote, s0.text)
            check(state == QUOTE_FOUND, "真实引文 verify_quote → QUOTE_FOUND")
            fake_state = verify_quote("这段引文教材里绝对不存在XYZ", s0.text)
            check(fake_state == QUOTE_NOT_FOUND, "编造引文 → QUOTE_NOT_FOUND")

            ev = [{
                "span_id": span0.pk,
                "evidence_quote": quote,
                "verify_state": state,
                "verify_method": "p2_verify_quote",
            }]
            ref = EntryVersionService.add_reference(
                org_id=doc.org_id,
                question_id=question.pk,
                entry_version_id=version.pk,
                evidences=ev,
            )
            evidences = QuestionEvidenceRef.objects.filter(
                question_ref_id=ref["id"]
            )
            check(evidences.count() == 1, "QuestionEvidenceRef 落 1 条")
            er = evidences.first()
            check(er.verified_at is not None, "verified_at 非空（P2 修复点）")
            check(er.verify_state == QUOTE_FOUND, "verify_state 落库正确")
            from django.db import IntegrityError
            duplicate_blocked = False
            try:
                with transaction.atomic():
                    QuestionEvidenceRef.objects.create(
                        org_id=doc.org_id, question_ref_id=er.question_ref_id, span=span0, block=None,
                        evidence_quote="重复", verify_state="UNVERIFIED",
                    )
            except IntegrityError:
                duplicate_blocked = True
            check(
                duplicate_blocked and QuestionEvidenceRef.objects.filter(
                    question_ref_id=er.question_ref_id, span=span0).count() == 1,
                "同一 question_ref+span 的重复证据被数据库唯一约束拦住",
            )
            # 证据归属负向：把另一张卡的 span 塞进本题引用必须被拒，且不留下半截 ref/证据。
            from apps.knowledge.models import KnowledgeEntrySourceSpan as _Span
            foreign_span = _Span.objects.exclude(entry_id=entry.pk).select_related("document").first()
            check(foreign_span is not None, "存在其他卡的 span 作为负向样本")
            if foreign_span is not None:
                before_neg = QuestionEvidenceRef.objects.filter(question_ref_id=ref["id"]).count()
                try:
                    EntryVersionService.add_reference(
                        org_id=doc.org_id, question_id=question.pk,
                        entry_version_id=version.pk,
                        evidences=[{"span_id": foreign_span.pk, "evidence_quote": "错卡",
                                    "verify_state": "UNVERIFIED", "verify_method": "neg_test"}],
                    )
                    check(False, "外卡 span 写入应被拒")
                except Exception as exc:  # noqa: BLE001
                    check("不属于被引用的知识卡" in str(exc), f"外卡 span 被归属校验拒绝（{type(exc).__name__}）")
                check(
                    QuestionEvidenceRef.objects.filter(question_ref_id=ref["id"]).count() == before_neg,
                    "外卡证据被拒后没有新增证据行",
                )

            # 幂等：同参重复 add_reference 不追加 evidence
            EntryVersionService.add_reference(
                org_id=doc.org_id,
                question_id=question.pk,
                entry_version_id=version.pk,
                evidences=ev,
            )
            check(
                QuestionEvidenceRef.objects.filter(
                    question_ref_id=ref["id"]
                ).count() == 1,
                "重复 add_reference → evidence 幂等不追加",
            )
            # ★ 检查修复补充断言：重复登记不得把 is_current 从 True 翻成 False。
            from apps.knowledge.models import QuestionEntryRef

            cur = QuestionEntryRef.objects.filter(pk=ref["id"]).first()
            check(
                cur is not None and cur.is_current is True,
                "重复 add_reference 后 is_current 仍为 True（R56 幂等）",
            )
            # ── P2-D0：题目依据读取与 P1 源区间（含 span-only / 旧 block / 双定位 / 空定位）──
            from apps.knowledge.library_service import question_evidences
            from apps.knowledge.models import KnowledgeSourceBlock

            read_span = question_evidences(org_id=doc.org_id, question=question)
            span_rows = [x for x in read_span["items"] if x.get("locator_type") == "span"]
            expected_span_text = (doc.normalized_text or "")[span0.start:span0.end]
            check(len(span_rows) == 1, f"span-only 证据可读且不 500（{len(span_rows)}条）")
            check(
                len(span_rows) == 1
                and span_rows[0].get("span_id") == span0.pk
                and span_rows[0].get("text") == expected_span_text
                and span_rows[0].get("document_id") == doc.pk
                and span_rows[0].get("start") == span0.start
                and span_rows[0].get("end") == span0.end,
                "span 证据按 normalized_text[开始:结束] 返回原文与定位",
            )

            old_block = KnowledgeSourceBlock._base_manager.filter(
                org_id=doc.org_id, deleted_at__isnull=True,
            ).order_by("id").first()
            block_only = KnowledgeSourceBlock._base_manager.filter(
                org_id=doc.org_id, deleted_at__isnull=True,
            ).exclude(pk=old_block.pk if old_block else -1).order_by("id").first()
            check(old_block is not None, "存在旧块用于 block-only 兼容")
            from apps.ai.generation import _citation_evidences_for_entry

            generated_ev = _citation_evidences_for_entry(
                entry.pk, span0.quote,
                span_map={entry.pk: [{"span_id": span0.pk, "quote": span0.quote}]},
                block_map={entry.pk: [{"block_id": old_block.pk, "text": old_block.text}]} if old_block else {},
            )
            check(
                len(generated_ev) == 1
                and generated_ev[0].get("span_id") == span0.pk
                and "block_id" not in generated_ev[0]
                and generated_ev[0].get("verify_state") == "QUOTE_FOUND"
                and generated_ev[0].get("verify_method") == "quote_in_span",
                "生成回写优先产出 span-only 证据（有 span 不写 block）",
            )
            extra = {}
            if old_block is not None:
                # 同一 (question_ref, span) 由数据库唯一约束保护，不能再造第二条；
                # 把已存在的 span 证据同时补上旧块，构造 both 场景。
                er.block = old_block
                er.save(update_fields=["block"])
                extra["both"] = er
            if block_only is not None:
                extra["block"] = QuestionEvidenceRef.objects.create(
                    org_id=doc.org_id, question_ref=cur, block=block_only, span=None,
                    evidence_quote="旧块兼容引文", verify_state="QUOTE_FOUND",
                )
            extra["missing"] = QuestionEvidenceRef.objects.create(
                org_id=doc.org_id, question_ref=cur, block=None, span=None,
                evidence_quote="定位缺失但仍保留引文", verify_state="UNVERIFIED",
            )
            read_all = question_evidences(org_id=doc.org_id, question=question)
            by_eid = {x["evidence_id"]: x for x in read_all["items"]}
            check(len(read_all["items"]) >= 3, "多类证据一次返回不相互覆盖")
            if block_only is not None:
                b = by_eid.get(extra["block"].pk, {})
                check(
                    b.get("locator_type") == "block"
                    and b.get("block_id") == block_only.pk
                    and b.get("text") == block_only.text,
                    "block-only 证据仍返回旧块原文（存量兼容）",
                )
            if old_block is not None:
                both = by_eid.get(extra["both"].pk, {})
                check(
                    both.get("locator_type") == "span"
                    and both.get("span_id") == span0.pk
                    and both.get("text") == expected_span_text,
                    "span+block 同时存在时优先返回 span",
                )
            miss = by_eid.get(extra["missing"].pk, {})
            check(
                miss.get("locator_type") == "missing"
                and miss.get("evidence_quote") == "定位缺失但仍保留引文",
                "无定位证据返回 missing + 引文，不崩不丢",
            )

            # ★ P1：这张测试卡同时有 span 与旧 BlockRef 时，collect 必须先给 span。
            #   原实现块优先且按已有块 entry 排除 span，1826 张双有卡仍只看旧块。
            if old_block is not None:
                from apps.knowledge.models import KnowledgeEntryBlockRef

                KnowledgeEntryBlockRef.objects.get_or_create(
                    entry=entry, block=old_block,
                    defaults={"org_id": doc.org_id, "weight": 1, "seq": 1},
                )
            # ── P2-C：collect 从 span 优先取证据，旧块仅兜底 ──
            ctx = _Ctx()
            ctx.org_id = doc.org_id
            ctx.user = None
            ctx.can_read = True
            collected = EvidenceService.collect(ctx, [node_obj.pk])
            check(
                any(c["entry_id"] == entry.pk for c in collected),
                "collect 取到该卡的证据（块或出处区间）",
            )
            mine_collected = [c for c in collected if c["entry_id"] == entry.pk]
            check(
                bool(mine_collected)
                and any(c.get("span_id") == span0.pk and not c.get("block_id") for c in mine_collected),
                "collect 在同时有 span+BlockRef 时优先给 span（旧块不再遮蔽）",
            )

            # ── P2-D：trace 读 block.text ──
            traced = EvidenceService.trace(ctx, ref["id"])
            check(
                any(t["evidence_quote"] and t["block_text"] for t in traced),
                "trace 读到历史引文的原文片段",
            )
            traced_by_eid = {t["evidence_id"]: t for t in traced}
            both_trace = traced_by_eid.get(extra["both"].pk, {})
            check(
                both_trace.get("locator_type") == "span"
                and both_trace.get("span_id") == span0.pk
                and both_trace.get("block_text") == expected_span_text
                and both_trace.get("span_text") == expected_span_text,
                "trace 对同时有 block+span 的证据也优先返回 span 原文",
            )
            miss_trace = traced_by_eid.get(extra["missing"].pk, {})
            check(
                miss_trace.get("locator_type") == "missing"
                and miss_trace.get("block_text") == ""
                and miss_trace.get("evidence_quote") == "定位缺失但仍保留引文",
                "trace 对无定位证据保留引文返回 missing",
            )

            # ── P2-C：answer_unsupported 判据（编造引文 → UNSUPPORTED）──
            from apps.ai.generation import (
                CITATION_UNSUPPORTED,
                _verify_quote_p2,
            )

            block_map = {entry.pk: [{"block_id": None, "text": s0.text}]}
            st_unsup, _, _, method_unsup = _verify_quote_p2(
                "这段引文教材里绝对不存在XYZ", [entry.pk], block_map, {})
            check(
                st_unsup == CITATION_UNSUPPORTED,
                "编造引文 → CITATION_UNSUPPORTED（answer_unsupported 判据）",
            )
            st_sup, _, hit_blk, method_sup = _verify_quote_p2(
                quote, [entry.pk], block_map, {})
            check(
                st_sup == "SUPPORTED"
                and method_sup == "quote_in_source_block",
                "真实引文 → SUPPORTED（存量块校验路径仍可用）",
            )
            # ★ 第3轮检查修复：有块条目引文只在 AI 改写正文里、不在原文块时，
            #   不得靠 entry_text_fallback 蒙混过关（否则 R65/answer_unsupported 失效）。
            ai_only_text = "AI改写后的转述：" + "这段引文教材里绝对不存在XYZ"
            st_fb, _, _, method_fb = _verify_quote_p2(
                "这段引文教材里绝对不存在XYZ", [entry.pk], block_map,
                {entry.pk: ai_only_text},
            )
            check(
                st_fb == CITATION_UNSUPPORTED and method_fb == "quote_not_found",
                "有块条目引文不在原文块 → UNSUPPORTED（正文回退被堵住）",
            )
            # 存量无块条目仍可回退正文，避免老题被误判为编造。
            st_old, _, _, method_old = _verify_quote_p2(
                "这段引文教材里绝对不存在XYZ", [999999], {},
                {999999: ai_only_text},
            )
            check(
                st_old == "SUPPORTED" and method_old == "entry_text_fallback",
                "无块存量条目仍回退正文（老题不误判）",
            )

            # ── P2-D：解析链路 _kb_entries 返回 (条目, 块图) 二元组 ──
            from apps.questionbank.explain_service import _kb_entries

            kb_result = _kb_entries(org_id=doc.org_id, node_ids=[node_obj.pk])
            check(
                isinstance(kb_result, tuple) and len(kb_result) == 2,
                "解析 _kb_entries 返回 (条目, 块图) 二元组",
            )
            kb_entries, kb_block_map = kb_result
            check(
                all(set(e) >= {"entry_id", "title", "content_text"}
                    for e in kb_entries),
                "解析条目保留旧三键（不破坏既有断言）",
            )
            # ★ 2026-12-04：提示词要求「引用教材原文块」的前提是模型看得到
            #   原文块。注入缺失时引文只能来自 AI 改写正文 → 必被判 UNSUPPORTED。
            check(
                all("source_quotes" in e for e in kb_entries),
                "解析条目注入 source_quotes（模型可见教材原文）",
            )
            mapped = kb_block_map.get(entry.pk, [])
            check(
                old_block is not None
                and any(x.get("span_id") == span0.pk for x in mapped)
                and not any(x.get("block_id") == old_block.pk for x in mapped),
                "解析注入图也 span 优先，旧块不遮蔽",
            )
            from apps.ai.generation import _kb_payload

            gen_kb = _kb_payload(doc.org_id, [entry.pk])
            check(
                bool(gen_kb) and "source_quotes" in gen_kb[0],
                "生题条目注入 source_quotes（引文可按出处复核）",
            )
            # ── P1/P2：出处锁版本——替换 live span 后，旧证据仍读写入当时的快照 ──
            from apps.knowledge.spans import set_spans

            er.refresh_from_db()
            snap0 = er.locator_snapshot or {}
            check(
                snap0.get("locator_type") == "span"
                and snap0.get("text") == expected_span_text,
                "证据写入时冻结 locator_snapshot（span 原文）",
            )
            new_quote = excerpt_of(s1.text)
            before_set_version = entry.current_version_no
            set_spans(entry, [{
                "document_id": doc.pk, "start": s1.char_start, "end": s1.char_end,
                "heading_path": s1.heading_path, "quote": new_quote, "primary": True,
            }], user_id=1)
            entry.refresh_from_db()
            vnew = KnowledgeEntryVersion.objects.filter(
                entry=entry, version_no=entry.current_version_no).first()
            check(
                entry.current_version_no == before_set_version + 1 and vnew is not None,
                f"set_spans 改出处会升版本（v{before_set_version}→v{entry.current_version_no}）",
            )
            check(
                vnew is not None and len(vnew.source_spans or []) == 1
                and vnew.source_spans[0].get("start") == s1.char_start
                and vnew.source_spans[0].get("text") == (doc.normalized_text or "")[s1.char_start:s1.char_end],
                "set_spans 升版快照冻结新出处原文",
            )
            er.refresh_from_db()
            check(er.span_id is None, "替换出处后旧 span 被删，旧证据 FK 置 NULL（真实风险）")
            after_replace = question_evidences(org_id=doc.org_id, question=question)
            old_item = next((x for x in after_replace["items"] if x["evidence_id"] == er.pk), {})
            check(
                old_item.get("locator_type") == "span"
                and old_item.get("text") == expected_span_text
                and old_item.get("span_id") == span0.pk
                and old_item.get("start") == span0.start
                and old_item.get("end") == span0.end,
                "替换 live span 后依据区仍读旧快照原文与区间",
            )
            old_trace = next((x for x in EvidenceService.trace(ctx, ref["id"]) if x["evidence_id"] == er.pk), {})
            check(
                old_trace.get("locator_type") == "span"
                and old_trace.get("block_text") == expected_span_text
                and old_trace.get("from_snapshot") is True,
                "替换 live span 后 trace 仍读旧快照原文",
            )

            # ── 第3轮检查：软删资料后 DERIVED 卡可见性必须重算 ──
            #   构造：把 entry（DERIVED）绑的块所属资料临时切 PERSONAL，
            #   再软删资料 → 卡应回到 ORG（软删块不再计入可见性）。
            from apps.knowledge.library_service import KnowledgeLibraryService

            entry.refresh_from_db()
            before_vis = entry.visibility
            KnowledgeLibraryService.set_visibility(
                org_id=doc.org_id, document_id=doc.pk, visibility="PERSONAL",
            )
            entry.refresh_from_db()
            check(
                entry.visibility == "PERSONAL",
                "来源块切 PERSONAL → DERIVED 卡同步 PERSONAL",
            )
            KnowledgeLibraryService.soft_delete_document(
                org_id=doc.org_id, document_id=doc.pk,
            )
            entry.refresh_from_db()
            check(
                entry.visibility == "ORG",
                "软删资料后 DERIVED 卡重算回 ORG（软删块不计入可见性）",
            )
            check(
                before_vis in ("ORG", "PERSONAL"),
                "重算前后可见性值合法",
            )

            # ★★ 显式标记回滚（放在所有查询之后——Django 的 rollback-only
            #   事务不允许再执行查询）。与末尾的 RuntimeError 双保险：
            #   atomic 退出时无条件回滚，活库零污染、可重复跑。
            #   同时满足 verify_api_contracts 的"建数脚本必须有清理保证"判据。
            transaction.set_rollback(True)
            raise RuntimeError("__ROLLBACK_P2__")
    except RuntimeError as exc:
        if "__ROLLBACK_P2__" not in str(exc):
            raise
        print("  [rollback] P2 验证数据已回滚，活库零污染")

    print(f"\nP2: PASS {PASS} / FAIL {FAIL}")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
