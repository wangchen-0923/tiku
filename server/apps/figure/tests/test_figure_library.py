"""图库 · 单测。

★★ 本文件守的是 P2 的三条硬约束，它们**都不会自己报错**：

  1. 同族必须同视图、同形体 —— 违反了只会得到一道「怎么选都对」的争议题；
  2. 族必须够 1 正 3 错 —— 不够时若「有几张绑几张」，会得到一道只有 A、B
     两个选项的题，老师会在别处手补，最后补出两个正确答案；
  3. 标注坐标必须归一化 0~1 —— 存了像素值，换分辨率就全错位，且不报错。

  三条都属于本项目最高频的「静默降级」族，只能靠断言守住。
"""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError

from apps.common.constants import AssetKind
from apps.common.exceptions import ErrorCode, ZfError
from apps.figure.models import (
    Arrangement,
    DefectKind,
    FamilyRole,
    FigureAsset,
    FigureFamily,
    LifecycleStatus,
    ViewKind,
)
from apps.figure.selectors import FigureLibrary, FigureSearchInput
from apps.figure.services import (
    FigureAnnotationService,
    FigureAssetService,
    FigureFamilyService,
    FigureOptionSetService,
)
from apps.knowledge.models import Course, KnowledgeNode
from apps.media.models import Asset
from apps.org.models import Org, OrgType

pytestmark = pytest.mark.django_db


# ══════════════════════════════════════════════════════════════
#  造数
# ══════════════════════════════════════════════════════════════


def _org(name: str = "柳市职校") -> Org:
    return Org.objects.create(name=name, type=OrgType.SCHOOL)


def _course(org: Org, code: str = "JXJC") -> Course:
    return Course.objects.create(org=org, name="机械基础", code=code)


def _node(org: Org, course: Course, name: str = "四杆机构") -> KnowledgeNode:
    return KnowledgeNode.objects.create(org=org, course=course, name=name, subject="JXJC")


def _asset_file(org: Org, key: str) -> Asset:
    return Asset.objects.create(
        org=org, kind=AssetKind.QUESTION_FIGURE, oss_key=f"zf/{org.id}/fig/{key}",
        mime="image/png", byte_size=1024, width=800, height=600,
    )


def _figure(
    org: Org, course: Course, *, title: str, view_kind: str = ViewKind.FRONT,
    subject_shape: str = "", key: str | None = None,
) -> FigureAsset:
    return FigureAssetService.create(
        org_id=org.id, course_id=course.id,
        asset_id=_asset_file(org, key or title).id,
        title=title, figure_type="THREE_VIEW", view_kind=view_kind,
        subject_shape=subject_shape,
        status=LifecycleStatus.ACTIVE,
    )


def _family(org: Org, course: Course, name: str = "支架三视图四种画法") -> FigureFamily:
    fam = FigureFamily(
        org=org, course=course, name=name,
        view_kind=ViewKind.FRONT, subject_shape="简单支架",
        status=LifecycleStatus.ACTIVE,
    )
    fam.full_clean()
    fam.save()
    return fam


def _fill_family(
    org: Org, course: Course, fam: FigureFamily, *, n_correct: int = 1, n_distractor: int = 3
) -> None:
    for i in range(n_correct):
        a = _figure(org, course, title=f"正解{i}", key=f"{fam.id}-c{i}")
        FigureFamilyService.add_member(family=fam, asset=a, role=FamilyRole.CORRECT)
    for i in range(n_distractor):
        a = _figure(org, course, title=f"干扰{i}", key=f"{fam.id}-d{i}")
        FigureFamilyService.add_member(
            family=fam, asset=a, role=FamilyRole.DISTRACTOR,
            defect_kind=DefectKind.MISSING_LINE,
        )


# ══════════════════════════════════════════════════════════════
#  1. 族一致性
# ══════════════════════════════════════════════════════════════


