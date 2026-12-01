"""知识卡「单段正文」收口验收（P3 · 2026-12-01）。

★★ 背景：`KnowledgeEntry.structure` / `KnowledgeEntryVersion.structure`
   已物理删除（迁移 `knowledge/0014`）。删前核过真库：3255 条条目的
   六段只有 `explanation` 且与 `content` 逐字相同 → 零信息损失。

本脚本守四件事：

  1. **列真的没了**：`information_schema` 里两表都没有 `structure`；
     两个模型的 `_meta.get_field("structure")` 抛 `FieldError`。
  2. **存量的正文没丢**：在用条目 `content` 全非空、版本 `content_snapshot`
     全非空（这是删列的**前提**，不是装饰断言）。
  3. **写入口已收口**：`PATCH`/`POST` 传 `structure` → 400 且带
     `removed_fields`（不是静默丢弃）；服务层同样拒绝。
  4. **单段口径贯通**：建卡 → v1 快照 == content；改正文 → v2，v1 不变；
     读序列化器 / 版本列表 / `read_current` / 审计快照都只有 `content`；
     多块对照仍能按 `block_refs` 取到原文。

构造数据全部在**必定回滚**的事务里自建（记 id、不碰既有行）。
块绑定一项若库里没有任何原文块，显式 SKIP 并写原因（不拿 `check(True)` 顶替）。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"
os.environ.pop("ZF_DB_ENGINE", None)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.core.exceptions import FieldDoesNotExist  # noqa: E402
from django.db import connection, transaction  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.common.exceptions import ZfError  # noqa: E402
from apps.common.constants import AssetKind  # noqa: E402
from apps.knowledge.entry_versions import EntryVersionService  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    KnowledgeDocument,
    KnowledgeEntry,
    KnowledgeEntryVersion,
    KnowledgeNode,
    KnowledgeSourceBlock,
    Task,
)
from apps.media.models import Asset  # noqa: E402
from apps.knowledge.serializers import (  # noqa: E402
    EntryCreateSerializer,
    EntryUpdateSerializer,
    KnowledgeEntrySerializer,
)
from apps.knowledge.services import KnowledgeEntryService  # noqa: E402
from apps.org.models import Org  # noqa: E402

PASS = 0
FAIL = 0
SKIP = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def skip(name: str, reason: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  SKIP {name}  —— {reason}")


def main() -> int:
    print("【S1 · 列与字段真的没了】")
    with connection.cursor() as c:
        c.execute(
            """
            SELECT table_name, column_name
              FROM information_schema.columns
             WHERE table_schema = 'public'
               AND column_name = 'structure'
               AND table_name IN ('knowledge_entry', 'knowledge_entry_version')
            """
        )
        left = c.fetchall()
    check("数据库里两张表都没有 structure 列", left == [], str(left))
    for model, label in (
        (KnowledgeEntry, "KnowledgeEntry"),
        (KnowledgeEntryVersion, "KnowledgeEntryVersion"),
    ):
        try:
            model._meta.get_field("structure")
            raised = False
        except FieldDoesNotExist:
            raised = True
        check(f"{label}._meta 里取不到 structure（FieldDoesNotExist）", raised)

    print("\n【S2 · 存量正文没丢】")
    empty_content = KnowledgeEntry.objects.filter(
        deleted_at__isnull=True, content="",
    ).count()
    empty_snap = KnowledgeEntryVersion.objects.filter(content_snapshot="").count()
    check("在用条目 content 全非空", empty_content == 0, f"{empty_content} 条空")
    check("版本 content_snapshot 全非空", empty_snap == 0, f"{empty_snap} 条空")

    print("\n【S3 · 单段口径：建卡 → 改版】")
    with transaction.atomic():
        org = Org.objects.create(name="P0单段验收机构", short_name="P0单段")
        course = Course.objects.create(
            org=org, name="P0单段验收课程", code="P0SEG-COURSE", kind="CUSTOM",
        )
        chapter = Chapter.objects.create(
            org=org, course=course, subject=course.code, seq=1, name="第一章",
        )
        task = Task.objects.create(
            org=org, course=course, chapter=chapter,
            seq=1, name="任务一", code="P0SEG-TASK",
        )
        node = KnowledgeNode.objects.create(
            org=org, course=course, subject=course.code, task=task,
            name="单段知识点", code="P0SEG-NODE", level=4, path="P0SEG",
        )
        user, _ = User.objects.get_or_create(
            username="p0seg-teacher",
            defaults={"org": org, "real_name": "P0单段验收", "role": "TEACHER"},
        )

        entry = KnowledgeEntryService.create_entry(
            org_id=org.pk, content="原始正文", node_ids=[node.pk],
            title="单段验收条目", created_by_id=user.pk,
        )
        v1 = KnowledgeEntryVersion.objects.filter(
            entry=entry, version_no=1,
        ).first()
        check("建卡即建 v1", v1 is not None, "无 v1")
        check("v1 快照 == 正文", v1.content_snapshot == "原始正文",
              repr(v1.content_snapshot))
        check("条目正文 == 原始正文", entry.content == "原始正文", repr(entry.content))

        KnowledgeEntryService.update_entry(
            org_id=org.pk, entry_id=entry.pk,
            payload={"content": "改后的正文", "change_note": "验收改版"},
            operator_id=user.pk,
        )
        entry.refresh_from_db()
        v1.refresh_from_db()
        v2 = KnowledgeEntryVersion.objects.filter(
            entry=entry, version_no=2,
        ).first()
        check("改正文生成 v2", v2 is not None, "无 v2")
        check("v1 快照不被改写", v1.content_snapshot == "原始正文",
              repr(v1.content_snapshot))
        check("v2 快照是新正文", v2.content_snapshot == "改后的正文",
              repr(v2.content_snapshot))
        check("条目正文已更新", entry.content == "改后的正文", repr(entry.content))

        print("\n【S4 · structure 入口已关（不静默丢）】")
        # ① 服务层
        try:
            KnowledgeEntryService.update_entry(
                org_id=org.pk, entry_id=entry.pk,
                payload={"structure": {"definition": "x"}},
                operator_id=user.pk,
            )
            svc_err = None
        except ZfError as exc:
            svc_err = exc
        check("服务层拒绝 structure", svc_err is not None, "没有报错")
        check(
            "服务层错误带 removed_fields",
            bool(svc_err) and (svc_err.extra or {}).get("removed_fields") == ["structure"],
            str(getattr(svc_err, "extra", None)),
        )

        # ② 更新序列化器
        ser_u = EntryUpdateSerializer(
            data={"structure": {"definition": "x"}}, partial=True,
        )
        ok_u = ser_u.is_valid()
        err_u = ser_u.errors.get("structure") if not ok_u else None
        check("PATCH 序列化器拒绝 structure", not ok_u, str(ser_u.errors))
        check(
            "PATCH 报错说明「已下线」",
            bool(err_u) and "下线" in str(err_u),
            str(err_u),
        )

        # ③ 创建序列化器：必须 400，且**不留条目**
        before = KnowledgeEntry.objects.filter(org_id=org.pk).count()
        ser_c = EntryCreateSerializer(
            data={
                "title": "带六段的新卡", "node_ids": [node.pk],
                "structure": {"definition": "x"},
            },
        )
        ok_c = ser_c.is_valid()
        after = KnowledgeEntry.objects.filter(org_id=org.pk).count()
        check("POST 序列化器拒绝 structure", not ok_c, str(ser_c.errors))
        check("被拒的创建没有落库", before == after, f"{before} -> {after}")

        print("\n【S5 · 读接口只有 content】")
        data = KnowledgeEntrySerializer(entry).data
        check("条目序列化不含 structure", "structure" not in data, str(list(data)))
        check("条目序列化含 content", data.get("content") == "改后的正文",
              repr(data.get("content")))
        versions = EntryVersionService.version_history(org.pk, entry.pk)
        check("版本列表非空", len(versions) == 2, f"{len(versions)}")
        check(
            "版本项只有 content、没有 structure",
            all("structure" not in v and "content" in v for v in versions),
            str(versions[:1]),
        )
        current = EntryVersionService.read_current(org.pk, entry.pk)
        check("read_current 不含 structure", "structure" not in current,
              str(list(current)))
        check("read_current 的 content 是当前正文",
              current.get("content") == "改后的正文", repr(current.get("content")))
        snap = KnowledgeEntryService.entry_snapshot(entry)
        check("审计快照不含 structure", "structure" not in snap, str(list(snap)))

        print("\n【S6 · 多块对照仍可取到原文】")
        # ★ 自建资产/资料/块（全在本事务里，随后回滚）：
        #   不拿活库的块来绑 —— 那样会掩盖「跨机构绑定」一类问题。
        asset = Asset.objects.create(
            org=org, kind=AssetKind.KNOWLEDGE_ATTACH,
            oss_key=f"p0seg/{org.pk}/doc.docx",
            mime="application/vnd.openxmlformats-officedocument"
                 ".wordprocessingml.document",
            byte_size=1, sha256="0" * 64,
        )
        document = KnowledgeDocument.objects.create(
            org=org, course=course, title="单段验收资料", asset=asset,
            source_filename="p0seg.docx", full_text="第一块原文",
        )
        block = KnowledgeSourceBlock.objects.create(
            org=org, document=document, seq=1, revision=1,
            heading_path="任务一 > 一、验收小节", text="第一块原文",
            char_count=5, sha256="1" * 64,
        )
        KnowledgeEntryService.set_entry_blocks(
            org_id=org.pk, entry=entry, block_ids=[block.pk],
        )
        entry.refresh_from_db()
        refs = KnowledgeEntrySerializer(entry).data["block_refs"]
        check("block_refs 绑到 1 块", len(refs) == 1, f"{len(refs)}")
        check(
            "block_refs 的原文与块一致",
            bool(refs) and refs[0]["text"] == block.text,
            "文本不一致",
        )

        # ★ 反向判据：拿别的机构 id 调绑定 → 400，不静默写跨机构行
        try:
            KnowledgeEntryService.set_entry_blocks(
                org_id=block.org_id + 999, entry=entry, block_ids=[block.pk],
            )
            cross_err = None
        except ZfError as exc:
            cross_err = exc
        check("跨机构绑定被拒", cross_err is not None, "没有报错")

        transaction.set_rollback(True)

    print("\n=== PASS", PASS, "/ FAIL", FAIL, "/ SKIP", SKIP, "===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
