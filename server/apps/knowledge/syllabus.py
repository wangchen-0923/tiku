"""考纲服务（知识体系升级 · 一个考纲 = 一个标签）。

═══════════════════════════════════════════════════════════════════
 一句话
═══════════════════════════════════════════════════════════════════

  考纲 = 一份「知识点名单」。名单的成员写入 `KnowledgeNodeTag`，
  组卷时按绑定的 tag_id 解析出节点集合。平台预置考纲只读、可复制，
  个人副本独立维护成员，互不干扰。

═══════════════════════════════════════════════════════════════════
 三条必须记死的边界
═══════════════════════════════════════════════════════════════════

  1. **预置考纲服务端拒写**：`kind=PUBLIC_PRESET` 的成员只能由平台维护，
     教师端任何写成员/改名/删除都抛 400，不是靠前端灰显。
  2. **复制幂等**：同一人复制同一预置考纲只建一次，重复点返回已有副本
     并附 `idempotent=True`，不新建第二个。
  3. **成员写是可覆盖的**：保存以本次传入的节点集合为准，
     移除被取消勾选的关联；因为考纲标签在知识点页只读（见 tags.py），
     覆盖不会误删老师手打的个人标签。

★★ 平台级预置考纲 `org=NULL`：`OrgScopedManager.for_org()` 只按
   `org_id=精确值` 过滤，查不到 NULL 行。预置考纲一律走本模块的
   `_preset_qs()`（`Q(org_id=...) | Q(org__isnull=True)`），
   与 `scoping.public_courses_qs` 同款口径。
"""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.db.models import Q

from apps.common.exceptions import ErrorCode, ZfError

from apps.common.constants import KnowledgeEntryStatus  # noqa: F401  供成员过滤沿用口径


def _preset_qs(org_id: int):
    """预置考纲查询集：本机构的 + 平台级（org=NULL）。"""
    from apps.knowledge.models import ExamSyllabus

    return ExamSyllabus.objects.filter(
        Q(kind="PUBLIC_PRESET") & (Q(org_id=org_id) | Q(org__isnull=True))
    )


def _tag_payload(t: Any, node_count: int | None = None) -> dict[str, Any]:
    d = {
        "id": t.pk, "name": t.name, "color": t.color,
        "sort_order": t.sort_order, "origin": t.origin,
        "is_preset": t.is_preset, "copy_from_id": t.copy_from_id,
    }
    if node_count is not None:
        d["node_count"] = node_count
    return d


def _member_node_ids(syllabus) -> list[int]:
    """读考纲当前成员（节点未被软删）。"""
    from apps.knowledge.models import KnowledgeNodeTag

    return list(
        KnowledgeNodeTag.objects.filter(
            tag_id=syllabus.tag_id,
            node__deleted_at__isnull=True,
        ).values_list("node_id", flat=True)
    )


