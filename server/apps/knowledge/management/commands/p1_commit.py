"""P-1 垂直切片验收命令（v6.1a 冻结基线）。

★ 用途：在**不建 HTTP 端点、不调真实 AI** 的前提下，端到端验证独立知识库
  核心假设是否已贯通。六条判据 P1-①~⑥ 中，①②③④⑤ 由此命令驱动，
  ⑥（并发）由独立回归脚本驱动。

★ 每条子命令都可重复跑（幂等）：
  - `--verify-*` 只断言、不写业务数据；
  - `--mock-question` 用 fixture 直接写两类 ref（不调 generate_question）；
  - 主流程按 (document, batch_ref, candidate_seq) 幂等 upsert。

用法示例::

    python manage.py p1_commit --document-id 1 --candidates-json D:/tiku/tmp/p1_candidates.json
    python manage.py p1_commit --verify-reextract --document-id 1
    python manage.py p1_commit --verify-trace --question-ref-id 1 --node-ids 12,13
    python manage.py p1_commit --mock-question --document-id 1 --fixture D:/tiku/tmp/p1_mock_question.json
    python manage.py p1_commit --verify-quote

★ 环境：ZF_DB_PORT=15433 必须显式给；连库先打印 host:port/name。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from apps.knowledge.models import (
    KnowledgeDocument,
    KnowledgeEntry,
    KnowledgeSourceBlock,
    QuestionEntryRef,
    QuestionEvidenceRef,
)
from apps.knowledge.services import (
    EvidenceService,
    QUOTE_FOUND,
    QUOTE_NOT_FOUND,
    find_equivalent_block,
    verify_quote,
)


class Command(BaseCommand):
    help = "P-1 垂直切片验收：候选入库幂等 / 引文校验 / 等价块 / trace 分路 / fixture 出题"

    def add_arguments(self, parser):
        parser.add_argument("--document-id", type=int, default=None)
        parser.add_argument("--candidates-json", type=str, default=None)
        parser.add_argument("--batch-ref", type=str, default="p1-batch")
        parser.add_argument("--org-id", type=int, default=1)
        parser.add_argument("--operator-id", type=int, default=None)
        parser.add_argument("--fixture", type=str, default=None)
        parser.add_argument("--question-ref-id", type=int, default=None)
        parser.add_argument("--node-ids", type=str, default="")
        parser.add_argument("--verify-reextract", action="store_true")
        parser.add_argument("--verify-trace", action="store_true")
        parser.add_argument("--verify-quote", action="store_true")
        parser.add_argument("--mock-question", action="store_true")

    def handle(self, *args: Any, **opts: Any) -> None:
        self._print_db()
        did = opts["document_id"]
        if opts["verify_quote"]:
            self._verify_quote()
            return
        if opts["verify_reextract"]:
            self._verify_reextract(did)
            return
        if opts["verify_trace"]:
            self._verify_trace(
                opts["question_ref_id"],
                [int(x) for x in opts["node_ids"].split(",") if x.strip().isdigit()],
            )
            return
        if opts["mock_question"]:
            self._mock_question(did, opts["fixture"], opts["org_id"])
            return
        # 主流程：候选幂等入库（P1-⑤）
        if not did or not opts["candidates_json"]:
            raise CommandError("主流程需要 --document-id 与 --candidates-json")
        self._commit(did, opts)

    # ── 连库口径：先打印 host:port/name（项目铁律）──
    def _print_db(self) -> None:
        params = connection.get_connection_params()
        # psycopg 的连接参数键是 `dbname`，不是 `database`——写错会打印 None，
        # 让人误以为连错库（项目铁律：连库先打印 host:port/name）。
        dbname = params.get("dbname") or connection.settings_dict.get("NAME")
        self.stdout.write(
            f"[p1_commit] DB {params.get('host')}:{params.get('port')}/{dbname}"
        )

    # ── P1-④：引文校验纯函数（不经过 AI）──
    def _verify_quote(self) -> None:
        hit = verify_quote("σ=F/A", "根据公式 σ＝F／A 计算应力")
        miss = verify_quote("这是一句 AI 编造的话", "根据公式 σ=F/A 计算应力")
        empty = verify_quote("", "任意文本")
        assert hit == QUOTE_FOUND, f"命中引文应 QUOTE_FOUND，实际 {hit}"
        assert miss == QUOTE_NOT_FOUND, f"编造引文应 QUOTE_NOT_FOUND，实际 {miss}"
        assert empty == "UNVERIFIED", f"空引文应 UNVERIFIED，实际 {empty}"
        self.stdout.write(self.style.SUCCESS("[P1-④] verify_quote 三条断言全绿"))

    # ── P1-⑤：候选三元组幂等 upsert ──
    def _commit(self, document_id: int, opts: Any) -> None:
        from apps.knowledge.import_service import commit_candidates

        path = Path(opts["candidates_json"])
        if not path.exists():
            raise CommandError(f"候选 JSON 不存在：{path}")
        candidates = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(candidates, dict):
            candidates = candidates.get("candidates", [])

        before = KnowledgeEntry.objects.count()
        result = commit_candidates(
            org_id=opts["org_id"],
            candidates=candidates,
            batch_ref=opts["batch_ref"],
            operator_id=opts["operator_id"],
            document_id=document_id,
        )
        after = KnowledgeEntry.objects.count()
        self.stdout.write(
            f"[p1_commit] requested={result['requested']} created={result['created']} "
            f"skipped={result['skipped']} failed={result['failed']} "
            f"entry_count {before}→{after}"
        )
        if result["failed"]:
            self.stdout.write(self.style.WARNING(f"失败项：{result['failed_items']}"))
        self.stdout.write(self.style.SUCCESS("[P1-⑤] commit 完成（三元组幂等 + upsert）"))

    # ── P1-②：整份重建后定位等价块（只验成功分支）──
    def _verify_reextract(self, document_id: int | None) -> None:
        if not document_id:
            raise CommandError("--verify-reextract 需要 --document-id")
        doc = KnowledgeDocument.objects.filter(pk=document_id).first()
        if doc is None:
            raise CommandError(f"资料不存在：{document_id}")
        block = (
            KnowledgeSourceBlock.objects.filter(document=doc, revision=doc.current_revision)
            .order_by("seq").first()
        )
        if block is None:
            raise CommandError(f"资料 {document_id} 当前 revision 无原文块")
        found = find_equivalent_block(
            document_id,
            page_no=block.page_no,
            heading_path=block.heading_path,
            sha256=block.sha256,
            start_offset=block.start_offset,
        )
        assert found is not None, "等价块定位失败（同一块应能定位到自己）"
        assert found.pk == block.pk, f"定位到的块不是原块：{found.pk} != {block.pk}"
        self.stdout.write(
            self.style.SUCCESS(f"[P1-②] 等价块定位成功 block_id={found.pk}")
        )

    # ── P1-③：删资料后 trace 可读、collect 不含被删块 ──
    def _verify_trace(self, question_ref_id: int | None, node_ids: list[int]) -> None:
        if not question_ref_id:
            raise CommandError("--verify-trace 需要 --question-ref-id")
        ref = QuestionEntryRef.objects.filter(pk=question_ref_id).first()
        if ref is None:
            raise CommandError(f"题目引用不存在：{question_ref_id}")

        class _Ctx:  # P-1 简化 ctx（P1 接完整权限）
            user = None
            can_read = True

        ctx = _Ctx()
        # ★ 在**回滚事务**内真正软删资料，验 trace/collect 的分路语义，
        #   结束抛异常回滚——活库不留痕（P-1 判据必须可重复跑）。
        try:
            with transaction.atomic():
                traced_before = EvidenceService.trace(ctx, question_ref_id)
                assert traced_before, "trace 前置：应先有历史引文"
                block_ids = {t["block_id"] for t in traced_before}
                doc_ids = set(
                    KnowledgeSourceBlock.objects.filter(pk__in=block_ids)
                    .values_list("document_id", flat=True)
                )
                # ★ 前置：collect 走 KnowledgeEntryBlockRef（知识卡↔块 M2M），
                #   而 P-1 的 commit 尚未写 BlockRef（那是 P1 阶段）。这里按
                #   fixture 的 entry_version 找到 entry，为判据补建 BlockRef 与
                #   知识点关联（在回滚事务内，不留痕）。
                from apps.knowledge.models import (
                    KnowledgeEntryBlockRef,
                    KnowledgeEntryNode,
                    KnowledgeEntryVersion,
                )

                version = KnowledgeEntryVersion.objects.filter(pk=1).first()
                if version is not None:
                    entry = version.entry
                    for nid in node_ids:
                        KnowledgeEntryNode.objects.get_or_create(
                            entry=entry, node_id=nid,
                            defaults={"org_id": entry.org_id, "source": "TEACHER"},
                        )
                    for bid in block_ids:
                        KnowledgeEntryBlockRef.objects.get_or_create(
                            entry=entry, block_id=bid,
                            defaults={"org_id": entry.org_id, "seq": bid},
                        )
                collected_before = EvidenceService.collect(ctx, node_ids)
                assert any(
                    c["block_id"] in block_ids for c in collected_before
                ), "collect 前置：软删前应能读到该块"

                # 真正软删资料 + 块
                KnowledgeDocument.objects.filter(pk__in=doc_ids).update(
                    deleted_at=timezone.now()
                )
                KnowledgeSourceBlock.objects.filter(pk__in=block_ids).update(
                    deleted_at=timezone.now()
                )

                # trace：软删后仍读到 block.text
                traced = EvidenceService.trace(ctx, question_ref_id)
                assert traced, "trace 返回空：软删资料后应仍能读到历史引文"
                assert any(
                    t["block_text"] for t in traced
                ), "trace 读到的 block.text 为空"
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[P1-③a] 软删后 trace 仍读到 {len(traced)} 条证据"
                    )
                )

                # collect：软删资料的块不再出现
                collected = EvidenceService.collect(ctx, node_ids)
                leaked = [c for c in collected if c["block_id"] in block_ids]
                assert not leaked, f"collect 不应包含软删资料的块：{leaked}"
                self.stdout.write(
                    self.style.SUCCESS("[P1-③b] 软删后 collect 不含该块（路径分离成立）")
                )
                raise RuntimeError("__ROLLBACK_TRACE__")
        except RuntimeError as exc:
            if "__ROLLBACK_TRACE__" not in str(exc):
                raise
            self.stdout.write("[P1-③] 软删造数已回滚，活库未污染")

    # ── P1-①：fixture 出题，直接写两类 ref（不调 generate_question）──
    def _mock_question(self, document_id: int | None, fixture: str | None, org_id: int) -> None:
        from apps.knowledge.entry_versions import EntryVersionService

        if not document_id or not fixture:
            raise CommandError("--mock-question 需要 --document-id 与 --fixture")
        path = Path(fixture)
        if not path.exists():
            raise CommandError(f"fixture 不存在：{path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        question_id = int(data["question_id"])
        entry_version_id = int(data["entry_version_id"])
        block_quotes = data["block_quotes"]  # [{block_id, evidence_quote}]
        assert len(block_quotes) == 2, "P1-① 要求两个来源块的引文（验收 M2M 贯通）"

        with transaction.atomic():
            result = EntryVersionService.add_reference(
                org_id=org_id,
                question_id=question_id,
                entry_version_id=entry_version_id,
                evidences=[
                    {
                        "block_id": bq["block_id"],
                        "evidence_quote": bq["evidence_quote"],
                        "verify_state": verify_quote(
                            bq["evidence_quote"],
                            KnowledgeSourceBlock.objects.get(pk=bq["block_id"]).text,
                        ),
                        "verify_method": "p1_mock_fixture",
                    }
                    for bq in block_quotes
                ],
            )
        count = QuestionEvidenceRef.objects.filter(question_ref_id=result["id"]).count()
        assert count == 2, f"P1-① 断言失败：QuestionEvidenceRef.count()={count}，期望 2"
        self.stdout.write(
            self.style.SUCCESS(
                f"[P1-①] fixture 出题成功 ref_id={result['id']} evidence_count={count}"
            )
        )
