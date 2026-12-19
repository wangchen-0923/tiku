"""上传后 AI 整理 → 切块 · 真实链路回归（2026-12-05）。

用一份临时 .txt 走 HTTP 上传，验证：
  1) 上传立即返回 normalize_run_id，而不是同步切块；
   2) 后台整理完成后 normalize_status=DONE、当前修订段>0、full_text 保留原始文本；
   3) 新段长度 ≤ MAX_SECTION_CHARS；
   4) 测试资料/段/任务记录清理干净。

运行：python scripts/verify_upload_normalize.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")
os.environ.setdefault("ZF_DB_HOST", "127.0.0.1")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_DB_NAME", "zhifou")
os.environ.setdefault("ZF_DB_USER", "zhifou")
os.environ.setdefault("ZF_DB_PASSWORD", "zhifou")
os.environ.setdefault("ZF_DB_ENGINE", "postgres")

import django

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.common.models import TaskRun  # noqa: E402
from apps.knowledge.import_service import (  # noqa: E402
    MAX_SECTION_CHARS,
    Section,
    _is_heading_stack,
)
from apps.knowledge.models import (  # noqa: E402
    KnowledgeDocument,
    KnowledgeDocumentSegment,
    KnowledgeSourceBlock,
)
from apps.knowledge.segments import segments_of  # noqa: E402

PASS = FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  OK", name)
    else:
        FAIL += 1
        print("  ✗ FAIL", name, detail)


def main() -> int:
    admin = User.objects.get(username="admin")
    ac = APIClient()
    ac.force_authenticate(user=admin)
    raw = (
        "机械基础 第三章 齿轮传动\n"
        "第 1 页\n"
        "# 第一节 齿轮传动的特点\n"
        "齿轮传动能保证瞬时传动比恒定，传动效率高。\n"
        "第 2 页\n"
        "# 第二节 齿轮传动的分类\n"
        "按两轴相对位置可分为平行轴、相交轴和交错轴传动。\n"
    )
    upload = SimpleUploadedFile(
        "tmp-normalize-check.txt", raw.encode("utf-8"),
        content_type="text/plain",
    )
    resp = ac.post(
        "/api/v1/knowledge/documents/",
        {"file": upload, "title": "TMP 原文整理链路检查",
         "visibility": "ORG", "course_id": "1"},
        format="multipart",
    )
    body = resp.json()
    check("上传返回 201/200", resp.status_code in (200, 201),
          f"HTTP {resp.status_code} {body}")
    data = body.get("data") or {}
    doc_id = data.get("id")
    run_id = data.get("normalize_run_id")
    check("上传响应带 normalize_run_id", bool(run_id), str(data)[:200])
    check("上传时尚未切块", (data.get("extract") or {}).get("block_count") == 0,
          str(data.get("extract")))
    if not doc_id:
        return 1

    doc = None
    try:
        for _ in range(120):
            doc = KnowledgeDocument.objects.for_org(1).filter(pk=doc_id).first()
            if doc and doc.normalize_status in {"DONE", "FAILED"}:
                break
            time.sleep(3)
        check("整理任务到达终态", bool(doc) and doc.normalize_status == "DONE",
              f"{getattr(doc, 'normalize_status', None)}")
        if doc and doc.normalize_status == "DONE":
            # ★ 2026-12-06 起 extract_and_chunk 已停写原文块、只落知识点段。
            #   旧脚本查 KnowledgeSourceBlock 永远为 0（不是切分失败）。
            segments = segments_of(doc)
            check("整理后切出段", len(segments) >= 1, str(len(segments)))
            check("段长度均 ≤ 上限",
                  all(s.char_count <= MAX_SECTION_CHARS for s in segments),
                  str([s.char_count for s in segments]))
            check("full_text 保留原始抽取文本", "第 1 页" in (doc.full_text or ""))
            check("normalized_text 已落库", bool((doc.normalized_text or "").strip()))
            check("整理稿去掉了页眉页码",
                  "第 1 页" not in (doc.normalized_text or ""))
            # ★ 2026-12-05：切块器新增「标题栈前插」规则后，任何一次上传
            #   都不该再产出「只有标题层、没有可引用正文」的空壳块——
            #   真库曾出现 32 个（5 个真标题栈），引用压在上面等于引空。
            stacks = [
                s for s in segments
                if _is_heading_stack(Section(
                    index=s.ordinal, heading_path=s.heading_path or "",
                    text=s.text or "", chars=s.char_count))
            ]
            check("新上传不产生标题栈空壳段", not stacks,
                  str([(s.id, s.text[:30]) for s in stacks]))
    finally:
        if doc:
            KnowledgeSourceBlock._base_manager.filter(document=doc).delete()
            KnowledgeDocumentSegment.objects.filter(document=doc).delete()
            TaskRun.objects.filter(biz_id=doc.pk, kind="KNOWLEDGE_NORMALIZE").delete()
            doc.hard_delete()
            left = KnowledgeDocument._base_manager.filter(pk=doc_id).count()
            check("测试资料已清理", left == 0, f"left={left}")

    print(f"\nPASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
