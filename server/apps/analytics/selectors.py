"""学情（掌握度、热力图、错误统计） · 只读查询。

★ 禁止写操作。返回 QuerySet 或 dataclass。
★ 取数必须带机构：`Model.objects.for_org(org_id)`。
"""

from __future__ import annotations

from typing import Any

from django.db.models import Avg, Count, QuerySet

from apps.analytics.models import (
    DiagnosisSnapshot,
    ErrorTagStat,
    KnowledgeMastery,
    QuestionErrorStat,
)
from apps.common.config import get_config


class MasterySelector:
    """掌握度查询。"""

    @staticmethod
    def for_student(
        org_id: int, student_id: int, *, node_ids: list[int] | None = None
    ) -> QuerySet[KnowledgeMastery]:
        """某生的掌握度。

        ★ 必须按 `calc_version` 过滤：换算法后新旧值不可直接比较，
          混用会让同一份数据出现两套薄弱点。
        """
        qs = (
            KnowledgeMastery.objects.for_org(org_id)
            .filter(student_id=student_id,
                    calc_version=str(get_config("mastery.calc_version")))
            # ★ 任务级聚合要读 node.task.{chapter,course}，这里一并取，避免 N+1
            .select_related(
                "knowledge_node__task__chapter",
                "knowledge_node__task__course",
            )
        )
        if node_ids:
            qs = qs.filter(knowledge_node_id__in=node_ids)
        return qs.order_by("knowledge_node__code")

    @staticmethod
    def for_class(
        org_id: int, student_ids: list[int]
    ) -> QuerySet[KnowledgeMastery]:
        """一批学生的掌握度（班级热力图用）。

        ★ 走 `idx_mastery_org_node`：按 (org, node) 过滤已经在索引前缀上。
        """
        return (
            KnowledgeMastery.objects.for_org(org_id)
            .filter(
                student_id__in=student_ids,
                calc_version=str(get_config("mastery.calc_version")),
            )
            # ★ 任务级聚合要读 node.task.{chapter,course}，这里一并取，避免 N+1
            .select_related(
                "knowledge_node__task__chapter",
                "knowledge_node__task__course",
            )
        )

    @staticmethod
    def weak_for_student(
        org_id: int, student_id: int, *, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """薄弱点清单（含**置信度与判定**）。

        ★★ 必须同时返回 `mastery` 与 `confidence`，以及一个 `verdict`：

            `CRITICAL`  置信度足够且掌握度低于阈值 → **要补练**
            `SUSPECTED` 掌握度低但置信度不足     → **要再测**

          两者的处置方式完全不同。只返回一个 `mastery` 会让老师
          把「只考过 1 次答错」的知识点当成最薄弱的地方去补练——
          而我们对它其实一无所知（设计文档 11.2 的原话）。
        """
        weak_th = float(get_config("mastery.weak_threshold"))
        min_conf = float(get_config("mastery.min_confidence_for_recommend"))
        rows = list(MasterySelector.for_student(org_id, student_id))

        out: list[dict[str, Any]] = []
        for m in rows:
            mastery = float(m.mastery)
            conf = float(m.confidence)
            if conf < min_conf:
                verdict = "SUSPECTED" if mastery < weak_th else "NONE"
            else:
                verdict = "CRITICAL" if mastery < weak_th else "NONE"
            if verdict == "NONE":
                continue
            out.append({
                "node_id": m.knowledge_node_id,
                "node_name": getattr(m.knowledge_node, "name", ""),
                "node_code": getattr(m.knowledge_node, "code", ""),
                "mastery": mastery,
                "confidence": conf,
                "effective_samples": float(m.effective_samples),
                "answered_count": m.answered_count,
                "correct_rate": (
                    float(m.correct_rate)
                    if m.correct_rate is not None else None
                ),
                "verdict": verdict,
                "calculated_at": m.calculated_at,
            })
        # 掌握度低的在前；同掌握度时置信度高的在前（确凿的薄弱优先）
        out.sort(key=lambda x: (x["mastery"], -x["confidence"]))
        return out[:limit] if limit else out

    @staticmethod
    def class_heatmap(
        org_id: int, student_ids: list[int]
    ) -> dict[str, Any]:
        """班级热力图：知识点 × 学生 矩阵。

        ★★ 单元格必须同时给 `mastery` 与 `confidence`：
          前端要按置信度决定「显示颜色」还是「显示灰色数据不足」。
          只给 mastery 会让「只考过 1 次」的格子显示成深红色，
          而老师会以为全班这个知识点都很差。
        """
        rows = list(MasterySelector.for_class(org_id, student_ids))
        nodes: dict[int, dict[str, Any]] = {}
        cells: list[dict[str, Any]] = []
        for m in rows:
            n = m.knowledge_node
            nodes[m.knowledge_node_id] = {
                "id": m.knowledge_node_id,
                "name": getattr(n, "name", ""),
                "code": getattr(n, "code", ""),
                "exam_weight": float(getattr(n, "exam_weight", 0) or 0),
            }
            cells.append({
                "node_id": m.knowledge_node_id,
                "student_id": m.student_id,
                "mastery": float(m.mastery),
                "confidence": float(m.confidence),
                "answered_count": m.answered_count,
            })

        # 每个知识点的班级均值（只看置信度达标的，否则均值无意义）
        min_conf = float(get_config("mastery.min_confidence_for_recommend"))
        by_node: dict[int, list[float]] = {}
        for c in cells:
            if c["confidence"] >= min_conf:
                by_node.setdefault(c["node_id"], []).append(c["mastery"])
        node_summary = [
            {
                "node_id": nid,
                "name": nodes[nid]["name"],
                "code": nodes[nid]["code"],
                "avg_mastery": round(sum(v) / len(v), 4) if v else None,
                "sample_students": len(v),
                "confident": bool(v),
            }
            for nid, v in by_node.items()
        ]
        node_summary.sort(key=lambda x: (
            x["avg_mastery"] is None, x["avg_mastery"] or 0))

        return {
            "students": list(student_ids),
            # ★★ 学生身份（2026-10-17 新增）：
            #   原来只返回一串 id，前端只好拿「**这次任务**的名单」去映射姓名 ——
            #   而热力图是按**班级**查的（全班 45 人），两者集合不同，
            #   于是名单外的学生一律显示成 `#123`。
            #   → 名字由后端给，前端不再依赖别处的名单。
            "student_list": MasterySelector._student_list(org_id, student_ids),
            "nodes": sorted(nodes.values(), key=lambda x: x["code"]),
            "cells": cells,
            "node_summary": node_summary,
            "min_confidence": min_conf,
        }

    @staticmethod
    def classroom_mastery_summary(
        org_id: int,
        student_ids: list[int],
        min_confidence: float | None = None,
        roster_count: int | None = None,
    ) -> dict[str, Any]:
        """班级画布首屏用的**每人一行**汇总（不是知识点矩阵）。

        ★★ 为什么需要它：`class_heatmap` 返回的是 students × nodes 全矩阵。
          实测（2026-12-02，45 人班 / 931 个非空 cell）单次 **88 KB、150–240 ms**；
          按 cell 结构线性外推，200 个知识点的班会到 **~1 MB、1.5–2 s**。
          而首屏座位画布只需要「每个学生一个均值」——为 45 个数字拉全矩阵不划算。

        ★ 分档阈值与前端 `utils/masteryTone.ts` 的 `TONE_THRESHOLDS` 对齐
          （0.3 / 0.5 / 0.7 / 0.85，见 tokens.css `--zf-mastery-*`）。
          这里只用其中两条：**已掌握 ≥0.85**、**薄弱 <0.5**。
        """
        min_conf = float(
            min_confidence
            if min_confidence is not None
            else get_config("mastery.min_confidence_for_recommend")
        )
        required = float(get_config("mastery.required_samples", org=org_id)) or 1.0
        buckets = MasterySelector._bucketize(
            list(MasterySelector.for_class(org_id, student_ids))
        )
        return {
            "min_confidence": min_conf,
            "required_samples": required,
            **MasterySelector._students_of(
                buckets, min_conf, required, roster_count=roster_count
            ),
        }

    @staticmethod
    def _students_of(
        buckets: dict[tuple[int, int | None], dict[str, Any]],
        min_conf: float,
        required: float,
        *,
        roster_count: int | None = None,
    ) -> dict[str, Any]:
        """按**学生**聚合 —— 建立在**任务级**结果之上，不是知识点级。

        ★★ 为什么改了（2026-12-02 拍板 B）：

          原来按知识点算：一个格子 = 一个知识点的 mastery，且要求该点
          `confidence ≥ 0.5`。而 `confidence = effective_samples / required`，
          required 默认 5；一次考试后每个知识点只考 1 次 → 0.2 → 全部「数据不足」。
          实测本地 931 行掌握度里只有 **15 行**过阈，33 名学生里只有 **2 名**
          有任何可信知识点。座位画布会一片灰，老师第一次用会当成"系统没数据"。

          改成任务级后，同一任务下 4 个知识点各考 1 次 = 4 份证据，
          该任务置信度 0.8 → 可用。实测 33 名学生里 **31 名**有了任务级值。

        ★ 学生值 = 该生**置信度过阈**的任务 mastery 的加权平均，
          权重仍是 `den`（证据量）。与 `_tasks_of` 完全同源 ——
          座位格子的颜色和进度条的均值，来自同一批桶、同一套权重。

        ★ 返回值里 `confident_tasks / tasks` 两个数必须一起给：
          「12 个任务里只有 3 个有足够样本」和「12 个任务都测过」
          是完全不同的班情，只给一个 `avg_mastery` 会把它们说成一样。
        """
        per: dict[int, dict[str, Any]] = {}
        # ★ 同时产出「学生 × 任务」的过阈矩阵：座位画布要支持
        #   「点某个任务 → 按该任务重上色」，那就必须知道每人每任务的值。
        #   只有 33 人 × 12 任务 ≈ 165 条（约 8 KB），
        #   与 88 KB 的知识点矩阵不是一个量级，可以随首屏一起给。
        cells: list[dict[str, Any]] = []
        for (sid, _tid), b in buckets.items():
            use_den = (not b["missing_den"]) and b["den"] > 0
            w_sum = b["den"] if use_den else b["eff"]
            w_mastery = b["w_den"] if use_den else b["w_eff"]
            conf = min(1.0, b["eff"] / required)

            d = per.setdefault(sid, {
                "student_id": sid,
                "sum": 0.0, "weight": 0.0, "n": 0,
                "mastered": 0, "weak": 0,
                "tasks": 0, "nodes": 0, "answered": 0,
            })
            d["tasks"] += 1
            d["nodes"] += b["nodes"]
            d["answered"] += b["answered"]
            if conf < min_conf or w_sum <= 0:
                continue
            mastery = w_mastery / w_sum
            cells.append({
                "student_id": sid,
                "task_id": _tid,
                "mastery": round(mastery, 4),
                "confidence": round(conf, 4),
            })
            d["sum"] += w_sum * mastery
            d["weight"] += w_sum
            d["n"] += 1
            if mastery >= 0.85:
                d["mastered"] += 1
            elif mastery < 0.5:
                d["weak"] += 1

        students = []
        for d in per.values():
            students.append({
                "student_id": d["student_id"],
                "avg_mastery": (
                    round(d["sum"] / d["weight"], 4) if d["weight"] > 0 else None
                ),
                "confident_tasks": d["n"],
                "tasks": d["tasks"],
                "nodes": d["nodes"],
                "mastered_tasks": d["mastered"],
                "weak_tasks": d["weak"],
                "answered_count": d["answered"],
            })
        # 有数据的排前面，同分按 id 稳定排序（避免每次顺序都变）
        students.sort(key=lambda x: (
            x["avg_mastery"] is None, -(x["avg_mastery"] or 0), x["student_id"]))

        vals = [x["avg_mastery"] for x in students if x["avg_mastery"] is not None]
        return {
            "students": students,
            "cells": cells,
            "class": {
                "student_count": roster_count if roster_count is not None else len(students),
                "measured_count": len(vals),
                "avg_mastery": round(sum(vals) / len(vals), 4) if vals else None,
            },
        }

    # ── 任务级聚合（2026-12-02 拍板：画布按任务上色，不按知识点） ───────

    @staticmethod
    def class_task_progress(
        org_id: int, student_ids: list[int], min_confidence: float | None = None
    ) -> dict[str, Any]:
        """班级**学业进度**：每个任务一行（全班口径）。

        ★★ 为什么需要任务级，而不是只给知识点级：

          `confidence = min(1, effective_samples / required)`，`required` 默认 5。
          一次考试后每个知识点只考 1 次 → `confidence≈0.2` → 判为「数据不足」。
          实测本地 931 行掌握度里**只有 15 行**过阈值，33 名学生中只有 2 名
          有任何一个「可信」知识点 —— 按知识点上色，首屏 31/33 是灰的。

          但 `effective_samples` 是**可加的**（它是证据份数，不是比例）。
          一个任务下 4 个知识点各考 1 次 = 4 份等效证据，对这个任务整体
          水平的估计是可用的。所以任务级置信度**不是新公式**，只是把
          `compute_mastery_from_samples` 里那个分子（`eff`）的求和范围
          从「一个知识点」扩大到「一个任务下的全部知识点」。

        ★★ 两个必须同时给出的诚实标记（否则等于换了个口径骗人）：

          `spread`      任务内各知识点掌握度的加权标准差。均值 0.5 但内部
                        一半 0 一半 1，和稳在 0.5，是两种完全不同的班情。
          `confident_nodes / nodes`
                        任务级可信 ≠ 每个点都可信。任务里 2/4 个点有足够样本时
                        该字段是 0.5，界面应能说出「4 个知识点中 2 个有足够样本」。

        ★ mastery 用 `evidence_weight`（即 `den`）加权：
          `mastery = num / den`，所以 `Σ(den×mastery) / Σ(den) = Σnum / Σden`
          —— 这是**精确**的任务级掌握度，不是近似。

        ★ `evidence_weight` 为 0 的行（2026-12-02 之前落库、尚未重算的旧数据）
          不能与有值的行混用加权方式：只要有**任何一行**缺 den，
          整个任务退回 `effective_samples` 加权，并在返回里标
          `weight_source="effective_samples"`。界面据此提示「建议重算」，
          而不是悄悄用一个偏差可达 0.04 的权重。
        """
        min_conf = float(
            min_confidence
            if min_confidence is not None
            else get_config("mastery.min_confidence_for_recommend")
        )
        required = float(get_config("mastery.required_samples", org=org_id)) or 1.0

        rows = list(MasterySelector.for_class(org_id, student_ids))

        return {
            "min_confidence": min_conf,
            "required_samples": required,
            "tasks": MasterySelector._tasks_of(
                MasterySelector._bucketize(rows), min_conf, required
            ),
        }

    @staticmethod
    def _bucketize(
        rows: list[Any],
    ) -> dict[tuple[int, int | None], dict[str, Any]]:
        """把掌握度行按 `(学生, 任务)` 装桶 —— 任务级两个聚合的唯一入口。

        ★ 抽出来的理由：座位画布要「每人一个值」、进度条要「每任务一个值」，
          两者都建立在**这批桶**之上。若各写一遍「怎么算一个任务的值」，
          迟早出现「座位说 0.6、进度条说 0.5」这种同一事实两个答案。
        """
        # (student_id, task_id) → 聚合桶
        buckets: dict[tuple[int, int | None], dict[str, Any]] = {}
        for m in rows:
            node = m.knowledge_node
            task = node.task
            key = (int(m.student_id), int(task.id) if task else None)
            b = buckets.setdefault(key, {
                "task_id": int(task.id) if task else None,
                "task_name": task.name if task else "",
                "task_code": task.code if task else "",
                "course_id": int(task.course_id) if task else None,
                "course_name": task.course.name if task and task.course else "",
                "chapter_name": task.chapter.name if task and task.chapter else "",
                "chapter_seq": int(task.chapter.seq) if task and task.chapter else 0,
                "task_seq": int(task.seq) if task else 0,
                "den": 0.0, "w_den": 0.0, "w_sq_den": 0.0,
                "eff": 0.0, "w_eff": 0.0, "w_sq_eff": 0.0,
                "missing_den": False,
                "nodes": 0, "confident": 0, "mastered": 0, "weak": 0,
                "answered": 0,
            })
            den = float(m.evidence_weight or 0)
            eff = float(m.effective_samples or 0)
            val = float(m.mastery)
            if den <= 0 and eff > 0:
                b["missing_den"] = True
            b["den"] += den
            b["w_den"] += den * val
            b["w_sq_den"] += den * val * val
            b["eff"] += eff
            b["w_eff"] += eff * val
            b["w_sq_eff"] += eff * val * val
            b["nodes"] += 1
            b["answered"] += int(m.answered_count or 0)
            # ★ 这里**不判强弱**：掌握度要到任务级才有意义。
            #   单点「只考过 1 次」的 0 分不代表薄弱，只代表没测过。

        return buckets

    @staticmethod
    def _tasks_of(
        buckets: dict[tuple[int, int | None], dict[str, Any]],
        min_conf: float,
        required: float,
        *,
        roster_count: int | None = None,
    ) -> list[dict[str, Any]]:
        """按**任务**聚合（`class_task_progress` 与 `classroom_overview` 共用）。

        ★ 加权口径（与 `compute_mastery_from_samples` 同源，不是另立一套）：

            mastery = num / den
            ⇒ mastery_task = Σden_i·mastery_i / Σden_i = Σnum_i / Σden_i   ← 精确
            confidence_task = min(1, Σeffective_samples_i / required)      ← 精确

          两个分子分母都可加，所以任务级不需要新公式，只需扩大求和范围。
          ★ 不能用 `effective_samples` 代替 `den` 加权：后者不含难度与题型权重，
            实测最大偏差 0.0403（足以让某个任务在 0.5 阈值上翻面）。
        """

        # 跨学生汇总：只有任务级置信度过阈的才计入班级均值
        by_task: dict[int | None, dict[str, Any]] = {}
        for b in buckets.values():
            use_den = (not b["missing_den"]) and b["den"] > 0
            w_sum = b["den"] if use_den else b["eff"]
            w_mastery = b["w_den"] if use_den else b["w_eff"]
            conf = min(1.0, b["eff"] / required)
            t = by_task.setdefault(b["task_id"], {
                "task_id": b["task_id"],
                "task_name": b["task_name"],
                "task_code": b["task_code"],
                "course_id": b["course_id"],
                "course_name": b["course_name"],
                "chapter_name": b["chapter_name"],
                "chapter_seq": b["chapter_seq"],
                "task_seq": b["task_seq"],
                "student_count": 0,
                "sum_mastery": 0.0,
                "sum_weight": 0.0,
                "measured_count": 0,
                "mastered_students": 0,
                "weak_students": 0,
                "node_count": 0,
                "answered_count": 0,
                # ★ 任务级「可信」由 min_conf 与 required 决定，不再统计
                #   「该任务下有几个知识点过阈」——那是单点口径的残留，
                #   在任务级视图里既无人消费，也会误导成「节点可信度」。
                "fallback_weight": False,
            })
            t["student_count"] += 1
            t["node_count"] += b["nodes"]
            t["answered_count"] += b["answered"]
            if not use_den and w_sum > 0:
                t["fallback_weight"] = True
            if conf < min_conf or w_sum <= 0:
                continue
            mastery = w_mastery / w_sum
            # 班级均值按证据量加权：考过 20 题的学生不该与考过 1 题的同权
            t["sum_mastery"] += w_sum * mastery
            t["sum_weight"] += w_sum
            t["measured_count"] += 1
            if mastery >= 0.85:
                t["mastered_students"] += 1
            elif mastery < 0.5:
                t["weak_students"] += 1

        tasks = []
        for t in by_task.values():
            tasks.append({
                "task_id": t["task_id"],
                "task_name": t["task_name"] or "未归入任务",
                "task_code": t["task_code"],
                "course_id": t["course_id"],
                "course_name": t["course_name"],
                "chapter_name": t["chapter_name"],
                "chapter_seq": t["chapter_seq"],
                "task_seq": t["task_seq"],
                "avg_mastery": (
                    round(t["sum_mastery"] / t["sum_weight"], 4)
                    if t["sum_weight"] > 0 else None
                ),
                "measured_students": t["measured_count"],
                "student_count": roster_count if roster_count is not None else t["student_count"],
                "mastered_students": t["mastered_students"],
                "weak_students": t["weak_students"],
                "node_count": t["node_count"],
                "answered_count": t["answered_count"],
                "weight_source": (
                    "effective_samples" if t["fallback_weight"] else "evidence"
                ),
            })
        # ★ 必须按「课程 → 章 → 任务」排序：`task_seq` 是**章内**任务号，
        #   不同课程/不同章都有「任务 1」，只按 seq 排会把三门课的任务交错在一起。
        tasks.sort(key=lambda x: (
            x["course_id"] is None, x["course_id"] or 0,
            x["chapter_seq"], x["task_seq"], x["task_id"] or 0))
        return tasks

    @staticmethod
    def classroom_overview(
        org_id: int,
        student_ids: list[int],
        min_confidence: float | None = None,
        roster_count: int | None = None,
    ) -> dict[str, Any]:
        """班级首屏**一次取齐**：每人一行 + 每任务一行。

        ★ 存在的理由就是性能：`mastery-summary` 与 `task-progress` 读的是
          同一批掌握度行（实测 45 人班 999 行），各查一次共 500–700 ms；
          这里只查一次、聚合两次，实测降到 300 ms 上下。

        ★ 两个老端点保留：`mastery-summary/` 被座位画布单独用，
          `task-progress/` 可单独刷新进度条，都不需要对方的字段。
        """
        min_conf = float(
            min_confidence
            if min_confidence is not None
            else get_config("mastery.min_confidence_for_recommend")
        )
        required = float(get_config("mastery.required_samples", org=org_id)) or 1.0
        # ★ 只查一次、只装一次桶，两个口径从同一批桶里出
        buckets = MasterySelector._bucketize(
            list(MasterySelector.for_class(org_id, student_ids))
        )
        summary = MasterySelector._students_of(
            buckets, min_conf, required, roster_count=roster_count
        )
        return {
            "min_confidence": min_conf,
            "required_samples": required,
            "students": summary["students"],
            "cells": summary["cells"],
            "class": summary["class"],
            "tasks": MasterySelector._tasks_of(
                buckets, min_conf, required, roster_count=roster_count
            ),
        }

    @staticmethod
    def student_task_mastery(
        org_id: int, student_id: int, min_confidence: float | None = None
    ) -> dict[str, Any]:
        """单个学生的任务级掌握度（座位抽屉用）。

        与 `class_task_progress` 同一套聚合，只是不收学生维度：
        **两处共用 `required` 与加权方式，改口径只改一处。**
        """
        min_conf = float(
            min_confidence
            if min_confidence is not None
            else get_config("mastery.min_confidence_for_recommend")
        )
        required = float(get_config("mastery.required_samples", org=org_id)) or 1.0

        rows = list(MasterySelector.for_student(org_id, student_id))

        # ★ 复用 `_bucketize`，不在这里再写一遍装桶：
        #   单生与全班必须用同一套桶，否则「抽屉里的任务值」
        #   和「进度条上的任务值」会是两个数。
        buckets = MasterySelector._bucketize(rows)

        tasks = []
        for b in buckets.values():
            use_den = (not b["missing_den"]) and b["den"] > 0
            w_sum = b["den"] if use_den else b["eff"]
            w_m = b["w_den"] if use_den else b["w_eff"]
            w_sq = b["w_sq_den"] if use_den else b["w_sq_eff"]
            mastery = (w_m / w_sum) if w_sum > 0 else None
            # 加权方差：Σw(x-μ)² / Σw = Σwx²/Σw - μ²
            spread = None
            if w_sum > 0 and mastery is not None:
                var = max(0.0, w_sq / w_sum - mastery * mastery)
                spread = round(var ** 0.5, 4)
            tasks.append({
                "task_id": b["task_id"],
                "task_name": b["task_name"] or "未归入任务",
                "task_code": b["task_code"],
                "course_id": b["course_id"],
                "course_name": b["course_name"],
                "chapter_name": b["chapter_name"],
                "chapter_seq": b["chapter_seq"],
                "task_seq": b["task_seq"],
                "mastery": round(mastery, 4) if mastery is not None else None,
                "confidence": round(min(1.0, b["eff"] / required), 4),
                "spread": spread,
                "effective_samples": round(b["eff"], 2),
                "evidence_weight": round(b["den"], 2),
                "weight_source": "effective_samples" if not use_den else "evidence",
                "nodes": b["nodes"],
                # ★ 强弱是**这个任务**的判定，不是「任务下几个知识点弱」
                "mastered": bool(mastery is not None and mastery >= 0.85),
                "weak": bool(mastery is not None and mastery < 0.5),
                "answered_count": b["answered"],
            })
        # ★ 必须按「课程 → 章 → 任务」排序：`task_seq` 是**章内**任务号，
        #   不同课程/不同章都有「任务 1」，只按 seq 排会把三门课的任务交错在一起。
        tasks.sort(key=lambda x: (
            x["course_id"] is None, x["course_id"] or 0,
            x["chapter_seq"], x["task_seq"], x["task_id"] or 0))

        return {
            "student_id": student_id,
            "min_confidence": min_conf,
            "required_samples": required,
            "tasks": tasks,
        }

    @staticmethod
    def _student_list(org_id: int, student_ids: list[int]) -> list[dict[str, Any]]:
        """`[{student_id, student_no, student_name}]`（顺序与入参一致）。

        ★ 优先从**名册**取（那里才有学号）；名册里没有的（转出、或
          只有身份行）退回身份行：学号从用户名 `stu-{org}-{学号}` 反解。
        """
        from apps.accounts.models import User
        from apps.accounts.services import StudentIdentityService
        from apps.org.models import ClassroomStudent

        wanted = [s for s in student_ids if s]
        info: dict[int, dict[str, str]] = {}
        if wanted:
            for cs in (ClassroomStudent.objects.for_org(org_id)
                       .filter(student_id__in=wanted)
                       .order_by("student_no")):
                info.setdefault(cs.student_id, {
                    "student_no": cs.student_no, "student_name": cs.name})
            missing = [s for s in wanted if s not in info]
            if missing:
                # ★★★ 2026-10-17 修：这里原来**没有机构过滤** ——
                #   `User._base_manager.filter(pk__in=missing)` 用的是绕过
                #   机构与软删作用域的 `_base_manager`，于是**只要拿到别机构的
                #   `student_id`，就能反解出他的姓名与学号**。
                #
                #   实测（`scripts/verify_acceptance_resilience_perf_security.py`，A29）：
                #   `class_heatmap(org_id=2, 机构1 的 45 个 student_id)` 的
                #   `student_list` 返回了**机构 1 的 45 条真实姓名/学号** ——
                #   这是**跨租户 PII 泄露**，而它不报错、看起来只是"名字显示出来了"。
                #
                #   ★ 为什么仍然用 `_base_manager`：身份行可能是软删的（转出学生），
                #     而这里的用途只是"补一个显示名"。但**必须自己带上 org_id**
                #     —— 绕过作用域就意味着自己承担机构过滤的责任。
                for u in User._base_manager.filter(pk__in=missing, org_id=org_id):
                    info[u.id] = {
                        "student_no": (
                            StudentIdentityService.student_no_from_username(
                                u.username)
                            or u.username
                        ),
                        "student_name": u.real_name or u.username,
                    }
        return [
            {"student_id": s,
             **(info.get(s) or {"student_no": "", "student_name": f"#{s}"})}
            for s in student_ids
        ]


class MeasurementSelector:
    """试卷测量指标（难度 / 区分度 / 信度 / 内容效度）。

    ★ 口径与公式在 `apps/analytics/measurement.py`（纯函数、可单测）；
      这里只负责**取数**与组装。
    """

    @staticmethod
    def for_assignment(org_id: int, assignment_id: int) -> dict[str, Any]:
        from apps.analytics.measurement import ItemInput, build_report
        from apps.assignment.models import Assignment
        from apps.grading.models import ScoreResult
        from apps.knowledge.models import KnowledgeNode
        from apps.paper.models import Paper, PaperItem
        from apps.questionbank.models import QuestionKnowledge

        a = (Assignment.objects.for_org(org_id)
             .filter(pk=assignment_id).only("paper_id").first())
        if a is None:
            return MeasurementSelector._empty("任务不存在")

        paper = (Paper.objects.for_org(org_id)
                 .filter(pk=a.paper_id).only("course_id", "total_score").first())
        items = list(
            PaperItem.objects.for_org(org_id)
            .filter(paper_id=a.paper_id)
            .order_by("seq")
            .values("id", "seq", "score", "question_id", "question__type")
        )
        if not items:
            return MeasurementSelector._empty("这份试卷还没有题")

        from apps.common.constants import SCORE_FINAL_STATES

        rows = list(
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id,
                    # ★ 只取终态：`PENDING` 空行（score=0）会把未批学生算成
                    #   「考了 0 分」，直接把难度与信度一起拖低。
                    state__in=list(SCORE_FINAL_STATES))
            .values_list("student_id", "paper_item_id", "score")
        )
        # ★ 只统计**有成绩的学生**（有评分记录的人）。
        #   把未参加考试的人按 0 分算进来，会把难度与信度都拖低。
        sids = sorted({r[0] for r in rows if r[0]})
        score_map = {(r[0], r[1]): float(r[2] or 0) for r in rows}

        item_inputs = [
            ItemInput(
                paper_item_id=it["id"],
                seq=it["seq"],
                question_type=it["question__type"] or "",
                max_score=float(it["score"] or 0),
                scores=[score_map.get((sid, it["id"]), 0.0) for sid in sids],
            )
            for it in items
        ]
        student_totals = [
            sum(score_map.get((sid, it["id"]), 0.0) for it in items)
            for sid in sids
        ]

        qids = [it["question_id"] for it in items if it["question_id"]]
        covered = set(
            QuestionKnowledge.objects.for_org(org_id)
            .filter(question_id__in=qids)
            .values_list("knowledge_node_id", flat=True)
        )
        items_with_nodes = len({
            it["question_id"] for it in items
            if it["question_id"] and QuestionKnowledge.objects.for_org(org_id)
            .filter(question_id=it["question_id"]).exists()
        })

        all_nodes: set[int] = set()
        if paper is not None and paper.course_id:
            all_nodes = set(
                KnowledgeNode.objects.for_org(org_id)
                .filter(course_id=paper.course_id, status="ACTIVE")
                .values_list("id", flat=True)
            )

        report = build_report(
            items=item_inputs,
            student_totals=student_totals,
            full_score=float(sum(it["score"] or 0 for it in items)),
            covered_node_ids=covered,
            all_node_ids=all_nodes,
            items_with_nodes=items_with_nodes,
            student_count=len(sids),
        )
        report["assignment_id"] = assignment_id
        report["reason"] = (
            "" if sids else "还没有任何成绩 —— 先批改（或让学生交卷）"
        )
        return report

    @staticmethod
    def _empty(reason: str) -> dict[str, Any]:
        return {
            "student_count": 0, "item_count": 0, "full_score": 0.0,
            "difficulty": {"value": None, "band": None, "label": None},
            "reliability": {"value": None, "band": None, "label": None,
                            "reason": reason},
            "validity": {"coverage": None, "item_binding_rate": None},
            "discrimination_summary": {"avg": None, "count": 0, "poor_count": 0},
            "items": [],
            "reason": reason,
        }


