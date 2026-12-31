"""图库 · 视图层。

职责：参数校验、权限、调 Service/Selector、序列化。
★ 禁止业务判断、禁止直接 ORM 写。

★★ 两个列表接口刻意分开，不要合并：

    GET /figures/families/             管理用的族列表（含半成品，带还缺几张）
    GET /figures/families/?usable=1    出 F3 题时的**可选项**（只列够 1 正 3 错）

  合并成一个「带过滤参数」的接口看起来更省，但两边的排序与字段完全不同：
  管理侧要按「缺多少」排，出题侧要按名称排且绝不能出现半成品。合并后
  一定会有调用方忘传 `usable=1`，然后老师点进一个半成品族、选完 4 个槽位、
  最后被拒——比一开始就看不见糟得多。
"""

from __future__ import annotations

from django.db.models import Count
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.exceptions import ErrorCode, ZfError
from apps.common.pagination import StandardPagination
from apps.common.permissions import IsTeacherAccount
from apps.common.responses import created, ok
from apps.common.scoping import assert_content_writable, can_write_content

from .models import FigureAsset, FigureFamily, FigureOptionSet, FigureType, LifecycleStatus
from .selectors import FigureLibrary, FigureSearchInput
from .serializers import (
    FamilyMemberAddSerializer,
    FamilyMemberPatchSerializer,
    FigureAnnotationSerializer,
    FigureAnnotationUpsertSerializer,
    FigureAssetCollectSerializer,
    FigureAssetCreateSerializer,
    FigureAssetSerializer,
    FigureAssetUpdateSerializer,
    FigureFamilyCreateSerializer,
    FigureFamilySerializer,
    FigureFamilyUpdateSerializer,
    FigureOptionSetCreateSerializer,
    FigureOptionSetSerializer,
)
from .services import (
    FigureAnnotationService,
    FigureAssetService,
    FigureFamilyService,
    FigureOptionSetService,
)


def _org_id(request: Request) -> int:
    org_id = getattr(request.user, "org_id", None)
    if not org_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="当前账号未绑定机构")
    return int(org_id)


def _int(q: dict, key: str) -> int | None:
    v = q.get(key)
    if v in (None, ""):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail=f"参数 {key} 必须是整数")


def _writable(request: Request, obj, what: str) -> None:
    """图库写入口的统一判据：**只认创建者**（管理员也只读）。

    ★★ 为什么必须补这一道（2026-12-04 回归时抓到）：
      图库的读是机构内共享的 —— 老师看得见同事的图，界面也早就把别人的图
      以只读抽屉打开（`can_edit=false`）。但**接口没拦**：实测拿别人的图 id
      直接 PATCH 返回 200，改成功了。

      这正是最糟的一类：界面上「只读」是真的、点上按钮也确实不能编辑，
      于是没人会去试接口 —— 直到有人用 curl 或前端 bug 改掉了别人的图。
      `can_edit` 与真正放行必须是**同一个判据**（`can_write_content`），
      否则「只读」只是控件上的一个 `disabled`。

    ★ 无主历史图（`created_by` 为空）按 `can_write_content` 的既有口径
      放开给本校管理员接管，教师仍不行 —— 那条判据只写在这一处。
    """
    assert_content_writable(request.user, obj, what=what)

# ══════════════════════════════════════════════════════════════
#  底图
# ══════════════════════════════════════════════════════════════


