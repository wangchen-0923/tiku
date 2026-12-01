"""独立知识库 · 资料域 Service（P1 HTTP 闭环，v6.1a 冻结基线）。

═══════════════════════════════════════════════════════════════════
 定位：纯加法新建文件，不碰既有 services.py / views.py 的任何一行。
═══════════════════════════════════════════════════════════════════

  P-1 垂直切片已经把 service 层原语（verify_quote /
  recompute_entry_visibility / find_equivalent_block / EvidenceService）
  与模型层（0013 迁移）做完并验证全绿。本文件补的是**资料域的编排**：
  把「上传文件 → 落 Asset → 建资料 → 抽取切块 → 原文块落库」这条
  原本只由 prepare_p1_slice.py 脚本造数的链路，变成系统可调用的 Service。

★ 视图层禁止直接 ORM 写（views.py 模块头铁律）；所有写操作在这里，
  且都在 `transaction.atomic()` 内。权限判据由视图层在调用前完成，
  Service 只做「本机构内」的二次收窄（ defence in depth，R29）。
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import timedelta
from typing import Any, Callable

from django.db import transaction
from django.utils import timezone

from apps.common.constants import AssetKind
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.knowledge.models import (
    DocumentParseStatus,
    KnowledgeBlockFlag,
    KnowledgeDocument,
    KnowledgeDocumentNode,
    KnowledgeEntry,
    KnowledgeEntryBlockRef,
    KnowledgeNode,
    KnowledgeSourceBlock,
    QuestionEvidenceRef,
)
from apps.knowledge.services import recompute_entry_visibility

logger = logging.getLogger(__name__)

#: AI 解析是同步请求（可能几分钟）。超过这个时长仍是 PARSING，视为上一次进程
#: 中断留下的僵死状态，允许重新解析；否则并发点击会被永久挡住。
PARSE_STALE_MINUTES = 15

#: 单份资料最多自动分几批（每批 `import_service.MAX_BLOCKS` 块）。
#: 44 块的 docx 会走 40+4 两批，老师不必手工拆文档；
#: 超过 5 批（200 块）仍拒绝——那是「整本书」而不是「一章资料」，成本护栏不能让一次点击悄悄花掉几块钱。
MAX_PARSE_BATCHES = 5


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def assert_parseable(doc: KnowledgeDocument, now=None) -> None:
    """资料是否允许进入 AI 拆解 —— **状态判据的唯一真源**。

    ★ 同步端点、异步投递（`parse_job.submit`）、以及 service 内部
      三处共用它。异步必须在建 `TaskRun` **之前**调用：
      否则老师会先拿到一条 run_id，几秒轮询后才看到同样的 400。
    ★ `PARSING` 超过 `PARSE_STALE_MINUTES` 视为上次进程中断，允许重试；
      否则一次崩溃会让这份资料永久不能解析，只能改库。
    """
    now = now or timezone.now()
    if doc.parse_status in (
        DocumentParseStatus.PENDING.value,
        DocumentParseStatus.EXTRACTING.value,
    ):
        raise ZfError(
            ErrorCode.COMMON_INVALID_STATE_TRANSITION,
            detail="资料尚未抽取完成，请先完成抽取切块",
        )
    if doc.parse_status == DocumentParseStatus.EXTRACT_FAILED.value:
        raise ZfError(
            ErrorCode.COMMON_INVALID_STATE_TRANSITION,
            detail="上次抽取失败，请先重新抽取再解析",
        )
    if doc.parse_status == DocumentParseStatus.CANCELED.value:
        raise ZfError(
            ErrorCode.COMMON_INVALID_STATE_TRANSITION,
            detail="该资料已取消，请重新抽取后再解析",
        )
    if doc.parse_status == DocumentParseStatus.PARSING.value:
        stale = (
            doc.updated_at is None
            or doc.updated_at < now - timedelta(minutes=PARSE_STALE_MINUTES)
        )
        if not stale:
            raise ZfError(
                ErrorCode.COMMON_INVALID_STATE_TRANSITION,
                detail="这份资料正在 AI 拆解中，请等待本次完成",
            )


# ══════════════════════════════════════════════════════════════
#  序列化辅助（视图层只读调用，不做业务计算）
# ══════════════════════════════════════════════════════════════


def document_dict(doc: KnowledgeDocument, *, with_counts: bool = True) -> dict[str, Any]:
    """资料详情/列表的统一形态（列表与统计同一口径，R61）。"""
    data: dict[str, Any] = {
        "id": doc.pk,
        "title": doc.title,
        # ★ 2026-12-01 课程隔离：列表/详情都带上课程，前端据此分组与筛选。
        #   `course_name` 为空 = 存量未归类（可 PATCH 归位）。
        "course_id": doc.course_id,
        "course_name": doc.course.name if doc.course_id else "",
        "source_filename": doc.source_filename,
        "parse_status": doc.parse_status,
        "needs_ocr": bool(doc.needs_ocr),
        "ocr_page_numbers": list(doc.ocr_page_numbers or []),
        "page_count": doc.page_count,
        "char_count": doc.char_count,
        "full_text_sha256": doc.full_text_sha256,
        "visibility": doc.visibility,
        "current_revision": doc.current_revision,
        "commit_batch_count": doc.commit_batch_count,
        "commit_entry_count": doc.commit_entry_count,
        "analysis_batch_ref": doc.analysis_batch_ref,
        "asset_id": doc.asset_id,
        "created_by_id": doc.created_by_id,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
    }
    if with_counts:
        data["block_count"] = KnowledgeSourceBlock.objects.filter(
            document=doc, deleted_at__isnull=True,
            revision=doc.current_revision,
        ).count()
        data["node_count"] = KnowledgeDocumentNode.objects.filter(document=doc).count()
    # ★ R58/R59/P1-11：不返回裸 PARSED，前端按 commit_entry_count 显示语义文案。
    #   ★★ 检查修复：parse_status 全库从不写 PARSED（只有枚举定义 + 本处读取），
    #      强依赖它会让「已入库 N 条」的资料恒显示未完成。以入库事实为准。
    data["is_complete"] = doc.commit_entry_count > 0
    return data


def block_dict(block: KnowledgeSourceBlock, *, context: bool = False) -> dict[str, Any]:
    """原文块形态。★ `text` 原文照抄，供引文校验与追溯。

    ★ 检查修复：`context=True` 时前后邻块必须能取到**历史 revision 的软删块**
      （题目依据区指向旧块，邻块同批被软删）——默认 manager 会过滤掉它们，
      导致 `prev_text/next_text` 恒空却 200。这里统一用 `_base_manager` 按
      `(document, revision)` 精确定位，与 `flags_for_current_equivalent` 同口径。
    """
    data: dict[str, Any] = {
        "id": block.pk,
        "document_id": block.document_id,
        "seq": block.seq,
        "revision": block.revision,
        "occurrence": block.occurrence,
        "page_no": block.page_no,
        "heading_path": block.heading_path,
        "text": block.text,
        "char_count": block.char_count,
        "sha256": block.sha256,
        "stable_key": block.stable_key,
        "start_offset": block.start_offset,
        "end_offset": block.end_offset,
        "lifecycle": block.lifecycle,
        "error_msg": block.error_msg,
    }
    if context:
        # 前后上下文：按全文偏移取相邻块（P0 验收判据 3「点引文看上下文」）。
        siblings = list(
            KnowledgeSourceBlock._base_manager.filter(
                document_id=block.document_id,
                revision=block.revision,
            ).order_by("start_offset", "id")
        )
        idx = next((i for i, b in enumerate(siblings) if b.pk == block.pk), -1)
        data["prev_text"] = siblings[idx - 1].text if idx > 0 else ""
        data["next_text"] = (
            siblings[idx + 1].text if 0 <= idx < len(siblings) - 1 else ""
        )
        data["flags"] = [
            {
                "id": f.pk,
                "reason": f.reason,
                "flagged_at": f.flagged_at.isoformat() if f.flagged_at else None,
                "flagged_by_id": f.flagged_by_id,
                "resolved_by_revision": f.resolved_by_revision,
            }
            # ★ N+1 修复：走反向关系命中 prefetch（question_evidences 用
            #   Prefetch 预取并排好序），不再每条证据新建一条 QuerySet。
            for f in block.flags.all()
        ]
    return data


# ══════════════════════════════════════════════════════════════
#  资料域写操作
# ══════════════════════════════════════════════════════════════


class KnowledgeLibraryService:
    """资料上传 / 抽取切块 / 共享切换 / 重建 / 标记。"""

    @staticmethod
    @transaction.atomic
    def create_document(
        *, org_id: int, asset, title: str, source_filename: str,
        created_by_id: int | None, visibility: str = "ORG",
        course=None,
    ) -> KnowledgeDocument:
        """从已落库的 Asset 建一条资料（初始 PENDING，抽取另调 extract）。

        ★ 2026-12-01：`course` 必传（API 层已把 `course_id` 设为必填）。
          资料的课程归属是**知识库隔离的唯一依据**，不靠「第一篇资料猜的」
          或「老师挂了什么点」反推——反推只在存量回填时用一次。
        """
        if course is None:
            # 显式失败：服务层允许脚本不传是为了单测造数方便，但静默建
            # 一份无课程资料会让它在任何按课程过滤的列表里消失。
            raise ValidationFailed(detail="资料必须归属一门课程")
        return KnowledgeDocument.objects.create(
            org_id=org_id,
            course=course,
            asset=asset,
            title=title or source_filename or "未命名资料",
            source_filename=source_filename,
            visibility=visibility,
            parse_status=DocumentParseStatus.PENDING.value,
            created_by_id=created_by_id,
        )

    @staticmethod
    @transaction.atomic
    def set_document_course(
        *, org_id: int, document_id: int, course,
    ) -> KnowledgeDocument:
        """改资料所属课程（存量归位 / 传错课修正）。

        ★ 已挂知识点必须都属于目标课程：否则会出现「资料在课程 A，
          挂的点在课程 B」，而 AI 拆解的候选池按点的课程走 —— 两边
          各说各话且都不报错。有冲突就 400 并列出课程 id，让老师先摘点。
        """
        from apps.knowledge.models import KnowledgeDocumentNode

        doc = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        bad = sorted({
            cid for cid in KnowledgeDocumentNode.objects.filter(
                document=doc,
            ).values_list("node__course_id", flat=True)
            if cid and cid != course.pk
        })
        if bad:
            raise ValidationFailed(
                detail=(
                    "这份资料已挂的知识点不属于目标课程（课程 id："
                    + "、".join(str(c) for c in bad)
                    + "）。请先在「挂知识点」里摘掉它们，再改课程。"
                ),
                extra={"conflict_course_ids": bad},
            )
        doc.course = course
        doc.save(update_fields=["course", "updated_at"])
        return doc

    @staticmethod
    @transaction.atomic
    def extract_and_chunk(
        *, org_id: int, document_id: int, full_text: str,
        page_char_counts: list[int] | None = None,
        needs_ocr: bool = False, ocr_page_numbers: list[int] | None = None,
        revision: int | None = None,
    ) -> dict[str, Any]:
        """抽取全文 → 切块 → 原文块落库，并计算 full_text_sha256（R60）。

        ★ 块落库幂等：`(document, seq, revision)` 唯一，重复抽取同 revision
          命中则更新 text/sha/offset，不重复插行。
        ★ `full_text_sha256` 首次抽取即写入（R60）；reextract 时重算比较。
        """
        from apps.knowledge.import_service import split_document

        doc = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")

        rev = revision if revision is not None else doc.current_revision
        sections = split_document(full_text)
        if not sections:
            raise ValidationFailed(detail="抽取到的文本为空，无法切块")

        full_hash = _sha(full_text)
        created = 0
        # 累计偏移：块的 start/end 按切出的正文顺序定位。
        cursor = 0
        for sec in sections:
            start = full_text.find(sec.text, cursor)
            if start < 0:
                start = cursor
            end = start + len(sec.text)
            cursor = end
            page_no = None
            if page_char_counts:
                # 用累计字符数推断页码（1 基），无法精确时留空。
                acc = 0
                for i, cnt in enumerate(page_char_counts, start=1):
                    acc += int(cnt or 0)
                    if start < acc:
                        page_no = i
                        break
            defaults = {
                "org_id": org_id,
                "text": sec.text,
                "char_count": sec.chars,
                "sha256": _sha(sec.text),
                "stable_key": f"{doc.pk}:{page_no}:{_sha(sec.text)}:{0}",
                "page_no": page_no,
                "heading_path": sec.heading_path,
                "start_offset": start,
                "end_offset": end,
                "lifecycle": "ACTIVE",
            }
            _, was_created = KnowledgeSourceBlock.objects.update_or_create(
                document=doc, seq=sec.index, revision=rev, defaults=defaults,
            )
            if was_created:
                created += 1

        doc.full_text = full_text
        doc.full_text_sha256 = full_hash
        doc.char_count = len(full_text)
        doc.page_count = len(page_char_counts) if page_char_counts else doc.page_count
        doc.needs_ocr = bool(needs_ocr)
        doc.ocr_page_numbers = list(ocr_page_numbers or [])
        doc.parse_status = DocumentParseStatus.EXTRACTED.value
        doc.save(update_fields=[
            "full_text", "full_text_sha256", "char_count", "page_count",
            "needs_ocr", "ocr_page_numbers", "parse_status", "updated_at",
        ])
        return {
            "document_id": doc.pk,
            "revision": rev,
            "block_count": len(sections),
            "created_blocks": created,
            "full_text_sha256": full_hash,
            "parse_status": doc.parse_status,
        }

    @staticmethod
    def parse_document_candidates(
        *, org_id: int, document_id: int, operator_id: int | None = None,
        node_hints: list[int] | None = None, batch_ref: str = "",
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> dict[str, Any]:
        """AI 拆解资料全文 → 候选知识卡（**不落库**，P4 主链第 3 环）。

        状态机（R58）：
            EXTRACTED / PARSED / PARSE_FAILED / RETRYING
                → PARSING → PARSED（有候选）或 PARSE_FAILED（全部块失败）

        三个刻意的设计：
        ① **先提交 PARSING，再调 AI**：同步请求可能跑几分钟，状态不先落库
           前端轮询永远看不到「解析中」，并发点击也挡不住。
        ② **并发闸门用 select_for_update**：同一份资料同时只允许一个解析。
           上一个进程崩了会留下 PARSING，超过 `PARSE_STALE_MINUTES` 允许重试。
        ③ **node_hints 默认取资料已挂知识点；空则 400**：parse 的
           suggested_node_ids 只在 node_hints 里挑，空 hints 必然空建议，
           不把「入口没给范围」伪装成「AI 匹配不到知识点」。
        ④ **progress_cb 报的是全局块号**：跨批累加 `done_blocks`，
           前端进度条按「已拆解 20/44 块」显示，不按批重置成 0。
        """
        from apps.knowledge.import_service import (
            MAX_BLOCKS,
            Section,
            parse_document,
        )

        now = timezone.now()
        with transaction.atomic():
            doc = (
                KnowledgeDocument.objects.select_for_update()
                .filter(pk=document_id, org_id=org_id, deleted_at__isnull=True)
                .first()
            )
            if doc is None:
                raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
            if not (doc.full_text or "").strip():
                raise ValidationFailed(
                    detail="资料还没有抽取文本：请先抽取切块，再做 AI 拆解"
                )
            assert_parseable(doc, now)
            text = doc.full_text
            filename = doc.source_filename or doc.title or ""
            # ★ node_hints 必须先有值：parse 的 suggested_node_ids 只会在
            #   传进去的知识点里挑，空 hints 必然得到空建议——老师看到的是
            #   「所有块都匹配不到知识点」，其实是入口没给范围。
            if node_hints is None:
                node_hints = list(
                    KnowledgeDocumentNode.objects.filter(document_id=document_id)
                    .values_list("node_id", flat=True)
                )
            valid_node_ids = set(
                KnowledgeNode.objects.filter(
                    pk__in=node_hints, org_id=org_id, deleted_at__isnull=True,
                ).values_list("id", flat=True)
            )
            node_hints = [nid for nid in node_hints if nid in valid_node_ids]
            # ★ 2026-12-01：没挂知识点**不再拒绝拆解**。旧口径「空 hints 必然空建议，
            #   不把入口问题伪装成 AI 匹配不到」仍然对，但代价是老师必须先想清楚
            #   挂哪个点 —— 而新流程正是允许「先不挂」。改为：课程内确定性匹配兜底，
            #   匹配不上的候选以待匹配状态入库。
            no_node_hints = not node_hints

            # ★ 解析必须用**已落库的原文块**，不能重新 split_document：
            #   存量资料的块是旧版切块算法落的，重新切会得到另一套 seq，
            #   commit 时 `_bind_entry_blocks` 按 seq 找不到块 → 静默不绑。
            blocks = list(
                KnowledgeSourceBlock.objects.filter(
                    document_id=document_id,
                    revision=doc.current_revision,
                    deleted_at__isnull=True,
                ).order_by("seq")
            )
            if not blocks:
                raise ValidationFailed(
                    detail="资料没有原文块：请先完成抽取切块，再做 AI 拆解"
                )
            sections = [
                Section(
                    index=block.seq,
                    heading_path=block.heading_path or "",
                    text=block.text or "",
                    chars=block.char_count or len(block.text or ""),
                )
                for block in blocks
            ]
            max_total = MAX_BLOCKS * MAX_PARSE_BATCHES
            if len(sections) > max_total:
                raise ValidationFailed(
                    detail=(
                        f"单份资料最多解析 {max_total} 块"
                        f"（{MAX_BLOCKS} 块/批 × {MAX_PARSE_BATCHES} 批），"
                        f"当前切出 {len(sections)} 块；请拆分资料后再上传"
                    ),
                    extra={"blocks": len(sections), "max_blocks": max_total},
                )
            doc.parse_status = DocumentParseStatus.PARSING.value
            doc.save(update_fields=["parse_status", "updated_at"])

        batch = (batch_ref or "").strip() or f"doc-{document_id}-{uuid.uuid4().hex[:12]}"

        # ★ 自动分批：每批 ≤ MAX_BLOCKS，批内 section.index 保持原文序号。
        batches = [
            sections[i:i + MAX_BLOCKS]
            for i in range(0, len(sections), MAX_BLOCKS)
        ]
        try:
            merged_candidates: list[dict[str, Any]] = []
            merged_dropped: list[dict[str, Any]] = []
            merged_errors: list[dict[str, Any]] = []
            merged_blocks: list[dict[str, Any]] = []
            merged_calls: list[dict[str, Any]] = []
            merged_warnings: list[str] = []
            merged_audit: list[dict[str, Any]] = []
            status_counts: dict[str, int] = {}
            cost_total = 0.0
            blocks_called = 0
            all_ok = True
            first: dict[str, Any] | None = None
            # 知识点匹配口径（跨批累加，见下面的 nm 处理）
            pool_nodes = 0
            pool_courses: list[int] = []
            pool_truncated = False
            heading_blocks = 0
            heading_filled = 0

            # ★ 跨批累加：progress_cb 报的是「整份资料已拆完多少块」。
            #   按批重置会让前端进度条从 40/44 跳回 0/44（第二批），
            #   老师看到的是「越跑越回去」。
            done_blocks = 0

            def _on_block(delta: int, _batch_total: int) -> None:
                nonlocal done_blocks
                done_blocks += delta
                if progress_cb is not None:
                    progress_cb(done_blocks, len(sections))

            for batch_sections in batches:
                part = parse_document(
                    org_id=org_id,
                    text=text,
                    filename=filename,
                    node_hints=node_hints,
                    operator_id=operator_id,
                    batch_ref=batch,
                    sections=batch_sections,
                    progress_cb=_on_block if progress_cb is not None else None,
                )
                if first is None:
                    first = part
                # ★ 候选序号必须全局唯一：parse 每批从 1 重新编号，
                #   直接拼会让 commit 的 (document,batch_ref,seq) 撞键。
                for cand in part.get("candidates") or []:
                    cand["index"] = len(merged_candidates)
                    cand["candidate_seq"] = len(merged_candidates) + 1
                    merged_candidates.append(cand)
                merged_dropped.extend(part.get("dropped") or [])
                merged_errors.extend(part.get("errors") or [])
                merged_blocks.extend(part.get("blocks") or [])
                merged_warnings.extend(part.get("warnings") or [])
                merged_audit.extend(part.get("material_audit") or [])
                # ★ 知识点匹配口径跨批累加：候选池大小取任一批（各批相同），
                #   命中块数与补挂条数相加。不累加的话跨批资料会显示 0。
                nm = part.get("node_match") or {}
                if nm:
                    pool_nodes = max(pool_nodes, int(nm.get("pool_nodes") or 0))
                    pool_courses = pool_courses or list(nm.get("pool_courses") or [])
                    pool_truncated = pool_truncated or bool(nm.get("pool_truncated"))
                    heading_blocks += int(nm.get("blocks_with_heading_match") or 0)
                    heading_filled += int(nm.get("candidates_filled_by_heading") or 0)
                ai = part.get("ai") or {}
                merged_calls.extend(ai.get("calls") or [])
                for key, value in (ai.get("status_counts") or {}).items():
                    status_counts[key] = status_counts.get(key, 0) + int(value)
                cost_total += float(ai.get("cost_yuan_total") or 0)
                blocks_called += int(part.get("blocks_called") or 0)
                all_ok = all_ok and bool(ai.get("all_ok"))
        except Exception:
            # 失败也要落状态，否则资料永远停在 PARSING（下一次要等 stale 才能重试）。
            logger.exception("资料 %s AI 拆解失败", document_id)
            with transaction.atomic():
                KnowledgeDocument.objects.filter(
                    pk=document_id, org_id=org_id,
                ).update(
                    parse_status=DocumentParseStatus.PARSE_FAILED.value,
                    updated_at=timezone.now(),
                )
            raise

        # ★ 没挂知识点的资料：用「课程内全部知识点」做确定性匹配兜底。
        #   只在有把握时自动填（分数达自动线且明显高于第二名），
        #   其余留给老师，入库后进入待匹配列表。
        course_matched = 0
        if no_node_hints and merged_candidates and doc.course_id:
            from apps.knowledge.node_match import is_confident_match, match_entry_nodes

            course_nodes = list(
                KnowledgeNode.objects.for_org(org_id)
                .filter(
                    course_id=doc.course_id, status="ACTIVE",
                    deleted_at__isnull=True,
                )
                .select_related("task")
            )
            for cand in merged_candidates:
                if cand.get("suggested_node_ids"):
                    continue
                cands = match_entry_nodes(
                    title=str(cand.get("title") or ""),
                    content=str(cand.get("content") or ""),
                    nodes=course_nodes, limit=3,
                )
                # ★ 候选永远回传：老师手动挂点时不用再等一次模型。
                cand["match_candidates"] = cands
                if is_confident_match(cands):
                    top = cands[0]
                    cand["suggested_node_ids"] = [top["node_id"]]
                    cand["node_match_source"] = "COURSE"
                    cand.setdefault("warnings", []).append(
                        f"按课程内知识点名称自动匹配「{top['name']}」，请核对"
                    )
                    course_matched += 1
                else:
                    cand.setdefault("warnings", []).append(
                        "未匹配到知识点：入库后进入「待匹配」，可稍后自动或手动挂点"
                    )

        head = first or {}
        data: dict[str, Any] = {
            "task": head.get("task", ""),
            "batch_ref": batch,
            "filename": filename,
            "prompt_template_key": head.get("prompt_template_key", ""),
            "prompt_source": head.get("prompt_source", ""),
            "text_chars": len(text or ""),
            "blocks_total": len(sections),
            "blocks_called": blocks_called,
            "batch_count": len(batches),
            "blocks": merged_blocks,
            "node_hints": head.get("node_hints") or {
                "used": [], "dropped": [], "requested": 0, "over_cap": False,
            },
            "candidates": merged_candidates,
            # ★ 2026-12-01 资料体检：原文的错误/缺失/矛盾（只读，不改原文）。
            "material_audit": merged_audit[:50],
            "audit_counts": {
                "HIGH": sum(1 for a in merged_audit if a["severity"] == "HIGH"),
                "MEDIUM": sum(1 for a in merged_audit if a["severity"] == "MEDIUM"),
                "LOW": sum(1 for a in merged_audit if a["severity"] == "LOW"),
            },
            # ★ 没挂知识点就拆解时：候选由课程内匹配兜底，命中数单独回传。
            "no_node_hints": no_node_hints,
            "candidates_matched_by_course": course_matched,
            "dropped": merged_dropped,
            "errors": merged_errors,
            "ai": {
                "calls": merged_calls,
                "status_counts": status_counts,
                "cost_yuan_total": round(cost_total, 6),
                "all_ok": bool(all_ok and blocks_called),
            },
            # ★ 知识点匹配口径：老师与排障都要能看出「候选池多大、
            #   多少块的标题匹配上了、多少条是自动补挂的」。
            "node_match": {
                "pool_nodes": pool_nodes,
                "pool_courses": pool_courses,
                "pool_truncated": pool_truncated,
                "blocks_with_heading_match": heading_blocks,
                "candidates_filled_by_heading": heading_filled,
            },
            "warnings": merged_warnings,
            "persisted": False,
        }

        # 全部块都失败（有 errors、零候选）才判 PARSE_FAILED；
        # 「解析成功但模型没拆出条目」是业务结果，不是故障，仍记 PARSED。
        status = (
            DocumentParseStatus.PARSE_FAILED.value
            if data.get("errors") and not data.get("candidates")
            else DocumentParseStatus.PARSED.value
        )
        with transaction.atomic():
            KnowledgeDocument.objects.filter(
                pk=document_id, org_id=org_id,
            ).update(
                parse_status=status,
                analysis_batch_ref=batch,
                updated_at=timezone.now(),
            )
        data["document_id"] = document_id
        data["batch_ref"] = batch
        data["parse_status"] = status
        return data

    @staticmethod
    def commit_document_candidates(
        *, org_id: int, document_id: int, candidates: Any,
        batch_ref: str = "", operator_id: int | None = None,
        allow_unmatched: bool = True,
    ) -> dict[str, Any]:
        """把老师确认的候选逐条入库，并推进资料提交进度（P4 主链第 4 环）。

        ★ 委托 `commit_candidates(document_id=...)`：候选幂等、BlockRef 绑定、
          DERIVED 可见性重算、提交计数全部复用同一条已验证路径。
        ★ 与 `/import/commit/` 的唯一差别是**强制带文档上下文**：
          没有 document_id，`_bind_entry_blocks` 会静默返回空——
          这正是 P4 之前真实库 BlockRef = 0 的原因。
        ★ 逐条独立事务的语义保留：部分候选失败不影响其余成功条。
        """
        from apps.knowledge.import_service import commit_candidates

        doc = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        if not (doc.full_text or "").strip():
            raise ValidationFailed(detail="资料还没有抽取文本，无法入库")

        batch = (batch_ref or doc.analysis_batch_ref or "").strip()
        if not batch:
            raise ValidationFailed(
                detail="缺少 batch_ref：请先做 AI 拆解，再提交老师确认后的候选"
            )

        result = commit_candidates(
            org_id=org_id,
            candidates=candidates,
            batch_ref=batch,
            operator_id=operator_id,
            document_id=document_id,
            # ★ 2026-12-01：没有知识点的候选不再判失败，入库后进入待匹配。
            allow_unmatched=allow_unmatched,
        )
        if result.get("created"):
            with transaction.atomic():
                doc.refresh_from_db()
                doc.parse_status = DocumentParseStatus.PARSED.value
                doc.analysis_batch_ref = batch
                doc.save(update_fields=[
                    "parse_status", "analysis_batch_ref", "updated_at",
                ])
        doc.refresh_from_db()
        result.update({
            "document_id": doc.pk,
            "parse_status": doc.parse_status,
            "commit_batch_count": doc.commit_batch_count,
            "commit_entry_count": doc.commit_entry_count,
        })
        return result

    @staticmethod
    @transaction.atomic
    def set_visibility(
        *, org_id: int, document_id: int, visibility: str,
    ) -> dict[str, Any]:
        """切换共享范围，同事务级联重算 DERIVED 知识卡（R37/R45）。

        ★ MANUAL 卡一律不动（recompute_entry_visibility 内部保证）。
        """
        if visibility not in ("ORG", "PERSONAL"):
            raise ValidationFailed(detail="visibility 只能是 ORG 或 PERSONAL")
        doc = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        doc.visibility = visibility
        doc.save(update_fields=["visibility", "updated_at"])
        # 级联：所有引用了本文档原块的 DERIVED 卡重算。
        entry_ids = list(
            KnowledgeEntryBlockRef.objects.filter(
                block__document=doc,
            ).values_list("entry_id", flat=True).distinct()
        )
        changed = 0
        for eid in entry_ids:
            entry = KnowledgeEntry.objects.filter(
                pk=eid, visibility_source="DERIVED",
            ).first()
            if entry is None:
                continue
            before = entry.visibility
            after = recompute_entry_visibility(entry)
            if after != before:
                changed += 1
        return {
            "document_id": doc.pk,
            "visibility": visibility,
            "recomputed_entries": len(entry_ids),
            "changed_entries": changed,
        }

    @staticmethod
    @transaction.atomic
    def set_nodes(
        *, org_id: int, document_id: int, node_ids: list[int],
    ) -> dict[str, Any]:
        """维护资料↔知识点（覆盖式）。"""
        doc = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        from apps.knowledge.models import KnowledgeNode
        valid = set(
            KnowledgeNode.objects.filter(
                pk__in=node_ids, org_id=org_id, deleted_at__isnull=True,
            ).values_list("id", flat=True)
        )
        invalid = sorted(set(node_ids) - valid)
        if invalid:
            raise ValidationFailed(
                detail="存在无效的知识点 ID：" + "、".join(str(i) for i in invalid)
            )
        # ★★ 课程隔离（2026-12-01）：资料只能挂**本课程**的知识点。
        #   跨课程挂点不会报错，但会让 AI 拆解的候选池按点的课程走、
        #   资料列表按资料的课程走，两边各说各话——这是最难查的一类错。
        if doc.course_id and node_ids:
            off = sorted({
                cid for cid in KnowledgeNode.objects.filter(
                    pk__in=valid,
                ).values_list("course_id", flat=True)
                if cid and cid != doc.course_id
            })
            if off:
                raise ValidationFailed(
                    detail=(
                        "这些知识点不属于资料所属课程（课程 id："
                        + "、".join(str(c) for c in off)
                        + "）。资料按课程隔离，只能挂本课程的点。"
                    ),
                    extra={"conflict_course_ids": off},
                )
        KnowledgeDocumentNode.objects.filter(document=doc).exclude(
            node_id__in=valid,
        ).delete()
        created = 0
        for nid in node_ids:
            _, was_created = KnowledgeDocumentNode.objects.get_or_create(
                document=doc, node_id=nid,
                defaults={"org_id": org_id, "source": "TEACHER"},
            )
            if was_created:
                created += 1
        return {"document_id": doc.pk, "node_ids": sorted(valid), "created": created}

    @staticmethod
    @transaction.atomic
    def mark_segment_error(
        *, org_id: int, block_id: int, reason: str, user_id: int | None,
    ) -> dict[str, Any]:
        """标记切块错误：置 FLAGGED + 插 flag 行（R64），不改原文。"""
        block = KnowledgeSourceBlock.objects.filter(
            pk=block_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if block is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="原文块不存在")
        # ★ 检查修复：重复点击/重试不得重复插 flag（审计行虚高、界面重复展示）。
        #   同一块 + 同一未解决原因 + 同一标记人只保留一条，重复调用更新理由即可。
        flag = KnowledgeBlockFlag.objects.filter(
            block=block, reason=reason or "", flagged_by_id=user_id,
            resolved_by_revision__isnull=True,
        ).first()
        if flag is None:
            KnowledgeBlockFlag.objects.create(
                org_id=org_id, block=block, reason=reason or "",
                flagged_by_id=user_id,
            )
        if block.lifecycle != "DEPRECATED" and (
            block.lifecycle != "FLAGGED" or block.error_msg != (reason or "")
        ):
            block.lifecycle = "FLAGGED"
            block.error_msg = reason or ""
            block.save(update_fields=["lifecycle", "error_msg", "updated_at"])
        # ★ P3：把带上下文与新旗标的完整块形态一并返回，界面一次刷新到位，
        #   避免「标完还得再发一次 GET /blocks/{id}/」的接缝（老字段保留兼容）。
        return {
            "block_id": block.pk,
            "lifecycle": block.lifecycle,
            "flag_count": KnowledgeBlockFlag.objects.filter(block=block).count(),
            "block": block_dict(block, context=True),
            "historical_flags": flags_for_current_equivalent(
                org_id=org_id, block=block,
            ),
        }

    @staticmethod
    @transaction.atomic
    def reextract_document(
        *, org_id: int, document_id: int, full_text: str,
    ) -> dict[str, Any]:
        """整份重建：软删旧块 → 新 revision 切块 → 推进 revision（同一事务）。

        ★ 旧实现把「软删旧块」放在视图层、在 `extract_and_chunk` 的事务之外：
          一旦切块抛错（如空文本校验失败），旧块已被软删而新块未建 → 资料
          当前 revision 无块可读，资料内容丢失。整段必须同事务，要么全成
          要么全回滚（R43/R46）。
        ★ 视图层禁止直接 ORM 写（本文件模块头铁律）：编排统一收口到 service。
        """
        import hashlib
        from django.utils import timezone

        doc = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        if not (full_text or "").strip():
            raise ValidationFailed(detail="必须提供 text 才能整份重建")

        old_sha = doc.full_text_sha256
        new_sha = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
        new_rev = doc.current_revision + 1
        now = timezone.now()
        # 旧 revision 块软删；历史 QuestionEvidenceRef 仍指向旧块（PROTECT 不丢）。
        KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision,
            deleted_at__isnull=True,
        ).update(deleted_at=now)

        result = KnowledgeLibraryService.extract_and_chunk(
            org_id=org_id, document_id=document_id,
            full_text=full_text, revision=new_rev,
        )
        # extract_and_chunk 内部重新查 doc 并写了 full_text_sha256 / parse_status；
        # 这里重新取最新实例再推进 revision，避免覆盖它刚写的字段。
        doc.refresh_from_db()
        doc.current_revision = new_rev
        doc.save(update_fields=["current_revision", "updated_at"])
        # ★ 检查修复：旧 revision 块已软删，DERIVED 卡必须按"存活来源"重算可见性。
        _recompute_entries_for_document(doc)

        result["rollback_hint"] = (
            "切块边界已调整，原文内容未变" if old_sha and old_sha == new_sha
            else "原文内容已变更"
        )
        result["previous_sha256"] = old_sha
        return result

    @staticmethod
    @transaction.atomic
    def soft_delete_document(*, org_id: int, document_id: int) -> dict[str, Any]:
        """软删资料：资料+块软删，历史引用仍指向旧块（R29/R57）。"""
        doc = KnowledgeDocument.objects.filter(
            pk=document_id, org_id=org_id, deleted_at__isnull=True,
        ).first()
        if doc is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="资料不存在")
        from django.utils import timezone
        now = timezone.now()
        doc.deleted_at = now
        doc.save(update_fields=["deleted_at", "updated_at"])
        KnowledgeSourceBlock.objects.filter(
            document=doc, deleted_at__isnull=True,
        ).update(deleted_at=now)
        # ★ 检查修复：块随资料软删后，DERIVED 卡必须重算（否则卡在旧 PERSONAL，
        #   collect() 的 ORG 过滤把证据全丢，而且此时已无块可恢复）。
        _recompute_entries_for_document(doc)
        return {"document_id": doc.pk, "deleted": True}

    @staticmethod
    def node_documents(
        *, org_id: int, node_id: int, visibility: str | None = None,
    ) -> list[dict[str, Any]]:
        """知识点下资料反向导航（R25）：按 document.visibility 过滤。"""
        qs = KnowledgeDocument.objects.filter(
            org_id=org_id,
            deleted_at__isnull=True,
            document_nodes__node_id=node_id,
        )
        if visibility:
            qs = qs.filter(visibility=visibility)
        else:
            qs = qs.filter(visibility="ORG")
        return [document_dict(d, with_counts=False) for d in qs.distinct()]


# ══════════════════════════════════════════════════════════════
#  P3 · 题目「依据」区（只读组装，视图层禁写仍成立）
# ══════════════════════════════════════════════════════════════


def flags_for_current_equivalent(*, org_id: int, block: KnowledgeSourceBlock) -> list[dict[str, Any]]:
    """按 R64 把**旧 revision 等价块**上的未解决标记带出来（P1-22）。

    ★ 等价判据与 `find_equivalent_block()` 同源：`(document, page_no,
      heading_path, sha256)`，同页多块再比 `start_offset`。原文变更导致
      sha256 不同则不带出（不张冠李戴）。
    ★ `resolved_by_revision <= 当前 revision` 视为已解决，不再展示；该字段
      目前只有读路径，按方案语义先行实现，后补写入方即可自动生效。
    ★ 当前块自身的标记由 `block_dict(context=True)["flags"]` 给出；这里只
      返回**历史**标记，界面需标注「历史标记来自 revision N」，不重复输出。
    """
    # ★★ 必须用 `_base_manager`：旧 revision 块在 reextract 时已软删，
    #   `KnowledgeSourceBlock.objects`（OrgScopedManager）默认过滤 deleted_at，
    #   用它查旧块恒空 —— 与 P2 踩过的软删管理器坑同款，且接口照样 200。
    old = KnowledgeSourceBlock._base_manager.filter(
        org_id=org_id,
        document_id=block.document_id,
        revision__lt=block.revision,
        page_no=block.page_no,
        heading_path=block.heading_path,
        sha256=block.sha256,
    ).exclude(pk=block.pk)
    if block.start_offset is not None:
        old = old.filter(start_offset=block.start_offset)
    out: list[dict[str, Any]] = []
    for old_block in old.prefetch_related("flags"):
        for flag in old_block.flags.all():
            if flag.resolved_by_revision is not None and \
                    flag.resolved_by_revision <= block.revision:
                continue
            out.append({
                "id": flag.pk,
                "reason": flag.reason,
                "flagged_at": flag.flagged_at.isoformat() if flag.flagged_at else None,
                "flagged_by_id": flag.flagged_by_id,
                "from_revision": old_block.revision,
                "from_block_id": old_block.pk,
                "resolved_by_revision": flag.resolved_by_revision,
                "historical": True,
                "label": f"历史标记来自 revision {old_block.revision}",
            })
    return out


def _recompute_entries_for_document(doc: KnowledgeDocument) -> int:
    """资料软删/重切后，重算所有引用过本文档原块的 DERIVED 卡可见性。

    ★ 检查修复：软删块/重建 revision 会让"卡绑的 PERSONAL 块"消失，若不重算，
      卡仍卡在 PERSONAL，`collect()` 的 ORG 过滤把整张卡的证据全部丢弃。
      与 `set_visibility` 的级联口径一致，收口成一个函数避免两处分叉。
    """
    entry_ids = list(
        KnowledgeEntryBlockRef._base_manager.filter(
            block__document=doc,
        ).values_list("entry_id", flat=True).distinct()
    )
    changed = 0
    for eid in entry_ids:
        entry = KnowledgeEntry.objects.filter(
            pk=eid, visibility_source="DERIVED",
        ).first()
        if entry is None:
            continue
        before = entry.visibility
        after = recompute_entry_visibility(entry)
        if after != before:
            changed += 1
    return changed


def question_evidences(*, org_id: int, question: Any) -> dict[str, Any]:
    """题目「依据」区取数：逐条 `QuestionEvidenceRef` + 块定位/上下文/标记。

    ★ 权限由视图层先过 `can_read_content(question)`；这里只做机构收窄。
    ★ `block` 是 PROTECT：资料软删/整份重建后历史证据仍指向旧块，本函数
      照常返回（审计需要）；界面按 lifecycle 展示警示，不隐藏。
    """
    from django.db.models import Prefetch

    from apps.knowledge.models import QuestionEntryRef

    refs = QuestionEntryRef.objects.filter(
        question=question,
    ).select_related("entry_version", "node").order_by("id")
    # ★ N+1 修复：Prefetch 显式排序，block_dict 走 `block.flags.all()` 命中缓存。
    evs = QuestionEvidenceRef.objects.filter(
        question_ref__in=refs, org_id=org_id,
    ).select_related(
        "block__document", "question_ref__entry_version", "question_ref__entry",
    ).prefetch_related(
        Prefetch(
            "block__flags",
            queryset=KnowledgeBlockFlag.objects.order_by("-flagged_at"),
        ),
    ).order_by("id")

    items: list[dict[str, Any]] = []
    documents: dict[int, dict[str, Any]] = {}
    for ev in evs:
        block = ev.block
        ref = ev.question_ref
        bd = block_dict(block, context=True)
        current_flags = list(bd.pop("flags"))
        historical = flags_for_current_equivalent(org_id=org_id, block=block)
        items.append({
            "evidence_id": ev.pk,
            "question_ref_id": ref.pk,
            # ★ 双口径兼容：`block_id`/`block_text` 与 EvidenceService.trace 同键，
            #   `id`/`text` 与 block_dict 同键 —— 前端依据区用前者，编辑器用后者。
            "block_id": block.pk,
            "block_text": block.text,
            "entry_id": ref.entry_id,
            "entry_title": ref.entry_version.title if ref.entry_version_id else "",
            "entry_version_no": (
                ref.entry_version.version_no if ref.entry_version_id else None
            ),
            "is_current": ref.is_current,
            "node_id": ref.node_id,
            "evidence_quote": ev.evidence_quote,
            "verify_state": ev.verify_state,
            "verified_at": ev.verified_at.isoformat() if ev.verified_at else None,
            "verify_method": ev.verify_method,
            **bd,
            "flags": current_flags,
            "historical_flags": historical,
        })
        doc = block.document
        if doc.pk not in documents and doc.org_id == org_id and \
                doc.deleted_at is None:
            documents[doc.pk] = {
                "id": doc.pk,
                "title": doc.title,
                "visibility": doc.visibility,
                "current_revision": doc.current_revision,
            }
    return {
        "question_id": question.pk,
        "items": items,
        "total": len(items),
        "documents": sorted(documents.values(), key=lambda d: d["id"]),
    }
