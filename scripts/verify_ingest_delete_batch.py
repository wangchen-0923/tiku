"""验收：删除导入任务的**语义**（R5 · 2026-11-04）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_delete_batch.py

★★ 修的是「注释与实现不符」，不是「删除逻辑写错了」：

  `delete_batch` 的 docstring 写着「软删（`SoftDeleteModel`）+ 级联」，
  而 `IngestBatch` 继承的是 `models.Model` —— **表里没有 `deleted_at`**，
  `batch.delete()` 就是真 `DELETE`。差异不是文案问题：2026-11-04 一条按
  位置取按钮的脚本误删了批次 4392（54 题 / 11 页），当时正是因为信了这句
  注释，以为「删了还能捞」，实际只能从同一份 PDF 的另一个解析批次逐题对照恢复。

  修法：① 把注释改成事实；② 返回值变成**回执**（文件名 / 题数 / 页数 /
  已入库题数 / `hard_deleted=True`），删除前后都能核对；
  ③ 删除动作写审计（`ingest.batch_delete`）——不可逆操作必须能回答
  「谁在什么时候删了哪个文件」。

判据（每条都能单独失败）：
  D01 回执字段齐全，`deleted_items` / `deleted_pages` 与真实数量一致
  D02 确是**硬删**：`_base_manager` 也查不到这条批次（软删会查得到）
  D03 级联：题目、页表随批次一起消失
  D04 已入库的题**保留**：`question` 还在，回执 `kept_questions` 对得上
  D05 审计留痕：`ingest.batch_delete`，target 是 (ingest_batch, id)
  D06 跨机构删不动：换一个 org 调 → `COMMON_NOT_FOUND`，批次仍在

★ 全部在**必定回滚的事务**里造数（`set_rollback(True)`），跑完库里无残留。
"""

from __future__ import annotations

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

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from django.db import transaction  # noqa: E402

from apps.audit.models import AuditAction, AuditLog  # noqa: E402
from apps.common.exceptions import ZfError  # noqa: E402
from apps.ingest import pipeline as PL  # noqa: E402
from apps.ingest.models import (  # noqa: E402
    IngestBatch, IngestBatchStatus, IngestItem, IngestItemStatus, IngestPage,
)

FAILS: list[str] = []
PASSED = 0
SKIPPED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))
    return ok


def skip(name: str, why: str) -> None:
    SKIPPED.append(f"{name}：{why}")
    print(f"  SKIP  {name}（{why}）")


def _make_batch(*, org_id: int, user, seqs: int, pages: int,
                question_ids: list[int] | None = None):
    """造一个批次：`seqs` 道题（前几道链到既有 `question`，模拟「已入库」）+ 页。

    ★ 不新建 `Question`：它要求 `bank`/`created_by`/题型等一整套（PROTECT 外键），
      为了验「删批次不动题库」而造一道题，反而会引入新的必填字段坑。
      链一条**既有**题即可 —— 本用例整个跑在必定回滚的事务里。
    """
    qids = list(question_ids or [])
    batch = IngestBatch.objects.create(
        org_id=org_id, created_by=user,
        source_type="PDF", status=IngestBatchStatus.REVIEWING,
        detected_count=seqs,
        file_keys=[],
        parse_log={"filename": "verify-delete.pdf"},
    )
    for i in range(1, seqs + 1):
        qid = qids[i - 1] if i <= len(qids) else None
        IngestItem.objects.create(
            org_id=org_id, batch=batch, seq=i,
            raw_segment={"stem_text": f"验收造数 D{i}", "warnings": []},
            status=(IngestItemStatus.CONFIRMED if qid
                    else IngestItemStatus.PENDING),
            source_ref={"page": 1},
            question_id=qid,
        )
    for p in range(1, pages + 1):
        IngestPage.objects.create(batch=batch, page_no=p, lines=[],
                                  symbols=[], dpi=200, width=0, height=0)
    return batch, qids