class TestFamilyCompatibility:
    def test_same_view_kind_is_rejected(self):
        """同族必须是同一种视图。★ 主视图与轴测图放进同一道四选一题，答案不唯一。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        axono = _figure(org, course, title="轴测图", view_kind=ViewKind.AXONO)

        with pytest.raises(ZfError) as ei:
            FigureFamilyService.add_member(family=fam, asset=axono, role=FamilyRole.DISTRACTOR)

        assert ei.value.zf_code == ErrorCode.FIGURE_FAMILY_MISMATCH
        assert axono.family_id is None  # ★ 拒绝后不能留下半挂状态

    def test_mismatched_subject_shape_is_rejected(self):
        """不同形体的图不能互为选项。

        ★ 这条曾经是**空操作**：`add_member` 把族的 `subject_shape` 传给了自己，
          判断恒为真。修法是让底图自己声明形体，再与族比。
        """
        org = _org()
        course = _course(org)
        fam = _family(org, course)  # 族：简单支架
        cylinder = _figure(org, course, title="带孔圆柱", subject_shape="带孔圆柱")

        with pytest.raises(ZfError) as ei:
            FigureFamilyService.add_member(
                family=fam, asset=cylinder, role=FamilyRole.DISTRACTOR
            )
        assert ei.value.zf_code == ErrorCode.FIGURE_FAMILY_MISMATCH
        assert cylinder.family_id is None

    def test_blank_subject_shape_skips_the_check(self):
        """底图不标形体时不做形体校验（F1 单图出题不需要它）。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        plain = _figure(org, course, title="未标形体的图")

        FigureFamilyService.add_member(family=fam, asset=plain, role=FamilyRole.DISTRACTOR)
        assert plain.family_id == fam.id

    def test_correct_role_cannot_carry_defect_kind(self):
        """正解标「漏线」→ 按错法筛干扰项时会把正解筛出来，出的题无解。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        a = _figure(org, course, title="正解")

        with pytest.raises(ZfError) as ei:
            FigureFamilyService.add_member(
                family=fam, asset=a, role=FamilyRole.CORRECT,
                defect_kind=DefectKind.MISSING_LINE,
            )
        assert ei.value.zf_code == ErrorCode.COMMON_VALIDATION_ERROR

    def test_cross_org_membership_is_rejected(self):
        """跨机构入族必须拦住。★ 否则 A 校的图会出现在 B 校的题里。"""
        org_a, org_b = _org("A校"), _org("B校")
        course_a = _course(org_a, "JXJC")
        course_b = _course(org_b, "JXJC2")
        fam = _family(org_a, course_a)
        alien = _figure(org_b, course_b, title="B校的图", key="alien")

        with pytest.raises(ZfError) as ei:
            FigureFamilyService.add_member(family=fam, asset=alien, role=FamilyRole.DISTRACTOR)
        assert ei.value.zf_code == ErrorCode.ORG_MISMATCH

    def test_remove_member_clears_role_and_defect(self):
        """摘成员要连角色/错误类型一起清。

        ★ 只清 family 会留下「有角色、没族」的孤儿：模型 CHECK 会直接拒，
          更糟的是那种数据在任何筛选里都不出现。
        """
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        a = _figure(org, course, title="干扰")
        FigureFamilyService.add_member(
            family=fam, asset=a, role=FamilyRole.DISTRACTOR, defect_kind=DefectKind.ALIGNMENT
        )
        FigureFamilyService.remove_member(asset=a)
        a.refresh_from_db()
        assert a.family_id is None and a.family_role == "" and a.defect_kind == ""


# ══════════════════════════════════════════════════════════════
#  2. 完整性（现算）与出题门禁
# ══════════════════════════════════════════════════════════════


class TestCompleteness:
    def test_empty_family_is_incomplete_with_actionable_missing(self):
        """空族的 `missing` 必须能直接展示给老师（「还缺 1 张正确画法」）。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)

        state = FigureFamilyService.completeness(family=fam)
        assert state["is_complete"] is False
        assert "还缺 1 张正确画法" in state["missing"]
        assert "还缺 3 张干扰画法" in state["missing"]

    def test_two_member_family_is_incomplete(self):
        """1 正 1 错 = 半成品，不许出题。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam, n_correct=1, n_distractor=1)

        assert FigureFamilyService.completeness(family=fam)["is_complete"] is False

    def test_completeness_follows_membership_without_stored_field(self):
        """补齐第 3 张干扰图后立刻变完整。

        ★ 这条是「不存 INCOMPLETE 字段」的理由：存字段就得在每次增删时同步，
          漏一处永久错。这里证明现算永远跟得上。
        """
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam, n_correct=1, n_distractor=2)
        assert FigureFamilyService.completeness(family=fam)["is_complete"] is False

        extra = _figure(org, course, title="干扰补齐")
        FigureFamilyService.add_member(
            family=fam, asset=extra, role=FamilyRole.DISTRACTOR,
            defect_kind=DefectKind.WRONG_VIEW,
        )
        assert FigureFamilyService.completeness(family=fam)["is_complete"] is True


class TestOptionSetBuild:
    def test_incomplete_family_cannot_build(self):
        """族不够 4 张必须拒绝，**不能**「有几张绑几张」。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam, n_correct=1, n_distractor=1)

        with pytest.raises(ZfError) as ei:
            FigureOptionSetService.build(family=fam)
        assert ei.value.zf_code == ErrorCode.FIGURE_FAMILY_INCOMPLETE

    def test_complete_family_builds_four_slots_a_to_d(self):
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam)

        obj = FigureOptionSetService.build(family=fam, arrangement=Arrangement.SHUFFLE)
        assert [s["label"] for s in obj.slots] == ["A", "B", "C", "D"]
        assert all(isinstance(s["figure_id"], int) for s in obj.slots)
        assert obj.arrangement == Arrangement.SHUFFLE

    def test_first_slot_is_the_correct_figure(self):
        """A 位必须是正解。★ 否则「四个选项都是图」的题没有稳定答案。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam)
        correct_id = (
            FigureAsset.objects.for_org(org.id)
            .filter(family=fam, family_role=FamilyRole.CORRECT)
            .values_list("id", flat=True)
            .first()
        )

        obj = FigureOptionSetService.build(family=fam)
        assert obj.slots[0]["figure_id"] == correct_id

    def test_distractor_filter_too_narrow_is_rejected(self):
        """按错法筛出的干扰图不足 3 张 → 拒绝，不降级成 2 个选项。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam)  # 3 张都是 MISSING_LINE

        with pytest.raises(ZfError) as ei:
            FigureOptionSetService.build(
                family=fam, distractor_kinds=[DefectKind.SECTION_POS]
            )
        assert ei.value.zf_code == ErrorCode.FIGURE_FAMILY_INCOMPLETE

    def test_slots_translate_to_question_images_on_option_attach_points(self):
        """★ 必须翻成 `QuestionImage(OPTION_A..D)`。

          组卷门禁只查 `QuestionImage`，图若走 `QuestionOption.image_asset`
          就绕过逐图确认——表现是「明明有图却说我没图」。
        """
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam)
        # ★ 选项组先建、后绑题：老师常常是「先选图，再决定挂哪道题」
        obj = FigureOptionSetService.build(family=fam)

        rows = FigureOptionSetService.slots_to_question_images(
            option_set=obj, question_id=9527
        )
        assert len(rows) == 4
        assert [r["attach_point"] for r in rows] == [
            "OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"
        ]
        assert [r["seq_in_question"] for r in rows] == [1, 2, 3, 4]

    def test_binding_a_missing_question_is_a_business_error_not_500(self):
        """绑不存在的题 → 业务错误。

        ★ `full_clean()` 对 FK 抛的是 Django `ValidationError`，不包装就会
          冒成 500。「题目不存在」是最常见的输入错误，不该表现成服务端故障。
        """
        org = _org()
        course = _course(org)
        fam = _family(org, course)
        _fill_family(org, course, fam)

        with pytest.raises(ZfError) as ei:
            FigureOptionSetService.build(family=fam, question_id=999999)
        assert ei.value.zf_code == ErrorCode.COMMON_VALIDATION_ERROR


