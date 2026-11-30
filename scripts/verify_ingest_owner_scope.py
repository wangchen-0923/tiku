# -*- coding: utf-8 -*-
"""导入任务「只看自己」归属收窄验收（V-194，2026-11-23）。

用 APIRequestFactory 直接调视图的 get（覆盖 resolve_asset_owner + 详情判据），
在原子事务里造两个教师各一个未完成批次，跑完回滚，不留数据。

判据：
  1. 教师 A 的列表只有 A 自己的批次（看不到 B 的）；
  2. 教师 A 打开教师 B 的批次详情 → COMMON_NOT_FOUND（不是 200/403）；
  3. 学校平台账户（ORG_ALL）不传 owner_id → 只看自己；显式 ?owner_id=B → 看 B 的；
  4. 教师 A 传 ?owner_id=B → 403（越权不静默降级）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.common.exceptions import ZfError  # noqa: E402
from apps.ingest.models import IngestBatch, IngestBatchStatus  # noqa: E402
from apps.ingest.views import (  # noqa: E402
    IngestBatchDetailView, IngestBatchListCreateView,
)

PASS = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS
    if ok:
        PASS += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def mk_batch(org_id: int, user: User, tag: str) -> IngestBatch:
    return IngestBatch.objects.create(
        org_id=org_id, created_by=user, source_type="PDF",
        purpose="BANK", status=IngestBatchStatus.REVIEWING,
        detected_count=1, parse_log={"filename": tag},
    )


def _client(view_user: User) -> APIClient:
    c = APIClient()
    c.force_authenticate(user=view_user)
    return c


def list_ids(view_user: User, *, owner_id: str | None = None) -> list[int]:
    url = "/api/v1/ingest/batches/?unfinished=1"
    if owner_id is not None:
        url += f"&owner_id={owner_id}"
    resp = _client(view_user).get(url)
    if resp.status_code != 200:
        return {"__status__": resp.status_code}  # type: ignore[return-value]
    return [r["id"] for r in resp.json()["data"]["items"]]


def detail_status(view_user: User, pk: int) -> int:
    return _client(view_user).get(f"/api/v1/ingest/batches/{pk}/").status_code


class Rollback(Exception):
    pass


def run() -> None:
    org_id = 1

    with transaction.atomic():
        # ★ 自建账号（回滚事务内），完全自包含、可重复跑，不碰活库真人。
        def mk_user(suffix: str, role: str):
            return User._base_manager.create(
                username=f"v_ingest_scope_{suffix}", role=role, org_id=org_id,
                real_name=f"归属验收-{suffix}",
            )

        teacher_a = mk_user("teacher_a", "TEACHER")
        teacher_b = mk_user("teacher_b", "TEACHER")
        admin = mk_user("org_admin", "ORG_ADMIN")
        print(f"教师A id={teacher_a.id} / 教师B id={teacher_b.id} / 管理员 id={admin.id}")

        ba = mk_batch(org_id, teacher_a, "A-专属批次")
        bb = mk_batch(org_id, teacher_b, "B-专属批次")
        print(f"造数：批次A={ba.id} 批次B={bb.id}")

        # 1. 教师 A 列表只看自己
        a_ids = list_ids(teacher_a)
        check("教师A列表含自己的批次", ba.id in a_ids, f"a_ids={a_ids}")
        check("教师A列表不含B的批次", bb.id not in a_ids, f"a_ids={a_ids} / bb={bb.id}")

        # 2. 教师 A 详情打不开 B 的批次（404）
        st = detail_status(teacher_a, bb.id)
        check("教师A打开B批次详情被拒(404)", st == 404, f"status={st}")
        check("教师A能打开自己的批次详情",
              detail_status(teacher_a, ba.id) == 200)

        # 3. 教师 A 传 owner_id=B → 403
        r = list_ids(teacher_a, owner_id=str(teacher_b.id))
        check("教师A越权owner_id被拒(403)",
              isinstance(r, dict) and r.get("__status__") == 403, f"result={r}")

        # 4. 管理员（学校平台账户）默认只看自己、显式 owner_id 能看指定教师
        admin_default = list_ids(admin)
        check("管理员默认列表不含B的批次", bb.id not in admin_default,
              f"admin_default={admin_default} / bb={bb.id}")
        admin_ids = list_ids(admin, owner_id=str(teacher_b.id))
        check("管理员显式owner_id=B能看到B的批次", bb.id in admin_ids,
              f"admin_ids={admin_ids} / bb={bb.id}")
        check("管理员显式owner_id=B不含A的批次", ba.id not in admin_ids,
              f"admin_ids={admin_ids} / ba={ba.id}")

        # ★ 原有 raise Rollback() 已让 atomic 块回滚，但静态清理判据
        #   （verify_api_contracts 第五节）只认 set_rollback / finally。
        #   补一行显式标记，让「失败不留残留」的保证对判据也可见。
        transaction.set_rollback(True)
        raise Rollback()


if __name__ == "__main__":
    print("=" * 70)
    print("导入任务归属收窄验收 · IngestBatch owner scope")
    # ★ 连库先打印 host:port/name（V-128 铁律）
    from django.db import connection as _c
    _p = _c.settings_dict
    print(f"库: {_p.get('HOST')}:{_p.get('PORT')}/{_p.get('NAME')}")
    print("=" * 70)
    try:
        run()
    except Rollback:
        pass
    except Exception as e:
        import traceback
        traceback.print_exc()
        FAILS.append(f"脚本异常: {e!r}")
    # 事务已回滚
    print("=" * 70)
    print(f"通过 {PASS} / 失败 {len(FAILS)}")
    for f in FAILS:
        print("  ✗", f)
    sys.exit(1 if FAILS else 0)