class FigureAssetListCreateView(APIView):
    """`/api/v1/figures/assets/` 底图检索与新建。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        tags = tuple(t for t in (q.get("tags") or "").split(",") if t.strip())
        cond = FigureSearchInput(
            keyword=(q.get("q") or "").strip(),
            tags=tags,
            course_id=_int(q, "course_id"),
            node_id=_int(q, "node_id"),
            family_id=_int(q, "family_id"),
            figure_type=q.get("figure_type") or "",
            view_kind=q.get("view_kind") or "",
            complexity_max=_int(q, "complexity_max"),
            only_usable=(q.get("all") != "1"),
            # ★ 按人筛选（2026-12-04）：`owner_id=0` 是「未标注归属」，
            #   与下拉里那一项同值，所以这里只校验整数、不改写语义。
            owner_id=_int(q, "owner_id"),
        )
        qs = FigureLibrary.search(org_id=org_id, cond=cond)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        file_ids = [a.file_id for a in page]
        question_counts: dict[int, int] = {}
        if file_ids:
            from apps.questionbank.models import QuestionImage

            question_counts = {
                row["asset_id"]: row["n"]
                for row in (
                    QuestionImage.objects.filter(
                        deleted_at__isnull=True, asset_id__in=file_ids
                    )
                    .values("asset_id")
                    .annotate(n=Count("question_id", distinct=True))
                )
            }
        return paginator.get_paginated_response(
            FigureAssetSerializer(
                page,
                many=True,
                context={"request": request, "question_counts": question_counts},
            ).data
        )

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = FigureAssetCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        obj = FigureAssetService.create(
            org_id=org_id,
            course_id=v["course_id"],
            asset_id=v["asset_id"],
            title=v["title"],
            figure_type=v.get("figure_type") or FigureType.OTHER,
            view_kind=v.get("view_kind") or "",
            subject_shape=v.get("subject_shape") or "",
            complexity=v.get("complexity", 1),
            tags=v.get("tags") or [],
            question_types=v.get("question_types") or [],
            source_type=v.get("source_type") or "SELF_DRAWN",
            copyright_note=v.get("copyright_note") or "",
            usable_publicly=bool(v.get("usable_publicly")),
            status=v.get("status") or LifecycleStatus.DRAFT,
            created_by_id=request.user.pk,
        )
        return created(
            FigureAssetSerializer(obj, context={"request": request}).data,
            message="图片已入库",
        )


class FigureCreatorListView(APIView):
    """`/api/v1/figures/creators/` 谁上传了图（按人筛选下拉的数据源）。

    ★★ 为什么单独一个接口，而不是把 `creators` 塞进列表响应：
      列表响应由 `StandardPagination` 统一包装（`items/total/next/previous`），
      往里加字段要在每个分页视图各改一遍；而这份数据只在**筛选条**用，
      与当前页无关，翻页时不该重复下发。

    ★ 计数口径与列表同源（同一个 `_base_queryset`），所以下拉里的
      「张三 12 张」点进去一定是 12 张 —— 两处各数一遍迟早漂移，
      而漂移的表现只是「数字对不上」，没人会报这个 bug。

    ★ 只返回**有图的人**（外加 `id=0` 的「未标注归属」那一组）：
      把机构里几十个 0 张的账号列进下拉，等于给一堆「选了没反应」的选项。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        # 机构判据与列表同一个（`_org_id`）：平台管理员没有机构，
        # 这条与 `/figures/assets/` 的行为保持一致 —— 同一页上的两个请求
        # 不该一个 403 一个 200，否则前端只能显示半页。
        q = request.query_params
        rows = FigureLibrary.creator_counts(
            org_id=_org_id(request),
            course_id=_int(q, "course_id"),
            only_usable=(q.get("all") != "1"),
        )
        # `is_me` 由后端标：前端拿 id 跟登录用户比也行，但那样「我」这个标签
        # 就依赖前端会话状态；后端标一次，下拉文案不必自己判断。
        me = request.user.pk
        for r in rows:
            r["is_me"] = r["id"] == me
        return ok({"items": rows})


