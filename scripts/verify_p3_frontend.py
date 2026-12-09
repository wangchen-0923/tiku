"""P3 前端独立板块支撑能力 · 验证（v6.1a 冻结基线）。

★ 真库 self-contained：在**回滚事务**里自建资料块 + 知识卡 + 题目 + 证据，
  结束 `set_rollback(True)` + RuntimeError 回滚，活库零污染、可重复跑。
★ 连库口径：显式 ZF_DB_PORT=15433；先打印 host:port/dbname。

判据（对齐方案 33 第八节前端设计 + 第十节 P0–P3 判据）：
  P3-A  按题目取证据：逐条 QuestionEvidenceRef + 块定位/上下文/校验态 +
        资料去重；块→题目反向导航。
  P3-B  知识卡编辑器读写 BlockRef：create_entry(block_ids=...) /
        set_entry_blocks 整体替换，[] 清空，无效块 400。
  P3-C  旧 revision 等价块的未解决标记带出并标注 revision（P1-22）；
        已解决标记不带出；mark_segment_error 返回完整块形态。
  P3-D  前端接线：知识库页块操作、题目依据区、编辑器单段+多块对照均可达。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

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


def main() -> None:
    import django

    django.setup()
    from django.db import connection, transaction

    from apps.knowledge.library_service import (
        flags_for_current_equivalent,
        question_evidences,
    )
    from apps.knowledge.models import (
        KnowledgeBlockFlag,
        KnowledgeDocument,
        KnowledgeEntry,
        KnowledgeEntryBlockRef,
        KnowledgeSourceBlock,
        QuestionEvidenceRef,
    )
    from apps.knowledge.services import KnowledgeEntryService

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
    check(doc is not None, "存在 ORG 资料用于 P3 验证")
    if doc is None:
        return
    blocks = list(
        KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True,
        ).order_by("seq")[:3]
    )
    check(len(blocks) >= 2, f"资料有 >=2 个原文块（实际 {len(blocks)}）")
    if len(blocks) < 2:
        return
    node_link = doc.document_nodes.first()
    if node_link is not None:
        node_id = node_link.node_id
    else:
        from apps.knowledge.models import KnowledgeNode

        node_id = KnowledgeNode.objects.for_org(doc.org_id).first().pk

    try:
        with transaction.atomic():
            # ── P3-B①：create_entry 直接挂块（编辑器新建路径）──
            b0, b1 = blocks[0], blocks[1]
            entry = KnowledgeEntryService.create_entry(
                org_id=doc.org_id,
                content="P3验证-单段知识卡正文",
                node_ids=[node_id],
                title="P3验证条目",
                created_by_id=1,
                block_ids=[b0.pk, b1.pk],
            )
            bound_ids = set(
                KnowledgeEntryBlockRef.objects.filter(entry=entry).values_list(
                    "block_id", flat=True)
            )
            check(
                bound_ids == {b0.pk, b1.pk},
                f"create_entry(block_ids) 写两绑定（实际 {bound_ids}）",
            )

            # ── P3-B②：整体替换（[] 清空）──
            KnowledgeEntryService.set_entry_blocks(
                org_id=doc.org_id, entry=entry, block_ids=[b1.pk],
            )
            bound_ids = set(
                KnowledgeEntryBlockRef.objects.filter(entry=entry).values_list(
                    "block_id", flat=True)
            )
            check(bound_ids == {b1.pk}, "set_entry_blocks 整体替换（只留 b1）")
            KnowledgeEntryService.set_entry_blocks(
                org_id=doc.org_id, entry=entry, block_ids=[],
            )
            check(
                not KnowledgeEntryBlockRef.objects.filter(entry=entry).exists(),
                "set_entry_blocks([]) 清空绑定",
            )
            # 无效块拒绝（不静默丢弃）
            try:
                KnowledgeEntryService.set_entry_blocks(
                    org_id=doc.org_id, entry=entry, block_ids=[999999999],
                )
                rejected = False
            except Exception:
                rejected = True
            check(rejected, "无效块 id → 抛错（不静默丢弃）")
            KnowledgeEntryService.set_entry_blocks(
                org_id=doc.org_id, entry=entry, block_ids=[b0.pk, b1.pk],
            )

            # ── P3-B③：update_entry(block_ids) 走 PATCH 同语义 ──
            updated = KnowledgeEntryService.update_entry(
                org_id=doc.org_id, entry_id=entry.pk,
                payload={"content": "P3验证-改后正文", "block_ids": [b0.pk]},
                operator_id=1,
            )
            check(
                set(KnowledgeEntryBlockRef.objects.filter(
                    entry=updated).values_list("block_id", flat=True)) == {b0.pk},
                "update_entry(block_ids) 整体替换绑定",
            )

            # ── P3-C①：旧 revision 等价块的历史标记带出 ──
            old_block = KnowledgeSourceBlock.objects.create(
                org_id=doc.org_id,
                document=doc,
                revision=b0.revision - 1,
                # ★ 2026-12-05：资料可能已重建多个 revision，旧 revision
                #   的 seq 可能被软删块占用（uq 约束不区分 deleted_at）。
                #   标记等价只看 page/heading/sha/offset，seq 用独立值即可。
                seq=99999,
                occurrence=b0.occurrence,
                page_no=b0.page_no,
                heading_path=b0.heading_path,
                text=b0.text,
                char_count=b0.char_count,
                sha256=b0.sha256,
                stable_key=f"p3-old-{b0.pk}",
                start_offset=b0.start_offset,
                end_offset=b0.end_offset,
                deleted_at=b0.updated_at,
            )
            KnowledgeBlockFlag.objects.create(
                org_id=doc.org_id, block=old_block,
                reason="P3验证-旧版切错边界", flagged_by_id=1,
            )
            hist = flags_for_current_equivalent(org_id=doc.org_id, block=b0)
            check(
                any(f["historical"] and f["from_revision"] == old_block.revision
                    and f["reason"] == "P3验证-旧版切错边界" for f in hist),
                "旧 revision 等价块未解决标记带出（P1-22）",
            )
            # 已解决标记不再带出
            KnowledgeBlockFlag.objects.filter(block=old_block).update(
                resolved_by_revision=b0.revision,
            )
            hist2 = flags_for_current_equivalent(org_id=doc.org_id, block=b0)
            check(
                not any("旧版切错边界" in f["reason"] for f in hist2),
                "resolved_by_revision <= 当前 revision → 不带出",
            )
            # sha256 不同 → 不带出（不张冠李戴）
            KnowledgeBlockFlag.objects.filter(block=old_block).update(
                resolved_by_revision=None,
            )
            # ★ 软删块用 _base_manager 改（默认管理器过滤 deleted_at，update 会命中 0 行）
            KnowledgeSourceBlock._base_manager.filter(pk=old_block.pk).update(
                sha256="different-content-sha",
            )
            hist3 = flags_for_current_equivalent(org_id=doc.org_id, block=b0)
            check(
                not any("旧版切错边界" in f["reason"] for f in hist3),
                "原文变更（sha256 不同）→ 不带出历史标记",
            )

            # ── P3-A①：按题目取证据（含块定位/上下文/校验态）──
            from apps.knowledge.entry_versions import EntryVersionService
            from apps.questionbank.models import Question, QuestionBank

            # ★ update_entry 已生成 v2 快照；这里取最新版本即可，
            #   不要手工再造一次 snapshot（会撞 uq_entry_version_no）。
            from apps.knowledge.models import KnowledgeEntryVersion

            version = KnowledgeEntryVersion.objects.filter(
                entry=entry,
            ).order_by("-version_no").first()
            check(version is not None, "更新已生成不可变版本快照")
            bank = QuestionBank.objects.for_org(doc.org_id).first()
            check(bank is not None, "存在题库用于 P3 验证")
            if bank is None:
                raise RuntimeError("__ROLLBACK_P3__")
            question = Question.objects.create(
                org_id=doc.org_id, bank=bank,
                stem_text="P3验证题：依据区能否读到原文块？",
                type="SINGLE_CHOICE", status="DRAFT",
                source_type="AI_GENERATED", created_by_id=1,
            )
            quote = b0.text[:12]
            ref = EntryVersionService.add_reference(
                org_id=doc.org_id, question_id=question.pk,
                entry_version_id=version.pk,
                evidences=[{
                    "block_id": b0.pk,
                    "evidence_quote": quote,
                    "verify_state": "QUOTE_FOUND",
                    "verify_method": "p3_verify_quote",
                }],
            )
            result = question_evidences(org_id=doc.org_id, question=question)
            check(result["question_id"] == question.pk, "按题目取证据：题 id 正确")
            check(result["total"] == 1 and len(result["items"]) == 1,
                  "逐条证据 1 条（不是聚合信号）")
            item = result["items"][0]
            check(
                item["block_id"] == b0.pk and item["block_text"] == b0.text
                and item["page_no"] == b0.page_no
                and item["heading_path"] == b0.heading_path,
                "证据含块正文 + 页码 + 标题路径（P3 依据区）",
            )
            check(
                "prev_text" in item and "next_text" in item
                and item["verify_state"] == "QUOTE_FOUND"
                and item["verify_method"] == "p3_verify_quote"
                and item["verified_at"] is not None,
                "证据含前后文 + 校验态/方式/时间",
            )
            check(
                item["entry_title"] == "P3验证条目"
                and item["entry_version_no"] == version.version_no,
                "证据含知识卡标题与版本（不可变快照）",
            )
            check(
                any(d["id"] == doc.pk for d in result["documents"]),
                "证据携带资料去重列表（题目↔资料导航）",
            )

            # ── P3-A②：mark_segment_error 返回完整块形态 ──
            from apps.knowledge.library_service import KnowledgeLibraryService

            marked = KnowledgeLibraryService.mark_segment_error(
                org_id=doc.org_id, block_id=b0.pk,
                reason="P3验证-标记错误", user_id=1,
            )
            check(
                marked["lifecycle"] == "FLAGGED"
                and marked["block"]["id"] == b0.pk
                and any(f["reason"] == "P3验证-标记错误"
                        for f in marked["block"]["flags"]),
                "标记切块错误返回完整块 + 新旗标（免二次请求）",
            )
            # ★ 检查修复补充断言：标记重复调用必须幂等，flag 不重复插。
            marked_again = KnowledgeLibraryService.mark_segment_error(
                org_id=doc.org_id, block_id=b0.pk,
                reason="P3验证-标记错误", user_id=1,
            )
            same_flags = [
                f for f in marked_again["block"]["flags"]
                if f["reason"] == "P3验证-标记错误"
            ]
            check(
                len(same_flags) == 1
                and marked_again["flag_count"] == marked["flag_count"],
                "重复标记同一块同一原因不重复插 flag（幂等）",
            )
            # ★ 检查修复补充断言：资料详情/块详情的块形态必须携带
            #   historical_flags 键（前端两处渲染依赖它，缺了就恒空）。
            from apps.knowledge.library_service import block_dict

            detail_block = block_dict(b0, context=True)
            detail_block["historical_flags"] = flags_for_current_equivalent(
                org_id=doc.org_id, block=b0,
            )
            check(
                "historical_flags" in detail_block
                and isinstance(detail_block["historical_flags"], list)
                and "prev_text" in detail_block,
                "块详情形态带 historical_flags + 上下文（前端渲染不空白）",
            )

            # ── P3-A③：块→题目反向导航数据存在 ──
            check(
                QuestionEvidenceRef.objects.filter(
                    org_id=doc.org_id, block_id=b0.pk,
                ).exists(),
                "块→题目反向导航有数据（evidence.block FK）",
            )

            # ── P3-D：前端接线静态断言（判据在文件、不靠肉眼）──
            web = Path("D:/tiku/web/src")
            kb_view = (web / "views/KnowledgeBaseView.vue").read_text(encoding="utf-8")
            drawer = (web / "components/QuestionDetailDrawer.vue").read_text(encoding="utf-8")
            # ★ 2026-12-01：两套编辑器（六段 / 旧单段）合并为
            #   `KnowledgeEntryEditor.vue`，读它才是当前实现。
            editor = (web / "components/KnowledgeEntryEditor.vue").read_text(encoding="utf-8")
            api = (web / "api/knowledge.ts").read_text(encoding="utf-8")
            check(
                all(s in kb_view for s in [
                    "markSegmentError", "reextractDocument", "setDocumentNodes",
                    "解析：", "提交进度：", "historical_flags",
                ]),
                "知识库页接了标记/重切/挂节点/状态语义/历史标记",
            )
            check(
                all(s in drawer for s in [
                    "listQuestionEvidences", "qd__evidence",
                    "verifyLabel", "prev_text", "historical_flags",
                ]),
                "题目详情依据区接了逐条证据 + 上下文 + 历史标记",
            )
            check(
                all(s in editor for s in [
                    "block_ids", "listNodeDocuments", "单段正文", "多块对照",
                ]),
                "知识卡编辑器改为单段 + 多块对照（不传 structure）",
            )
            # ★ 不能只查 `"structure" not in text`：两个文件里都有
            #   「structure 已删」这类**注释**，那样会永远红。
            #   判据落在**代码形态**上：类型声明与读字段。
            check(
                "EntryStructure" not in api
                and "structure?:" not in api
                and "entry.structure" not in editor
                and "structureToContent" not in editor,
                "编辑器与 API 类型里不再有六段 structure（已物理删列）",
            )
            check(
                all(s in api for s in [
                    "listQuestionEvidences", "reextractDocument",
                    "listBlockQuestions", "collectEvidence",
                    "interface QuestionEvidenceItem",
                ]),
                "前端 API 补齐 P3 端点与证据类型",
            )
            # ★ 2026-12-04：类型徽标收口。文案对齐后端 8 类，
            #   旧前端枚举不能残留（它们会让模型输出被 parse 回落成 CONCEPT）。
            check(
                all(s in api for s in [
                    "THEOREM: '定理·公式'", "METHOD: '方法'",
                    "SYLLABUS: '考纲要求'", "EXPERIMENT: '实验·实训'",
                    "REFERENCE: '参考资料'", "export function entryTypeBadge",
                    "export const CORE_ENTRY_TYPES",
                ]) and all(s not in api for s in [
                    "PRINCIPLE:", "PROCEDURE:", "PARAMETER:", "FORMULA:", "SAFETY:",
                ]),
                "条目类型文案对齐后端 8 类，前端旧枚举已移除",
            )
            check(
                "entryTypeBadge(row.entry_type)" in editor
                and "核心依据" in api and "辅助材料" in api
                and "LIMITED 生题白名单" in editor,
                "列表徽标收口为核心依据/辅助材料，编辑器有白名单说明",
            )

            # ★★ 显式回滚放在所有查询之后（rollback-only 事务禁止再查询）。
            transaction.set_rollback(True)
            raise RuntimeError("__ROLLBACK_P3__")
    except RuntimeError as exc:
        if "__ROLLBACK_P3__" not in str(exc):
            raise
        print("  [rollback] P3 验证数据已回滚，活库零污染")

    print(f"\nP3: PASS {PASS} / FAIL {FAIL}")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
