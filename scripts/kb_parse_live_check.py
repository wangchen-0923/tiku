# -*- coding: utf-8 -*-
"""**真实模型**跑一次知识库拆解链路（`parse_kb_document`）——一次性探针。

    python scripts/kb_parse_live_check.py            # 跑完自动清理
    python scripts/kb_parse_live_check.py --keep     # 保留现场供人工看

为什么单独一个脚本、为什么不进 `run_verify_all`
------------------------------------------------
它**要花真钱**（1 次 `normalize` 不需要、1 次 `parse` 需要），
而且结果依赖模型当次输出，不适合当回归判据。它回答的是一个一次性问题：

    「`parse_kb_document` 从写下那天起 **0 次真实调用** ——
      这条链路到底还能不能跑通？新注入的 `sibling_titles` 到底有没有到模型手上？」

后者尤其重要：提示词第 5 条明写「见 `source_entries` / `sibling_titles`」，
但后端一直没发过这两个字段（全仓 grep 只命中 prompt_baseline 自己）。
这种「提示词承诺、后端不给」的缺口不会报错，只会让效果悄悄变差 ——
所以要**直接查 `ai_call_log.request_payload`**，看键在不在，而不是看输出像不像。

清场口径：只删自己建的（按 id），`deleted_at` 软删资料、硬删自己建的块，
不碰任何既有资料与知识卡。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.common.constants import AssetKind  # noqa: E402
from apps.knowledge.library_service import KnowledgeLibraryService  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeDocument, KnowledgeNode, KnowledgeSourceBlock, Task,
)

TITLE = "【临时·勿用】拆解链路真实调用验证"
MARKER = "拆解链路真实调用验证"


def pick_excerpt(course: Course) -> tuple[str, list[int]]:
    """从教材正文里取一段「有知识单元」的原文，并给出该任务下的知识点。"""
    doc = (
        KnowledgeDocument.objects.filter(
            course=course, deleted_at__isnull=True, current_revision__gte=1,
        ).order_by("-id").first()
    )
    text = doc.normalized_text or doc.full_text or ""
    # 取「强度」相关段落：机械基础里有明确定义、有指标、有 3 个以上编号单元
    i = text.find("强度是指")
    if i < 0:
        i = text.find("1）强度")
    if i < 0:
        raise SystemExit("找不到合适的原文片段（教材正文可能为空）")
    excerpt = text[i:i + 900]
    # 截到最后一个句末，避免半句
    cut = max(excerpt.rfind("。"), excerpt.rfind("；"))
    if cut > 300:
        excerpt = excerpt[:cut + 1]

    task = (
        Task.objects.filter(course=course, deleted_at__isnull=True,
                            name__contains="金属材料的性能")
        .select_related("chapter").first()
    ) or Task.objects.filter(course=course, deleted_at__isnull=True).first()
    nodes = list(
        KnowledgeNode.objects.filter(
            course=course, deleted_at__isnull=True, task=task,
        ).values_list("id", "name")[:20]
    )
    return excerpt, [n[0] for n in nodes], task, nodes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="保留现场，不清理")
    args = ap.parse_args()

    course = (
        Course.objects.filter(code="JXJC", org_id=1)
        .exclude(status="ARCHIVED").order_by("id").first()
    )
    if course is None:
        raise SystemExit("找不到机械基础课程")

    excerpt, hints, task, nodes = pick_excerpt(course)
    print(f"课程 {course.code}#{course.pk} · 任务 {task.name[:24]} · 知识点 {len(hints)}")
    print(f"片段 {len(excerpt)} 字：{excerpt[:60]!r}…")

    doc = None
    asset = None
    created_block_ids: list[int] = []
    try:
        with transaction.atomic():
            # `knowledge_document.asset_id` 是 NOT NULL —— 资料必须挂在媒体资产上
            asset = Asset.objects.create(
                org_id=1, kind=AssetKind.KNOWLEDGE_ATTACH,
                oss_key=f"live-check/{timezone.now():%Y%m%d%H%M%S}.txt",
                mime="text/plain", byte_size=len(excerpt.encode("utf-8")),
                sha256="9" * 64,
            )
            doc = KnowledgeDocument.objects.create(
                org_id=1, course=course, asset=asset, title=TITLE,
                source_filename="live-check.txt",
                full_text=excerpt, char_count=len(excerpt),
                created_by_id=1,
            )
        print(f"① 建临时资料 doc#{doc.pk}")

        # ── ② 切块（会同时触发本轮新增的「建块即体检」）──
        KnowledgeLibraryService.extract_and_chunk(
            org_id=1, document_id=doc.pk, full_text=excerpt,
            raw_full_text=excerpt, normalized=False,
        )
        doc.refresh_from_db()
        blocks = list(KnowledgeSourceBlock.objects.filter(
            document=doc, revision=doc.current_revision, deleted_at__isnull=True,
        ).order_by("seq"))
        created_block_ids = [b.pk for b in blocks]
        print(f"② 切块 {len(blocks)} 块 · rev{doc.current_revision} · "
              f"分级 {[b.quality_grade for b in blocks]}")
        assert blocks, "切块为空"
        assert all(b.quality_defects is not None for b in blocks), "体检未执行"

        # ── ③ 真实 AI 拆解 ──
        print("③ 调 parse_kb_document（真实模型）…")
        res = KnowledgeLibraryService.parse_document_candidates(
            org_id=1, document_id=doc.pk, operator_id=1, node_hints=hints,
        )
        cands = res.get("candidates") or []
        print(f"   状态 {res.get('parse_status')} · 候选 {len(cands)} · "
              f"失败块 {res.get('failed_blocks')}")

        # ── ④ 取证：提示词承诺的两个字段到底有没有发出去 ──
        with connection.cursor() as cur:
            cur.execute(
                "select id, request_payload from ai_call_log "
                "where task='parse_kb_document' order by id desc limit 1"
            )
            row = cur.fetchone()
        has_sibling = False
        payload_keys: list[str] = []
        if row:
            raw = row[1]
            s = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
            has_sibling = "sibling_titles" in s
            try:
                data = json.loads(s)
                payload_keys = sorted(data.keys())
                blk = (data.get("blocks") or [{}])[0]
                if isinstance(blk, dict):
                    payload_keys += [f"blocks[0].{k}" for k in sorted(blk.keys())]
            except Exception:  # noqa: BLE001
                payload_keys = []

        print("\n===== 取证 =====")
        print(f"ai_call_log#{row[0] if row else '-'}")
        print(f"sibling_titles 已注入: {has_sibling}")
        print(f"块级 payload 字段: {payload_keys}")

        ok = True
        if not cands:
            print("✗ 没有候选（链路或提示词有问题）")
            ok = False
        if not has_sibling:
            print("✗ sibling_titles 未出现在 payload —— 注入没生效")
            ok = False
        if cands:
            body = (cands[0].get("content") or "")
            print(f"候选 1 标题: {cands[0].get('title')!r}")
            print(f"候选 1 正文: {body[:80]!r}")
            print(f"建议知识点: {cands[0].get('suggested_node_ids')}")
            if not body.strip():
                print("✗ 候选正文为空")
                ok = False
        print("结论：", "通过" if ok else "不通过")
        return 0 if ok else 1
    finally:
        if args.keep:
            print(f"\n（--keep）现场保留：doc#{doc.pk if doc else '-'} "
                  f"blocks={created_block_ids[:5]}…")
        elif doc is not None:
            with transaction.atomic():
                # ★ 顺序不能反：`knowledge_document.asset` 是 PROTECT，
                #   资产在资料行还在时删不掉（第一版就撞了 ProtectedError）。
                KnowledgeSourceBlock.objects.filter(pk__in=created_block_ids).delete()
                # ★ 必须走 `with_deleted()`：默认 manager 排除软删行，
                #   用 `filter(pk=...)` 会"删 0 行"且不报错，随后资产删除
                #   撞 PROTECT 才暴露（第一版就是这么绕了一圈）。
                KnowledgeDocument.objects.with_deleted().filter(pk=doc.pk).delete()
                if asset is not None:
                    Asset.objects.filter(pk=asset.pk).delete()
            print(f"\n④ 已清理：doc#{doc.pk} 软删 · 块 {len(created_block_ids)} 个硬删")


if __name__ == "__main__":
    raise SystemExit(main())
