"""个人题夹、自由标签、批量整理与教研专题题包整包克隆服务。

设计原则（AGENTS.md）：
- 个人题夹与共享专题题包共用同一模型 `QuestionCollection`，绝不拆两套表；
- 克隆专题题包时走物理复制配图（`MediaService.copy_to_org`），克隆结果归接收者个人所有、
  立即可组卷（`APPROVED`），与源题包互改互删零污染；
- 所有批量操作对无权题目直接抛 403，绝不静默跳过。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

from django.db import transaction
from django.db.models import Count, F, Max, Q
from django.utils import timezone

from apps.audit.services import audit_log
from apps.media.models import Asset
from apps.common.constants import (
    FigureConfirmMethod,
    FigureReviewStatus,
    QuestionStatus,
)
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError
from apps.common.scoping import assert_content_writable
from apps.questionbank.models import (
    CollectionVisibility,
    DifficultySource,
    Question,
    QuestionCollection,
    QuestionCollectionItem,
    QuestionImage,
    QuestionKnowledge,
    QuestionOption,
)
from apps.questionbank.services import (
    A_BANK_DOWNLOAD,
    A_QUESTION_UPDATE,
    QuestionBankService,
)


def normalize_tags(raw: Iterable[str] | None, *, max_count: int = 10) -> list[str]:
    """清洗并去重自由标签（保持原顺序）。"""
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        s = str(item or "").strip()
        if not s:
            continue
        if len(s) > 24:
            s = s[:24]
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
        if len(out) >= max_count:
            break
    return out


class QuestionCollectionService:
    """个人题夹与专题题包服务。"""

    @staticmethod
    def list_mine(org_id: int, user) -> list[dict[str, Any]]:
        """列出当前教师自己的题夹（含题数与课程名）。"""
        qs = (
            QuestionCollection.objects.for_org(org_id)
            .filter(owner_id=user.pk)
            .select_related("course")
            .annotate(
                question_count=Count(
                    "items",
                    filter=Q(items__question__deleted_at__isnull=True),
                    distinct=True,
                )
            )
            .order_by("sort_order", "-updated_at")
        )
        return [QuestionCollectionService._serialize(c) for c in qs]

    @staticmethod
    def list_shared(
        org_id: int,
        *,
        scope: str = "all",
        course_id: int | None = None,
        keyword: str = "",
    ) -> list[dict[str, Any]]:
        """专题题包广场：本校共享（即时生效） + 平台公共题包。"""
        if scope == "school":
            cond = Q(org_id=org_id, visibility=CollectionVisibility.SCHOOL)
        elif scope == "public":
            cond = Q(visibility=CollectionVisibility.PUBLIC)
        else:
            cond = Q(org_id=org_id, visibility=CollectionVisibility.SCHOOL) | Q(
                visibility=CollectionVisibility.PUBLIC
            )

        qs = (
            QuestionCollection.objects.filter(cond, deleted_at__isnull=True)
            .select_related("course", "owner")
            .annotate(
                question_count=Count(
                    "items",
                    filter=Q(items__question__deleted_at__isnull=True),
                    distinct=True,
                )
            )
            .order_by("-clone_count", "-updated_at")
        )
        if course_id:
            qs = qs.filter(course_id=course_id)
        if keyword.strip():
            kw = keyword.strip()
            qs = qs.filter(Q(name__icontains=kw) | Q(description__icontains=kw))
        return [QuestionCollectionService._serialize(c) for c in qs]

    @staticmethod
    def get_readable(org_id: int, user, collection_id: int) -> QuestionCollection:
        col = (
            QuestionCollection.objects.filter(pk=collection_id, deleted_at__isnull=True)
            .select_related("course", "owner")
            .first()
        )
        if col is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题夹不存在")
        if col.owner_id == user.pk and col.org_id == org_id:
            return col
        if col.visibility == CollectionVisibility.SCHOOL and col.org_id == org_id:
            return col
        if col.visibility == CollectionVisibility.PUBLIC:
            return col
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="无权查看该题夹")

    @staticmethod
    def get_writable(org_id: int, user, collection_id: int) -> QuestionCollection:
        col = (
            QuestionCollection.objects.for_org(org_id)
            .filter(pk=collection_id)
            .select_related("course")
            .first()
        )
        if col is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="题夹不存在")
        if col.owner_id != user.pk:
            raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="只能修改自己创建的题夹")
        return col

    @staticmethod
    @transaction.atomic
    def create(
        org_id: int,
        user,
        *,
        name: str,
        description: str = "",
        course_id: int | None = None,
        tags: list[str] | None = None,
        visibility: str = CollectionVisibility.PRIVATE,
        question_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        clean = (name or "").strip()
        if not clean:
            raise ValidationFailed(detail="题夹名称不能为空")
        if visibility not in CollectionVisibility.values:
            raise ValidationFailed(detail=f"非法可见范围：{visibility}")

        col = QuestionCollection.objects.create(
            org_id=org_id,
            owner=user,
            name=clean[:120],
            description=(description or "").strip()[:500],
            course_id=course_id or None,
            tags=normalize_tags(tags),
            visibility=visibility,
        )
        if question_ids:
            QuestionCollectionService.add_questions(
                org_id, user, col.pk, question_ids
            )
        col.question_count = QuestionCollectionItem.objects.filter(
            collection_id=col.pk, question__deleted_at__isnull=True
        ).count()
        return QuestionCollectionService._serialize(col)

    @staticmethod
    @transaction.atomic
    def update(
        org_id: int,
        user,
        collection_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        course_id: int | None = ...,  # type: ignore[assignment]
        tags: list[str] | None = None,
        visibility: str | None = None,
    ) -> dict[str, Any]:
        col = QuestionCollectionService.get_writable(org_id, user, collection_id)
        changed: list[str] = []
        if name is not None:
            clean = name.strip()
            if not clean:
                raise ValidationFailed(detail="题夹名称不能为空")
            col.name = clean[:120]
            changed.append("name")
        if description is not None:
            col.description = description.strip()[:500]
            changed.append("description")
        if course_id is not ...:
            col.course_id = course_id or None
            changed.append("course")
        if tags is not None:
            col.tags = normalize_tags(tags)
            changed.append("tags")
        if visibility is not None:
            if visibility not in CollectionVisibility.values:
                raise ValidationFailed(detail=f"非法可见范围：{visibility}")
            col.visibility = visibility
            changed.append("visibility")
        if changed:
            col.save(update_fields=[*changed, "updated_at"])
        col.question_count = QuestionCollectionItem.objects.filter(
            collection_id=col.pk, question__deleted_at__isnull=True
        ).count()
        return QuestionCollectionService._serialize(col)

    @staticmethod
    @transaction.atomic
    def delete(org_id: int, user, collection_id: int) -> None:
        col = QuestionCollectionService.get_writable(org_id, user, collection_id)
        col.delete()

    @staticmethod
    @transaction.atomic
    def add_questions(
        org_id: int, user, collection_id: int, question_ids: list[int]
    ) -> dict[str, int]:
        col = QuestionCollectionService.get_writable(org_id, user, collection_id)
        ids = [int(i) for i in question_ids if int(i) > 0]
        if not ids:
            return {"added": 0, "skipped": 0}
        valid_ids = set(
            Question.objects.for_org(org_id)
            .filter(pk__in=ids)
            .values_list("pk", flat=True)
        )
        missing = [i for i in ids if i not in valid_ids]
        if missing:
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail=f"{len(missing)} 道题目不存在或无权加入题夹",
                extra={"missing": missing[:20]},
            )
        existing = set(
            QuestionCollectionItem.objects.filter(
                collection_id=col.pk, question_id__in=ids
            ).values_list("question_id", flat=True)
        )
        max_seq = (
            QuestionCollectionItem.objects.filter(collection_id=col.pk).aggregate(
                m=Max("seq")
            )["m"]
            or 0
        )
        to_create = []
        seq = max_seq
        for qid in ids:
            if qid in existing:
                continue
            seq += 1
            to_create.append(
                QuestionCollectionItem(collection_id=col.pk, question_id=qid, seq=seq)
            )
        if to_create:
            QuestionCollectionItem.objects.bulk_create(to_create)
            col.save(update_fields=["updated_at"])
        return {"added": len(to_create), "skipped": len(ids) - len(to_create)}

    @staticmethod
    @transaction.atomic
    def remove_questions(
        org_id: int, user, collection_id: int, question_ids: list[int]
    ) -> dict[str, int]:
        col = QuestionCollectionService.get_writable(org_id, user, collection_id)
        deleted, _ = QuestionCollectionItem.objects.filter(
            collection_id=col.pk, question_id__in=[int(i) for i in question_ids]
        ).delete()
        if deleted:
            col.save(update_fields=["updated_at"])
        return {"removed": deleted}

    @staticmethod
    @transaction.atomic
    def clone_collection(
        org_id: int,
        user,
        source_collection_id: int,
        *,
        new_name: str | None = None,
        course_id: int | None = None,
        question_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        """一键整包克隆教研专题题包到当前教师自己的私有库与个人题夹。"""
        from apps.media.services import MediaService

        src = QuestionCollectionService.get_readable(org_id, user, source_collection_id)
        target_bank = QuestionBankService.ensure_default_private(
            org_id, created_by_id=user.pk
        )

        items_qs = (
            QuestionCollectionItem.objects.filter(
                collection_id=src.pk, question__deleted_at__isnull=True
            )
            .select_related("question")
            .prefetch_related("question__options", "question__images", "question__knowledge_links")
            .order_by("seq", "id")
        )
        if question_ids:
            items_qs = items_qs.filter(question_id__in=[int(i) for i in question_ids])
        src_items = list(items_qs)
        if not src_items:
            raise ValidationFailed(detail="该专题题包内没有可克隆的题目")

        col_name = (new_name or src.name).strip()[:120]
        target_course_id = course_id if course_id is not None else src.course_id
        new_col = QuestionCollection.objects.create(
            org_id=org_id,
            owner=user,
            name=col_name,
            description=src.description,
            course_id=target_course_id,
            tags=list(src.tags or []),
            visibility=CollectionVisibility.PRIVATE,
            source_collection=src,
        )

        cloned_ids: list[int] = []
        now = timezone.now()
        for idx, item in enumerate(src_items, start=1):
            sq = item.question
            ref = dict(sq.source_ref or {})
            ref["cloned_from_question_id"] = sq.pk
            ref["cloned_from_collection_id"] = src.pk

            new_q = Question.objects.create(
                org_id=org_id,
                bank=target_bank,
                source_question=None,
                source_version="",
                course_id=target_course_id or sq.course_id,
                subject=sq.subject or "GENERAL",
                grade_band=sq.grade_band,
                task_id=sq.task_id if sq.org_id == org_id else None,
                chapter_raw=sq.chapter_raw,
                type=sq.type,
                stem_html=sq.stem_html,
                stem_text=sq.stem_text,
                stem_hash=sq.stem_hash,
                simhash=sq.simhash,
                answer=sq.answer,
                answer_text=sq.answer_text,
                explanation_html=sq.explanation_html,
                explanation_text=sq.explanation_text,
                sub_questions=list(sq.sub_questions or []),
                sub_count=sq.sub_count,
                difficulty_manual=sq.difficulty_manual,
                difficulty_effective=sq.difficulty_effective,
                difficulty_band=sq.difficulty_band,
                difficulty_source=sq.difficulty_source,
                cognitive_level=sq.cognitive_level,
                source_type=sq.source_type,
                source_ref=ref,
                tags=list(sq.tags or []),
                is_starred=False,
                status=QuestionStatus.APPROVED,
                reviewed_by=user,
                reviewed_at=now,
                has_figure=False,
                figure_count=0,
                created_by=user,
            )

            opt_objs = [
                QuestionOption(
                    org_id=org_id,
                    question=new_q,
                    label=o.label,
                    content_html=o.content_html,
                    content_text=o.content_text,
                    sort_order=o.sort_order,
                    is_correct=o.is_correct,
                    image_asset_id=None,
                )
                for o in sq.options.all().order_by("sort_order", "id")
            ]
            if opt_objs:
                QuestionOption.objects.bulk_create(opt_objs)

            if sq.org_id == org_id:
                kl_objs = [
                    QuestionKnowledge(
                        org_id=org_id,
                        question=new_q,
                        knowledge_node_id=kl.knowledge_node_id,
                        weight=kl.weight,
                        is_primary=kl.is_primary,
                        source=kl.source,
                    )
                    for kl in sq.knowledge_links.all()
                ]
                if kl_objs:
                    QuestionKnowledge.objects.bulk_create(kl_objs)

            fig_count = 0
            for img in sq.images.filter(deleted_at__isnull=True).select_related("asset").order_by(
                "seq_in_question", "id"
            ):
                if img.review_status != FigureReviewStatus.CONFIRMED:
                    continue
                if img.asset.org_id == org_id:
                    target_asset_id = img.asset_id
                    Asset.objects.filter(pk=target_asset_id).update(
                        ref_count=F("ref_count") + 1
                    )
                else:
                    copied_asset = MediaService.copy_to_org(
                        src_org_id=sq.org_id,
                        asset_id=img.asset_id,
                        target_org_id=org_id,
                        created_by_id=user.pk,
                    )
                    target_asset_id = copied_asset.pk
                QuestionImage.objects.create(
                    org_id=org_id,
                    question=new_q,
                    asset_id=target_asset_id,
                    attach_point=img.attach_point,
                    seq_in_question=img.seq_in_question,
                    caption=img.caption,
                    figure_category=img.figure_category,
                    description=img.description,
                    review_status=FigureReviewStatus.CONFIRMED,
                    confirm_method=FigureConfirmMethod.IMPORT,
                    confirmed_at=now,
                )
                fig_count += 1
            if fig_count > 0:
                new_q.has_figure = True
                new_q.figure_count = fig_count
                new_q.save(update_fields=["has_figure", "figure_count"])

            QuestionCollectionItem.objects.create(
                collection=new_col, question=new_q, seq=idx
            )
            cloned_ids.append(new_q.pk)

        QuestionCollection.objects.filter(pk=src.pk).update(
            clone_count=F("clone_count") + 1
        )
        audit_log.record(
            A_BANK_DOWNLOAD,
            new_col,
            getattr(user, "pk", None),
            org_id=org_id,
            after={
                "source_collection_id": src.pk,
                "cloned_count": len(cloned_ids),
            },
            reason=f"整包克隆专题题包《{src.name}》共 {len(cloned_ids)} 题",
        )

        new_col.question_count = len(cloned_ids)
        return {
            "collection": QuestionCollectionService._serialize(new_col),
            "cloned_count": len(cloned_ids),
            "question_ids": cloned_ids,
        }

    @staticmethod
    def list_my_tags(org_id: int, user) -> list[dict[str, Any]]:
        """聚合当前教师本人题库下的全部自由标签及题数。"""
        counts: dict[str, int] = {}
        qs = (
            Question.objects.for_org(org_id)
            .private_only()
            .filter(created_by_id=user.pk)
            .values_list("tags", flat=True)
        )
        for tag_list in qs:
            if not isinstance(tag_list, list):
                continue
            for t in tag_list:
                s = str(t or "").strip()
                if s:
                    counts[s] = counts.get(s, 0) + 1
        return [
            {"tag": k, "count": v}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    @staticmethod
    @transaction.atomic
    def batch_update_questions(
        org_id: int,
        user,
        *,
        question_ids: list[int],
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        difficulty: float | None = None,
        cognitive_level: str | None = None,
        is_starred: bool | None = None,
    ) -> dict[str, int]:
        """对本人有写权限的一批题执行轻量属性批量整理（标签/难度/认知/星标）。"""
        ids = [int(i) for i in question_ids if int(i) > 0]
        if not ids:
            raise ValidationFailed(detail="请至少选择一道题目")
        rows = list(Question.objects.for_org(org_id).filter(pk__in=ids))
        if len(rows) != len(set(ids)):
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="部分题目不存在")
        for q in rows:
            assert_content_writable(user, q, what="该题目", question_id=q.pk)

        to_add = normalize_tags(add_tags)
        to_rem = {t.lower() for t in normalize_tags(remove_tags)}
        updated = 0

        for q in rows:
            fields: list[str] = []
            if to_add or to_rem:
                cur = list(q.tags or [])
                if to_rem:
                    cur = [t for t in cur if str(t).lower() not in to_rem]
                if to_add:
                    cur = normalize_tags([*cur, *to_add])
                q.tags = cur
                fields.append("tags")
            if difficulty is not None:
                d_val = Decimal(str(round(float(difficulty), 2)))
                if d_val < Decimal("1") or d_val > Decimal("5"):
                    raise ValidationFailed(detail="难度须在 1.00–5.00 之间")
                q.difficulty_manual = int(round(float(difficulty)))
                q.difficulty_effective = d_val
                q.difficulty_source = DifficultySource.MANUAL
                q.difficulty_band = (
                    "EASY"
                    if d_val <= Decimal("2.2")
                    else ("HARD" if d_val >= Decimal("3.8") else "MEDIUM")
                )
                fields.extend(
                    [
                        "difficulty_manual",
                        "difficulty_effective",
                        "difficulty_source",
                        "difficulty_band",
                    ]
                )
            if cognitive_level is not None:
                q.cognitive_level = cognitive_level or None
                fields.append("cognitive_level")
            if is_starred is not None:
                q.is_starred = bool(is_starred)
                fields.append("is_starred")
            if fields:
                q.save(update_fields=[*fields, "updated_at"])
                updated += 1

        if updated:
            audit_log.record(
                A_QUESTION_UPDATE,
                rows[0],
                getattr(user, "pk", None),
                org_id=org_id,
                after={
                    "batch_count": updated,
                    "add_tags": to_add,
                    "remove_tags": list(to_rem),
                    "difficulty": difficulty,
                    "cognitive_level": cognitive_level,
                    "is_starred": is_starred,
                },
                reason=f"批量整理 {updated} 道题目属性",
            )
        return {"updated": updated}

    @staticmethod
    def _serialize(col: QuestionCollection) -> dict[str, Any]:
        owner = getattr(col, "owner", None)
        owner_name = ""
        if owner is not None:
            owner_name = owner.real_name or owner.username
        course = getattr(col, "course", None)
        return {
            "id": col.pk,
            "name": col.name,
            "description": col.description,
            "course_id": col.course_id,
            "course_name": course.name if course else "",
            "tags": list(col.tags or []),
            "visibility": col.visibility,
            "visibility_label": col.get_visibility_display(),
            "owner_id": col.owner_id,
            "owner_name": owner_name,
            "source_collection_id": col.source_collection_id,
            "clone_count": col.clone_count,
            "question_count": getattr(col, "question_count", 0),
            "updated_at": col.updated_at.isoformat() if col.updated_at else "",
            "created_at": col.created_at.isoformat() if col.created_at else "",
        }
