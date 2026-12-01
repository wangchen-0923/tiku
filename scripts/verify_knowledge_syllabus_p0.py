"""知识体系升级 P0 专项回归（考纲 / 版本 / 批量打标 / 章节交叉）。

★★ 所有构造数据都在一个必定回滚的事务里自建（记 id、不碰活库既有数据），
   脚本结束 `set_rollback(True)` —— 不新增任何持久行。

覆盖判据（对应交互设计稿第九节）：
  1. 版本快照：改条目生成 v2，v1 不可变
  2. 只读闸①：考纲标签在知识点页改/删 → 400
  3. 只读闸②：批量打标混考纲标签 → 400 + 违规 id
  4. 批量增量：加标签不覆盖未提及的标签；满 8 跳过计数
  5. 复制幂等：同一人复制同一预置只建一次
  6. 章节派生：chapter_ids → task_ids，与 node/tag 取交集
  7. 空集保护：空章节 → 0 题，不退化全库
  8. 门禁取消：check_kb_gate 恒放行，warning 软提示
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

from django.db import transaction  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ai.orchestrator import AIOrchestrator  # noqa: E402
from apps.common.exceptions import ZfError  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    ExamSyllabus,
    KnowledgeEntry,
    KnowledgeEntryVersion,
    KnowledgeNode,
    KnowledgeTag,
    QuestionEntryRef,
    Task,
)
from apps.knowledge.services import KnowledgeEntryService  # noqa: E402
from apps.knowledge.syllabus import ExamSyllabusService  # noqa: E402
from apps.knowledge.tags import KnowledgeTagService  # noqa: E402
from apps.org.models import Org  # noqa: E402
from apps.questionbank.selectors import QuestionSelector  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


@transaction.atomic
def run() -> None:
    org = Org.objects.first()
    user = User.objects.filter(org_id=org.pk).first()
    assert org and user, "需要机构与教师账号"

    course = Course.objects.create(
        org=org, name="P0验证课程", code="P0V-COURSE", created_by=user,
    )
    chapter = Chapter.objects.create(
        org=org, course=course, name="P0验证章", seq=99, created_by=user,
    )
    task = Task.objects.create(
        org=org, chapter=chapter, course=course,
        name="P0验证任务", seq=99, created_by=user,
    )
    node = KnowledgeNode.objects.create(
        org=org, course=course, task=task, name="P0验证知识点",
        code="P0V-NODE", created_by=user,
    )

    print("\n[1] 版本快照")
    entry = KnowledgeEntryService.create_entry(
        org_id=org.pk, content="原始解释内容", node_ids=[node.pk],
        title="P0验证条目", created_by_id=user.pk,
    )
    v1 = KnowledgeEntryVersion.objects.filter(entry=entry).order_by("version_no").first()
    check("创建即建 v1", v1 is not None and v1.version_no == 1)
    # ★ 2026-12-01：六段已删，版本正文只看 content_snapshot。
    check("v1 正文快照 == 原始内容", v1.content_snapshot == "原始解释内容",
          str(v1.content_snapshot))
    KnowledgeEntryService.update_entry(
        org_id=org.pk, entry_id=entry.pk,
        payload={"content": "改后的内容", "change_note": "测试改版"},
        operator_id=user.pk,
    )
    v2 = KnowledgeEntryVersion.objects.filter(entry=entry).order_by("-version_no").first()
    v1.refresh_from_db()
    check("编辑生成 v2", v2.version_no == 2, f"got {v2.version_no}")
    check("v1 不被改写", v1.content_snapshot == "原始解释内容",
          str(v1.content_snapshot))
    check("v2 是新内容", v2.content_snapshot == "改后的内容",
          str(v2.content_snapshot))

    print("\n[2] 只读闸①：考纲标签在知识点页改/删")
    preset_tag = KnowledgeTag.objects.create(
        org=None, created_by=None, name="P0预置标签",
        origin="SYLLABUS_PUBLIC", is_preset=True,
    )
    try:
        KnowledgeTagService.update_tag(org.pk, user, preset_tag.pk, name="改名")
        check("预置标签改名被拒", False, "竟然通过")
    except ZfError:
        check("预置标签改名被拒", True)
    try:
        KnowledgeTagService.delete_tag(org.pk, user, preset_tag.pk)
        check("预置标签删除被拒", False, "竟然通过")
    except ZfError:
        check("预置标签删除被拒", True)

    print("\n[3] 只读闸②：批量打标混考纲标签")
    personal = KnowledgeTagService.create_tag(org.pk, user, name="P0重点")
    try:
        KnowledgeTagService.bulk_apply_tags(
            org.pk, user, [node.pk], add_tag_ids=[personal["id"], preset_tag.pk])
        check("批量混考纲标签被拒", False, "竟然通过")
    except ZfError as e:
        check("批量混考纲标签被拒",
              preset_tag.pk in (e.extra or {}).get("violating_tag_ids", []),
              str(e.extra))

    print("\n[4] 批量增量：不覆盖未提及的标签")
    KnowledgeTagService.set_node_tags(org.pk, user, node.pk, [personal["id"]])
    other = KnowledgeTagService.create_tag(org.pk, user, name="P0易错")
    KnowledgeTagService.bulk_apply_tags(
        org.pk, user, [node.pk], add_tag_ids=[other["id"]])
    tags_now = KnowledgeTagService.tags_of_nodes(org.pk, [node.pk], user=user)[node.pk]
    ids_now = {t["id"] for t in tags_now}
    check("批量加标签保留已有",
          personal["id"] in ids_now and other["id"] in ids_now, str(ids_now))

    print("\n[5] 复制幂等")
    preset = ExamSyllabus.objects.create(
        org=None, created_by=None, name="P0高考考纲", code="P0V-GK",
        kind="PUBLIC_PRESET", status="PUBLISHED", tag=preset_tag,
    )
    r1 = ExamSyllabusService.copy_preset(org.pk, user, preset.pk)
    r2 = ExamSyllabusService.copy_preset(org.pk, user, preset.pk)
    check("复制两次同一副本", r1["id"] == r2["id"])
    check("第二次标记幂等", r2["idempotent"] is True)
    copy = ExamSyllabus.objects.get(pk=r1["id"])
    check("副本血缘正确", copy.source_id == preset.pk)
    check("副本标签独立", copy.tag_id != preset_tag.pk)

    print("\n[6] 章节派生 + 交集 + 空集保护")
    # 无题场景：任何维度都不应退化全库
    whole = QuestionSelector.usable_for_paper(org.pk).count()
    check("全库非空（对照）", whole > 0, f"whole={whole}")
    by_empty_chapter = QuestionSelector.usable_for_paper(
        org.pk, chapter_ids=[999999]).count()
    check("空章节返回 0 题", by_empty_chapter == 0, f"got {by_empty_chapter}")
    by_chapter = QuestionSelector.usable_for_paper(
        org.pk, chapter_ids=[chapter.pk]).count()
    check("有章节返回 0 题（本验证章无题）", by_chapter == 0, f"got {by_chapter}")
    # chapter 与 task 交叉：不同章 → 0
    other_chapter = Chapter.objects.create(
        org=org, course=course, name="P0另一章", seq=98, created_by=user)
    cross = QuestionSelector.usable_for_paper(
        org.pk, chapter_ids=[other_chapter.pk], task_ids=[task.pk]).count()
    check("章与任务交集为空 → 0 题", cross == 0, f"got {cross}")

    print("\n[7] 门禁取消 + 软提示")
    check("0 条也放行", AIOrchestrator.check_kb_gate(
        task="generate_question", kb_hit_count=0) == "")
    warn = AIOrchestrator.kb_gate_warning(
        task="generate_question", kb_hit_count=0)
    check("0 条给软提示", "暂无知识库" in warn, warn)

    print("\n[8] 引用锁定版本")
    from apps.knowledge.entry_versions import EntryVersionService
    ref = EntryVersionService.add_reference(
        org_id=org.pk, question_id=1, entry_version_id=v1.pk,
    )
    check("引用建在 v1 上", ref["version_no"] == 1)
    trace = EntryVersionService.reference_trace(org.pk, entry.pk)
    # ★ 2026-12-01：引用只锁版本，`section` 已删；追溯按 version_no 认。
    check("追溯能查到版本", any(r["version_no"] == 1 for r in trace),
          str(trace))
    # question_id=1 可能是别人的题，这里只验证引用行的写入/读取，不强求跨机构归属

    # ★ 必定回滚：所有构造数据不留痕
    transaction.set_rollback(True)


if __name__ == "__main__":
    print("=" * 60)
    print("知识体系升级 P0 专项回归（事务回滚，不留痕）")
    print("=" * 60)
    run()
    print("\n" + "=" * 60)
    print(f"结果：PASS={PASS}  FAIL={FAIL}")
    print("=" * 60)
    sys.exit(1 if FAIL else 0)
