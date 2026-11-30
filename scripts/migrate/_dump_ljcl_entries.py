# -*- coding: utf-8 -*-
"""把《零件测量》知识体系包按章导出为纯文本，供逐条通读。

    python scripts/migrate/_dump_ljcl_entries.py [--pack <路径>] [--out-dir .logs]

输出：`.logs/ljcl_ch1.txt … ljcl_ch6.txt`，每行 `序号<TAB>条目正文`，
上方是 `### 编码 知识点名` 与 `## T0X 任务名` 分隔，便于人工核对。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", default="docs/教材/零件测量-知识体系包.json")
    ap.add_argument("--out-dir", default=".logs")
    args = ap.parse_args()

    data = json.loads(Path(args.pack).read_text(encoding="utf-8"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    tot_k = tot_e = 0
    for ch in data["chapters"]:
        lines = [f"### 第{ch['seq']}章 {ch['name']}"]
        for t in ch["tasks"]:
            lines.append(f"## T{t['seq']:02d} {t['name']}")
            for k in t["knowledge"]:
                lines.append(f"### {k['code']} {k['name']}")
                for i, e in enumerate(k["entries"]):
                    lines.append(f"{i}\t{e}")
                tot_k += 1
                tot_e += len(k["entries"])
        p = out_dir / f"ljcl_ch{ch['seq']}.txt"
        p.write_text("\n".join(lines), encoding="utf-8")
        print(f"{p}  {len(lines)} 行")

    print(f"合计 {tot_k} 个知识点 / {tot_e} 条条目")
    return 0


if __name__ == "__main__":
    sys.exit(main())