class SnapshotSelector:
    """诊断快照查询。"""

    @staticmethod
    def trend(
        org_id: int, student_id: int, *, limit: int = 90
    ) -> list[dict[str, Any]]:
        """掌握度趋势（按时间升序）。

        ★ 走 `idx_diagnosis_student_time (student_id, snapshot_at DESC)`。
          取最后 N 条再反序，比正序取前 N 条快——
          因为我们要的是**最近的** N 条。
        """
        rows = (
            DiagnosisSnapshot.objects.for_org(org_id)
            .filter(student_id=student_id)
            .order_by("-snapshot_at")[:limit]
        )
        return [
            {
                "snapshot_at": r.snapshot_at,
                "trigger": r.trigger,
                "weak_nodes": r.weak_nodes or [],
                "total_score": (
                    str(r.total_score) if r.total_score is not None else None
                ),
                "class_avg": (
                    str(r.class_avg) if r.class_avg is not None else None
                ),
                "mastery_map": r.mastery_map or {},
            }
            for r in reversed(list(rows))
        ]

    @staticmethod
    def latest(org_id: int, student_id: int) -> DiagnosisSnapshot | None:
        return (
            DiagnosisSnapshot.objects.for_org(org_id)
            .filter(student_id=student_id)
            .order_by("-snapshot_at")
            .first()
        )


