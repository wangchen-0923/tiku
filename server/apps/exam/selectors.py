"""真题库 · 读侧（考点画像）。

★ 分层约定：**读操作一律在这里**，service 只写。视图与序列化器不要自己拼
  QuerySet——「哪些真题算进画像」这个判据一旦写两遍就会分叉，分叉后
  不报错，只会在某一天出现两个页面数字不一致。

一、考点画像回答的是三个问题
--------------------------
1. **考了几次**（`total` / 逐年分布 / 近 3 年趋势）
2. **考到哪一层**（`level_distribution`，四档 + 未标）
3. **爱不爱配图**（`figure`）

二、三条统计口径（写在代码里，也写在这里，避免各页各算）
----------------------------------------------------
① **只算 `verified=True` 的卷子**（默认）。理由见 `models.py` 硬约束 2。
   关闭要显式传 `verified_only=False`，且响应里带 `scope.verified_only=False`，
   前端必须显示「含未校卷」——否则老师拿着含错题的统计去定出题深度。

② **「近 3 年」相对的是库里最新一年，不是今年。**
   真题库可能只录到 2019 年。若拿 `date.today()` 算窗口，全部落空，
   画像会显示「近 3 年 0 次」，而实际上最后三年每年都考 —— 这是最坏的一种错：
   数字看着正常、结论完全相反。因此窗口锚点取 `max(paper.year)`，
   并在 `recent.window` 里把窗口年份一起返回，前端显示「近 3 年（2023–2025）」。

③ **一道题挂多个知识点时，每个点的画像都算它一次。**
   所以各点 `total` 之和 ≥ 课程真题总数，这是对的，不是重复统计。
   但**没有任何知识点的题不计入任何点**，必须单独报 `unassigned_items`：
   「这个点考了 0 次」和「这题还没归点」看起来一模一样，而后者是老师自己
   漏了一步，前者才是真的没考过。

四、趋势判据（可解释，不猜）
--------------------------
`NEW`（前 3 年 0 次、近 3 年有）/ `UP` / `FLAT` / `DOWN` /
`UNKNOWN`（库里卷子年份跨度不足 3 年，判不了）。
★ 跨度不足时**宁可说判不了**，也不拿两年数据说「上升」。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from django.db.models import Count, Max, Q

from apps.common.constants import CognitiveLevel, QuestionType

from .models import ExamItem, ExamItemNode

#: 趋势窗口长度（年）
_WINDOW = 3

#: 判「常配图」的阈值：配图题占比 ≥ 40%
_FIGURE_HOT = 0.4


def _labels(choices) -> dict[str, str]:
    return {value: str(label) for value, label in choices.choices}


_LEVEL_LABEL = _labels(CognitiveLevel)
_TYPE_LABEL = _labels(QuestionType)


class ExamProfile:
    """考点画像与课程热度。全部现算，不建缓存表。"""

    # ══════════════════════════════════════════════════════════
    #  基础查询
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _base_items(*, org_id: int, verified_only: bool):
        qs = ExamItem.objects.for_org(org_id).select_related("paper")
        if verified_only:
            qs = qs.filter(paper__verified=True)
        return qs

    @staticmethod
    def _count(qs) -> int:
        """数「有多少道题」，不是「有多少行」。

        ★★ 这里踩过一个坑，写下来：`ExamItem.Meta.ordering = [paper_id, seq]`，
          而 `qs.distinct().values("cognitive_level").annotate(Count("id"))`
          生成的是

              SELECT DISTINCT cognitive_level, COUNT(id), paper_id, seq ...

          —— Django 把 `ORDER BY` 的列**塞进了 SELECT**，于是 DISTINCT 去不掉
          重复行，`APPLY` 被算成 1 而不是 3。表现是「层级分布和总题数对不上」，
          但代码不报错，看起来只是「统计口径有点怪」。

          两条规矩：聚合前 `order_by()` 清掉默认排序；数题数用
          `values("id").distinct().count()`（只 SELECT id，DISTINCT 才真的起作用）。
        """
        return qs.order_by().values("id").distinct().count()

    # ══════════════════════════════════════════════════════════
    #  单个知识点画像
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def node_profile(
        *,
        org_id: int,
        node_id: int,
        course_id: int | None = None,
        verified_only: bool = True,
    ) -> dict[str, Any]:
        """一个知识点的历年考点画像。

        `course_id` 只用于算 `unassigned_items`（同一门课里还没归点的题有多少）；
        不传就不算那一项，返回 `None`——**不返回 0**，因为 0 的意思是
        「都归好了」，与「没查」是两件事。
        """
        base = ExamProfile._base_items(org_id=org_id, verified_only=verified_only)
        # ★ 不加 `.distinct()`：`(item, knowledge_node)` 有唯一约束，
        #   「一道题在某点下只有一行」是数据库保证的。加了反而会因为
        #   `Meta.ordering` 被带进 SELECT 而把聚合算错（见 `_count` 的说明）。
        items = base.filter(node_links__knowledge_node_id=node_id)

        total = ExamProfile._count(items)

        # ── 逐年分布 ──
        by_year = {
            int(row["paper__year"]): int(row["n"])
            for row in items.filter(paper__year__isnull=False)
            .order_by()
            .values("paper__year")
            .annotate(n=Count("id"))
            .order_by("paper__year")
        }

        latest_year = max(by_year) if by_year else None
        earliest_year = min(by_year) if by_year else None

        # ── 近 3 年 vs 前 3 年（锚点 = 库里最新一年，不是今年）──
        recent = ExamProfile._window_stats(
            by_year, latest_year, offset=0
        )
        previous = ExamProfile._window_stats(by_year, latest_year, offset=_WINDOW)

        trend, trend_note = ExamProfile._trend(
            recent_count=recent["count"],
            previous_count=previous["count"],
            earliest=earliest_year,
            latest=latest_year,
        )

        # ── 层级分布（四档全列 + 未标）──
        level_counts = {
            row["cognitive_level"]: int(row["n"])
            for row in items.order_by().values("cognitive_level").annotate(n=Count("id"))
        }
        level_distribution = {
            code: level_counts.get(code, 0) for code in _LEVEL_LABEL
        }
        unlabeled_level = level_counts.get("", 0)

        # ── 题型分布（只列出现过的，9 个键里 5 个是 0 没有信息量）──
        type_distribution = {
            row["question_type"]: int(row["n"])
            for row in items.order_by()
            .values("question_type")
            .annotate(n=Count("id"))
            .order_by("-n")
        }

        # ── 配图 ──
        # ★ 这里必须 distinct：一题两图会 join 出两行，count 会数成 2 道题。
        with_figure = ExamProfile._count(items.filter(figure_links__isnull=False))
        figure_ratio = round(with_figure / total, 3) if total else 0.0

        # ── 还没归知识点的题（同一门课内）──
        unassigned: int | None = None
        if course_id:
            course_items = base.filter(paper__course_id=course_id)
            unassigned = ExamProfile._count(course_items.filter(node_links__isnull=True))

        top_level = ExamProfile._argmax(level_distribution)
        top_type = ExamProfile._argmax(type_distribution)

        return {
            "node_id": node_id,
            "scope": {
                "verified_only": verified_only,
                "course_id": course_id,
                "items": total,
            },
            "total": total,
            "years": {
                "first": earliest_year,
                "last": latest_year,
                "spanned": (
                    (latest_year - earliest_year + 1)
                    if earliest_year and latest_year else 0
                ),
                "by_year": {str(k): v for k, v in by_year.items()},
            },
            "recent": recent,
            "previous": previous,
            "trend": trend,
            "trend_note": trend_note,
            "level_distribution": level_distribution,
            "level_display": _LEVEL_LABEL,
            "unlabeled_level": unlabeled_level,
            "type_distribution": type_distribution,
            "type_display": _TYPE_LABEL,
            "figure": {
                "with_figure": with_figure,
                "ratio": figure_ratio,
                "hot": bool(total) and figure_ratio >= _FIGURE_HOT,
            },
            "unassigned_items": unassigned,
            "top_level": top_level,
            "top_type": top_type,
            "hint": ExamProfile._hint(
                total=total,
                top_level=top_level,
                top_type=top_type,
                figure_ratio=figure_ratio,
                with_figure=with_figure,
                trend=trend,
            ),
        }

    # ══════════════════════════════════════════════════════════
    #  课程热度榜
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def course_heat(
        *,
        org_id: int,
        course_id: int,
        verified_only: bool = True,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """一门课里各知识点被考的次数排行。

        ★ 分两次聚合（先按点算次数、再按点×层级算层级）而不是一条 SQL 搞定：
          一条 SQL 里同时 join `figure_links` 与 `node_links` 会笛卡尔放大，
          要用 `Count(distinct=True)` 两处兜住，读起来也更绕。两次查询
          在几百行规模上没有可测差异。
        """
        base = ExamProfile._base_items(org_id=org_id, verified_only=verified_only)
        items = base.filter(paper__course_id=course_id)

        node_rows = (
            ExamItemNode.objects.filter(item__in=items)
            .values("knowledge_node_id")
            .annotate(
                total=Count("item", distinct=True),
                with_figure=Count(
                    "item", filter=Q(item__figure_links__isnull=False), distinct=True
                ),
                last_year=Max("item__paper__year"),
            )
            .order_by("-total", "knowledge_node_id")
        )
        rows = list(node_rows)
        if limit:
            rows = rows[:limit]

        node_ids = [r["knowledge_node_id"] for r in rows]

        # 层级分布：只取上榜的点，避免为全库算一遍
        level_rows = (
            ExamItemNode.objects.filter(
                item__in=items, knowledge_node_id__in=node_ids
            )
            .values("knowledge_node_id", "item__cognitive_level")
            .annotate(n=Count("item", distinct=True))
        )
        levels: dict[int, dict[str, int]] = defaultdict(dict)
        for r in level_rows:
            levels[r["knowledge_node_id"]][r["item__cognitive_level"] or ""] = int(r["n"])

        # 点名一次取全（避免每行一次查询）
        from apps.knowledge.models import KnowledgeNode

        meta = {
            n.id: n
            for n in KnowledgeNode.objects.filter(id__in=node_ids)
        }

        nodes = []
        for r in rows:
            nid = r["knowledge_node_id"]
            total = int(r["total"])
            node = meta.get(nid)
            dist = levels.get(nid, {})
            four = {code: dist.get(code, 0) for code in _LEVEL_LABEL}
            top_level = ExamProfile._argmax(four)
            nodes.append({
                "node_id": nid,
                "name": node.name if node else "",
                "code": node.code if node else "",
                "total": total,
                "last_year": r["last_year"],
                "top_level": top_level,
                "top_level_label": _LEVEL_LABEL.get(top_level or "", ""),
                "level_distribution": four,
                "figure": {
                    "with_figure": int(r["with_figure"]),
                    "ratio": round(int(r["with_figure"]) / total, 3) if total else 0.0,
                },
                "untagged_level": dist.get("", 0),
            })

        unassigned = ExamProfile._count(items.filter(node_links__isnull=True))

        return {
            "scope": {
                "verified_only": verified_only,
                "course_id": course_id,
                "items": ExamProfile._count(items),
            },
            "node_count": len(nodes),
            "unassigned_items": unassigned,
            "nodes": nodes,
        }

    # ══════════════════════════════════════════════════════════
    #  纯函数（无 IO，单测可直接打）
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _window_stats(
        by_year: dict[int, int], latest: int | None, *, offset: int
    ) -> dict[str, Any]:
        """取以 `latest - offset` 结尾的 3 年窗口。"""
        if latest is None:
            return {"from": None, "to": None, "count": 0, "by_year": {}}
        hi = latest - offset
        lo = hi - _WINDOW + 1
        window = {y: by_year.get(y, 0) for y in range(lo, hi + 1)}
        return {
            "from": lo,
            "to": hi,
            "count": sum(window.values()),
            "by_year": {str(k): v for k, v in window.items()},
        }

    @staticmethod
    def _trend(
        *, recent_count: int, previous_count: int, earliest: int | None, latest: int | None
    ) -> tuple[str, str]:
        if latest is None or earliest is None:
            return "UNKNOWN", "库里的真题还没有年份，判不了趋势"
        spanned = latest - earliest + 1
        if spanned < _WINDOW * 2 - 1:
            # 两个窗口不重叠至少需要 5 年跨度（3 + 3 - 1）
            return "UNKNOWN", f"卷子年份跨度只有 {spanned} 年（<5），判不了趋势"
        if previous_count == 0 and recent_count == 0:
            return "FLAT", "近 6 年都没考过"
        if previous_count == 0:
            return "NEW", f"前 3 年没考，近 3 年考了 {recent_count} 次"
        if recent_count > previous_count:
            return "UP", f"近 3 年 {recent_count} 次 vs 前 3 年 {previous_count} 次"
        if recent_count < previous_count:
            return "DOWN", f"近 3 年 {recent_count} 次 vs 前 3 年 {previous_count} 次"
        return "FLAT", f"近 3 年与前 3 年都是 {recent_count} 次"

    @staticmethod
    def _argmax(dist: dict[str, int]) -> str | None:
        """取次数最多的键；全 0 / 空 → None（**不返回第一个键**）。"""
        best, best_n = None, 0
        for k, v in dist.items():
            if v > best_n:
                best, best_n = k, v
        return best

    @staticmethod
    def _hint(
        *,
        total: int,
        top_level: str | None,
        top_type: str | None,
        figure_ratio: float,
        with_figure: int,
        trend: str,
    ) -> str:
        """出题建议（规则生成，可解释）。

        ★ 这是**从统计里读出来的事实**拼成一句话，不是模型生成的话术。
          每一句都能在响应字段里找到出处，老师质疑时可以逐条核。
        """
        if total == 0:
            return "这个点在这批真题里还没考过 —— 按教材常规深度出题，别硬拔到分析层"
        level = _LEVEL_LABEL.get(top_level or "", "")
        qtype = _TYPE_LABEL.get(top_type or "", "")
        parts = [f"优先出{level}{qtype}（共 {total} 次里最多的一档）"]
        if figure_ratio >= _FIGURE_HOT:
            parts.append(f"常配图（{with_figure}/{total} 次），建议带图出题")
        elif with_figure:
            parts.append(f"偶尔配图（{with_figure}/{total} 次），图可选")
        else:
            parts.append("历年不配图，纯文字即可")
        if trend == "UP":
            parts.append("近 3 年在升温")
        elif trend == "DOWN":
            parts.append("近 3 年在降温")
        elif trend == "NEW":
            parts.append("近 3 年才开始考")
        return "，".join(parts)


class ExamLearningSelector:
    """AI 生题 · 真题学习上下文召回（4 级降级 + 规范 + 画像）。"""

    @staticmethod
    def _serialize_exemplar(item: ExamItem, *, tier: str) -> dict[str, Any]:
        return {
            "id": item.id,
            "paper_id": item.paper_id,
            "paper_title": item.paper.title,
            "year": item.paper.year,
            "region": item.paper.region,
            "seq": item.seq,
            "question_type": item.question_type,
            "stem_text": item.stem_text,
            "options": item.options or [],
            "answer_text": item.answer_text or "",
            "analysis_text": item.analysis_text or "",
            "cognitive_level": item.cognitive_level or "",
            "is_exemplar": bool(item.is_exemplar),
            "exemplar_note": item.exemplar_note or "",
            "tier": tier,
        }

    @staticmethod
    def pick_exemplars(
        *,
        org_id: int,
        course_id: int,
        node_ids: list[int] | None = None,
        question_type: str = "",
        limit: int = 3,
        pinned_ids: list[int] | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 3), 6))
        nids = [int(x) for x in (node_ids or []) if x]
        base_qs = (
            ExamItem.objects.for_org(org_id)
            .filter(paper__verified=True, paper__course_id=course_id)
            .select_related("paper")
        )

        picked: list[dict[str, Any]] = []
        seen_ids: set[int] = set()

        def _take(qs, tier: str) -> None:
            if len(picked) >= limit:
                return
            for it in qs.order_by("-is_exemplar", "-paper__year", "-id")[: limit * 2]:
                if it.id in seen_ids:
                    continue
                seen_ids.add(it.id)
                picked.append(ExamLearningSelector._serialize_exemplar(it, tier=tier))
                if len(picked) >= limit:
                    break

        if pinned_ids:
            pids = [int(x) for x in pinned_ids if x]
            pinned_qs = base_qs.filter(id__in=pids)
            by_id = {it.id: it for it in pinned_qs}
            for pid in pids:
                if pid in by_id and pid not in seen_ids:
                    seen_ids.add(pid)
                    picked.append(
                        ExamLearningSelector._serialize_exemplar(by_id[pid], tier="PINNED")
                    )
                    if len(picked) >= limit:
                        return picked

        # T1: 标杆 + 同知识点 + 同题型
        if nids:
            t1 = base_qs.filter(is_exemplar=True, node_links__knowledge_node_id__in=nids)
            if question_type:
                t1 = t1.filter(question_type=question_type)
            _take(t1.distinct(), "T1")

        # T2: 标杆 + 同课程 + 同题型
        if len(picked) < limit:
            t2 = base_qs.filter(is_exemplar=True)
            if question_type:
                t2 = t2.filter(question_type=question_type)
            _take(t2, "T2")

        # T3: 普通已校真题 + 同知识点 + 同题型
        if len(picked) < limit and nids:
            t3 = base_qs.filter(node_links__knowledge_node_id__in=nids)
            if question_type:
                t3 = t3.filter(question_type=question_type)
            _take(t3.distinct(), "T3")

        # T4: 同知识点任意题型 -> 同课程同题型 -> 同课程任意已校真题
        if len(picked) < limit and nids:
            t4a = base_qs.filter(node_links__knowledge_node_id__in=nids).distinct()
            _take(t4a, "T4")
        if len(picked) < limit and question_type:
            t4b = base_qs.filter(question_type=question_type)
            _take(t4b, "T4")
        if len(picked) < limit:
            _take(base_qs, "T4")

        return picked

    @staticmethod
    def learning_context(
        *,
        org_id: int,
        course_id: int,
        node_ids: list[int] | None = None,
        question_type: str = "",
        limit: int = 3,
        pinned_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        from .models import ExamPaper
        from .services import ExamSpecService

        nids = [int(x) for x in (node_ids or []) if x]
        exemplars = ExamLearningSelector.pick_exemplars(
            org_id=org_id,
            course_id=course_id,
            node_ids=nids,
            question_type=question_type,
            limit=limit,
            pinned_ids=pinned_ids,
        )
        spec = ExamSpecService.get(org_id=org_id, course_id=course_id)
        verified_paper_count = ExamPaper.objects.for_org(org_id).filter(
            course_id=course_id, verified=True
        ).count()
        verified_items_qs = ExamItem.objects.for_org(org_id).filter(
            paper__course_id=course_id, paper__verified=True
        )
        verified_item_count = verified_items_qs.count()
        exemplar_count = verified_items_qs.filter(is_exemplar=True).count()

        profile_summary: list[dict[str, Any]] = []
        for nid in nids[:3]:
            prof = ExamProfile.node_profile(
                org_id=org_id,
                node_id=nid,
                course_id=course_id,
                verified_only=True,
            )
            profile_summary.append({
                "node_id": nid,
                "total": prof["total"],
                "top_level": prof["top_level"],
                "top_type": prof["top_type"],
                "figure_ratio": prof["figure"]["ratio"],
                "trend": prof["trend"],
                "hint": prof["hint"],
            })

        return {
            "course_id": course_id,
            "verified_paper_count": verified_paper_count,
            "verified_item_count": verified_item_count,
            "exemplar_count": exemplar_count,
            "exemplars": exemplars,
            "spec": spec,
            "profile_summary": profile_summary,
        }
