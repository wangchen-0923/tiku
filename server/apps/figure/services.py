"""图库服务层 · 族一致性 / 成组出题 / 标注方案。

★ 分层约定（与 01 文档一致）：**写操作在 service，读操作在 selectors**。
  本文件不返回 QuerySet，只做「校验 + 落库」。
"""

from __future__ import annotations

import logging
import random
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone

from apps.common.exceptions import ErrorCode, ZfError

from .models import (
    Arrangement,
    DefectKind,
    FamilyRole,
    FigureAnnotation,
    FigureAsset,
    FigureAssetNode,
    FigureFamily,
    FigureOptionSet,
    FigureSourceType,
    FigureType,
    LifecycleStatus,
    ViewKind,
)

logger = logging.getLogger(__name__)

#: F3 固定 4 个槽位。★ 不要写成「按题目选项数」——选项图题只有单选四选一，
#: 多选题用图片做选项没有可读性（学生要比对 5~6 张图），一期不做。
OPTION_LABELS: tuple[str, ...] = ("A", "B", "C", "D")


class FigureFamilyService:
    """图族的建立与成员维护。"""

    @staticmethod
    def assert_compatible(*, family: FigureFamily, view_kind: str, subject_shape: str) -> None:
        """入族前的硬校验：视图种类 + 共同形体必须一致。

        ★★ 这条为什么必须是硬校验、不能只做提示：一道「四选一」题里如果
          同时放着主视图和轴测图，学生无论选哪个都能被老师解释成「也对」，
          这道题**没有答案**。它不会报错、不会崩，只会在阅卷时变成争议题。

        ★ 为什么不在数据库加约束：`view_kind` 在 `figure_family` 上、
          `family_id` 在 `figure_asset` 上，跨表一致性数据库表达不了。
          唯一能挡住的地方就是写入口。

        ★ 任一方为空时**跳过**该项：`subject_shape` 是辅助标注，不是必填。
          底图留空（只做 F1 单图出题）时不该被逼着编一个形体名。
        """
        if not (view_kind or "").strip():
            raise ZfError(
                ErrorCode.FIGURE_FAMILY_MISMATCH,
                detail="该图尚未标注视图种类，不能加入图族 —— 请先补充视图种类再入族",
                extra={"family_id": family.pk, "expected": family.view_kind, "actual": view_kind},
            )
        if view_kind != family.view_kind:
            raise ZfError(
                ErrorCode.FIGURE_FAMILY_MISMATCH,
                detail=(
                    f"该图是「{dict(ViewKind.choices).get(view_kind, view_kind)}」，"
                    f"而族「{family.name}」是"
                    f"「{family.get_view_kind_display()}」——同族必须同一种视图，"
                    "否则四个选项不可比"
                ),
                extra={"family_id": family.pk, "expected": family.view_kind, "actual": view_kind},
            )
        if subject_shape and family.subject_shape and subject_shape != family.subject_shape:
            raise ZfError(
                ErrorCode.FIGURE_FAMILY_MISMATCH,
                detail=(
                    f"该图的共同形体是「{subject_shape}」，"
                    f"而族是「{family.subject_shape}」——不同形体的图不能互为选项"
                ),
                extra={
                    "family_id": family.pk,
                    "expected": family.subject_shape,
                    "actual": subject_shape,
                },
            )

    @staticmethod
    def _assert_single_correct(
        *, family: FigureFamily, role: str, exclude_asset_id: int | None = None
    ) -> None:
        """一个族只能有一张正确画法。

        ★★ 为什么必须拦：`build()` 按 `family_role=CORRECT` 取正解，两张
          正解时只会挑中其中一张，而**另一张会被当成干扰图放进选项**——
          于是这道四选一题有两个正确答案，学生选哪个都可能被判错，
          而老师从界面上完全看不出问题（族「够 1 正 3 错」，标着可出题）。

        ★ `min_correct` 恒为 1（单选只有一个正确答案），所以这里是硬约束，
          不是可配置项。要换正解：先把原来那张改成干扰。
        """
        if role != FamilyRole.CORRECT:
            return
        qs = family.assets.filter(family_role=FamilyRole.CORRECT)
        if exclude_asset_id is not None:
            # ★ 排除自己：重复加同一张（或把它从干扰改回正确）不该被拦。
            qs = qs.exclude(pk=exclude_asset_id)
        if qs.exists():
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(
                    "这个族里已经有一张正确画法了。一个族只能有一张 —— "
                    "两张都会被当成答案，出的题就没有唯一解。"
                    "要换正解，先把原来那张改为干扰画法。"
                ),
            )

    @classmethod
    @transaction.atomic
    def add_member(
        cls,
        *,
        family: FigureFamily,
        asset: FigureAsset,
        role: str,
        defect_kind: str = "",
    ) -> FigureAsset:
        """把一张图挂进族。

        ★ 越界校验顺序：先判角色/错误类型自洽，再判与族一致，最后落库。
          反过来会出现「已经写进族了才发现不合规」，要回滚还得靠事务。
        """
        if role not in FamilyRole.values:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"族内角色只能是 {FamilyRole.values}",
            )
        if role == FamilyRole.CORRECT and defect_kind:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="正确画法不能标错误类型（否则按错法筛干扰项时会把正解筛出来）",
            )
        if role == FamilyRole.DISTRACTOR and defect_kind and defect_kind not in DefectKind.values:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"错误类型只能是 {DefectKind.values}",
            )
        if asset.org_id != family.org_id:
            raise ZfError(ErrorCode.ORG_MISMATCH, detail="图与族不属于同一机构")

        cls.assert_compatible(
            family=family,
            view_kind=asset.view_kind,
            # ★★ 必须传 `asset.subject_shape`，不能传 `family.subject_shape`：
            #   传族的就等于拿族和自己比，第二个判断恒为真 —— 校验形同虚设，
            #   而且**不报错**。这是本项目最高频的一类缺陷（判据写成了恒真）。
            #   留空（未标注形体）时跳过该项，见 `assert_compatible` 的说明。
            subject_shape=asset.subject_shape,
        )
        cls._assert_single_correct(
            family=family, role=role, exclude_asset_id=asset.pk
        )

        FigureAsset.objects.for_org(asset.org_id).filter(pk=asset.pk).update(
            family=family, family_role=role, defect_kind=defect_kind
        )
        asset.family = family
        asset.family_role = role
        asset.defect_kind = defect_kind
        return asset

    @staticmethod
    def update_member(
        *,
        family: FigureFamily,
        asset: FigureAsset,
        role: str | None = None,
        defect_kind: str | None = None,
    ) -> FigureAsset:
        """改族内成员的角色 / 错误类型。

        ★★ 为什么需要这个接口：没有它，把一张图从「干扰」改成「正确」只能
          **先移出族再加回来** —— 而移出会把 `family_role` 与 `defect_kind`
          一起清空（见 `remove_member`），再加回来时还得重挑一遍图。
          老师看到的是「改个角色要折腾三步」。

        ★ 改成 `CORRECT` 时**必须顺手清空 `defect_kind`**：模型上有 CHECK
          「正确画法不能标错误类型」，不先清就是 `IntegrityError`（500），
          而老师的操作只是「把它设为正确答案」——完全合法。
        """
        if asset.family_id != family.pk:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR, detail="该图不在这个族里"
            )
        if role is not None:
            asset.family_role = role
        if defect_kind is not None:
            asset.defect_kind = defect_kind
        if asset.family_role == FamilyRole.CORRECT:
            asset.defect_kind = ""
        FigureFamilyService._assert_single_correct(
            family=family, role=asset.family_role, exclude_asset_id=asset.pk
        )
        asset.full_clean()
        asset.save(update_fields=["family_role", "defect_kind", "updated_at"])
        return asset

    @staticmethod
    def remove_member(*, asset: FigureAsset) -> FigureAsset:
        """从族里摘掉一张图。

        ★ 角色与错误类型一起清空。只清 `family` 会留下「有角色、没族」的孤儿，
          而模型上有 CHECK 约束会直接拒；更糟的是那种数据在任何筛选里都不出现，
          是典型「写进去了但读不出来」。
        """
        FigureAsset.objects.for_org(asset.org_id).filter(pk=asset.pk).update(
            family=None, family_role="", defect_kind=""
        )
        asset.family = None
        asset.family_role = ""
        asset.defect_kind = ""
        return asset

    @staticmethod
    @transaction.atomic
    def delete(*, family: FigureFamily) -> int:
        """删族（软删），返回被解绑的成员数。

        ★★ 两道必须做的事，缺一条都会留下难查的坏数据：

        1. **已被出题用过就不许删**。`FigureOptionSet.family` 是 `PROTECT`，
           不先判就会在 `family.delete()` 时抛 `IntegrityError` —— 一条
           用户输入错误表现成 500，而且提示是英文的外键约束。
           归档（`status=ARCHIVED`）才是这类族的正确归宿。
        2. **成员的 `family` / `family_role` / `defect_kind` 一起清空**。
           族是软删，成员的 `family_id` 仍指向它：不清的话图上挂着
           `family_name`、却在一份「已删除的族」里；更麻烦的是底图删除
           入口会以「还在族中」为由拒绝，而老师在界面上怎么找都找不到这个族。
        """
        n_sets = FigureOptionSet.objects.filter(family=family).count()
        if n_sets:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(
                    f"该族已被 {n_sets} 道题用作选项图，不能删除。"
                    "若不再用于出题，请改为「归档」"
                ),
            )
        members = FigureAsset.objects.for_org(family.org_id).filter(family=family)
        n_members = members.count()
        members.update(family=None, family_role="", defect_kind="")
        family.delete()
        return n_members

    @staticmethod
    def format_completeness(
        *,
        n_correct: int,
        n_distractor: int,
        n_total: int,
        min_correct: int = 1,
        min_distractor: int = 3,
    ) -> dict[str, Any]:
        """格式化图族完整性（单一事实源，供单查与列表 annotation 共用）。"""
        missing: list[str] = []
        if n_correct < min_correct:
            missing.append(f"还缺 {min_correct - n_correct} 张正确画法")
        if n_distractor < min_distractor:
            missing.append(f"还缺 {min_distractor - n_distractor} 张干扰画法")
        return {
            "n_correct": n_correct,
            "n_distractor": n_distractor,
            "n_total": n_total,
            "required": {"correct": min_correct, "distractor": min_distractor},
            "is_complete": n_correct >= min_correct and n_distractor >= min_distractor,
            "missing": missing,
        }

    @staticmethod
    def completeness(*, family: FigureFamily) -> dict[str, Any]:
        """族够不够出题（现算）。

        返回 `{n_correct, n_distractor, n_total, required, is_complete, missing}`。
        ★ `missing` 是给前端直接用的话术，省得每处自己拼。
        """
        from django.db.models import Count, Q

        row = family.assets.filter(deleted_at__isnull=True).aggregate(
            n_correct=Count("id", filter=Q(family_role=FamilyRole.CORRECT)),
            n_distractor=Count("id", filter=Q(family_role=FamilyRole.DISTRACTOR)),
            n_total=Count("id"),
        )
        return FigureFamilyService.format_completeness(
            n_correct=row["n_correct"] or 0,
            n_distractor=row["n_distractor"] or 0,
            n_total=row["n_total"] or 0,
            min_correct=family.min_correct,
            min_distractor=family.min_distractor,
        )

    @classmethod
    @transaction.atomic
    def create_with_options(
        cls,
        *,
        org_id: int,
        course_id: int,
        asset_ids: list[int],
        correct_index: int,
        view_kind: str,
        figure_type: str,
        subject_shape: str,
        knowledge_node_id: int | None = None,
        created_by_id: int | None = None,
    ) -> FigureFamily:
        """从四张**选项图**一次建好「1 正 3 干扰」的图族（导入页用）。

        ★★ 为什么一次建而不是「建族 → 逐张 add_member」：
          中间态会被别处的查询看到（族已存在但一张成员都没有），
          而 `is_complete()` 是现算的 —— 老师刷新页面就会看到「族不完整」，
          以为建失败了。

        ★★★ 为什么要求**正好 4 张**：
          单选是 1 正 3 干扰（`min_correct=1` / `min_distractor=3`，
          两个都恒为定值）。框了 3 个框就建族，族永远不完整、永远不能出题，
          而界面上会显示「已建族」—— 又是一次「看起来成了」。
          宁可在这里 400 说清楚。

        ★ `subject_shape` 是族的必填项（模型无 default），
          所以调用方必须给 —— 不许在这里编一个「未命名形体」，
          那是把「不知道」写成「有值」。
        """
        from apps.common.constants import AssetKind
        from apps.media.models import Asset

        if len(asset_ids) != 4:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(
                    f"四选项图要正好 4 张（当前 {len(asset_ids)} 张）。"
                    "单选是 1 张正确 + 3 张干扰，少了那个族出不了题。"
                ),
            )
        if len(set(asset_ids)) != 4:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="这 4 个框里出现了同一张图，请检查是否有重复框选",
            )
        if not 0 <= correct_index < 4:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="correct_index 必须是 0–3")
        if view_kind not in dict(ViewKind.choices):
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"不支持的视图种类：{view_kind}")
        if figure_type not in dict(FigureType.choices):
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail=f"不支持的图形类型：{figure_type}")
        if not (subject_shape or "").strip():
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="族的共同形体必填：它是判断「这四张图能不能互为选项」的依据")

        assets = list(Asset.objects.filter(
            pk__in=asset_ids, org_id=org_id, kind=AssetKind.QUESTION_FIGURE))
        if len(assets) != 4:
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail=f"有 {4 - len(assets)} 张图不属于本机构或不是配图资源",
            )
        by_id = {a.pk: a for a in assets}

        view_label = dict(ViewKind.choices).get(view_kind, view_kind)
        family = FigureFamily.objects.create(
            org_id=org_id,
            course_id=course_id,
            knowledge_node_id=knowledge_node_id,
            # ★ 族名带时间后缀：`uq_figure_family_org_name` 是 (org, name) 唯一，
            #   同名会 IntegrityError。老师连着建两个「简单支架」很常见。
            name=f"{subject_shape.strip()}（{view_label}）"
                 f"-{timezone.now():%m%d-%H%M%S}",
            view_kind=view_kind,
            subject_shape=subject_shape.strip(),
            status=LifecycleStatus.DRAFT,
            note="导入页四选项图拆分生成",
            # ★ 形参早就在签名里，但函数体一直没用它 —— 典型的
            #   「调用方传了、实现悄悄丢了」，界面上看不出任何异常。
            created_by_id=created_by_id,
        )
        for i, aid in enumerate(asset_ids):
            is_correct = i == correct_index
            FigureAsset.objects.create(
                org_id=org_id,
                course_id=course_id,
                file=by_id[aid],
                title=f"{subject_shape.strip()}-{chr(65 + i)}",
                figure_type=figure_type,
                view_kind=view_kind,
                subject_shape=subject_shape.strip(),
                family=family,
                family_role=FamilyRole.CORRECT if is_correct else FamilyRole.DISTRACTOR,
                # ★ 干扰图的「错法」留空：老师框选时不可能说清每张错在哪，
                #   硬填就是编数据。留空的代价只是「不能按错法筛干扰项」，
                #   不影响族完整性与出题。
                defect_kind="",
                source_type=FigureSourceType.SELF_DRAWN,
                status=LifecycleStatus.DRAFT,
                created_by_id=created_by_id,
            )
        return family


