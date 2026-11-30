"""把「写在仓库根 `.zf-storage`」的资产文件补到服务实际读取的存储根。

★ 为什么要这个脚本（2026-11-10）：

  `LocalStorage` 曾经按 `os.getcwd()/.zf-storage` 推断根目录。服务由 `start.py`
  以 cwd=`server/` 启动，脚本习惯在仓库根执行，于是同一个 `oss_key` 落到两个目录：
  脚本写进去的图服务读不到，表现为「上传 201、读图 500 + StorageError 对象不存在」。

  根因已在 `apps/media/storage.py::_default_local_root()` 修掉（改为绝对锚定
  `BASE_DIR/.zf-storage`），本脚本负责把**已经写错位置的历史文件**补齐。

安全约定：

  · **只复制，不移动、不删除**源目录里的任何东西；
  · **不覆盖**目标端已存在的文件（大小不一致时只报警，交人工判断）；
  · 默认 dry-run，必须显式 `--apply` 才落盘；
  · 可重复执行 —— 第二次跑应当报「已齐」。

用法：

    python scripts/repair_storage_root_copy.py            # 预览
    python scripts/repair_storage_root_copy.py --apply    # 执行
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SERVER = REPO / "server"
sys.path.insert(0, str(SERVER))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

from apps.media.models import Asset  # noqa: E402


def target_root() -> Path:
    """服务实际读取的根：与 `_default_local_root()` 保持一致。"""
    raw = (os.environ.get("ZF_STORAGE_ROOT") or "").strip()
    if raw:
        return Path(raw)
    cfg = getattr(settings, "ZF_OBJECT_STORAGE", {}) or {}
    if str(cfg.get("root") or "").strip():
        return Path(cfg["root"])
    return Path(settings.BASE_DIR) / ".zf-storage"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正复制（默认只预览）")
    ap.add_argument("--source", default=str(REPO / ".zf-storage"),
                    help="历史误写目录（默认 <repo>/.zf-storage）")
    ap.add_argument("--target", default="", help="目标根（默认取服务实际使用的根）")
    ap.add_argument("--kind", default="", help="只处理某个 kind")
    args = ap.parse_args()

    src_root = Path(args.source)
    dst_root = Path(args.target) if args.target else target_root()

    print(f"[源]   {src_root}  exists={src_root.is_dir()}")
    print(f"[目标] {dst_root}  exists={dst_root.is_dir()}")
    if not src_root.is_dir():
        print("源目录不存在，没有可补的文件。")
        return 0
    if src_root.resolve() == dst_root.resolve():
        print("源与目标相同，不需要补。")
        return 0

    qs = Asset.objects.filter(deleted_at=None)
    if args.kind:
        qs = qs.filter(kind=args.kind)

    todo: list[tuple[Asset, Path, int]] = []
    already = 0
    size_conflict: list[tuple[Asset, int, int]] = []

    for a in qs.only("id", "kind", "oss_key", "byte_size").iterator():
        key = a.oss_key
        dst = dst_root / key
        if dst.is_file():
            already += 1
            continue
        src = src_root / key
        if not src.is_file():
            continue
        size = src.stat().st_size
        if a.byte_size and size != a.byte_size:
            size_conflict.append((a, a.byte_size, size))
            continue
        todo.append((a, src, size))

    total_bytes = sum(s for _, _, s in todo)
    print(f"\n目标端已有 {already} 条 / 待补 {len(todo)} 条 "
          f"/ 合计 {total_bytes / 1024 / 1024:.1f} MB")
    if size_conflict:
        print(f"★ 大小与库里 byte_size 不符、已跳过 {len(size_conflict)} 条（需人工判断）：")
        for a, want, got in size_conflict[:8]:
            print(f"    #{a.id} {a.kind} 库={want} 盘={got}  {a.oss_key}")

    if not todo:
        print("已齐，无需补。")
        return 0

    from collections import Counter

    print("按 kind：", dict(Counter(a.kind for a, _, _ in todo)))

    if not args.apply:
        print("\n（dry-run）样例：")
        for a, src, size in todo[:8]:
            print(f"    #{a.id} {a.kind:<14} {size:>9} B  {a.oss_key}")
        print("\n加 --apply 执行复制。")
        return 0

    done = failed = 0
    for a, src, size in todo:
        dst = dst_root / a.oss_key
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            if dst.stat().st_size != size:
                raise OSError("复制后大小不符")
            done += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  FAIL #{a.id} {a.oss_key}: {type(exc).__name__}: {exc}")

    print(f"\n复制完成 {done} 条，失败 {failed} 条。源目录未做任何修改。")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
