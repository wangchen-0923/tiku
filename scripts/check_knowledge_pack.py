"""知识体系包 · 入库前格式校验（命令行薄壳）。

★ 26 项质检的唯一实现在 `server/apps/knowledge/pack_import_service.py`
  （`run_pack_checks` / `check_pack_text`），命令行与 Web 导入端点共用。
  本文件只负责：读文件 → 调 `check_pack_text` → 按终端格式打印。

★★ 三态口径：

    PASS  该项合格
    WARN  能入库，但产出的知识点质量或观感会打折（可用 --strict 升级为 FAIL）
    FAIL  入库会失败，或入了库就是脏数据

用法::

    python scripts/check_knowledge_pack.py <pack.json>
    python scripts/check_knowledge_pack.py <pack.json> --course-code LJCL --strict
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "server"))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

from apps.knowledge.pack_import_service import (  # noqa: E402
    PackCheckReport,
    check_pack_text,
)


def dump_report(rep: PackCheckReport, *, filename: str, pack_stats_line: str) -> None:
    width = max((len(r["code"]) for r in rep.rows), default=4) + 2
    print()
    print("=" * 78)
    print(f"知识体系包校验 · {filename}")
    print(pack_stats_line)
    print("=" * 78)
    print()
    for row in rep.rows:
        print(f"  [{row['state']}] {row['code']:<{width}} {row['detail']}")
    print()
    print(
        f"  合计 {len(rep.rows)} 项："
        f"PASS {rep.count('PASS')} / "
        f"WARN {rep.count('WARN')} / "
        f"FAIL {rep.count('FAIL')}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="知识体系包入库前校验")
    ap.add_argument("pack", help="知识体系包 JSON 路径")
    ap.add_argument("--course-code", default="LJCL",
                    help="期望的课程编码前缀（默认 LJCL）")
    ap.add_argument("--strict", action="store_true",
                    help="把 WARN 也算失败（CI 用）")
    args = ap.parse_args()

    path = Path(args.pack)
    if not path.exists():
        print(f"文件不存在：{path}")
        return 2

    try:
        raw = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        print(f"【K-01】FAIL  不是 UTF-8 文本：{exc}")
        return 1

    rep = check_pack_text(raw, expected_course_code=args.course_code, filename=path.name)
    first = rep.rows[0] if rep.rows else None

    # K-01 解析失败：保留原来的两行紧凑输出
    if first and first["code"] == "K-01" and first["state"] == "FAIL":
        print(f"【K-01】FAIL  {first['detail']}")
        print("        常见原因：尾逗号、单引号、注释、中文引号、代码围栏没删干净")
        return 1

    # K-02 缺顶层键：报告到此为止
    if first and first["code"] == "K-02" and first["state"] == "FAIL":
        rep2 = PackCheckReport()
        rep2.rows = rep.rows
        dump_report(rep2, filename=path.name, pack_stats_line="（顶层结构不完整，统计不可用）")
        return 1

    # 统计行沿用原口径：从检查报告之外重算一次结构
    from apps.knowledge.pack_import_service import pack_stats, parse_json_payload

    pack = parse_json_payload(raw, filename=path.name)
    st = pack_stats(pack)
    stats_line = (
        f"章 {st['chapters']} / 任务 {st['tasks']} / "
        f"知识点 {st['knowledge_nodes']} / 条目 {st['knowledge_entries']}"
    )

    if args.strict:
        for row in rep.rows:
            if row["state"] == "WARN":
                row["state"] = "FAIL"
                row["detail"] = f"{row['detail']}（--strict：WARN 视为 FAIL）"

    dump_report(rep, filename=path.name, pack_stats_line=stats_line)

    fails = rep.count("FAIL")
    if fails:
        print()
        print(f"  结论：不可入库（{fails} 项未通过"
              + ("，含 WARN 因 --strict" if args.strict else "") + "）")
        return 1
    print()
    print("  结论：格式合格，可入库"
          + ("（有 WARN，建议先复核）" if rep.count("WARN") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
