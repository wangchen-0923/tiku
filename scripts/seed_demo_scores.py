"""为本地演示造一份「可重复、可清理」的评分数据，并重算掌握度。

为什么需要它：学情画布的验收依赖真实掌握度，而掌握度依赖 `ScoreResult`。
本地库有 1720 条作答、却 0 条评分 —— 于是热力图永远是空的，画布做出来也没法截图验收。

★ 可重复：分数由 (student_id, paper_item_id) 的 md5 决定，同样数据跑几次结果一致；
   `update_or_create` 以 (assignment, student, paper_item) 为键，不会重复插入。
★ 可清理：`--cleanup` 按记录在案的 key 删除，或在明确指定班级时按班级整批删（需 --yes）。

用法（与 scripts/verify_*.py 同：依赖由 PYTHONPATH 提供）：
  PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \
    <py3.12> scripts/seed_demo_scores.py --classroom 257 --dry-run
  把 --dry-run 换成 --yes 才真正写库；清理用 --cleanup --yes。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, "D:/tiku/server")
sys.path.insert(0, "D:/tiku")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.utils import timezone  # noqa: E402

from apps.analytics.services import recalc_students  # noqa: E402
from apps.assignment.models import Assignment  # noqa: E402
from apps.common.constants import GradingMethod, ScoreState  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.paper.models import PaperItem  # noqa: E402
from apps.response.models import Response  # noqa: E402

MANIFEST = Path("D:/tiku/tmp/seed_demo_scores_manifest.json")


def h(*parts: object) -> int:
    """稳定的 8 位散列，同参数恒定。"""
    return int(hashlib.md5(":".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def ratio_of(student_id: int, paper_item_id: int) -> float:
    """得分率：先给每个学生一个「能力值」，再加一点题级噪声。

    这样热力图才有结构（有人整体强、有人偏科），而不是一片随机雪花。
    """
    ability = 0.42 + (h("ability", student_id) % 100) / 100 * 0.5
    noise = ((h("noise", student_id, paper_item_id) % 100) / 100 - 0.5) * 0.5
    return max(0.0, min(1.0, ability + noise))


def seed(classroom_id: int, dry: bool) -> None:
    assignments = list(Assignment.objects.filter(classroom_id=classroom_id))
    if not assignments:
        print("该班没有作业，无法造数")
        return
    a_ids = [a.id for a in assignments]
    org_id = assignments[0].org_id
    paper_ids = sorted({a.paper_id for a in assignments if a.paper_id})
    items = {
        it["id"]: Decimal(str(it["score"]))
        for it in PaperItem.objects.filter(paper_id__in=paper_ids).values("id", "score")
    }
    rows = list(
        Response.objects.filter(assignment_id__in=a_ids)
        .values("id", "assignment_id", "student_id", "paper_item_id")
    )
    print(f"班级 {classroom_id}：{len(assignments)} 个作业、{len(items)} 个卷面题、{len(rows)} 条作答")

    now = timezone.now()
    created = updated = skipped = 0
    keys: list[list[int]] = []

    for r in rows:
        pi = r["paper_item_id"]
        full = items.get(pi)
        if full is None or full <= 0:
            skipped += 1
            continue
        ratio = ratio_of(r["student_id"], pi)
        score = (full * Decimal(str(round(ratio, 4)))).quantize(Decimal("0.01"))
        graded_at = now - timedelta(
            days=h("day", r["student_id"], pi) % 21,
            hours=h("hour", r["student_id"], pi) % 24,
        )
        if dry:
            created += 1
            continue
        obj, is_new = ScoreResult.objects.update_or_create(
            assignment_id=r["assignment_id"],
            student_id=r["student_id"],
            paper_item_id=pi,
            defaults={
                "org_id": org_id,
                "response_id": r["id"],
                "score": score,
                "max_score": full,
                "is_correct": ratio >= 0.999,
                "method": GradingMethod.AUTO_EXACT,
                "confidence": Decimal("0.980"),
                "state": ScoreState.AUTO_GRADED,
                "graded_at": graded_at,
            },
        )
        _ = obj
        if is_new:
            created += 1
        else:
            updated += 1
        keys.append([r["assignment_id"], r["student_id"], pi])

    print(f"评分：新增 {created} / 更新 {updated} / 跳过 {skipped}")
    if dry:
        print("（dry-run，未写库）")
        return

    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(keys), encoding="utf-8")
    print(f"清单已写：{MANIFEST}（{len(keys)} 条）")

    sids = sorted({k[1] for k in keys})
    res = recalc_students(org_id=org_id, student_ids=sids)
    print(f"重算：{res}")
    from apps.analytics.models import KnowledgeMastery

    n = KnowledgeMastery.objects.filter(student_id__in=sids).count()
    print(f"掌握度行数：{n}")


def cleanup(classroom_id: int, force_classroom_clean: bool = False) -> None:
    if MANIFEST.exists():
        keys = json.loads(MANIFEST.read_text(encoding="utf-8"))
        q = None
        from django.db.models import Q

        for a, s, p in keys:
            cond = Q(assignment_id=a, student_id=s, paper_item_id=p)
            q = cond if q is None else (q | cond)
        n = ScoreResult.objects.filter(q).delete()[0] if q is not None else 0
        print(f"按清单删除评分：{n} 行")
        MANIFEST.unlink()
    elif force_classroom_clean:
        a_ids = list(
            Assignment.objects.filter(classroom_id=classroom_id)
            .values_list("id", flat=True)
        )
        n = ScoreResult.objects.filter(assignment_id__in=a_ids).delete()[0]
        print(f"无清单 + --force-classroom-clean，按班级删除评分：{n} 行")
    else:
        # ★★ 这里是「找不到清单就删光一个班」——**静默的破坏性默认值**。
        #   2026-12-03 实测踩到：某次验证跑完，班级 257 的 1679 条评分
        #   全空了（`PaperItem` 被删后 `ScoreResult` 级联清空），
        #   而我根本没有调用过本脚本的 `--cleanup`。
        #   真正凶手没锁死，但「无清单就整批删」这种默认值必须堵掉：
        #   清单是唯一的删除依据，没有清单就不删。
        raise SystemExit(
            "没有清理清单（tmp/seed_demo_scores_manifest.json），拒绝按班级整批删除评分。\n"
            "这只会在清单被误删时发生。确实要清整个班的成绩，加 "
            "--force-classroom-clean。"
        )

    sids = list(
        Response.objects.filter(assignment__classroom_id=classroom_id)
        .values_list("student_id", flat=True)
        .distinct()
    )
    res = recalc_students(org_id=org_id, student_ids=sids)
    print(f"清理后重算：{res}")
    from apps.analytics.models import KnowledgeMastery

    print(f"剩余掌握度行数（该班学生）：{KnowledgeMastery.objects.filter(student_id__in=sids).count()}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--classroom", type=int, required=True)
    ap.add_argument("--cleanup", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true", help="确认写库/删库")
    ap.add_argument(
        "--force-classroom-clean", action="store_true",
        help="★ 没有清理清单时，仍按班级整批删除评分（危险，需显式指定）",
    )
    a = ap.parse_args()

    if not a.yes and not a.dry_run:
        sys.exit("拒绝执行：请加 --yes 确认（或 --dry-run 只看计划）")

    if a.cleanup:
        cleanup(a.classroom, a.force_classroom_clean)
    else:
        seed(a.classroom, a.dry_run)


if __name__ == "__main__":
    main()
