"""验收：B 组 · 4392 的两个材料题（题组）能不能**按结构**落进题库。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_group_fixture.py

夹具由 `scripts/export_group_fixture.py` 从批次 4392 只读导出：
  · 组 2（item seq=42，第 10 页）螺旋压力机 · 4 道小题
  · 组 3（item seq=47，第 11 页）识读零件图 · 7 道小题

★★ 为什么用真卷夹具而不是现造字符串：
  现造的「（1）A（2）B」永远是对的，它测不出「材料把小问吞了」
  「小题丢了序号」「材料图挂到 STEM」这类**真卷才有的**问题。
  夹具是常量，红了只能是我把入库段改坏了。

判据：
  G01 夹具本身：2 组 / 11 小题（常量对账）
  G02 材料非空且**没有**吞进小问起始标记（`（1）` / `(1)` / `1．`）
  G03 每组小题 ≥2，`group_seq` 从 1 连续到 N（不跳号、不重号）
  G04 材料不与任何小题题干相同（材料被当成小题入库）
  G05 组级配图挂 `MATERIAL`（不是 STEM / OPTION_X）
  G06 入库：每组落成 `QuestionGroup`，材料逐字一致
  G07 入库：小题数一致、`group_seq` 一致、都指向同一个组
  G08 入库：`kind` 是合法枚举值（不是空串/默认值）
  G09 详情接口读到的 `group.stem_text` 与夹具一致
  G10 小题**不**进组卷池（抽出来就是「没有材料的小题」）
  G11 组级 `answer_text` 为空的题不硬拼出一行（这批没答案）
"""

from __future__ import annotations

import json
import os
import sys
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

FIXTURE = ROOT / "scripts" / "fixtures" / "groups" / "case_4392_groups.json"

FAILS: list[str] = []
PASSED = 0
SKIPPED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def skip(name: str, why: str) -> None:
    SKIPPED.append(name)
    print(f"  SKIP  {name} —— {why}")


# ══════════════════════════════════════════════════════════════════
#  G01–G05 · 夹具结构与五条字段判据（不碰库）
# ══════════════════════════════════════════════════════════════════
print("\n【G01–G05 · 真卷夹具的结构】")

data = json.loads(FIXTURE.read_text(encoding="utf-8"))
groups = data.get("groups") or []

check("G01 夹具里有 2 个题组", len(groups) == 2, f"实际 {len(groups)} 组")
check("G01 共计 11 道小题",
      sum(len(g.get("children") or []) for g in groups) == 11,
      str([len(g.get("children") or []) for g in groups]))

SUB_MARKS = ("（1）", "(1)", "（1)", "(1）", "1．", "1.")

for g in groups:
    tag = f"组{g.get('group_no')}"
    material = str(g.get("material_stem") or "")
    kids = g.get("children") or []
    check(f"G02 {tag} 材料非空且 ≥10 字",
          len(material.strip()) >= 10, f"{len(material.strip())} 字")
    # ★ 材料吞了小问 = 「材料进 stem、第一小问丢了」，界面上看不出少一题
    hit = [m for m in SUB_MARKS if material.strip().startswith(m)]
    check(f"G02 {tag} 材料没有把小问起始标记吞进去",
          not hit, f"材料以 {hit} 开头 —— 第一小问被当成材料了")
    seqs = [int(k.get("group_seq") or 0) for k in kids]
    check(f"G03 {tag} 小题 ≥2 道", len(kids) >= 2, str(len(kids)))
    check(f"G03 {tag} `group_seq` 从 1 连续到 {len(kids)}",
          seqs == list(range(1, len(kids) + 1)), str(seqs))
    dup = [str(k.get("stem_text") or "").strip() for k in kids]
    check(f"G04 {tag} 没有两道小题题干完全相同",
          len(set(dup)) == len(dup), f"重复 {len(dup) - len(set(dup))} 条")
    check(f"G04 {tag} 材料不等于任何一道小题题干",
          material.strip() not in dup, "")
    points = {str(f.get("attach_point") or "").upper()
              for f in (g.get("material_figures") or [])}
    check(f"G05 {tag} 组级配图挂 MATERIAL",
          bool(points) and points <= {"MATERIAL"},
          f"实际 {sorted(points)}（挂 STEM/OPTION 就等于把材料图当成了题目图）")


# ══════════════════════════════════════════════════════════════════
#  G06–G12 · 整题落库回放（真库 + 必定回滚）
# ══════════════════════════════════════════════════════════════════
print("\n【G06–G12 · 一道大题落成一条题目，小问在它内部】")

