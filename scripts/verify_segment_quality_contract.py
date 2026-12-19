"""P1 第一刀：文档质量体检只读段，结果与 1222 段逐段重算一致。"""
from __future__ import annotations

import logging
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")
import django  # noqa: E402
django.setup()
logging.disable(logging.CRITICAL)

from collections import Counter
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.knowledge.block_scan import scan_block
from apps.knowledge.models import KnowledgeDocumentSegment

ok = fail = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS {name}")
    else:
        fail += 1
        print(f"  FAIL {name} {detail}")


user = User._base_manager.filter(username="admin", deleted_at__isnull=True).first()
check("admin exists", user is not None)
client = APIClient()
client.force_authenticate(user=user)
seen = 0
for doc_id in (322, 323):
    segs = list(KnowledgeDocumentSegment.objects.filter(document_id=doc_id).order_by("ordinal"))
    if not segs:
        check(f"doc{doc_id} has segments", False)
        continue
    seen += len(segs)
    expected = Counter()
    expected_defects = expected_info = 0
    detail_by_id = {}
    for seg in segs:
        grade, defects, _ = scan_block(seg.text)
        expected[grade] += 1
        if defects:
            expected_defects += 1
            if all(d.get("code") == "TAIL" for d in defects):
                expected_info += 1
            detail_by_id[seg.pk] = (grade, [d.get("code") for d in defects])
    r = client.get(f"/api/v1/knowledge/documents/{doc_id}/quality/")
    data = (r.data or {}).get("data") or {}
    check(f"doc{doc_id} quality HTTP200", r.status_code == 200, str(r.status_code))
    check(f"doc{doc_id} uses segment contract", data.get("segments") == len(segs) and "blocks" not in data)
    expected_dist = {g: expected.get(g, 0) for g in ("A", "B", "C")}
    check(f"doc{doc_id} grade_dist matches all segments", data.get("grade_dist") == expected_dist, str(data.get("grade_dist")))
    check(f"doc{doc_id} defect count matches", data.get("defect_segments") == expected_defects)
    check(f"doc{doc_id} degraded count matches", data.get("degraded_segments") == expected.get("B", 0) + expected.get("C", 0))
    check(f"doc{doc_id} info count matches", data.get("info_segments") == expected_info)
    raw = data.get("items") or []
    check(f"doc{doc_id} item shape is segment-based", all("segment_id" in x and "ordinal" in x and "heading_path" in x for x in raw))
    bad = [x["segment_id"] for x in raw if detail_by_id.get(x["segment_id"], (None, []))[0] != x["grade"] or detail_by_id.get(x["segment_id"], (None, []))[1] != [d.get("code") for d in x.get("defects", [])]]
    check(f"doc{doc_id} returned defect details match recompute", not bad, str(bad[:5]))

print(f"segments checked across normalized books: {seen}")
check("covered normalized books' 1135 segments", seen == 1135, str(seen))
print(f"PASS {ok} / FAIL {fail}")
sys.exit(0 if fail == 0 else 1)
