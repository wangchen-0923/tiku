"""把某个批次里的题组（材料 + 小题）导出成**固定夹具**。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \
    <py3.12> scripts/export_group_fixture.py --batch 4392 \
        --out scripts/fixtures/groups/case_4392_groups.json

★ 为什么要导出成文件：4392 是活库数据，行数、seq、人工修正都会漂。
  验收脚本如果直接查库，今天绿、明天红，红的原因还说不清是代码变了
  还是老师改过。导出成夹具之后，「材料是这段、小题是这 11 条」是**常量**，
  判据红了只能是我把入库段改坏了。

★ 只读：本脚本不写库，只 SELECT 后写文件。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)


def _first_filename(file_keys) -> str:
    """从 `IngestBatch.file_keys`（JSON 数组）里取第一个文件名；取不到就空串。"""
    if isinstance(file_keys, str):
        return file_keys
    if isinstance(file_keys, dict):
        return str(file_keys.get("name") or file_keys.get("filename") or "")
    if isinstance(file_keys, list):
        for k in file_keys:
            if isinstance(k, str) and k:
                return k
            if isinstance(k, dict):
                name = k.get("name") or k.get("filename")
                if name:
                    return str(name)
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--group-nos", default="",
                    help="只导这几个组号（逗号分隔）；不传=全部")
    args = ap.parse_args()

    from apps.ingest.models import IngestBatch, IngestItem

    batch = IngestBatch.objects.filter(pk=args.batch).first()
    if batch is None:
        print(f"批次 {args.batch} 不存在")
        return 2

    want = {int(x) for x in args.group_nos.split(",") if x.strip()}

    items = list(IngestItem.objects.filter(batch_id=batch.id)
                 .order_by("seq"))
    groups: list[dict] = []
    for it in items:
        raw = dict(it.raw_segment or {})
        if (raw.get("kind") or "") != "group":
            continue
        gno = raw.get("group_no")
        if want and gno not in want:
            continue
        children = [c for c in items
                    if (c.raw_segment or {}).get("parent_group_no") == gno
                    and (c.raw_segment or {}).get("kind") == "child"]
        figures = []
        for f in (raw.get("figures") or []):
            figures.append({
                "page": f.get("page"),
                "bbox": f.get("bbox"),
                "attach_point": f.get("attach_point"),
                "binding_method": f.get("binding_method"),
                "confidence": f.get("confidence"),
            })
        groups.append({
            "group_no": gno,
            "item_seq": it.seq,
            "page": raw.get("page"),
            "printed_seq": raw.get("printed_seq"),
            "group_kind": raw.get("group_kind") or raw.get("qtype"),
            "group_title": raw.get("group_title") or "",
            "material_stem": str(raw.get("stem_text") or ""),
            "material_figures": figures,
            "children": [
                {
                    "item_seq": c.seq,
                    "group_seq": (c.raw_segment or {}).get("group_seq"),
                    "qtype": (c.raw_segment or {}).get("qtype"),
                    "stem_text": str((c.raw_segment or {}).get("stem_text")
                                     or ""),
                }
                for c in children
            ],
        })

    payload = {
        "meta": {
            "batch": batch.id,
            # ★ `file_keys` 是 JSON 数组（每项一张上传文件），文件名不保证有；
            #   取不到就留空，不编一个名字出来。
            "filename": _first_filename(batch.file_keys),
            "exported_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "group_count": len(groups),
            "child_count": sum(len(g["children"]) for g in groups),
            "note": ("题组（材料 + 小题）的固定夹具。材料取自 group 项的 "
                     "`raw_segment.stem_text`，小题取自 `parent_group_no` 相同的 "
                     "child 项。**只读导出**，不含答案（该批 answer_raw 为空）。"),
        },
        "groups": groups,
    }

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"已导出 {payload['meta']['group_count']} 组 / "
          f"{payload['meta']['child_count']} 道小题 → {out}")
    for g in groups:
        print(f"  · 组 {g['group_no']}（item seq={g['item_seq']}，"
              f"第 {g['page']} 页）：{len(g['children'])} 道小题，"
              f"材料 {len(g['material_stem'])} 字")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
