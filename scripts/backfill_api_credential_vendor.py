"""存量 API Key 的 vendor 回填报告 / 执行（配套迁移 billing.0003）。

用法：
    python scripts/backfill_api_credential_vendor.py --dry-run   # 只出报告
    python scripts/backfill_api_credential_vendor.py             # 真跑（幂等）

★ 与迁移共用同一份规则（apps.billing.vendor_backfill），不写第二套判定。
  真跑之前先 --dry-run：三张表（命中 / 失效 / 重复）都要人看过再动。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.billing.models import ApiCredential  # noqa: E402
from apps.billing.vendor_backfill import backfill_queryset  # noqa: E402


def main() -> int:
    dry = "--dry-run" in sys.argv
    result = backfill_queryset(ApiCredential, apply=not dry)
    stats, rows = result["stats"], result["rows"]

    print(f"模式：{'dry-run（未写库）' if dry else '真跑（已写库）'}")
    print(
        f"命中 {stats['matched']} · 失效 {stats['invalid']} · "
        f"重复 {stats['duplicates']} · 自建缺模型 {stats['custom_missing_model']} · "
        f"已回填跳过 {stats['untouched']}"
    )
    print("-" * 72)
    for r in rows:
        to = r["vendor"] or "（保持空串 → 失效）"
        print(
            f"#{r['id']} provider={r['provider']!r} → vendor={to} "
            f"[{r['action']}] {r['note']}"
        )
    print("-" * 72)
    if not rows:
        print("没有待回填的行（vendor 全部非空或表为空）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
