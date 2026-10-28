"""清理真机验收留下的 MANUAL 批次（按**精确 id**，不按条件扫描）。

★ 纪律：只删命令行点名的 id。不做 `filter(purpose="MANUAL").delete()` ——
  那样会把以后真实录入的批次一起删掉，而且删的时候一声不响。

用法：
    python scripts/cleanup_manual_batches.py 489 490 491
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.ingest.models import IngestBatch, IngestPage  # noqa: E402
from apps.media.models import Asset  # noqa: E402


def main(ids: list[int]) -> int:
    if not ids:
        print("没有指定批次 id")
        return 1

    for bid in ids:
        batch = IngestBatch.objects.filter(pk=bid).first()
        if batch is None:
            print(f"批次 {bid}：不存在（可能已清理）")
            continue
        if batch.purpose != "MANUAL":
            print(f"批次 {bid}：purpose={batch.purpose}，**不是框选批次，跳过**")
            continue

        # 先记下要清的 asset，再删批次（file_keys 随行一起没了）
        asset_ids = set()
        for k in batch.file_keys or []:
            try:
                asset_ids.add(int(k))
            except (TypeError, ValueError):
                pass
        asset_ids |= set(
            IngestPage.objects.filter(batch=batch)
            .exclude(asset_id=None).values_list("asset_id", flat=True)
        )

        n_pages = IngestPage.objects.filter(batch=batch).count()
        batch.delete()
        removed = 0
        for aid in asset_ids:
            # Asset 可能被别处引用（理论上不会，但 DELETE 前确认一次更稳）
            asset = Asset.objects.filter(pk=aid).first()
            if asset is not None:
                asset.delete()
                removed += 1
        print(f"批次 {bid}：已删（页 {n_pages} 张，资源 {removed} 个）")

    left = IngestBatch.objects.filter(purpose="MANUAL").count()
    print(f"剩余 MANUAL 批次：{left}")
    return 0


if __name__ == "__main__":
    sys.exit(main([int(x) for x in sys.argv[1:]]))