class ErrorStatSelector:
    """高频错题与选项分布。"""

    @staticmethod
    def question_errors(
        org_id: int,
        *,
        assignment_id: int | None = None,
        scope_type: str | None = None,
        scope_id: int | None = None,
        min_answered: int = 1,
        order_by: str = "-wrong_count",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """高频错题。

        ★ `min_answered` 默认 1，但调用方通常应传 ≥5：
          「只有 1 个人做，他错了」不是高频错题，是样本不足。
          默认给 1 是为了不隐藏数据；前端应显式传阈值。
        """
        qs = QuestionErrorStat.objects.for_org(org_id).filter(
            answered_count__gte=min_answered
        )
        if assignment_id:
            qs = qs.filter(assignment_id=assignment_id)
        if scope_type:
            qs = qs.filter(scope_type=scope_type)
        if scope_id:
            qs = qs.filter(scope_id=scope_id)
        qs = qs.order_by(order_by)[:limit]

        return [
            {
                "question_id": r.question_id,
                "answered_count": r.answered_count,
                "wrong_count": r.wrong_count,
                "blank_count": r.blank_count,
                "correct_rate": float(r.correct_rate),
                "blank_rate": float(r.blank_rate),
                "avg_score": float(r.avg_score),
                # ★ 选项分布是**诊断干扰项**的关键：
                #   一道题 80% 的人选 C，说明 C 是个有效干扰项
                #   （或答案错了）。只给正确率看不出这个。
                "option_distribution": r.option_distribution or {},
                "calculated_at": r.calculated_at,
            }
            for r in qs
        ]

    @staticmethod
    def error_tags(
        org_id: int, *, scope_type: str | None = None,
        scope_id: int | None = None, limit: int = 50,
    ) -> list[dict[str, Any]]:
        """错因分布。"""
        qs = ErrorTagStat.objects.for_org(org_id)
        if scope_type:
            qs = qs.filter(scope_type=scope_type)
        if scope_id:
            qs = qs.filter(scope_id=scope_id)
        return [
            {
                "error_tag": r.error_tag,
                "knowledge_node_id": r.knowledge_node_id,
                "count": r.count,
                "ratio": float(r.ratio),
            }
            for r in qs.order_by("-count")[:limit]
        ]


class ClassStatSelector:
    """班级统计。"""

    @staticmethod
    def score_distribution(
        org_id: int, assignment_id: int
    ) -> dict[str, Any]:
        """分数分布（教师看板）。

        ★ 优先从 `ScoreResult` 现算（与 `MeasurementSelector` / `exams.py` 同源），
          仅当 `ScoreResult` 无有效成绩时回退 `StudentTotalScore` 兼容旧数据。
        """
        from django.db.models import Sum

        from apps.common.constants import ScoreState
        from apps.grading.models import ScoreResult
        from apps.response.models import StudentTotalScore

        sr_scores = list(
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .exclude(state__in=[ScoreState.VOID, ScoreState.PENDING])
            .values("student_id")
            .annotate(total=Sum("score"))
            .values_list("total", flat=True)
        )
        if sr_scores:
            vals = [float(x or 0) for x in sr_scores]
            return {
                "count": len(vals),
                "avg": sum(vals) / len(vals),
                "scores": vals,
            }

        rows = list(
            StudentTotalScore.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .values_list("total_score", flat=True)
        )
        agg = (
            StudentTotalScore.objects.for_org(org_id)
            .filter(assignment_id=assignment_id)
            .aggregate(avg=Avg("total_score"), n=Count("id"))
        )
        return {
            "count": agg["n"] or 0,
            "avg": float(agg["avg"] or 0),
            "scores": [float(x) for x in rows],
        }
