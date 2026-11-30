"""知识点个性标签（批次 C · 方案第 4 条）。

═══════════════════════════════════════════════════════════════════
 一句话
═══════════════════════════════════════════════════════════════════

  「重点」「易错」「实训必考」这类**教师自己的口味**，挂在**自己的**
  知识节点上，组卷时把标签解析成节点集合，复用现有 `node_ids` 通道。

═══════════════════════════════════════════════════════════════════
 四条必须记死的边界
═══════════════════════════════════════════════════════════════════

  1. **按人归属，不按机构共享**（`created_by`）。
     共享的话，甲老师标「必考」，乙老师的组卷范围被悄悄改掉，
     而且界面上看不出来源 —— 与批次 B「一人一棵树」同一条理由。

  2. **只能挂在自己有写权限的节点上**（沿「节点 → 课程」判，
     复用 `assert_course_writable`）。公共课程库里的节点，
     要先挂载出副本才能打标签 —— 否则标签会挂在只读的源上，
     下次公共库一更新，标签就指向了别人的树。

  3. **组卷取数只认自己的标签**（`resolve_node_ids(user=)`）：
     标签 id 是递增整数，不校验归属就能拿别人的标签取数，
     等于给了个「按 id 窥探别人知识点范围」的口子。

  4. **标签对公共题库的题无效**（这是业务事实，不是缺陷）：
     公共题挂在来源机构的树上，你的标签覆盖不到它们。
     所以「按标签出题」只覆盖「自己建的题 + 自己下载的题」。
     界面必须把这句话写出来，不能做成看起来全能。

★ 删除标签时**连关联一起删**：标签都不在了，打标动作没有意义。
  只软删标签、留着关联的话，`node_count` 统计要处处加过滤器，
  漏一处就会显示「标签有 12 个知识点」而点开是空的。
"""

from __future__ import annotations

import re
from typing import Any

from django.db import transaction
from django.db.models import Count, Q

from apps.common.exceptions import ErrorCode, ZfError


#: 界面预置色（与前端 `TAG_COLORS` 必须一致）
#: ★ 存色值而不是「red/blue」这类语义名：语义名要维护两套映射，
#:   且改一次配色就要动前后端两个仓库。
PRESET_COLORS = [
    "#C0392B", "#D68910", "#1E8449",
    "#1F618D", "#6C3483", "#117A65",
]

_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

#: 一个节点最多挂多少个标签。★ 不是性能限制，是**语义**限制：
#: 挂到 20 个标签时，「按标签出题」几乎等于「全选」，标签失去筛选意义。
MAX_TAGS_PER_NODE = 8


def _norm_color(color: str | None) -> str:
    """颜色校验：空串表示用界面默认色，非空必须是 `#RRGGBB`。

    ★ 不合法就 400 而不是「自动纠正成默认色」：老师选了颜色却存成了
      默认色，他会以为自己点错了，然后再点三次。
    """
    c = (color or "").strip()
    if not c:
        return ""
    if not _COLOR_RE.match(c):
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="颜色要写成 #RRGGBB 形式（如 #C0392B）")
    return c.upper()


def _tag_payload(t: Any, *, node_count: int | None = None) -> dict[str, Any]:
    d = {
        "id": t.pk,
        "name": t.name,
        "color": t.color,
        "sort_order": t.sort_order,
        "origin": getattr(t, "origin", "PERSONAL"),
    }
    if node_count is not None:
        d["node_count"] = node_count
    return d


def assert_personal_tag(tag, *, action: str = "修改") -> None:
    """★ 只读闸①：考纲标签（预置/副本）不能在知识点页改/删/重命名。

    考纲标签的成员只能经考纲设置页配置；若允许在知识点页随手删一个，
    考纲的整体配置会被悄悄破坏，且考纲页看不到这个改动。所以服务端
    一律拒绝，前端灰显只是体验，不是安全边界。
    """
    origin = getattr(tag, "origin", "PERSONAL")
    if origin != "PERSONAL":
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail=f"「{tag.name}」是考纲标签，只能在考纲设置页{action}",
            extra={"tag_id": tag.pk, "origin": origin, "readonly": True},
        )