class FigureAssetDetailView(APIView):
    """`/api/v1/figures/assets/{id}/` 详情 / 改 / 软删。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def _get(self, request: Request, pk: int) -> FigureAsset:
        obj = (
            FigureAsset.objects.for_org(_org_id(request))
            .filter(pk=pk, deleted_at__isnull=True)
            .first()
        )
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图片不存在")
        return obj

    def get(self, request: Request, pk: int) -> Response:
        return ok(FigureAssetSerializer(
            self._get(request, pk), context={"request": request}).data)

    def patch(self, request: Request, pk: int) -> Response:
        obj = self._get(request, pk)
        _writable(request, obj, "图片")
        s = FigureAssetUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        if "view_kind" in v and v["view_kind"] != obj.view_kind and obj.family_id is not None:
            raise ZfError(
                ErrorCode.FIGURE_FAMILY_MISMATCH,
                detail="该图已在图族中，不能修改视图种类 —— 请先从图族移除",
            )
        for k, val in v.items():
            setattr(obj, k, val)
        obj.full_clean()
        obj.save()
        return ok(
            FigureAssetSerializer(obj, context={"request": request}).data,
            message="已保存",
        )

    def delete(self, request: Request, pk: int) -> Response:
        """软删。

        ★ 还在族里就拒绝：直接删会让族悄悄少一张图，而族是否「够 1 正 3 错」
          是现算的——删完那一刻，本来能出题的族可能就变成半成品，
          而正在用它的老师只会看到「选项少了一个」。
        """
        obj = self._get(request, pk)
        _writable(request, obj, "图片")
        if obj.family_id:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="该图还在图族中，请先从族里移除再删除",
            )
        obj.delete()
        return ok({"id": pk}, message="已移入回收站")


class FigureAssetNodeView(APIView):
    """`/api/v1/figures/assets/{id}/nodes/` 图挂知识点：查 / 挂 / 摘。

    ★ 三件缺一不可：
        没有 GET，老师看不见这张图已经挂在哪 —— 只能靠记忆，
        于是同一个知识点被挂三遍（`update_or_create` 幂等，所以不报错，
        但列表里也看不出来）；
        没有 DELETE，挂错了只能去数据库改；
        只有 POST 的接口在界面上表现为「点一下多一个，永远减不掉」。
    """

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def _get(self, request: Request, pk: int) -> FigureAsset:
        obj = (
            FigureAsset.objects.for_org(_org_id(request))
            .filter(pk=pk, deleted_at__isnull=True)
            .first()
        )
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图片不存在")
        return obj

    def get(self, request: Request, pk: int) -> Response:
        obj = self._get(request, pk)
        rows = obj.node_links.select_related("knowledge_node").order_by(
            "knowledge_node__code"
        )
        return ok(
            [
                {
                    "node_id": r.knowledge_node_id,
                    "name": r.knowledge_node.name,
                    "code": r.knowledge_node.code,
                    "weight": str(r.weight),
                    "source": r.source,
                }
                for r in rows
            ]
        )

    def post(self, request: Request, pk: int) -> Response:
        obj = self._get(request, pk)
        _writable(request, obj, "图片")
        node_id = request.data.get("node_id")
        if not isinstance(node_id, int):
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="node_id 必须是整数")
        FigureAssetService.attach_node(asset=obj, node_id=node_id)
        return created({"figure_id": obj.pk, "node_id": node_id}, message="已挂到知识点")

    def delete(self, request: Request, pk: int) -> Response:
        obj = self._get(request, pk)
        _writable(request, obj, "图片")
        node_id = _int(request.query_params.dict(), "node_id")
        if not node_id:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="缺少 node_id")
        FigureAssetService.detach_node(asset=obj, node_id=node_id)
        return ok({"figure_id": obj.pk, "node_id": node_id}, message="已摘除")


class FigureAnnotationView(APIView):
    """`/api/v1/figures/assets/{id}/annotations/` 标注方案列表与保存。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        obj = FigureAsset.objects.for_org(org_id).filter(pk=pk).first()
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图片不存在")
        rows = obj.annotations.order_by("id")
        return ok(FigureAnnotationSerializer(rows, many=True).data)

    def post(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        obj = FigureAsset.objects.for_org(org_id).filter(pk=pk).first()
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图片不存在")
        _writable(request, obj, "图片")
        s = FigureAnnotationUpsertSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        anno = FigureAnnotationService.upsert(
            figure=obj,
            name=v["name"],
            points=v["points"],
            leader_lines=v.get("leader_lines") or [],
            user_id=request.user.pk,
        )
        return created(FigureAnnotationSerializer(anno).data, message="标注已保存")

    def delete(self, request: Request, pk: int) -> Response:
        """删一套标注。`?annotation_id=` 是**必填**的。"""
        obj = FigureAsset.objects.for_org(_org_id(request)).filter(pk=pk).first()
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图片不存在")
        _writable(request, obj, "图片")
        annotation_id = _int(request.query_params.dict(), "annotation_id")
        if not annotation_id:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="缺少 annotation_id")
        FigureAnnotationService.delete(figure=obj, annotation_id=annotation_id)
        return ok({"figure_id": obj.pk, "annotation_id": annotation_id}, message="标注已删除")


# ══════════════════════════════════════════════════════════════
#  图族
# ══════════════════════════════════════════════════════════════


