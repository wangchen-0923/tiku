"""题组（材料/分析题）· 回归。

钉住三件事：
  1. 题组能建、小题能挂（`group_id` + `group_seq`）；
  2. **小题不单独进组卷池**（否则会抽出「没有材料的小题」）；
  3. 组里还有小题时**不能删组**（PROTECT），必须先删小题。

运行：
    python scripts/verify_question_group.py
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

from django.db.models import ProtectedError  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.knowledge.models import Task  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionGroup,
    QuestionOption,
    QuestionKnowledge,
)
from apps.questionbank.selectors import QuestionSelector  # noqa: E402
from apps.questionbank.services import (  # noqa: E402
    QuestionGroupService,
    QuestionService,
)

ORG = 1
PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


print("=" * 72)
print("题组（材料/分析题）· 回归")
print("=" * 72)

teacher = User._base_manager.filter(org_id=ORG).order_by("id").first()
task = Task.objects.for_org(ORG).filter(course_id__isnull=False).order_by("id").first()
before = Question.objects.for_org(ORG).count()
gid = None
qids: list[int] = []

try:
    group = QuestionGroupService.create_group(
        org_id=ORG, course_id=task.course_id, created_by_id=teacher.id,
        task_id=task.id, kind="ANALYSIS",
        stem_text="识读零件图，回答下列问题。",
    )
    gid = group.id
    check("★ 题组创建成功", group.pk is not None and group.kind == "ANALYSIS",
          f"id={group.pk}")

    for seq, stem in enumerate(["图中尺寸公差是多少？", "该零件的表面粗糙度要求？"], 1):
        q = QuestionService.create_question(
            org_id=ORG, course_id=task.course_id, task_id=task.id,
            question_type="FILL_BLANK",
            stem_text=f"（{seq}）{stem}",
            answer={"blanks": [{"index": 1, "accepted": ["0.02"]}]},
            created_by_id=teacher.id, status="APPROVED",
            check_duplicate=False,
            group_id=gid, group_seq=seq,
        )
        qids.append(q.id)

    check("★ 两道小题挂到组上", group.questions.count() == 2,
          f"sub_count={group.questions.count()}")
    check("★ 小题序号正确",
          list(group.questions.order_by("group_seq")
               .values_list("group_seq", flat=True)) == [1, 2], "")
    check("★★ 小题**不**出现在组卷池",
          QuestionSelector.usable_for_paper(ORG).filter(pk__in=qids).count() == 0,
          "")
    check("★ 独立题仍在组卷池",
          QuestionSelector.usable_for_paper(ORG).filter(group__isnull=True)
          .exists(), "")

    raised = False
    try:
        QuestionGroupService.delete_group(org_id=ORG, group_id=gid,
                                          operator_id=teacher.id)
    except Exception as exc:  # noqa: BLE001
        raised = "还有" in str(exc) or "小题" in str(exc)
    check("★★ 组里还有小题时不能删组（服务层显式拒绝）", raised, "")

    # ══════════════════════════════════════════════════════════════
    #  B2 · 消费侧：材料能被读出来（2026-11-04）
    # ══════════════════════════════════════════════════════════════
    #  ★ 这组判据补的是「材料没丢，但没人读」那一半：
    #    入库、组卷都会把材料拼回去，可**详情接口 / 阅卷接口**只回小题题干，
    #    老师看到的是「(1) 该传动机构是由带传动、___ 传动…」，没有上下文。
    print("\n【B2 · 详情接口把题组材料一起给】")
    from apps.questionbank.serializers import (  # noqa: E402
        QuestionDetailSerializer,
        QuestionListSerializer,
    )

    first = group.questions.order_by("group_seq", "id").first()
    d = QuestionDetailSerializer(first).data
    gblock = d.get("group")
    check("B2④ 小题详情带 `group` 块（不是 null）",
          isinstance(gblock, dict), f"实际 {type(gblock).__name__}: {gblock!r}")
    if isinstance(gblock, dict):
        check("B2④ `group.id` 就是所属题组",
              gblock.get("id") == gid, str(gblock.get("id")))
        check("B2④ 材料文本可读",
              str(gblock.get("stem_text") or "").startswith("识读零件图"),
              str(gblock.get("stem_text"))[:40])
        check("B2④ 组内序号进 `group.seq`（不是小题的全局 seq）",
              gblock.get("seq") == 1, str(gblock.get("seq")))
        check("B2④ 材料**不**被拼进小题 `stem_text`",
              "识读零件图" not in str(d.get("stem_text") or ""),
              "拼进去会让卷面重复印材料，`stem_hash` 也会跟着材料变")
    check("B2④ 列表接口不带 `group`（避免每行一次查询）",
          "group" not in QuestionListSerializer(first).data,
          "列表页不需要材料；带上就是 N+1")

    # ══════════════════════════════════════════════════════════════
    #  B3 · 一题多问的合并答案
    # ══════════════════════════════════════════════════════════════
    print("\n【B3 · 一题多问：`{\"sub\": {...}}` 的展示】")
    from apps.questionbank.answer_text import answer_text_of  # noqa: E402

    sub = {"sub": {"1": "0.02", "2": "Ra3.2", "10": "45 钢"}, "version": 2}
    out = answer_text_of("ANALYSIS", sub)
    check("B3 输出 `(n) 值` 分行",
          out == "(1) 0.02\n(2) Ra3.2\n(10) 45 钢", repr(out))
    # ★ jsonb 键序不保证稳定，字典序会把 10 排到 2 前面
    shuffled = {"sub": {"10": "45 钢", "2": "Ra3.2", "1": "0.02"}}
    check("B3 数字键按**数值**排序（10 在 2 之后，不是字典序）",
          answer_text_of("ANALYSIS", shuffled)
          == "(1) 0.02\n(2) Ra3.2\n(10) 45 钢",
          repr(answer_text_of("ANALYSIS", shuffled)))
    check("B3 选择题不认 `sub`（答案 A 不会变成 (1) A）",
          answer_text_of("SINGLE_CHOICE",
                         {"value": "A", "sub": {"1": "x"}}) == "A",
          "认了的话，选择题答案会带上小问前缀，判分解析全乱")
    check("B3 空值小问整行不出（不输出 `(2) `）",
          answer_text_of("ANALYSIS", {"sub": {"1": "A", "2": ""}}) == "(1) A",
          "空行会让老师以为那题答案是空的，而不是「还没录」")
    check("B3 没有 `sub` 的存量题与旧行为逐字相同",
          answer_text_of("ANALYSIS", {"text": "略"}) == "略")
    grp_ans = QuestionGroupService.answer_text(group)
    check("B3 组级 `answer_text` 按 `group_seq` 拼（(1) 起、换行接 (2)）",
          grp_ans.startswith("(1) ") and "\n(2) " in grp_ans, repr(grp_ans))

    # ══════════════════════════════════════════════════════════════
    #  B2 · 组卷快照：材料字段名与阅卷侧读的名字必须是同一套
    # ══════════════════════════════════════════════════════════════
    #  ★ 这是本组最容易「静默降级」的一处：写入叫 `group_stem_text`、
    #    读取写成 `group_stem`，`snap.get()` 返回 ""，界面只是少一段材料，
    #    没有任何报错。所以这里同时判「写进去的键」与「读出来的键」。
    print("\n【B2 · 组卷快照 ↔ 阅卷接口的字段名对齐】")
    from django.db import transaction  # noqa: E402

    from apps.paper.models import PaperItem  # noqa: E402
    from apps.paper.services import PaperService  # noqa: E402

    with transaction.atomic():
        paper = PaperService.create_paper(
            org_id=ORG, course_id=task.course_id,
            title="[自检] 题组快照", created_by_id=teacher.id)
        rows = PaperService.add_group(
            org_id=ORG, paper_id=paper.id, group_id=gid,
            scores={1: 5, 2: 5}, operator_id=teacher.id)
        check("B2 两道小题各一条 PaperItem（不是一条装整组）",
              len(rows) == 2, f"实际 {len(rows)} 条")
        snaps = [dict(r.snapshot_json or {}) for r in rows]
        need = ("group_id", "group_seq", "group_stem_text",
                "group_stem_html", "group_is_first")
        missing = [k for k in need
                   if not all(k in s for s in snaps)]
        check("B2 每条快照都写了 5 个组字段",
              not missing, f"缺：{missing}")
        check("B2 材料只在**第一道小题**标 `group_is_first`",
              [bool(s.get("group_is_first")) for s in snaps] == [True, False],
              str([s.get("group_is_first") for s in snaps]))
        check("B2 快照里 `group_seq` 与小题一致（[1, 2]）",
              [s.get("group_seq") for s in snaps] == [1, 2],
              str([s.get("group_seq") for s in snaps]))
        check("B2 快照里的材料就是题组题干",
              all("识读零件图" in str(s.get("group_stem_text") or "")
                  for s in snaps),
              str(snaps[0].get("group_stem_text"))[:40])
        # 阅卷侧读的正是这五个名字
        from pathlib import Path as _P  # noqa: E402

        sel_src = (_P(__file__).resolve().parents[1] / "server" / "apps"
                   / "grading" / "selectors.py").read_text(encoding="utf-8")
        reader_missing = [k for k in
                          ("group_stem_text", "group_stem_html",
                           "group_seq", "group_is_first")
                          if f'"{k}"' not in sel_src]
        check("B2 阅卷接口读的是同一套键（没有一个名字对不上）",
              not reader_missing, f"读取侧缺：{reader_missing}")
        # ★ 快照是本组唯一的事实源，别留下测试卷
        transaction.set_rollback(True)
    check("B2 自检试卷已回滚（没在库里留测试卷）",
          not PaperItem.objects.for_org(ORG).filter(
              group_key__isnull=False,
              paper__title="[自检] 题组快照").exists())
finally:
    # 先删小题（引用方），再删组
    try:
        for q in qids:
            QuestionOption.objects.for_org(ORG).filter(question_id=q).delete()
            QuestionKnowledge.objects.for_org(ORG).filter(question_id=q).delete()
            qq = Question.objects.for_org(ORG).filter(pk=q).first()
            if qq is not None:
                qq.hard_delete()
        if gid is not None:
            QuestionGroup._base_manager.filter(pk=gid).delete()
        after = Question.objects.for_org(ORG).count()
        print(f"\n  · 已清理（题 {before} → {after}，"
              f"题组剩 {QuestionGroup._base_manager.filter(org_id=ORG).count()}）")
        check("★ 清理后题库数恢复", after == before, f"{before} → {after}")
    except Exception as exc:  # noqa: BLE001
        print(f"\n  ★ 清理失败（需人工处理 {qids}/{gid}）：{type(exc).__name__}: {exc}")

print()
print("=" * 72)
print(f"通过 {PASS} 项，失败 {FAIL} 项")
for x in FAILED:
    print(f"  ✗ {x}")
print("=" * 72)
sys.exit(1 if FAIL else 0)
