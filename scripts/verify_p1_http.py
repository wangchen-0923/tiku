"""验收：独立知识库 P1 HTTP 闭环（方案第七节端点，v6.1a）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem <py3.12> scripts/verify_p1_http.py

覆盖（全部在一个会回滚的事务里，零污染活库）：
  H1  上传资料 → 落 Asset + Document + 原文块（parse_status / sha256）
  H2  资料列表按 scope_assets 收窄（教师只看自己）
  H3  visibility 切换 → DERIVED 卡级联、MANUAL 卡不动
  H4  知识点反向导航按 visibility 过滤（PERSONAL 不入他人视图）
  H5  软删资料后块软删，但 trace 仍能读到 block.text（PROTECT）
  H6  collect 不含软删块 / PERSONAL 资料（两层可见性）
  H7  标记切块错误 → FLAGGED + KnowledgeBlockFlag 行（含 flagged_by）
  H8  reextract → revision+1、旧块软删、回退提示按 sha 区分

★★ 用 transaction.atomic() + set_rollback(True)：跑完库里一条不留。
   断言全部基于本脚本自建的实体，不依赖活库计数（活库数据不能进断言）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    KnowledgeBlockFlag,
    KnowledgeDocument,
    KnowledgeEntry,
    KnowledgeEntryBlockRef,
    KnowledgeSourceBlock,
)
from apps.knowledge.services import EvidenceService  # noqa: E402

PASS = 0
FAIL = 0
ORG_ID = 1

#: ★ 2026-12-01 起上传资料必须带 course_id（知识库按课程隔离）。
#: 取本机构任意一门在用课程即可：本脚本验的是资料链路，不验课程归属。
def _course_for_doc():
    from apps.knowledge.models import Course
    c = Course.objects.filter(
        org_id=ORG_ID, deleted_at__isnull=True).order_by("id").first()
    assert c is not None, "本机构没有课程，无法上传资料"
    return c


TAG = "P1HTTP"


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def data_of(resp):
    body = resp.json() if hasattr(resp, "json") else {}
    return (body.get("data") or {}) if isinstance(body, dict) else {}


def main() -> int:
    params = connection.get_connection_params()
    print("DB", params.get("host"), params.get("port"), params.get("dbname"))
    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("  [FAIL] 必须在 PostgreSQL 上跑")
        return 2

    school = User.objects.filter(
        role=Role.ORG_ADMIN, org_id=ORG_ID, deleted_at__isnull=True).first()
    teacher = User._base_manager.filter(username=f"{TAG.lower()}_t").first()
    if teacher is None:
        teacher = User.objects.create_user(
            username=f"{TAG.lower()}_t", password="Tmp@12345678",
            real_name="P1 HTTP验收教师", role=Role.TEACHER, org_id=ORG_ID,
        )
    other = User._base_manager.filter(username=f"{TAG.lower()}_other").first()
    if other is None:
        other = User.objects.create_user(
            username=f"{TAG.lower()}_other", password="Tmp@12345678",
            real_name="另一教师", role=Role.TEACHER, org_id=ORG_ID,
        )

    tc = APIClient()
    tc.force_authenticate(user=teacher)
    oc = APIClient()
    oc.force_authenticate(user=other)

    with transaction.atomic():
        print("\n【H1 · 上传资料 → 落库 + 切块】")
        txt = (
            "# 第一章 金属材料\n"
            "金属材料的性能分为使用性能和工艺性能两大类。\n"
            "\n"
            "## 1.1 强度\n"
            "强度是指材料抵抗永久变形和断裂的能力，常用指标有屈服强度和抗拉强度。\n"
        ).encode("utf-8")
        upload = SimpleUploadedFile(
            f"{TAG}_demo.txt", txt, content_type="text/plain")
        r = tc.post("/api/v1/knowledge/documents/", {
            "file": upload, "title": f"{TAG}演示资料", "visibility": "ORG",
            "course_id": _course_for_doc().pk,
        }, format="multipart")
        d = data_of(r)
        check("H1 上传返回 201", r.status_code == 201, f"status={r.status_code}")
        doc_id = d.get("id")
        check("H1 资料已建 id", bool(doc_id), f"id={doc_id}")
        # ★ 2026-12-05：上传改为「先 AI 整理、后台切块」；本脚本在
        #   transaction.atomic() 里跑，后台任务要等提交后才启动，
        #   所以这里用同一个切块 service 完成 H1 的块断言（异步链路由
        #   verify_upload_normalize.py 单独验）。
        if d.get("normalize_run_id"):
            from apps.knowledge.library_service import KnowledgeLibraryService
            KnowledgeLibraryService.extract_and_chunk(
                org_id=ORG_ID, document_id=doc_id,
                full_text=txt.decode("utf-8"),
                raw_full_text=txt.decode("utf-8"), normalized=True,
            )
        doc = KnowledgeDocument.objects.get(pk=doc_id)
        blocks = list(KnowledgeSourceBlock.objects.filter(
            document_id=doc_id, revision=doc.current_revision,
            deleted_at__isnull=True,
        ))
        check("H1 原文块落库 >=2", len(blocks) >= 2, f"blocks={len(blocks)}")
        check("H1 full_text_sha256 写入", bool(doc.full_text_sha256))
        check("H1 parse_status=EXTRACTED",
              doc.parse_status == "EXTRACTED", doc.parse_status)

        print("\n【H2 · 列表按 scope_assets 收窄】")
        r = tc.get("/api/v1/knowledge/documents/")
        own_ids = [x["id"] for x in (r.json().get("data") or {}).get("items", [])]
        check("H2 创建者能看见自己资料", doc_id in own_ids, f"own={own_ids}")
        r = oc.get("/api/v1/knowledge/documents/")
        other_ids = [x["id"] for x in (r.json().get("data") or {}).get("items", [])]
        check("H2 另一教师看不见（scope_assets）", doc_id not in other_ids,
              f"other={other_ids}")

        print("\n【H3 · visibility 级联】")
        entry = KnowledgeEntry.objects.create(
            org_id=ORG_ID, title=f"{TAG}知识卡", content="强度是抵抗变形的能力",
            visibility="ORG", visibility_source="DERIVED", created_by=teacher,
        )
        manual = KnowledgeEntry.objects.create(
            org_id=ORG_ID, title=f"{TAG}手工卡", content="手工锁定可见",
            visibility="ORG", visibility_source="MANUAL", created_by=teacher,
        )
        KnowledgeEntryBlockRef.objects.create(
            org_id=ORG_ID, entry=entry, block=blocks[0], seq=1)
        KnowledgeEntryBlockRef.objects.create(
            org_id=ORG_ID, entry=manual, block=blocks[0], seq=1)

        r = tc.put(f"/api/v1/knowledge/documents/{doc_id}/visibility/", {
            "visibility": "PERSONAL",
        }, format="json")
        vd = data_of(r)
        entry.refresh_from_db()
        manual.refresh_from_db()
        check("H3 visibility 切换成功", r.status_code == 200)
        check("H3 DERIVED 卡级联为 PERSONAL", entry.visibility == "PERSONAL",
              entry.visibility)
        check("H3 MANUAL 卡不动", manual.visibility == "ORG", manual.visibility)

        print("\n【H4 · 反向导航按 visibility】")
        from apps.knowledge.models import KnowledgeDocumentNode, KnowledgeNode
        node = KnowledgeNode.objects.filter(org_id=ORG_ID, deleted_at__isnull=True).first()
        if node:
            KnowledgeDocumentNode.objects.create(
                org_id=ORG_ID, document=KnowledgeDocument.objects.get(pk=doc_id),
                node=node, source="TEACHER")
            r = oc.get(f"/api/v1/knowledge/nodes/{node.pk}/documents/")
            items = data_of(r).get("items", [])
            check("H4 PERSONAL 资料不入他人反向导航",
                  all(x["id"] != doc_id for x in items), f"items={len(items)}")

        print("\n【H5 · trace 软删后可读】")
        # 用 p1_slice 已有题目引用；若无则自建一个最小 ref + evidence。
        from apps.knowledge.entry_versions import EntryVersionService
        import hashlib
        question = None
        from apps.questionbank.models import Question
        question = Question.objects.filter(org_id=ORG_ID).first()
        if question and blocks:
            version = None
            from apps.knowledge.models import KnowledgeEntryVersion
            version = KnowledgeEntryVersion.objects.create(
                entry=entry, version_no=1, title=entry.title,
                content_snapshot=entry.content)
            add = EntryVersionService.add_reference(
                org_id=ORG_ID, question_id=question.pk,
                entry_version_id=version.pk,
                evidences=[{
                    "block_id": blocks[0].pk,
                    "evidence_quote": "金属材料的性能分为使用性能和工艺性能",
                    "verify_state": "QUOTE_FOUND", "verify_method": "exact",
                }],
            )
            # ★ add_reference 返回的 "id" 是 QuestionEntryRef 的 pk；
            #   QuestionEvidenceRef 的 id 在 "evidence_ids" 里。
            ev_ids = add.get("evidence_ids") or []
            check("H5 evidence 子表写入", len(ev_ids) == 1, f"ids={ev_ids}")
            from apps.knowledge.models import QuestionEvidenceRef
            ev = QuestionEvidenceRef.objects.get(pk=ev_ids[0])
            # 软删资料（块随软删）
            r = tc.delete(f"/api/v1/knowledge/documents/{doc_id}/")
            check("H5 软删资料 200", r.status_code == 200, f"status={r.status_code}")
            from apps.knowledge.services import EvidenceService as ES
            traced = ES.trace(
                type("Ctx", (), {"user": teacher, "can_read": True})(),
                question_ref_id=ev.question_ref_id,
            )
            check("H5 trace 仍读到 block.text",
                  any(x["evidence_id"] == ev.pk and x["block_text"] for x in traced),
                  f"items={len(traced)}")
            blocks[0].refresh_from_db()
            check("H5 块已软删", blocks[0].deleted_at is not None)

        print("\n【H6 · collect 两层可见性】")
        ctx = type("Ctx", (), {"user": teacher, "can_read": True})()
        # 软删资料块不应进 collect
        collected = EvidenceService.collect(ctx, [node.pk] if node else [1])
        check("H6 collect 不含软删块",
              all(x["block_id"] != blocks[0].pk for x in collected),
              f"items={len(collected)}")

        print("\n【H8 · reextract 重建】")
        # 用一个未软删的资料重建（H7 的标记也复用这份资料的块）
        r = tc.post("/api/v1/knowledge/documents/", {
            "file": SimpleUploadedFile(
                f"{TAG}_re.txt", b"# \xe7\xac\xac\xe4\xba\x8c\xe7\xab\xa0\n\xe5\x86\x85\xe5\xae\xb9A\xe3\x80\x82\n",
                content_type="text/plain"),
            "title": f"{TAG}重建资料",
            "course_id": _course_for_doc().pk,
        }, format="multipart")
        re_id = data_of(r).get("id")
        if data_of(r).get("normalize_run_id"):
            from apps.knowledge.library_service import KnowledgeLibraryService
            KnowledgeLibraryService.extract_and_chunk(
                org_id=ORG_ID, document_id=re_id,
                full_text="# 第二章\n内容A。\n",
                raw_full_text="# 第二章\n内容A。\n", normalized=True,
            )
        new_text = "# 第二章 重建\n内容已变更，这是一段全新的正文。\n"
        # ★ 2026-12-05：reextract 端点已改为「先 AI 整理、后台切块」；
        #   本脚本在事务里跑，直接调 service 验证 revision/软删/回退提示。
        from apps.knowledge.library_service import KnowledgeLibraryService
        rd = KnowledgeLibraryService.reextract_document(
            org_id=ORG_ID, document_id=re_id, full_text=new_text,
            raw_full_text=new_text, normalized=True,
        )
        check("H8 reextract 成功", bool(rd), str(rd)[:120])
        check("H8 revision=2", rd.get("revision") == 2, str(rd.get("revision")))
        check("H8 回退提示=原文内容已变更",
              rd.get("rollback_hint") == "原文内容已变更", rd.get("rollback_hint", ""))
        # ★ 用 _base_manager：默认 objects 是软删管理器（自动 isnull=True），
        #   再叠 isnull=False 恒为空——H5 用 refresh_from_db 才读得到软删字段。
        old_blocks = KnowledgeSourceBlock._base_manager.filter(
            document_id=re_id, revision=1, deleted_at__isnull=False)
        check("H8 旧块已软删", old_blocks.exists(), f"old={old_blocks.count()}")

        print("\n【H7 · 标记切块错误】（复用 H8 新资料的当前块）")
        block2 = KnowledgeSourceBlock.objects.filter(
            document_id=re_id, revision=2, deleted_at__isnull=True,
        ).order_by("-id").first()
        if block2:
            r = tc.post(f"/api/v1/knowledge/blocks/{block2.pk}/mark-segment-error/", {
                "reason": "切块边界错误：把两节切开",
            }, format="json")
            fd = data_of(r)
            block2.refresh_from_db()
            flag = KnowledgeBlockFlag.objects.filter(block=block2).first()
            check("H7 标记成功", r.status_code == 200, f"status={r.status_code}")
            check("H7 lifecycle=FLAGGED", block2.lifecycle == "FLAGGED",
                  block2.lifecycle)
            check("H7 flag 行含 flagged_by",
                  bool(flag and flag.flagged_by_id == teacher.pk))

            print("\n【H7b · 块详情含上下文与标记】")
            r = tc.get(f"/api/v1/knowledge/blocks/{block2.pk}/")
            bd = data_of(r)
            check("H7b 块详情 200", r.status_code == 200)
            check("H7b 含 flags", len(bd.get("flags", [])) >= 1,
                  f"flags={len(bd.get('flags', []))}")
            check("H7b 含 prev/next 上下文字段",
                  "prev_text" in bd and "next_text" in bd)

        # ── 代码复查补的越权/事务负例（2026-11-25）─────────────────
        print("\n【H9 · 资料详情按 scope_assets 收窄（越权读负例）】")
        # re_id 这份资料是 teacher 上传的；另一教师 Teacher 猜 id 直接 GET，
        # 旧实现只按 org 取 → 200；修复后 scope_assets 应 404。
        r = oc.get(f"/api/v1/knowledge/documents/{re_id}/")
        check("H9 他人读资料详情被拒（404）", r.status_code == 404,
              f"status={r.status_code}")
        r = tc.get(f"/api/v1/knowledge/documents/{re_id}/")
        check("H9 创建者本人可读（200）", r.status_code == 200,
              f"status={r.status_code}")

        print("\n【H10 · 标记切块错误写权限（越权写负例）】")
        if block2:
            before_lc = block2.lifecycle
            r = oc.post(f"/api/v1/knowledge/blocks/{block2.pk}/mark-segment-error/", {
                "reason": "越权标记",
            }, format="json")
            check("H10 他人标记块被拒（403）", r.status_code == 403,
                  f"status={r.status_code}")
            block2.refresh_from_db()
            check("H10 块状态未被越权篡改", block2.lifecycle == before_lc,
                  f"lifecycle={block2.lifecycle}")
            flag_cnt = KnowledgeBlockFlag.objects.filter(block=block2).count()
            check("H10 未插入越权 flag 行", flag_cnt == 1, f"flags={flag_cnt}")

        print("\n【H11 · reextract 失败整段回滚（旧块不丢）】")
        # 对 H8 那份资料用空白文本重建：应在 service 事务内整体回滚，
        # revision 仍是 2、旧 revision 块仍可读、新 revision 块未落库。
        r = tc.post(f"/api/v1/knowledge/documents/{re_id}/reextract/", {
            "text": "   \n\t  ",
        }, format="json")
        check("H11 空白重建被拒（400）", r.status_code == 400,
              f"status={r.status_code}")
        doc_re = KnowledgeDocument._base_manager.get(pk=re_id)
        check("H11 revision 未推进（仍为 2）", doc_re.current_revision == 2,
              f"rev={doc_re.current_revision}")
        alive_v2 = KnowledgeSourceBlock.objects.filter(
            document_id=re_id, revision=2, deleted_at__isnull=True)
        check("H11 旧 revision=2 块未丢", alive_v2.exists(),
              f"alive={alive_v2.count()}")

        print("\n【H12 · collect 跨机构收窄（org_id 强制）】")
        # 造一条未软删的 ORG 资料 → 块 → 知识卡 → blockref → 知识点关联，
        # 分别用「正确 org_id」「他校 org_id」「无 org_id」调 collect：
        #   · 正确 org_id  → 能取到该块（证明过滤不是恒空）
        #   · 他校 org_id  → 取不到（证明 org_id 真的在收窄）
        #   · 无 org_id    → 能取到（service 既有行为不变，P-1 判据兼容）
        from apps.knowledge.models import KnowledgeEntryNode
        r = tc.post("/api/v1/knowledge/documents/", {
            "file": SimpleUploadedFile(
                f"{TAG}_org.txt", "# 第三章 机械元件\n元件按用途分类。\n".encode("utf-8"),
                content_type="text/plain"),
            "title": f"{TAG}租户隔离资料",
            "course_id": _course_for_doc().pk,
        }, format="multipart")
        org_doc_id = data_of(r).get("id")
        if data_of(r).get("normalize_run_id"):
            from apps.knowledge.library_service import KnowledgeLibraryService
            KnowledgeLibraryService.extract_and_chunk(
                org_id=ORG_ID, document_id=org_doc_id,
                full_text="# 第三章 机械元件\n元件按用途分类。\n",
                raw_full_text="# 第三章 机械元件\n元件按用途分类。\n",
                normalized=True,
            )
        org_block = KnowledgeSourceBlock.objects.filter(
            document_id=org_doc_id, deleted_at__isnull=True).order_by("seq").first()
        org_entry = KnowledgeEntry.objects.create(
            org_id=ORG_ID, title=f"{TAG}租户隔离卡", content="机械元件",
            visibility="ORG", visibility_source="DERIVED", created_by=teacher)
        KnowledgeEntryBlockRef.objects.create(
            org_id=ORG_ID, entry=org_entry, block=org_block, seq=1)
        org_node = KnowledgeNode.objects.filter(
            org_id=ORG_ID, deleted_at__isnull=True).first()
        if org_node and org_block:
            KnowledgeEntryNode.objects.create(
                org_id=ORG_ID, entry=org_entry, node=org_node)
        node_ids12 = [org_node.pk] if org_node else []

        def _collect(org: int | None) -> list:
            attrs = {"user": teacher, "can_read": True}
            if org is not None:
                attrs["org_id"] = org
            return EvidenceService.collect(
                type("Ctx", (), attrs)(), node_ids12)

        right = _collect(ORG_ID)
        wrong = _collect(999999)
        none_org = _collect(None)
        check("H12 正确 org_id 能取到本机构块",
              any(x["block_id"] == org_block.pk for x in right),
              f"items={len(right)}")
        check("H12 他校 org_id 取不到本机构块（跨校阻断）",
              all(x["block_id"] != org_block.pk for x in wrong),
              f"items={len(wrong)}")
        check("H12 无 org_id 行为不变（P-1 兼容）",
              any(x["block_id"] == org_block.pk for x in none_org),
              f"items={len(none_org)}")
        # ★ 必须走 HTTP 端点：H12 前半段直调 service，抓不到视图层
        #   「ctx 用了未定义的 org_id」这类 NameError（真实 500，test client 才复现）。
        if node_ids12:
            r = tc.get(
                f"/api/v1/knowledge/evidence/collect/?node_ids={node_ids12[0]}")
            check("H12 HTTP collect 端点 200（org_id 已注入）",
                  r.status_code == 200,
                  f"status={r.status_code} body={r.content[:120]!r}")

        print("\n[rollback] P1 HTTP 造数已回滚，活库未污染")
        transaction.set_rollback(True)

    print("\n" + "=" * 60)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