def main() -> int:
    print("=" * 76)
    print("R5 · 删除导入任务的语义（硬删 + 级联 + 回执 + 审计）")
    print("=" * 76)

    from django.contrib.auth import get_user_model

    User = get_user_model()
    user = User._base_manager.filter(is_active=True).order_by("id").first()
    if user is None:
        skip("D01–D06", "库里没有可用用户")
        return 0
    org_id = int(user.org_id or 1)
    other_org = None
    for cand in (User._base_manager.exclude(org_id=user.org_id)
                 .exclude(org_id__isnull=True)
                 .values_list("org_id", flat=True).distinct()[:1]):
        other_org = int(cand)

    bid = None
    qids: list[int] = []
    from apps.questionbank.models import Question

    # 链**既有**题（rollback 事务里只读引用，不新建）
    exist_q = list(
        Question._base_manager.filter(org_id=org_id)
        .order_by("id").values_list("id", flat=True)[:2])
    if len(exist_q) < 2:
        skip("D04 已入库题保留", f"本机构可用题不足 2 道（{len(exist_q)}）")
    qids = [int(x) for x in exist_q]
    try:
        with transaction.atomic():
            batch, qids = _make_batch(org_id=org_id, user=user, seqs=6,
                                      pages=3, question_ids=qids)
            bid = int(batch.id)
            before_audit = AuditLog.objects.filter(
                action=AuditAction.INGEST_BATCH_DELETE,
                target_id=str(bid)).count()

            print("\n【D01 · 回执】")
            res = PL.delete_batch(org_id=org_id, user=user, batch_id=bid)
            check("`deleted_items` == 6", res.get("deleted_items") == 6, str(res))
            check("`deleted_pages` == 3", res.get("deleted_pages") == 3, str(res))
            check("`filename` 带回来了（能核对删的是哪份文件）",
                  res.get("filename") == "verify-delete.pdf", str(res))
            check("`detected_count` 与批次一致",
                  res.get("detected_count") == 6, str(res))
            check("`hard_deleted` 为 True（不给「软删可恢复」的错觉）",
                  res.get("hard_deleted") is True, str(res))

            print("\n【D02 · 确是硬删】")
            # ★ 用 `_base_manager`：软删的行在这里仍查得到（`deleted_at` 非空）。
            alive = IngestBatch._base_manager.filter(pk=bid).count()
            check("`_base_manager` 也查不到 → 真删除（不是 `deleted_at`）",
                  alive == 0, f"仍存在 {alive} 行")
            has_col = any(f.name == "deleted_at"
                          for f in IngestBatch._meta.get_fields())
            check("模型上确实没有 `deleted_at` 字段（注释现在说的是事实）",
                  not has_col, "有 deleted_at 就应当走软删路径")

            print("\n【D03 · 级联】")
            check("题目没了", IngestItem._base_manager.filter(batch_id=bid).count() == 0)
            check("页表没了", IngestPage._base_manager.filter(batch_id=bid).count() == 0)

            print("\n【D04 · 已入库的题保留】")
            alive_q = Question._base_manager.filter(pk__in=qids).count()
            check(f"{len(qids)} 道已入库题还在", alive_q == len(qids),
                  f"剩 {alive_q}")
            check(f"回执 `kept_questions` == {len(qids)}",
                  res.get("kept_questions") == len(qids), str(res))
            check("`kept_question_ids` 与真实 id 对得上",
                  sorted(res.get("kept_question_ids") or []) == sorted(qids),
                  f"{res.get('kept_question_ids')} vs {qids}")

            print("\n【D05 · 审计留痕】")
            logs = AuditLog.objects.filter(
                action=AuditAction.INGEST_BATCH_DELETE, target_id=str(bid))
            check("写了 1 条 `ingest.batch_delete`", logs.count() == 1,
                  f"新增 {logs.count()} 条（删前 {before_audit}）")
            one = logs.first()
            if one is not None:
                check("target_type 是 `ingest_batch`",
                      str(one.target_type) == "ingest_batch",
                      str(one.target_type))
                check("before 里记了文件名与题数",
                      (one.before or {}).get("filename") == "verify-delete.pdf"
                      and (one.before or {}).get("items") == 6,
                      str(one.before))
                check("operator 是删除者",
                      int(one.user_id or 0) == int(user.id), str(one.user_id))
                check("org 落对", int(one.org_id or 0) == org_id, str(one.org_id))

            print("\n【D06 · 跨机构删不动】")
            if other_org is None:
                skip("D06 跨机构", "库里只有一个机构")
            else:
                batch2, _q2 = _make_batch(org_id=org_id, user=user, seqs=2,
                                          pages=1)
                bid2 = int(batch2.id)
                err = None
                try:
                    PL.delete_batch(org_id=other_org, user=user, batch_id=bid2)
                except ZfError as exc:
                    err = exc.code
                check("换 org 调 → `COMMON_NOT_FOUND`",
                      str(err).endswith("COMMON_NOT_FOUND"), str(err))
                check("批次仍在（没被删）",
                      IngestBatch._base_manager.filter(pk=bid2).exists())

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("用例未抛异常", False, f"{type(exc).__name__}: {exc}")

    # ★ 复查：事务回滚后，自建数据一条都不该留在库里。
    if bid:
        left = IngestBatch._base_manager.filter(parse_log__filename="verify-delete.pdf").count()
        check("回滚后库里无残留", left == 0, f"残留 {left} 个批次")

    print()
    if SKIPPED:
        print("跳过（前提不具备，已写原因）：")
        for s in SKIPPED:
            print(f"  - {s}")
    if FAILS:
        print(f"VERDICT: FAIL（{PASSED} OK / {len(FAILS)} FAIL）")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print(f"VERDICT: OK（{PASSED} OK / 0 FAIL）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
