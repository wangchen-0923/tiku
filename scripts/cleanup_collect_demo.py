"""清理手机采集验收留下的演示数据（自建、记 id、可重复跑）。

`capture_collect_h5.js` / `capture_phone_entry.js` 每跑一次都会在真作业上
建一个扫描批次（手机拍的卡必须挂在批次上）。这些批次不能留在库里：
它们会出现在老师的「待处理队列」里，还会被算进作业的扫描统计。

★★ 只删**清单里登记的 id**，绝不按「通道 = PHONE_H5」或「名字像测试」
   去筛库批量删——那种写法在别人也用过手机采集之后就会删到真数据。
   清单来自脚本自己 append 的 `artifacts/collect/created_batches.txt`。

用法：
    python scripts/cleanup_collect_demo.py [--dry-run]
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection, transaction  # noqa: E402

LIST = ROOT / "artifacts" / "collect" / "created_batches.txt"

#: 允许被自动删除的通道。真机采集的批次同样是 PHONE_H5，
#: 但**只有登记在清单里的 id 才会被碰**，通道只作为最后一道确认。
SAFE_CHANNELS = {"PHONE_H5", "UPLOAD"}


def main() -> int:
    dry = "--dry-run" in sys.argv
    if not LIST.exists():
        print("没有待清理清单，什么都不做")
        return 0

    ids = sorted({int(x.strip()) for x in LIST.read_text(encoding="utf-8").split()
                  if x.strip().isdigit()})
    if not ids:
        print("清单为空，什么都不做")
        return 0

    from apps.media.models import Asset
    from apps.omr.models import ScanBatch, ScanCard

    print("DB =", settings.DATABASES["default"]["HOST"],
          ":", settings.DATABASES["default"]["PORT"],
          "/", settings.DATABASES["default"]["NAME"])
    with connection.cursor() as cur:
        cur.execute("select current_database()")
        print("server says:", cur.fetchone()[0])

    removed_batches = 0
    removed_cards = 0
    removed_assets = 0
    skipped: list[tuple[int, str]] = []

    for bid in ids:
        b = ScanBatch.objects.filter(pk=bid).first()
        if b is None:
            skipped.append((bid, "已不存在"))
            continue
        if b.capture_channel not in SAFE_CHANNELS:
            skipped.append((bid, f"通道={b.capture_channel}，不像采集批次"))
            continue

        cards = list(ScanCard.objects.filter(scan_batch_id=bid))
        # ★ 判据是「识别有没有往答题记录里写过」，不是「有没有指派学生」。
        #   验收时为了验证「学号认不出就手动指派」会先指派一个人，那只是
        #   卡上的两个字段；真正会产生下游数据（Response / 分数 / 统计）的是
        #   `responses_written_at`。这一列非空的批次**一律不动**，留给人看。
        written = [c for c in cards if c.responses_written_at]
        if written:
            skipped.append((bid, f"有 {len(written)} 张卡已写答题记录，未删"))
            continue

        asset_ids = {
            aid for c in cards
            for aid in (c.raw_asset_id, c.rectified_asset_id,
                        c.display_asset_id, c.source_image_asset_id)
            if aid
        }
        print(f"批 #{bid}：卡 {len(cards)} 张，图 {len(asset_ids)} 个"
              f"（通道 {b.capture_channel}）")
        if dry:
            continue

        with transaction.atomic():
            ScanCard.objects.filter(scan_batch_id=bid).delete()
            b.delete()
            if asset_ids:
                # ★ 先删卡再删图：`raw_asset` 是 PROTECT，反过来会被挡住
                removed_assets += Asset.objects.filter(
                    pk__in=asset_ids).delete()[0]
        removed_batches += 1
        removed_cards += len(cards)

    if not dry:
        LIST.write_text("", encoding="utf-8")

    print(f"\n删除批次 {removed_batches} 个、卡 {removed_cards} 张、"
          f"图 {removed_assets} 个")
    if skipped:
        print("未处理：")
        for bid, why in skipped:
            print(f"  - #{bid}：{why}")
    if dry:
        print("（--dry-run，未实际删除）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
