"""按原 id 重建批次 4392（误删恢复）。

★ 背景：2026-11-04 真机验收时，我在「未完成列表」点了第一行的「删除任务」，
  以为删的是刚上传的测试批次，实际删的是**列表第一行的 4392**
  （列表按 rank 排序：REVIEWING 排在 SEGMENTED 前）。
  `delete_batch()` 是**硬删除**（ingest_batch 无 deleted_at 列），
  IngestItem / IngestPage 随 CASCADE 一起消失。

★ 恢复依据（不猜）：
  · 内容：库里有两份同一 PDF 的新解析（4932 / 4933）。逐题比对确认
    4933 与原 4392 **同构**（54 题、同 seq、同题型、同题干、2 个组行），
    唯一差别是第 5 题那 5 张手工图。
  · 源文件：原 `file_keys=[8058]`（asset 8058 未删）→ 写回 8058，不用新上传的 8658。
  · 第 5 题 5 张手工图：asset 仍在（delete_batch 不删 asset）。
    按创建时间 13:38:50 与尺寸认出 4 张同尺寸选项图 8095–8098，
    题干图 8094（481×535，两视图）已人工看图确认。
  · 批次属性：status=REVIEWING、detected_count=52、created_at≈05:34Z
    （原值由删除前查询得到）、parse_log.filename 用原卷名。

★ 不恢复的部分（如实写进报告）：
  · 原 IngestItem 的 id / created_at / updated_at（新行是新解析产生的）；
  · 题目正文的空白差异（seq25 的换行）；
  · 原图 asset id（新解析重新上传了图，8094–8098 之外那些是新 asset）。

用法：`python scripts/restore_batch_4392.py --dry-run` / `--apply`
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.ingest.models import IngestBatch, IngestItem, IngestPage  # noqa: E402

TARGET_ID = 4392
SOURCE_ID = 4933          # 与 4392 同构的那份新解析
EXTRA_ID = 4932           # 另一份测试上传，恢复后一并删掉
ORIG_SOURCE_ASSET = 8058  # 原 file_keys[0]
ORIG_FILENAME = "机械专业理论-2022学年第一学期高三期中考试-试卷.pdf"
ORIG_CREATED = dt.datetime(2026, 11, 4, 5, 34, tzinfo=dt.timezone.utc)

# 第 5 题原来那 5 张（顺序 = 落库顺序：STEM, A, B, C, D）
MANUAL_FIGS = [
    (8094, "STEM"),
    (8095, "OPTION_A"),
    (8096, "OPTION_B"),
    (8097, "OPTION_C"),
    (8098, "OPTION_D"),
]


def counts() -> dict:
    with connection.cursor() as c:
        c.execute("select count(*) from ingest_batch where id in (4392,4932,4933)")
        nb = c.fetchone()[0]
        c.execute("select count(*) from ingest_item where batch_id in (4392,4932,4933)")
        ni = c.fetchone()[0]
        c.execute("select count(*) from ingest_page where batch_id in (4392,4932,4933)")
        npg = c.fetchone()[0]
    return {"batch": nb, "item": ni, "page": npg}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.apply == args.dry_run:
        print("二选一：--dry-run 或 --apply")
        return 2

    print("恢复前：", counts())
    src = IngestBatch.objects.filter(pk=SOURCE_ID).first()
    if src is None:
        print(f"源批次 {SOURCE_ID} 不存在，无法恢复")
        return 1
    n_items = IngestItem.objects.filter(batch=src).count()
    n_pages = IngestPage.objects.filter(batch=src).count()
    print(f"源批次 {SOURCE_ID}: status={src.status} detected={src.detected_count} "
          f"items={n_items} pages={n_pages} file_keys={src.file_keys}")
    if n_items != 54 or n_pages != 11:
        print("★ 源批次行数不对（应为 54 题 / 11 页），停止 —— 不拿半份数据去恢复")
        return 1

    if IngestBatch.objects.filter(pk=TARGET_ID).exists():
        print(f"批次 {TARGET_ID} 已存在，停止（不覆盖）")
        return 1

    if not args.apply:
        print("dry-run：将执行")
        print(f"  1) 插入 ingest_batch id={TARGET_ID}（复制 {SOURCE_ID}，"
              f"status=REVIEWING, file_keys=[{ORIG_SOURCE_ASSET}], "
              f"filename={ORIG_FILENAME}）")
        print(f"  2) ingest_item / ingest_page 的 batch_id {SOURCE_ID} → {TARGET_ID}")
        print(f"  3) 第 5 题 figures 写回 {len(MANUAL_FIGS)} 张 MANUAL："
              f"{[a for a, _ in MANUAL_FIGS]}")
        print(f"  4) 删除空壳 {SOURCE_ID} 与 {EXTRA_ID}")
        return 0

    with transaction.atomic():
        with connection.cursor() as c:
            c.execute(
                """
                insert into ingest_batch
                  (id, source_type, file_keys, status, parse_strategy,
                   detected_count, confirmed_count, parse_log, warnings,
                   created_at, completed_at, created_by_id, org_id, purpose)
                select %s, source_type, %s::jsonb, 'REVIEWING', parse_strategy,
                       detected_count, 0, parse_log, warnings,
                       %s, completed_at, created_by_id, org_id, purpose
                  from ingest_batch where id = %s
                """,
                [TARGET_ID, json.dumps([ORIG_SOURCE_ASSET]), ORIG_CREATED,
                 SOURCE_ID],
            )
            c.execute("update ingest_item set batch_id=%s where batch_id=%s",
                      [TARGET_ID, SOURCE_ID])
            c.execute("update ingest_page set batch_id=%s where batch_id=%s",
                      [TARGET_ID, SOURCE_ID])

        # parse_log.filename 改回原卷名（列表「任务名称」读的是它）
        b = IngestBatch.objects.get(pk=TARGET_ID)
        log = dict(b.parse_log or {})
        log["filename"] = ORIG_FILENAME
        b.parse_log = log
        b.save(update_fields=["parse_log"])

        # 第 5 题的 5 张手工图
        item = IngestItem.objects.filter(batch_id=TARGET_ID, seq=5).first()
        if item is None:
            raise RuntimeError("恢复后找不到 seq=5，回滚")
        seg = dict(item.raw_segment or {})
        seg["figures"] = [
            {
                "asset_id": aid,
                "page": None,
                "bbox": None,
                "bbox_px": None,
                "attach_point": point,
                "binding_method": "MANUAL",
                "binding_confidence": 1.0,
                "manual": True,
                "needs_review": False,
            }
            for aid, point in MANUAL_FIGS
        ]
        item.raw_segment = seg
        item.save(update_fields=["raw_segment", "updated_at"])

        # ① 源批次必须已清空 —— 还有题说明上面那步 update 没生效，
        #    这时删它就是二次数据事故，直接回滚。
        left = IngestItem.objects.filter(batch_id=SOURCE_ID).count()
        if left:
            raise RuntimeError(f"源批次 {SOURCE_ID} 仍剩 {left} 条题，回滚")
        IngestBatch.objects.filter(pk=SOURCE_ID).delete()

        # ② 多余的那份测试上传（4932）：它是**我这次真机验收自建的**，
        #    删它是有意的。先把它自己的行数记下来再删 ——
        #    不写死「一定 54 条」，写实际值，事后报告能对账。
        extra_items = IngestItem.objects.filter(batch_id=EXTRA_ID).count()
        extra_pages = IngestPage.objects.filter(batch_id=EXTRA_ID).count()
        print(f"删除测试批次 {EXTRA_ID}：{extra_items} 题 / {extra_pages} 页")
        IngestBatch.objects.filter(pk=EXTRA_ID).delete()

    print("恢复后：", counts())
    b = IngestBatch.objects.get(pk=TARGET_ID)
    print(f"批次 {TARGET_ID}: status={b.status} detected={b.detected_count} "
          f"items={IngestItem.objects.filter(batch=b).count()} "
          f"pages={IngestPage.objects.filter(batch=b).count()} file_keys={b.file_keys}")
    it5 = IngestItem.objects.get(batch_id=TARGET_ID, seq=5)
    print("第 5 题图：", [(f["asset_id"], f["attach_point"]) for f in it5.raw_segment["figures"]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
