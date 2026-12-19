"""引用契约收口验收：题目引用只锁「版本」，不再有 section / section_index。

★★ 背景（P1-32）：知识卡在迁移 0014 收口为**单段正文**后，引用里的
   `section` 恒为 `EXPLANATION`、`section_index` 恒为 0 —— 一个永远不变、
   却要在每个写入点记得传的字段。迁移 0015 删除两列，唯一键从
   `(question, entry_version, section, section_index)` 收成
   `(question, entry_version)`。

本脚本守六件事：

  C1 两列真的没了（`information_schema` + `_meta` 双查）
  C2 唯一约束就是 `(question, entry_version)`
  C3 `add_reference` 不传 section 也能建；重复调用幂等（同 id、created=False）
  C4 传旧的 `section=` 参数**直接报错**（TypeError，不是静默忽略）
  C5 `reference_trace` 返回项没有 section 键
  C6 题目「依据」区（`question_evidences`）也没有 section 键

构造数据全部在**必定回滚**的事务里；题号借活库一条（只读、只用于挂引用，
断言只看字段形状，不看那条题的既有数据）。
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

from apps.accounts.models import Role, User  # noqa: E402
from apps.common.constants import AssetKind  # noqa: E402
from apps.knowledge.entry_versions import EntryVersionService  # noqa: E402
from apps.knowledge.library_service import question_evidences  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    KnowledgeDocument,
    KnowledgeEntry,
    KnowledgeSourceBlock,
    KnowledgeNode,
    QuestionEntryRef,
    Task,
)
from apps.knowledge.services import KnowledgeEntryService  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.org.models import Org  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def main() -> int:
    print("【C1 · 两列真的没了】")
    with connection.cursor() as c:
        c.execute(
            """
            SELECT column_name FROM information_schema.columns
             WHERE table_schema='public' AND table_name='question_entry_ref'
               AND column_name IN ('section','section_index')
            """
        )
        left = [r[0] for r in c.fetchall()]
    check("数据库无 section / section_index", left == [], str(left))
    for name in ("section", "section_index"):
        try:
            QuestionEntryRef._meta.get_field(name)
            raised = False
        except FieldDoesNotExist:
            raised = True
        check(f"_meta 取不到 {name}", raised)

    print("\n【C2 · 唯一约束 = (question, entry_version)】")
    uniques = {
        tuple(sorted(c.fields))
        for c in QuestionEntryRef._meta.constraints
        if c.__class__.__name__ == "UniqueConstraint"
        and not getattr(c, "condition", None)
    }
    check("约束字段正确", ("entry_version", "question") in uniques, str(uniques))

    with transaction.atomic():
        org = Org.objects.create(name="引用契约验收机构", short_name="契约")
        course = Course.objects.create(
            org=org, name="引用契约课程", code="CIT-COURSE", kind="CUSTOM",
        )
        chapter = Chapter.objects.create(
            org=org, course=course, subject=course.code, seq=1, name="第一章")
        task = Task.objects.create(
            org=org, course=course, chapter=chapter,
            seq=1, name="任务一", code="CIT-TASK")
        node = KnowledgeNode.objects.create(
            org=org, course=course, subject=course.code, task=task,
            name="引用契约知识点", code="CIT-K1", level=4, path="CIT",
        )
        user = User.objects.create(
            username="citation-teacher", org=org,
            real_name="引用契约验收", role=Role.TEACHER,
        )
        from apps.questionbank.models import QuestionBank

        bank = QuestionBank.objects.create(
            org=org, name="引用契约题库", created_by=user,
        )
        question = Question.objects.create(
            org_id=org.pk, bank=bank, stem_text="引用契约测试题",
            type="SINGLE_CHOICE", status="DRAFT",
            source_type="AI_GENERATED", created_by_id=user.pk,
        )
        entry = KnowledgeEntryService.create_entry(
            org_id=org.pk, content="单段正文：配合公差等于孔公差加轴公差。",
            node_ids=[node.pk], title="引用契约知识卡", created_by_id=user.pk,
        )
        version = entry.versions.order_by("-version_no").first()

        print("\n【C3 · 不传 section 也能建；重复调用幂等】")
        ref1 = EntryVersionService.add_reference(
            org_id=org.pk, question_id=question.pk, entry_version_id=version.pk,
        )
        ref2 = EntryVersionService.add_reference(
            org_id=org.pk, question_id=question.pk, entry_version_id=version.pk,
        )
        check("建引用成功", ref1["version_no"] == version.version_no,
              str(ref1.get("version_no")))
        check("重复调用命中同一条", ref1["id"] == ref2["id"],
              f"{ref1['id']} vs {ref2['id']}")
        check("第二次 created=False", ref2["created"] is False,
              str(ref2.get("created")))

        print("\n【C4 · 旧参数 section= 直接报错】")
        try:
            EntryVersionService.add_reference(
                org_id=org.pk, question_id=question.pk,
                entry_version_id=version.pk, section="DEFINITION",
            )
            type_err = None
        except TypeError as exc:
            type_err = exc
        check("传 section 抛 TypeError", type_err is not None,
              "没有报错（说明被静默接受）")

        print("\n【C5 · reference_trace 无 section】")
        trace = EntryVersionService.reference_trace(org.pk, entry.pk)
        check("能查到引用", bool(trace), str(trace))
        check("追溯项没有 section 键",
              all("section" not in r and "section_index" not in r for r in trace),
              str(trace[:1]))

        print("\n【C6 · 题目依据区无 section】")
        if question is not None:
            asset = Asset.objects.create(
                org=org, kind=AssetKind.KNOWLEDGE_ATTACH,
                oss_key=f"cit/{org.pk}/doc.txt", mime="text/plain",
                byte_size=1, sha256="2" * 64,
            )
            doc = KnowledgeDocument.objects.create(
                org=org, course=course, title="引用契约资料", asset=asset,
                source_filename="cit.txt", full_text="配合公差等于孔公差加轴公差。",
            )
            block = KnowledgeSourceBlock.objects.create(
                org=org, document=doc, seq=1, revision=1,
                heading_path="第一章 > 一、配合", text="配合公差等于孔公差加轴公差。",
                char_count=14, sha256="3" * 64,
            )
            from apps.knowledge.models import KnowledgeEntryBlockRef

            # 证据归属规则要求 block 真属于被引用卡；旧夹具只造了块，没挂引用。
            KnowledgeEntryBlockRef.objects.create(
                org_id=org.pk, entry=entry, block=block, weight=1, seq=1,
            )
            EntryVersionService.add_reference(
                org_id=org.pk, question_id=question.pk,
                entry_version_id=version.pk,
                evidences=[{
                    "block_id": block.pk,
                    "evidence_quote": "配合公差等于孔公差加轴公差。",
                    "verify_state": "QUOTE_FOUND", "verify_method": "exact",
                }],
            )
            res = question_evidences(org_id=org.pk, question=question)
            items = res.get("items") or []
            check("依据区有 1 条", len(items) == 1, f"{len(items)}")
            check(
                "依据项没有 section 键",
                all("section" not in x and "section_index" not in x for x in items),
                str(list(items[0].keys()) if items else ""),
            )
            check("依据项仍带引文原文",
                  bool(items) and items[0].get("evidence_quote")
                  == "配合公差等于孔公差加轴公差。",
                  str(items[0].get("evidence_quote")) if items else "")

        transaction.set_rollback(True)

    print("\n=== PASS", PASS, "/ FAIL", FAIL, "===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
