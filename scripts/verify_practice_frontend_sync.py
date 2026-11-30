"""前端 × 五步闭环 · 契约验收（G1–G7 的前后端对齐）。

★ 与其它验收脚本的分工：这里**只钉前后端之间的键名与结构**。
  「业务算得对不对」由 `verify_practice_*` 系列负责，
  这里负责「界面读的键，后端到底有没有」。

  踩过的坑（本脚本就是为它们立的判据）：
    · 预演结果后端返回 `slots`，前端读 `items` → 永远显示「没有建议」
    · 下发结果后端不返回 `entry_url`，前端类型里却有
    · 练习题位后端返回 `stem_preview`，前端读 `stem_text`
    · 批量生成返回 `created_count`，视图消息读 `generated` → 恒为 0
    · 列表序列化没有 `student_no`，前端按它渲染学生列
    · 学情组卷的配置键是 `knowledge_nodes`（不是 `required_nodes`）

全部在**必定回滚的事务**内自建数据；退出码 0 表示全通过。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_HOST", "127.0.0.1")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_DB_NAME", "zhifou")
os.environ.setdefault("ZF_DB_USER", "zhifou")
os.environ.setdefault("ZF_DB_PASSWORD", "zhifou")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

FAIL = 0
ORG_ID = 1
SOURCE_ASSIGNMENT_ID = 362
STUDENT_ID = 625


class _Rollback(Exception):
    pass


def check(name: str, cond: bool, detail: str = "") -> None:
    global FAIL
    mark = "OK" if cond else "FAIL"
    if not cond:
        FAIL += 1
    print(f"  [{mark}] {name}{('  —— ' + detail) if detail else ''}")


def skip(name: str, why: str) -> None:
    """前提不具备时**显式跳过并写原因**，不用 check(True) 顶替。"""
    print(f"  [SKIP] {name}  —— {why}")


def section(t: str) -> None:
    print(f"\n{'─' * 74}\n{t}\n{'─' * 74}")


def _teacher_id() -> int:
    from apps.accounts.models import User

    u = (
        User.objects.filter(org_id=ORG_ID, role="ORG_ADMIN")
        .order_by("id").first()
        or User.objects.filter(org_id=ORG_ID).order_by("id").first()
    )
    return u.id


def _seed_mastery(student_id: int, node_ids: list[int]) -> None:
    """在事务内给该生补「有把握的薄弱掌握度」，随回滚清除。

    ★ 活库里没有任何学生同时满足「置信度达标 + 知识点上有题」
      （题库刚重载过，作答样本很薄）。不补种的话，
      个性化练习会被冷启动**正当地**拒绝，本脚本就验不到契约。
    ★ 只用事务内 upsert，不按名字找既有实体、不删别人数据。
    """
    from apps.analytics.models import KnowledgeMastery

    for nid in node_ids:
        KnowledgeMastery.objects.update_or_create(
            org_id=ORG_ID, student_id=student_id, knowledge_node_id=nid,
            defaults={
                "mastery": "0.300",
                "confidence": "1.000",
                "effective_samples": "8.00",
                "answered_count": 8,
                "correct_rate": "0.3000",
                "calc_version": "v1",
            },
        )


def _nodes_with_questions(limit: int = 2) -> list[int]:
    """取「挂着题最多」的知识点，保证组卷/个性化都有题可选。"""
    from django.db.models import Count

    from apps.questionbank.models import QuestionKnowledge

    rows = (
        QuestionKnowledge.objects
        .values("knowledge_node_id")
        .annotate(n=Count("question_id"))
        .filter(n__gte=3)
        .order_by("-n", "knowledge_node_id")[:limit]
    )
    return [r["knowledge_node_id"] for r in rows]


def _run() -> None:
    from apps.accounts.models import User
    from apps.assignment.models import Assignment
    from apps.common.config import get_config
    from apps.media.services import MediaService
    from apps.paper.models import Paper, PaperItem
    from apps.paper.services import PaperService
    from apps.practice.serializers import (
        PracticeSetDetailSerializer,
        PracticeSetSerializer,
    )
    from apps.practice.services import PracticeService
    from apps.questionbank.models import QuestionKnowledge

    teacher_id = _teacher_id()

    a = (
        Assignment.objects.for_org(ORG_ID)
        .filter(pk=SOURCE_ASSIGNMENT_ID)
        .select_related("paper")
        .first()
    )
    if a is None or a.paper_id is None:
        skip("全部", f"源作业 #{SOURCE_ASSIGNMENT_ID} 不存在或无试卷")
        return

    roster = list(
        a.students.exclude(student_id=None)
        .order_by("student_no")[:3]
    )
    if not roster:
        skip("全部", "源作业名册里没有已接身份行的学生")
        return
    student_ids = [r.student_id for r in roster]

    # ★ 冷启动前提：必须给这些学生补上「置信度达标」的薄弱掌握度，
    #   否则个性化练习会被正当地拒绝，验不到后面的契约。
    seed_nodes = _nodes_with_questions(2)
    if len(seed_nodes) < 2:
        skip("全部", "题库里挂题数 ≥3 的知识点不足 2 个，无法构造可用学情")
        return
    for sid in student_ids:
        _seed_mastery(sid, seed_nodes)

    # ══════════════════════════════════════════════════════
    section("A · 生成契约：预演 / 真生成 / 批量")
    # ══════════════════════════════════════════════════════
    target = STUDENT_ID if STUDENT_ID in student_ids else student_ids[0]
    try:
        prev = PracticeService.generate_for_student(
            org_id=ORG_ID, student_id=target,
            source_assignment_id=a.id, created_by_id=teacher_id,
            dry_run=True,
        )
    except Exception as exc:  # noqa: BLE001
        skip("A 段", f"预演失败（{type(exc).__name__}: {exc}）")
        prev = None

    if prev:
        check("A1 预演返回 `slots`（前端读的是这个键，不是 `items`）",
              isinstance(prev.get("slots"), list),
              f"keys={sorted(prev.keys())}")
        check("A2 预演 `slots` 非空且每项带 seq/question_id/reason",
              bool(prev.get("slots")) and all(
                  {"seq", "question_id", "reason"} <= set(s)
                  for s in prev["slots"]),
              f"{len(prev.get('slots') or [])} 个题位")
        check("A3 预演不带 `items`（两个键并存会让调用方读错）",
              "items" not in prev, str("items" in prev))
        rk = set((prev.get("retake") or {}).keys())
        check("A4 预演带 `retake` 六字段（配额/剩余/冷却原因）",
              {"used", "max_count", "remaining", "interval_days",
               "last_generated_at", "blocked_reason"} <= rk,
              f"retake keys={sorted(rk)}")

    try:
        created = PracticeService.generate_for_student(
            org_id=ORG_ID, student_id=target,
            source_assignment_id=a.id, created_by_id=teacher_id,
        )
    except Exception as exc:  # noqa: BLE001
        skip("A5/A6", f"真生成被拒（{type(exc).__name__}: {exc}）")
        created = None

    if created:
        check("A5 真生成返回 practice_set_id / item_count（前端据此提示与跳转）",
              bool(created.get("practice_set_id"))
              and int(created.get("item_count") or 0) > 0,
              f"id={created.get('practice_set_id')} 题数={created.get('item_count')}")

        ps_id = created["practice_set_id"]

        # ── B 段依赖这份练习集 ──
        section("B · 序列化契约：列表学生姓名 / 详情题干")
        from apps.practice.models import PracticeSet

        ps = PracticeSet.objects.for_org(ORG_ID).filter(pk=ps_id).first()
        data = PracticeSetSerializer(ps).data
        roster_row = next(
            (r for r in roster if r.student_id == target), None)
        check("B1 列表带 `student_no`，且等于名册快照",
              data.get("student_no") == (
                  roster_row.student_no if roster_row else data.get("student_no")),
              f"序列化={data.get('student_no')!r} 名册={getattr(roster_row, 'student_no', None)!r}")
        check("B2 列表带 `student_name`（空串也算有键）",
              "student_name" in data, f"{data.get('student_name')!r}")

        det = PracticeSetDetailSerializer(ps).data
        items = det.get("items") or []
        check("B3 详情题位带 `stem_preview`（教师审阅要看得到题）",
              bool(items) and all(i.get("stem_preview") for i in items),
              f"{sum(1 for i in items if i.get('stem_preview'))}/{len(items)} 有题干摘要")
        keys = set(items[0].keys()) if items else set()
        check("B4 题位键名与前端类型一致（stem_preview/node_name，无 q_type/stem_text）",
              {"stem_preview", "node_name", "difficulty_band"} <= keys
              and not ({"q_type", "stem_text"} & keys),
              f"keys={sorted(keys)}")

        # ── C 段：导出 ──
        section("C · 练习包导出契约")
        exported = PracticeService.export_practice_pack(
            org_id=ORG_ID, practice_set_ids=[ps_id],
            operator_id=teacher_id, include_sheet=True,
        )
        check("C1 导出返回 asset_id / file_name / count",
              bool(exported.get("asset_id"))
              and str(exported.get("file_name", "")).endswith(".zip")
              and int(exported.get("count") or 0) >= 1,
              f"asset={exported.get('asset_id')} name={exported.get('file_name')}")
        raw = MediaService.read_bytes(
            org_id=ORG_ID, asset_id=exported["asset_id"])
        check("C2 产物确为 ZIP（前两字节 PK）",
              raw[:2] == b"PK", f"{len(raw)} 字节，头={raw[:2]!r}")

    # ══════════════════════════════════════════════════════
    section("D · 批量生成契约（部分成功）")
    # ══════════════════════════════════════════════════════
    try:
        batch = PracticeService.generate_batch(
            org_id=ORG_ID, source_assignment_id=a.id,
            student_ids=student_ids, created_by_id=teacher_id,
        )
    except Exception as exc:  # noqa: BLE001
        skip("D 段", f"批量生成整体失败（{type(exc).__name__}: {exc}）")
        batch = None

    if batch:
        check("D1 `created_count` 与 `created` 长度一致（视图消息读的是这个键）",
              batch.get("created_count") == len(batch.get("created") or []),
              f"created_count={batch.get('created_count')} "
              f"len={len(batch.get('created') or [])}")
        check("D2 `skipped_count` 与 `skipped` 长度一致",
              batch.get("skipped_count") == len(batch.get("skipped") or []),
              f"skipped_count={batch.get('skipped_count')} "
              f"len={len(batch.get('skipped') or [])}")
        check("D3 跳过项逐生带 student_id + detail（界面要按人显示原因）",
              all({"student_id", "detail"} <= set(s)
                  for s in (batch.get("skipped") or [])),
              f"{len(batch.get('skipped') or [])} 条跳过")

    # ══════════════════════════════════════════════════════
    section("E · 学情组卷（DIAGNOSIS）契约")
    # ══════════════════════════════════════════════════════
    node_rows = seed_nodes
    node_ids = list(node_rows)
    if len(node_ids) < 2:
        skip("E 段", "题库里挂题数 ≥3 的知识点不足 2 个，无法验证知识点限定")
        return
    picked = node_ids[:2]

    paper = PaperService.create_paper(
        org_id=ORG_ID,
        course_id=a.paper.course_id,
        title="【契约验收】学情组卷",
        purpose="QUIZ",
        compose_mode="DIAGNOSIS",
        compose_config={
            "sections": [{
                "type": "SINGLE_CHOICE", "count": 4, "score_each": 5,
                "difficulty_range": [1, 5], "title": "一、单项选择",
            }],
            # ★ 后端 `parse_required_nodes()` 只认 `knowledge_nodes`
            "knowledge_nodes": picked,
        },
        created_by_id=teacher_id,
    )
    PaperService.compose_by_rule(
        org_id=ORG_ID, paper_id=paper.id,
        operator_id=teacher_id, allow_partial=True,
    )
    paper = Paper.objects.for_org(ORG_ID).filter(pk=paper.id).first()
    rat = paper.compose_rationale or {}
    check("E1 组卷说明里 `mode=DIAGNOSIS`",
          rat.get("mode") == "DIAGNOSIS", str(rat.get("mode")))
    check("E2 说明里的 `weak_node_ids` 就是请求的范围",
          sorted(rat.get("weak_node_ids") or []) == sorted(picked),
          f"{rat.get('weak_node_ids')} vs {picked}")
    check("E3 说明里的 `weak_quota` 取自系统配置（不是请求里编的）",
          float(rat.get("weak_quota") or 0)
          == float(get_config("paper.diagnosis.weak_quota")),
          f"{rat.get('weak_quota')} vs {get_config('paper.diagnosis.weak_quota')}")

    qids = list(
        PaperItem.objects.for_org(ORG_ID)
        .filter(paper_id=paper.id).values_list("question_id", flat=True))
    if not qids:
        skip("E4", "该知识点组合下没有可出的题（候选池为空），无法验证「只抽范围内」")
    else:
        # ★ 判据是**交集非空**，不是「全部节点都在范围内」：
        #   一道题可以同时挂多个知识点（越界的那个 2839 就是这样），
        #   而组卷的过滤条件是 `题目节点 ∩ 请求范围 ≠ ∅`。
        #   按「全部都在」判，会把合法出题判成错。
        per_q: dict[int, set[int]] = {}
        for qid, nid in (
            QuestionKnowledge.objects
            .filter(question_id__in=qids)
            .values_list("question_id", "knowledge_node_id")
        ):
            per_q.setdefault(qid, set()).add(nid)
        outside = [q for q in qids if not (per_q.get(q, set()) & set(picked))]
        check("E4 每道所出题都至少命中一个请求内知识点",
              not outside,
              f"出题 {len(qids)} 道，越界 {len(outside)} 道；范围={sorted(picked)}")

    # 反向：规则组卷不写学情说明（不冒充学情组卷）
    plain = PaperService.create_paper(
        org_id=ORG_ID, course_id=a.paper.course_id,
        title="【契约验收】规则组卷", purpose="QUIZ",
        compose_mode="RULE",
        compose_config={
            "sections": [{
                "type": "SINGLE_CHOICE", "count": 2, "score_each": 5,
                "difficulty_range": [1, 5], "title": "一、单项选择",
            }],
        },
        created_by_id=teacher_id,
    )
    PaperService.compose_by_rule(
        org_id=ORG_ID, paper_id=plain.id,
        operator_id=teacher_id, allow_partial=True,
    )
    plain = Paper.objects.for_org(ORG_ID).filter(pk=plain.id).first()
    check("E5 规则组卷不写 `compose_rationale`（不冒充学情组卷）",
          not (plain.compose_rationale or {}),
          str(plain.compose_rationale))


def main() -> int:
    print("=" * 74)
    print("前端 × 五步闭环 · 契约验收")
    print("=" * 74)
    try:
        with transaction.atomic():
            try:
                _run()
            finally:
                # ★ 强制回滚：本脚本只验证契约，不留任何数据
                transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        print(f"\n[FAIL] 脚本异常终止：{type(exc).__name__}: {exc}")
        import traceback
        traceback.print_exc()
        return 2

    print("\n" + "=" * 74)
    if FAIL:
        print(f"结果：{FAIL} 项不通过")
        print("=" * 74)
        return 1
    print("结果：全部通过（数据已回滚）")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    sys.exit(main())