class FigureOptionSetService:
    """F3 选项组：从族里选 4 张图绑到 A~D。"""

    @classmethod
    def pick_slots(
        cls,
        *,
        family: FigureFamily,
        arrangement: str = Arrangement.FIXED,
        distractor_kinds: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """只读抽取 4 个槽位（不写库，供前端预览与建题前选图使用）。"""
        state = FigureFamilyService.completeness(family=family)
        if not state["is_complete"]:
            raise ZfError(
                ErrorCode.FIGURE_FAMILY_INCOMPLETE,
                detail="图族不完整：" + "、".join(state["missing"]),
                extra={"family_id": family.pk, **state},
            )

        base = family.assets.filter(deleted_at__isnull=True).select_related("file")
        correct = list(base.filter(family_role=FamilyRole.CORRECT)[:1])
        distractors_qs = base.filter(family_role=FamilyRole.DISTRACTOR)
        if distractor_kinds:
            distractors_qs = distractors_qs.filter(defect_kind__in=distractor_kinds)
            if distractors_qs.count() < family.min_distractor:
                raise ZfError(
                    ErrorCode.FIGURE_FAMILY_INCOMPLETE,
                    detail=(
                        f"按错法 {distractor_kinds} 筛出的干扰图不足 "
                        f"{family.min_distractor} 张，请放宽筛法或补图"
                    ),
                    extra={"family_id": family.pk, "filter": distractor_kinds},
                )
        distractors = list(distractors_qs.order_by("id")[: family.min_distractor])

        picked = correct + distractors
        if arrangement == Arrangement.SHUFFLE:
            random.shuffle(picked)

        return [
            {
                "label": OPTION_LABELS[i],
                "figure_id": a.pk,
                "asset_id": a.file_id,
                "title": a.title,
                "is_correct": a.family_role == FamilyRole.CORRECT,
                "width": a.file.width,
                "height": a.file.height,
            }
            for i, a in enumerate(picked)
        ]

    @classmethod
    def build(
        cls,
        *,
        family: FigureFamily,
        question_id: int | None = None,
        arrangement: str = Arrangement.FIXED,
        distractor_kinds: list[str] | None = None,
        slots: list[dict[str, Any]] | None = None,
    ) -> FigureOptionSet:
        """按族生成一个选项组。

        ★★ 族不完整时**必须抛错**，不能「有几张绑几张」：绑 2 张会生成一道
          只有 A、B 两个选项的题，渲染出来像是不小心删了两个选项，老师会在
          别处补，最后补出「两个正确答案」。宁可拒绝。
        """
        if slots is not None:
            if len(slots) != 4:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"选项组必须正好 4 个槽位 A~D（当前 {len(slots)} 个）",
                )
            labels = [str(s.get("label") or "").upper() for s in slots if isinstance(s, dict)]
            if sorted(labels) != ["A", "B", "C", "D"]:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"槽位标签必须是 A/B/C/D 且不重复：{labels}",
                )
            fig_ids = [int(s["figure_id"]) for s in slots if isinstance(s, dict) and s.get("figure_id")]
            if len(set(fig_ids)) != 4:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail="选项组中不能包含重复底图",
                )
            members = list(
                family.assets.filter(deleted_at__isnull=True, pk__in=fig_ids)
            )
            if len(members) != 4:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail="选项组中存在不属于该族或已删除的底图",
                )
            n_correct = sum(1 for m in members if m.family_role == FamilyRole.CORRECT)
            n_distractor = sum(1 for m in members if m.family_role == FamilyRole.DISTRACTOR)
            if n_correct != 1 or n_distractor != 3:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail="选项组必须恰包含 1 张正确画法与 3 张干扰画法",
                )
            stored_slots = [
                {"label": str(s["label"]).upper(), "figure_id": int(s["figure_id"])}
                for s in slots
            ]
        else:
            picked = cls.pick_slots(
                family=family,
                arrangement=arrangement,
                distractor_kinds=distractor_kinds,
            )
            stored_slots = [
                {"label": s["label"], "figure_id": s["figure_id"]}
                for s in picked
            ]

        # ★ 必须在 create() **之前**判题目是否存在：
        #   `figure_option_set.question_id` 上有 PG 外键约束，`INSERT` 会先被
        #   数据库拦掉并抛 `IntegrityError`——那时 `full_clean()` 根本还没跑，
        #   包在它外面的 try 也就永远不生效（第一版就是这么写的，测试直接炸在
        #   `insert ... violates foreign key constraint`）。
        if question_id:
            from apps.questionbank.models import Question

            if not Question.objects.for_org(family.org_id).filter(pk=question_id).exists():
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"题目 #{question_id} 不存在或不属于本机构，无法绑定选项组",
                    extra={"family_id": family.pk, "question_id": question_id},
                )

        obj = FigureOptionSet.objects.create(
            org_id=family.org_id,
            family=family,
            question_id=question_id,
            slots=stored_slots,
            arrangement=arrangement,
        )
        try:
            obj.full_clean()
        except DjangoValidationError as exc:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"选项组校验未通过：{getattr(exc, 'messages', exc)}",
            ) from exc
        return obj

    @staticmethod
    def slots_to_question_images(*, option_set: FigureOptionSet, question_id: int) -> list[dict]:
        """把选项组翻成 `QuestionImage` 的创建参数（不落库）。

        ★★ 必须落 `QuestionImage(OPTION_A..D)`，**不能**走
          `QuestionOption.image_asset`。组卷门禁只查 `QuestionImage`，
          图一旦走另一条路就绕过逐图确认 —— 表现是「明明有图却说我没图」。
          调用方拿这份参数去 `FigureService.bind(...)` 或直接批量建行。
        """
        from apps.figure.models import FigureAsset as _FA

        ids = [s["figure_id"] for s in option_set.slots if isinstance(s, dict)]
        assets = {
            a.pk: a
            for a in _FA.objects.for_org(option_set.org_id).filter(pk__in=ids)
        }
        rows: list[dict] = []
        for slot in option_set.slots:
            if not isinstance(slot, dict):
                continue
            a = assets.get(slot.get("figure_id"))
            if a is None:
                # ★ 图被删了要显式报，不能静默少一个槽位
                raise ZfError(
                    ErrorCode.FIGURE_MISSING_REFERENCED,
                    detail=f"选项组引用的图 #{slot.get('figure_id')} 已不存在",
                    extra={"option_set_id": option_set.pk, "label": slot.get("label")},
                )
            rows.append(
                {
                    "question_id": question_id,
                    "attach_point": f"OPTION_{slot['label']}",
                    "asset_id": a.file_id,
                    "seq_in_question": OPTION_LABELS.index(slot["label"]) + 1,
                }
            )
        return rows


