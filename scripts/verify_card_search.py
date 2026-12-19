"""P2：跨任务/跨知识点搜索可绑 ACTIVE 卡（标题/正文）及可见性、状态过滤。"""
from __future__ import annotations

import logging
import os
import sys
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
sys.path.insert(0, os.path.join(ROOT, "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")
import django  # noqa: E402
django.setup()
logging.disable(logging.CRITICAL)

from rest_framework.test import APIClient
from apps.accounts.models import User
from apps.knowledge.models import KnowledgeEntry

ok = fail = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1; print(f"  PASS {label}")
    else:
        fail += 1; print(f"  FAIL {label} {detail}")


admin = User._base_manager.filter(username="admin", deleted_at__isnull=True).first()
c = APIClient(); c.force_authenticate(user=admin)
entry = KnowledgeEntry.objects.filter(
    org_id=1, status="ACTIVE", deleted_at__isnull=True, visibility="ORG",
).exclude(title="").order_by("id").first()
check("active org card sample exists", entry is not None)
if entry:
    term = entry.title.strip()[:12]
    r = c.get("/api/v1/knowledge/entries/search/?q=" + quote(term) + "&limit=5")
    data = (r.data or {}).get("data") or {}
    check("search HTTP200", r.status_code == 200, str(r.status_code))
    check("search finds exact active card beyond scope", any(x.get("id") == entry.pk for x in data.get("items", [])), str(data)[:180])
    check("search result has version/id and total >= returned", data.get("total", 0) >= len(data.get("items", [])) and all(x.get("current_version_no", 0) >= 1 for x in data.get("items", [])))
    check("search only returns same-org ACTIVE entries", all(KnowledgeEntry.objects.filter(pk=x["id"], org_id=1, status="ACTIVE", deleted_at__isnull=True).exists() for x in data.get("items", [])))
    draft = KnowledgeEntry.objects.filter(org_id=1, status="DRAFT", deleted_at__isnull=True).exclude(title="").first()
    if draft:
        r2 = c.get("/api/v1/knowledge/entries/search/?q=" + quote(draft.title[:18]) + "&limit=50")
        ids = [x.get("id") for x in (((r2.data or {}).get("data") or {}).get("items") or [])]
        check("DRAFT card never appears in bindable search", draft.pk not in ids, str(ids[:10]))
    r0 = c.get("/api/v1/knowledge/entries/search/?q=")
    check("empty q returns no rows", ((r0.data or {}).get("data") or {}).get("total") == 0)
    r50 = c.get("/api/v1/knowledge/entries/search/?q=" + quote(term) + "&limit=999")
    check("limit is capped at 50", r50.status_code == 200 and len(((r50.data or {}).get("data") or {}).get("items", [])) <= 50)
print(f"PASS {ok} / FAIL {fail}")
sys.exit(0 if fail == 0 else 1)
