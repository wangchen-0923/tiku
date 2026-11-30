"""测试1020（作业428）副本 + 新批改方案重切（2026-11-20）。

用途：给用户验收「按新批改方案执行裁剪」的真实效果。
  - 复制作业主数据 + 逐生乱序映射 + 扫描批次/卡片 + 作答 + 成绩，
    原作业 428 **一字不改**；
  - 扫描图资产（raw/display/rectified）按 id 复用（不可变资源，不复制文件）；
  - 副本上不复制旧切图，调用 `generate_crops_for_assignment(force=True)`
    按新方案重切全部填空题（墨迹检测 + 定向扩张 + 相邻行上限）。

幂等：按固定标题识别副本；已存在则直接校验并出报告，不重复造数。
可选 `--force-recrop`：先清空副本切图（不删资产）再按新方案重切。

★ 连库自检：打印 host:port/name，漏 ZF_DB_PORT 会连到 5432 另一个项目库。
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection, transaction  # noqa: E402

DB = settings.DATABASES["default"]
print("DB =", DB["HOST"], ":", DB["PORT"], "/", DB["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

SOURCE_ID = 428
SOURCE_TITLE_KEY = "测试1020"
CLONE_TITLE = "测试1020 · 新批改方案裁剪副本（验收专用）"
OUT_DIR = ROOT / "artifacts" / "clone_1020_new_crops"
FORCE_RECROP = "--force-recrop" in sys.argv

from apps.assignment.models import Assignment, AssignmentStudent  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.omr.crops import (  # noqa: E402
    clear_crops_for_card, generate_crops_for_assignment,
)
from apps.omr.models import ScanBatch, ScanCard, SubjectiveCrop  # noqa: E402
from apps.response.models import Response, StudentTotalScore  # noqa: E402


def _expect(name: str, actual: int, expected: int) -> None:
    if actual != expected:
        raise RuntimeError(f"{name}: 期望 {expected}，实际 {actual}")
    print(f"[OK] {name} = {actual}")


def _copy_assignment(src: Assignment) -> Assignment:
    clone = Assignment(
        org_id=src.org_id, paper_id=src.paper_id,
        classroom_id=src.classroom_id, sheet_template_id=src.sheet_template_id,
        title=CLONE_TITLE,
        start_at=src.start_at, end_at=src.end_at,
        shuffle_questions=src.shuffle_questions,
        shuffle_options=src.shuffle_options,
        answer_visibility=src.answer_visibility,
        score_visibility=src.score_visibility,
        allow_late=src.allow_late, pass_ratio=src.pass_ratio,
        auto_practice=src.auto_practice,
        auto_grade_on_submit=src.auto_grade_on_submit,
        status=src.status, published_at=src.published_at,
        created_by_id=src.created_by_id,
        # uuid / publish_token 走 default，不复用，避免唯一键冲突
    )
    clone.save()
    return clone


def _clone_all(src: Assignment, dst: Assignment) -> dict[str, int]:
    counts: dict[str, int] = {}

    students = list(AssignmentStudent.objects.filter(assignment_id=src.id))
    AssignmentStudent.objects.bulk_create([
        AssignmentStudent(
            org_id=r.org_id, assignment_id=dst.id, student_id=r.student_id,
            student_no=r.student_no, student_name=r.student_name,
            question_order=r.question_order, option_order=r.option_order,
            status=r.status, entered_at=r.entered_at,
            submitted_at=r.submitted_at,
            device_fingerprint=r.device_fingerprint,
            session_token=r.session_token,
        ) for r in students
    ])
    counts["assignment_students"] = len(students)

    batches = list(ScanBatch.objects.filter(assignment_id=src.id).order_by("id"))
    batch_map: dict[int, int] = {}
    for b in batches:
        nb = ScanBatch.objects.create(
            org_id=b.org_id, assignment_id=dst.id,
            sheet_template_id=b.sheet_template_id,
            capture_channel=b.capture_channel, operator_id=b.operator_id,
            total_cards=b.total_cards, recognized_cards=b.recognized_cards,
            failed_cards=b.failed_cards, review_cards=b.review_cards,
            status=b.status, threshold_version=b.threshold_version,
            quality_report=b.quality_report, completed_at=b.completed_at,
        )
        batch_map[b.id] = nb.id
    counts["scan_batches"] = len(batches)

    cards = list(ScanCard.objects.filter(assignment_id=src.id).order_by("id"))
    card_map: dict[int, int] = {}
    for c in cards:
        nc = ScanCard.objects.create(
            org_id=c.org_id, scan_batch_id=batch_map[c.scan_batch_id],
            assignment_id=dst.id, sheet_template_id=c.sheet_template_id,
            template_version=c.template_version,
            # 不可变扫描图资产按 id 复用，不复制物理文件
            raw_asset_id=c.raw_asset_id,
            source_image_asset_id=c.source_image_asset_id,
            rectified_asset_id=c.rectified_asset_id,
            display_asset_id=c.display_asset_id,
            page_no=c.page_no, page_count_expected=c.page_count_expected,
            group_key=c.group_key, student_id=c.student_id,
            recognized_student_no=c.recognized_student_no,
            student_no_confidence=c.student_no_confidence,
            student_no_flags=c.student_no_flags,
            capture_channel=c.capture_channel, status=c.status,
            overall_confidence=c.overall_confidence,
            anchor_quality=c.anchor_quality,
            anchor_deviation=c.anchor_deviation,
            uncertain_items=c.uncertain_items,
            recognized_answers=c.recognized_answers,
            recognized_at=c.recognized_at,
            responses_written_at=c.responses_written_at,
            fail_reason=c.fail_reason,
            reviewed_by_id=c.reviewed_by_id, reviewed_at=c.reviewed_at,
        )
        card_map[c.id] = nc.id
    counts["scan_cards"] = len(cards)

    responses = list(Response.objects.filter(assignment_id=src.id).order_by("id"))
    response_map: dict[int, int] = {}
    # 先按 id 升序建壳；本作业 666 条全部为生效记录，无版本链冲突。
    for r in responses:
        if r.superseded_by_id is not None and r.superseded_by_id not in response_map:
            raise RuntimeError(f"作答 {r.id} 的版本链指向尚未复制的记录，需拓扑复制")
        nr = Response.objects.create(
            org_id=r.org_id, assignment_id=dst.id, student_id=r.student_id,
            paper_item_id=r.paper_item_id, source=r.source,
            answer_raw=r.answer_raw, answer_normalized=r.answer_normalized,
            answer_json=r.answer_json, scan_confidence=r.scan_confidence,
            scan_card_id=card_map.get(r.scan_card_id) if r.scan_card_id else None,
            image_asset_id=r.image_asset_id,
            superseded_by_id=response_map.get(r.superseded_by_id),
            supersede_reason=r.supersede_reason,
            answered_at=r.answered_at, elapsed_ms=r.elapsed_ms,
        )
        response_map[r.id] = nr.id
    counts["responses"] = len(responses)

    totals = list(StudentTotalScore.objects.filter(assignment_id=src.id))
    StudentTotalScore.objects.bulk_create([
        StudentTotalScore(
            org_id=t.org_id, assignment_id=dst.id, student_id=t.student_id,
            total_score=t.total_score, objective_score=t.objective_score,
            subjective_score=t.subjective_score,
            rank_in_class=t.rank_in_class, correct_count=t.correct_count,
            wrong_count=t.wrong_count, blank_count=t.blank_count,
            graded_at=t.graded_at,
        ) for t in totals
    ])
    counts["total_scores"] = len(totals)

    scores = list(ScoreResult.objects.filter(assignment_id=src.id))
    ScoreResult.objects.bulk_create([
        ScoreResult(
            org_id=s.org_id, assignment_id=dst.id, student_id=s.student_id,
            paper_item_id=s.paper_item_id,
            response_id=response_map.get(s.response_id) if s.response_id else None,
            score=s.score, max_score=s.max_score,
            is_correct=s.is_correct, method=s.method,
            confidence=s.confidence, state=s.state,
            ai_call_log_id=s.ai_call_log_id,
            score_points=s.score_points,
            deduction_reasons=s.deduction_reasons,
            graded_by_id=s.graded_by_id, graded_at=s.graded_at,
            confirmed_by_id=s.confirmed_by_id, confirmed_at=s.confirmed_at,
        ) for s in scores
    ])
    counts["score_results"] = len(scores)
    return counts


def _rect_diff(src: Assignment, dst: Assignment) -> dict:
    old = {
        (c.student_id, c.paper_item_id, c.part_index): c
        for c in SubjectiveCrop.objects.filter(assignment_id=src.id)
    }
    new = {
        (c.student_id, c.paper_item_id, c.part_index): c
        for c in SubjectiveCrop.objects.filter(assignment_id=dst.id)
    }
    expanded: list[dict] = []
    unchanged = 0
    missing = 0
    sides = Counter()
    clamped = 0
    ink_found = 0
    for key, nc in new.items():
        oc = old.get(key)
        if oc is None:
            missing += 1
            continue
        meta = (nc.rect_json or {}).get("_ink") or {}
        if meta.get("ink"):
            ink_found += 1
        if meta.get("expanded"):
            sides.update(meta.get("sides") or [])
            if meta.get("clamped"):
                clamped += 1
            o, n = oc.rect_json, nc.rect_json
            expanded.append({
                "student_id": nc.student_id,
                "sheet_seq": nc.sheet_seq,
                "part_index": nc.part_index,
                "old": {k: o.get(k) for k in ("x_mm", "y_mm", "w_mm", "h_mm")},
                "new": {k: n.get(k) for k in ("x_mm", "y_mm", "w_mm", "h_mm")},
                "ink": meta,
            })
        else:
            unchanged += 1
    return {
        "old_crops": len(old), "new_crops": len(new),
        "ink_found": ink_found, "expanded": len(expanded),
        "unchanged": unchanged, "new_only": missing,
        "sides": dict(sides), "clamped": clamped,
        "samples": expanded[:40],
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    src = Assignment.objects.filter(pk=SOURCE_ID).first()
    if src is None or SOURCE_TITLE_KEY not in (src.title or ""):
        raise RuntimeError(f"源作业 {SOURCE_ID} 不存在或标题不符")
    print(f"[SRC] {src.id} {src.title} status={src.status}")

    old_crop_count = SubjectiveCrop.objects.filter(assignment_id=src.id).count()
    old_crop_meta = sum(
        1 for c in SubjectiveCrop.objects.filter(assignment_id=src.id).iterator()
        if (c.rect_json or {}).get("_ink")
    )
    _expect("源作业旧切图仍为旧方案（无 _ink 元信息）", old_crop_meta, 0)

    dst = Assignment.objects.filter(title=CLONE_TITLE).order_by("-id").first()
    created = dst is None
    if created:
        with transaction.atomic():
            dst = _copy_assignment(src)
            counts = _clone_all(src, dst)
            print(f"[CLONE] new assignment id = {dst.id}")
            for k, v in counts.items():
                _expect(k, v, {
                    "assignment_students": 45, "scan_batches": 2,
                    "scan_cards": 23, "responses": 666,
                    "total_scores": 23, "score_results": 668,
                }[k])
    else:
        print(f"[CLONE] 复用已有副本 id = {dst.id}")
        if FORCE_RECROP:
            cards = ScanCard.objects.filter(assignment_id=dst.id)
            for c in cards:
                clear_crops_for_card(1, c.id)
            print("[CLONE] 已清空副本旧切图（资产不删）")

    new_crops = SubjectiveCrop.objects.filter(assignment_id=dst.id).count()
    if created or new_crops == 0 or FORCE_RECROP:
        result = generate_crops_for_assignment(1, dst.id, force=True)
        print("[RECROP]", result)
        if result["cards_failed"]:
            print(f"[WARN] {result['cards_failed']} 张卡重切失败，详见后端日志")

    _expect("副本切图数与原作业一致",
            SubjectiveCrop.objects.filter(assignment_id=dst.id).count(),
            old_crop_count)
    diff = _rect_diff(src, dst)
    print("[DIFF]", json.dumps({
        k: v for k, v in diff.items() if k != "samples"
    }, ensure_ascii=False))

    # 原作业契约：切图与 rect 一字未动
    _expect("原作业切图数未被改动",
            SubjectiveCrop.objects.filter(assignment_id=src.id).count(),
            old_crop_count)
    _expect("原作业仍无新方案元信息",
            sum(1 for c in SubjectiveCrop.objects.filter(assignment_id=src.id).iterator()
                if (c.rect_json or {}).get("_ink")), 0)

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "db": f"{DB['HOST']}:{DB['PORT']}/{DB['NAME']}",
        "source_assignment": {"id": src.id, "title": src.title},
        "clone_assignment": {"id": dst.id, "title": dst.title,
                             "publish_token": dst.publish_token},
        "review_url": f"http://127.0.0.1:5173/assignments/{dst.id}/review",
        "counts": counts if created else {},
        "crop_diff": diff,
    }
    out = OUT_DIR / "clone_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[REPORT]", out)
    print("[DONE] 副本作业 ID =", dst.id, " 验收入口：", report["review_url"])


if __name__ == "__main__":
    main()