class FigureFamilyListCreateView(APIView):
    """`/api/v1/figures/families/` 族列表与新建。见模块 docstring 的两种用途。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        course_id = _int(q, "course_id")
        if q.get("usable") == "1":
            return ok(
                FigureLibrary.family_candidates(
                    org_id=org_id, node_id=_int(q, "node_id"), course_id=course_id
                )
            )
        qs = (
            FigureFamily.objects.for_org(org_id)
            .filter(deleted_at__isnull=True)
            .select_related("created_by")
            .with_counts()
            .order_by("name")
        )
        if course_id:
            qs = qs.filter(course_id=course_id)
        if q.get("status"):
            qs = qs.filter(status=q["status"])
        rows = list(qs)
        payload = []
        for fam in rows:
            data = FigureFamilySerializer(fam, context={"request": request}).data
            data["completeness"] = FigureFamilyService.format_completeness(
                n_correct=fam.n_correct or 0,
                n_distractor=fam.n_distractor or 0,
                n_total=fam.n_total or 0,
                min_correct=fam.min_correct,
                min_distractor=fam.min_distractor,
            )
            payload.append(data)
        return ok(payload)

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = FigureFamilyCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        fam = FigureFamily(
            org_id=org_id,
            course_id=v["course_id"],
            name=v["name"],
            view_kind=v["view_kind"],
            subject_shape=v["subject_shape"],
            knowledge_node_id=v.get("knowledge_node_id"),
            status=v.get("status") or LifecycleStatus.DRAFT,
            note=v.get("note") or "",
            # ★★ 归属必须在这里写（2026-12-04）：`created_by` 是图库写权限的
            #   唯一依据，漏写就是一条谁都改不了的族（除了管理员）。
            #   「新建时忘了写归属」不会报任何错，只会在下次编辑时变成 403 ——
            #   而那时老师已经把它当成「系统不让我改我自己的族」了。
            created_by_id=request.user.pk,
        )
        fam.full_clean()
        fam.save()
        data = FigureFamilySerializer(fam, context={"request": request}).data
        data["completeness"] = FigureFamilyService.completeness(family=fam)
        return created(data, message="图族已创建")


class FigureFamilyDetailView(APIView):
    """`/api/v1/figures/families/{id}/` 族详情（**含半成品**，带还缺几张）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        data = FigureLibrary.family_detail(
            org_id=_org_id(request), family_id=pk, user=request.user
        )
        if data is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图族不存在")
        return ok(data)

    def patch(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        fam = (
            FigureFamily.objects.for_org(org_id)
            .filter(pk=pk, deleted_at__isnull=True)
            .first()
        )
        if fam is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图族不存在")
        _writable(request, fam, "图族")
        if "view_kind" in request.data and request.data["view_kind"] != fam.view_kind:
            raise ZfError(
                ErrorCode.FIGURE_FAMILY_MISMATCH,
                detail="族的视图种类不能改——族内已有图，改了它们全部失配",
            )
        # ★ 形体与视图同理：族内成员的形体都等于旧值，改族的形体等于让
        #   **全部**成员瞬间失配，而失配不报错，「够不够出题」照样算得出来，
        #   直到四个选项里出现两个正确答案。空族随便改。
        new_shape = request.data.get("subject_shape")
        if (
            new_shape is not None
            and new_shape != fam.subject_shape
            and fam.assets.exists()
        ):
            raise ZfError(
                ErrorCode.FIGURE_FAMILY_MISMATCH,
                detail="族的形体不能改——族内还有图。先把成员移出，或新建一个族",
            )
        s = FigureFamilyUpdateSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        for field, value in dict(s.validated_data).items():
            setattr(fam, field, value)
        fam.full_clean()
        fam.save()
        data = FigureFamilySerializer(fam, context={"request": request}).data
        data["completeness"] = FigureFamilyService.completeness(family=fam)
        return ok(data, message="已保存")

    def delete(self, request: Request, pk: int) -> Response:
        """软删族。

        ★ 返回值带 `released_members`：这些图**不会**跟着消失，只是不再属于
          任何族。界面必须说出来，否则老师会以为「删族=删图」而不敢点。
        """
        org_id = _org_id(request)
        fam = (
            FigureFamily.objects.for_org(org_id)
            .filter(pk=pk, deleted_at__isnull=True)
            .first()
        )
        if fam is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图族不存在")
        _writable(request, fam, "图族")
        n = FigureFamilyService.delete(family=fam)
        return ok(
            {"id": pk, "released_members": n},
            message=f"图族已删除，{n} 张图已退出该族（图片本身保留）",
        )


class FigureFamilyMemberView(APIView):
    """`/api/v1/figures/families/{id}/members/` 加成员 / 改成员 / 摘成员。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def _family(self, request: Request, pk: int) -> FigureFamily:
        fam = (
            FigureFamily.objects.for_org(_org_id(request))
            .filter(pk=pk, deleted_at__isnull=True)
            .first()
        )
        if fam is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图族不存在")
        return fam

    def _asset(self, request: Request, asset_id: int) -> FigureAsset:
        asset = (
            FigureAsset.objects.for_org(_org_id(request))
            .filter(pk=asset_id, deleted_at__isnull=True)
            .first()
        )
        if asset is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图片不存在")
        return asset

    def post(self, request: Request, pk: int) -> Response:
        fam = self._family(request, pk)
        _writable(request, fam, "图族")
        s = FamilyMemberAddSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        asset = self._asset(request, v["asset_id"])
        # ★ 入族写的是**这张图**的 `family_id` / `family_role`，
        #   所以别人的图也不能被塞进我的族 —— 那是在改别人的资产。
        _writable(request, asset, "图片")
        FigureFamilyService.add_member(
            family=fam, asset=asset, role=v["role"], defect_kind=v.get("defect_kind") or ""
        )
        return created(
            {
                "family_id": fam.pk,
                "asset_id": asset.pk,
                "completeness": FigureFamilyService.completeness(family=fam),
            },
            message="已加入图族",
        )

    def patch(self, request: Request, pk: int) -> Response:
        """改成员的角色 / 错误类型。

        ★ 与 `DELETE + POST` 的区别：这条路径**不动** `family_role` 之外的
          东西，也不会把图短暂摘出族。先摘再加会让「族够不够出题」在中间
          那一刻变成不完整，若恰好有老师在出题，就会撞上
          `FIGURE.FAMILY_INCOMPLETE`。
        """
        fam = self._family(request, pk)
        _writable(request, fam, "图族")
        s = FamilyMemberPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        asset = self._asset(request, v["asset_id"])
        _writable(request, asset, "图片")
        FigureFamilyService.update_member(
            family=fam,
            asset=asset,
            role=v.get("role"),
            defect_kind=v.get("defect_kind"),
        )
        return ok(
            {
                "family_id": fam.pk,
                "asset_id": asset.pk,
                "family_role": asset.family_role,
                "defect_kind": asset.defect_kind,
                "completeness": FigureFamilyService.completeness(family=fam),
            },
            message="已更新",
        )

    def delete(self, request: Request, pk: int) -> Response:
        fam = self._family(request, pk)
        _writable(request, fam, "图族")
        asset_id = _int(request.query_params.dict(), "asset_id")
        if not asset_id:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="缺少 asset_id")
        asset = FigureAsset.objects.for_org(_org_id(request)).filter(pk=asset_id).first()
        if asset is None or asset.family_id != fam.pk:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="该图不在这个族里")
        _writable(request, asset, "图片")
        FigureFamilyService.remove_member(asset=asset)
        return ok(
            {"family_id": fam.pk, "completeness": FigureFamilyService.completeness(family=fam)},
            message="已移出图族",
        )


# ══════════════════════════════════════════════════════════════
#  选项组（F3）
# ══════════════════════════════════════════════════════════════


def _assert_family_usable_by(request: Request, fam: FigureFamily) -> None:
    """图族出题校验：启用态（ACTIVE）对本机构全员共享借用；草稿/归档仅创建者可用。"""
    if fam.status == LifecycleStatus.ACTIVE:
        return
    if not can_write_content(request.user, fam):
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN,
            detail="草稿或已归档的图族不能直接借用出题",
        )


class FigureOptionSetPreviewView(APIView):
    """`POST /api/v1/figures/option-sets/preview/` 只读抽取 4 个选项槽位（不写库）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = FigureOptionSetCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        fam = (
            FigureFamily.objects.for_org(org_id)
            .filter(pk=v["family_id"], deleted_at__isnull=True)
            .first()
        )
        if fam is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图族不存在")
        _assert_family_usable_by(request, fam)
        slots = FigureOptionSetService.pick_slots(
            family=fam,
            arrangement=v.get("arrangement") or "FIXED",
            distractor_kinds=v.get("distractor_kinds") or None,
        )
        return ok(
            {
                "family_id": fam.pk,
                "family_name": fam.name,
                "arrangement": v.get("arrangement") or "FIXED",
                "slots": slots,
            }
        )


class FigureOptionSetCreateView(APIView):
    """`POST /api/v1/figures/option-sets/` 按族生成选项组并落库。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = FigureOptionSetCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        fam = (
            FigureFamily.objects.for_org(org_id)
            .filter(pk=v["family_id"], deleted_at__isnull=True)
            .first()
        )
        if fam is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图族不存在")
        _assert_family_usable_by(request, fam)
        # ★ 绑定题目时先确认题目属于本机构：否则要么在 service 里抛成 500，
        #   要么更糟——把 A 校的题目 id 绑进 B 校的选项组。
        qid = v.get("question_id")
        if qid:
            from apps.questionbank.models import Question

            if not Question.objects.for_org(org_id).filter(pk=qid).exists():
                raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在或不属于本机构")
        obj = FigureOptionSetService.build(
            family=fam,
            question_id=v.get("question_id"),
            arrangement=v.get("arrangement") or "FIXED",
            distractor_kinds=v.get("distractor_kinds") or None,
            slots=v.get("slots"),
        )
        return created(FigureOptionSetSerializer(obj).data, message="选项组已生成")


class FigureAssetCollectView(APIView):
    """`POST /api/v1/figures/assets/collect/` 一键收录题目/导入配图到图库（幂等去重）。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def post(self, request: Request) -> Response:
        org_id = _org_id(request)
        s = FigureAssetCollectSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        v = dict(s.validated_data)
        obj, existed = FigureAssetService.collect_from_asset(
            org_id=org_id,
            course_id=v["course_id"],
            asset_id=v["asset_id"],
            title=v["title"],
            figure_type=v.get("figure_type") or FigureType.OTHER,
            view_kind=v.get("view_kind") or "",
            subject_shape=v.get("subject_shape") or "",
            node_ids=v.get("node_ids") or [],
            source_type=v.get("source_type") or "SELF_DRAWN",
            created_by_id=request.user.pk,
        )
        payload = {
            "figure": FigureAssetSerializer(obj, context={"request": request}).data,
            "already_existed": existed,
        }
        if existed:
            return ok(payload, message="该图片已在配图库中")
        return created(payload, message="已收入配图库")


class FigureAssetCollectedMapView(APIView):
    """`GET /api/v1/figures/assets/collected-map/?asset_ids=1,2,3` 批量查是否已入库。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        raw = (request.query_params.get("asset_ids") or "").strip()
        ids: list[int] = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                ids.append(int(part))
            except ValueError:
                raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="asset_ids 必须是整数列表")
        if not ids:
            return ok({"collected": {}})
        rows = (
            FigureAsset.objects.for_org(org_id)
            .filter(file_id__in=ids, deleted_at__isnull=True)
            .values_list("file_id", "id")
        )
        collected = {str(fid): pk for fid, pk in rows}
        return ok({"collected": collected})


class FigureRecommendView(APIView):
    """`GET /api/v1/figures/recommend/` 按题目或条件推荐候选底图与图族。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request) -> Response:
        org_id = _org_id(request)
        q = request.query_params
        qid = _int(q, "question_id")
        question = None
        if qid:
            from apps.questionbank.models import Question

            question = (
                Question.objects.for_org(org_id)
                .filter(pk=qid, deleted_at__isnull=True)
                .prefetch_related("knowledge_links", "images")
                .first()
            )
            if question is None:
                raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题目不存在")

        course_id = _int(q, "course_id")
        node_id = _int(q, "node_id")
        spec: dict[str, str] = {}
        for k in ("kind", "figure_type", "view_kind", "subject_shape", "description"):
            val = (q.get(k) or "").strip()
            if val:
                spec[k] = val

        data = FigureLibrary.recommend(
            org_id=org_id,
            question=question,
            course_id=course_id,
            node_ids=[node_id] if node_id else None,
            spec=spec or None,
        )
        return ok(data)


class FigureOptionSetImagesView(APIView):
    """`GET /api/v1/figures/option-sets/{id}/images/` 预览：翻成 QuestionImage 参数。"""

    permission_classes = [IsAuthenticated, IsTeacherAccount]

    def get(self, request: Request, pk: int) -> Response:
        org_id = _org_id(request)
        obj = FigureOptionSet.objects.filter(pk=pk, org_id=org_id).first()
        if obj is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="选项组不存在")
        rows = FigureOptionSetService.slots_to_question_images(
            option_set=obj, question_id=obj.question_id or 0
        )
        return ok({"option_set_id": obj.pk, "rows": rows})