class FigureAnnotationService:
    """标注方案的增删查。"""

    @staticmethod
    @transaction.atomic
    def upsert(
        *,
        figure: FigureAsset,
        name: str,
        points: list[dict],
        leader_lines: list[dict] | None = None,
        user_id: int | None = None,
    ) -> FigureAnnotation:
        """新建或就地更新一套标注。

        ★ 用 `(figure, name)` 做幂等键：老师反复调同一套标注时不该产生
          十几份同名方案（选的时候根本分不清是哪一份）。
        """
        obj, _created = FigureAnnotation.objects.update_or_create(
            figure=figure,
            name=name,
            defaults={
                "points": points,
                "leader_lines": leader_lines or [],
                "created_by_id": user_id,
            },
        )
        obj.clean()  # 坐标 0~1 校验在模型层，这里显式触发
        obj.save()
        return obj

    @staticmethod
    def delete(*, figure: FigureAsset, annotation_id: int) -> int:
        """删一套标注，返回删除行数。

        ★ 必须带 `figure` 一起过滤：只按 `annotation_id` 删，前端传错一个
          id 就会删掉**别的图**的标注，而调用方拿到的仍是成功。
        """
        deleted, _ = FigureAnnotation.objects.filter(
            pk=annotation_id, figure=figure
        ).delete()
        return deleted