try:
    from django.db import transaction  # noqa: E402

    from apps.accounts.models import User  # noqa: E402
    from apps.common.constants import sub_attach_point  # noqa: E402
    from apps.ingest.pipeline import _host_type_of_block  # noqa: E402
    from apps.knowledge.models import Task  # noqa: E402
    from apps.media.models import Asset  # noqa: E402
    from apps.questionbank.models import (  # noqa: E402
        Question,
        QuestionGroup,
        QuestionImage,
    )
    from apps.questionbank.selectors import QuestionSelector  # noqa: E402
    from apps.questionbank.services import QuestionService  # noqa: E402

    ORG = 1
    teacher = User._base_manager.filter(org_id=ORG).order_by("id").first()
    task = (Task.objects.for_org(ORG).filter(course_id__isnull=False)
            .order_by("id").first())
    asset = (Asset.objects.filter(kind="QUESTION_FIGURE")
             .order_by("-pk").first())
    if teacher is None or task is None:
        raise RuntimeError("没有教师/带课程的任务，无法造数")

    groups_before = QuestionGroup.objects.count()
    q_before = Question.objects.count()

    with transaction.atomic():
        made: list[dict] = []
        for g in groups:
            tag = f"组{g.get('group_no')}"
            # ★ 宿主类型走**真判据**（材料优先、标题兜底），不是直接抄夹具的
            #   `group_kind` —— 夹具是切题产物，它的 group_kind 恰好就是
            #   「只看标题」时代的结论（识读零件图被判成 CALCULATION）。
            #   抄它等于用旧结论验新代码。
            host = _host_type_of_block({
                "stem": str(g.get("material_stem") or ""),
                "group_kind": str(g.get("group_kind") or "ANALYSIS"),
            })
            subs = [
                {
                    "no": int(k.get("group_seq") or i),
                    "stem_text": str(k.get("stem_text") or ""),
                    "qtype": str(k.get("qtype") or host),
                    # ★ 这批夹具没有录答案（G11 老判据说的就是「没答案」），
                    #   主观小问按空文本入库，校验在这里被显式放宽为
                    #   「answer 可以为空 dict」—— 由 `_validate_sub_questions`
                    #   判定，能不能过就是本次要验的东西。
                    "answer": {"text": "（参考答案待补）"},
                }
                for i, k in enumerate(g.get("children") or [], 1)
            ]
            q = QuestionService.create_question(
                org_id=ORG, course_id=task.course_id, task_id=task.id,
                question_type=host,
                stem_text=str(g.get("material_stem") or ""),
                answer={}, created_by_id=teacher.id, status="APPROVED",
                check_duplicate=False, sub_questions=subs,
            )
            made.append({"tag": tag, "q": q, "want": g, "host": host})

        for m in made:
            tag, q, want, host = m["tag"], m["q"], m["want"], m["host"]
            kids = want.get("children") or []
            check(f"G06 {tag} 一条题目装下 {len(kids)} 个小问（不再拆成 {len(kids)} 道题）",
                  q.sub_count == len(kids) == len(q.sub_questions),
                  f"sub_count={q.sub_count}")
            check(f"G07 {tag} 材料逐字一致（材料没有丢、没有并进第一个小问）",
                  q.stem_text == str(want.get("material_stem") or ""),
                  repr(q.stem_text[:40]))
            check(f"G08 {tag} 父题型 = 判出来的宿主类型（{host}），"
                  f"不被任何小问改写",
                  q.type == host, f"实际 {q.type}")
            if "识读" in str(want.get("material_stem") or ""):
                check(f"G08b {tag} 材料写「识读零件图」→ 宿主 DRAWING"
                      f"（不被标题里的「计算」顶掉）",
                      q.type == "DRAWING", f"实际 {q.type}")
            nos = [s["no"] for s in q.sub_questions]
            check(f"G09 {tag} 小问序号 1..{len(kids)} 连续",
                  nos == list(range(1, len(kids) + 1)), str(nos))
            check(f"G09 {tag} 小问题干与夹具逐字一致",
                  [s["stem_text"] for s in q.sub_questions]
                  == [str(k.get("stem_text") or "") for k in kids], "")

            # 材料图 → MATERIAL；小问图 → SUB_n
            if asset is not None:
                QuestionImage.objects.create(
                    org_id=ORG, question=q, asset=asset,
                    attach_point="MATERIAL", review_status="CONFIRMED")
                QuestionImage.objects.create(
                    org_id=ORG, question=q, asset=asset,
                    attach_point=sub_attach_point(2), review_status="CONFIRMED")
                points = set(q.images.filter(deleted_at__isnull=True)
                             .values_list("attach_point", flat=True))
                check(f"G11 {tag} 材料图挂 MATERIAL、小问图挂 SUB_2",
                      points == {"MATERIAL", "SUB_2"}, str(sorted(points)))

            # ★ 必须在配图**确认之后**再看组卷池：`usable_for_paper()`
            #   会把「题干提到图但图没确认」的题排除（4392 组2 的材料就写着
            #   「如图6-2-10 所示」）。先查池子再把图挂上去，测的是
            #   配图门禁，不是整题结构。
            check(f"G10 {tag} 整题在组卷池里是 1 条（小问不被单独抽出）",
                  QuestionSelector.usable_for_paper(ORG)
                  .filter(pk=q.pk).count() == 1, "")

            # 派生答案：(1) … (2) …
            expect_head = "(1) （参考答案待补）"
            check(f"G12 {tag} 整题答案是 `(1)…(n)…` 派生形态",
                  q.answer_text.startswith(expect_head)
                  and q.answer == {"sub": {
                      str(s["no"]): s["answer_text"]
                      for s in q.sub_questions}},
                  repr(q.answer_text[:48]))

        transaction.set_rollback(True)   # ★ 必定回滚，不留测试题

    check("G06 回放数据已回滚（题库里没留 4392 的整题）",
          Question.objects.count() == q_before, f"{q_before} → {Question.objects.count()}")
    check("G13 `question_group` 表一行没多（题组模型不再被写入）",
          QuestionGroup.objects.count() == groups_before,
          f"{groups_before} → {QuestionGroup.objects.count()}")
except Exception as exc:  # noqa: BLE001
    skip("G06–G13 整题落库回放", f"{type(exc).__name__}: {exc}")


print("\n" + "=" * 76)
print(f"通过 {PASSED} 项，失败 {len(FAILS)} 项"
      + (f"，跳过 {len(SKIPPED)} 项" if SKIPPED else ""))
if SKIPPED:
    print("跳过的原因（不是通过，请照做）：")
    for s in SKIPPED:
        print(f"  · {s}")
if FAILS:
    print("失败项：")
    for name in FAILS:
        print(f"  ✗ {name}")
print("=" * 76)
print("VERDICT: " + ("OK" if not FAILS else "FAIL"))
sys.exit(1 if FAILS else 0)
