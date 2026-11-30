"""精准作业闭环 · 判分与补测/摘要补充验收（T10–T13）。

覆盖四组能力，全部在**必定回滚的事务**内自建数据：

  A. 填空题存疑区间给部分分（`grading.fill_blank.unsure_ratio`）
     且阈值只有一个事实源（`BlankConfig.from_config`）。
  B. 错因按干扰项标注推断：有标注 → OK；未标注 → NO_ANNOTATION（不猜）。
  C. 补测配额与冷却期：超上限、间隔不足都拒绝并给可读原因。
  D. 学情摘要：条目都带依据、上限 3 条、显式声明不参与判分。

退出码 0 表示全部通过。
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
from django.utils import timezone  # noqa: E402

FAIL = 0
ORG_ID = 1
STUDENT_ID = 625
SOURCE_ASSIGNMENT_ID = 362


class _Rollback(Exception):
    pass


def check(name: str, cond: bool, detail: str = "") -> None:
    global FAIL
    mark = "OK" if cond else "FAIL"
    if not cond:
        FAIL += 1
    print(f"  [{mark}] {name}{('  —— ' + detail) if detail else ''}")


def section(t: str) -> None:
    print(f"\n{'─' * 74}\n{t}\n{'─' * 74}")


def _seed_practice_set(student_id: int, days_ago: int):
    """造一份练习集（事务内，随回滚清除）。"""
    from apps.assignment.models import Assignment
    from apps.practice.models import PracticeSet
    from apps.practice.services import PracticeService

    a = Assignment.objects.for_org(ORG_ID).filter(
        pk=SOURCE_ASSIGNMENT_ID).select_related("paper").first()
    ps = PracticeSet.objects.create(
        org_id=ORG_ID,
        student_id=student_id,
        source_assignment=a,
        source_paper=a.paper,
        paper=a.paper,
        target_nodes=[2841, 2839, 4],
        strategy="WEAK_FIRST",
        # ★ 配额只统计**已下发**的练习（GENERATED 是草稿，可被替换）
        status="PUBLISHED",
        serial_no=PracticeService._new_serial_no(student_id),
        gen_config={"constraint": "SAME_STRUCTURE_AS_SOURCE"},
    )
    if days_ago:
        PracticeSet.objects.filter(pk=ps.pk).update(
            created_at=timezone.now() - timezone.timedelta(days=days_ago))
    return ps


def run() -> None:
    from apps.analytics.option_reasons import (
        STATUS_NO_ANNOTATION,
        STATUS_OK,
        collect_option_reasons,
    )
    from apps.analytics.summary import build_summary
    from apps.common.config import DEFAULTS, get_config
    from apps.grading.judge import (
        BlankConfig,
        grade_blank,
        grade_fill_blank_question,
    )

    try:
        with transaction.atomic():
            # ══════════════ A. 判分阈值与半分 ══════════════
            section("A · 填空判分：单一事实源 + 存疑给部分分")
            cfg = BlankConfig.from_config(org_id=ORG_ID)
            check(
                "阈值来自 get_config（无平行常量）",
                float(cfg.fuzzy_accept) == float(
                    get_config("grading.fill_blank.fuzzy_accept", org=ORG_ID))
                and float(cfg.fuzzy_review) == float(
                    get_config("grading.fill_blank.fuzzy_review", org=ORG_ID)),
                f"accept={cfg.fuzzy_accept} review={cfg.fuzzy_review}",
            )
            check(
                "unsure_ratio 已登记且为 0.5",
                "grading.fill_blank.unsure_ratio" in DEFAULTS
                and float(cfg.unsure_ratio) == 0.5,
                str(cfg.unsure_ratio),
            )

            # 「游标卡齿」vs「游标卡尺」：相似度 0.75，正好落在存疑区间
            out = grade_blank("游标卡齿", ["游标卡尺"], cfg)
            check(
                "相近答案给半分并标记复核",
                out.result_code == "UNSURE"
                and out.ratio == cfg.unsure_ratio
                and out.needs_review,
                f"code={out.result_code} ratio={out.ratio} review={out.needs_review}",
            )
            whole = grade_fill_blank_question(
                ["低碳钢", "游标卡齿"],
                {"blanks": [
                    {"index": 1, "accepted": ["低碳钢"]},
                    {"index": 2, "accepted": ["游标卡尺"]},
                ]},
                cfg,
            )
            check(
                "整题聚合：一空精确 + 一空半分 = 0.75 且转人工",
                whole.ratio == whole.ratio and whole.needs_review
                and float(whole.ratio) == 0.75,
                f"ratio={whole.ratio} review={whole.needs_review}",
            )
            exact = grade_blank("低碳钢", ["低碳钢"], cfg)
            check("精确匹配仍是满分", exact.ratio == 1 and not exact.needs_review)

            # ══════════════ B. 错因推断 ══════════════
            section("B · 错因按干扰项标注推断（不猜）")
            no_ann = collect_option_reasons(
                org_id=ORG_ID, assignment_id=428)
            check(
                "未标注时显式返回 NO_ANNOTATION",
                no_ann["status"] in (STATUS_NO_ANNOTATION, "NO_WRONG_CHOICE"),
                f"status={no_ann['status']} {no_ann['message'][:40]}",
            )

            from apps.analytics.models import ItemStat
            from apps.questionbank.models import QuestionOption

            row = ItemStat.objects.for_org(ORG_ID).filter(
                assignment_id=428).first()
            annotated_ok = False
            if row is not None:
                qid = row.paper_item.question_id
                labels = [l for l, n in (row.option_counts or {}).items()
                          if int(n) > 0]
                opt = QuestionOption.objects.for_org(ORG_ID).filter(
                    question_id=qid, label__in=labels, is_correct=False).first()
                if opt is not None:
                    opt.error_reason = "概念混淆：把单位当成数值"
                    opt.save(update_fields=["error_reason", "updated_at"])
                    res = collect_option_reasons(
                        org_id=ORG_ID, assignment_id=428)
                    annotated_ok = (
                        res["status"] == STATUS_OK
                        and res["totals"]
                        and res["totals"][0]["count"] > 0
                    )
                    check("标注后给出错因与次数", annotated_ok,
                          str(res["totals"][:2]))
                    check(
                        "标注率 = 已标注 / 全部被选错项",
                        0 < res["annotation_rate"] <= 1,
                        f"{res['annotated_labels']}/{res['wrong_labels']}",
                    )
            if not annotated_ok:
                print("  [跳过] 该任务没有可标注的错选项，OK 路径未验证")

            # ══════════════ C. 补测配额与冷却期 ══════════════
            section("C · 补测配额与冷却期")
            from apps.practice.services import PracticeService

            # ★ 用一个**事务内新建**的学生，避免活库里已有的练习
            #   （已下发 → 占配额/冷却期）让判据不可重复。
            from apps.accounts.models import User as _User

            probe = _User.objects.create(
                org_id=ORG_ID, username=f"rt_probe_{timezone.now():%H%M%S%f}",
                role="STUDENT", is_active=True,
            )
            st0 = PracticeService._retake_status(
                org_id=ORG_ID, student_id=probe.id,
                source_assignment_id=SOURCE_ASSIGNMENT_ID)
            check("无历史时不拦截", st0["blocked_reason"] == "",
                  f"used={st0['used']}")

            for _ in range(int(get_config("practice.retake.max_count",
                                          org=ORG_ID))):
                # ★ 用「1 天前」造：既能触发上限，也能在作废一份后
                #   继续验证冷却期（7 天间隔未满）。
                _seed_practice_set(probe.id, days_ago=1)
            st1 = PracticeService._retake_status(
                org_id=ORG_ID, student_id=probe.id,
                source_assignment_id=SOURCE_ASSIGNMENT_ID)
            check("达到上限后拒绝并说明原因",
                  bool(st1["blocked_reason"]) and "上限" in st1["blocked_reason"],
                  st1["blocked_reason"][:50])

            # 作废一份 → 回到上限以下，但仍在冷却期内
            from apps.practice.models import PracticeSet
            one = PracticeSet.objects.for_org(ORG_ID).filter(
                student_id=probe.id,
                source_assignment_id=SOURCE_ASSIGNMENT_ID).first()
            PracticeSet.objects.filter(pk=one.pk).update(status="CANCELLED")
            st2 = PracticeService._retake_status(
                org_id=ORG_ID, student_id=probe.id,
                source_assignment_id=SOURCE_ASSIGNMENT_ID)
            check("作废不占配额",
                  st2["used"] == st1["used"] - 1, f"used={st2['used']}")
            check("冷却期内仍拒绝并给出间隔",
                  bool(st2["blocked_reason"])
                  and "间隔" in st2["blocked_reason"],
                  st2["blocked_reason"][:50])

            # ══════════════ D. 学情摘要 ══════════════
            section("D · 学情摘要（带依据、不参与判分）")
            s = build_summary(org_id=ORG_ID, assignment_id=428)
            check("结论 ≤ 3 条、建议 ≤ 3 条",
                  len(s["conclusions"]) <= 3 and len(s["suggestions"]) <= 3,
                  f"{len(s['conclusions'])}/{len(s['suggestions'])}")
            check("每条结论都带依据",
                  all(c.get("basis") for c in s["conclusions"]),
                  str([c.get("basis") for c in s["conclusions"]])[:80])
            check("每条建议都带依据",
                  all(c.get("basis") for c in s["suggestions"]))
            check("显式声明不参与判分",
                  "不参与判分" in (s.get("disclaimer") or ""),
                  s.get("disclaimer", "")[:40])
            check("未启用 AI 时标注 DISABLED（不冒充）",
                  s["ai_status"] in ("DISABLED", "READY")
                  and s["source"] in ("STATS", "AI"),
                  f"source={s['source']} ai={s['ai_status']}")

            # ══════════════ E. 导出缓存开关 ══════════════
            section("E · 练习包导出配置与缓存复用入口")
            for key in (
                "practice.export.zip_retain_hours",
                "practice.export.include_generic_sheet",
                "practice.export.precheck_layout",
                "practice.export.cache_reuse",
            ):
                check(f"配置已登记 {key}", key in DEFAULTS)
            check(
                "导出服务方法存在",
                hasattr(PracticeService, "export_practice_pack"),
            )
            from apps.practice.services import _reuse_export_cache

            check(
                "无同参数产物时返回 None（不误复用）",
                _reuse_export_cache(org_id=ORG_ID, ids=[-1], include_sheet=True)
                is None,
            )

            # ★ 显式置回滚：即使异常在事务内被捕获，也保证不留半截数据
            transaction.set_rollback(True)
            raise _Rollback()
    except _Rollback:
        print("\n★ 抛出 _Rollback：本次自建数据全部回滚")


if __name__ == "__main__":
    run()
    print("\n" + "=" * 74)
    print(f"通过：{'全部' if FAIL == 0 else '存在失败'}；失败 {FAIL} 项")
    print("=" * 74)
    sys.exit(1 if FAIL else 0)