# ══════════════════════════════════════════════════════════════
#  3. 标注方案
# ══════════════════════════════════════════════════════════════


class TestAnnotation:
    def test_normalized_coords_accepted(self):
        org = _org()
        course = _course(org)
        fig = _figure(org, course, title="四杆机构")

        anno = FigureAnnotationService.upsert(
            figure=fig, name="标 AB 问曲柄",
            points=[{"label": "A", "x": 0.32, "y": 0.45}, {"label": "B", "x": 0.7, "y": 0.5}],
        )
        assert len(anno.points) == 2

    def test_pixel_coords_rejected(self):
        """★ 存像素坐标不会报错，但换分辨率就全错位——必须在写入口拒。"""
        org = _org()
        course = _course(org)
        fig = _figure(org, course, title="四杆机构")

        with pytest.raises(ValidationError):
            FigureAnnotationService.upsert(
                figure=fig, name="像素坐标", points=[{"label": "A", "x": 320, "y": 450}]
            )

    def test_same_name_updates_in_place(self):
        """同名标注是「调这一套」，不是「再存一套」。"""
        org = _org()
        course = _course(org)
        fig = _figure(org, course, title="四杆机构")

        FigureAnnotationService.upsert(
            figure=fig, name="方案一", points=[{"label": "A", "x": 0.1, "y": 0.2}]
        )
        second = FigureAnnotationService.upsert(
            figure=fig, name="方案一", points=[{"label": "A", "x": 0.3, "y": 0.4}]
        )
        assert fig.annotations.count() == 1
        assert second.points[0]["x"] == 0.3