class ExamSyllabusService:
    """考纲的增删改查、复制、成员同步。"""

    # ── 查询 ──
    @staticmethod
    def list_syllabi(org_id: int, user) -> dict[str, Any]:
        """预置（只读）+ 我的副本，分组返回。"""
        from apps.knowledge.models import ExamSyllabus, KnowledgeNodeTag

        presets = list(
            _preset_qs(org_id)
            .select_related("tag")
            .order_by("code", "id")
        )
        copies = list(
            ExamSyllabus.objects.filter(
                kind="PERSONAL_COPY", created_by=user,
            ).select_related("tag", "source").order_by("name", "id")
        )

        def pack(s) -> dict[str, Any]:
            count = KnowledgeNodeTag.objects.filter(
                tag_id=s.tag_id, node__deleted_at__isnull=True,
            ).count()
            return {
                "id": s.pk, "name": s.name, "code": s.code,
                "description": s.description, "kind": s.kind,
                "status": s.status, "color": s.tag.color,
                "tag_id": s.tag_id, "node_count": count,
                "source_id": s.source_id,
                "source_name": s.source.name if s.source_id else None,
                "readonly": s.kind == "PUBLIC_PRESET",
            }

        return {
            "presets": [pack(s) for s in presets],
            "copies": [pack(s) for s in copies],
        }

    @staticmethod
    def get_members(org_id: int, user, syllabus_id: int) -> dict[str, Any]:
        """读考纲成员（供页面回显）。预置可读、副本可读写。"""
        s = ExamSyllabusService._get(org_id, user, syllabus_id, for_write=False)
        return {
            "id": s.pk, "name": s.name, "tag_id": s.tag_id,
            "readonly": s.kind == "PUBLIC_PRESET",
            "node_ids": _member_node_ids(s),
        }

    # ── 复制 ──
    @staticmethod
    def copy_preset(
        org_id: int, user, source_id: int, *, name: str = "",
    ) -> dict[str, Any]:
        """复制预置考纲为个人副本，幂等。

        ★ 幂等判据：`source_id + created_by`，不是名字。同一人复制同一预置
          只建一次，重复点返回已有副本并带 `idempotent=True`。
        """
        from apps.knowledge.models import ExamSyllabus, KnowledgeTag

        source = _preset_qs(org_id).filter(pk=source_id).select_related("tag").first()
        if source is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="预置考纲不存在")

        existing = (
            ExamSyllabus.objects.filter(
                kind="PERSONAL_COPY", source_id=source.pk, created_by=user,
            ).select_related("tag").first()
        )
        if existing is not None:
            return {
                "id": existing.pk, "tag_id": existing.tag_id,
                "name": existing.name, "idempotent": True,
            }

        clean = (name or "").strip() or f"我的{source.name}"
        if len(clean) > 100:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="考纲名最多 100 个字")

        with transaction.atomic():
            tag = KnowledgeTag.objects.create(
                org_id=org_id, created_by=user, name=clean[:50],
                color=source.tag.color, origin="SYLLABUS_COPY",
                copy_from_id=source.tag_id, is_preset=False,
                sort_order=0,
            )
            s = ExamSyllabus.objects.create(
                org_id=org_id, created_by=user, name=clean,
                description=source.description, kind="PERSONAL_COPY",
                status="DRAFT", source=source, tag=tag,
            )
        return {"id": s.pk, "tag_id": tag.pk, "name": s.name, "idempotent": False}

    # ── 成员保存 ──
    @staticmethod
    def save_members(
        org_id: int, user, syllabus_id: int, node_ids: list[int],
    ) -> dict[str, Any]:
        """覆盖式保存成员并即时生效（成员就是标签关联，无需二次同步）。

        ★ 节点必须存在、未软删，且用户对其有写权限（沿课程判）。
          无权限节点跳过并计数，不整批 403 —— 跨课程配置时常见。
        """
        from apps.knowledge.models import KnowledgeNode, KnowledgeNodeTag

        s = ExamSyllabusService._get(org_id, user, syllabus_id, for_write=True)
        wanted = list(dict.fromkeys(int(x) for x in (node_ids or [])))
        if not wanted:
            # ★ 空名单是合法状态（预置考纲初始就是空的），不拦。
            pass

        nodes = list(
            KnowledgeNode.objects.for_org(org_id)
            .filter(pk__in=wanted, deleted_at__isnull=True)
        )
        got = {n.pk for n in nodes}
        missing = [x for x in wanted if x not in got]
        if missing:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="成员里有不存在的知识点", extra={"node_ids": missing},
            )

        # 逐节点判写权限：跳过无权限的，计数返回，不整批失败。
        allowed: list[int] = []
        denied: list[int] = []
        for n in nodes:
            if n.course_id:
                from apps.knowledge.scoping import can_write_course
                if can_write_course(user, n.course):
                    allowed.append(n.pk)
                else:
                    denied.append(n.pk)
            elif n.created_by_id == user.pk:
                allowed.append(n.pk)
            else:
                denied.append(n.pk)

        with transaction.atomic():
            current = set(_member_node_ids(s))
            keep = set(allowed)
            drop = current - keep
            add = keep - current
            if drop:
                KnowledgeNodeTag.objects.filter(
                    tag_id=s.tag_id, node_id__in=drop,
                ).delete()
            for nid in sorted(add):
                KnowledgeNodeTag.objects.create(
                    org_id=org_id, node_id=nid, tag_id=s.tag_id,
                )

        return {
            "id": s.pk, "tag_id": s.tag_id,
            "saved": len(keep), "added": len(add), "removed": len(drop),
            "skipped_no_permission": sorted(denied),
            "node_count": len(keep),
        }

    # ── 维护 ──
    @staticmethod
    def update_meta(
        org_id: int, user, syllabus_id: int, *,
        name: str | None = None, description: str | None = None,
        color: str | None = None, status: str | None = None,
    ) -> dict[str, Any]:
        s = ExamSyllabusService._get(org_id, user, syllabus_id, for_write=True)
        if name is not None:
            clean = name.strip()
            if not clean:
                raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="考纲名不能为空")
            if len(clean) > 100:
                raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="考纲名最多 100 个字")
            s.name = clean
        if description is not None:
            s.description = description
        if status is not None:
            if status not in ("DRAFT", "PUBLISHED"):
                raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                              detail="状态只能是 DRAFT 或 PUBLISHED")
            s.status = status
        if color is not None:
            from apps.knowledge.tags import _norm_color
            s.tag.color = _norm_color(color)
            s.tag.save(update_fields=["color"])
        s.save()
        return {"id": s.pk, "name": s.name, "status": s.status}

    @staticmethod
    def delete_syllabus(org_id: int, user, syllabus_id: int) -> dict[str, Any]:
        """删除副本考纲：连带删除标签的全部成员关联（成员无意义了）。

        ★ 历史试卷不受影响：试卷存 `compose_config` 快照，不回读考纲。
        """
        from apps.knowledge.models import KnowledgeNodeTag

        s = ExamSyllabusService._get(org_id, user, syllabus_id, for_write=True)
        with transaction.atomic():
            removed = KnowledgeNodeTag.objects.filter(tag_id=s.tag_id).delete()
            n = removed[0] if isinstance(removed, tuple) else removed
            tag = s.tag
            s.delete()
            # tag 是 PROTECT 被 syllabus 引用；syllabus 已软删，tag 也软删。
            tag.delete()
        return {"id": syllabus_id, "removed_links": int(n or 0)}

    # ── 内部 ──
    @staticmethod
    def _get(org_id: int, user, syllabus_id: int, *, for_write: bool):
        from apps.knowledge.models import ExamSyllabus

        s = (
            ExamSyllabus.objects.filter(pk=syllabus_id)
            .select_related("tag").first()
        )
        if s is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="考纲不存在")

        # 归属：预置（org=NULL 或本机构）人人可读；副本仅创建者可读。
        if s.kind == "PUBLIC_PRESET":
            if s.org_id not in (None, org_id):
                raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="考纲不存在")
        else:
            if s.created_by_id != user.pk:
                raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="这不是你的考纲副本")

        # ★★ 服务端只读闸：预置考纲任何写操作都拒绝，不靠前端灰显。
        if for_write and s.kind == "PUBLIC_PRESET":
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="平台预置考纲不能修改，请先复制成自己的副本再配置",
                extra={"syllabus_id": s.pk, "readonly": True},
            )
        return s
