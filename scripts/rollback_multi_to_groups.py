"""把「整题 + 小问」（`Question.sub_questions`）反向拆回 `QuestionGroup` + 小题。

★ 为什么这个脚本必须**先写完再上阶段 B**（设计 §6）：
  一旦老师用新模型录了 20 道整题，`sub_questions` 就是唯一副本；
  那时想回退只能手工恢复，而手工恢复一定会漏挂点、漏知识点。

★ 它拆什么、不拆什么：
  · `SUB_n` 挂点的配图 → 第 n 道小题的 `STEM`（挂点回到原来的含义）
  · `MATERIAL` 挂点的配图 → 题组的 `figure_asset_ids`（原模型就是这个形状）
  · **知识点关联**（`question_node`）按小问搬不动（小问原本不是一条题），
    所以只留在原题上；脚本会把它列进 `warnings`，不假装搬过。

★ 有引用就**跳过并说原因**，不猜：
  已经被卷面（`PaperItem`）引用时，软删原题会让卷面指向一道看不见的题。
  这种题留给人工处理 —— 回退是兜底手段，不该自己制造新的坏数据。

用法：
    python scripts/rollback_multi_to_groups.py                 # 只打印，不动库
    python scripts/rollback_multi_to_groups.py --apply 12 15   # 精确 id 才执行
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionGroup,
    QuestionGroupKind,
    QuestionImage,
)
from apps.questionbank.services import QuestionService  # noqa: E402

#: 挂载点前缀：小问图存成 `SUB_1..SUB_N`（阶段 A 新增的枚举值）
_SUB_PREFIX = "SUB_"


def _subs(q: Question) -> list[dict]:
    raw = q.sub_questions or []
    return [s for s in raw if isinstance(s, dict)] if raw else []


def _blocker(q: Question) -> str | None:
    """能不能安全回退。返回原因字符串表示「不能」。"""
    if not _subs(q):
        return "没有 sub_questions，不是整题"
    if not q.course_id:
        return "题目没有 course，拆出的小题建不了（course 是必填）"
    if q.paper_items.exists():
        return f"已被 {q.paper_items.count()} 条卷面题引用，拆了会让卷面指向一道看不见的题"
    if q.group_id:
        return f"已经是题组 {q.group_id} 的成员，不是整题"
    if not q.created_by_id:
        # `QuestionGroup.created_by` 是 NOT NULL：造不出「没有创建人的题组」。
        # 不拿别人顶替 —— 那会让审计里出现一个没操作过的人。
        return "题目没有 created_by，题组建不出来（该列 NOT NULL）"
    return None


def _plan(q: Question) -> dict:
    """把一道整题拆成可执行的步骤（不做任何写操作）。"""
    subs = _subs(q)
    parent_imgs = list(q.images.filter(deleted_at__isnull=True))
    material = [i for i in parent_imgs if i.attach_point == "MATERIAL"]
    by_sub: dict[int, list] = {}
    for img in parent_imgs:
        point = str(img.attach_point or "")
        if point.startswith(_SUB_PREFIX):
            try:
                no = int(point[len(_SUB_PREFIX):])
            except ValueError:
                continue
            by_sub.setdefault(no, []).append(img)
    return {
        "question": q,
        "subs": subs,
        "material_ids": [i.asset_id for i in material],
        "sub_images": by_sub,
        "warnings": (
            ["知识点关联只留在原题上（小问原本不是一条题，没有可搬的目标）"]
            if q.knowledge_links.exists() else []
        ),
    }


def _execute(plan: dict) -> dict:
    q: Question = plan["question"]
    subs = plan["subs"]
    # ★ 先自己判一次：`created_by` 是 NOT NULL，靠 DB 报错的话消息是
    #   「null value in column ...」，看不出是**这道题**缺字段。
    why = _blocker(q)
    if why:
        raise ValueError(f"题 {q.pk} 不能回退：{why}")

    group = QuestionGroup.objects.create(
        org_id=q.org_id,
        course_id=q.course_id,
        task_id=q.task_id,
        kind=QuestionGroupKind.ANALYSIS,
        stem_text=q.stem_text or "",
        stem_html=q.stem_html or "",
        figure_asset_ids=plan["material_ids"],
        created_by_id=q.created_by_id,
    )

    made: list[int] = []
    for i, sub in enumerate(subs, start=1):
        no = int(sub.get("no") or i)
        child = QuestionService.create_question(
            org_id=q.org_id,
            course_id=q.course_id,
            question_type=str(sub.get("qtype") or q.type),
            stem_text=str(sub.get("stem_text") or "").strip() or f"（第 {no} 小问，题干缺失）",
            answer=sub.get("answer") if isinstance(sub.get("answer"), dict) else {},
            task_id=q.task_id,
            options=sub.get("options") if isinstance(sub.get("options"), list) else None,
            explanation=str(sub.get("answer_text") or ""),
            difficulty=float(q.difficulty_effective or 3),
            source_type=q.source_type,
            source_ref={"rolled_back_from": q.pk, "sub_no": no},
            created_by_id=q.created_by_id,
            status=q.status,
            # ★ 不查重：回退出来的小题与母题天然相似，查重会把它们全判成重复
            check_duplicate=False,
            group_id=group.pk,
            group_seq=no,
            bank_id=q.bank_id,
        )
        made.append(child.pk)
        for img in plan["sub_images"].get(no, []):
            QuestionImage.objects.create(
                org_id=q.org_id, question=child, asset_id=img.asset_id,
                attach_point="STEM", seq_in_question=1,
                review_status=img.review_status, confirm_method=img.confirm_method,
                confirmed_by_id=img.confirmed_by_id, confirmed_at=img.confirmed_at,
            )

    # 原来的整题行软删：它的材料已进题组、小问已成小题，
    # 留着就是一道「既是整题又是小题」的重复题，会进组卷池。
    q.sub_questions = []
    q.sub_count = 0
    q.save(update_fields=["sub_questions", "sub_count", "updated_at"])
    q.delete()

    return {"group_id": group.pk, "children": made}


def main() -> int:
    ap = argparse.ArgumentParser(description="整题 → 题组 + 小题（回退闸门）")
    ap.add_argument("ids", nargs="*", type=int,
                    help="要回退的题目 id（--apply 时必须给）")
    ap.add_argument("--apply", action="store_true",
                    help="真的写库。不给就是 dry-run")
    args = ap.parse_args()

    qs = Question.objects.filter(deleted_at__isnull=True).order_by("pk")
    if args.ids:
        qs = qs.filter(pk__in=args.ids)
    else:
        # 全量扫描模式只用于 dry-run：挑出「有 sub_questions」的题
        qs = [q for q in qs.only("id", "sub_questions") if _subs(q)]

    todo: list[int] = []
    skipped: list[tuple[int, str]] = []
    for q in qs:
        why = _blocker(q)
        if why:
            skipped.append((q.pk, why))
        else:
            todo.append(q.pk)

    if not args.ids and args.apply and todo:
        print("★ 全量回退必须显式点名 id：`--apply <id> <id> ...`。"
              "这是回退闸门，不做「按条件扫一批」。")
        return 2

    for pk, why in skipped:
        print(f"[跳过] 题 {pk}：{why}")
    for pk in todo:
        q = Question.objects.get(pk=pk)
        plan = _plan(q)
        print(f"[{'执行' if args.apply else '演练'}] 题 {pk} → 题组 + "
              f"{len(plan['subs'])} 道小题 · 材料图 {len(plan['material_ids'])} 张 · "
              f"小问图 {sum(len(v) for v in plan['sub_images'].values())} 张")
        for w in plan["warnings"]:
            print(f"         ! {w}")
        if not args.apply:
            continue
        with transaction.atomic():
            res = _execute(plan)
        print(f"         完成：题组 {res['group_id']}，小题 {res['children']}")

    print(f"\n可回退 {len(todo)} 条 · 跳过 {len(skipped)} 条"
          + ("" if args.apply else "（dry-run，未写库）"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
