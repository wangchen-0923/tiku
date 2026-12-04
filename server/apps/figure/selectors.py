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
    #: ★ 只看某位教师上传的图（`None` = 全机构）。
    #:
    #: ★★ 图库与题库的默认口径**不一样**，这是刻意的：
    #:   题库默认只看自己（私有资产，看得见就该改得动）；图库的**读**本来就是
    #:   机构内共享的（借用同事画好的图是主要用法），所以默认仍是「全部本校」，
    #:   按人筛选是**可选的收窄**。写权限不受影响，仍只认创建者。
    #:   两者的共同点是：列表必须能看出「这张是谁的」，否则混排时分不清。
    owner_id: int | None = None


class FigureLibrary:
    """底图检索。"""

    @staticmethod
    def search(*, org_id: int, cond: FigureSearchInput) -> QuerySet[FigureAsset]:
        """按条件检索底图。

        ★ 关键词只搜 `title`（+ 族名）。**不搜 `tags`**：标签是结构化筛选项，
          混进关键词模糊匹配后，「曲柄」既可能命中标签也可能命中标题，
          老师无法预期结果为什么多出几条。
        """
        qs = FigureLibrary._base_queryset(
            org_id=org_id, course_id=cond.course_id, only_usable=cond.only_usable
        ).select_related("file", "family", "created_by")
        if cond.keyword:
            qs = qs.filter(Q(title__icontains=cond.keyword))
        # ★ 课程是**必填**字段，检索却没这一维，多门课的学校会把所有图混在
        #   一个列表里——老师看到的是「明明筛了机械基础，怎么冒出制图的图」。
        #   （课程条件已收进 `_base_queryset`，与「按人筛选」的计数同源。）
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
        # ★ 归属过滤放在最后、且只加一条 —— 它是「收窄」不是「另开一路」，
        #   上面所有条件照旧生效，避免「按人筛选时其它筛选悄悄失效」。
        #   `owner_id=0` 表示「未标注归属」（迁移前上传、课程本身无归属人）：
        #   这批图确实存在，下拉里不给入口就只能靠翻页找，而各人的张数加起来
        #   又对不上「全部」—— 那种差额没人会去查，只会觉得表不可信。
        if cond.owner_id is not None and cond.owner_id:
            qs = qs.filter(created_by_id=cond.owner_id)
        elif cond.owner_id == 0:
            qs = qs.filter(created_by__isnull=True)
        return qs.distinct().order_by("-updated_at")

    @staticmethod
    def creator_counts(
        *, org_id: int, course_id: int | None = None, only_usable: bool = True
    ) -> list[dict[str, Any]]:
        """谁上传了图 + 各多少张 —— 「按人筛选」下拉的数据源。

        ★★ 计数与列表**必须同源**：这里用的三个条件（机构 / 课程 / 可用）
          与 `search()` 完全一致，否则下拉写「张三 12 张」、点进去只有 9 张，
          老师会以为图丢了。所以两边共用同一段收窄逻辑（见 `_base_queryset`）。

        ★ 不做「按机构一次拉全部教师再在内存里数」：那会返回几十个 0 张的账号，
          下拉里全是选了等于没筛的选项。
        """
        qs = FigureLibrary._base_queryset(
            org_id=org_id, course_id=course_id, only_usable=only_usable
        )
        rows = (
            # ★ `User` 的显示名字段是 `real_name`（没有 `name` 列）。
            qs.values("created_by_id", "created_by__real_name")
            .annotate(n=Count("id"))
            .order_by("-n", "created_by__real_name")
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            # 未回填创建人的历史图（迁移前上传）单人成组，用 `id=0` 表示。
            # ★ 不能把它们并进任何一位教师 —— 那会把别人的工作量算到他头上；
            #   也不能直接丢掉 —— 否则各人张数之和与「全部」对不上，
            #   那种安静的差额没人会去查，只会让老师觉得列表不靠谱。
            if r["created_by_id"] is None:
                out.append({"id": 0, "name": "", "count": r["n"]})
                continue
            out.append({
                "id": r["created_by_id"],
                "name": r["created_by__real_name"] or "",
                "count": r["n"],
            })
        return out

    @staticmethod
    def _base_queryset(
        *, org_id: int, course_id: int | None, only_usable: bool
    ) -> QuerySet[FigureAsset]:
        """`search()` 与 `creator_counts()` 共用的收窄（防止两处口径漂移）。"""
        qs = FigureAsset.objects.for_org(org_id)
        if only_usable:
            qs = qs.filter(status=LifecycleStatus.ACTIVE)
        if course_id:
            qs = qs.filter(course_id=course_id)
        return qs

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