# ══════════════════════════════════════════════════════════════
#  4. 检索
# ══════════════════════════════════════════════════════════════


class TestSearch:
    def test_candidates_only_list_complete_families(self):
        """★ 半成品族不能出现在 F3 的「可选项」里。

          出现了再在提交时报错，老师会以为系统坏了——不如一开始看不见。
        """
        org = _org()
        course = _course(org)
        good = _family(org, course, "完整族")
        _fill_family(org, course, good)
        bad = _family(org, course, "半成品族")
        _fill_family(org, course, bad, n_correct=1, n_distractor=1)

        rows = FigureLibrary.family_candidates(org_id=org.id)
        names = {r["name"] for r in rows}
        assert "完整族" in names
        assert "半成品族" not in names

    def test_detail_still_shows_incomplete_family(self):
        """详情**要能**看半成品（老师才知道补什么），与可选项列表用途不同。"""
        org = _org()
        course = _course(org)
        fam = _family(org, course, "半成品族")
        _fill_family(org, course, fam, n_correct=1, n_distractor=1)

        data = FigureLibrary.family_detail(org_id=org.id, family_id=fam.id)
        assert data is not None
        assert data["completeness"]["is_complete"] is False
        assert len(data["members"]) == 2

    def test_tag_filter_does_not_override_keyword(self):
        """词与标签是「与」关系。★ 早先设计成「有词就不看标签」，老师以为标签没存上。"""
        org = _org()
        course = _course(org)
        a = FigureAssetService.create(
            org_id=org.id, course_id=course.id,
            asset_id=_asset_file(org, "t1").id, title="四杆机构简图",
            figure_type="KINEMATIC", view_kind=ViewKind.FRONT,
            tags=["曲柄"], status=LifecycleStatus.ACTIVE,
        )
        FigureAssetService.create(
            org_id=org.id, course_id=course.id,
            asset_id=_asset_file(org, "t2").id, title="四杆机构受力图",
            figure_type="KINEMATIC", view_kind=ViewKind.FRONT,
            tags=["连杆"], status=LifecycleStatus.ACTIVE,
        )

        hits = FigureLibrary.search(
            org_id=org.id,
            cond=FigureSearchInput(keyword="四杆机构", tags=("曲柄",)),
        )
        assert [x.id for x in hits] == [a.id]

    def test_search_is_org_isolated(self):
        org_a, org_b = _org("A校"), _org("B校")
        course_a, course_b = _course(org_a, "JXJC"), _course(org_b, "JXJC")
        _figure(org_a, course_a, title="A校的图", key="a")
        _figure(org_b, course_b, title="B校的图", key="b")

        hits = FigureLibrary.search(org_id=org_a.id, cond=FigureSearchInput())
        assert all(x.org_id == org_a.id for x in hits)
        assert len(hits) == 1