class FigureAssetService:
    """底图的建立与知识点挂载。"""

    @staticmethod
    @transaction.atomic
    def create(
        *,
        org_id: int,
        course_id: int,
        asset_id: int,
        title: str,
        figure_type: str = FigureType.OTHER,
        view_kind: str = "",
        complexity: int = 1,
        subject_shape: str = "",
        tags: list[str] | None = None,
        question_types: list[str] | None = None,
        source_type: str = "SELF_DRAWN",
        copyright_note: str = "",
        usable_publicly: bool = False,
        status: str = LifecycleStatus.DRAFT,
        created_by_id: int | None = None,
    ) -> FigureAsset:
        obj = FigureAsset(
            org_id=org_id,
            course_id=course_id,
            file_id=asset_id,
            title=title,
            figure_type=figure_type,
            view_kind=view_kind,
            subject_shape=subject_shape,
            complexity=complexity,
            tags=tags or [],
            question_types=question_types or [],
            source_type=source_type,
            copyright_note=copyright_note,
            usable_publicly=usable_publicly,
            status=status,
            # ★ 写权限只认创建者（`can_write_content`）。不写这一列，
            #   新建的图立刻变成「谁都改不了」的无主资产。
            created_by_id=created_by_id,
        )
        obj.full_clean()
        obj.save()
        return obj

    @staticmethod
    def attach_node(
        *, asset: FigureAsset, node_id: int, weight: float = 1.0, source: str = "TEACHER"
    ) -> FigureAssetNode:
        """图挂知识点。重复挂载幂等（update_or_create）。"""
        link, _ = FigureAssetNode.objects.update_or_create(
            figure=asset,
            knowledge_node_id=node_id,
            defaults={"org_id": asset.org_id, "weight": weight, "source": source},
        )
        return link

    @staticmethod
    def detach_node(*, asset: FigureAsset, node_id: int) -> int:
        """摘掉某个挂载，返回删除行数。

        ★ 不抛「本来就没挂」的错：摘除是**幂等**动作，界面上的效果是
          「点一下它就没了」。返回 0 表示本来就没挂，调用方照常刷新即可。
        """
        deleted, _ = (
            FigureAssetNode.objects.filter(figure=asset, knowledge_node_id=node_id)
            .delete()
        )
        return deleted

    @classmethod
    @transaction.atomic
    def collect_from_asset(
        cls,
        *,
        org_id: int,
        course_id: int,
        asset_id: int,
        title: str,
        figure_type: str = FigureType.OTHER,
        view_kind: str = "",
        subject_shape: str = "",
        node_ids: list[int] | None = None,
        source_type: str = FigureSourceType.SELF_DRAWN,
        created_by_id: int | None = None,
    ) -> tuple[FigureAsset, bool]:
        """从已有题目/导入配图一键收录进图库（幂等去重）。

        返回 `(FigureAsset, already_existed)`：若同机构同 `file_id` 已在图库中，
        直接返回既有记录，避免同一张图片重复入库。
        """
        from apps.common.constants import AssetKind
        from apps.media.models import Asset

        if not Asset.objects.filter(
            pk=asset_id, org_id=org_id, kind=AssetKind.QUESTION_FIGURE
        ).exists():
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail="图片资源不存在或不属于本机构",
            )

        existing = (
            FigureAsset.objects.for_org(org_id)
            .filter(file_id=asset_id, deleted_at__isnull=True)
            .select_related("file", "family", "created_by")
            .first()
        )
        if existing is not None:
            return existing, True

        obj = cls.create(
            org_id=org_id,
            course_id=course_id,
            asset_id=asset_id,
            title=title.strip()[:200],
            figure_type=figure_type or FigureType.OTHER,
            view_kind=view_kind or "",
            subject_shape=(subject_shape or "").strip()[:100],
            source_type=source_type or FigureSourceType.SELF_DRAWN,
            status=LifecycleStatus.ACTIVE,
            created_by_id=created_by_id,
        )
        for nid in node_ids or []:
            if nid:
                cls.attach_node(asset=obj, node_id=int(nid), source="TEACHER")
        return obj, False
