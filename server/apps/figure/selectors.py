"""图库读侧 · 检索与族列表。

★ 分层约定：**读操作一律在这里**，service 只写。视图/序列化器不要自己拼
  QuerySet——不然「哪些图算可用」会在三处各写一遍，然后分叉。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db.models import Count, Q, QuerySet

from .models import (
    FamilyRole,
    FigureAsset,
    FigureFamily,
    LifecycleStatus,
    ViewKind,
)


@dataclass(frozen=True)
class FigureSearchInput:
    """图库检索条件。

    ★ 全部可选，且**互不覆盖**：词 + 标签 + 知识点 + 族 是「与」关系。
      早先设计成「词优先、有词就不看标签」，结果老师标好的标签一填搜索词
      就失效，看着像标签没存上。
    """

    keyword: str = ""
    tags: tuple[str, ...] = ()
    course_id: int | None = None
    node_id: int | None = None
    family_id: int | None = None
    figure_type: str = ""
    view_kind: str = ""
    complexity_max: int | None = None
    only_usable: bool = True


class FigureLibrary:
    """底图检索。"""

    @staticmethod
    def search(*, org_id: int, cond: FigureSearchInput) -> QuerySet[FigureAsset]:
        """按条件检索底图。

        ★ 关键词只搜 `title`（+ 族名）。**不搜 `tags`**：标签是结构化筛选项，
          混进关键词模糊匹配后，「曲柄」既可能命中标签也可能命中标题，
          老师无法预期结果为什么多出几条。
        """
        qs = FigureAsset.objects.for_org(org_id).select_related("file", "family")
        if cond.only_usable:
            qs = qs.filter(status=LifecycleStatus.ACTIVE)
        if cond.keyword:
            qs = qs.filter(Q(title__icontains=cond.keyword))
        # ★ 课程是**必填**字段，检索却没这一维，多门课的学校会把所有图混在
        #   一个列表里——老师看到的是「明明筛了机械基础，怎么冒出制图的图」。
        if cond.course_id:
            qs = qs.filter(course_id=cond.course_id)
        for t in cond.tags:
            qs = qs.filter(tags__contains=[t])
        if cond.node_id:
            qs = qs.filter(node_links__knowledge_node_id=cond.node_id)
        if cond.family_id:
            qs = qs.filter(family_id=cond.family_id)
        if cond.figure_type:
            qs = qs.filter(figure_type=cond.figure_type)
        if cond.view_kind:
            qs = qs.filter(view_kind=cond.view_kind)
        if cond.complexity_max:
            qs = qs.filter(complexity__lte=cond.complexity_max)
        return qs.distinct().order_by("-updated_at")

    @staticmethod
    def family_candidates(*, org_id: int, node_id: int | None = None) -> list[dict[str, Any]]:
        """「出 F3 题时可选哪些族」——只列**够 1 正 3 错**的族。

        ★★ 这是 F3 的入口判据。半成品族**不出现在列表里**，而不是出现了
          再在提交时报错：老师点进去、选完 4 个槽位、最后被拒，比一开始就
          看不见要糟得多（也更容易被当成系统坏了）。

        ★ 计数用一次 `annotate` 拿齐，不要 N+1 去问每个族的成员数。
        """
        qs = (
            FigureFamily.objects.for_org(org_id)
            .filter(status=LifecycleStatus.ACTIVE, deleted_at__isnull=True)
            .annotate(
                n_correct=Count(
                    "assets",
                    filter=Q(
                        assets__deleted_at__isnull=True,
                        assets__family_role=FamilyRole.CORRECT,
                    ),
                    distinct=True,
                ),
                n_distractor=Count(
                    "assets",
                    filter=Q(
                        assets__deleted_at__isnull=True,
                        assets__family_role=FamilyRole.DISTRACTOR,
                    ),
                    distinct=True,
                ),
            )
        )
        if node_id:
            qs = qs.filter(knowledge_node_id=node_id)
        rows = qs.order_by("name")
        out: list[dict[str, Any]] = []
        for fam in rows:
            complete = fam.n_correct >= 1 and fam.n_distractor >= 3
            if not complete:
                continue
            out.append(
                {
                    "id": fam.pk,
                    "name": fam.name,
                    "view_kind": fam.view_kind,
                    "view_kind_display": dict(ViewKind.choices).get(
                        fam.view_kind, fam.view_kind
                    ),
                    "subject_shape": fam.subject_shape,
                    "n_correct": fam.n_correct,
                    "n_distractor": fam.n_distractor,
                }
            )
        return out

    @staticmethod
    def family_detail(*, org_id: int, family_id: int) -> dict[str, Any] | None:
        """族的完整信息（含成员与完整性）。

        ★ 详情**允许**看半成品族（老师要能看见「还缺 2 张干扰图」才知道补什么），
          与 `family_candidates()` 的「只列完整的」是两个不同用途，别合并。
        """
        from .services import FigureFamilyService

        fam = (
            FigureFamily.objects.for_org(org_id)
            .filter(pk=family_id, deleted_at__isnull=True)
            .first()
        )
        if fam is None:
            return None
        members = list(
            fam.assets.filter(deleted_at__isnull=True)
            .select_related("file")
            .order_by("family_role", "id")
        )
        state = FigureFamilyService.completeness(family=fam)
        return {
            "id": fam.pk,
            "name": fam.name,
            "view_kind": fam.view_kind,
            "subject_shape": fam.subject_shape,
            "status": fam.status,
            "course_id": fam.course_id,
            "note": fam.note,
            "knowledge_node_id": fam.knowledge_node_id,
            "members": [
                {
                    "id": a.pk,
                    "title": a.title,
                    "family_role": a.family_role,
                    "defect_kind": a.defect_kind,
                    "asset_id": a.file_id,
                    # ★ 与列表同样给尺寸：族编辑器一屏要并排 4 张，
                    #   先知道比例才能不抖动（见 `FigureAssetSerializer`）。
                    "width": a.file.width,
                    "height": a.file.height,
                }
                for a in members
            ],
            "completeness": state,
        }