def assert_personal_tag_ids(org_id: int, tag_ids: list[int]) -> list[int]:
    """★ 只读闸②：批量/单个打标时拒绝混入考纲标签，返回违规 id 列表。

    前端会把考纲标签灰显，但绕过前端提交也必须挡住 —— 否则一次批量
    操作就能把整个考纲的成员关系改写。
    """
    from apps.knowledge.models import KnowledgeTag

    if not tag_ids:
        return []
    rows = {
        t.pk: t for t in KnowledgeTag.objects.filter(pk__in=tag_ids)
    }
    bad = [
        tid for tid in tag_ids
        if tid in rows and getattr(rows[tid], "origin", "PERSONAL") != "PERSONAL"
    ]
    if bad:
        raise ZfError(
            ErrorCode.COMMON_VALIDATION_ERROR,
            detail="考纲标签只能在考纲设置页配置，不能在这里打标",
            extra={"violating_tag_ids": bad},
        )
    return bad


class KnowledgeTagService:
    """标签的增删改查 + 节点打标 + 组卷解析。"""

    # ── 查询 ──
    @staticmethod
    def list_tags(org_id: int, user) -> list[dict[str, Any]]:
        """我的标签，带**自己的**节点计数。

        ★ `node_count` 必须带 `node__deleted_at__isnull=True`：
          节点是软删，计数不加这句会把已删节点算进去，
          而点进去看不到 —— 「说有 12 个，只显示 9 个」比不显示更糟。
        """
        from apps.knowledge.models import KnowledgeTag

        rows = (
            KnowledgeTag.objects.for_org(org_id)
            .filter(created_by=user)
            .annotate(
                node_count=Count(
                    "node_links",
                    filter=Q(node_links__node__deleted_at__isnull=True),
                    distinct=True,
                )
            )
            .order_by("sort_order", "id")
        )
        return [
            _tag_payload(t, node_count=getattr(t, "node_count", 0))
            for t in rows
        ]

    @staticmethod
    def list_selectable_tags(org_id: int, user) -> dict[str, Any]:
        """组卷下拉用：可选题签分三组（预置考纲 / 我的副本 / 个人标签）。

        ★ 分组返回而不是混一个平铺列表：老师选「高考」时要能分清
          是平台预置的、还是自己副本里的 —— 两者成员清单可能不同，
          组卷口径也不同。每组带 node_count，选了空标签能当场看见。
        """
        from django.db.models import Count, Q

        from apps.knowledge.models import KnowledgeNodeTag, KnowledgeTag

        def pack(rows) -> list[dict[str, Any]]:
            out = []
            for t in rows:
                count = KnowledgeNodeTag.objects.filter(
                    tag_id=t.pk, node__deleted_at__isnull=True,
                ).count()
                out.append(_tag_payload(t, node_count=count))
            return out

        presets = KnowledgeTag.objects.filter(
            origin="SYLLABUS_PUBLIC",
        ).filter(Q(org__isnull=True) | Q(org_id=org_id))

        copies = KnowledgeTag.objects.for_org(org_id).filter(
            origin="SYLLABUS_COPY", created_by=user,
        )
        personal = KnowledgeTag.objects.for_org(org_id).filter(
            origin="PERSONAL", created_by=user,
        )
        return {
            "presets": pack(presets.order_by("sort_order", "id")),
            "copies": pack(copies.order_by("sort_order", "id")),
            "personal": pack(personal.order_by("sort_order", "id")),
        }

    @staticmethod
    def tags_of_nodes(
        org_id: int, node_ids: list[int], *, user,
    ) -> dict[int, list[dict[str, Any]]]:
        """批量取节点上的标签（节点列表/树渲染用，避免 N+1）。

        ★ 只返回**当前用户**的标签：节点详情页给老师看的是
          「**我**给这个考点打了什么标」，不是「别人打了什么」。
          别人的标签在这里既无意义，也会泄露别人的分类偏好。
        """
        from apps.knowledge.models import KnowledgeNodeTag

        if not node_ids or user is None:
            return {}
        rows = (
            KnowledgeNodeTag.objects.for_org(org_id)
            .filter(
                node_id__in=node_ids,
                tag__created_by=user,
                tag__deleted_at__isnull=True,
                node__deleted_at__isnull=True,
            )
            .values("node_id", "tag_id", "tag__name", "tag__color")
            .order_by("tag__sort_order", "tag_id")
        )
        out: dict[int, list[dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(r["node_id"], []).append({
                "id": r["tag_id"], "name": r["tag__name"],
                "color": r["tag__color"],
            })
        return out

    # ── 维护 ──
    @staticmethod
    def create_tag(
        org_id: int, user, *, name: str, color: str = "",
    ) -> dict[str, Any]:
        from apps.knowledge.models import KnowledgeTag

        clean = (name or "").strip()
        if not clean:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="标签名不能为空")
        if len(clean) > 50:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="标签名最多 50 个字")
        dup = (
            KnowledgeTag.objects.for_org(org_id)
            .filter(created_by=user, name=clean)
            .first()
        )
        if dup is not None:
            # ★ 400 而不是静默返回已有标签：老师点了「新建」，
            #   系统却什么都没建、也没说，他会以为按钮坏了。
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"已经有一个叫「{clean}」的标签了，直接用它就行",
                extra={"tag_id": dup.pk},
            )
        t = KnowledgeTag.objects.create(
            org_id=org_id, created_by=user, name=clean,
            color=_norm_color(color),
            sort_order=(KnowledgeTag.objects.for_org(org_id)
                        .filter(created_by=user).count()),
        )
        return _tag_payload(t, node_count=0)

    @staticmethod
    def update_tag(
        org_id: int, user, tag_id: int, *,
        name: str | None = None, color: str | None = None,
        sort_order: int | None = None,
    ) -> dict[str, Any]:
        from apps.knowledge.models import KnowledgeTag

        t = KnowledgeTagService._must_tag(org_id, user, tag_id)
        assert_personal_tag(t, action="改名")
        if name is not None:
            clean = name.strip()
            if not clean:
                raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                              detail="标签名不能为空")
            dup = (
                KnowledgeTag.objects.for_org(org_id)
                .filter(created_by=user, name=clean)
                .exclude(pk=t.pk)
                .first()
            )
            if dup is not None:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"已经有一个叫「{clean}」的标签了",
                    extra={"tag_id": dup.pk},
                )
            t.name = clean
        if color is not None:
            t.color = _norm_color(color)
        if sort_order is not None:
            t.sort_order = int(sort_order)
        t.save()
        return _tag_payload(t)

    @staticmethod
    def delete_tag(org_id: int, user, tag_id: int) -> dict[str, Any]:
        """软删标签 + **物理**删除它的关联。

        ★ 关联是「打标动作」而不是资产：标签没了，动作就没有意义。
          留着的话，`node_count` 与「点开为空」会长期不一致。
        """
        from apps.knowledge.models import KnowledgeNodeTag

        t = KnowledgeTagService._must_tag(org_id, user, tag_id)
        assert_personal_tag(t, action="删除")
        with transaction.atomic():
            removed = (
                KnowledgeNodeTag.objects.for_org(org_id)
                .filter(tag_id=t.pk).delete()
            )
            t.delete()
        # `QuerySet.delete()` 返回 `(总数, {标签: 数量})`；关联表没有
        # `deleted_at`，所以这里是真删除。
        n = removed[0] if isinstance(removed, tuple) else removed
        return {"id": tag_id, "removed_links": int(n or 0)}

    # ── 节点打标（覆盖式）──
    @staticmethod
    def set_node_tags(
        org_id: int, user, node_id: int, tag_ids: list[int],
    ) -> dict[str, Any]:
        """把某节点上的标签**整体替换**成 `tag_ids`。

        ★ 覆盖式而不是「加一个/删一个」：界面是一个多选框，
          提交的就是「最终应该是什么」。增量语义会让并发两个页面
          互相覆盖，且失败重试时重复添加会撞唯一约束。
        """
        from apps.knowledge.models import KnowledgeNodeTag, KnowledgeTag

        wanted = list(dict.fromkeys(int(x) for x in (tag_ids or [])))
        if len(wanted) > MAX_TAGS_PER_NODE:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"一个知识点最多挂 {MAX_TAGS_PER_NODE} 个标签，"
                       f"挂太多就等于没筛",
            )
        # ★ 只读闸②：考纲标签不能在这里打（服务端强制，前端灰显只是体验）。
        assert_personal_tag_ids(org_id, wanted)

        node = must_writable_node(org_id, user, node_id)

        if wanted:
            tags = list(
                KnowledgeTag.objects.for_org(org_id)
                .filter(pk__in=wanted, created_by=user)
            )
            got = {t.pk for t in tags}
            missing = [x for x in wanted if x not in got]
            if missing:
                # ★ 403 而不是静默忽略：标签 id 是别人标签时，
                #   静默忽略会让老师看到「保存成功」但标签没上去。
                raise ZfError(
                    ErrorCode.AUTH_FORBIDDEN,
                    detail="标签不存在或不属于你，只能用自己的标签",
                    extra={"tag_ids": missing},
                )

        with transaction.atomic():
            current = set(
                KnowledgeNodeTag.objects.for_org(org_id)
                .filter(node_id=node.pk)
                .values_list("tag_id", flat=True)
            )
            drop = current - set(wanted)
            add = set(wanted) - current
            if drop:
                (KnowledgeNodeTag.objects.for_org(org_id)
                 .filter(node_id=node.pk, tag_id__in=drop).delete())
            for tid in sorted(add):
                KnowledgeNodeTag.objects.create(
                    org_id=org_id, node_id=node.pk, tag_id=tid)

        tags_map = KnowledgeTagService.tags_of_nodes(
            org_id, [node.pk], user=user)
        return {"node_id": node.pk, "tags": tags_map.get(node.pk, [])}

    # ── 批量打标（增量）──
    @staticmethod
    def bulk_apply_tags(
        org_id: int, user, node_ids: list[int], *,
        add_tag_ids: list[int] | None = None,
        remove_tag_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """给多个节点批量增删标签（**增量**，不覆盖未提及的标签）。

        ★★ 批量必须用增量：老师勾 37 个知识点「加一个重点」，
          覆盖式会抹掉这 37 个节点上已有的其他标签（易错/实训必考…），
          而界面上看不出丢了什么 —— 这是静默破坏，绝不允许。

        三个可恢复的跳过点都计数返回，不静默吞：
          · 已满 MAX_TAGS_PER_NODE 的节点（加标签时）；
          · 无写权限的节点；
          · 不存在的节点。
        """
        from apps.knowledge.models import KnowledgeNode, KnowledgeNodeTag, KnowledgeTag

        add = list(dict.fromkeys(int(x) for x in (add_tag_ids or [])))
        remove = list(dict.fromkeys(int(x) for x in (remove_tag_ids or [])))
        if not add and not remove:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="没有要添加或移除的标签")
        # ★ 只读闸②：批量提交里混考纲标签，服务端 400 + 违规 id。
        assert_personal_tag_ids(org_id, add)
        assert_personal_tag_ids(org_id, remove)

        nodes = {n.pk: n for n in KnowledgeNode.objects.for_org(org_id).filter(
            pk__in=list(dict.fromkeys(int(x) for x in (node_ids or []))),
            deleted_at__isnull=True,
        )}
        if not nodes:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="没有选中的知识点")

        # 校验标签归属（自己的标签）+ 逐节点写权限
        valid_add: list[int] = []
        if add:
            owned = set(
                KnowledgeTag.objects.for_org(org_id)
                .filter(pk__in=add, created_by=user, origin="PERSONAL")
                .values_list("pk", flat=True)
            )
            bad = [x for x in add if x not in owned]
            if bad:
                raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                              detail="标签不存在或不属于你",
                              extra={"tag_ids": bad})
            valid_add = add

        allowed: dict[int, Any] = {}
        denied: list[int] = []
        for nid, n in nodes.items():
            from apps.knowledge.scoping import can_write_course
            if n.course_id:
                if can_write_course(user, n.course):
                    allowed[nid] = n
                else:
                    denied.append(nid)
            elif n.created_by_id == user.pk:
                allowed[nid] = n
            else:
                denied.append(nid)

        added_count = 0
        removed_count = 0
        skipped_full: list[int] = []
        with transaction.atomic():
            # 先删（移除不受上限影响）
            if remove and allowed:
                qs = KnowledgeNodeTag.objects.for_org(org_id).filter(
                    node_id__in=list(allowed), tag_id__in=remove)
                removed_count = qs.delete()[0]
            # 再加：逐节点检查上限与幂等
            if valid_add:
                existing = {}
                for r in KnowledgeNodeTag.objects.for_org(org_id).filter(
                        node_id__in=list(allowed)).values("node_id", "tag_id"):
                    existing.setdefault(r["node_id"], set()).add(r["tag_id"])
                for nid in sorted(allowed):
                    have = set(existing.get(nid, set()))
                    new = [t for t in valid_add if t not in have]
                    if not new:
                        continue
                    if len(have) + len(new) > MAX_TAGS_PER_NODE:
                        skipped_full.append(nid)
                        continue
                    for tid in new:
                        KnowledgeNodeTag.objects.create(
                            org_id=org_id, node_id=nid, tag_id=tid)
                        added_count += 1

        return {
            "affected": len(allowed),
            "added_links": added_count,
            "removed_links": int(removed_count or 0),
            "skipped_full": sorted(skipped_full),
            "skipped_no_permission": sorted(denied),
            "skipped_missing": sorted(set(node_ids or []) - set(nodes)),
        }

    @staticmethod
    def expand_scope_node_ids(
        org_id: int, *, chapter_id: int | None = None, task_id: int | None = None,
    ) -> list[int]:
        """章/任务整体打标：展开其下全部未软删节点。

        ★ 按主 `task` 归属判定（`KnowledgeNode.task`），不走 TaskKnowledge
          多对多 —— 一次「给这个任务打标」不能跨到别的章去。
        """
        from apps.knowledge.models import KnowledgeNode

        qs = KnowledgeNode.objects.for_org(org_id).filter(deleted_at__isnull=True)
        if task_id is not None:
            qs = qs.filter(task_id=task_id)
        elif chapter_id is not None:
            qs = qs.filter(task__chapter_id=chapter_id)
        else:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="chapter_id 或 task_id 至少要传一个")
        return list(qs.values_list("pk", flat=True))

    # ── 组卷解析 ──
    @staticmethod
    def resolve_node_ids(
        org_id: int, user, tag_ids: list[int],
    ) -> set[int]:
        """标签 → 节点 id 集合（组卷用）。

        ★ 空标签集合返回**空集**而不是「全部节点」：
          调用方靠「是否传了 tag_ids」来决定要不要过滤，
          如果这里返回全集，一旦有人写成 `if tag_ids:` 就会
          悄悄变成「不过滤」。

        ★★ 归属口径（升级后）：个人标签（creator=我）+ 考纲副本（creator=我）
           + 平台预置考纲标签（org=NULL 共享，人人可按它组卷）都可用。
          但**别人的个人标签/副本仍拒绝** —— 按 id 猜别人的标签出题
          等于窥探别人的知识点范围。
        """
        from django.db.models import Q

        from apps.knowledge.models import KnowledgeNodeTag, KnowledgeTag

        wanted = list(dict.fromkeys(int(x) for x in (tag_ids or [])))
        if not wanted:
            return set()

        owned = set(
            KnowledgeTag.objects.filter(
                Q(pk__in=wanted) & (
                    Q(created_by=user)
                    | Q(origin="SYLLABUS_PUBLIC", org__isnull=True)
                    | Q(origin="SYLLABUS_PUBLIC", org_id=org_id)
                )
            ).values_list("pk", flat=True)
        )
        missing = [x for x in wanted if x not in owned]
        if missing:
            raise ZfError(
                ErrorCode.AUTH_FORBIDDEN,
                detail="标签不存在或不属于你，只能按自己的标签或共享考纲标签出题",
                extra={"tag_ids": missing},
            )
        return set(
            KnowledgeNodeTag.objects.for_org(org_id)
            .filter(
                tag_id__in=wanted,
                node__deleted_at__isnull=True,
            )
            .values_list("node_id", flat=True)
        )

    # ── 内部 ──
    @staticmethod
    def _must_tag(org_id: int, user, tag_id: int):
        from apps.knowledge.models import KnowledgeTag

        t = (
            KnowledgeTag.objects.for_org(org_id)
            .filter(pk=tag_id, created_by=user)
            .first()
        )
        if t is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                          detail="标签不存在或不属于你")
        return t


def must_writable_node(org_id: int, user, node_id: int):
    """节点存在 + 可写（沿「节点 → 课程」判）。

    ★ 放在这个模块而不是从 views 里 import：views 依赖 services，
      services 再依赖 views 会成环。判定逻辑本身与 `_must_node`
      一致 —— 差异是这里只用于**写**（打标签）。
    """
    from apps.knowledge.models import KnowledgeNode
    from apps.knowledge.scoping import assert_course_writable

    n = (
        KnowledgeNode.objects.for_org(org_id)
        .select_related("course")
        .filter(pk=node_id)
        .first()
    )
    if n is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="知识点不存在")
    if n.course_id:
        assert_course_writable(user, n.course)
    elif n.created_by_id != user.pk:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                      detail="这颗知识点不属于你，不能给它打标签")
    return n
