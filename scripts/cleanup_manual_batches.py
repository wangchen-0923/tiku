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
from apps.media.storage import StorageError, get_backend  # noqa: E402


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
        # ★ 2026-11-09：`file_keys` 两种结构都要认（裸 id / `{asset_id, role}`）。
        #   只认裸 id 的话，新批次的源文件永远不会被这条清理脚本回收。
        from apps.ingest import filekeys as _fk

        asset_ids = set(_fk.paper_asset_ids(batch.file_keys))
        asset_ids |= set(_fk.answer_asset_ids(batch.file_keys))
        asset_ids |= set(
            IngestPage.objects.filter(batch=batch)
            .exclude(asset_id=None).values_list("asset_id", flat=True)
        )

        n_pages = IngestPage.objects.filter(batch=batch).count()
        batch.delete()
        removed = 0
        for aid in asset_ids:
            # ★★ 这里原来写的是 `Asset.objects.filter(...)` + `asset.delete()`，
            #    两处都不对，而且都不报错：
            #    ① `objects` 是默认 Manager，**看不见已软删的行** —— 上一次清理
            #       把行软删了，这次就「查不到」，于是每次都报「资源已清」，
            #       而行一直在库里（`Asset._base_manager` 数得出来）。
            #    ② `asset.delete()` 是**软删**（`Asset` 继承 `SoftDeleteModel`），
            #       而且**完全不碰存储里的对象** —— 记录看不见了，文件还在，
            #       于是每跑一次真机验收就往存储里留一份页图 + 一份 PDF。
            #    ★ 清理任务的语义是「没有这东西」，所以要硬删行 + 删对象。
            asset = Asset._base_manager.filter(pk=aid).first()
            if asset is None:
                continue
            key = asset.oss_key
            if key:
                try:
                    # 对象删失败**不阻断**记录删除（与 `MediaService.delete_asset`
                    # 同口径：留着记录只会让清理任务反复扫到它），但要说出来。
                    get_backend().delete(key)
                except StorageError as exc:
                    print(f"    ⚠ 删对象失败 key={key}: {exc}"
                          f"（记录照删；孤儿对象需人工清）")
            asset.hard_delete()
            removed += 1
        print(f"批次 {bid}：已删（页 {n_pages} 张，资源 {removed} 个）")

        # ★ 事后核对：不靠在上面那个循环里「做过就算」，按 id 再问一次
        left_assets = Asset._base_manager.filter(pk__in=asset_ids).count() if asset_ids else 0
        if left_assets:
            print(f"    ★ 残留：批次 {bid} 名下仍有 {left_assets} 个 asset 行")
            return 1
        if IngestBatch._base_manager.filter(pk=bid).exists():
            print(f"    ★ 残留：批次 {bid} 本身还在")
            return 1

    left = IngestBatch.objects.filter(purpose="MANUAL").count()
    print(f"剩余 MANUAL 批次：{left}")
    return 0


if __name__ == "__main__":
    sys.exit(main([int(x) for x in sys.argv[1:]]))
