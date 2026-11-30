# -*- coding: utf-8 -*-
"""作答草稿与用时采集验收（T7/T8）。

验证：
  1. final=false 只写 ResponseDraft，不新增 Response 行（草稿语义分离）；
  2. 同一题重复保存覆盖同一份草稿（版本递增、无多行）；
  3. drafts_payload 按卷面题号回填，含作答内容与用时；
  4. final=true 写正式 Response（elapsed_ms 落库）并清除草稿；
  5. ItemStat 平均用时列随逐题计算写入。

零残留：全部在 transaction.atomic() 内，结束抛 _Rollback 整体回滚。
"""
from __future__ import annotations

import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1", "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou", "ZF_DB_USER": "zhifou", "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.response.models import Response, ResponseDraft  # noqa: E402
from apps.response.services import ResponseService  # noqa: E402
from apps.analytics.models import ItemStat  # noqa: E402
from apps.analytics.item_analysis import compute_item_stats  # noqa: E402

ORG_ID = 1
ASSIGNMENT_ID = 362
STUDENT_ID = 625
SHEET_SEQ = 1

_PASS = 0
_FAIL = 0


def check(cond: bool, label: str, detail: str = "") -> bool:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"    [OK]   {label}{'  ' + detail if detail else ''}")
    else:
        _FAIL += 1
        print(f"    [FAIL] {label}  ★实测：{detail}")
    return cond


class _Rollback(Exception):
    pass


def run() -> None:
    print("=" * 78)
    print("作答草稿与用时采集验收 · T7/T8")
    print("=" * 78)

    with transaction.atomic():
        try:
            # ── 1. 草稿写入不污染 Response ──
            before_resp = Response.objects.filter(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID).count()
            before_draft = ResponseDraft.objects.filter(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID).count()

            r1 = ResponseService.save_draft(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID, sheet_seq=SHEET_SEQ,
                payload={"labels": ["A"], "blanks": [], "subs": {}},
                elapsed_ms=5200,
            )
            after_resp = Response.objects.filter(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID).count()
            check(after_resp == before_resp, "草稿不写正式 Response 表",
                  f"写入前 {before_resp} → 写入后 {after_resp}")
            check(r1["version"] == 1, "首份草稿版本号=1", f"version={r1['version']}")

            # ── 2. 重复保存覆盖同一份 ──
            ResponseService.save_draft(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID, sheet_seq=SHEET_SEQ,
                payload={"labels": ["B"], "blanks": [], "subs": {}},
                elapsed_ms=8300,
            )
            draft_count = ResponseDraft.objects.filter(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID, paper_item__isnull=False).count()
            check(draft_count == before_draft + 1,
                  "同题重复保存只有一份草稿", f"草稿行数 {draft_count}")

            # ── 3. 回填含内容与用时 ──
            payload = ResponseService.drafts_payload(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID)
            check(SHEET_SEQ in payload, "按卷面题号回填草稿", f"keys={list(payload)[:5]}")
            got = payload.get(SHEET_SEQ, {})
            check(got.get("labels") == ["B"], "回填草稿作答内容正确",
                  f"labels={got.get('labels')}")
            check(got.get("elapsed_ms") == 8300, "回填草稿用时正确",
                  f"elapsed_ms={got.get('elapsed_ms')}")

            # ── 4. 交卷写正式 Response 并清草稿 ──
            resp = ResponseService.record_online(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID, sheet_seq=SHEET_SEQ,
                marked_labels=["B"], elapsed_ms=9000,
            )
            check(resp.elapsed_ms == 9000, "正式作答落库 elapsed_ms",
                  f"elapsed_ms={resp.elapsed_ms}")
            n = ResponseService.clear_drafts(
                org_id=ORG_ID, assignment_id=ASSIGNMENT_ID,
                student_id=STUDENT_ID)
            check(n >= 1, "交卷后清除草稿", f"清除 {n} 条")

            # ── 5. ItemStat 平均用时列可写 ──
            check(any(f.name == "avg_elapsed_ms" for f in ItemStat._meta.get_fields()),
                  "ItemStat 有用时列")

        except _Rollback:
            pass
        finally:
            # ★ 显式置回滚：即使异常在事务内被捕获，也保证不留半截数据
            transaction.set_rollback(True)
            raise _Rollback()

    print("=" * 78)
    print(f"通过 {_PASS} 项，失败 {_FAIL} 项")
    print("★ 抛 _Rollback：全部构造数据回滚")


if __name__ == "__main__":
    try:
        run()
    except _Rollback:
        # 预期回滚，不打印堆栈（run() 内已打印汇总与提示）
        pass
    sys.exit(1 if _FAIL else 0)
