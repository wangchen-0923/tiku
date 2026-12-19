"""P2：QuestionEntryRef 的 STALE_CARD 派生状态与待复核列表（只读真库样本）。"""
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

from django.db.models import F
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.knowledge.models import QuestionEntryRef

ok = fail = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS {label}")
    else:
        fail += 1
        print(f"  FAIL {label} {detail}")


stale_refs = list(
    QuestionEntryRef.objects.filter(is_current=True)
    .exclude(entry_version__version_no=F("entry__current_version_no"))
    .select_related("question", "entry", "entry_version").order_by("id")
)
check("real stale ref exists for read-only contract", bool(stale_refs), "no legacy ref; skip")
if stale_refs:
    r = stale_refs[0]
    admin = User._base_manager.filter(username="admin", deleted_at__isnull=True).first()
    c = APIClient(); c.force_authenticate(user=admin)
    resp = c.get(f"/api/v1/knowledge/questions/{r.question_id}/entry-refs/")
    rows = (resp.data or {}).get("data") or []
    hit = next((x for x in rows if x.get("id") == r.pk), {})
    check("entry-refs HTTP200", resp.status_code == 200, str(resp.status_code))
    check("ref explicitly marked STALE_CARD", hit.get("stale_code") == "STALE_CARD" and hit.get("is_stale") is True, str(hit))
    check("ref keeps locked version and current version separately",
          hit.get("version_no") == r.entry_version.version_no
          and hit.get("current_version_no") == r.entry.current_version_no
          and hit.get("version_no") != hit.get("current_version_no"), str(hit))
    check("version_title comes from locked version", hit.get("version_title") == r.entry_version.title)
    resp2 = c.get("/api/v1/knowledge/reviews/?kind=stale")
    items2 = (resp2.data or {}).get("data") or {}
    hits = [x for x in items2.get("items", []) if x.get("kind") == "STALE_CARD" and x.get("id") == r.pk]
    check("stale review queue HTTP200 and count present", resp2.status_code == 200 and items2.get("counts", {}).get("stale", 0) >= 1, str(resp2.status_code))
    check("stale queue item links question/card and both versions",
          bool(hits) and hits[0].get("question_id") == r.question_id
          and hits[0].get("entry_id") == r.entry_id
          and hits[0].get("ref_version_no") == r.entry_version.version_no
          and hits[0].get("current_version_no") == r.entry.current_version_no,
          str(hits[:1]))
    resp3 = c.get("/api/v1/knowledge/reviews/?kind=new")
    items3 = (resp3.data or {}).get("data") or {}
    check("legacy new queue still only NEW drafts", all(x.get("kind") == "NEW" for x in items3.get("items", [])))
print(f"PASS {ok} / FAIL {fail}")
sys.exit(0 if fail == 0 else 1)
