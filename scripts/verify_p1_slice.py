"""P-1 垂直切片六条判据验证（v6.1a 冻结基线）。

★ 用真实 ORM 断言，不用 check(True) 顶替；造数在事务内、结束回滚，不污染活库。
★ 前置：先跑 `scripts/prepare_p1_slice.py` 造切片数据（幂等）。
★ 判据：
  P1-① fixture 出题落 2 条 QuestionEvidenceRef（由 p1_commit --mock-question 覆盖）
  P1-② reextract 后定位等价块（由 p1_commit --verify-reextract 覆盖）
  P1-③ 删资料后 trace 可读、collect 不含（由 p1_commit --verify-trace 覆盖）
  P1-④ verify_quote 纯函数（由 p1_commit --verify-quote 覆盖）
  P1-⑤ 三元组幂等 upsert + 版本快照（本脚本，五候选/重复/只改关联）
  P1-⑥ 并发 commit 无重复无死锁（本脚本，TransactionTestCase 语义）
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "D:/tiku/.devdeps")
sys.path.insert(0, "D:/tiku/server")
# ★ 2026-11-24：本脚本在 main() 里直接 django.setup()，必须自带 settings。
#   之前靠外部 shell 导出 DJANGO_SETTINGS_MODULE 才能跑 —— 单独跑绿、
#   全量 run_verify_all.py 的 _env() 不设它 → ImproperlyConfigured 崩溃。
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

TMP = Path("D:/tiku/tmp")


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)
    print("  OK", msg)


def main() -> None:
    import django

    django.setup()
    from django.db import transaction

    from apps.knowledge.import_service import commit_candidates
    from apps.knowledge.models import (
        KnowledgeEntry,
        KnowledgeEntryVersion,
        KnowledgeNode,
    )

    ids = json.loads((TMP / "p1_slice_ids.json").read_text(encoding="utf-8"))
    org_id = ids["org_id"]
    doc_id = ids["document_id"]
    node_id = ids["node_id"]
    node2 = KnowledgeNode.objects.filter(org_id=org_id).exclude(pk=node_id).first()
    check(node2 is not None, "存在第二个知识点用于'只改关联'判据")

    batch = "p1-verify-five"

    # ── P1-⑤① 同 batch 五候选一次提交，条目数 == 5 ──
    try:
        with transaction.atomic():
            before = KnowledgeEntry.objects.filter(origin_batch_ref=batch).count()
            cands = [
                {
                    "candidate_seq": i,
                    "title": f"五候选-{i}",
                    "content": f"P1验证正文_{i}：这是一条用于幂等验证的知识卡内容。",
                    "entry_type": "CONCEPT",
                    "suggested_node_ids": [node_id],
                }
                for i in range(1, 6)
            ]
            r = commit_candidates(
                org_id=org_id, candidates=cands, batch_ref=batch,
                document_id=doc_id,
            )
            after = KnowledgeEntry.objects.filter(origin_batch_ref=batch).count()
            check(after - before == 5, f"五候选全部入库（{before}→{after}，created={r['created']}）")

            # ── P1-⑤② 改正文同 seq upsert：版本数 +1、条目数不变 ──
            first = KnowledgeEntry.objects.filter(
                origin_batch_ref=batch, origin_candidate_seq=1,
            ).first()
            check(first is not None, "定位到 seq=1 的条目")
            v_before = KnowledgeEntryVersion.objects.filter(entry=first).count()
            r2 = commit_candidates(
                org_id=org_id,
                candidates=[{
                    "candidate_seq": 1, "title": "改正文",
                    "content": "P1验证正文_1_已修正：这是 upsert 后的新正文内容。",
                    "entry_type": "CONCEPT", "suggested_node_ids": [node_id],
                }],
                batch_ref=batch, document_id=doc_id,
            )
            first.refresh_from_db()
            v_after = KnowledgeEntryVersion.objects.filter(entry=first).count()
            cnt_after = KnowledgeEntry.objects.filter(origin_batch_ref=batch).count()
            check(v_after == v_before + 1, f"改正文 upsert 版本数 +1（{v_before}→{v_after}）")
            check(cnt_after == 5, f"改正文不新增条目（仍为 {cnt_after}）")
            check("已修正" in first.content, "改正文 upsert 内容已生效（不是 skip）")

            # ── P1-⑤③ 只改 node_ids：版本数不变、关联更新 ──
            v_before2 = KnowledgeEntryVersion.objects.filter(entry=first).count()
            r3 = commit_candidates(
                org_id=org_id,
                candidates=[{
                    "candidate_seq": 1, "title": "只改关联",
                    "content": first.content,
                    "entry_type": "CONCEPT",
                    "suggested_node_ids": [node2.id],
                }],
                batch_ref=batch, document_id=doc_id,
            )
            v_after2 = KnowledgeEntryVersion.objects.filter(entry=first).count()
            node_ids_now = set(
                first.entry_links.values_list("node_id", flat=True)
            )
            check(v_after2 == v_before2, f"只改关联版本数不变（{v_before2}→{v_after2}）")
            check(node2.id in node_ids_now, "只改关联 upsert 关联已生效（不是 skip）")

            raise RuntimeError("__ROLLBACK_AFTER_ASSERTIONS__")
    except RuntimeError as e:
        if "__ROLLBACK_AFTER_ASSERTIONS__" not in str(e):
            raise
        print("  [rollback] P1-⑤ 造数已回滚，活库未污染")

    # ── P1-⑥ 并发：两个线程同时 commit 同一批候选 ──
    # 用独立 batch，事务隔离；断言无重复、无未处理异常。
    import threading

    concurrent_batch = "p1-verify-concurrent"
    errors: list[BaseException] = []
    counts: list[int] = []

    def worker(seq: int) -> None:
        try:
            result = commit_candidates(
                org_id=org_id,
                candidates=[{
                    "candidate_seq": seq,
                    "title": f"并发-{seq}",
                    "content": f"P1并发验证正文_{seq}：同一候选同时提交。",
                    "entry_type": "CONCEPT",
                    "suggested_node_ids": [node_id],
                }],
                batch_ref=concurrent_batch, document_id=doc_id,
            )
            # 幂等冲突被业务层记入 failed 桶（已处理），不是未处理异常；
            # 真正的死锁/未处理 IntegrityError 会向上抛，被下面的 except 捕获。
            unexpected = [
                f for f in result.get("failed_items", [])
                if f.get("code") not in ("IDEMPOTENT_CONFLICT",)
            ]
            if unexpected:
                errors.append(RuntimeError(f"意外的失败项：{unexpected}"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    # ★ 用 hard_delete 逐条清理（queryset.delete() 对 SoftDeleteModel 是软删，
    #   软删行仍占 uq_entry_candidate 唯一键，会让下次运行"清理"失效）。
    for _old in KnowledgeEntry.objects.with_deleted().filter(
        origin_batch_ref=concurrent_batch
    ):
        _old.hard_delete()
    t1 = threading.Thread(target=worker, args=(1,))
    t2 = threading.Thread(target=worker, args=(1,))
    t1.start(); t2.start(); t1.join(); t2.join()

    check(not errors, f"并发无未处理异常（{errors}）")
    final = KnowledgeEntry.objects.filter(origin_batch_ref=concurrent_batch).count()
    check(final == 1, f"并发同 seq 仅一条条目（实际 {final}）")
    # 清理并发造数（无外层事务，逐条 hard_delete 避免留软删垃圾）
    for _old in KnowledgeEntry.objects.with_deleted().filter(
        origin_batch_ref=concurrent_batch
    ):
        _old.hard_delete()

    print("\n=== P-1 六条判据：①②③④ 由 p1_commit 子命令覆盖，⑤⑥ 本脚本通过 ===")
    print("ALL P1 CRITERIA GREEN")


if __name__ == "__main__":
    main()
