"""方案 A · 分章精简 JSON 合并、质检与幂等入库（命令行入口）。

★ 清洗 / 合并 / 自动编码 / 26 项质检 / 幂等写库的**唯一实现**在
  `server/apps/knowledge/pack_import_service.py`，Web 导入端点与本脚本共用。
  本文件只保留命令行参数、DB 端口守卫与终端输出。

用法::

    python scripts/import_course_pack.py --input docs/某课程 --major-code JX01
    python scripts/import_course_pack.py --input docs/某课程 --major-code JX01 --export-review review.md
    python scripts/import_course_pack.py --input docs/某课程 --major-code JX01 --apply
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PY = sys.executable

sys.path.insert(0, str(HERE))
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

# ★ 兼容 re-export：既有验收脚本 `verify_import_course_pack.py` 从本模块取这些名字
from apps.knowledge.pack_import_service import (  # noqa: E402,F401
    PackFormatError,
    clean_json_text,
    export_review_markdown,
    import_pack_to_db,
    merge_folder_to_pack,
    pack_stats,
    parse_json_file,
)


def run_pack_check(pack_path: Path, course_code: str, strict: bool = False) -> int:
    """调用 `scripts/check_knowledge_pack.py` 执行 26 项质检。"""
    cmd = [PY, str(HERE / "check_knowledge_pack.py"), str(pack_path), "--course-code", course_code]
    if strict:
        cmd.append("--strict")
    proc = subprocess.run(cmd, check=False)
    return proc.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="方案 A：教研分章 JSON 合并、质检与幂等入库")
    ap.add_argument("--input", required=True, help="分章 JSON 文件夹或已合并的 JSON 文件")
    ap.add_argument("--out-pack", default="", help="合并输出的标准 JSON 路径")
    ap.add_argument("--export-review", default="", help="可选：导出终审 Markdown 清单路径")
    ap.add_argument("--strict", action="store_true", help="质检将 WARN 也视为 FAIL")
    ap.add_argument("--org-id", type=int, default=1)
    ap.add_argument("--major-code", default="", help="所属专业编码（如 JX01）")
    ap.add_argument("--owner-id", type=int, default=None)
    ap.add_argument("--kind", choices=["PUBLIC", "PERSONAL"], default="PUBLIC")
    ap.add_argument("--apply", action="store_true", help="真正写入数据库（默认仅预检）")
    args = ap.parse_args()

    inp = Path(args.input).resolve()
    if not inp.exists():
        print(f"输入路径不存在：{inp}")
        return 2

    try:
        if inp.is_dir():
            pack, _ = merge_folder_to_pack(inp)
            cc = pack["course"]["code"]
            out_pack = Path(args.out_pack) if args.out_pack else (inp / f"{cc}-知识体系包.json")
            out_pack.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"已合并分章 JSON -> {out_pack}")
        else:
            pack = parse_json_file(inp)
            out_pack = inp
    except PackFormatError as exc:
        print(f"解析/合并失败：{exc}")
        return 2

    cc = str((pack.get("course") or {}).get("code") or "")
    rc = run_pack_check(out_pack, course_code=cc, strict=args.strict)
    if rc != 0:
        print("质检未通过，已中止后续步骤。")
        return rc

    if args.export_review:
        rev = Path(args.export_review)
        export_review_markdown(pack, rev)
        print(f"已导出终审清单 -> {rev}")

    if not args.apply:
        print("当前为 --dry-run 预检模式，未写入数据库。确认无误后加 --apply 执行入库。")
        return 0

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    os.environ.setdefault("ZF_DB_PORT", "15433")
    os.environ.setdefault("ZF_CACHE", "locmem")
    import django
    django.setup()

    # ★ 本机脚本的数据库守卫：只在命令行入口做，不污染共享服务（云端走 5432/其它端口）
    from django.db import connection

    cfg = connection.settings_dict
    print(f"DB CHECK: {cfg.get('HOST')}:{cfg.get('PORT')}/{cfg.get('NAME')} ({cfg.get('ENGINE')})")
    if "postgresql" in str(cfg.get("ENGINE")) and str(cfg.get("PORT")) != "15433":
        raise RuntimeError(f"禁止连接非 15433 端口的 PostgreSQL（当前 {cfg.get('PORT')}）")

    stats = import_pack_to_db(
        pack,
        org_id=args.org_id,
        major_code=args.major_code or None,
        owner_id=args.owner_id,
        kind=args.kind,
    )
    print("入库完成：", json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
